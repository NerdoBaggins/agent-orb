import math
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from enum import Enum, auto

import numpy as np

from orb.audio import SAMPLE_RATE
from orb.engines import Engine
from orb.wake import SPEECH_P

WINDOW_SAMPLES = 480
ONSET_WINDOWS = 5
NEAR_MISS_WINDOWS = 2
SPEECH_FLOOR_DBFS = -70.0
PROBE_QUIET_S = 0.3
PROBE_AFTER_S = 0.8
RESUME_QUIET_S = 0.15
WORKING_EVERY_S = 8.0
REMIND_AFTER_S = 60.0
ECHO_HEARD_SHARE = 0.8
ECHO_MIN_WORDS = 3
ECHO_MATCH_PERCENT = 70
ECHO_PARTIAL_MIN_WORDS = 8
LATE_ECHO_S = 1.0
NOT_WORDS = frozenset({"uh", "um", "hum", "hmm"})
ACKNOWLEDGEMENTS = re.compile(r"okay|ok|yeah|right|m+h+m+|u+hh+u+h+")
STOP_COMMAND = re.compile(r"(stop)+|cancel")
STOP_WORDS = frozenset({"stop", "cancel"})
END_COMMANDS = frozenset({"endcall", "endthecall", "hangup", "andcall", "andthecall", "endcoal", "andcoal", "andcool",
                          "endcool"})
ECHO_PASSAGE = ("The tide comes in slowly across the bay, and the small boats turn to face it. "
                "By noon the water is high, the gulls have settled, and the harbour is quiet again.")
ECHO_TOO_QUIET = ("too quiet to tell: the microphone did not hear the passage even without echo cancellation. "
                  "Turn the speaker up and run the test again; nothing was changed.")
ECHO_PAIR_CHANGED = "the microphone or the speaker changed, so nothing was recorded; run the test again."
ECHO_HEARD = ("echo came through: the microphone still heard the orb with echo cancellation on, so on this microphone "
              "and speaker it listens only between replies. Headphones usually fix this.")


@dataclass(frozen=True)
class Pair:
    input: str
    output: str


@dataclass(frozen=True)
class Record:
    voice_auth: bool | None
    echo_passed: tuple[Pair, ...]


def pair_from(data) -> Pair:
    if not isinstance(data, dict):
        raise ValueError("each echo_passed entry must be an object")
    labels = {key: data.get(key) for key in ("input", "output")}
    for key, label in labels.items():
        if not isinstance(label, str) or not label:
            raise ValueError(f"each echo_passed entry needs a non-empty {key} label")
    return Pair(**labels)


def record_from(data) -> Record:
    if not isinstance(data, dict):
        raise ValueError("it must hold a JSON object")
    if "voice_auth" in data and not isinstance(data["voice_auth"], bool):
        raise ValueError("voice_auth must be true or false")
    passed = data.get("echo_passed", [])
    if not isinstance(passed, list):
        raise ValueError("echo_passed must be a list")
    return Record(data.get("voice_auth"), tuple(map(pair_from, passed)))


def record_data(record: Record) -> dict:
    answered = {} if record.voice_auth is None else {"voice_auth": record.voice_auth}
    return {**answered, "echo_passed": [asdict(pair) for pair in record.echo_passed]}


def heard_enough(windows_heard: int, passage_s: float) -> bool:
    return windows_heard * WINDOW_SAMPLES >= ECHO_HEARD_SHARE * passage_s * SAMPLE_RATE


def talks_over(record: Record, pair: Pair) -> bool:
    return pair in record.echo_passed


def with_echo_result(record: Record, pair: Pair, passed: bool) -> Record:
    if not passed:
        kept = tuple(other for other in record.echo_passed if other != pair)
    elif pair in record.echo_passed:
        kept = record.echo_passed
    else:
        kept = (*record.echo_passed, pair)
    return replace(record, echo_passed=kept)


class Windows:
    def __init__(self):
        self.rest = np.zeros(0, dtype=np.float32)

    def cut(self, chunk: np.ndarray) -> list[np.ndarray]:
        audio = np.concatenate([self.rest, chunk])
        whole = audio.size - audio.size % WINDOW_SAMPLES
        self.rest = audio[whole:]
        return [audio[start:start + WINDOW_SAMPLES] for start in range(0, whole, WINDOW_SAMPLES)]


def level_dbfs(window: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(np.square(window, dtype=np.float64))))
    return 20 * math.log10(rms) if rms else -math.inf


def speech_score(window: np.ndarray, detected_p: float) -> float:
    return detected_p if level_dbfs(window) >= SPEECH_FLOOR_DBFS else 0.0


def loudest_speech(levels: dict[str, float | None]) -> str:
    said = ", ".join(f"{passage} {'none' if level is None else f'{level:.0f} dBFS'}" for passage, level in levels.items())
    return said or "no passage played"


class Onset:
    def __init__(self):
        self.run = 0

    def fed(self, speech_p: float) -> bool:
        self.run = self.run + 1 if speech_p >= SPEECH_P else 0
        return self.run == ONSET_WINDOWS


class Verdict(Enum):
    NO_WORDS = auto()
    ECHO = auto()
    ACKNOWLEDGEMENT = auto()
    STOP = auto()
    END_CALL = auto()
    SPEECH = auto()
    REFUSED = auto()
    REFUSED_STOP = auto()


def words_of(text: str) -> list[str]:
    return re.findall(r"\w+", re.sub(r"['’]", "", text.casefold()))


def verdict(text: str, sentences: Sequence[str], playing: int) -> Verdict:
    words = words_of(text)
    if NOT_WORDS.issuperset(words):
        return Verdict.NO_WORDS
    utterance = "".join(words)
    if STOP_COMMAND.fullmatch(utterance):
        return Verdict.STOP
    if utterance in END_COMMANDS:
        return Verdict.END_CALL
    if is_echo(text, sentences, playing):
        return Verdict.ECHO
    if ACKNOWLEDGEMENTS.fullmatch(utterance):
        return Verdict.ACKNOWLEDGEMENT
    return Verdict.SPEECH


def refused_over_a_reply(text: str, sentences: Sequence[str], playing: int) -> Verdict:
    first = max(playing - 1, 0) if playing < len(sentences) else 0
    being_said = words_of(" ".join(sentences[first:playing + 1]))
    asked = (STOP_WORDS & set(words_of(text))) - set(being_said)
    return Verdict.REFUSED_STOP if asked else Verdict.REFUSED


def prompts_while_silent(judged: Verdict, since_reply_s: float) -> bool:
    if judged is Verdict.ECHO:
        return since_reply_s >= LATE_ECHO_S
    return judged in (Verdict.ACKNOWLEDGEMENT, Verdict.SPEECH)


def reply_carries_on(judged: Verdict) -> bool:
    return judged in (Verdict.NO_WORDS, Verdict.ECHO, Verdict.ACKNOWLEDGEMENT)


def words_in_order(heard: list[str], run: list[str]) -> int:
    longest = [0] * (len(run) + 1)
    for word in heard:
        diagonal = 0
        for at, other in enumerate(run, 1):
            diagonal, longest[at] = longest[at], diagonal + 1 if word == other else max(longest[at], longest[at - 1])
    return longest[-1]


def is_echo(text: str, sentences: Sequence[str], playing: int) -> bool:
    heard = words_of(text)
    if heard in [words_of(sentence) for sentence in sentences]:
        return True
    if len(heard) < ECHO_MIN_WORDS:
        return False
    played = words_of(" ".join(sentences[:playing + 1]))
    percent = ECHO_MATCH_PERCENT if len(heard) >= ECHO_PARTIAL_MIN_WORDS else 100
    return any(100 * words_in_order(heard, played[start:start + len(heard)]) >= percent * len(heard)
               for start in range(len(played)))


class Probe:
    def __init__(self, paused_at: float):
        self.paused_at = paused_at
        self.probed = False
        self.quiet_probed = False

    def due(self, quiet_s: float, now: float) -> bool:
        quiet = quiet_s >= PROBE_QUIET_S
        self.quiet_probed = self.quiet_probed and quiet
        overdue = not self.probed and round(now - self.paused_at, 6) >= PROBE_AFTER_S
        if not (overdue or quiet and not self.quiet_probed):
            return False
        self.probed, self.quiet_probed = True, quiet
        return True


def asks_for_a_call(text: str) -> bool:
    return "".join(words_of(text)) == "startacall"


def start_notice(talk_over: bool, voice_auth: bool) -> str | None:
    warnings = []
    if not talk_over:
        warnings.append("On this device I listen only between replies.")
    if not voice_auth:
        warnings.append("Anyone in the room can give me prompts.")
    return " ".join(warnings) or None


NO_VOICEPRINT_HERE = ("This microphone has no voiceprint, so I may not recognize you. "
                      "Add one in the settings, under Calls.")


def voiceprint_notice(mic: str, enrolled_mics: set[str]) -> str | None:
    return NO_VOICEPRINT_HERE if mic and mic not in enrolled_mics else None


def quiet_enough_to_resume(quiet_s: float) -> bool:
    return quiet_s >= RESUME_QUIET_S


class WorkingPulse:
    """When to sound that the agent is still at work: after WORKING_EVERY_S of it with nothing else to hear, and again
    after each further such stretch."""

    def __init__(self, now: float):
        self.quiet_since = now

    def due(self, working_quietly: bool, now: float) -> bool:
        due = working_quietly and round(now - self.quiet_since, 6) >= WORKING_EVERY_S
        if due or not working_quietly:
            self.quiet_since = now
        return due


class PromptNews(Enum):
    ASKED = auto()
    MAYBE_WAITING = auto()


class PromptWatch:
    """When to tell of the permission prompt the agent is stopped on: as it is put, and again after REMIND_AFTER_S, then
    after twice as long each time. Nothing reports an approval, so a prompt this call did not see put, like every
    reminder, is only maybe waiting."""

    def __init__(self):
        self.looked = False
        self.told_of = None
        self.wait_s = self.remind_at = 0.0

    def news(self, asked_at, now: float) -> PromptNews | None:
        seen_put, self.looked = self.looked, True
        if asked_at is None:
            return None
        if asked_at != self.told_of:
            self.told_of, self.wait_s = asked_at, REMIND_AFTER_S
            self.remind_at = now + self.wait_s
            return PromptNews.ASKED if seen_put else PromptNews.MAYBE_WAITING
        if now < self.remind_at:
            return None
        self.wait_s *= 2
        self.remind_at = now + self.wait_s
        return PromptNews.MAYBE_WAITING


RUN_A_COMMAND = ("need", "your permission to run a command")
CHANGE_A_FILE = ("need", "your permission to change a file")
USE_A_TOOL = ("need", "your permission to use a tool")
ASKS = {"AskUserQuestion": ("have", "a question for you"), "ExitPlanMode": ("have", "a plan for you to approve"),
        "Bash": RUN_A_COMMAND, "PowerShell": RUN_A_COMMAND,
        "Edit": CHANGE_A_FILE, "Write": CHANGE_A_FILE, "NotebookEdit": CHANGE_A_FILE}


def prompt_notice(news: PromptNews, agent: str, tool: str) -> str:
    verb, what = ASKS.get(tool, USE_A_TOOL)
    if news is PromptNews.MAYBE_WAITING:
        return f"{agent} may still {verb} {what}. Check the screen."
    return f"{agent} { {'have': 'has', 'need': 'needs'}[verb]} {what}. Answer on the screen."


class IdleClock:
    def __init__(self, idle_s: float, now: float):
        self.idle_s = idle_s
        self.last_active = now

    def active(self, now: float) -> None:
        self.last_active = now

    def expired(self, now: float) -> bool:
        return now - self.last_active >= self.idle_s


def engine_trouble(engine: Engine, started) -> str | None:
    if engine.failure:
        return engine.failure
    if engine.process is not started:
        return f"the {engine.kind} engine restarted"
    return None
