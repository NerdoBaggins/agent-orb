from dataclasses import asdict, dataclass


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
