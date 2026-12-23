import asyncio
import contextlib
import json
import logging
import math
import time
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from orb import wake
from orb.audio import SAMPLE_RATE
from orb.call import (NEAR_MISS_WINDOWS, WINDOW_SAMPLES, IdleClock, Onset, Pair, Probe, Record, Windows, engine_trouble,
                      level_dbfs, quiet_enough_to_resume, record_data, record_from, speech_score, talks_over,
                      with_echo_result)
from orb.config import ConfigError
from orb.engines import EngineError, Vad, Voiceprint
from orb.state import config_root, write_json
from orb.waking import load_voiceprint

MIC_SILENCE_S = 20.0
MIC_GAP_LOGGED_S = 1.0
TICK_S = 0.25
clock = time.monotonic
log = logging.getLogger("orb")


def seconds_between(then: float, now: float) -> float:
    return round(now - then, 6)


def record_path(home: Path) -> Path:
    return config_root(home) / "call.json"


def read_record(home: Path) -> Record:
    path = record_path(home)
    try:
        return record_from(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return record_from({})
    except (OSError, ValueError) as e:
        raise ConfigError(f"call record {path} cannot be used: {e}")


def write_record(home: Path, record: Record) -> None:
    path = record_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, record_data(record))


def voice_auth_on(section: dict | None, record: Record) -> bool:
    return (section or {}).get("voice_auth") is True or record.voice_auth is True


def voice_auth_shown(section: dict | None, home: Path) -> bool:
    try:
        record = read_record(home)
    except ConfigError:
        return True
    return voice_auth_on(section, record)


def offer_due(section: dict | None, home: Path) -> bool:
    try:
        record = read_record(home)
    except ConfigError:
        return False
    return record.voice_auth is None and not voice_auth_on(section, record)


def save_answer(home: Path, voice_auth: bool) -> None:
    write_record(home, replace(read_record(home), voice_auth=voice_auth))


def save_echo_result(home: Path, pair: Pair, passed: bool) -> None:
    write_record(home, with_echo_result(read_record(home), pair, passed))


class Refused(Exception):
    pass


@dataclass
class Began:
    recording: wake.Recording
    first_speech_at: float


@dataclass
class Probing:
    samples: np.ndarray
    recording: wake.Recording
    speech_windows: int


@dataclass
class Noise:
    recording: wake.Recording


@dataclass
class Clip:
    samples: np.ndarray
    recording: wake.Recording
    over_reply: bool


@dataclass
class Trouble:
    why: str


class Call:
    def __init__(self, owner, settings: wake.Settings, vad: Vad, voiceprint: Voiceprint | None,
                 enrolled: list[float] | None, record: Record, pair: Pair, idle_s: float):
        self.owner, self.settings, self.record, self.pair = owner, settings, record, pair
        self.vad, self.vad_process = vad, vad.process
        self.require_voice(voiceprint, enrolled)
        self.windows, self.onset, self.prebuffer = Windows(), Onset(), wake.Prebuffer()
        self.recording: wake.Recording | None = None
        self.probe: Probe | None = None
        self.speech_windows, self.noise_after_windows = 0, None
        self.first_speech_at = clock()
        self.short_run: tuple[int, float] | None = None
        self.run_peak = -math.inf
        self.clips_being_judged = 0
        self.no_clip_pending = asyncio.Event()
        self.no_clip_pending.set()
        self.using_vad, self.using_voiceprint = asyncio.Lock(), asyncio.Lock()
        self.idle = IdleClock(idle_s, clock())
        self.mic_at = clock()
        self.handling_message = self.muted = self.closed = False

    @property
    def talk_over(self) -> bool:
        return talks_over(self.record, self.pair)

    @property
    def voice_auth(self) -> bool:
        return self.voiceprint is not None

    @property
    def holding_clip(self) -> bool:
        return not self.no_clip_pending.is_set()

    def require_voice(self, voiceprint: Voiceprint | None, enrolled: list[float] | None) -> None:
        self.voiceprint, self.enrolled = voiceprint, enrolled
        self.voiceprint_process = voiceprint.process if voiceprint else None

    async def stop_requiring_voice(self) -> None:
        async with self.using_voiceprint:
            voiceprint = self.voiceprint
            self.require_voice(None, None)
            if voiceprint is not None:
                await asyncio.to_thread(voiceprint.close)

    def audio_arrived(self) -> None:
        now = clock()
        gap = seconds_between(self.mic_at, now)
        if gap > MIC_GAP_LOGGED_S:
            log.info("call audio returned after %.1fs", gap)
        self.mic_at = now

    async def hear_chunk(self, chunk: np.ndarray) -> list[Began | Probing | Noise | Clip | Trouble]:
        self.audio_arrived()
        heard = []
        async with self.using_vad:
            if self.muted:
                return heard
            for window in self.windows.cut(chunk):
                try:
                    speech_p = await asyncio.to_thread(self.vad.speech, window)
                except EngineError as e:
                    return [*heard, Trouble(str(e))]
                trouble = engine_trouble(self.vad, self.vad_process)
                if trouble:
                    return [*heard, Trouble(trouble)]
                if self.muted:
                    break
                heard += self.take_in(window, speech_score(window, speech_p))
        return heard

    def take_in(self, window: np.ndarray, speech_p: float) -> list[Began | Probing | Noise | Clip]:
        now = clock()
        if self.recording is None:
            return self.listen_for_onset(window, speech_p, now)
        if speech_p >= wake.SPEECH_P:
            self.idle.active(now)
            self.speech_windows += 1
        if self.recording.fed(window, speech_p, now) is not None:
            clip = Clip(self.recording.samples(), self.recording, over_reply=self.probe is not None)
            self.forget_recording()
            self.clips_being_judged += 1
            return [clip]
        if self.probe is None:
            return []
        quiet_s = seconds_between(self.recording.last_speech_at, now)
        if self.noise_after_windows == self.speech_windows and quiet_enough_to_resume(quiet_s):
            return [Noise(self.recording)]
        if self.probe.due(quiet_s, now):
            return [Probing(self.recording.samples(), self.recording, self.speech_windows)]
        return []

    def listen_for_onset(self, window: np.ndarray, speech_p: float, now: float) -> list[Began]:
        self.prebuffer.push(window)
        began = self.onset.fed(speech_p)
        if self.onset.run == 1:
            self.first_speech_at, self.run_peak = now, -math.inf
        if not began:
            if self.onset.run and self.short_run is not None:
                self.run_peak = max(self.run_peak, level_dbfs(window))
                self.short_run = max(self.short_run, (self.onset.run, self.run_peak))
            return []
        self.short_run = None
        self.idle.active(now)
        self.recording = wake.Recording(now, self.settings.silence_s, self.settings.prespeech_s,
                                        self.prebuffer.take(), speech_started=True, last_speech_at=now)
        self.no_clip_pending.clear()
        return [Began(self.recording, self.first_speech_at)]

    def watch_for_talk_over(self) -> None:
        self.short_run = (0, -math.inf)

    def talk_over_missed(self) -> tuple[int, float] | None:
        if self.short_run is None:
            return None
        windows, peak = self.short_run
        return (windows * WINDOW_SAMPLES * 1000 // SAMPLE_RATE, peak) if windows >= NEAR_MISS_WINDOWS else None

    def probe_the_pause(self) -> None:
        self.probe, self.noise_after_windows = Probe(clock()), None

    def nothing_said_since(self, probing: Probing) -> bool:
        return self.recording is probing.recording and self.speech_windows == probing.speech_windows

    def judged_noise(self, probing: Probing) -> bool:
        self.noise_after_windows = probing.speech_windows
        return quiet_enough_to_resume(seconds_between(probing.recording.last_speech_at, clock()))

    def forget_recording(self) -> None:
        self.recording, self.probe, self.onset = None, None, Onset()

    def drop_clip(self) -> bool:
        dropped = self.recording is not None
        self.forget_recording()
        self.prebuffer.take()
        self.settle()
        return dropped

    def clip_judged(self) -> None:
        self.clips_being_judged -= 1
        self.settle()

    def settle(self) -> None:
        if self.recording is None and not self.clips_being_judged:
            self.no_clip_pending.set()

    def release_clips(self) -> None:
        self.drop_clip()
        self.no_clip_pending.set()

    def mute(self, on: bool) -> bool:
        self.muted = on
        return self.drop_clip()

    def ignore_audio(self) -> None:
        self.audio_arrived()
        self.drop_clip()

    async def check_voice(self, samples: np.ndarray) -> tuple[bool, str | None]:
        async with self.using_voiceprint:
            if self.closed:
                return False, None
            if self.voiceprint is None:
                return True, None
            try:
                vector = await asyncio.to_thread(self.voiceprint.embed, samples)
            except EngineError as e:
                return False, str(e)
            trouble = engine_trouble(self.voiceprint, self.voiceprint_process)
            if trouble:
                return False, trouble
            similarity = wake.cosine(vector, self.enrolled)
        accepted = similarity >= self.settings.voice_auth_threshold
        log.info("voice auth: similarity %.2f, %s", similarity, "accepted" if accepted else "refused")
        return accepted, None

    @contextlib.contextmanager
    def not_counting_as_mic_silence(self):
        began = clock()
        self.handling_message = True
        try:
            yield
        finally:
            self.handling_message = False
            self.mic_at += clock() - began

    def mic_dropped(self, now: float) -> bool:
        return not self.handling_message and now - self.mic_at >= MIC_SILENCE_S

    async def close(self) -> None:
        self.closed = True
        async with self.using_vad:
            await asyncio.to_thread(self.vad.close)
        async with self.using_voiceprint:
            if self.voiceprint is not None:
                await asyncio.to_thread(self.voiceprint.close)


def load_voice_check(settings: wake.Settings, home: Path) -> tuple[Voiceprint, list[float]]:
    enrolled = load_voiceprint(home, settings.voiceprint)
    if enrolled is None:
        raise Refused(f"voice authentication is on but no voiceprint is enrolled for {settings.voiceprint}; "
                      "run `orb voice enroll`")
    try:
        voiceprint = Voiceprint(lambda name: {"engine": name or settings.voiceprint}, home)
    except EngineError as e:
        raise Refused(f"the voiceprint engine did not load: {e}")
    if voiceprint.fallback_reason:
        voiceprint.close()
        raise Refused(f"the voiceprint engine did not load: {voiceprint.fallback_reason}")
    return voiceprint, enrolled


def detector_settings(section: dict | None) -> wake.Settings:
    try:
        return wake.settings({"model": "unused", **(section or {})})
    except wake.WakeConfigError as e:
        raise Refused(str(e))


def load(section: dict | None, idle_s: float, home: Path, owner, pair: Pair) -> Call:
    try:
        record = read_record(home)
    except ConfigError as e:
        raise Refused(str(e))
    settings = detector_settings(section)
    voiceprint, enrolled = load_voice_check(settings, home) if voice_auth_on(section, record) else (None, None)
    try:
        vad = load_vad(settings, home)
    except Refused:
        if voiceprint is not None:
            voiceprint.close()
        raise
    return Call(owner, settings, vad, voiceprint, enrolled, record, pair, idle_s)


def load_vad(settings: wake.Settings, home: Path) -> Vad:
    try:
        return Vad(lambda name: {"engine": name or settings.vad}, home)
    except EngineError as e:
        raise Refused(f"the vad engine did not load: {e}")


class EchoTest:
    def __init__(self, window, pair: Pair, vad: Vad):
        self.window, self.pair = window, pair
        self.vad, self.vad_process = vad, vad.process
        self.task: asyncio.Task | None = None
        self.ready = asyncio.Event()
        self.phase: str | None = None
        self.windows: Windows | None = None
        self.onset: Onset | None = None
        self.windows_heard, self.speech, self.trouble = 0, False, None
        self.levels: dict[str, float | None] = {}
        self.using_vad = asyncio.Lock()

    def begin(self, phase: str) -> None:
        self.phase, self.onset = phase, None
        self.ready.clear()

    def listen(self) -> None:
        self.windows, self.onset, self.windows_heard, self.speech = Windows(), Onset(), 0, False
        self.levels[self.phase] = None
        self.ready.set()

    def stop_listening(self) -> None:
        self.onset = None

    async def hear(self, chunk: np.ndarray) -> None:
        async with self.using_vad:
            onset = self.onset
            if onset is None:
                return
            for window in self.windows.cut(chunk):
                try:
                    speech_p = await asyncio.to_thread(self.vad.speech, window)
                except EngineError as e:
                    self.trouble = str(e)
                    return
                self.trouble = self.trouble or engine_trouble(self.vad, self.vad_process)
                if self.onset is not onset:
                    return
                self.windows_heard += 1
                score = speech_score(window, speech_p)
                if score >= wake.SPEECH_P:
                    loudest = self.levels[self.phase]
                    self.levels[self.phase] = level_dbfs(window) if loudest is None else max(loudest, level_dbfs(window))
                self.speech = onset.fed(score) or self.speech

    async def close(self) -> None:
        async with self.using_vad:
            await asyncio.to_thread(self.vad.close)


def load_echo_test(section: dict | None, home: Path, window, pair: Pair) -> EchoTest:
    return EchoTest(window, pair, load_vad(detector_settings(section), home))
