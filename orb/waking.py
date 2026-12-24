"""The wake word in one orb: its engines, the trigger, the prebuffer, the recording that follows a firing or
follow-up speech, and the voiceprint check. The server feeds it frames and acts on what it answers."""
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from orb import wake
from orb.pages import plain_name
from orb.engines import EngineError, Vad, Voiceprint, Wake, unreported
from orb.finite import is_finite
from orb.state import config_root, write_json
from orb.wake import FollowUp, Health, Prebuffer, Recording, Settings, Trigger

AFRESH_FRAME_SAMPLES = 1280
AFRESH_FRAMES = 25
DEFAULT_DEVICE_PREFIX = "Default - "
SERVER_CAPTURE_MIC = "server capture"
CHANGING_VOICEPRINTS = threading.Lock()
log = logging.getLogger("orb")


@dataclass(frozen=True)
class Enrolled:
    mic: str
    made: str
    vector: list[float]


class NotListed(LookupError):
    pass


class LastKept(RuntimeError):
    pass


def mic_name(mic: str) -> str:
    return mic.removeprefix(DEFAULT_DEVICE_PREFIX) or "unknown microphone"


def voiceprint_path(home: Path, engine: str) -> Path:
    if not plain_name(engine):
        raise ValueError(f"voiceprint engine name {engine!r} is not a plain folder name")
    return config_root(home) / "voiceprint" / f"{engine}.json"


def written_entries(path: Path) -> list:
    """Every entry the file holds, usable or not, so that a rewrite keeps them all."""
    try:
        written_at = path.stat().st_mtime
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    if "voiceprints" in data:
        return data["voiceprints"] if isinstance(data["voiceprints"], list) else []
    if "vector" not in data:
        return []
    made = datetime.fromtimestamp(written_at).astimezone().isoformat(timespec="seconds")
    return [{"mic": "", "made": made, "vector": data["vector"]}]


def entry_mic(entry):
    return entry.get("mic") if isinstance(entry, dict) else None


def usable(entry) -> Enrolled | None:
    if not isinstance(entry, dict):
        return None
    mic, made, vector = entry.get("mic"), entry.get("made"), entry.get("vector")
    if not (isinstance(mic, str) and isinstance(made, str)):
        return None
    if not (isinstance(vector, list) and vector and all(is_finite(value) for value in vector)):
        return None
    return Enrolled(mic, made, vector)


def load_voiceprints(home: Path, engine: str) -> list[Enrolled]:
    if not (isinstance(engine, str) and plain_name(engine)):
        return []
    read = (usable(entry) for entry in written_entries(voiceprint_path(home, engine)))
    return sorted((entry for entry in read if entry), key=lambda entry: mic_name(entry.mic).casefold())


def write_entries(path: Path, engine: str, entries: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {"engine": engine, "voiceprints": entries})


def save_voiceprint(home: Path, engine: str, mic: str, vector: list[float]) -> Path:
    path = voiceprint_path(home, engine)
    with CHANGING_VOICEPRINTS:
        others = [entry for entry in written_entries(path) if entry_mic(entry) != mic]
        made = datetime.now().astimezone().isoformat(timespec="seconds")
        write_entries(path, engine, [*others, {"mic": mic, "made": made, "vector": vector}])
    return path


def delete_voiceprint(home: Path, engine: str, mic: str, fewest: int = 0) -> None:
    """Raises NotListed for a microphone with no voiceprint, and LastKept rather than leave fewer than `fewest`."""
    with CHANGING_VOICEPRINTS:
        if not any(entry.mic == mic for entry in load_voiceprints(home, engine)):
            raise NotListed(mic)
        path = voiceprint_path(home, engine)
        others = [entry for entry in written_entries(path) if entry_mic(entry) != mic]
        if sum(usable(entry) is not None for entry in others) < fewest:
            raise LastKept(mic)
        write_entries(path, engine, others)


def match_voice(home: Path, engine: str, vector, threshold: float) -> tuple[bool, float]:
    """Scores a clip's vector against every voiceprint in the file as it is now; the best one decides."""
    scored = [(wake.cosine(vector, entry.vector), entry.mic) for entry in load_voiceprints(home, engine)
              if len(entry.vector) == len(vector)]
    if not scored:
        log.info("voice auth: no usable voiceprint, refused")
        return False, 0.0
    similarity, mic = max(scored)
    accepted = similarity >= threshold
    log.info("voice auth: similarity %.2f with the voiceprint of %s, %s", similarity, mic_name(mic),
             "accepted" if accepted else "refused")
    return accepted, similarity


class WakeOff(RuntimeError):
    """Why the wake word is off for this session."""


class Waker:
    def __init__(self, settings: Settings, wake_engine: Wake, vad: Vad, voiceprint: Voiceprint | None, home: Path):
        self.settings, self.home = settings, home
        self.wake, self.vad, self.voiceprint = wake_engine, vad, voiceprint
        self.trigger = Trigger(settings.threshold)
        self.prebuffer = Prebuffer()
        self.follow_up = FollowUp(settings.follow_up_s)
        self.recording: Recording | None = None
        self.health = Health(time.monotonic())

    @property
    def phrase(self) -> str:
        return self.settings.phrase

    def describe(self) -> dict:
        return {"phrase": self.phrase, "model": self.settings.model, "voice_auth": self.settings.voice_auth, "reason": None}

    # ---- frames while the orb is idle ----

    def hear(self, frame: np.ndarray) -> float:
        """Every frame goes through the wake engine, whatever the orb is doing: the model keeps a window of recent
        audio, and one that stopped at the wake phrase would fire again on the first frame after the reply."""
        self.prebuffer.push(frame)
        started = time.monotonic()
        score = self.wake.score(frame)
        self.health.heard(score, float(np.abs(frame).max(initial=0.0)), time.monotonic() - started)
        return score

    def busy_frame(self, frame: np.ndarray) -> None:
        """A frame while the orb is not idle: heard, never acted on."""
        self.hear(frame)
        self.trigger.run = 0

    def start_afresh(self) -> None:
        silence = np.zeros(AFRESH_FRAME_SAMPLES, dtype=np.float32)
        for _ in range(AFRESH_FRAMES):
            self.busy_frame(silence)
        self.prebuffer.take()
        self.health.reset(time.monotonic())

    def idle_frame(self, frame: np.ndarray, now: float) -> str | None:
        """"follow_up" on speech while the follow-up window is open, else "fired" on the wake word, else None.
        Inside the window the VAD alone decides: the wake phrase, spoken there, is speech like any other and is
        stripped from the transcript. Engine calls happen here, so call it off the event loop."""
        score = self.hear(frame)
        if self.follow_up.is_open(now):
            if self.vad.speech(frame) >= wake.SPEECH_P:
                self.follow_up.close()
                self.begin(now, speech_started=True)
                return "follow_up"
            return None
        if self.trigger.fed(score, now):
            self.begin(now)
            return "fired"
        return None

    def begin(self, now: float, speech_started: bool = False) -> None:
        self.recording = Recording(now, self.settings.silence_s, self.settings.prespeech_s, self.prebuffer.take(),
                                   speech_started, now if speech_started else 0.0)

    def recording_frame(self, frame: np.ndarray, now: float) -> str | None:
        """None while it goes on, "ended" when the clip is complete, "nothing" when no speech came."""
        self.hear(frame)
        return self.recording.fed(frame, self.vad.speech(frame), now)

    def take(self) -> np.ndarray:
        samples, self.recording = self.recording.samples(), None
        return samples

    def cancel(self) -> None:
        self.recording = None

    # ---- who spoke ----

    def authorized(self, samples: np.ndarray) -> tuple[bool, float | None]:
        if not self.settings.voice_auth:
            return True, None
        return match_voice(self.home, self.settings.voiceprint, self.voiceprint.embed(samples),
                           self.settings.voice_auth_threshold)

    def strip(self, text: str) -> str:
        return wake.strip_phrase(text, self.phrase)

    def close(self) -> None:
        for engine in (self.wake, self.vad, self.voiceprint):
            if engine is not None:
                engine.close()


def build(section: dict | None, home: Path, env=None, report=unreported) -> Waker | None:
    """The waker for a config, or None when `wake` is absent. Raises WakeOff, naming why, when the settings, an
    engine, or the voiceprint keep it from running."""
    if section is None:
        return None
    try:
        settings = wake.settings(section)
    except wake.WakeConfigError as e:
        raise WakeOff(str(e))
    kwargs = {"report": report} | ({} if env is None else {"env": env})
    if settings.voice_auth and not load_voiceprints(home, settings.voiceprint):
        raise WakeOff(f"voice_auth is on but no voiceprint is enrolled for {settings.voiceprint}; "
                      "add one in the settings, under Calls")
    own = {k: v for k, v in section.items() if k not in wake.DEFAULTS}
    try:
        wake_engine = Wake(lambda name: {**own, "engine": name or settings.engine, "model": settings.model}, home, **kwargs)
        vad = Vad(lambda name: {"engine": name or settings.vad}, home, **kwargs)
        voiceprint = Voiceprint(lambda name: {"engine": name or settings.voiceprint}, home, **kwargs) if settings.voice_auth else None
    except EngineError as e:
        raise WakeOff(str(e))
    return Waker(settings, wake_engine, vad, voiceprint, home)
