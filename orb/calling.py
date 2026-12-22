import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from orb import wake
from orb.call import IdleClock, Onset, Pair, Record, Windows, engine_trouble, record_data, record_from, talks_over
from orb.config import ConfigError
from orb.engines import EngineError, Vad, Voiceprint
from orb.state import config_root, write_json
from orb.waking import load_voiceprint

MIC_SILENCE_S = 3.0
TICK_S = 0.25
clock = time.monotonic
log = logging.getLogger("orb")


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


def voice_auth_shown(section: dict | None, home: Path) -> bool:
    try:
        record = read_record(home)
    except ConfigError:
        return True
    return (section or {}).get("voice_auth") is True or record.voice_auth is True


class Refused(Exception):
    pass


@dataclass
class Began:
    pass


@dataclass
class Clip:
    samples: np.ndarray
    began_at: float


@dataclass
class Trouble:
    why: str


class Call:
    def __init__(self, owner, settings: wake.Settings, vad: Vad, voiceprint: Voiceprint | None,
                 enrolled: list[float] | None, talk_over: bool, idle_s: float):
        self.owner, self.settings, self.talk_over, self.enrolled = owner, settings, talk_over, enrolled
        self.vad, self.voiceprint = vad, voiceprint
        self.vad_process = vad.process
        self.voiceprint_process = voiceprint.process if voiceprint else None
        self.windows, self.onset, self.prebuffer = Windows(), Onset(), wake.Prebuffer()
        self.recording: wake.Recording | None = None
        self.clips_being_judged = 0
        self.no_clip_pending = asyncio.Event()
        self.no_clip_pending.set()
        self.using_engines = asyncio.Lock()
        self.idle = IdleClock(idle_s, clock())
        self.mic_at = clock()
        self.handling_message = self.muted = self.closed = False

    @property
    def voice_auth(self) -> bool:
        return self.voiceprint is not None

    @property
    def holding_clip(self) -> bool:
        return not self.no_clip_pending.is_set()

    async def hear_chunk(self, chunk: np.ndarray) -> list[Began | Clip | Trouble]:
        self.mic_at = clock()
        heard = []
        async with self.using_engines:
            if self.closed or self.muted:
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
                heard += self.take_in(window, speech_p)
        return heard

    def take_in(self, window: np.ndarray, speech_p: float) -> list[Began | Clip]:
        now = clock()
        if self.recording is None:
            self.prebuffer.push(window)
            if not self.onset.fed(speech_p):
                return []
            self.idle.active(now)
            self.recording = wake.Recording(now, self.settings.silence_s, self.settings.prespeech_s,
                                            self.prebuffer.take(), speech_started=True, last_speech_at=now)
            self.no_clip_pending.clear()
            return [Began()]
        if speech_p >= wake.SPEECH_P:
            self.idle.active(now)
        if self.recording.fed(window, speech_p, now) is None:
            return []
        clip = Clip(self.recording.samples(), self.recording.started_at)
        self.recording, self.onset = None, Onset()
        self.clips_being_judged += 1
        return [clip]

    def drop_clip(self) -> bool:
        dropped = self.recording is not None
        self.recording, self.onset = None, Onset()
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
        self.mic_at = clock()
        self.drop_clip()

    async def check_voice(self, samples: np.ndarray) -> tuple[bool, str | None]:
        if self.voiceprint is None:
            return True, None
        async with self.using_engines:
            if self.closed:
                return False, None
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
        async with self.using_engines:
            self.closed = True
            for engine in (self.vad, self.voiceprint):
                if engine is not None:
                    await asyncio.to_thread(engine.close)


def load(section: dict | None, idle_s: float, home: Path, owner, pair: Pair) -> Call:
    try:
        record = read_record(home)
        settings = wake.settings({"model": "unused", **(section or {})})
    except (ConfigError, wake.WakeConfigError) as e:
        raise Refused(str(e))
    voice_auth = settings.voice_auth or record.voice_auth is True
    enrolled = load_voiceprint(home, settings.voiceprint) if voice_auth else None
    if voice_auth and enrolled is None:
        raise Refused(f"voice authentication is on but no voiceprint is enrolled for {settings.voiceprint}; "
                      "run `orb voice enroll`")
    try:
        vad = Vad(lambda name: {"engine": name or settings.vad}, home)
    except EngineError as e:
        raise Refused(f"the vad engine did not load: {e}")
    voiceprint = None
    if voice_auth:
        try:
            voiceprint = Voiceprint(lambda name: {"engine": name or settings.voiceprint}, home)
        except EngineError as e:
            vad.close()
            raise Refused(f"the voiceprint engine did not load: {e}")
        if voiceprint.fallback_reason:
            vad.close()
            voiceprint.close()
            raise Refused(f"the voiceprint engine did not load: {voiceprint.fallback_reason}")
    return Call(owner, settings, vad, voiceprint, enrolled, talks_over(record, pair), idle_s)
