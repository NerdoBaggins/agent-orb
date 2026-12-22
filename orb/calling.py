import asyncio
import contextlib
import json
import time
from pathlib import Path

from orb import wake
from orb.call import IdleClock, Onset, Pair, Record, Windows, engine_trouble, record_data, record_from, talks_over
from orb.config import ConfigError
from orb.engines import EngineError, Vad, Voiceprint
from orb.state import config_root, write_json
from orb.waking import load_voiceprint

MIC_SILENCE_S = 3.0
TICK_S = 0.25
clock = time.monotonic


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


class Call:
    def __init__(self, owner, vad: Vad, voiceprint: Voiceprint | None, talk_over: bool, idle_s: float):
        self.owner, self.vad, self.voiceprint, self.talk_over = owner, vad, voiceprint, talk_over
        self.vad_process = vad.process
        self.windows, self.onset = Windows(), Onset()
        self.using_engines = asyncio.Lock()
        self.idle = IdleClock(idle_s, clock())
        self.mic_at = clock()
        self.handling_message = False

    @property
    def voice_auth(self) -> bool:
        return self.voiceprint is not None

    async def hear_and_report_trouble(self, chunk) -> str | None:
        self.mic_at = clock()
        async with self.using_engines:
            for window in self.windows.cut(chunk):
                try:
                    speech_p = await asyncio.to_thread(self.vad.speech, window)
                except EngineError as e:
                    return str(e)
                trouble = engine_trouble(self.vad, self.vad_process)
                if trouble:
                    return trouble
                self.onset.fed(speech_p)
                if self.onset.sustained:
                    self.idle.active(clock())
        return None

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
    if voice_auth and load_voiceprint(home, settings.voiceprint) is None:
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
    return Call(owner, vad, voiceprint, talks_over(record, pair), idle_s)
