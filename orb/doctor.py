"""`orb doctor`: read-only checks that the pieces the orb needs are actually there and answering. Nothing is
sent or written; the speech engines are attached through the engine host, which it starts when none runs."""
import json
import mmap
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from orb import actions, agents, background, browser, pages, skins, themes, widgets
from orb.config import ConfigError, engine_settings, expand_dirs, load_for, wants_stream, widgets_on
from orb.copilot import call_door, read_door
from orb import engine_client, engines, wake, waking
from orb.audio import SAMPLE_RATE
from orb.capture import Capture, Ended, Frame
from orb.engines import EngineError, EngineLoadError
from orb.state import copilot_channel_file, state_dir


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def check_tool(name: str, args: list[str]) -> Check:
    exe = shutil.which(name)
    if not exe:
        return Check(name, False, f"{name} is not on PATH")
    out = subprocess.run([exe, *args], capture_output=True, text=True, timeout=15)
    return Check(name, out.returncode == 0, (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr).strip() else exe)


def check_browser() -> Check:
    try:
        label, prefix = browser.pick()
        return Check("browser", True, f"{label} ({prefix[0] if sys.platform != 'darwin' else prefix[2]})")
    except browser.NoBrowser as e:
        return Check("browser", False, str(e))


def check_channel(repo: Path, home: Path) -> Check:
    info = agents.read_channel(state_dir(home, repo))
    if not info:
        return Check("claude channel", False, "no live channel for this repo; start Claude Code here with " + agents.restart_command())
    if Path(info.repo_root).resolve() != repo.resolve():
        return Check("claude channel", False, f"channel on port {info.port} belongs to {info.repo_root}, not this repo")
    if not agents.channel_bound(info):
        return Check("claude channel", False, f"channel on port {info.port} is up but no session finished the handshake; " + agents.restart_command())
    return Check("claude channel", True, f"bound on port {info.port}, session pid {info.session_pid}")


NPM_PACKAGE = Path("node_modules", "@anthropic-ai", "claude-code", "cli.js")


def claude_code_file(which=shutil.which) -> Path | None:
    exe = which("claude")
    if exe is None:
        return None
    resolved = Path(exe).resolve()
    package = resolved.parent / NPM_PACKAGE
    return package if package.is_file() else resolved


def markers_missing_from(claude_code: Path) -> list[str]:
    with claude_code.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as code:
        return [marker for marker in (background.NOTICE_TAG, *background.WILL_NOTIFY_AGAIN) if code.find(marker.encode()) < 0]


def check_notice_wording(which=shutil.which) -> Check:
    code = claude_code_file(which)
    if code is None:
        return Check("claude notices", True, "Claude Code is not on PATH")
    try:
        missing = markers_missing_from(code)
    except (OSError, ValueError) as e:
        return Check("claude notices", False, f"cannot read {code}: {e}")
    if background.NOTICE_TAG in missing:
        return Check("claude notices", False, f"{code} is not Claude Code itself, so its notice wording cannot be "
                     "checked; put the claude Claude Code installs first on PATH")
    if missing:
        return Check("claude notices", False, f"{code} no longer says " + " or ".join(repr(m) for m in missing)
                     + ", so the agents list drops agents still waiting on their own background work until the "
                     "orb is updated for this Claude Code")
    return Check("claude notices", True, f"{code} words its interim notices as the agents list reads them")


def check_copilot(repo: Path, home: Path) -> Check:
    door = read_door(copilot_channel_file(state_dir(home, repo)))
    if not door:
        return Check("copilot door", False, "no live Copilot door for this repo; a default Copilot loads the orb's "
                     "extension only in experimental mode, so with the agent-orb plugin installed, start "
                     + agents.COPILOT_START)
    try:
        session = call_door(door, "GET", "/health", None, agents.PROBE_TIMEOUT_S)["sessionId"]
    except (agents.LinkError, KeyError) as e:
        return Check("copilot door", False, f"door on port {door.port} is recorded but {e}")
    return Check("copilot door", True, f"open on port {door.port}, session {session[:8]}")


def check_actions(repo: Path, home: Path) -> Check:
    """Every panel's actions.json parses; a broken one would refuse each click its panel makes."""
    found = actions.manifests(home, repo)
    for where in found:
        try:
            actions.parse(where.parent.name, where.parent, where, json.loads(where.read_text(encoding="utf-8")))
        except (actions.ActionError, OSError, ValueError) as e:
            return Check("panel actions", False, str(e))
    return Check("panel actions", True, f"{len(found)} panel(s) with actions" if found else "none set up")


def check_widgets(repo: Path, home: Path, config) -> Check:
    for folder in expand_dirs(config["widget_dirs"], home):
        if not folder.is_dir():
            return Check("widgets", False, f"widget_dirs names {folder}, which is not a folder")
    try:
        installed, problems = widgets.list_installed(repo, home)
    except pages.PageError as e:
        return Check("widgets", False, str(e))
    if problems:
        return Check("widgets", False, "; ".join(problems))
    names = {w.name for w in installed}
    absent = sorted(widgets_on(config["widgets"]) - names)
    note = "".join(f"; {line}" for line in pages.ignored_repo_pages("widgets", repo))
    if absent:
        return Check("widgets", False, f"on for this repo but not installed (orb widgets list): {', '.join(absent)}{note}")
    on = [w.name for w in installed if w.name in widgets_on(config["widgets"])]
    return Check("widgets", True, f"{len(installed)} installed, on: {', '.join(on) or 'none'}{note}")


def check_engine(kind: str, settings: dict, home: Path) -> Check:
    try:
        return Check(f"{kind} engine", True, engines.check(kind, settings, home))
    except EngineError as e:
        return Check(f"{kind} engine", False, str(e))


def stale_voice(settings: dict, remote: engine_client.RemoteEngine) -> str | None:
    voice = settings.get("voice")
    catalogue = engines.catalogue(remote)
    if not isinstance(voice, str) or catalogue is None or voice in [v["id"] for v in catalogue]:
        return None
    ids = ", ".join(v["id"] for v in catalogue)
    return f"tts.{settings['engine']}.voice is {voice!r}, which the {settings['engine']} engine does not offer; it offers {ids}"


def check_hosted_engine(kind: str, settings: dict, home: Path, launch, section: dict) -> Check:
    try:
        remote = launch(kind, settings, home)
    except EngineError as e:
        return Check(f"{kind} engine", False, str(e))
    try:
        stale = stale_voice(settings, remote) if kind == "tts" else None
        manifest = remote.manifest
        streams = ", streams" if kind == "tts" and manifest.stream and wants_stream(section) else ""
        return Check(f"{kind} engine", stale is None,
                     stale or f"{manifest.name} {manifest.version} loads from {manifest.path}, engine pid {remote.loaded['pid']}{streams}")
    finally:
        remote.close()


def check_engine_protocol(home: Path) -> Check:
    read, refused = engines.refusals(home)
    if refused:
        return Check("engine protocol", False, "; ".join(f"{r.kind} engine {r.name!r} ({r.folder}): {r.text}" for r in refused))
    return Check("engine protocol", True, f"{read} engines, all protocol {engines.PROTOCOL}")


def check_engine_host(home: Path) -> Check:
    try:
        running = engine_client.running_engines(home)
    except engine_client.HostDown as e:
        return Check("engine host", False, str(e))
    if running is None:
        return Check("engine host", True, "not running; the first orb that needs a speech engine starts it")
    orphans = engine_client.leaked(running)
    if orphans:
        names = ", ".join(f"{e['kind']} {e['name']} (pid {e['pid']})" for e in orphans)
        return Check("engine host", False, f"answers, but {names} has no orb attached and no grace period running; "
                     "stop it with `kill <pid>` and report it")
    attached = sum(len(e["owners"]) for e in running)
    return Check("engine host", True, f"answers; {len(running)} engine(s), {attached} orb(s) attached")


def check_theme_tts(theme: themes.Theme, home: Path) -> Check:
    engine = theme.tts["engine"]
    if engine not in engines.available("tts", home):
        return Check("theme speech", False, f"the {theme.name} theme names the {engine} speech engine, which is not installed")
    return Check("theme speech", True, f"the {theme.name} theme names {engine}")


def check_chosen(kind: str, chosen: skins.Skin | themes.Theme, roots: list[Path]) -> Check:
    reason = chosen.fallback_reason or ""
    problems = [p for p in [reason, *pages.folders_in(roots)[1]] if p and (p == reason or p not in reason)]
    return Check(kind, not problems, "; ".join(problems) or f"{chosen.name} {chosen.version}")


def run(repo: Path, home: Path, engines: bool = True, spawn=engine_client.spawn_host) -> list[Check]:
    checks = [check_tool("uv", ["--version"]), check_tool("node", ["--version"]), check_browser()]
    try:
        config = load_for(repo, home)
    except ConfigError as e:
        return checks + [Check("config", False, str(e))]
    checks.append(Check("config", True, "; ".join(config.warnings) or "config loads"))
    skin_dirs, theme_dirs = expand_dirs(config["skin_dirs"], home), expand_dirs(config["theme_dirs"], home)
    checks.append(check_chosen("skin", skins.select(config["skin"], home, skin_dirs), skins.skin_dirs(home, skin_dirs)))
    theme = themes.select(config["theme"], home, theme_dirs)
    checks.append(check_chosen("theme", theme, themes.theme_dirs(home, theme_dirs)))
    if theme.tts:
        checks.append(check_theme_tts(theme, home))
    checks.append(check_actions(repo, home))
    checks.append(check_widgets(repo, home, config))
    checks.append(check_channel(repo, home))
    checks.append(check_copilot(repo, home))
    checks.append(check_notice_wording())
    checks.append(check_engine_host(home))
    checks.append(check_engine_protocol(home))
    if engines:
        launch = engine_client.launcher({"pid": os.getpid(), "repo": str(repo), "agent": "doctor"}, spawn)
        checks.append(check_hosted_engine("stt", engine_settings(config["stt"]), home, launch, config["stt"]))
        checks.append(check_hosted_engine("tts", engine_settings(config["tts"]), home, launch, config["tts"]))
    if config["wake"] is not None:
        checks += check_wake(config["wake"], home, engines)
    if engines and config["capture"] is not None:
        checks.append(check_capture(config["capture"], home))
    return checks


CAPTURE_PROBE_S = 3.0
WHOLE_SHARE = 0.85
MAC_GRANT = ("; on a Mac the microphone is granted to the app the orb runs from (Terminal, iTerm2, your editor), not "
             "to Chrome: allow it under System Settings > Privacy & Security > Microphone")


def check_capture(section: dict, home: Path, platform: str = sys.platform) -> Check:
    grant = MAC_GRANT if platform == "darwin" else ""
    try:
        probe = Capture(section, home)
    except EngineLoadError as e:
        return Check("capture engine", False, f"{e}{grant}")
    except EngineError as e:
        return Check("capture engine", False, str(e))
    try:
        result = measure_capture(probe, grant)
    finally:
        exited = probe.close()
    if not exited:
        return Check("capture engine", False, f"{probe.process.label} did not exit within 5 s of its input closing")
    return result


def measure_capture(probe: Capture, grant: str) -> Check:
    delivered, started = 0, None
    while started is None or time.monotonic() - started < CAPTURE_PROBE_S:
        event = probe.next_event()
        if isinstance(event, Ended):
            return Check("capture engine", False, f"{event.reason}{grant}")
        if isinstance(event, Frame) and started is None:
            started = time.monotonic()
        elif isinstance(event, Frame):
            delivered += event.samples.size
    elapsed = time.monotonic() - started
    share = delivered / SAMPLE_RATE / elapsed
    whole = share >= WHOLE_SHARE
    return Check("capture engine", whole, f"{probe.name} on {probe.device}: {share:.0%} of {CAPTURE_PROBE_S:.0f} s arrived as audio"
                 + ("" if whole else f", under {WHOLE_SHARE:.0%}; raise capture.buffer_ms"))


def check_wake(section: dict, home: Path, engines: bool) -> list[Check]:
    try:
        settings = wake.settings(section)
    except wake.WakeConfigError as e:
        return [Check("wake word", False, str(e))]
    checks = []
    if engines:
        own = {k: v for k, v in section.items() if k not in wake.DEFAULTS}
        checks.append(check_engine("wake", {**own, "engine": settings.engine, "model": settings.model}, home))
        checks.append(check_engine("vad", {"engine": settings.vad}, home))
    if settings.voice_auth:
        enrolled = waking.load_voiceprints(home, settings.voiceprint)
        mics = ", ".join(waking.mic_name(entry.mic) for entry in enrolled)
        checks.append(Check("voiceprint", bool(enrolled),
                            f"{len(enrolled)} enrolled for {settings.voiceprint}: {mics}" if enrolled else
                            f"none enrolled for {settings.voiceprint}; enroll in the orb's settings, under Calls, "
                            "or run `orb voice enroll` with it open"))
        if engines:
            checks.append(check_engine("voiceprint", {"engine": settings.voiceprint}, home))
    return checks


WARN_ONLY = ("claude notices",)
AGENT_LINKS = ("claude channel", "copilot door")


def report(checks: list[Check]) -> int:
    width = max(len(c.name) for c in checks)
    for c in checks:
        label = "ok  " if c.ok else "warn" if c.name in WARN_ONLY else "FAIL"
        print(f"{label} {c.name.ljust(width)}  {c.detail}")
    hard = [c for c in checks if not c.ok and c.name not in (*AGENT_LINKS, *WARN_ONLY)]
    links = [c for c in checks if c.name in AGENT_LINKS]
    if links and not any(c.ok for c in links):
        print("no agent answers: start Claude Code with the channel flag or Copilot with the agent-orb plugin (" +
              agents.COPILOT_START + ")")
        return 1
    return 1 if hard else 0
