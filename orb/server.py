"""The orb server: serves the page, holds its WebSocket, runs speech-to-text and text-to-speech, relays requests
to the attached agent and takes replies back from it. Binds 127.0.0.1 only; every request and the socket must
present the per-launch token, with the exceptions `guard` lists; a foreign Origin is refused. Started by `orb open`
as `python -m orb.server ...`, which writes the token on its standard input; loads the engines, then binds and
writes server.<agent>.json."""
import argparse
import asyncio
import base64
import bisect
import contextlib
import functools
import hashlib
import hmac
import html as html_text
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from orb import PLUGIN_ROOT, actions, agents, engine_client, engines, feeds, folders, logs, loopback, pages, panels, releases, skins, themes, widgets
from orb import commands, terminal
from orb.audio import SAMPLE_RATE, TAP_S, speakable, split_opening, split_sentences
from orb.clips import LOSSY_SHARE, gap_notice, lost_share
from orb.capture import Capture, Ended, Frame, Reopening
from orb.side import side_intent, status_sentence
from orb.config import (LABEL_PLACES, WIDGET_PANE_KEYS, WIDGET_PLACE_KEYS, ConfigError, WidgetEntry, clamp_size, clamp_speed, engine_settings, expand_dirs, load_for,
                        overlay, save_for_repo, save_label_place, save_skin_size, save_tab_order, save_speed, save_widget, size_for, speed_for, speed_table, tts_call_settings, validate_types, validate_widget_entry,
                        wants_stream, widgets_on)
from orb import calling, waking
from orb.call import (ECHO_HEARD, ECHO_PAIR_CHANGED, ECHO_PASSAGE, ECHO_TOO_QUIET, Pair, Verdict, asks_for_a_call,
                      heard_enough, loudest_speech, prompt_notice, prompts_while_silent, refused_over_a_reply, reply_carries_on,
                      start_notice, verdict, voiceprint_notice, words_of)
from orb.engines import EngineError, Stt, Tts, Voiceprint, start
from orb.volumes import VOLUME_NORMAL, save_volume, voice_key, volume_for
from orb.wake import ENROLL_PHRASES, voiceprint_from
from orb.background import claude_running_tasks, of_this_process, same
from orb.feed import answered_since, claude_busy, claude_doing, claude_feed, command_ran_since, interrupted_since, newest_final, turn_since, unread, undelivered_final
from orb.gate import custom_title, first_prompt, read_transcript_from
from orb.state import Ask, read_permission, compaction_began_since, session_records_compaction, copilot_channel_file, port_file, read_json, read_turn, server_file, session_file, state_dir, write_json

WEB = PLUGIN_ROOT / "web"
SERVER_STATES = ("idle", "wake_word", "listening", "transcribing", "thinking", "speaking")
ATTACH_RECHECK_S = 5
SESSION_POLL_S = 0.5  # Claude Code writes the transcript once per finished content block, a median 2 s apart
PAGE_POLL_S = 2
WAIT_POLL_S = 1
WAIT_STEADY_POLLS = 3  # a step must outlast this many polls before the orb says it is waiting on it
PLAYBACK_GRACE_S = 5
STREAM_LEAD_S = 1.0
SILENT_RENDER_S = 30.0
WAKE_RETRY_S = 60.0
RECAPTURE_FIRST_S = 5.0
RECAPTURE_MAX_S = 30.0
INTERRUPT_SETTLE_S = 3.0
ENROLL_SPOKEN = "I will learn your voice: hold the talk button and read each phrase."
ENROLL_OVER = {"type": "enroll", "done": True}
TALK_POLL_S = 0.05
CALL_MESSAGES = ("call_start", "call_end", "call_mute", "call_devices", "call_setting", "call_offer", "speak_paused",
                 "voiceprint_delete", "echo_test", "echo_test_ready", "echo_test_end", "echo_test_headphones")
PREROLL_FRAMES = 4
BASE64_BLOCK = 3
JSON_CHAR_MAX_BYTES = len(json.dumps("\U0010ffff")) - len(json.dumps(""))
JSON_ENTRY_BYTES = len(json.dumps({"": "", "x": ""})) - len(json.dumps({"x": ""}))


def base64_length(size: int) -> int:
    return 4 * math.ceil(size / BASE64_BLOCK)


def files_base64_max(total: int, count: int) -> int:
    return base64_length(total + (BASE64_BLOCK - 1) * count)


PANEL_POST_MAX_BYTES = (len(json.dumps(panels.post_body("n" * pages.MAX_NAME_CHARS, "", {}, "n" * pages.MAX_NAME_CHARS)))
                        + panels.MAX_TITLE_CHARS * JSON_CHAR_MAX_BYTES
                        + JSON_ENTRY_BYTES + len("index.html")
                        + (pages.MAX_FILES - 1) * (JSON_ENTRY_BYTES + pages.MAX_PATH_CHARS * JSON_CHAR_MAX_BYTES)
                        + files_base64_max(pages.MAX_TOTAL_BYTES, pages.MAX_FILES))
COMMAND_HOLD_S = 600
COMMAND_POLL_S = 0.5
COMMAND_CONFIRM_S = {"compact": 300}
COMMAND_START_S = 10  # a command that announces its start, from typing: the hook's `uv run` takes about a second
COMMAND_CONFIRM_DEFAULT_S = 20
ACTIONS_AT_ONCE = 4  # per panel; a panel that fires more waits for an answer first
WINDOW_GRACE_S = float(os.environ.get("ORB_WINDOW_GRACE_S", 20))  # a server with no window this long exits: closing the window ends the orb; covers a reload
log = logging.getLogger("orb")


class SilentRender(Exception):
    pass


class ClaudeLink:
    name = "Claude Code"

    def __init__(self, state: Path, repo: Path | None = None, home: Path | None = None):
        self.state = state
        self.repo = repo
        self.home = home or agents.claude_home()
        self.info = None
        self.session_name: str | None = None
        self.session_id: str | None = None
        self.transcript: list[dict] | None = None
        self.signature = None
        self.offset = 0
        self.shown = None  # (signature, feed, doing) as last built, so a poll that finds no new write builds nothing
        self.reading = threading.Lock()

    def refresh(self) -> None:
        """Reads what the transcript gained since the last look; the whole file only the first time, or when it
        was replaced or shrank. A long session's transcript is megabytes."""
        with self.reading:
            self._refresh()

    def _refresh(self) -> None:
        record = read_json(session_file(self.state)) or {}
        path = record.get("transcriptPath")
        self.session_id = record.get("sessionId")
        try:
            stat = Path(path).stat() if path else None
        except OSError:
            stat = None
        signature = (path, stat and stat.st_mtime_ns, stat and stat.st_size)
        if signature == self.signature and self.transcript is not None:
            return
        appended = (self.transcript is not None and stat is not None and path == (self.signature or (None,))[0]
                    and self.offset <= stat.st_size)
        read = read_transcript_from(path, self.offset if appended else 0)
        self.signature = signature
        if read is None:
            self.transcript, self.offset = None, 0
        else:
            entries, self.offset = read
            self.transcript = self.transcript + entries if appended else entries
        self.session_name = custom_title(self.transcript)

    def probe(self) -> bool:
        self.info = agents.read_channel(self.state)
        self.refresh()
        return agents.channel_bound(self.info)

    def activity(self) -> dict:
        self.refresh()
        if self.shown is None or self.shown[0] != self.signature:
            self.shown = (self.signature, claude_feed(self.transcript), claude_doing(self.transcript))
        _, feed, doing = self.shown
        return {"busy": self.busy(), "doing": doing, "feed": feed, "since": turn_since(feed),
                "session": self.signature and self.signature[0]}

    def busy(self) -> bool:
        """From the turn the plugin's hooks recorded, or from the transcript for a session they have not reached."""
        turn = read_turn(self.state, "claude", self.session_id)
        if turn is None:
            return claude_busy(self.transcript, now=datetime.now(timezone.utc))
        return turn.busy and not interrupted_since(self.transcript, turn.at)

    def background_tasks(self) -> list[dict]:
        tasks = claude_running_tasks(self.transcript)
        if not tasks or not self.info:
            return tasks
        began = agents.claude_process_started(Path(self.signature[0]), self.session_id, self.info.session_pid)
        return of_this_process(tasks, began)

    def waiting(self) -> str | None:
        return None

    def asking(self) -> Ask | None:
        """The permission prompt the session is stopped on, as far as the hooks and transcript can tell: nothing says
        it was approved until the call it asked about returns."""
        self.refresh()
        ask = read_permission(self.state, self.session_id)
        if ask is None:
            return None
        turn = read_turn(self.state, "claude", self.session_id)
        if turn and turn.at > ask.at:
            return None
        if interrupted_since(self.transcript, ask.at) or answered_since(self.transcript, ask):
            return None
        return ask

    def doing(self) -> str | None:
        return claude_doing(self.transcript)

    def send(self, text: str, request_id: str) -> None:
        if not self.info:
            raise agents.LinkError("no channel for this repo; " + agents.restart_command())
        agents.post_prompt(self.info, text, request_id)

    def describe(self, attached: bool) -> str:
        if not attached:
            return "Not attached: start Claude Code in this repo with " + agents.restart_command()
        return f"Attached: Claude Code · {self.session_name}" if self.session_name else "Attached: Claude Code"

    def note(self, attached: bool) -> str:
        live = agents.live_claude_sessions(self.home, self.repo) if attached and self.repo else []
        if len(live) < 2:
            return ""
        named = next((r.get("name") for r in live if r.get("sessionId") == self.session_id and r.get("name")), None)
        label = self.session_name or named or first_prompt(self.transcript) or (self.session_id or "")[:8]
        return f"Claude Code · {label[:60]}"

    def send_command(self, command: commands.Command) -> datetime:
        target = terminal.target_for(self.info.session_pid if self.info else None)
        if not target:
            raise terminal.NoAdapter("no session process recorded by the channel")
        sent = datetime.now(timezone.utc)
        terminal.send_line(target, command.parts)
        return sent

    def unconfirmed(self, name: str) -> str:
        return (f"/{name} was typed into the session's terminal, but its transcript does not show it ran; "
                "if its prompt already held text, the command was typed after that text")

    def not_started(self, name: str) -> str:
        return (f"/{name} was typed into the session's terminal, but Claude Code did not start it within "
                f"{COMMAND_START_S} s; if its prompt already held text, the command was typed after that text")

    def announces_start(self, name: str) -> bool:
        """Whether the session will record `name` beginning: only a compaction, and only when its hooks carry the
        PreCompact entry."""
        self.refresh()
        return name == "compact" and session_records_compaction(self.state, "claude", self.session_id)

    def command_started(self, name: str, sent: datetime) -> bool:
        self.refresh()
        return compaction_began_since(self.state, self.session_id, sent)

    def command_ran(self, name: str, sent: datetime) -> bool:
        self.refresh()
        return command_ran_since(self.transcript, name, sent)

    def turn_open(self) -> bool:
        self.refresh()
        return self.busy()

    def interrupt(self) -> agents.Stopped:
        target = terminal.target_for(self.info.session_pid if self.info else None)
        if not target:
            log.warning("interrupt: no session process recorded by the channel")
            return agents.Stopped.STILL_WAITING
        try:
            return agents.Stopped.ABORTED if terminal.send_escape(target) else agents.Stopped.STILL_WAITING
        except terminal.NoAdapter as e:
            log.warning("interrupt: %s", e)
            return agents.Stopped.STILL_WAITING


def audio_frame(samples: np.ndarray, rate: int) -> bytes:
    """One rendered sentence for the page: little-endian uint32 sample rate, then float32 PCM."""
    return struct.pack("<I", rate) + np.asarray(samples, dtype="<f4").tobytes()


class StreamLead:
    def __init__(self, streamed: bool):
        self.holding = streamed
        self.frames: list[bytes] = []
        self.seconds = 0.0

    def push(self, frame: bytes, seconds: float) -> list[bytes]:
        if not self.holding:
            return [frame]
        self.frames.append(frame)
        self.seconds += seconds
        return self.release() if self.seconds >= STREAM_LEAD_S else []

    def release(self) -> list[bytes]:
        frames, self.frames = self.frames, []
        return frames


@dataclass(frozen=True)
class Request:
    """One request for the agent: the user's own words, spoken or typed (`from_user`, which the window is told it
    heard), or a panel's `orb.send` (`sender`). `ref` is the page's own id for it, echoed on its reply or refusal."""
    text: str
    speak: bool = True
    ref: object = None
    woken: bool = False
    sender: str | None = None
    from_user: bool = False

    @property
    def joins(self) -> bool:
        return self.from_user and self.ref is None

    def joined(self, later: "Request") -> "Request":
        return replace(self, text=f"{self.text}\n{later.text}", woken=self.woken or later.woken)


def is_builtin(page: dict) -> bool:
    return isinstance(page["source"], widgets.Widget) and page["source"].scope == widgets.BUILTIN_SCOPE


def page_headers(allow: tuple[str, ...]) -> dict[str, str]:
    return {"Content-Security-Policy": pages.page_policy(allow), "X-Content-Type-Options": "nosniff"}

@dataclass
class CallOffer:
    window: web.WebSocketResponse
    accepted: bool = False


class OrbServer:
    def __init__(self, repo_root: Path, agent: str, port: int, token: str, home: Path, link, stt=None, tts=None,
                 waker=None, wake_off: str | None = None, capture=None, capture_off: str | None = None, launch=start,
                 loaders: dict | None = None):
        self.launch = launch
        self.loaders = loaders or {}
        self.loading = {kind: "starting" for kind in self.loaders}
        self.load_failures: dict[str, str] = {}
        self.repo_root, self.agent, self.port, self.token, self.home, self.link = repo_root, agent, port, token, home, link
        self.capture, self.capture_off = capture, capture_off
        self.preroll: deque[np.ndarray] = deque(maxlen=PREROLL_FRAMES)
        self.pressed_at, self.pressed_mic = 0.0, ""
        self.config = load_for(repo_root, home)
        self.stt, self.tts = stt, tts
        if tts is not None:
            tts.call_for = self.call_for
        self.waker, self.wake_off = waker, wake_off
        self.last_woken_window: web.WebSocketResponse | None = None
        self.call: calling.Call | None = None
        self.offer: CallOffer | None = None
        self.echo_test: calling.EchoTest | None = None
        self.unheard: tuple[web.WebSocketResponse, Pair, dict[str, float | None]] | None = None
        self.calls_loading = 0
        self.engine_loads: set[asyncio.Task] = set()
        self.speech_held = False
        self.reply_sentences: list[str] = []
        self.reply_ended_at = -math.inf
        self.sentence_ends: list[float] = []
        self.speech_said: str | None = None
        self.paused_by: object | None = None
        self.paused_since = self.paused_total = 0.0
        self.paused_at_s: float | None = None
        self.wake_lock = asyncio.Lock()  # two windows may both stream frames; the waker takes them one at a time
        self.wake_restarted_at: float | None = None
        self.interrupted_at: float | None = None
        self.command_lock = asyncio.Lock()
        self.typed_command: str | None = None
        self.voice_menu: dict | None = None  # the tts engine's voices, when it offers a choice
        self.enrolling: dict | None = None
        self.enroll_engine: Voiceprint | None = None
        self.state, self.said = "idle", None
        self.attached = False
        self.attach_said: tuple[str, str] | None = None
        self.waiting: str | None = None  # the step the agent is in the middle of while the orb's request waits
        self.background: list[dict] = []  # what the attached agent is running in the background
        self.pending: dict[str, dict] = {}
        self.queue: list[Request] = []
        self.transcript: list[dict] = []
        self.sockets: set[web.WebSocketResponse] = set()
        self.session = {"busy": False, "doing": None, "feed": [], "unread": 0}
        self.seen_id = None
        self.seen_set = False
        self.session_key = None  # the session the feed is read from; another one starts a new first look
        self.heard: set = set()  # replies the user does not need spoken: spoken already, or there at the first look
        self.last_said: str | None = None  # the newest reply, a request's or the session's, for "repeat that"
        self.empty_since: float | None = time.monotonic()
        self.leaving = False
        self.stopping = False
        self.recording: list[np.ndarray] | None = None
        self.hearing: set[object] = set()
        self.stt_in_use = asyncio.Lock()
        self.speaking: asyncio.Task | None = None
        self.waiting_speech: set[asyncio.Task] = set()
        self.tasks: set[asyncio.Task] = set()
        self.played = asyncio.Event()
        self.rendering = False
        self.reported_tts_failure: str | None = None
        # Panels are served under an unguessable prefix that is not the token, so a panel never holds the token
        # and the sandboxed iframe (opaque origin) cannot call anything else here.
        self.page_key = secrets.token_bytes(32)
        self.panels: dict[str, dict] = {}
        self.widgets: dict[str, dict] = {}
        self.widget_entries: dict[str, WidgetEntry] = dict(self.config["widgets"])
        self.widgets_missing: dict[str, str] = {}
        self.feed_runs: dict[str, dict] = {}
        self.action_runs: dict[str, int] = {}
        self.voice = bool(self.config["speak"])
        self.skin_dirs = expand_dirs(self.config["skin_dirs"], home)
        self.skin = skins.select(self.config["skin"], home, self.skin_dirs)
        self.skin_values = skins.option_values(self.skin, self.config["skin_options"].get(self.skin.name, {}))
        self.theme_dirs = expand_dirs(self.config["theme_dirs"], home)
        self.theme = themes.select(self.config["theme"], home, self.theme_dirs)
        self.theme_note: str | None = None
        self.picker_lists = self.installed_pickers()
        self.app = web.Application(middlewares=[self.guard], client_max_size=PANEL_POST_MAX_BYTES)
        self.app.router.add_get("/", self.index)
        self.app.router.add_get("/health", self.health)
        self.app.router.add_get("/pending", self.pending_ids)
        self.app.router.add_post("/reply", self.reply)
        self.app.router.add_post("/ended", self.ended)
        self.app.router.add_get("/panels", self.panels_list)
        self.app.router.add_post("/panels/reveal", self.panels_reveal)
        self.app.router.add_get("/settings/folders", self.settings_folders)
        self.app.router.add_post("/settings/folders", self.settings_folders_change)
        self.app.router.add_post("/settings/reveal", self.settings_reveal)
        self.app.router.add_post("/settings/browse", self.settings_browse)
        self.app.router.add_post("/panel", self.panel_show)
        self.app.router.add_post("/panel/close", self.panel_close)
        self.app.router.add_post("/widget", self.widget_endpoint)
        self.app.router.add_post("/stop", self.stop_server)
        self.app.router.add_post("/window-coming", self.window_coming)
        self.app.router.add_post("/command", self.command_endpoint)
        self.app.router.add_post("/voice", self.voice_endpoint)
        self.app.router.add_post("/enroll", self.enroll_endpoint)
        self.app.router.add_get("/skin/{secret}/{path:.+}", self.skin_file)
        self.app.router.add_get("/theme/{secret}/{path:.+}", self.theme_file)
        self.app.router.add_get("/ws", self.websocket)
        self.app.router.add_get("/p/{secret}/{name}/{path:.*}", self.panel_file)
        self.app.router.add_get("/w/{secret}/{name}/{path:.*}", self.widget_file)
        self.app.router.add_static("/static", WEB, show_index=False)

    # ---- access ----

    @property
    def origin(self) -> str:
        return loopback.origin(self.port)

    def page_secret(self, kind: str, name: str) -> str:
        return hmac.new(self.page_key, f"{kind}/{name}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def asset_name(self, kind: str) -> str:
        return (self.skin if kind == "skin" else self.theme).name

    def asset_base(self, kind: str) -> str:
        return f"/{kind}/{self.page_secret(kind, self.asset_name(kind))}/"

    @property
    def shared_base(self) -> str:
        return f"/p/{self.page_secret('p', '_orb')}/_orb/"

    def panel_theme_path(self, request: web.Request) -> bool:
        return request.path.startswith(f"{self.shared_base}theme/")

    def page_path(self, request: web.Request) -> bool:
        return request.path.startswith(("/p/", "/w/", "/skin/", "/theme/"))

    def token_ok(self, request: web.Request) -> bool:
        given = request.headers.get("X-Orb-Token") or request.query.get("token") or ""
        return secrets.compare_digest(given.encode(), self.token.encode())

    @web.middleware
    async def guard(self, request: web.Request, handler):
        origin = request.headers.get("Origin")
        # A font a theme's panels.css names is a CORS fetch, and a sandboxed panel's origin is opaque: "null".
        if origin is not None and origin != self.origin and not (origin == "null" and self.panel_theme_path(request)):
            raise web.HTTPForbidden(text="foreign origin")
        if not self.page_path(request) and not self.token_ok(request):
            raise web.HTTPForbidden(text="missing or wrong token")
        response = await handler(request)
        # Every file here is read from disk on each request and edited in place; a cached orb.js under a new
        # index.html is a page that half works.
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    # ---- panels and skin ----

    def panels_menu(self) -> dict:
        entries, problems = panels.menu(self.repo_root, self.home)
        return {
            "panels": [{"name": e.name, "title": e.title, "description": e.description, "scope": e.scope,
                        "path": str(e.path) if e.path else None, "shadowed": e.shadowed} for e in entries],
            "problems": problems,
        }

    async def panels_list(self, request: web.Request) -> web.Response:
        try:
            return web.json_response(await asyncio.to_thread(self.panels_menu))
        except pages.PageError as e:
            raise web.HTTPBadRequest(text=str(e))

    async def panels_reveal(self, request: web.Request) -> web.Response:
        body = await request.json()
        try:
            found = next((e for e in panels.menu(self.repo_root, self.home)[0] if e.path and str(e.path) == body.get("path")), None)
            if found is None:
                raise pages.PageError("no such panel folder")
            await asyncio.to_thread(folders.reveal, found.path)
        except pages.PageError as e:
            raise web.HTTPBadRequest(text=str(e))
        return web.json_response({"ok": True})

    def folders_state(self) -> dict:
        return {name: folders.state(kind, self.repo_root, self.home) for name, kind in folders.KINDS.items()}

    async def settings_folders(self, request: web.Request) -> web.Response:
        try:
            return web.json_response(await asyncio.to_thread(self.folders_state))
        except pages.PageError as e:
            raise web.HTTPBadRequest(text=str(e))

    async def settings_folders_change(self, request: web.Request) -> web.Response:
        body = await request.json()
        removed_index = None
        try:
            kind = folders.kind_named(body.get("kind"))
            if isinstance(body.get("add"), str):
                await asyncio.to_thread(folders.add, kind, body["add"], self.repo_root, self.home)
            elif isinstance(body.get("remove"), str):
                removed_index = await asyncio.to_thread(folders.remove, kind, body["remove"], self.repo_root, self.home)
            elif isinstance(body.get("restore"), str):
                await asyncio.to_thread(folders.restore, kind, body["restore"], body.get("index"), self.repo_root, self.home)
            else:
                raise pages.PageError("send add, remove or restore, each a folder")
            if kind.name in ("skin", "theme"):
                await self.reload_picker_dirs()
            answer = await asyncio.to_thread(self.folders_state)
            return web.json_response(answer | ({"removed_index": removed_index} if removed_index is not None else {}))
        except pages.PageError as e:
            raise web.HTTPBadRequest(text=str(e))

    async def reload_picker_dirs(self) -> None:
        config = await asyncio.to_thread(load_for, self.repo_root, self.home)
        self.skin_dirs = expand_dirs(config["skin_dirs"], self.home)
        self.theme_dirs = expand_dirs(config["theme_dirs"], self.home)
        await self.refresh_pickers()

    async def settings_reveal(self, request: web.Request) -> web.Response:
        body = await request.json()
        try:
            kind = folders.kind_named(body.get("kind"))
            path = folders.listed_folder(kind, str(body.get("dir")), self.repo_root, self.home)
            if path is None or not path.is_dir():
                raise pages.PageError("no such folder")
            await asyncio.to_thread(folders.reveal, path)
        except pages.PageError as e:
            raise web.HTTPBadRequest(text=str(e))
        return web.json_response({"ok": True})

    async def settings_browse(self, request: web.Request) -> web.Response:
        try:
            return web.json_response({"path": await asyncio.to_thread(folders.browse_folder)})
        except pages.PageError as e:
            raise web.HTTPBadRequest(text=str(e))

    async def panel_show(self, request: web.Request) -> web.Response:
        """Shows a page from the files posted, or a saved panel named by `saved`, which the server reads from its own
        folder so it can reload it when its files change. A CLI sends both; a server older than `saved` uses the files."""
        body = await request.json()
        try:
            name = panels.valid_name(str(body.get("name", "")))
            source = None
            if body.get("saved"):
                source = panels.find_saved(str(body["saved"]), self.repo_root, self.home)
                if source is None:
                    raise pages.PageError(f"no saved panel named {body['saved']!r}")
                files = await asyncio.to_thread(panels.collect_files, source.path / "index.html")
            else:
                files = {path: base64.b64decode(data) for path, data in (body.get("files") or {}).items()}
        except pages.PageError as e:
            raise web.HTTPBadRequest(text=str(e))
        if name not in panels.BUILTIN and "index.html" not in files:
            raise web.HTTPBadRequest(text="a panel needs an index.html")
        title = str(body.get("title") or (source.title if source else panels.BUILTIN_TITLES.get(name, name)))[:panels.MAX_TITLE_CHARS]
        self.drop_panel(name)
        self.panels[name] = self.page_entry(files, source) | {"title": title}
        if name == "releases":
            self.panels[name]["data"] = await asyncio.to_thread(releases.load, PLUGIN_ROOT / "CHANGELOG.md")
        await self.broadcast(self.panel_message(name))
        if name == "settings":
            await self.broadcast({"type": "call", **self.call_snapshot()})
        return web.json_response({"ok": True, "name": name, "url": self.panel_url(name)})

    @staticmethod
    def page_entry(files: dict[str, bytes], source) -> dict:
        return {"files": files, "source": source, "signature": pages.signature(source.path) if source else None,
                "page_error": None, "feed_error": None, "data": None, "data_at": None, "data_stamp": None}

    def open_pages(self) -> dict[str, dict[str, dict]]:
        return {"panel": self.panels, "widget": self.widgets}

    async def panel_close(self, request: web.Request) -> web.Response:
        name = str((await request.json()).get("name", ""))
        if name not in self.panels:
            raise web.HTTPNotFound(text=f"no open panel named {name!r}")
        self.drop_panel(name)
        await self.drop_queued("panel", name)
        await self.broadcast({"type": "panel_close", "name": name})
        return web.json_response({"ok": True})

    def drop_panel(self, name: str) -> None:
        self.drop_page(self.panels, name)

    async def drop_queued(self, kind: str, name: str) -> None:
        sender = page_sender({"kind": kind, "page": name})
        for dropped in [queued for queued in self.queue if queued.sender == sender]:
            self.queue.remove(dropped)
            await self.notify("error", f"not sent: the {kind} {name} closed", dropped.ref)

    def drop_page(self, open_pages: dict[str, dict], name: str) -> None:
        open_pages.pop(name, None)
        if any(name in pages_of_kind for pages_of_kind in self.open_pages().values()):
            return
        run = self.feed_runs.pop(name, {}).get("run")
        if run:
            run.cancel()

    def installed_pickers(self) -> dict:
        return {"skins": skins.available(self.home, self.skin_dirs), "themes": themes.available(self.home, self.theme_dirs)}

    async def refresh_pickers(self) -> None:
        lists = await asyncio.to_thread(self.installed_pickers)
        if lists != self.picker_lists:
            self.picker_lists = lists
            await self.broadcast({"type": "pickers", **lists})

    async def watch_pages(self) -> None:
        previous: dict[tuple[str, str], tuple] = {}
        while True:
            try:
                await self.retry_missing_widgets()
            except Exception:
                log.exception("missing widgets")
            try:
                await self.refresh_pickers()
            except Exception:
                log.exception("pickers")
            for kind, open_pages in self.open_pages().items():
                for name, page in list(open_pages.items()):
                    try:
                        if page["source"]:
                            now = await asyncio.to_thread(pages.signature, page["source"].path)
                            if pages.settled(previous.get((kind, name)), now, page["signature"]):
                                await self.reload_page(kind, name, page, now)
                            previous[(kind, name)] = now
                        if not is_builtin(page):
                            await self.tend_feed(kind, name, page)
                    except Exception as e:
                        log.exception("%s %s", kind, name)
                        await self.feed_status(kind, name, page, f"stopped: {e!r}")
            await asyncio.sleep(PAGE_POLL_S)

    async def reload_page(self, kind: str, name: str, page: dict, signature: tuple) -> None:
        page["signature"] = signature
        folder = page["source"].path
        try:
            if kind == "panel":
                await asyncio.to_thread(panels.read_manifest, folder)
            else:
                page["source"] = await asyncio.to_thread(widgets.read_manifest, folder, page["source"].scope)
            page["files"] = await asyncio.to_thread(pages.collect_files, folder / "index.html")
        except (pages.PageError, OSError) as e:
            await self.page_status(kind, name, page, f"kept the last page; {e}")
            return
        if self.open_pages()[kind].get(name) is page:
            await self.page_status(kind, name, page, None)
            await self.broadcast(self.page_message(kind, name) | {"in_place": True})

    async def page_status(self, kind: str, name: str, page: dict, error: str | None) -> None:
        before, page["page_error"] = page["page_error"], error
        if before == error:
            return
        await self.broadcast({"type": "page_status", "kind": kind, "name": name, "error": error})
        if error and not before:
            await self.notify("error", f"{kind} {name}: {error}")

    def page_message(self, kind: str, name: str) -> dict:
        return self.panel_message(name) if kind == "panel" else self.widget_message(name)

    async def tend_feed(self, kind: str, name: str, page: dict) -> None:
        """Runs the page's feed when its output is older than `every` and it has not been tried for as long, and
        hands the page the output whenever it changes, whoever wrote it, except while this orb's own run is changing it."""
        open_pages = self.open_pages()[kind]
        if open_pages.get(name) is not page:
            return
        try:
            feed = feeds.read_feed(self.home, self.repo_root, name)
        except feeds.FeedError as e:
            await self.feed_status(kind, name, page, str(e))
            return
        if feed is None:
            await self.feed_status(kind, name, page, None)
            return
        now = time.time()
        output = self.feed_output(feed)
        runs = self.feed_runs.setdefault(name, {"run": None, "tried": 0.0, "found": None})
        idle = not runs["run"] or runs["run"].done()
        if idle and feeds.output_age(output, now) >= feed.every and now - runs["tried"] >= feed.every:
            runs["tried"], runs["found"] = now, feeds.output_stamp(output)
            runs["run"] = self.spawn(self.run_feed(name, feed))
        stamp = feeds.output_stamp(output)
        if not stamp or stamp == page["data_stamp"]:
            return
        if runs["run"] and not runs["run"].done() and stamp != runs["found"]:
            return
        page["data_stamp"] = stamp
        try:
            data = await asyncio.to_thread(feeds.read_output, output)
        except (feeds.FeedError, OSError) as e:
            await self.feed_status(kind, name, page, f"kept the last data; {e}")
            return
        if open_pages.get(name) is not page:
            return
        page["data"], page["data_at"] = data, stamp[0] / 1e9
        await self.broadcast({"type": f"{kind}_data", "name": name, "data": data, "at": page["data_at"]})
        await self.feed_status(kind, name, page, None)

    def orb_env(self) -> dict[str, str]:
        return feeds.orb_env(self.repo_root, self.agent, self.link.session_id)

    def own_feed_output(self, feed: feeds.Feed) -> Path:
        folder = state_dir(self.home, self.repo_root) / "feeds"
        folder.mkdir(exist_ok=True)
        return folder / f"{self.agent}.{feed.name}.json"

    def feed_output(self, feed: feeds.Feed) -> Path:
        """The file this orb reads the feed from: whichever of its own and the shared output the feed wrote last, so a
        feed that changes which one it writes is followed."""
        own, shared = self.own_feed_output(feed), feed.output_path
        stamps = {path: feeds.output_stamp(path) for path in (own, shared)}
        written = [path for path, stamp in stamps.items() if stamp]
        return max(written, key=lambda path: stamps[path][0]) if written else shared

    async def run_feed(self, name: str, feed: feeds.Feed) -> None:
        failed = await feeds.run(feed, self.orb_env(), self.own_feed_output(feed))
        if failed:
            for kind, open_pages in self.open_pages().items():
                if name in open_pages and not is_builtin(open_pages[name]):
                    await self.feed_status(kind, name, open_pages[name], f"refresh failed; {failed}")

    async def page_action(self, message: dict) -> None:
        """Runs one of the user's actions for an open panel or widget and sends back its answer. The page says
        whether the request came with a click, which the browser lets it see in the page's frame; an action that
        needs one is refused without it."""
        ref, page, name = message.get("ref"), str(message.get("page", "")), str(message.get("name", ""))
        kind = "widget" if message.get("kind") == "widget" else "panel"

        async def answer(ok: bool, value) -> None:
            await self.broadcast({"type": "action_result", "ref": ref, "ok": ok, **({"result": value} if ok else {"error": value})})

        if page not in self.open_pages()[kind]:
            return await answer(False, f"no {kind} named {page!r} is open")
        try:
            found = await asyncio.to_thread(actions.read_actions, self.home, self.repo_root, page)
        except actions.ActionError as e:
            return await answer(False, str(e))
        action = found.get(name)
        if action is None:
            log.warning("action %s/%s: not in %s", page, name, actions.actions_dirs(self.home, self.repo_root)[0] / page / "actions.json")
            return await answer(False, f"the {page} {kind} has no action {name!r}")
        if action.click and not message.get("active"):
            return await answer(False, f"{name} works only during a click or key press")
        if self.action_runs.get(page, 0) >= ACTIONS_AT_ONCE:
            return await answer(False, "busy")
        self.action_runs[page] = self.action_runs.get(page, 0) + 1
        log.info("action %s/%s", page, name)
        try:
            result = await actions.run(action, message.get("args"), self.orb_env())
        except actions.ActionError as e:
            log.warning("action %s/%s failed: %s", page, name, e)
            return await answer(False, str(e))
        finally:
            self.action_runs[page] -= 1
        await answer(True, result)

    async def allowed_command(self, name, argument) -> commands.Command:
        try:
            allowed = (await asyncio.to_thread(load_for, self.repo_root, self.home))["commands"]
        except ConfigError as e:
            raise commands.CommandError(str(e))
        return commands.parse(name, argument, allowed)

    async def run_command(self, command: commands.Command) -> str | None:
        """None once the transcript shows it ran, otherwise why not."""
        if self.command_lock.locked():
            return "another command is already waiting to run"
        async with self.command_lock:
            held_until = time.monotonic() + COMMAND_HOLD_S
            while await asyncio.to_thread(self.link.turn_open) or self.busy:
                if time.monotonic() > held_until:
                    return f"the session stayed busy for {COMMAND_HOLD_S // 60} minutes; /{command.name} was not sent"
                await asyncio.sleep(COMMAND_POLL_S)
            self.typed_command = command.name
            try:
                return await self.type_and_confirm(command)
            finally:
                self.typed_command = None
                self.spawn(self.send_queued())

    async def type_and_confirm(self, command: commands.Command) -> str | None:
        try:
            sent = await asyncio.to_thread(self.link.send_command, command)
        except (terminal.NoAdapter, agents.LinkError) as e:
            return str(e)
        log.info("command /%s sent to the session", command.name)
        typed_at = time.monotonic()
        confirm_until = typed_at + COMMAND_CONFIRM_S.get(command.name, COMMAND_CONFIRM_DEFAULT_S)
        announces = getattr(self.link, "announces_start", None)
        announced = announces is not None and await asyncio.to_thread(announces, command.name)
        started = not announced
        while time.monotonic() < confirm_until:
            await asyncio.sleep(COMMAND_POLL_S)
            if await asyncio.to_thread(self.link.command_ran, command.name, sent):
                log.info("command /%s ran", command.name)
                return None
            started = started or await asyncio.to_thread(self.link.command_started, command.name, sent)
            if not started and time.monotonic() > typed_at + COMMAND_START_S:
                return self.link.not_started(command.name)
        return self.link.unconfirmed(command.name)

    async def command_endpoint(self, request: web.Request) -> web.Response:
        """Answers before the command runs: the agent asking is the turn the command waits for."""
        body = await request.json()
        try:
            command = await self.allowed_command(body.get("name"), body.get("argument"))
        except commands.CommandError as e:
            return web.json_response({"error": str(e)}, status=400)

        async def run() -> None:
            failed = await self.run_command(command)
            await (self.notify("error", failed) if failed else self.notify("info", f"/{command.name} ran"))
        self.spawn(run())
        return web.json_response({"queued": command.line}, status=202)

    async def page_command(self, message: dict) -> None:
        ref = message.get("ref")

        async def answer(failed: str | None) -> None:
            await self.broadcast({"type": "command_result", "ref": ref, "ok": failed is None,
                                  **({"result": {"ran": True}} if failed is None else {"error": failed})})

        if not message.get("active"):
            return await answer("orb.command works only during a click or key press")
        if message.get("argument"):
            return await answer("orb.command from a page takes no argument")
        try:
            command = await self.allowed_command(message.get("name"), "")
        except commands.CommandError as e:
            return await answer(str(e))
        log.info("command /%s asked for by the %s %s", command.name, message.get("kind"), message.get("page"))
        await answer(await self.run_command(command))

    async def feed_status(self, kind: str, name: str, page: dict, error: str | None) -> None:
        """Marks the page from a failure until new data arrives or the feed is removed, and says why when it first
        fails; while it stays failing, the mark carries the latest reason."""
        before, page["feed_error"] = page["feed_error"], error
        if before == error:
            return
        await self.broadcast({"type": "feed_status", "kind": kind, "name": name, "error": error})
        if error and not before:
            await self.notify("error", f"{kind} {name}: {error}")

    def panel_url(self, name: str) -> str:
        return f"/p/{self.page_secret('p', name)}/{name}/index.html"

    def panel_message(self, name: str) -> dict:
        panel = self.panels[name]
        return {"type": "panel", "name": name, "title": panel["title"], "url": self.panel_url(name),
                "builtin": name in panels.BUILTIN, "files": sorted(panel["files"]), "data": panel["data"], "data_at": panel["data_at"],
                "feed_error": panel["feed_error"]}

    async def widget_endpoint(self, request: web.Request) -> web.Response:
        body = await request.json()
        name, on = str(body.get("name", "")), bool(body.get("on"))
        problem = await (self.widget_on(name) if on else self.widget_off(name))
        if problem:
            raise web.HTTPNotFound(text=problem)
        return web.json_response({"ok": True, "name": name, "on": on})

    async def widget_on(self, name: str) -> str | None:
        problem = await self.show_widget(name)
        if problem is None:
            self.widgets_missing.pop(name, None)
            self.remember_widget(name, {"on": True})
            await self.broadcast_widgets_installed()
        return problem

    async def show_widget(self, name: str) -> str | None:
        try:
            widget = await asyncio.to_thread(widgets.find, name, self.repo_root, self.home)
            if widget is None:
                return f"no widget named {name!r} is installed (orb widgets list shows those)"
            files = await asyncio.to_thread(pages.collect_files, widget.path / "index.html")
        except (pages.PageError, OSError) as e:
            return str(e)
        self.drop_page(self.widgets, name)
        self.widgets[name] = self.page_entry(files, widget)
        if is_builtin(self.widgets[name]):
            self.hand_builtin_data(self.widgets[name])
        await self.broadcast(self.widget_message(name))
        return None

    async def widget_off(self, name: str) -> str | None:
        if name not in self.widgets and name not in self.widget_entries:
            try:
                installed = await asyncio.to_thread(widgets.find, name, self.repo_root, self.home) is not None
            except pages.PageError as e:
                return str(e)
            if not installed:
                return f"no widget named {name!r} is installed or on"
        self.drop_page(self.widgets, name)
        await self.drop_queued("widget", name)
        self.widgets_missing.pop(name, None)
        self.remember_widget(name, {"on": False})
        await self.broadcast({"type": "widget_close", "name": name})
        await self.broadcast_widgets_installed()
        return None

    def remember_widget(self, name: str, entry: WidgetEntry) -> None:
        self.widget_entries[name] = {**self.widget_entries.get(name, {}), **entry}
        save_widget(self.home, self.repo_root, name, entry)

    async def place_widget(self, name: str, place: dict) -> None:
        if name not in self.widgets:
            return
        try:
            kept = {key: float(place[key]) for key in (*WIDGET_PLACE_KEYS, *(k for k in WIDGET_PANE_KEYS if k in place))}
            validate_widget_entry(kept, f"widget {name} place")
        except (KeyError, TypeError, ValueError, OverflowError, ConfigError) as e:
            log.warning("widget %s: place refused: %s", name, e)
            return
        self.remember_widget(name, kept)
        await self.broadcast({"type": "widget_place", "name": name, **kept})

    async def show_saved_widgets(self) -> None:
        for name in sorted(widgets_on(self.widget_entries)):
            problem = await self.show_widget(name)
            if problem:
                self.widgets_missing[name] = problem
                log.warning("widget %s: %s", name, problem)

    async def retry_missing_widgets(self) -> None:
        """A widget on in the config that could not be shown at start is tried again on every poll, so a folder
        that arrives later shows without a restart."""
        for name in list(self.widgets_missing):
            problem = await self.show_widget(name)
            if name not in self.widgets_missing:
                if problem is None and not self.widget_entries.get(name, {}).get("on"):
                    self.drop_page(self.widgets, name)
                    await self.broadcast({"type": "widget_close", "name": name})
                continue
            if problem is None:
                del self.widgets_missing[name]
            elif problem == self.widgets_missing[name]:
                continue
            else:
                self.widgets_missing[name] = problem
            await self.broadcast_widgets_installed()

    async def broadcast_widgets_installed(self) -> None:
        await self.broadcast({"type": "widgets_installed", **self.widgets_installed()})

    def widgets_installed(self) -> dict:
        try:
            installed, _ = widgets.list_installed(self.repo_root, self.home)
        except pages.PageError:
            installed = []
        return {"installed": [w.describe() for w in installed if w.name not in self.widgets_missing],
                "missing": [{"name": name, "reason": reason} for name, reason in self.widgets_missing.items()]}

    def widget_url(self, name: str) -> str:
        return f"/w/{self.page_secret('w', name)}/{name}/index.html"

    def widget_message(self, name: str) -> dict:
        page = self.widgets[name]
        widget, saved = page["source"], self.widget_entries.get(name, {})
        return {"type": "widget", "name": name, "url": self.widget_url(name), "files": sorted(page["files"]), "description": widget.description,
                "corner": widget.corner, "x": saved.get("x"), "y": saved.get("y"),
                "width": saved.get("width", widget.width), "height": saved.get("height", widget.height),
                "pane_width": saved.get("pane_width"), "pane_height": saved.get("pane_height"),
                "data": page["data"], "data_at": page["data_at"], "feed_error": page["feed_error"],
                "page_error": page["page_error"]}

    def widgets_snapshot(self) -> dict:
        return self.widgets_installed() | {"shown": [self.widget_message(n) for n in self.widgets]}

    async def widget_file(self, request: web.Request) -> web.Response:
        return self.page_file(request, "w", self.widgets)

    async def panel_file(self, request: web.Request) -> web.Response:
        return self.page_file(request, "p", self.panels)

    def page_file(self, request: web.Request, kind: str, open_pages: dict[str, dict]) -> web.Response:
        name, path = request.match_info["name"], request.match_info["path"]
        if not secrets.compare_digest(request.match_info["secret"].encode(), self.page_secret(kind, name).encode()):
            raise web.HTTPForbidden(text="unknown page path")
        if name == "_orb":
            guarded = page_headers(())
            if path.startswith("theme/"):
                found = themes.theme_file(self.theme, path.removeprefix("theme/"))
                if found is None:
                    raise web.HTTPNotFound(text="not in the theme's folder")
                return web.FileResponse(found, headers=guarded | {"Access-Control-Allow-Origin": "*"})
            if path not in ("panel.js", "choices.js", "panel.css"):
                raise web.HTTPNotFound()
            return web.FileResponse(WEB / path, headers=guarded)
        page = open_pages.get(name)
        if not page or path not in page["files"]:
            raise web.HTTPNotFound(text="no such page file")
        guarded = page_headers(getattr(page["source"], "allow", ()))
        data = page["files"][path]
        if path == "index.html" or "popout" in request.query:
            return web.Response(text=self.inject_panel_api(data.decode("utf-8", "replace")), content_type="text/html",
                                headers=guarded | {"Cache-Control": "no-store"})
        return web.Response(body=data, content_type=mimetypes.guess_type(path)[0] or "application/octet-stream", headers=guarded)

    def inject_panel_api(self, html: str) -> str:
        base = self.shared_base
        tags = (f'<link rel="stylesheet" href="{base}panel.css">' + self.theme_tags(f"{base}theme/panels.css", "panels.css")
                + f'<script src="{base}panel.js"></script><script src="{base}choices.js"></script>')
        match = re.search(r"<head[^>]*>", html, re.I)
        if match:
            return html[:match.end()] + tags + html[match.end():]
        return tags + html

    def theme_tags(self, href: str, sheet: str) -> str:
        """After a page's default stylesheet: the theme's tokens, then its own sheet for that page, so both win over
        the default and anything the page itself styles later wins over them."""
        css = themes.token_css(self.theme)
        tags = f'<style id="orb-theme">{css}</style>' if css else ""
        if sheet in self.theme.sheets:
            tags += f'<link rel="stylesheet" href="{href}">'
        return tags

    def require_asset_secret(self, request: web.Request, kind: str) -> None:
        if not secrets.compare_digest(request.match_info["secret"].encode(), self.page_secret(kind, self.asset_name(kind)).encode()):
            raise web.HTTPForbidden(text="unknown asset path")

    async def theme_file(self, request: web.Request) -> web.Response:
        self.require_asset_secret(request, "theme")
        path = themes.theme_file(self.theme, request.match_info["path"])
        if path is None:
            raise web.HTTPNotFound(text="not in the theme's folder")
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})

    async def skin_file(self, request: web.Request) -> web.Response:
        self.require_asset_secret(request, "skin")
        path = skins.skin_file(self.skin, request.match_info["path"])
        if path is None:
            raise web.HTTPNotFound(text="not in the skin's folder")
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})

    async def set_tts_engine(self, name: str) -> None:
        """Switches this repo's orb to another installed tts engine, saved for this repo. Speech in progress stops;
        an engine that fails to load leaves the current one speaking and says why."""
        if self.tts is None or name == self.tts.name or name not in await asyncio.to_thread(engines.available, "tts", self.home):
            return
        await self.notify("info", f"switching the voice to {name}…")
        failed = await self.use_tts(self.config["tts"] | {"engine": name})
        if failed:
            await self.notify("error", f"voice {name}: {failed}")
            return

        def update(data: dict) -> None:
            saved = data.get("tts") if isinstance(data.get("tts"), dict) else {}
            data["tts"] = {**saved, "engine": name}

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        log.info("speech engine switched to %s", name)
        await self.broadcast(self.speech_message())

    async def set_stt_engine(self, name: str) -> None:
        """Switches this repo's orb to another installed stt engine, saved for this repo. A clip being transcribed
        finishes on the old engine; an engine that fails to load leaves the current one listening and says why."""
        if self.stt is None or name == self.stt.name or name not in await asyncio.to_thread(engines.available, "stt", self.home):
            return
        await self.notify("info", f"switching transcription to {name}…")
        failed = await self.use_stt(self.config["stt"] | {"engine": name})
        if failed:
            await self.notify("error", f"transcription {name}: {failed}")
            return

        def update(data: dict) -> None:
            saved = data.get("stt") if isinstance(data.get("stt"), dict) else {}
            data["stt"] = {**saved, "engine": name}

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        log.info("transcription engine switched to %s", name)
        await self.broadcast(self.speech_message())

    async def use_stt(self, settings: dict) -> str | None:
        name = settings["engine"]
        try:
            stt = await asyncio.to_thread(Stt, lambda n: engine_settings(settings | ({"engine": n} if n else {})), self.home, launch=self.launch)
        except EngineError as e:
            return str(e)
        if stt.name != name:
            reason = stt.fallback_reason
            await asyncio.to_thread(stt.close)
            return reason
        async with self.stt_in_use:
            old, self.stt = self.stt, stt
        await asyncio.to_thread(old.close)
        self.config["stt"].update(settings)
        return None

    async def use_tts(self, settings: dict) -> str | None:
        name = settings["engine"]
        try:
            tts = await asyncio.to_thread(Tts, lambda n: engine_settings(settings | ({"engine": n} if n else {})), self.call_for, self.home, launch=self.launch)
        except EngineError as e:
            return str(e)
        if tts.name != name:
            reason = tts.fallback_reason
            await asyncio.to_thread(tts.close)
            return reason
        await self.stop_speaking()
        if self.state == "speaking":
            await self.set_state(self.resume_state())
        old, self.tts = self.tts, tts
        self.config["tts"].update(settings)
        await asyncio.to_thread(old.close)
        self.voice_menu = self.menu_of(await asyncio.to_thread(self.tts.voices))
        return None

    async def set_tts_voice(self, voice_id: str) -> None:
        """Saves the voice in the current engine's block for this repo, so each engine keeps its own voice; the next
        sentence carries it."""
        menu = self.voice_menu
        if self.tts is None or menu is None or voice_id == menu["current"] or voice_id not in [v["id"] for v in menu["voices"]]:
            return
        engine = self.tts.name
        log.info("voice for %s switched to %s", engine, voice_id)

        def update(data: dict) -> None:
            saved = data.get("tts") if isinstance(data.get("tts"), dict) else {}
            block = saved.get(engine) if isinstance(saved.get(engine), dict) else {}
            data["tts"] = {**saved, engine: {**block, "voice": voice_id}}

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        self.config["tts"][engine] = {**(self.config["tts"].get(engine) or {}), "voice": voice_id}
        self.voice_menu = self.menu_of(menu["voices"])
        await self.broadcast({"type": "voices", "voices": self.voice_menu, "volume": self.volume})

    async def set_tts_stream(self, on: bool) -> None:
        if self.tts is None or on == self.config["tts"].get("stream", False):
            return

        def update(data: dict) -> None:
            saved = data.get("tts") if isinstance(data.get("tts"), dict) else {}
            data["tts"] = {**saved, "stream": on}

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        self.config["tts"]["stream"] = on
        log.info("speech streaming switched %s", "on" if on else "off")
        await self.broadcast(self.speech_message())

    def stream_state(self) -> dict | None:
        return None if self.tts is None else stream_menu(self.tts.name, self.tts.streams, self.config["tts"].get("stream", False))

    def call_for(self, engine: str) -> dict:
        return tts_call_settings(self.config["tts"], self.agent, engine)

    def menu_of(self, catalogue: list[dict] | None) -> dict | None:
        return voice_menu(catalogue, self.config["tts"].get(self.tts.name, {}).get("voice"))

    @property
    def speech_off(self) -> str | None:
        return "; ".join(self.load_failures[kind] for kind in sorted(self.load_failures)) or None

    def speech_message(self) -> dict:
        return {"type": "engines", "engines": self.engines_snapshot(), "voices": self.voice_menu, "volume": self.volume, "stream": self.stream_state(), "voice": bool(self.stt and self.tts),
                "loading": self.loading, "speech_off": self.speech_off, **self.engine_names()}

    def engine_names(self) -> dict:
        return {"tts_engines": engines.available("tts", self.home) if self.tts else [],
                "stt_engines": engines.available("stt", self.home) if self.stt else []}

    def begin_loading(self) -> None:
        """Loads what `loaders` names, each kind on a daemon thread of its own so the window is up while a first run
        downloads models, each kind clearing when it finishes, and the server can exit without waiting for a load."""
        loop = asyncio.get_running_loop()
        for kind, load in self.loaders.items():
            threading.Thread(target=self.load_kind, args=(loop, kind, load), daemon=True).start()

    def load_kind(self, loop: asyncio.AbstractEventLoop, kind: str, load) -> None:
        try:
            engine = load(lambda progress: self.on_loop(loop, self.said_loading(kind, progress)))
        except (EngineError, waking.WakeOff) as e:
            self.on_loop(loop, self.load_failed(kind, str(e)))
        except Exception as e:
            log.exception("loading the %s engine raised", kind)
            self.on_loop(loop, self.load_failed(kind, f"{kind} failed to load: {e!r}"))
        else:
            self.on_loop(loop, self.load_finished(kind, engine))

    def on_loop(self, loop: asyncio.AbstractEventLoop, coro) -> None:
        try:
            loop.call_soon_threadsafe(self.spawn, coro)
        except RuntimeError:
            coro.close()

    async def said_loading(self, kind: str, progress: str) -> None:
        self.loading[kind] = progress
        await self.broadcast(self.speech_message())

    async def load_failed(self, kind: str, reason: str) -> None:
        self.loading.pop(kind, None)
        if kind == "wake":
            self.wake_off = reason
            log.warning("wake word off: %s", reason)
            await self.broadcast({"type": "wake", "wake": self.wake_snapshot()})
        else:
            self.load_failures[kind] = reason
            log.error("%s", reason)
        await self.broadcast(self.speech_message())

    async def load_finished(self, kind: str, engine) -> None:
        catalogue = await asyncio.to_thread(engine.voices) if kind == "tts" else None
        self.loading.pop(kind, None)
        log.info("%s engine ready", kind)
        if kind == "wake":
            self.waker = engine
            await self.broadcast({"type": "wake", "wake": self.wake_snapshot()})
        else:
            if kind == "stt":
                self.stt = engine
            else:
                engine.call_for = self.call_for
                self.tts = engine
                self.voice_menu = self.menu_of(catalogue)
            if engine.fallback_reason:
                await self.notify("error", f"{kind}: {engine.fallback_reason}")
        await self.broadcast(self.speech_message())

    def engines_snapshot(self) -> dict:
        return {kind: {"name": engine.name, "fallback_reason": engine.fallback_reason} if engine else None
                for kind, engine in (("stt", self.stt), ("tts", self.tts))}

    async def speak_text(self, text: str, said: str | None = None) -> None:
        """A panel's orb.speak or a transcript speaker: read the text aloud in the orb's voice, no agent turn. Only while
        idle, like a request."""
        if not text.strip() or self.state != "idle" or self.speech_held or not self.tts:
            return
        log.info("the page asked to read %d chars aloud", len(text))
        self.last_said = text
        await self.set_state("speaking", said)
        self.speaking = asyncio.create_task(self.say(text, said=said))

    async def stop_speaking(self) -> None:
        if self.speaking and not self.speaking.done():
            self.speaking.cancel()
            try:
                await self.speaking
            except asyncio.CancelledError:
                pass

    async def set_skin(self, name: str) -> None:
        """Switches this repo's orb to another installed skin, saved for this repo; every window reloads to draw it."""
        if name == self.skin.name or name not in await asyncio.to_thread(skins.available, self.home, self.skin_dirs):
            return
        self.skin = await asyncio.to_thread(skins.select, name, self.home, self.skin_dirs)
        log.info("skin switched to %s", self.skin.name)
        saved = self.config["skin_options"].get(self.skin.name, {})
        self.skin_values = skins.option_values(self.skin, saved)

        def update(data: dict) -> None:
            data["skin"] = self.skin.name

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        await self.broadcast({"type": "skin", "name": self.skin.name})

    async def set_theme(self, name: str) -> None:
        if name == self.theme.name or name not in await asyncio.to_thread(themes.available, self.home, self.theme_dirs):
            return
        self.theme = await asyncio.to_thread(themes.select, name, self.home, self.theme_dirs)
        notes = []
        wanted = self.theme.skin
        skin_switched = False
        if wanted and wanted != self.skin.name:
            if wanted in await asyncio.to_thread(skins.available, self.home, self.skin_dirs):
                self.skin = await asyncio.to_thread(skins.select, wanted, self.home, self.skin_dirs)
                skin_switched = True
                self.skin_values = skins.option_values(self.skin, self.config["skin_options"].get(self.skin.name, {}))
            else:
                notes.append(f"the {self.theme.name} theme names the {wanted} skin, which is not installed; "
                             f"keeping {self.skin.name}")
        speech = self.theme.tts if self.tts else None
        if speech:
            engine, settings, failed = speech["engine"], overlay("tts", self.config["tts"], speech), None
            if engine not in await asyncio.to_thread(engines.available, "tts", self.home):
                failed = "which is not installed"
            elif engine != self.tts.name or engines.load_settings("tts", engine_settings(settings)) != engines.load_settings("tts", engine_settings(self.config["tts"])):
                failed = await self.use_tts(settings)
                failed = failed and f"which did not load ({failed})"
            elif settings != self.config["tts"]:
                self.config["tts"].update(settings)
                self.voice_menu = self.menu_of(self.voice_menu and self.voice_menu["voices"])
            if failed:
                notes.append(f"the {self.theme.name} theme names the {engine} speech engine, {failed}; keeping {self.tts.name}")
                speech = None
        self.theme_note = "; ".join(notes) or None
        if self.theme_note:
            log.warning("theme: %s", self.theme_note)
        log.info("theme switched to %s (skin %s)", self.theme.name, self.skin.name)

        def update(data: dict) -> None:
            data["theme"] = self.theme.name
            if skin_switched:
                data["skin"] = self.skin.name
            if speech:
                data["tts"] = overlay("tts", data["tts"] if isinstance(data.get("tts"), dict) else {}, speech)

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        await self.broadcast({"type": "theme", "name": self.theme.name})

    async def set_skin_option(self, name: str, value: str) -> None:
        option = self.skin.options.get(name)
        if option is None or value not in option.choices:
            return
        self.skin_values[name] = value
        options = self.config["skin_options"]
        self.config.values["skin_options"] = {**options, self.skin.name: {**options.get(self.skin.name, {}), name: value}}

        def update(data: dict) -> None:
            saved = data.get("skin_options") if isinstance(data.get("skin_options"), dict) else {}
            mine = saved.get(self.skin.name) if isinstance(saved.get(self.skin.name), dict) else {}
            data["skin_options"] = {**saved, self.skin.name: {**mine, name: value}}

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        await self.broadcast({"type": "skin_option", "option": name, "value": value})

    async def set_label_place(self, place: str) -> None:
        if place not in LABEL_PLACES:
            return
        self.config.values["label_place"] = place
        await asyncio.to_thread(save_label_place, self.home, self.repo_root, place)
        await self.broadcast({"type": "label_place", "place": place})

    async def set_tab_order(self, order) -> None:
        if not isinstance(order, list) or not all(isinstance(n, str) for n in order):
            return
        self.config.values["tab_order"] = order
        await asyncio.to_thread(save_tab_order, self.home, self.repo_root, order)
        await self.broadcast({"type": "tab_order", "order": order})

    async def set_skin_size(self, value: float) -> None:
        """Kept per skin in the user's config for this repo, so each skin comes back at the size it was left at."""
        size = clamp_size(value)
        self.config.values["skin_sizes"] = {**self.config["skin_sizes"], self.skin.name: size}
        await asyncio.to_thread(save_skin_size, self.home, self.repo_root, self.skin.name, size)
        await self.broadcast({"type": "skin_size", "value": size})

    # ---- page ----

    async def index(self, request: web.Request) -> web.Response:
        html = (WEB / "index.html").read_text(encoding="utf-8")
        theme = self.theme_tags(f"{self.asset_base('theme')}orb.css", "orb.css")
        escaped = {key: html_text.escape(value) for key, value in {"TOKEN": self.token, "REPO": self.repo_root.name, "AGENT": self.link.name}.items()}
        for key, value in {**escaped, "THEME": theme}.items():
            html = html.replace("{{" + key + "}}", value)
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response(self.snapshot() | {"ok": True, "pid": os.getpid(), "windows": len(self.sockets)})

    def snapshot(self) -> dict:
        return {"type": "snapshot", "state": self.state, "attached": self.attached, "agent": self.link.name,
                "attach_text": self.link.describe(self.attached), "attach_note": self.link.note(self.attached), "label_place": self.config["label_place"], "tab_order": self.config["tab_order"], "repo": str(self.repo_root),
                "engines": self.engines_snapshot(), "capture": self.capture_snapshot(), **self.engine_names(),
                "voices": self.voice_menu, "volume": self.volume, "stream": self.stream_state(), "loading": self.loading, "speech_off": self.speech_off,
                "render": self.config["render"], "rendering": self.rendering,
                "voice": bool(self.stt and self.tts), "speak": self.voice, "said": self.said, "mute_key": self.config["mute_key"], "panels_key": self.config["panels_key"], "wake": self.wake_snapshot(), "enrolling": self.enroll_snapshot(), "ptt_key": self.config["ptt_key"], "speed": self.speed, "background": self.background, "waiting": self.waiting, "session": self.session,
                "skin": self.skin.describe() | {"base": self.asset_base("skin"), "values": self.skin_values, "size": size_for(self.config["skin_sizes"], self.skin.name)}, "skin_key": self.config["skin_key"],
                **self.installed_pickers(),
                "theme": self.theme.describe() | {"note": self.theme_note},
                "panels": [self.panel_message(name) for name in self.panels],
                "widgets": self.widgets_snapshot(),
                "call": self.call_snapshot(),
                "transcript": self.transcript[-50:]}

    # ---- requests and replies ----

    async def pending_ids(self, request: web.Request) -> web.Response:
        return web.json_response({"pending": sorted(self.pending)})

    async def pending_request(self, request: web.Request) -> tuple[str, dict]:
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="JSON body expected")
        request_id = str(body.get("req", ""))
        if request_id not in self.pending:
            raise web.HTTPNotFound(text="no such pending request")
        return request_id, body

    async def reply(self, request: web.Request) -> web.Response:
        request_id, body = await self.pending_request(request)
        self.pending.pop(request_id)
        await self.deliver_reply(request_id, str(body.get("text", "")))
        return web.json_response({"ok": True})

    async def ended(self, request: web.Request) -> web.Response:
        request_id, _ = await self.pending_request(request)
        await self.end_interrupted(request_id, f"{self.link.name}'s turn ended without a reply for the orb")
        return web.json_response({"ok": True})

    async def end_interrupted(self, request_id: str, reason: str) -> None:
        self.pending.pop(request_id)
        entry = self.entry(request_id)
        entry["status"] = "interrupted"
        await self.broadcast({"type": "interrupted", "req": request_id, "ref": entry.get("ref")})
        await self.notify("info", reason, entry.get("ref"))
        await self.set_state_after_a_turn("idle")

    async def watch_wait(self, request_id: str) -> None:
        """While the request is out, says what the agent is in the middle of whenever that holds for a few polls."""
        seen, steady = None, 0
        try:
            while request_id in self.pending:
                now = await asyncio.to_thread(self.link.waiting)
                steady = steady + 1 if now == seen else 1
                seen = now
                shown = now if steady >= WAIT_STEADY_POLLS else None
                if shown != self.waiting:
                    self.waiting = shown
                    await self.broadcast({"type": "waiting", "text": shown})
                await asyncio.sleep(WAIT_POLL_S)
        finally:
            if self.waiting is not None:
                self.waiting = None
                await self.broadcast({"type": "waiting", "text": None})

    async def watch_session(self) -> None:
        """The session's own busy state and feed, so a turn typed in the terminal shows here as it does for the
        orb's, and its reply is spoken. The first read of a session marks everything already in its feed as seen and
        heard: only replies from now on are spoken or missed."""
        while True:
            if self.attached:
                try:
                    activity = await asyncio.to_thread(self.link.activity)
                except (agents.LinkError, OSError, ValueError) as e:
                    log.warning("session activity: %s", e)
                    activity = None
                if activity is not None:
                    key = activity.get("session")
                    if not self.seen_set or key != self.session_key:
                        if self.seen_set:
                            await self.drop_queue(f"{self.link.name} is in another session now")
                        self.seen_id, self.seen_set, self.session_key = newest_final(activity["feed"]), True, key
                        self.heard = {item["id"] for item in activity["feed"] if undelivered_final(item)}
                    await self.speak_session_reply(activity["feed"])
                    await self.announce_session(activity)
            await asyncio.sleep(SESSION_POLL_S)

    async def speak_session_reply(self, feed: list[dict]) -> None:
        """Speaks the oldest reply no request delivered (a turn typed in the terminal, or one the agent started when
        a background task finished), one at a time and only while the orb is idle with a window to hear it, so it
        never talks over listening, a request or other speech. Stop cuts it off like any reply."""
        if not self.tts or not self.sockets or self.state != "idle" or self.speech_held:
            return
        reply = next((item for item in feed if undelivered_final(item) and item["id"] not in self.heard), None)
        if reply is None:
            return
        self.heard.add(reply["id"])
        self.last_said = reply["text"]
        if not self.voice:
            return  # muted: the reply stays missed until the window is looked at, and unmuting does not read it
        await self.set_state("speaking", reply["id"])
        self.speaking = asyncio.create_task(self.speak(reply["text"], said=reply["id"]))

    async def announce_session(self, activity: dict) -> None:
        session = {k: v for k, v in activity.items() if k != "session"}
        session["unread"] = len(unread(activity["feed"], self.seen_id))
        if session != self.session:
            previous = {item["id"]: item for item in self.session["feed"]}
            self.session = session
            await self.broadcast({"type": "session", **{k: v for k, v in session.items() if k != "feed"},
                                  "feed": [item for item in session["feed"] if previous.get(item["id"]) != item],
                                  "order": [item["id"] for item in session["feed"]]})
            if not session["busy"] and self.queue:
                self.spawn(self.send_queued())

    async def mark_seen(self) -> None:
        """The user looked at the window: whatever has finished is no longer missed."""
        self.seen_id = newest_final(self.session["feed"])
        await self.announce_session(self.session)

    async def announce_tasks(self) -> None:
        try:
            tasks = await asyncio.to_thread(self.link.background_tasks) if self.attached else []
        except agents.LinkError as e:
            log.warning("background tasks: %s", e)
            return
        if not same(tasks, self.background):
            self.background = tasks
            await self.broadcast({"type": "background", "tasks": tasks})
            await self.hand_builtin_widgets_data()

    def hand_builtin_data(self, page: dict) -> None:
        page["data"], page["data_at"] = {"agents": [t for t in self.background if t["kind"] == "agent"]}, time.time()

    async def hand_builtin_widgets_data(self) -> None:
        for name, page in list(self.widgets.items()):
            if is_builtin(page):
                self.hand_builtin_data(page)
                await self.broadcast({"type": "widget_data", "name": name, "data": page["data"], "at": page["data_at"]})

    async def announce_attachment(self) -> None:
        said = (self.link.describe(self.attached), self.link.note(self.attached))
        if said != self.attach_said:
            self.attach_said = said
            await self.broadcast({"type": "attached", "attached": self.attached, "text": said[0], "note": said[1]})

    async def deliver_reply(self, request_id: str, text: str) -> None:
        entry = self.entry(request_id)
        log.info("reply %s: %d chars", request_id, len(text))
        entry["reply"], entry["status"] = text, "answered"
        if text.strip():
            self.last_said = text
        await self.broadcast({"type": "reply", "req": request_id, "text": text, "ref": entry.get("ref")})
        if self.speaking and not self.speaking.done():
            self.speaking.cancel()
            try:
                await self.speaking
            except asyncio.CancelledError:
                pass
        if self.tts and self.voice and entry.get("speak", True) and text.strip():
            self.speaking = asyncio.create_task(self.speak(text, follow_up=entry.get("woken", False)))
        else:
            await self.set_state_after_a_turn("idle")

    async def set_state_after_a_turn(self, state: str) -> None:
        if self.call is not None and self.call.holding_clip:
            state = "transcribing" if self.call.recording is None else "listening"
        await self.set_state(state)

    def entry(self, request_id: str) -> dict:
        return next(e for e in self.transcript if e.get("req") == request_id)

    @property
    def busy(self) -> bool:
        return self.state != "idle"

    async def ask(self, text: str, speak: bool = True, ref=None, woken: bool = False, sender: str | None = None) -> None:
        """Queues one request for the agent; blank text is never queued. `ref` is the page's own id for a panel's
        `orb.send`, echoed on the reply, or on the refusal of blank text, so the page can settle it; `sender` names
        that page, and the agent receives the text marked as the page's rather than as the user's words."""
        text = text.strip()
        if text and any(queued.sender == sender for queued in self.queue):
            await self.notify("error", "not sent: this page already has a request waiting", ref)
        elif text:
            await self.submit(Request(text, speak, ref, woken, sender))
        elif ref is not None:
            await self.notify("info", "nothing to send: the text was empty", ref)

    async def typed(self, text: str, ref) -> None:
        text = text.strip()
        if text:
            if self.waker:
                self.waker.follow_up.close()
            await self.submit(Request(text, ref=ref, from_user=True))

    def blocked(self) -> bool:
        return self.busy or self.speech_held or self.session["busy"] or self.typed_command is not None

    def must_wait(self) -> bool:
        return self.blocked() or bool(self.queue)

    def ready(self) -> bool:
        follow_up = self.waker is not None and self.waker.follow_up.is_open(time.monotonic())
        return bool(self.queue) and not self.blocked() and bool(self.sockets) and not follow_up

    async def send_queued_after(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        while self.waker is not None and self.waker.follow_up.is_open(time.monotonic()):
            await asyncio.sleep(self.waker.follow_up.until - time.monotonic())
        await self.send_queued()

    def wait_notice(self) -> str:
        if self.typed_command is not None and not (self.pending or self.session["busy"]):
            return (f"The orb is waiting on /{self.typed_command}, which it typed into the session and which has not shown "
                    f"yet. If it never runs, type /{self.typed_command} yourself. I'll send that after")
        if self.pending or self.session["busy"]:
            return f"{self.link.name} is busy; I'll send that when it finishes"
        return "I'll send that next"

    async def submit(self, request: "Request") -> None:
        """Every request joins the queue, and the one sender sends it when its turn comes: now, if nothing is in the
        way. Never into a running turn, where Claude Code declines it as not the user's (the spec's measurement)."""
        waiting = self.must_wait()
        self.queue.append(request)
        if waiting:
            await self.notify("info", self.wait_notice())
        await self.send_queued()

    async def send_queued(self) -> None:
        """While the agent and the orb are free and a window is open, sends the oldest request, the user's words queued in a row
        going as one. From the check that the way is clear to the request counting as under way nothing yields, so
        however many callers run this at once, requests go one at a time, in the order they were queued."""
        while self.ready():
            if not self.attached:
                if not await asyncio.to_thread(self.link.probe):
                    await self.drop_queue(self.link.describe(False), "error")
                    return
                self.attached = True
                continue
            request, taken = self.queue[0], 1
            if request.joins:
                while taken < len(self.queue) and self.queue[taken].joins:
                    request, taken = request.joined(self.queue[taken]), taken + 1
            del self.queue[:taken]
            await self.dispatch(request)

    async def dispatch(self, request: "Request") -> None:
        text, speak, ref, woken, sender = request.text, request.speak, request.ref, request.woken, request.sender
        request_id = secrets.token_hex(6)
        log.info("request %s sent%s: %d chars", request_id, " (wake word)" if woken else "", len(text))
        self.transcript.append({"req": request_id, "request": text, "reply": None, "status": "pending", "speak": speak, "ref": ref, "woken": woken})
        self.pending[request_id] = {"text": text}
        log.info("state %s -> thinking", self.state)
        self.state = "thinking"
        if request.from_user:
            await self.broadcast({"type": "heard", "text": text})
            if request_id not in self.pending:
                return
        await self.set_state("thinking")
        self.spawn(self.watch_wait(request_id))
        try:
            # Claude Code's link returns None (the reply arrives through the Stop hook); Copilot's blocks and
            # returns the reply itself.
            self.pending[request_id]["sent"] = True
            reply = await asyncio.to_thread(self.link.send, f"{sender} {page_text(text)}" if sender else text, request_id)
        except agents.RequestEnded as e:
            if request_id in self.pending:
                await self.end_interrupted(request_id, str(e))
            return
        except agents.LinkError as e:
            if request_id in self.pending:
                self.pending.pop(request_id)
                self.entry(request_id)["status"] = "failed"
                self.attached = False
                await self.notify("error", str(e), ref)
                await self.set_state_after_a_turn("idle")
            return
        if reply is not None and request_id in self.pending:
            self.pending.pop(request_id)
            await self.deliver_reply(request_id, reply)

    # ---- talking ----

    @property
    def waiting_for_agent(self) -> bool:
        return self.state == "thinking" and bool(self.pending)

    def resume_state(self) -> str:
        return "thinking" if self.pending else "idle"

    @property
    def wake_recording(self) -> bool:
        return self.waker is not None and self.waker.recording is not None

    async def ptt_start(self, mic: str = "") -> None:
        """The button takes precedence over the wake word: a wake recording in progress is dropped for it."""
        if self.call is not None or self.echo_test is not None:
            return
        if self.enrolling is not None:
            if not self.enrolling["ready"]:
                return
            await self.stop_speaking()
        if (self.busy and not self.waiting_for_agent and not self.wake_recording) or not self.stt or self.recording is not None:
            return
        if self.capture is not None:
            mic = waking.SERVER_CAPTURE_MIC
        if self.enrolling is not None and not await self.admit_phrase(mic):
            return
        if self.waker:
            self.waker.cancel()
            self.waker.follow_up.close()
        self.recording = list(self.preroll) if self.capture is not None else []
        self.pressed_at, self.pressed_mic = time.monotonic(), mic
        await self.set_state("listening")

    async def admit_phrase(self, mic: str) -> bool:
        claimed = self.enrolling["mic"]
        if not mic:
            await self.notify("info", "that phrase was not counted: I can't tell which microphone it was; read it again")
            await self.broadcast({"type": "enroll", **self.enroll_snapshot()})
            await self.set_state(self.resume_state())
            return False
        if claimed is not None and mic != claimed:
            await self.stop_enrolling(f"the microphone changed from {waking.mic_name(claimed)} to {waking.mic_name(mic)}; "
                                      "nothing was saved")
            return False
        return True

    async def audio_frame(self, data: bytes, window: web.WebSocketResponse) -> None:
        if self.call is not None:
            if window is self.call.owner:
                await self.call_frame(self.call, np.frombuffer(data, dtype="<f4"))
        elif self.echo_test is not None and window is self.echo_test.window:
            await self.echo_test.hear(np.frombuffer(data, dtype="<f4"))
        elif self.capture is None:
            await self.heard_frame(np.frombuffer(data, dtype="<f4"), window)

    async def heard_frame(self, frame: np.ndarray, window: web.WebSocketResponse | None = None) -> None:
        if self.recording is not None:
            self.recording.append(frame)
        elif self.waker is not None:
            await self.wake_frame(frame, window)

    async def captured_frame(self, frame: Frame) -> None:
        self.preroll.append(frame.samples)
        if self.recording is not None:
            await self.broadcast({"type": "level", "level": frame.level})
        await self.heard_frame(frame.samples)

    async def ptt_stop(self) -> None:
        if self.recording is None:
            return
        held, captured = time.monotonic() - self.pressed_at, self.capture is not None
        if captured and held >= TAP_S:
            recording = self.recording
            await asyncio.sleep(self.capture.tail_s)
            if self.recording is not recording:
                return
        samples = np.concatenate(self.recording) if self.recording else np.zeros(0, dtype=np.float32)
        self.recording = None
        log.info("push-to-talk released: %.1fs, loudest %.3f", samples.size / SAMPLE_RATE, float(np.abs(samples).max(initial=0.0)))
        if (held if captured else samples.size / SAMPLE_RATE) < TAP_S:
            await self.notify("info", "heard nothing; hold the button while you talk")
            await self.set_state(self.resume_state())
            return
        if self.enrolling is not None and self.enrolling["ready"]:
            await self.enroll_clip(samples)
            return
        await self.heard_clip(samples)

    async def pump_capture(self) -> None:
        while self.capture is not None or self.config["capture"] is not None:
            if self.capture is None:
                await self.recapture()
                continue
            capture = self.capture
            event = await asyncio.to_thread(capture.next_event)
            if self.capture is not capture:
                return
            if isinstance(event, Frame):
                await self.captured_frame(event)
            elif isinstance(event, Ended):
                await self.capture_lost(event.reason)
            else:
                await self.notify("info", event.text)

    async def capture_lost(self, reason: str) -> None:
        capture, self.capture, self.capture_off = self.capture, None, reason
        self.preroll.clear()
        await asyncio.to_thread(capture.close)
        log.warning("capture engine stopped: %s; using the browser's microphone", reason)
        if self.recording is not None:
            self.recording = None
            await self.set_state(self.resume_state())
        await self.broadcast({"type": "capture", "capture": self.capture_snapshot()})
        await self.notify("error", f"server capture stopped: {reason}; using the browser's microphone")

    async def recapture(self) -> None:
        delay = RECAPTURE_FIRST_S
        while True:
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECAPTURE_MAX_S)
            reopening = Reopening(self.config["capture"], self.home)
            try:
                capture, event = await asyncio.to_thread(reopening.listen)
            except EngineError as e:
                log.info("server capture still off: %s", e)
                continue
            except asyncio.CancelledError:
                reopening.abandon()
                raise
            why = event.reason if isinstance(event, Ended) else self.why_capture_waits()
            if why is None:
                await self.adopt_capture(capture, event)
                return
            log.info("server capture still off: %s", why)
            await asyncio.to_thread(capture.close)

    def why_capture_waits(self) -> str | None:
        if self.call is not None or self.calls_loading:
            return "a call is on"
        if self.recording is not None or self.wake_recording:
            return "a recording is in progress"
        return None

    async def adopt_capture(self, capture: Capture, frame: Frame) -> None:
        self.capture = capture
        log.info("capturing the microphone with %s again (%s)", capture.name, capture.device)
        await self.broadcast({"type": "capture", "capture": self.capture_snapshot()})
        await self.notify("info", f"server capture is back ({capture.device})")
        await self.captured_frame(frame)

    def capture_snapshot(self) -> dict:
        if self.capture is not None:
            return {"source": "server", "engine": self.capture.name, "device": self.capture.device}
        return {"source": "browser", "reason": self.capture_off}

    # ---- the wake word ----

    def wake_snapshot(self) -> dict | None:
        if self.waker is not None:
            return self.waker.describe()
        return {"reason": self.wake_off} if self.wake_off else None

    async def wake_frame(self, frame: np.ndarray, window: web.WebSocketResponse | None) -> None:
        """A frame while nobody holds the button: scored for the wake word while the orb is idle, recorded after
        it fires; heard but never acted on in every other state, so the orb's own speech cannot wake it."""
        async with self.wake_lock:
            if self.waker is None:
                return
            try:
                await self.wake_frame_locked(frame, window)
            except EngineError as e:
                await self.wake_failed(e)

    async def wake_failed(self, error: Exception) -> None:
        """A wake engine that stops answering (the machine slept, the process died) is started again; a second
        failure within WAKE_RETRY_S turns the wake word off for the session with the reason. The button keeps working."""
        old, self.waker = self.waker, None
        await asyncio.to_thread(old.close)
        if old.recording is not None and self.recording is None and self.state in ("wake_word", "listening"):
            await self.set_state(self.resume_state())
        now = time.monotonic()
        if self.wake_restarted_at is None or now - self.wake_restarted_at > WAKE_RETRY_S:
            self.wake_restarted_at = now
            try:
                self.waker = await asyncio.to_thread(waking.build, self.config["wake"], self.home)
            except waking.WakeOff as e:
                error = e
            if self.waker is not None:
                log.warning("wake engine restarted after: %s", error)
                return
        self.wake_off = str(error)
        log.warning("wake word off: %s", error)
        await self.broadcast({"type": "wake", "wake": self.wake_snapshot()})

    async def wake_frame_locked(self, frame: np.ndarray, window: web.WebSocketResponse | None) -> None:
        now = time.monotonic()
        waker = self.waker
        if waker.recording is None:
            if self.state != "idle" or self.enrolling is not None:
                await asyncio.to_thread(waker.busy_frame, frame)
                self.log_wake_health(now)
                return
            heard = await asyncio.to_thread(waker.idle_frame, frame, now)
            self.log_wake_health(now)
            if heard is None:
                return
            self.last_woken_window = window
            log.info("wake: %s", "fired" if heard == "fired" else "speech in the follow-up window")
            if heard == "fired":
                await self.set_state("wake_word")
            else:
                await self.set_state("listening")
            return
        if self.state == "wake_word":
            await self.set_state("listening")
        if self.state != "listening":
            waker.cancel()
            return
        outcome = await asyncio.to_thread(waker.recording_frame, frame, now)
        if outcome is None:
            return
        samples = waker.take()
        log.info("wake recording %s: %.1fs", "ended" if outcome == "ended" else "heard no speech", samples.size / SAMPLE_RATE)
        if outcome == "nothing":
            await self.set_state(self.resume_state())
            return
        self.spawn(self.heard_wake_clip(samples))

    def log_wake_health(self, now: float) -> None:
        report = self.waker.health.report(now)
        if report is None:
            return
        line = (f"wake health: {report['frames']}/{report['expected']} frames in {report['seconds']}s, engine "
                f"{report['engine_ms']} ms/frame, top score {report['top']}, loudest {report['loudest']}")
        if report["starved"]:
            log.warning("%s — starved: the phrase arrives in pieces (machine overloaded or window throttled)", line)
        else:
            log.info("%s", line)

    async def heard_wake_clip(self, samples: np.ndarray) -> None:
        ok, similarity = await asyncio.to_thread(self.waker.authorized, samples)
        if not ok:
            self.transcript.append({"kind": "refused", "text": f"a voice that is not the enrolled one (similarity {similarity:.2f})"})
            await self.notify("info", "that wasn't the enrolled voice")
            await self.set_state(self.resume_state())
            return
        await self.heard_clip(samples, strip=self.waker.strip)

    async def heard_clip(self, samples: np.ndarray, strip=None) -> None:
        clip = object()
        self.hearing.add(clip)
        await self.set_state("transcribing")
        failure = None
        try:
            async with self.stt_in_use:
                text = await asyncio.to_thread(self.stt.transcribe, samples)
        except EngineError as e:
            failure = e
        finally:
            stopped = clip not in self.hearing
            self.hearing.discard(clip)
        if stopped:
            log.info("dropped %.1fs heard before stop", samples.size / SAMPLE_RATE)
            return
        if failure is not None:
            await self.notify("error", f"transcription: {failure}")
            await self.set_state(self.resume_state())
            return
        log.info("heard %.1fs: %r", samples.size / SAMPLE_RATE, text[:200])
        if strip is not None:
            text = strip(text)
        if self.state == "transcribing":
            self.state = self.resume_state()
        if strip is not None and self.config["call"]["on"] and asks_for_a_call(text):
            await self.request_call(self.last_woken_window)
            return
        lost = 0.0 if self.capture is not None else lost_share(samples)
        lossy = lost >= LOSSY_SHARE
        if lossy:
            await self.notify("info", gap_notice(lost))
        if not text.strip():
            if not lossy:
                await self.notify("info", "didn't catch that")
            if self.state != "speaking":
                await self.set_state(self.resume_state())
            return
        await self.act_on_words(text, woken=strip is not None)

    async def act_on_words(self, text: str, woken: bool = False) -> None:
        intent = side_intent(text)
        if intent is not None and (self.pending or self.session["busy"] or intent == "missed"):
            await self.side_question(text, intent)
            return
        waits = self.must_wait()
        await self.submit(Request(text, woken=woken, from_user=True))
        if waits and self.state in ("idle", "thinking"):
            await self.set_state(self.state)
        elif not waits and self.state == "idle":
            await self.set_state("idle")

    async def side_question(self, text: str, intent: str) -> None:
        """Speech while the agent is busy that the orb answers itself: its last reply, what is running, what was
        missed."""
        if intent == "missed":
            answer = await self.missed()
        else:
            answer = self.last_reply() if intent == "repeat" else await self.status()
        await self.broadcast({"type": "side", "heard": text, "answer": answer})
        if self.tts and self.voice:
            if self.call is not None and self.speaking and not self.speaking.done():
                self.speak_after_the_current_speech(self.call, answer)
            else:
                self.speaking = asyncio.create_task(self.speak(answer))
        else:
            await self.set_state_after_a_turn(self.resume_state())

    async def drop_queue(self, why: str, level: str = "info", upto: int | None = None) -> None:
        """Nothing queued outlives the turn it waited on being stopped, the session it was meant for, or an agent
        that is not there to send it to. `upto` keeps what was queued after the first that many, made after Stop."""
        queued, self.queue = self.queue[:upto], self.queue[len(self.queue) if upto is None else upto:]
        if not queued:
            return
        for request in queued:
            if request.ref is not None:
                await self.notify(level, f"not sent: {why}", request.ref)
        await self.notify(level, f"dropped what was waiting to be sent: {why}")

    async def status(self) -> str:
        doing = await asyncio.to_thread(self.link.doing) or self.waiting
        return status_sentence(self.link.name, doing, [t for t in self.background if t["description"] != doing])

    async def missed(self) -> str:
        """The replies that finished since the window was last looked at, read out; marks them seen."""
        replies = unread(self.session["feed"], self.seen_id)
        self.heard.update(r["id"] for r in replies)
        await self.mark_seen()
        if not replies:
            return "Nothing new since you last looked."
        lead = "One reply" if len(replies) == 1 else f"{len(replies)} replies"
        return f"{lead} came in while you were away. " + " ".join(r["text"] for r in replies[-3:])

    def last_reply(self) -> str:
        return self.last_said or "There is nothing to repeat yet."

    # ---- speaking ----

    @property
    def speed(self) -> float:
        return speed_for(self.config["tts"], self.agent)

    async def set_speed(self, value: float) -> None:
        """Takes effect on the next sentence rendered; kept per agent in the user's config for this repo."""
        speed = clamp_speed(value)
        self.config["tts"]["speed"] = speed_table(self.config["tts"].get("speed"), self.agent, speed)
        await asyncio.to_thread(save_speed, self.home, self.repo_root, self.agent, speed)
        await self.broadcast({"type": "speed", "value": speed})

    def voice_spoken(self) -> tuple[str, str] | None:
        if self.tts is None:
            return None
        configured = self.config["tts"].get(self.tts.name, {}).get("voice")
        return self.tts.name, voice_key(configured, self.voice_menu and self.voice_menu["current"])

    @property
    def volume(self) -> float:
        spoken = self.voice_spoken()
        return volume_for(self.home, *spoken) if spoken else VOLUME_NORMAL

    async def set_volume(self, value: float) -> None:
        spoken = self.voice_spoken()
        if spoken and math.isfinite(value):
            await asyncio.to_thread(save_volume, self.home, *spoken, value)
        await self.broadcast({"type": "volume", "value": self.volume})

    async def set_voice(self, on: bool) -> None:
        """Muting stops speech at once; while muted no reply is rendered, so a cloud engine is called only for a clicked speaker. Kept in
        the user's config for this repo."""
        log.info("voice %s", "on" if on else "muted")
        self.voice = on
        if not on and self.call is not None and (self.state == "speaking" or self.paused_by is not None):
            await self.drop_speech()
            if self.state == "speaking":
                await self.set_state(self.resume_state())
        elif not on and self.state == "speaking":
            await self.stop()

        def update(data: dict) -> None:
            data["speak"] = on

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        await self.broadcast({"type": "voice", "on": on})

    def enroll_snapshot(self) -> dict | None:
        if self.enrolling is None:
            return None
        if not self.enrolling["ready"]:
            return {"loading": True}
        done = len(self.enrolling["embeddings"])
        return {"phrase": ENROLL_PHRASES[done], "index": done, "total": len(ENROLL_PHRASES)}

    async def enroll_endpoint(self, request: web.Request) -> web.Response:
        """Starts enrolling the user's voiceprint: the window shows a phrase, the user holds the button and reads it,
        five times; the mean embedding is saved for the microphone and the voiceprint engine the config names."""
        try:
            await self.enroll_or_say_why()
        except calling.Refused as e:
            raise web.HTTPBadRequest(text=str(e))
        return web.json_response({"phrases": len(ENROLL_PHRASES)})

    async def enroll_or_say_why(self) -> None:
        try:
            await self.begin_enrolling()
        except calling.Refused as e:
            await self.notify("error", f"enrollment did not start: {e}")
            raise

    async def enroll_from_a_window(self) -> None:
        with contextlib.suppress(calling.Refused):
            await self.enroll_or_say_why()

    def voiceprints_shown(self) -> list[dict]:
        enrolled = waking.load_voiceprints(self.home, self.voiceprint_engine_name())
        return [{"mic": entry.mic, "made": entry.made} for entry in enrolled]

    async def delete_voiceprint(self, mic) -> None:
        saved = await asyncio.to_thread(calling.voice_auth_shown, self.config["wake"], self.home)
        fewest = 1 if saved or (self.call is not None and self.call.voice_auth) else 0
        try:
            await asyncio.to_thread(waking.delete_voiceprint, self.home, self.voiceprint_engine_name(), mic, fewest)
        except waking.NotListed:
            await self.notify("error", "no voiceprint was deleted: none is listed for that microphone")
        except waking.LastKept:
            change = ("wake.voice_auth in the orb's config sets that" if self.voice_auth_fixed()
                      else 'untick "answer only to my voice" first')
            await self.notify("error", f"the last voiceprint was not deleted, because the orb answers only to your voice; {change}")
        except (OSError, ValueError) as e:
            await self.notify("error", f"the voiceprint was not deleted: {e}")
        await self.broadcast({"type": "call", **self.call_snapshot()})

    def voiceprint_engine_name(self) -> str:
        return (self.config["wake"] or {}).get("voiceprint", "resemblyzer")

    def claim_enrollment(self) -> dict:
        if self.call is not None or self.calls_loading:
            raise calling.Refused("end the call before enrolling; during a call the phrases would be sent as prompts")
        if self.enrolling is not None and self.enrolling["saving"]:
            raise calling.Refused("the voiceprint just read is still being saved")
        self.enrolling = {"engine": self.voiceprint_engine_name(), "mic": None, "embeddings": [], "ready": False,
                          "saving": False}
        self.end_echo_test("voice enrollment started")
        return self.enrolling

    async def begin_enrolling(self) -> None:
        await self.run_enrollment(self.claim_enrollment())

    async def run_enrollment(self, enrollment: dict) -> None:
        await self.broadcast({"type": "enroll", "loading": True})
        try:
            await self.open_enrollment(enrollment)
        except calling.Refused:
            self.enrolling = None
            await self.broadcast(ENROLL_OVER)
            raise

    async def open_enrollment(self, enrollment: dict) -> None:
        engine, loaded = enrollment["engine"], self.enroll_engine
        if loaded is None:
            try:
                loaded = await asyncio.to_thread(Voiceprint, lambda name: {"engine": name or engine}, self.home)
            except EngineError as e:
                if self.enrolling is not enrollment:
                    return
                raise calling.Refused(str(e))
        while self.enrolling is enrollment and (self.recording is not None or self.hearing):
            await asyncio.sleep(TALK_POLL_S)
        if self.enrolling is not enrollment:
            if loaded is not self.enroll_engine:
                await asyncio.to_thread(loaded.close)
            return
        if loaded.name != engine:
            reason, self.enroll_engine = loaded.fallback_reason, None
            await asyncio.to_thread(loaded.close)
            raise calling.Refused(f"the {engine} voiceprint engine did not load, so nothing was enrolled: {reason}")
        self.enroll_engine, enrollment["ready"] = loaded, True
        await self.broadcast({"type": "enroll", **self.enroll_snapshot()})
        if self.tts and self.voice:
            await self.stop_speaking()
            self.speaking = asyncio.create_task(self.speak(ENROLL_SPOKEN))

    def drop_enrollment(self) -> None:
        self.enrolling = None
        if self.offer is not None and self.offer.accepted:
            self.offer = None

    async def stop_enrolling(self, reason: str) -> None:
        """Ends an enrollment that failed; the engine is closed and dropped, so the next one starts from a fresh load."""
        engine, self.enroll_engine = self.enroll_engine, None
        self.drop_enrollment()
        await asyncio.to_thread(engine.close)
        await self.notify("error", f"enrollment stopped: {reason}")
        await self.broadcast(ENROLL_OVER)
        await self.set_state(self.resume_state())

    async def cancel_enrolling(self) -> None:
        if self.enrolling is None or self.enrolling["saving"]:
            return
        self.drop_enrollment()
        self.recording = None
        await self.stop_speaking()
        await self.broadcast(ENROLL_OVER)
        await self.notify("info", "enrollment cancelled; nothing was saved")
        await self.set_state(self.resume_state())

    async def enroll_clip(self, samples: np.ndarray) -> None:
        enrollment, engine = self.enrolling, self.enroll_engine
        await self.set_state("transcribing")
        try:
            vector = await asyncio.to_thread(engine.embed, samples)
        except EngineError as e:
            if self.enrolling is enrollment:
                await self.stop_enrolling(str(e))
            return
        if self.enrolling is not enrollment:
            return
        if engine.failure or engine.name != enrollment["engine"]:
            await self.stop_enrolling(f"the voiceprint engine failed ({engine.failure or engine.fallback_reason}); nothing was saved")
            return
        embeddings = [*enrollment["embeddings"], vector.tolist()]
        enrollment["mic"] = self.pressed_mic
        if len(embeddings) < len(ENROLL_PHRASES):
            enrollment["embeddings"] = embeddings
            await self.broadcast({"type": "enroll", **self.enroll_snapshot()})
        else:
            enrollment["saving"] = True
            try:
                await asyncio.to_thread(waking.save_voiceprint, self.home, enrollment["engine"], enrollment["mic"],
                                        voiceprint_from(embeddings))
            except OSError as e:
                await self.stop_enrolling(f"the voiceprint could not be saved: {e}")
                return
            self.enrolling = None
            offer = self.offer if self.offer is not None and self.offer.accepted else None
            if offer:
                use = "the call will answer only to this voice"
            elif self.waker is not None and self.waker.settings.voice_auth:
                use = "the wake word and calls answer to it from now on"
            elif self.voice_auth_fixed():
                use = "reopen the orb for the wake word to use it"
            elif calling.voice_auth_shown(self.config["wake"], self.home):
                use = "calls answer to it from now on; the wake word does not use it"
            else:
                use = 'it is used once "answer only to my voice" is ticked under Calls; the wake word does not use it'
            await self.broadcast(ENROLL_OVER)
            await self.notify("info", f"voiceprint enrolled for {waking.mic_name(enrollment['mic'])}; {use}")
            await self.broadcast({"type": "call", **self.call_snapshot()})
            await self.set_state(self.resume_state())
            if offer is not None and self.offer is offer:
                await self.settle_offer(offer, voice_auth=True)
            return
        await self.set_state(self.resume_state())

    async def voice_endpoint(self, request: web.Request) -> web.Response:
        body = await request.json()
        on = body.get("on")
        await self.set_voice(not self.voice if on is None else bool(on))
        return web.json_response({"on": self.voice})

    async def speak(self, text: str, follow_up: bool = False, said: str | None = None) -> None:
        """`follow_up` opens the wake word's follow-up window after the reply: only for an answer to a request made
        by the wake word, never after the button (the user holds it again), a turn typed in the terminal, or with the
        user's words queued behind it."""
        if not self.voice:
            await self.set_state(self.resume_state())
            return
        await self.say(text, follow_up, said)

    async def say(self, text: str, follow_up: bool = False, said: str | None = None,
                  only: web.WebSocketResponse | None = None) -> None:
        tell = self.broadcast if only is None else functools.partial(self.send_to, only)
        play = self.broadcast_bytes if only is None else functools.partial(self.send_bytes_to, only)
        sentences = split_sentences(speakable(text))
        if await self.let_the_clip_end() and not self.voice:
            await self.set_state(self.resume_state())
            return
        self.played.clear()
        self.reply_sentences, self.sentence_ends, self.speech_said = sentences, [], said
        await self.set_state("speaking", said)
        if self.call is not None:
            self.call.watch_for_talk_over()
        seconds, rendered, started, first, streamed = 0.0, None, time.monotonic(), None, self.streaming
        lead = StreamLead(streamed)
        render = self.tts.render_stream if streamed else self.render_whole
        limit = SILENT_RENDER_S if streamed else None

        async def send(frames: list[bytes]) -> None:
            nonlocal first
            for frame in frames:
                first = first if first is not None else time.monotonic() - started
                await play(frame)

        try:
            async with self.streamed_render() if streamed else contextlib.nullcontext():
                await tell({"type": "speak_start", "sentences": len(sentences), "volume": self.volume})
                for index, sentence in enumerate(sentences):
                    for piece in [sentence] if index or streamed else split_opening(sentence):
                        async with contextlib.aclosing(self.rendered(piece, render, limit)) as chunks:
                            async for samples, rate in chunks:
                                if not samples.size:
                                    continue
                                seconds += samples.size / rate
                                await send(lead.push(audio_frame(samples, rate), samples.size / rate))
                        await self.report_tts_failure()
                    self.sentence_ends.append(seconds)
                await send(lead.release())
            rendered = time.monotonic() - started
            await tell({"type": "speak_end"})
            log.info("speaking %d sentences with %s%s: %.1fs of audio, first after %.2fs, all rendered in %.2fs, %s",
                     len(sentences), self.tts.name, " streaming" if streamed else "", seconds, first or 0.0, rendered,
                     render_factor_text(rendered, seconds))
            if not await self.played_within(seconds + PLAYBACK_GRACE_S):
                log.warning("page did not report playback done within %.0fs", seconds + PLAYBACK_GRACE_S)
        except SilentRender as e:
            self.end_pause()
            await self.broadcast({"type": "speak_stop"})
            await self.notify("error", f"speech: {e}")
        except Exception as e:
            if self.paused_by is None:
                raise
            log.exception("speech failed while the reply was paused")
            self.end_pause()
            await self.broadcast({"type": "speak_stop"})
            await self.notify("error", f"speech: {e}")
        except asyncio.CancelledError:
            rendered = rendered if rendered is not None else time.monotonic() - started
            log.info("speech stopped: %.1fs of audio from %s%s rendered in %.2fs, %s", seconds, self.tts.name,
                     " streaming" if streamed else "", rendered, render_factor_text(rendered, seconds))
            self.end_pause()
            await self.broadcast({"type": "speak_stop"})
            raise
        finally:
            self.reply_ended_at = calling.clock()
            if self.call is not None and (fell_short := self.call.talk_over_missed()):
                log.info("speech over the reply fell short: %d ms, loudest %.0f dBFS", *fell_short)
            if self.paused_by is not None:
                self.end_pause()
                await self.broadcast({"type": "speak_resume"})
            if self.state == "speaking":
                if follow_up and self.call is None and self.waker is not None and self.resume_state() == "idle" and not any(r.from_user for r in self.queue):
                    self.waker.follow_up.open(time.monotonic())
                    self.spawn(self.send_queued_after(self.waker.follow_up.seconds))
                await self.set_state(self.resume_state())

    async def played_within(self, allowed_s: float) -> bool:
        started, paused_before = calling.clock(), self.paused_seconds()
        while (left_s := allowed_s - (calling.clock() - started - (self.paused_seconds() - paused_before))) > 0:
            try:
                await asyncio.wait_for(self.played.wait(), min(left_s, calling.TICK_S))
                return True
            except asyncio.TimeoutError:
                pass
        return False

    def paused_seconds(self) -> float:
        return self.paused_total + (calling.clock() - self.paused_since if self.paused_by is not None else 0.0)

    async def pause_reply(self, began: calling.Began) -> None:
        if self.paused_by is not None:
            self.paused_by = began.recording
            return
        self.paused_by, self.paused_since, self.paused_at_s = began.recording, calling.clock(), None
        log.info("reply paused %.2fs after the first speech window", self.paused_since - began.first_speech_at)
        await self.broadcast({"type": "speak_pause"})

    def end_pause(self) -> None:
        self.paused_total = self.paused_seconds()
        self.paused_by = None

    async def resume_reply(self) -> None:
        if self.paused_by is None:
            return
        log.info("reply resumed %.2fs after it was paused", calling.clock() - self.paused_since)
        self.end_pause()
        await self.set_state("speaking", self.speech_said)
        await self.broadcast({"type": "speak_resume"})

    async def carry_on_without(self, call: calling.Call) -> None:
        call.drop_clip()
        if self.paused_by is not None:
            await self.resume_reply()
        elif self.state == "listening":
            await self.set_state(self.resume_state())

    async def drop_speech(self) -> None:
        for waiting in self.waiting_speech:
            waiting.cancel()
        if self.speaking and not self.speaking.done():
            await self.stop_speaking()
            self.heard.update(item["id"] for item in self.session.get("feed", ()) if undelivered_final(item))

    async def drop_paused_speech(self) -> None:
        if self.paused_by is not None:
            await self.drop_speech()

    def playing_sentence(self) -> int:
        if self.paused_at_s is None:
            return len(self.reply_sentences)
        return bisect.bisect_right(self.sentence_ends, self.paused_at_s)

    async def let_the_clip_end(self) -> bool:
        waited = False
        while self.call is not None and self.call.holding_clip:
            waited = self.speech_held = True
            try:
                await self.call.no_clip_pending.wait()
            finally:
                self.speech_held = False
        return waited

    @contextlib.asynccontextmanager
    async def streamed_render(self):
        try:
            self.rendering = True
            await self.broadcast({"type": "rendering", "on": True})
            yield
        finally:
            self.rendering = False
            await self.broadcast({"type": "rendering", "on": False})

    @property
    def streaming(self) -> bool:
        return wants_stream(self.config["tts"]) and self.tts.streams

    def render_whole(self, sentence: str):
        yield self.tts.render(sentence)

    async def rendered(self, sentence: str, render, limit: float | None):
        if limit is not None:
            await asyncio.to_thread(self.tts.start_if_stopped)
        loop = asyncio.get_running_loop()
        arrived: asyncio.Queue = asyncio.Queue()
        finished = object()
        abandoned = threading.Event()

        def deliver(item) -> None:
            try:
                loop.call_soon_threadsafe(arrived.put_nowait, item)
            except RuntimeError:
                pass

        def produce() -> None:
            try:
                for piece in render(sentence):
                    if abandoned.is_set():
                        return
                    deliver(piece)
            except Exception as e:
                deliver(e)
            deliver(finished)

        threading.Thread(target=produce, daemon=True).start()
        try:
            try:
                item = await asyncio.wait_for(arrived.get(), limit)
            except asyncio.TimeoutError:
                self.tts.abandon()
                raise SilentRender(f"the {self.tts.name} engine gave no audio within {SILENT_RENDER_S:g} s; this reply was stopped")
            while item is not finished:
                if isinstance(item, Exception):
                    raise item
                yield item
                item = await arrived.get()
        finally:
            abandoned.set()

    async def report_tts_failure(self) -> None:
        failure = self.tts.failure
        if failure and failure != self.reported_tts_failure:
            log.warning("speech: %s", failure)
            await self.notify("error", f"speech: {failure}")
        self.reported_tts_failure = failure

    async def stop(self) -> None:
        """Speech first, whatever the state says: a reply still playing is what the user hears and wants stopped. The
        session replies queued behind it are stopped too, so the next one does not start the moment this one ends."""
        log.info("stop pressed while %s", self.state)
        if self.call is not None:
            await self.stop_in_call(self.call)
            return
        dropped_clips = bool(self.hearing)
        self.hearing.clear()
        if self.speaking and not self.speaking.done():
            await self.stop_speaking()
            self.heard.update(item["id"] for item in self.session.get("feed", ()) if undelivered_final(item))
            if self.state == "speaking" or dropped_clips:
                await self.set_state(self.resume_state())
        elif self.state in ("listening", "wake_word"):
            self.recording = None
            if self.waker is not None:
                self.waker.cancel()
            await self.set_state(self.resume_state())
        elif dropped_clips:
            await self.set_state(self.resume_state())
        elif self.interrupted_at is not None and time.monotonic() - self.interrupted_at < INTERRUPT_SETTLE_S:
            # A second Escape into a session that has just stopped would open its rewind menu.
            log.info("stop ignored: an interrupt went out %.1fs ago", time.monotonic() - self.interrupted_at)
        elif self.state == "thinking":
            self.interrupted_at = time.monotonic()
            await self.interrupt()
        elif self.session.get("busy"):
            self.interrupted_at = time.monotonic()
            await self.interrupt_session()

    async def stop_speech(self) -> None:
        if self.call is None:
            await self.stop()
            return
        await self.drop_speech()
        if self.state == "speaking":
            await self.set_state(self.resume_state())

    async def stop_in_call(self, call: calling.Call) -> None:
        self.hearing.clear()
        call.drop_clip()
        await self.drop_speech()
        await self.set_state(self.resume_state())
        if self.interrupted_at is not None and time.monotonic() - self.interrupted_at < INTERRUPT_SETTLE_S:
            log.info("stop: no second interrupt, one went out %.1fs ago", time.monotonic() - self.interrupted_at)
        elif self.pending:
            self.interrupted_at = time.monotonic()
            await self.interrupt()
        elif self.session.get("busy"):
            self.interrupted_at = time.monotonic()
            await self.interrupt_session()

    async def interrupt_session(self) -> None:
        """Stop while the agent works on a turn the orb did not send — one typed in the terminal, or one the orb
        already stopped waiting for: the same abort, with nothing of the orb's to mark."""
        waiting = len(self.queue)
        stopped = await asyncio.to_thread(self.link.interrupt)
        log.info("interrupt of the session's own turn: %s", stopped.value)
        if stopped is agents.Stopped.ABORTED:
            await self.notify("info", f"stopped {self.link.name}")
            await self.drop_queue("Stop ended the turn it was waiting on", upto=waiting)
        else:
            await self.notify("info", f"{self.link.name} could not be stopped from here; it keeps going in its own window")

    async def interrupt(self) -> None:
        """Stop while thinking: abort the agent's turn where an adapter can, and mark the request interrupted at
        once, since no reply will come for it (Claude Code's Stop hook does not fire on an interrupted turn)."""
        if not self.pending:
            await self.set_state("idle")
            return
        request_id = next(iter(self.pending))
        # Dropped from pending before the abort goes out: an aborted sendAndWait returns at once with an empty
        # reply, and that must not be delivered as an answer.
        held = self.pending.pop(request_id)
        self.entry(request_id)["status"] = "interrupted"
        waiting = len(self.queue)
        stopped = await asyncio.to_thread(self.link.interrupt)
        log.info("interrupt of request %s: %s", request_id, stopped.value)
        if stopped is agents.Stopped.STILL_WAITING and held.get("sent"):
            self.pending[request_id] = held
            self.entry(request_id)["status"] = "pending"
            await self.notify("info", "the agent is still working; Stop ends speech only")
            return
        await self.broadcast({"type": "interrupted", "req": request_id, "ref": self.entry(request_id).get("ref")})
        if stopped is agents.Stopped.RELEASED:
            await self.notify("info", "nothing was aborted; the agent keeps going in its own window")
        else:
            await self.drop_queue("Stop ended the turn it was waiting on", upto=waiting)
        await self.set_state_after_a_turn("idle")

    def call_snapshot(self) -> dict:
        call, settings = self.call, self.config["call"]
        fixed = {"voice_auth_fixed_by": "wake.voice_auth in the orb's config"} if self.voice_auth_fixed() else {}
        return {"enabled": settings["on"], "on": call is not None, "muted": call is not None and call.muted,
                "talk_over": call is not None and call.talk_over, "idle_s": settings["idle_s"],
                "voice_auth": call.voice_auth if call else calling.voice_auth_shown(self.config["wake"], self.home),
                "voiceprints": self.voiceprints_shown(), "key": self.config["call_key"], **fixed}

    def voice_auth_fixed(self) -> bool:
        return (self.config["wake"] or {}).get("voice_auth") is True

    async def set_call_setting(self, name: str, value) -> None:
        try:
            if name == "voice_auth":
                await self.save_voice_auth(value is True)
            elif name in ("on", "idle_s"):
                await self.save_call_option(name, value)
            else:
                return
        except calling.Refused as e:
            await self.notify("error", str(e))
        except (ConfigError, OSError) as e:
            await self.notify("error", f"setting not saved: {e}")
        await self.broadcast({"type": "call", **self.call_snapshot()})

    async def save_call_option(self, name: str, value) -> None:
        validate_types({"call": {name: value}}, "settings")

        def update(data: dict) -> None:
            saved = data.get("call") if isinstance(data.get("call"), dict) else {}
            data["call"] = {**saved, name: value}

        await asyncio.to_thread(save_for_repo, self.home, self.repo_root, update)
        self.config.values["call"] = {**self.config["call"], name: value}
        if self.call is None:
            return
        if name == "idle_s":
            self.call.idle.idle_s = value
        elif name == "on" and not value:
            await self.end_call(self.call)

    async def save_voice_auth(self, on: bool) -> None:
        if not on and self.voice_auth_fixed():
            raise calling.Refused("voice authentication stays on: wake.voice_auth in the orb's config sets it; change it there")
        engine = self.voiceprint_engine_name()
        if on and not await asyncio.to_thread(waking.load_voiceprints, self.home, engine):
            after = " after you end the call" if self.call is not None else ""
            raise calling.Refused(f"voice authentication stays off: no voiceprint is enrolled for {engine}; "
                                  f"add one in the settings, under Calls{after}")
        call = self.call
        if call is not None:
            await self.set_call_voice_auth(call, on)
            if on and self.call is call and not call.voice_auth:
                return
        await asyncio.to_thread(calling.save_answer, self.home, on)
        if call is None and self.call is not None:
            await self.set_call_voice_auth(self.call, on)

    def echo_test_refusal(self, pair: Pair) -> str | None:
        if self.leaving:
            return "the orb is closing"
        if self.call is not None or self.calls_loading:
            return "end the call before running the echo test"
        if self.enrolling is not None:
            return "finish enrolling your voice before running the echo test"
        if self.echo_test is not None:
            return "an echo test is already running"
        if not (pair.input and pair.output):
            return "the microphone or the speaker has no label, so a result could not be remembered for them"
        if self.capture is not None:
            return "server capture has no echo cancellation; the test needs the browser's microphone"
        if not self.tts:
            return "the speech engines are loading or off"
        if self.recording is not None or (self.speaking and not self.speaking.done()):
            return "the orb is busy; run the echo test when it is quiet"
        return None

    @property
    def echo_window(self) -> web.WebSocketResponse | None:
        if self.echo_test is not None:
            return self.echo_test.window
        return self.unheard[0] if self.unheard else None

    async def start_echo_test(self, window: web.WebSocketResponse, pair: Pair) -> None:
        if self.unheard:
            asked, self.unheard = self.unheard[0], None
            if asked is not window:
                await self.tell_echo_stopped(asked, "it was run again in another window")
        why = self.echo_test_refusal(pair)
        if why is None:
            try:
                test = await self.load_to_the_end(self.open_echo_test(window, pair))
            except calling.Refused as e:
                why = str(e)
            else:
                why = self.echo_test_refusal(pair)
                if why is not None:
                    await test.close()
        if why is not None:
            await self.tell_echo_result(window, pair, f"the echo test did not start: {why}", {})
            return
        self.echo_test = test
        test.task = self.spawn(self.run_echo_test(test))
        test.task.add_done_callback(lambda _: self.spawn(test.close()))

    async def load_to_the_end(self, loading):
        task = self.spawn(loading)
        self.engine_loads.add(task)
        task.add_done_callback(self.engine_loads.discard)
        return await asyncio.shield(task)

    async def open_echo_test(self, window: web.WebSocketResponse, pair: Pair) -> calling.EchoTest:
        test = await asyncio.to_thread(calling.load_echo_test, self.config["wake"], self.home, window, pair)
        if self.leaving:
            await test.close()
        return test

    async def close_engines_in_use(self) -> None:
        if self.call is not None:
            await self.end_call(self.call)
        test = self.echo_test
        self.end_echo_test()
        if test is not None:
            await test.close()
        if self.engine_loads:
            await asyncio.wait(self.engine_loads)

    def echo_test_message(self, window: web.WebSocketResponse, message: dict) -> None:
        test = self.echo_test
        if window is not self.echo_window:
            return
        if message["type"] == "echo_test_end":
            self.end_echo_test()
        elif test is not None and message.get("phase") == test.phase and not test.ready.is_set():
            test.listen()

    def end_echo_test(self, why: str | None = None) -> None:
        window = self.echo_window
        test, self.echo_test, self.unheard = self.echo_test, None, None
        if test is not None:
            test.task.cancel()
        if window is not None and why is not None:
            self.spawn(self.tell_echo_stopped(window, why))

    async def tell_echo_stopped(self, window: web.WebSocketResponse, why: str) -> None:
        await self.send_to(window, {"type": "echo_test", "phase": "done",
                                    "result": f"the echo test stopped because {why}; nothing was changed"})

    async def tell_echo_result(self, window: web.WebSocketResponse, pair: Pair, result: str,
                               levels: dict[str, float | None]) -> None:
        log.info("echo test with %r and %r: %s (loudest speech: %s)", pair.input, pair.output, result, loudest_speech(levels))
        await self.send_to(window, {"type": "echo_test", "phase": "done", "result": result})

    async def answer_headphones(self, window: web.WebSocketResponse, heard: bool, current: Pair) -> None:
        if self.unheard is None or window is not self.unheard[0]:
            return
        (_, tested, levels), self.unheard = self.unheard, None
        if not heard:
            result = ECHO_TOO_QUIET
        elif current != tested:
            result = ECHO_PAIR_CHANGED
        else:
            result = await self.save_echo_result(tested, True) or "passed"
        await self.tell_echo_result(window, tested, result, levels)

    async def save_echo_result(self, pair: Pair, passed: bool) -> str | None:
        try:
            await asyncio.to_thread(calling.save_echo_result, self.home, pair, passed)
        except (ConfigError, OSError) as e:
            return f"the echo test result could not be saved: {e}"
        return None

    async def run_echo_test(self, test: calling.EchoTest) -> None:
        try:
            result = await self.echo_test_result(test)
        finally:
            if self.echo_test is test:
                self.echo_test = None
        if result is not None:
            await self.tell_echo_result(test.window, test.pair, result, test.levels)
            return
        log.info("echo test with %r and %r: the first passage was not heard; asking about headphones",
                 test.pair.input, test.pair.output)
        self.unheard = (test.window, test.pair, test.levels)
        await self.send_to(test.window, {"type": "echo_test", "phase": "unheard"})

    async def echo_test_result(self, test: calling.EchoTest) -> str | None:
        for phase in ("uncancelled", "cancelled"):
            test.begin(phase)
            await self.send_to(test.window, {"type": "echo_test", "phase": phase})
            await test.ready.wait()
            why = await self.play_echo_passage(test.window)
            test.stop_listening()
            why = why or test.trouble or (None if test.windows_heard else "the microphone sent no audio")
            if why is not None:
                return f"the echo test could not finish: {why}; nothing was changed"
            if phase == "uncancelled" and not test.speech:
                return None
            if phase == "cancelled" and not test.speech and not heard_enough(test.windows_heard, self.sentence_ends[-1]):
                return ("the echo test could not finish: the microphone sent too little of the passage; "
                        "nothing was changed")
        return await self.save_echo_result(test.pair, not test.speech) or (ECHO_HEARD if test.speech else "passed")

    async def play_echo_passage(self, window: web.WebSocketResponse) -> str | None:
        if self.speaking and not self.speaking.done():
            return "the orb started saying something else"
        speaking = self.speaking = asyncio.create_task(self.say(ECHO_PASSAGE, only=window))
        try:
            await asyncio.wait([speaking])
        finally:
            if not speaking.done():
                speaking.cancel()
        if speaking.cancelled():
            return "the passage was interrupted"
        if speaking.exception() is not None:
            return f"the speech engine failed: {speaking.exception()}"
        if len(self.sentence_ends) < len(self.reply_sentences):
            return "the speech engine failed"
        return None

    def refusal_before_loading(self) -> str | None:
        if self.leaving:
            return "the orb is closing"
        if not self.config["call"]["on"]:
            return "call mode is off in this orb's settings"
        if self.capture is not None:
            return "server capture has no echo cancellation; a call needs the browser's microphone"
        if not (self.stt and self.tts):
            return "the speech engines are loading or off"
        if self.call is not None:
            return "a call is already on in another window"
        if self.enrolling is not None:
            return "finish enrolling your voice before starting a call"
        if self.offer is None:
            return None
        if self.offer.accepted:
            return "finish enrolling your voice before starting a call"
        return "first answer the voice authentication question in the window that asked it"

    async def call_message(self, window: web.WebSocketResponse, message: dict) -> None:
        kind, call = message["type"], self.call
        owns = call is not None and window is call.owner
        pair = Pair(str(message.get("input", "")), str(message.get("output", "")))
        if kind == "echo_test":
            await self.start_echo_test(window, pair)
        elif kind in ("echo_test_ready", "echo_test_end"):
            self.echo_test_message(window, message)
        elif kind == "echo_test_headphones":
            await self.answer_headphones(window, message.get("heard") is True, pair)
        elif kind == "call_setting":
            await self.set_call_setting(message.get("name"), message.get("value"))
        elif kind == "voiceprint_delete":
            await self.delete_voiceprint(message.get("mic"))
        elif kind == "call_start" and not owns:
            await self.start_call(window, pair)
        elif kind == "call_offer":
            await self.answer_offer(window, message.get("accept") is True)
        elif call is None:
            return
        elif kind == "call_mute":
            await self.mute_call(call, message.get("on") is True)
        elif kind == "call_devices" and owns:
            await self.use_call_devices(call, pair)
        elif kind == "speak_paused" and owns and isinstance(message.get("at_s"), (int, float)):
            self.paused_at_s = message["at_s"]
        elif kind == "call_end":
            await self.end_call(call)

    async def offer_voice_auth(self, window: web.WebSocketResponse) -> None:
        self.offer = CallOffer(window)
        enrolled = await asyncio.to_thread(waking.load_voiceprints, self.home, self.voiceprint_engine_name())
        await self.send_to(window, {"type": "call_offer", "enroll": not enrolled})

    async def answer_offer(self, window: web.WebSocketResponse, accept: bool) -> None:
        offer = self.offer
        if offer is None or window is not offer.window or offer.accepted:
            return
        if not accept:
            await self.settle_offer(offer, voice_auth=False)
            return
        offer.accepted = True
        if await asyncio.to_thread(waking.load_voiceprints, self.home, self.voiceprint_engine_name()):
            await self.settle_offer(offer, voice_auth=True)
            return
        try:
            self.spawn(self.enroll_for_the_offer(self.claim_enrollment()))
        except calling.Refused as e:
            await self.refuse_the_offer(e)

    async def enroll_for_the_offer(self, enrollment: dict) -> None:
        try:
            await self.run_enrollment(enrollment)
        except calling.Refused as e:
            await self.refuse_the_offer(e)

    async def refuse_the_offer(self, why: calling.Refused) -> None:
        self.offer = None
        await self.notify("error", f"enrollment did not start: {why}")

    async def settle_offer(self, offer: CallOffer, voice_auth: bool) -> None:
        self.offer = None
        try:
            await asyncio.to_thread(calling.save_answer, self.home, voice_auth)
        except (ConfigError, OSError) as e:
            await self.notify("error", f"call not started: {e}")
            return
        await self.send_to(offer.window, {"type": "call_requested"})

    def forget_window(self, window: web.WebSocketResponse) -> None:
        if self.echo_window is window:
            self.end_echo_test()
        offered = self.offer if self.offer is not None and self.offer.window is window else None
        if offered is not None:
            self.offer = None
        if self.enrolling is not None and not self.enrolling["saving"] and offered is not None and offered.accepted:
            self.enrolling = self.recording = None
            self.spawn(self.report_abandoned_enrollment())

    async def report_abandoned_enrollment(self) -> None:
        await self.stop_speaking()
        await self.broadcast(ENROLL_OVER)
        await self.notify("error", "enrollment stopped: the window closed; nothing was saved")
        if self.state in ("listening", "transcribing"):
            await self.set_state(self.resume_state())

    async def mute_call(self, call: calling.Call, on: bool) -> None:
        held_the_pause = self.paused_by is not None and self.paused_by is call.recording
        dropped = call.mute(on)
        if held_the_pause:
            await self.resume_reply()
        elif dropped and self.state == "listening":
            await self.set_state(self.resume_state())
        await self.broadcast({"type": "call", **self.call_snapshot()})

    async def use_call_devices(self, call: calling.Call, pair: Pair) -> None:
        held_the_pause = self.paused_by is not None and self.paused_by is call.recording
        moved = pair.input not in ("", call.named_mic)
        call.pair, call.named_mic = pair, pair.input or call.named_mic
        log.info("call devices are now %r and %r, %s", pair.input, pair.output,
                 "talk-over on" if call.talk_over else "listening between replies")
        if held_the_pause and not call.talk_over:
            await self.carry_on_without(call)
        await self.broadcast({"type": "call", **self.call_snapshot()})
        missing = await self.missing_voiceprint_notice(call) if moved else None
        if missing:
            await self.notify("info", missing)

    async def missing_voiceprint_notice(self, call: calling.Call) -> str | None:
        if not call.voice_auth:
            return None
        enrolled = await asyncio.to_thread(waking.load_voiceprints, self.home, call.settings.voiceprint)
        return voiceprint_notice(call.pair.input, {entry.mic for entry in enrolled})

    async def set_call_voice_auth(self, call: calling.Call, on: bool) -> None:
        if on and not call.voice_auth:
            try:
                voiceprint = await asyncio.to_thread(calling.load_voice_check, call.settings, self.home)
            except calling.Refused as e:
                await self.notify("error", f"voice authentication stays off: {e}")
                return
            if self.call is not call:
                await asyncio.to_thread(voiceprint.close)
                return
            call.require_voice(voiceprint)
        elif not on and not call.settings.voice_auth:
            await call.stop_requiring_voice()
        await self.broadcast({"type": "call", **self.call_snapshot()})

    async def request_call(self, window: web.WebSocketResponse | None) -> None:
        if window is None:
            await self.notify("error", f"call not started: {self.refusal_before_loading() or 'no window heard the request'}")
        else:
            await self.send_to(window, {"type": "call_requested"})
        if self.state != "speaking":
            await self.set_state(self.resume_state())

    async def start_call(self, window: web.WebSocketResponse, pair: Pair) -> None:
        self.end_echo_test("a call started")
        why = self.refusal_before_loading()
        if why is None:
            self.calls_loading += 1
            try:
                if await asyncio.to_thread(calling.offer_due, self.config["wake"], self.home) and self.offer is None:
                    await self.offer_voice_auth(window)
                    return
                call = await self.load_to_the_end(self.open_call(window, pair))
            except calling.Refused as e:
                why = str(e)
            finally:
                self.calls_loading -= 1
        if why is not None:
            await self.notify("error", f"call not started: {why}")
            await self.send_to(window, {"type": "call", **self.call_snapshot(), "refused": True})
            return
        log.info("call started with %r and %r, %s", pair.input, pair.output,
                 "talk-over on" if call.talk_over else "listening between replies")
        await self.set_aside_other_listening()
        missing = await self.missing_voiceprint_notice(call)
        await self.broadcast({"type": "call", **self.call_snapshot()})
        await self.send_to(window, {"type": "sound", "name": "start"})
        self.spawn(self.watch_call(call))
        spoken = start_notice(call.talk_over, call.voice_auth)
        if spoken or missing:
            await self.notify("info", " ".join(part for part in (spoken, missing) if part))
        if spoken:
            self.speak_after_the_current_speech(call, spoken)

    async def open_call(self, window: web.WebSocketResponse, pair: Pair) -> calling.Call:
        why = self.refusal_before_loading()
        if why is not None:
            raise calling.Refused(why)
        call = await asyncio.to_thread(calling.load, self.config["wake"], self.config["call"]["idle_s"], self.home,
                                       window, pair)
        try:
            await self.match_saved_voice_auth(call)
            why = self.refusal_before_loading()
            if why is not None:
                raise calling.Refused(why)
        except calling.Refused:
            await call.close()
            raise
        self.call = call
        return call

    async def match_saved_voice_auth(self, call: calling.Call) -> None:
        wanted = calling.voice_auth_shown(self.config["wake"], self.home)
        if wanted and not call.voice_auth:
            call.require_voice(await asyncio.to_thread(calling.load_voice_check, call.settings, self.home))
        elif call.voice_auth and not wanted:
            await call.stop_requiring_voice()

    async def set_aside_other_listening(self) -> None:
        async with self.wake_lock:
            self.recording = None
            if self.waker is not None:
                self.waker.cancel()
                self.waker.follow_up.close()
        if self.state in ("listening", "wake_word"):
            await self.set_state(self.resume_state())

    def speak_after_the_current_speech(self, call: calling.Call, text: str) -> None:
        waiting = self.spawn(self.speak_in_turn(call, text))
        self.waiting_speech.add(waiting)
        waiting.add_done_callback(self.waiting_speech.discard)

    async def speak_in_turn(self, call: calling.Call, text: str) -> None:
        while self.speaking and not self.speaking.done():
            await asyncio.wait([self.speaking])
        if self.call is call:
            self.speaking = asyncio.create_task(self.speak(text))

    async def call_frame(self, call: calling.Call, samples: np.ndarray) -> None:
        if self.state == "speaking" and not call.talk_over:
            call.ignore_audio()
            return
        for event in await call.hear_chunk(samples):
            if self.call is not call:
                return
            if isinstance(event, calling.Began):
                playing = self.state == "speaking" and self.speaking is not None and not self.speaking.done()
                if playing or self.paused_by is not None:
                    call.probe_the_pause()
                    await self.pause_reply(event)
                await self.set_state("listening")
            elif isinstance(event, calling.Probing):
                self.spawn(self.probe_call_clip(call, event))
            elif isinstance(event, calling.Noise):
                await self.carry_on_without(call)
            elif isinstance(event, calling.Clip):
                await self.set_state("transcribing")
                self.spawn(self.heard_call_clip(call, event))
            else:
                await self.end_call(call, event.why)

    def still_worth_probing(self, call: calling.Call, probing: calling.Probing) -> bool:
        return self.call is call and self.paused_by is probing.recording and call.nothing_said_since(probing)

    async def probe_call_clip(self, call: calling.Call, probing: calling.Probing) -> None:
        try:
            async with self.stt_in_use:
                if not self.still_worth_probing(call, probing):
                    return
                text = await asyncio.to_thread(self.stt.transcribe, probing.samples)
        except EngineError as e:
            if self.still_worth_probing(call, probing):
                await self.notify("error", f"transcription: {e}")
                await self.carry_on_without(call)
            return
        if not self.still_worth_probing(call, probing):
            return
        judged = verdict(text, self.reply_sentences, self.playing_sentence())
        if reply_carries_on(judged) and call.judged_noise(probing):
            await self.carry_on_without(call)

    async def end_call_by_voice(self, call: calling.Call) -> None:
        call.drop_clip()
        await self.drop_paused_speech()
        await self.end_call(call)

    async def heard_call_clip(self, call: calling.Call, clip: calling.Clip) -> None:
        token = object()
        self.hearing.add(token)
        judged_in_full = False
        try:
            text, judged, trouble = await self.judge_call_clip(call, clip)
            judged_in_full = True
        finally:
            stopped = token not in self.hearing
            self.hearing.discard(token)
            call.clip_judged()
            if not judged_in_full and self.paused_by is clip.recording:
                await self.resume_reply()
        if self.call is not call:
            if text is not None and not stopped:
                await self.notify("info", "the call ended while your words were being transcribed, so they were not sent")
            return
        if trouble:
            await self.end_call(call, trouble)
        elif stopped:
            await self.set_state(self.state_after_a_clip(call), self.said)
        elif judged is Verdict.END_CALL:
            await self.end_call_by_voice(call)
        elif judged is Verdict.STOP:
            await self.stop_in_call(call)
        elif judged is Verdict.REFUSED_STOP:
            await self.stop_speech()
            await self.set_state(self.state_after_a_clip(call), self.said)
        elif text is None:
            if judged is Verdict.REFUSED:
                await self.notify("info", "I didn't recognize that voice, so I carried on.")
            if self.paused_by is clip.recording:
                await self.resume_reply()
            else:
                await self.set_state(self.state_after_a_clip(call), self.said)
        else:
            log.info("heard %.1fs in the call: %r", clip.samples.size / SAMPLE_RATE, text[:200])
            await self.drop_paused_speech()
            self.state = self.state_after_a_clip(call)
            await self.act_on_words(text)

    def state_after_a_clip(self, call: calling.Call) -> str:
        if self.state == "transcribing" and not call.holding_clip:
            return self.resume_state()
        return self.state

    async def judge_call_clip(self, call: calling.Call,
                              clip: calling.Clip) -> tuple[str | None, Verdict | None, str | None]:
        try:
            async with self.stt_in_use:
                text = await asyncio.to_thread(self.stt.transcribe, clip.samples)
        except EngineError as e:
            await self.notify("error", f"transcription: {e}")
            return None, None, None
        if clip.over_reply:
            judged = verdict(text, self.reply_sentences, self.playing_sentence())
            wanted = judged is Verdict.SPEECH
        else:
            judged = verdict(text, self.reply_sentences, len(self.reply_sentences))
            wanted = prompts_while_silent(judged, clip.recording.started_at - self.reply_ended_at)
        if not wanted:
            return None, judged, None
        if self.call is call:
            accepted, trouble = await call.check_voice(clip.samples)
            if self.call is call:
                if accepted:
                    return text, judged, trouble
                if not trouble:
                    log.info("voice refused: %.1fs, %d words", clip.samples.size / SAMPLE_RATE, len(words_of(text)))
                    if clip.over_reply:
                        judged = refused_over_a_reply(text, self.reply_sentences, self.playing_sentence())
                return None, judged, trouble
        return text, judged, None

    async def watch_call(self, call: calling.Call) -> None:
        while self.call is call:
            await asyncio.sleep(calling.TICK_S)
            now = calling.clock()
            if self.state in ("speaking", "thinking") or self.pending or self.session["busy"]:
                call.idle.active(now)
            if call.mic_dropped(now):
                await self.end_call(call, "the call's microphone stopped sending audio")
            elif call.idle.expired(now):
                await self.end_call(call)
            else:
                await self.tell_of_a_prompt(call)
                await self.sound_while_working(call)

    def nothing_to_hear(self, call: calling.Call) -> bool:
        """Neither the user nor the orb is speaking."""
        return (self.state in ("idle", "thinking") and not call.holding_clip and not self.speech_held
                and (self.speaking is None or self.speaking.done()))

    async def tell_of_a_prompt(self, call: calling.Call) -> None:
        """Says that the agent has stopped to ask the user something on screen, and reminds them of it."""
        try:
            ask = await asyncio.to_thread(self.link.asking)
        except (agents.LinkError, OSError, ValueError) as e:
            log.warning("permission prompt: %s", e)
            return
        if self.call is not call or not self.nothing_to_hear(call):
            return
        news = call.prompts.news(ask and ask.at, calling.clock())
        if news is None:
            return
        text = prompt_notice(news, self.link.name, ask.tool)
        await self.send_to(call.owner, {"type": "sound", "name": "asking"})
        await self.notify("info", text)
        self.speak_after_the_current_speech(call, text)

    async def sound_while_working(self, call: calling.Call) -> None:
        working = bool(self.pending) or self.session["busy"] or self.typed_command is not None
        if call.pulse.due(working and self.nothing_to_hear(call) and self.voice, calling.clock()) and self.call is call:
            await self.send_to(call.owner, {"type": "sound", "name": "working"})

    async def end_call(self, call: calling.Call, why: str | None = None) -> None:
        if self.call is not call:
            return
        self.call = None
        await asyncio.shield(self.spawn(self.release_call(call, why)))

    async def release_call(self, call: calling.Call, why: str | None) -> None:
        log.info("call ended%s", f": {why}" if why else "")
        call.release_clips()
        await self.resume_reply()
        await self.restart_wake_word()
        if self.state in ("listening", "transcribing"):
            await self.set_state(self.resume_state())
        await self.send_to(call.owner, {"type": "sound", "name": "end"})
        await self.broadcast({"type": "call", **self.call_snapshot()})
        if why:
            await self.notify("error", why)
        await call.close()

    async def restart_wake_word(self) -> None:
        async with self.wake_lock:
            if self.waker is None:
                return
            try:
                await asyncio.to_thread(self.waker.start_afresh)
            except EngineError as e:
                await self.wake_failed(e)

    def handling_from(self, window: web.WebSocketResponse):
        if self.call is not None and window is self.call.owner:
            return self.call.not_counting_as_mic_silence()
        return contextlib.nullcontext()

    # ---- socket ----

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=4 * 1024 * 1024)
        await ws.prepare(request)
        self.sockets.add(ws)
        log.info("window connected (%d open)", len(self.sockets))
        self.empty_since = None
        await ws.send_json(self.snapshot())
        self.spawn(self.send_queued())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    message = json.loads(msg.data)
                    with self.handling_from(ws):
                        if message.get("type") in CALL_MESSAGES:
                            await self.call_message(ws, message)
                        else:
                            await self.on_message(message)
                elif msg.type == WSMsgType.BINARY:
                    with self.handling_from(ws):
                        await self.audio_frame(msg.data, ws)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.sockets.discard(ws)
            log.info("window closed (%d open)", len(self.sockets))
            if not self.sockets:
                self.empty_since = time.monotonic()
            self.forget_window(ws)
            if self.call is not None and self.call.owner is ws:
                await self.end_call(self.call)
        return ws

    async def on_message(self, message: dict) -> None:
        # A request runs as its own task: Copilot's link blocks until the reply, and the socket loop has to keep
        # reading so that Stop can arrive meanwhile.
        kind = message.get("type")
        if kind == "ask":
            if message.get("active") is not True:
                await self.notify("error", "orb.send works only during a click or key press", message.get("ref"))
                return
            self.spawn(self.ask(str(message.get("text", "")), speak=bool(message.get("speak", True)), ref=message.get("ref"),
                                sender=page_sender(message)))
        elif kind == "typed":
            self.spawn(self.typed(str(message.get("text", "")), message.get("ref")))
        elif kind == "stop":
            await self.stop()
        elif kind == "stop_speech":
            await self.stop_speech()
        elif kind == "seen":
            await self.mark_seen()
        elif kind == "ptt_start":
            mic = message.get("input")
            await self.ptt_start(mic if isinstance(mic, str) else "")
        elif kind == "enroll":
            self.spawn(self.enroll_from_a_window())
        elif kind == "ptt_stop":
            self.spawn(self.ptt_stop())
        elif kind == "enroll_cancel":
            await self.cancel_enrolling()
        elif kind == "played":
            self.played.set()
        elif kind == "speed":
            try:
                await self.set_speed(float(message.get("value")))
            except (TypeError, ValueError, OverflowError):
                pass
        elif kind == "volume":
            try:
                await self.set_volume(float(message.get("value")))
            except (TypeError, ValueError, OverflowError):
                pass
        elif kind == "label_place":
            await self.set_label_place(str(message.get("place", "")))
        elif kind == "tab_order":
            await self.set_tab_order(message.get("order"))
        elif kind == "skin_size":
            try:
                await self.set_skin_size(float(message.get("value")))
            except (TypeError, ValueError, OverflowError):
                pass
        elif kind == "voice":
            await self.set_voice(bool(message.get("on")))
        elif kind == "speak_text":
            if message.get("active") is not True:
                log.info("a request to read aloud arrived without a click or key press; ignored")
                return
            await self.speak_text(str(message.get("text", "")), message.get("said"))
        elif kind == "log":
            log.warning("page: %s", str(message.get("text", ""))[:500])
        elif kind == "tts_stream":
            await self.set_tts_stream(message.get("on") is True)
        elif kind == "tts_voice":
            await self.set_tts_voice(str(message.get("id", "")))
        elif kind == "tts_engine":
            await self.set_tts_engine(str(message.get("name", "")))
        elif kind == "stt_engine":
            await self.set_stt_engine(str(message.get("name", "")))
        elif kind == "action":
            self.spawn(self.page_action(message))
        elif kind == "command":
            self.spawn(self.page_command(message))
        elif kind == "theme":
            await self.set_theme(str(message.get("name", "")))
        elif kind == "skin":
            await self.set_skin(str(message.get("name", "")))
        elif kind == "skin_option":
            await self.set_skin_option(str(message.get("option", "")), str(message.get("value", "")))
        elif kind == "panel_close":
            name = str(message.get("name", ""))
            if name in self.panels:
                self.drop_panel(name)
                await self.drop_queued("panel", name)
                await self.broadcast({"type": "panel_close", "name": name})
        elif kind == "widget":
            name = str(message.get("name", ""))
            problem = await (self.widget_on(name) if message.get("on") else self.widget_off(name))
            if problem:
                await self.notify("error", f"widget {name}: {problem}")
        elif kind == "widget_place":
            await self.place_widget(str(message.get("name", "")), message)


    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def broadcast(self, message: dict) -> None:
        for ws in list(self.sockets):
            try:
                await ws.send_json(message)
            except ConnectionResetError:
                self.sockets.discard(ws)

    async def send_to(self, window: web.WebSocketResponse, message: dict) -> None:
        if window.closed:
            return
        try:
            await window.send_json(message)
        except ConnectionResetError:
            self.sockets.discard(window)

    async def send_bytes_to(self, window: web.WebSocketResponse, data: bytes) -> None:
        if window.closed:
            return
        try:
            await window.send_bytes(data)
        except ConnectionResetError:
            self.sockets.discard(window)

    async def broadcast_bytes(self, data: bytes) -> None:
        for ws in list(self.sockets):
            try:
                await ws.send_bytes(data)
            except ConnectionResetError:
                self.sockets.discard(ws)

    async def set_state(self, state: str, said: str | None = None) -> None:
        assert state in SERVER_STATES, state
        if state != self.state:
            log.info("state %s -> %s", self.state, state)
        self.state, self.said = state, said
        await self.broadcast({"type": "state", "state": state, **({"said": said} if said else {})})
        if state == "idle" and self.queue:
            self.spawn(self.send_queued())

    async def notify(self, level: str, text: str, ref=None) -> None:
        (log.warning if level == "error" else log.info)("notice (%s): %s", level, text)
        await self.broadcast({"type": "notice", "level": level, "text": text, "ref": ref})

    # ---- lifecycle ----

    async def watch_attachment(self) -> None:
        while True:
            was = self.attached
            self.attached = await asyncio.to_thread(self.link.probe)
            if was and not self.attached:
                await self.drop_queue(f"{self.link.name} went away")
            await self.announce_attachment()
            await self.announce_tasks()
            await asyncio.sleep(ATTACH_RECHECK_S)

    async def stop_server(self, request: web.Request) -> web.Response:
        """`orb stop`: tells every window the orb is closing, then lets run() shut the server down."""
        await self.broadcast({"type": "closing"})
        self.stopping = True
        return web.json_response({"ok": True})

    async def window_coming(self, request: web.Request) -> web.Response:
        if self.stopping or self.leaving:
            raise web.HTTPGone()
        self.empty_since = time.monotonic()
        return web.json_response({"ok": True})

    async def watch_window(self, grace: float = WINDOW_GRACE_S, poll: float = 1) -> None:
        """Returns once no page has been connected for `grace` seconds, or at once after a stop."""
        self.empty_since = time.monotonic()
        while not self.stopping and (self.sockets or self.empty_since is None or time.monotonic() - self.empty_since < grace):
            await asyncio.sleep(poll)
        self.leaving = True

    async def run(self) -> None:
        # The first answer to /health already says whether an agent is attached, so `orb open` never reports "not
        # attached" for the moment before the first check has run.
        self.attached = await asyncio.to_thread(self.link.probe)
        self.voice_menu = self.menu_of(await asyncio.to_thread(self.tts.voices)) if self.tts else None
        runner = web.AppRunner(self.app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, loopback.HOST, self.port).start()
        write_json(port_file(state_dir(self.home, self.repo_root), self.agent), {"port": self.port})
        write_json(server_file(state_dir(self.home, self.repo_root), self.agent),
                   {"port": self.port, "token": self.token, "pid": os.getpid(), "agent": self.agent,
                    "repo": str(self.repo_root)})
        log.info("listening on %s for %s (%s)", self.origin, self.repo_root, self.agent)
        await self.show_saved_widgets()
        self.begin_loading()
        attachment = asyncio.create_task(self.watch_attachment())
        session = asyncio.create_task(self.watch_session())
        panel_files = asyncio.create_task(self.watch_pages())
        captured = asyncio.create_task(self.pump_capture())
        await self.watch_window()
        captured.cancel()
        await self.close_engines_in_use()
        if self.capture is not None:
            await asyncio.to_thread(self.capture.close)
        log.info("stopped" if self.stopping else "no window for %ds; exiting", *(() if self.stopping else (WINDOW_GRACE_S,)))
        attachment.cancel()
        session.cancel()
        panel_files.cancel()
        for open_pages in self.open_pages().values():
            for name in list(open_pages):
                self.drop_page(open_pages, name)
        mine = server_file(state_dir(self.home, self.repo_root), self.agent)
        if (read_json(mine) or {}).get("pid") == os.getpid():
            mine.unlink(missing_ok=True)
        for ws in list(self.sockets):
            await ws.close()
        await runner.cleanup()


def make_link(agent: str, state: Path, config, repo: Path):
    if agent == "claude":
        return ClaudeLink(state, repo=repo)
    from orb.copilot import CopilotLink
    return CopilotLink(copilot_channel_file(state), turns=state, repo=repo)


CHANNEL_TAG = re.compile(r"<(?=\s*/?\s*channel\b)", re.I)


def page_text(text: str) -> str:
    return CHANNEL_TAG.sub("&lt;", text)


def page_sender(message: dict) -> str:
    """The mark a page's request carries to the agent: which panel or widget sent it."""
    kind = message.get("kind") if message.get("kind") in ("panel", "widget") else "page"
    name = message.get("page") if isinstance(message.get("page"), str) and pages.NAME.match(message["page"]) else "unknown"
    return f'[sent by the orb {kind} "{name}", not spoken]'


def engine_launcher(repo: Path, agent: str):
    return engine_client.launcher({"pid": os.getpid(), "repo": str(repo), "agent": agent})


def render_factor_text(rendered_s: float, audio_s: float) -> str:
    return f"render factor {rendered_s / audio_s:.2f}" if audio_s else "no audio rendered"


def stream_menu(engine: str, offered: bool, on: bool) -> dict:
    return {"on": on, "offered": offered, "reason": None if offered else f"the {engine} engine does not stream speech"}


def voice_menu(catalogue: list[dict] | None, configured) -> dict | None:
    """The catalogue with the configured voice marked: the first entry when none is configured, none for an id the
    catalogue lacks."""
    if catalogue is None:
        return None
    ids = [voice["id"] for voice in catalogue]
    current = ids[0] if configured is None and ids else configured if configured in ids else None
    return {"voices": catalogue, "current": current}


def speech_loaders(config, home: Path, agent: str, launch) -> dict:
    """What the server loads once its window can open, by kind: each takes the `report` that hears what its engine says
    it is doing."""
    log.info("loading speech engines: stt=%s tts=%s", config["stt"]["engine"], config["tts"]["engine"])
    loaders = {
        "stt": lambda report: Stt(lambda name: engine_settings(config["stt"] | ({"engine": name} if name else {})), home,
                                  launch=launch, report=report),
        "tts": lambda report: Tts(lambda name: engine_settings(config["tts"] | ({"engine": name} if name else {})),
                                  lambda name: tts_call_settings(config["tts"], agent, name), home, launch=launch, report=report),
    }
    if config["wake"] is not None:
        loaders["wake"] = lambda report: waking.build(config["wake"], home, report=report)
    return loaders


def start_capture(section: dict | None, home: Path) -> tuple[Capture | None, str | None]:
    if section is None:
        return None, None
    try:
        capture = Capture(section, home)
    except EngineError as e:
        log.warning("capture engine off, using the browser's microphone: %s", e)
        return None, str(e)
    log.info("capturing the microphone with %s (%s, %.2f s buffer)", capture.name, capture.device, capture.latency)
    return capture, None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--agent", required=True, choices=("claude", "copilot"))
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--home", type=Path, default=Path.home())
    return parser


def read_token(stream) -> str:
    token = stream.readline().strip()
    if not token:
        raise SystemExit("orb server: no token on standard input")
    return token


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    token = read_token(sys.stdin)
    repo = args.repo.resolve()
    logs.setup(logs.log_path(state_dir(args.home, repo), args.agent))
    config = load_for(repo, args.home)
    for warning in config.warnings:
        log.warning(warning)
    launch = engine_launcher(repo, args.agent)
    capture, capture_off = start_capture(config["capture"], args.home)
    link = make_link(args.agent, state_dir(args.home, repo), config, repo)
    server = OrbServer(repo, args.agent, args.port, token, args.home, link, capture=capture, capture_off=capture_off, launch=launch,
                       loaders=speech_loaders(config, args.home, args.agent, launch))
    try:
        asyncio.run(server.run())
    finally:
        for engine in (server.stt, server.tts, server.waker):
            if engine is not None:
                engine.close()


if __name__ == "__main__":
    main()
