import json
import os
import sys
from pathlib import Path

import pytest

from orb import background, doctor, engine_client, engines
from orb.copilot import CopilotLink
from orb import capture as capture_module
from orb.doctor import Check, check_capture, report
from orb.doctor import run as run_doctor
from orb.engines import EngineError, Manifest
from orb.test_engine_shared import FAST, home, launcher, lines_of, running, spawner, stt, uv_dirs  # noqa: F401  (fixtures)


def run(repo, home, engines=True):
    return run_doctor(repo, home, engines, spawner())


def test_run_covers_tools_browser_config_skin_links_and_engines(tmp_path, home):
    repo = tmp_path / "repo"
    repo.mkdir()
    (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"stt": {"engine": "fake"}, "tts": {"engine": "fake"}, "skin": "nope"}), encoding="utf-8")
    names = [c.name for c in run(repo, home)]
    assert names == ["uv", "node", "browser", "config", "skin", "theme", "theme speech", "panel actions", "widgets", "claude channel", "copilot door", "claude notices", "engine host", "engine protocol", "stt engine", "tts engine"]
    by = {c.name: c for c in run(repo, home)}
    assert by["skin"].ok is False and "no skin named 'nope'" in by["skin"].detail
    assert by["claude channel"].ok is False and "dangerously-load-development-channels" in by["claude channel"].detail
    assert by["copilot door"].ok is False and "agent-orb plugin" in by["copilot door"].detail
    assert by["stt engine"].ok and by["tts engine"].ok


def test_report_fails_when_no_agent_answers_or_a_hard_check_fails(capsys):
    assert report([Check("uv", True, "x"), Check("claude channel", False, "n"), Check("copilot door", False, "n")]) == 1
    assert report([Check("uv", True, "x"), Check("claude channel", True, "y")]) == 0
    assert report([Check("browser", False, "none"), Check("claude channel", True, "y")]) == 1
    out = capsys.readouterr().out
    assert "FAIL browser" in out and "ok   uv" in out


def test_one_agent_link_answering_passes_the_run_though_the_other_fails():
    assert report([Check("uv", True, "x"), Check("claude channel", True, "y"), Check("copilot door", False, "n")]) == 0


def test_a_claude_code_notice_wording_change_is_a_warning_that_does_not_fail_the_run(capsys):
    assert report([Check("uv", True, "x"), Check("claude channel", True, "y"), Check("claude notices", False, "reworded")]) == 0
    assert "warn claude notices" in capsys.readouterr().out


def test_config_error_is_a_failing_check(tmp_path):
    repo, home = tmp_path / "repo", tmp_path / "home"
    (repo / ".orb").mkdir(parents=True)
    (repo / ".orb" / "config.json").write_text(json.dumps({"api_key": "x"}), encoding="utf-8")
    checks = run(repo, home)
    assert checks[-1].name == "config" and not checks[-1].ok and "credentials" in checks[-1].detail


def test_wake_checks_cover_the_engines_and_the_voiceprint(tmp_path, home):
    repo = tmp_path / "repo"
    repo.mkdir(), (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({
        "stt": {"engine": "fake"}, "tts": {"engine": "fake"},
        "wake": {"engine": "fake", "model": "hey_test", "vad": "fake", "voiceprint": "fake", "voice_auth": True}}), encoding="utf-8")
    by = {c.name: c for c in run(repo, home)}
    assert by["wake engine"].ok and by["vad engine"].ok and by["voiceprint engine"].ok
    assert by["voiceprint"].ok is False and "orb voice enroll" in by["voiceprint"].detail
    from orb.waking import save_voiceprint
    save_voiceprint(home, "fake", "Desk mic", [1.0, 0.0])
    assert {c.name: c for c in run(repo, home, engines=False)}["voiceprint"].ok


def test_the_voiceprint_check_names_how_many_are_enrolled_and_their_microphones(tmp_path, home):
    from orb.waking import save_voiceprint
    repo = tmp_path / "repo"
    repo.mkdir(), (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({
        "stt": {"engine": "fake"}, "tts": {"engine": "fake"},
        "wake": {"engine": "fake", "model": "hey_test", "vad": "fake", "voiceprint": "fake", "voice_auth": True}}), encoding="utf-8")
    for mic in ("studio", "Default - Glasses"):
        save_voiceprint(home, "fake", mic, [1.0, 0.0])

    detail = {c.name: c for c in run(repo, home)}["voiceprint"].detail

    assert detail == "2 enrolled for fake: Glasses, studio"


def test_bad_wake_settings_are_one_failing_check(tmp_path, monkeypatch):
    repo, home = tmp_path / "repo", tmp_path / "home"
    repo.mkdir(), (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"wake": {"model": "hey_test", "threshold": "x"}}), encoding="utf-8")
    by = {c.name: c for c in run(repo, home, engines=False)}
    assert by["wake word"].ok is False and "wake.threshold" in by["wake word"].detail


def test_a_theme_in_the_users_theme_dirs_is_a_passing_check(tmp_path):
    repo, home, mine = tmp_path / "repo", tmp_path / "home", tmp_path / "synced"
    repo.mkdir()
    (mine / "jarvis").mkdir(parents=True)
    (mine / "jarvis" / "theme.json").write_text(json.dumps({"name": "jarvis", "version": "1"}), encoding="utf-8")
    (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"theme": "jarvis", "theme_dirs": [str(mine)]}), encoding="utf-8")
    by = {c.name: c for c in run(repo, home, engines=False)}
    assert by["theme"].ok and by["theme"].detail == "jarvis 1"


def test_a_skin_in_the_users_skin_dirs_is_a_passing_check(tmp_path):
    repo, home, mine = tmp_path / "repo", tmp_path / "home", tmp_path / "synced"
    repo.mkdir()
    (mine / "neb").mkdir(parents=True)
    (mine / "neb" / "skin.json").write_text(json.dumps({"name": "neb", "version": "1"}), encoding="utf-8")
    (mine / "neb" / "skin.js").write_text("window.orbSkin = {draw(){}}", encoding="utf-8")
    (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"skin": "neb", "skin_dirs": [str(mine)]}), encoding="utf-8")
    by = {c.name: c for c in run(repo, home, engines=False)}
    assert by["skin"].ok and by["skin"].detail == "neb 1"


def test_a_theme_naming_a_speech_engine_that_is_not_installed_is_a_failing_check(tmp_path):
    repo, home, mine = tmp_path / "repo", tmp_path / "home", tmp_path / "synced"
    repo.mkdir()
    (mine / "jarvis").mkdir(parents=True)
    (mine / "jarvis" / "theme.json").write_text(json.dumps({"name": "jarvis", "version": "1", "tts": {"engine": "voxtral"}}), encoding="utf-8")
    (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"theme": "jarvis", "theme_dirs": [str(mine)]}), encoding="utf-8")
    by = {c.name: c for c in run(repo, home, engines=False)}
    assert by["theme"].ok and not by["theme speech"].ok and "voxtral speech engine, which is not installed" in by["theme speech"].detail
    (mine / "jarvis" / "theme.json").write_text(json.dumps({"name": "jarvis", "version": "1", "tts": {"engine": "kokoro"}}), encoding="utf-8")
    assert {c.name: c for c in run(repo, home, engines=False)}["theme speech"].ok


def widget(root, name, manifest=None):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<p>w</p>", encoding="utf-8")
    (folder / "widget.json").write_text(json.dumps(manifest or {"version": "1", "description": "d"}), encoding="utf-8")
    return folder


def user_config(home, data):
    (home / ".config" / "orb").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps(data), encoding="utf-8")


def widgets_check(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return {c.name: c for c in run(repo, tmp_path / "home", engines=False)}["widgets"]


def test_installed_widgets_and_which_are_on_is_a_passing_check(tmp_path):
    home = tmp_path / "home"
    widget(home / ".config" / "orb" / "widgets", "clock")
    widget(home / ".config" / "orb" / "widgets", "meter")
    user_config(home, {"widgets": {"meter": {"on": True}}})
    check = widgets_check(tmp_path)
    assert check.ok and check.detail == "2 installed, on: meter"


def test_every_widget_folder_that_is_not_a_widget_is_named_by_the_failing_check(tmp_path):
    widget(tmp_path / "home" / ".config" / "orb" / "widgets", "first", {"version": "1"})
    widget(tmp_path / "home" / ".config" / "orb" / "widgets", "second", {"description": "d"})
    check = widgets_check(tmp_path)
    assert not check.ok and str(Path("widgets/first/widget.json")) in check.detail and str(Path("widgets/second/widget.json")) in check.detail


def test_a_widget_left_out_for_taking_the_built_in_names_is_named_by_the_failing_check(tmp_path, builtin_widgets):
    users = widget(tmp_path / "home" / ".config" / "orb" / "widgets", "agents")
    check = widgets_check(tmp_path)
    assert not check.ok and f'{users}: the widget name "agents" is taken by the built-in widget' in check.detail


def test_every_widget_on_but_not_installed_is_named_by_the_failing_check(tmp_path):
    user_config(tmp_path / "home", {"widgets": {"gone": {"on": True}, "also-gone": {"on": True}}})
    check = widgets_check(tmp_path)
    assert not check.ok and "not installed" in check.detail and "also-gone, gone" in check.detail


def test_a_widget_dirs_entry_that_is_not_a_folder_is_a_failing_check(tmp_path):
    user_config(tmp_path / "home", {"widget_dirs": [str(tmp_path / "nowhere")]})
    check = widgets_check(tmp_path)
    assert not check.ok and "nowhere" in check.detail and "not a folder" in check.detail


def test_a_repo_that_ships_widgets_passes_with_a_note_and_still_reports_a_widget_on_but_not_installed(tmp_path):
    from orb import doctor
    from orb.config import load_for
    repo, home = tmp_path / "repo", tmp_path / "home"
    (repo / ".orb" / "widgets" / "team").mkdir(parents=True)
    check = doctor.check_widgets(repo, home, load_for(repo, home))
    assert check.ok and "a repo's own widgets are not loaded" in check.detail
    from orb.config import save_widget
    save_widget(home, repo, "ghost", {"on": True})
    check = doctor.check_widgets(repo, home, load_for(repo, home))
    assert not check.ok and "ghost" in check.detail and "a repo's own widgets are not loaded" in check.detail


def test_the_copilot_check_with_no_door_gives_the_same_start_hint_as_the_orb(tmp_path):
    repo, home = tmp_path / "repo", tmp_path / "home"
    repo.mkdir(), home.mkdir()
    orb_hint = CopilotLink(tmp_path / "none.json", home=tmp_path).describe(False).rsplit(": ", 1)[1]
    assert doctor.check_copilot(repo, home).detail.endswith(f"start {orb_hint}")


def test_a_live_copilot_door_alone_satisfies_the_agent_requirement():
    assert report([Check("uv", True, "x"), Check("claude channel", False, "n"), Check("copilot door", True, "y")]) == 0


@pytest.mark.parametrize("kind", ["skin", "theme"])
def test_a_chosen_skin_or_theme_in_a_folder_that_cannot_be_listed_names_that_folder_once(tmp_path, unlistable, kind):
    repo, home, mine = tmp_path / "repo", tmp_path / "home", tmp_path / "synced"
    repo.mkdir()
    (mine / "kept").mkdir(parents=True)
    (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({kind: "kept", f"{kind}_dirs": [str(mine)]}), encoding="utf-8")
    unlistable(mine)
    check = {c.name: c for c in run(repo, home, engines=False)}[kind]
    assert not check.ok and check.detail.count(f"{mine} could not be listed") == 1


@pytest.mark.parametrize("kind", ["skin", "theme"])
def test_a_folder_of_skins_or_themes_that_cannot_be_listed_fails_its_check_naming_the_folder(tmp_path, unlistable, kind):
    repo, home, mine = tmp_path / "repo", tmp_path / "home", tmp_path / "synced"
    repo.mkdir()
    (mine / "kept").mkdir(parents=True)
    (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({f"{kind}_dirs": [str(mine)]}), encoding="utf-8")
    unlistable(mine)
    check = {c.name: c for c in run(repo, home, engines=False)}[kind]
    assert not check.ok and check.detail == f"{mine} could not be listed: Permission denied"


def test_a_widget_that_is_a_link_that_cannot_be_followed_is_named_by_the_failing_check(tmp_path, lock):
    root = tmp_path / "home" / ".config" / "orb" / "widgets"
    widget(root, "clock")
    widget(tmp_path / "locked", "linked")
    (root / "linked").symlink_to(tmp_path / "locked" / "linked")
    lock(tmp_path / "locked", 0)
    check = widgets_check(tmp_path)
    assert not check.ok and check.detail == f"{root / 'linked'} could not be read: Permission denied"


def test_the_capture_check_passes_when_the_audio_keeps_up_with_the_clock(tmp_path):
    check = check_capture({"engine": "fake", "frames": 1000, "every": 0.04}, tmp_path)
    assert check.ok and "fake on fake" in check.detail


def test_the_capture_check_fails_when_audio_goes_missing_and_names_the_buffer(tmp_path):
    check = check_capture({"engine": "fake", "frames": 1000, "every": 0.16}, tmp_path)
    assert not check.ok and "capture.buffer_ms" in check.detail


def test_the_capture_check_does_not_count_the_engines_shutdown_as_missing_audio(tmp_path):
    check = check_capture({"engine": "fake", "frames": 1000, "every": 0.08, "linger": 3}, tmp_path)
    assert check.ok, check.detail


def test_the_doctor_capture_check_fails_when_the_engine_needed_the_kill(tmp_path):
    check = check_capture({"engine": "fake", "frames": 1000, "every": 0.04, "linger": 30}, tmp_path)
    assert not check.ok and check.detail == "capture engine 'fake' did not exit within 5 s of its input closing"


def test_the_capture_check_ends_when_the_engine_sends_only_notices(tmp_path, monkeypatch):
    monkeypatch.setattr(capture_module, "STALL_S", 0.3)
    check = check_capture({"engine": "fake", "notice": "the microphone is not available", "every": 0.05}, tmp_path)
    assert not check.ok and "no audio" in check.detail


def test_a_capture_config_mistake_on_a_mac_is_not_told_to_grant_the_microphone(tmp_path):
    check = check_capture({"engine": "nosuch"}, tmp_path, platform="darwin")
    assert not check.ok and "nosuch" in check.detail and "Privacy & Security" not in check.detail


def test_a_capture_engine_that_cannot_open_the_mic_on_a_mac_names_the_grant(tmp_path):
    check = check_capture({"engine": "fake", "fail": "no microphone found"}, tmp_path, platform="darwin")
    assert not check.ok and "no microphone found" in check.detail and "Privacy & Security > Microphone" in check.detail


def configured(home, **sections):
    (home / ".config" / "orb").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"stt": {"engine": "fake"}, "tts": {"engine": "fake"}, **sections}), encoding="utf-8")


def test_doctor_uses_a_running_host_instead_of_loading_a_second_engine(tmp_path, home):
    loads = tmp_path / "loads"
    orb = stt(home, launcher(), log_loads=str(loads))
    configured(home, stt={"engine": "fake", "fake": {"log_loads": str(loads)}})
    check = {c.name: c for c in run(tmp_path / "repo", home)}["stt engine"]
    [engine] = [e for e in running(home) if e["kind"] == "stt"]
    assert check.ok and check.detail == f"fake 1.0.0 loads from {engines.BUILTIN_DIR / 'stt' / 'fake'}, engine pid {engine['pid']}"
    assert lines_of(loads) == [str(engine["pid"])]
    orb.close()


def test_doctor_attaches_as_the_agent_doctor_with_its_own_pid_and_the_repo(tmp_path, home, monkeypatch):
    owners, launcher_for = [], engine_client.launcher
    monkeypatch.setattr(engine_client, "launcher", lambda owner, spawn: owners.append(owner) or launcher_for(owner, spawn))
    configured(home)
    run(tmp_path / "repo", home)
    assert owners == [{"pid": os.getpid(), "repo": str(tmp_path / "repo"), "agent": "doctor"}]


class Attached:
    def __init__(self, voices, stream=False):
        self.voices, self.closed = voices, False
        self.manifest = Manifest("mine", "1", "tts", ("run",), (), Path("engines") / "mine", stream=stream)
        self.loaded = {"pid": 7}

    def call(self, request):
        if self.voices is None:
            raise EngineError("no such op")
        return {"voices": [{"id": v} for v in self.voices]}

    def close(self):
        self.closed = True


CATALOGUE = ["default", "af_heart"]


@pytest.mark.parametrize("engine", ["kokoro", "mine"])
def test_the_tts_check_fails_naming_tts_kokoro_voice_for_a_stale_id_and_not_for_a_weights_table(tmp_path, engine):
    def check(voice):
        return doctor.check_hosted_engine("tts", {"engine": engine, "voice": voice}, tmp_path, lambda *a: Attached(CATALOGUE), {})

    stale = check("af_gone")
    assert not stale.ok and stale.detail.startswith(f"tts.{engine}.voice is 'af_gone'") and "default, af_heart" in stale.detail
    assert check({"af_heart": 0.5, "af_gone": 0.5}).ok
    assert check("af_heart").ok


@pytest.mark.parametrize("declared, wanted, streams", [(True, True, True), (True, False, False), (False, True, False), (False, False, False)])
def test_the_tts_check_says_streams_only_when_the_engine_declares_it_and_the_user_turned_it_on(tmp_path, declared, wanted, streams):
    check = doctor.check_hosted_engine("tts", {"engine": "mine"}, tmp_path, lambda *a: Attached(None, declared), {"stream": wanted})
    assert check.detail.endswith(", streams") is streams


def test_the_stt_check_never_says_streams(tmp_path):
    check = doctor.check_hosted_engine("stt", {"engine": "mine"}, tmp_path, lambda *a: Attached(None, True), {"stream": True})
    assert not check.detail.endswith(", streams")


def test_doctor_reports_the_fake_engine_as_streaming_when_the_config_turns_it_on(tmp_path, home):
    configured(home, tts={"engine": "fake", "stream": True})
    assert {c.name: c for c in run(tmp_path / "repo", home)}["tts engine"].detail.endswith(", streams")


def test_the_tts_check_does_not_check_a_voice_against_an_engine_that_offers_no_choice(tmp_path):
    assert doctor.check_hosted_engine("tts", {"engine": "mine", "voice": "anything"}, tmp_path, lambda *a: Attached(None), {}).ok


def test_the_stt_check_does_not_ask_for_voices(tmp_path):
    check = doctor.check_hosted_engine("stt", {"engine": "mine", "voice": "af_gone"}, tmp_path, lambda *a: Attached(CATALOGUE), {})
    assert check.ok


def test_every_hosted_check_lets_go_of_its_engine_even_when_the_voice_fails(tmp_path):
    attached = Attached(CATALOGUE)
    assert not doctor.check_hosted_engine("tts", {"engine": "mine", "voice": "af_gone"}, tmp_path, lambda *a: attached, {}).ok
    assert attached.closed


def test_the_exit_check_fails_for_the_holding_capture_fake(tmp_path, home):
    configured(home, capture={"engine": "fake", "frames": 1000, "every": 0.04, "linger": 30})
    by = {c.name: c for c in run(tmp_path / "repo", home)}
    assert not by["capture engine"].ok and by["capture engine"].detail == "capture engine 'fake' did not exit within 5 s of its input closing"
    assert by["stt engine"].ok and by["tts engine"].ok


def test_doctor_starts_the_host_with_the_default_lifetimes(tmp_path, home, monkeypatch):
    commands, popen = [], engine_client.subprocess.Popen

    def spy(command, *args, **kwargs):
        if "orb.engine_host" not in command:
            return popen(command, *args, **kwargs)
        commands.append(command)
        shortened = [sys.executable, "-m", "orb.engine_host", *command[command.index("orb.engine_host") + 1:], *FAST]
        return popen(shortened, *args, **kwargs)

    monkeypatch.setattr(engine_client.subprocess, "Popen", spy)
    configured(home)
    check = {c.name: c for c in run_doctor(tmp_path / "repo", home)}["stt engine"]
    assert check.ok
    [started] = commands
    assert [a for a in started if a.startswith("--") and a.split("=")[0] in ("--grace", "--host-idle", "--tick")] == []


def test_the_capture_check_runs_only_when_capture_is_configured(tmp_path, home):
    repo = tmp_path / "repo"
    repo.mkdir(), (home / ".config" / "orb").mkdir(parents=True)
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"stt": {"engine": "fake"}, "tts": {"engine": "fake"}}), encoding="utf-8")
    assert "capture engine" not in {c.name for c in run(repo, home)}
    (home / ".config" / "orb" / "config.json").write_text(json.dumps({"stt": {"engine": "fake"}, "tts": {"engine": "fake"},
                                                                       "capture": {"engine": "fake", "frames": 1000, "every": 0.04}}), encoding="utf-8")
    assert {c.name: c for c in run(repo, home)}["capture engine"].ok


def engine_row(owners=(), grace_left=None, name="moonshine", pid=4242):
    return {"kind": "stt", "name": name, "settings": {}, "pid": pid, "alive": True, "grace_left": grace_left,
            "owners": [{"pid": p, "repo": "/r", "agent": "claude"} for p in owners]}


def test_no_engine_host_running_is_a_passing_check(tmp_path):
    check = doctor.check_engine_host(tmp_path)
    assert check.ok and "not running" in check.detail


def test_an_engine_host_with_every_engine_leased_passes_and_counts_them(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.engine_client, "running_engines", lambda home: [engine_row([1, 2]), engine_row([3], name="other")])
    check = doctor.check_engine_host(tmp_path)
    assert check.ok and "2 engine(s), 3 orb(s)" in check.detail


def test_an_engine_in_its_grace_period_is_not_an_orphan(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.engine_client, "running_engines", lambda home: [engine_row(grace_left=12.0)])
    assert doctor.check_engine_host(tmp_path).ok


def test_an_engine_with_no_orb_and_no_grace_running_fails_naming_it(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.engine_client, "running_engines", lambda home: [engine_row([1]), engine_row(name="orphan", pid=777)])
    check = doctor.check_engine_host(tmp_path)
    assert not check.ok and "stt orphan (pid 777)" in check.detail and "moonshine" not in check.detail


def test_a_recorded_host_that_does_not_answer_fails(tmp_path, monkeypatch):
    def down(home):
        raise doctor.engine_client.HostDown("the engine host (pid 5) is recorded but does not answer")

    monkeypatch.setattr(doctor.engine_client, "running_engines", down)
    check = doctor.check_engine_host(tmp_path)
    assert not check.ok and "does not answer" in check.detail


BUILTIN_ENGINES = len([m for m in engines.BUILTIN_DIR.glob("*/*/engine.json") if m.parent.name not in engines.FIXTURES])
OLD = {"name": "old", "version": "1", "kind": "tts"}


def users_engine(home, kind, name, manifest=None):
    folder = home / ".config" / "voice-engines" / kind / name
    folder.mkdir(parents=True)
    if manifest is not None:
        (folder / "engine.json").write_text(manifest if isinstance(manifest, str) else json.dumps(manifest), encoding="utf-8")
    return folder


def test_engine_protocol_fails_on_a_refused_engine_in_the_users_folder_even_when_no_config_names_it(tmp_path):
    folder = users_engine(tmp_path, "tts", "old", OLD)
    check = {c.name: c for c in run(tmp_path / "repo", tmp_path, engines=False)}["engine protocol"]
    assert not check.ok
    assert check.detail == f"tts engine 'old' ({folder}): {folder / 'engine.json'} has no \"protocol\": 2. This orb speaks engine protocol 2: update the engine to it (README, Speech engines, Writing one), then add \"protocol\": 2 to engine.json."


def test_engine_protocol_passes_with_none_and_counts_the_engines(tmp_path):
    assert doctor.check_engine_protocol(tmp_path) == Check("engine protocol", True, f"{BUILTIN_ENGINES} engines, all protocol 2")
    users_engine(tmp_path, "tts", "mine", {**OLD, "protocol": 2, "share": False})
    users_engine(tmp_path, "stt", "mine", {**OLD, "kind": "stt", "protocol": 2})
    assert doctor.check_engine_protocol(tmp_path).detail == f"{BUILTIN_ENGINES + 2} engines, all protocol 2"


def test_engine_protocol_runs_under_no_engines(tmp_path):
    users_engine(tmp_path, "tts", "old", {**OLD, "protocol": 1})
    by = {c.name: c for c in run(tmp_path / "repo", tmp_path, engines=False)}
    assert "stt engine" not in by and not by["engine protocol"].ok


@pytest.mark.parametrize("skipped", [
    pytest.param(("tts", "fake", OLD), id="a fixture"),
    pytest.param(("tts", "Not Plain", OLD), id="a name that is not plain"),
    pytest.param(("tts", "empty", None), id="a folder with no engine.json"),
])
def test_engine_protocol_skips_what_is_not_an_engine_to_read(tmp_path, skipped):
    users_engine(tmp_path, *skipped)
    assert doctor.check_engine_protocol(tmp_path) == Check("engine protocol", True, f"{BUILTIN_ENGINES} engines, all protocol 2")


def test_engine_protocol_names_an_old_engine_that_also_has_another_fault(tmp_path):
    users_engine(tmp_path, "tts", "old", {"name": "old", "version": 1, "kind": "tts", "protocol": 1})
    check = doctor.check_engine_protocol(tmp_path)
    assert not check.ok and "says \"protocol\": 1" in check.detail


@pytest.mark.parametrize("manifest, text", [
    pytest.param("{nope", "is not valid JSON: Expecting property name enclosed in double quotes", id="invalid json"),
    pytest.param("[]", "must hold a JSON object", id="not an object"),
    pytest.param(b"\xff\xfe{", "cannot be read: ", id="invalid utf-8"),
    pytest.param(None, "cannot be read: ", id="a folder named engine.json"),
])
def test_engine_protocol_refuses_a_manifest_that_cannot_be_read_as_an_object(tmp_path, manifest, text):
    folder = users_engine(tmp_path, "tts", "broken")
    if manifest is None:
        (folder / "engine.json").unlink(missing_ok=True)
        (folder / "engine.json").mkdir()
    else:
        (folder / "engine.json").write_bytes(manifest if isinstance(manifest, bytes) else manifest.encode())
    check = doctor.check_engine_protocol(tmp_path)
    assert not check.ok and f"tts engine 'broken' ({folder}): {folder / 'engine.json'} {text}" in check.detail


def test_engine_protocol_names_an_engine_with_several_faults_once(tmp_path):
    folder = users_engine(tmp_path, "tts", "both", {**OLD, "protocol": 1, "share": "no"})
    detail = doctor.check_engine_protocol(tmp_path).detail
    manifest = folder / "engine.json"
    assert detail == (f"tts engine 'both' ({folder}): {manifest} says \"protocol\": 1; this orb speaks engine protocol 2. Update agent-orb or the engine."
                      f"; {manifest} 'share' must be true or false.")


def test_engine_protocol_names_a_stream_that_is_not_a_boolean(tmp_path):
    folder = users_engine(tmp_path, "tts", "loose", {**OLD, "protocol": 2, "stream": "yes"})
    check = doctor.check_engine_protocol(tmp_path)
    assert not check.ok and f"tts engine 'loose' ({folder}): {folder / 'engine.json'} 'stream' must be true or false." in check.detail


def test_engine_protocol_names_a_share_that_is_not_a_boolean_and_every_refused_engine(tmp_path):
    users_engine(tmp_path, "tts", "loose", {**OLD, "protocol": 2, "share": "no"})
    users_engine(tmp_path, "stt", "older", {**OLD, "kind": "stt", "protocol": "2"})
    detail = doctor.check_engine_protocol(tmp_path).detail
    assert "tts engine 'loose'" in detail and "'share' must be true or false." in detail
    assert "stt engine 'older'" in detail and "'protocol' must be the number 2." in detail


INTERIM_WORDING = " ... ".join((background.NOTICE_TAG, *background.WILL_NOTIFY_AGAIN)).encode()


def claude_at(path):
    return lambda name: str(path) if name == "claude" else None


def test_a_claude_code_that_still_words_its_interim_notices_as_expected_passes(tmp_path):
    (tmp_path / "claude").write_bytes(INTERIM_WORDING)
    assert doctor.check_notice_wording(claude_at(tmp_path / "claude")).ok


@pytest.mark.parametrize("dropped", background.WILL_NOTIFY_AGAIN)
def test_a_claude_code_whose_interim_wording_changed_fails_naming_the_lost_wording(tmp_path, dropped):
    (tmp_path / "claude").write_bytes(INTERIM_WORDING.replace(dropped.encode(), b"reworded"))
    check = doctor.check_notice_wording(claude_at(tmp_path / "claude"))
    assert not check.ok and repr(dropped) in check.detail


def test_a_claude_code_that_dropped_both_wording_markers_fails_naming_both(tmp_path):
    body = INTERIM_WORDING
    for marker in background.WILL_NOTIFY_AGAIN:
        body = body.replace(marker.encode(), b"reworded")
    (tmp_path / "claude").write_bytes(body)
    check = doctor.check_notice_wording(claude_at(tmp_path / "claude"))
    assert not check.ok
    assert " or ".join(repr(m) for m in background.WILL_NOTIFY_AGAIN) in check.detail


def test_a_claude_on_path_that_is_a_launcher_script_fails_saying_it_is_not_claude_code(tmp_path):
    (tmp_path / "claude").write_bytes(b'#!/bin/sh\nexec /opt/claude/bin/claude "$@"\n')
    check = doctor.check_notice_wording(claude_at(tmp_path / "claude"))
    assert not check.ok and "is not Claude Code itself" in check.detail


@pytest.mark.parametrize("broken", ["empty", "folder"])
def test_a_claude_on_path_that_cannot_be_read_fails_the_check_instead_of_ending_the_run(tmp_path, broken):
    path = tmp_path / "claude"
    path.mkdir() if broken == "folder" else path.write_bytes(b"")
    check = doctor.check_notice_wording(claude_at(path))
    assert not check.ok and "cannot read" in check.detail


def test_without_claude_code_the_notice_check_passes(tmp_path):
    assert doctor.check_notice_wording(lambda name: None).ok


def test_an_npm_installed_claude_code_is_read_from_its_package_not_its_launcher(tmp_path):
    (tmp_path / "claude.cmd").write_bytes(b"@node cli.js %*")
    (tmp_path / doctor.NPM_PACKAGE).parent.mkdir(parents=True)
    (tmp_path / doctor.NPM_PACKAGE).write_bytes(INTERIM_WORDING)
    assert doctor.check_notice_wording(claude_at(tmp_path / "claude.cmd")).ok
