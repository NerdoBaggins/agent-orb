import json
from pathlib import Path

import pytest

from orb.call import Pair, Record
from orb.calling import read_record, write_record
from orb.config import ConfigError
from orb.state import config_root


def record_path(home):
    return config_root(home) / "call.json"


def holding(content: bytes):
    return lambda path: path.write_bytes(content)


def holding_json(data):
    return holding(json.dumps(data).encode("utf-8"))


def test_the_machine_record_starts_with_nothing_passed_or_answered_and_reads_back_what_is_written(tmp_path):
    assert read_record(tmp_path) == Record(voice_auth=None, echo_passed=())
    pairs = (Pair(input="Built-in Microphone", output="Built-in Speakers"), Pair(input="Headset", output="Headphones"))
    listed = [{"input": "Built-in Microphone", "output": "Built-in Speakers"}, {"input": "Headset", "output": "Headphones"}]

    write_record(tmp_path, Record(voice_auth=None, echo_passed=pairs))
    assert json.loads(record_path(tmp_path).read_text(encoding="utf-8")) == {"echo_passed": listed}
    assert read_record(tmp_path) == Record(voice_auth=None, echo_passed=pairs)

    write_record(tmp_path, Record(voice_auth=False, echo_passed=pairs))
    assert json.loads(record_path(tmp_path).read_text(encoding="utf-8")) == {"voice_auth": False, "echo_passed": listed}
    assert read_record(tmp_path) == Record(voice_auth=False, echo_passed=pairs)

    holding_json({"voice_auth": True})(record_path(tmp_path))
    assert read_record(tmp_path) == Record(voice_auth=True, echo_passed=())


@pytest.mark.parametrize("damage", [
    pytest.param(holding(b"{nope"), id="not-json"),
    pytest.param(holding(b""), id="empty-file"),
    pytest.param(holding(b"\xff\xfe\x00"), id="not-utf8"),
    pytest.param(Path.mkdir, id="cannot-be-read"),
    pytest.param(holding_json([]), id="not-an-object"),
    pytest.param(holding_json({"voice_auth": "false"}), id="voice-auth-a-string"),
    pytest.param(holding_json({"voice_auth": 0}), id="voice-auth-a-number"),
    pytest.param(holding_json({"voice_auth": None}), id="voice-auth-null"),
    pytest.param(holding_json({"echo_passed": {}}), id="passed-not-a-list"),
    pytest.param(holding_json({"echo_passed": ["Built-in"]}), id="pair-not-an-object"),
    pytest.param(holding_json({"echo_passed": [{"output": "Speakers"}]}), id="input-missing"),
    pytest.param(holding_json({"echo_passed": [{"input": "Mic"}]}), id="output-missing"),
    pytest.param(holding_json({"echo_passed": [{"input": 1, "output": "Speakers"}]}), id="input-a-number"),
    pytest.param(holding_json({"echo_passed": [{"input": "Mic", "output": None}]}), id="output-null"),
    pytest.param(holding_json({"echo_passed": [{"input": "", "output": "Speakers"}]}), id="input-empty"),
    pytest.param(holding_json({"echo_passed": [{"input": "Mic", "output": ""}]}), id="output-empty"),
])
def test_a_damaged_machine_record_is_an_error_naming_the_file(tmp_path, damage):
    path = record_path(tmp_path)
    path.parent.mkdir(parents=True)
    damage(path)
    with pytest.raises(ConfigError) as e:
        read_record(tmp_path)
    assert str(path) in str(e.value)
