# agent-orb

A voice window for Claude Code and GitHub Copilot CLI, on Windows and macOS. Hold a button and talk; the agent's
reply is read aloud in a local voice; ask it to show something and an HTML panel slides in beside the orb.

With the built-in engines, speech never leaves the machine: Moonshine turns your voice into text and Kokoro speaks
the reply. Moonshine runs on the CPU; Kokoro uses an NVIDIA GPU when the machine has one that loads, and the CPU
otherwise. An engine you add yourself may be a cloud service; see [Speech engines](#speech-engines).

<p align="center">
  <img src="docs/images/window-clip.webp" width="960" alt="The orb window in use: the pulse orb turns green while listening and orange while thinking, a panel charting a week of build times slides in beside it, and the orb pulses pink as the reply is spoken">
</p>

- [What you get](#what-you-get)
- [Install](#install)
- [First run](#first-run)
- [Everyday use](#everyday-use), [Call mode](#call-mode)
- [Where your things live](#where-your-things-live)
- [Config](#config)
- [Panels](#panels), [Widgets](#widgets), [Skins](#skins), [Themes](#themes)
- [Speech engines](#speech-engines), [Wake word](#wake-word)
- [Troubleshooting](#troubleshooting), [Uninstall](#uninstall), [Developing](#developing)

## What you get

- **Push to talk**: hold the button, or Space with the window focused, and speak; the reply is read aloud.
- **Local speech**: the built-in transcription and voice run on your machine. An engine you add yourself can change that.
- **Voice, speed and volume**: pick the speech engine and its voice in settings, set the speed and volume with sliders in the menu. The engine, voice and speed are saved per repo, and the volume per voice for all your repos.
- **Call mode** (beta): optional. Start a call and speak without holding anything, and on a tested mic and speaker talk over a reply to pause it (see [Call mode](#call-mode)).
- **Mute and stop**: `M` silences replies without closing the orb (in a call it mutes the microphone, and the menu's `Mute` silences replies); `Escape` ends the speech or the agent's turn (during a call, only the speech; with a pop-out modal open, it closes that and leaves the turn running).
- **Talk while it works**: status, repeat and "what did I miss?" are answered at once; anything else waits for the turn to end.
- **Transcript**: every exchange, typed or spoken, with the agent's steps folded in (`T`).
- **Panels**: ask the agent to show something and a page slides in beside the orb, with tabs, explain buttons and live data from your own feeds.
- **Widgets**: small pages of your own floating over the orb, such as a clock or a usage meter.
- **Skins and themes**: change how the orb looks (`B` cycles skins) and how everything around it is styled.
- **Wake word**: optional hands-free start, which can answer your enrolled voice only.
- **Your own engines**: plug in any speech-to-text or voice engine as a folder.

## Install

### Prerequisites

You need `uv`, `node` 24 or later, and Chrome.

- **Windows**: `winget install astral-sh.uv OpenJS.NodeJS.LTS Google.Chrome`
- **macOS** (with [Homebrew](https://brew.sh)): `brew install uv node` and `brew install --cask google-chrome`

Python and the speech models are fetched on the first open; nothing else to install by hand.

### Claude Code

Claude Code 2.1.275 or later installs it in one step:

```
/plugin install agent-orb --marketplace NerdoBaggins/agent-orb
```

On an older Claude Code, add the marketplace first, then install:

```
/plugin marketplace add NerdoBaggins/agent-orb
/plugin install agent-orb@nerdobaggins
```

Then start Claude Code with the channel flag, every time you want the orb:

```
claude --dangerously-load-development-channels plugin:agent-orb@nerdobaggins
```

**What the flag does.** A plugin's MCP server normally only answers the agent; a *channel* may also push messages
into the session, which is how your speech reaches Claude Code. Channels are a research preview, so Claude Code
asks you to confirm the flag at every start. The channel named here is this plugin's own (`channel/orb-channel.mjs`,
registered by its `.mcp.json`, no npm dependencies). It listens on `127.0.0.1` only, makes a fresh random secret
each time the session starts, and refuses any request from a browser or without that secret. The secret is written
to this repo's state folder under `~/.config/orb/`, readable by you only, which is where the orb server on this
machine picks it up. Without the flag the orb opens but reports **Not attached**.

### Copilot CLI

Install from the same marketplace:

```
copilot plugin marketplace add NerdoBaggins/agent-orb
copilot plugin install agent-orb@nerdobaggins
```

Then start Copilot in the repo you want the orb for, with its experimental mode on:

```
copilot --experimental
```

A default Copilot loads a plugin's extensions only in experimental mode, and the orb reaches Copilot through one. To keep it on,
run `/experimental on` inside Copilot once: it saves the mode in Copilot's settings, and a plain `copilot` is then
enough.

**How the orb reaches it.** The plugin carries a Copilot extension (`extensions/orb/extension.mjs`, no npm
dependencies). Copilot starts it with each session and joins it to that session over a private pipe, so Copilot
itself opens no port. The extension then opens the orb's way in, on the same terms as the Claude Code channel: it
listens on `127.0.0.1` only, makes a fresh random secret each time it starts (after `/clear` too), and refuses any
request from a browser or without that secret. The secret is written to this repo's state folder under
`~/.config/orb/`, readable by you only, which is where the orb server on this machine picks it up.

Working on the orb itself? Load it from a checkout instead: see [Developing](#developing).

### Several Copilots at once

Copilots in different repos need nothing: each repo has its own state folder, so each orb finds its own Copilot.
One orb per agent per repo: of two Copilots in the same repo, only the first started is reachable, until it exits.

Coming from 0.4.0? A shell function that starts `copilot --ui-server --port …` or sets `ORB_COPILOT_PORT`, as the
0.4.0 README suggested, is no longer needed: drop both, or the uncredentialed UI server keeps running beside the orb.

## First run

In either agent, say or type *"open the orb"*. The agent runs `orb open`, and a window opens in a browser profile of
the orb's own.

- **The first open is slow to speak.** The window opens at once and works in text while the speech engines load, saying
  what each is doing. On the first run their Python dependencies install themselves and the speech models (about
  400 MB) download once; later opens take seconds.
- **The browser asks for the microphone** once per repo and agent, since each has its own port. The orb reuses that
  port on every later open, so the permission sticks, unless something else has taken it in the meantime.
- **Talk:** hold the round button, or hold Space while the window has focus, and speak. Release to send. The reply is
  read aloud and shown under the orb.

There is one orb per agent per repo. Opening it again while it is running reopens its window if you closed it;
otherwise it prints the open orb's address.

### The menu

One small button sits in the top-right corner (of the orb's side when panels share the window). Its dot is the orb's
state colour; badges show how many replies you missed and that speech is muted, a ring that the wake word is
listening, and a dashed border that the orb is not attached, which a notice over the orb also explains. Hovering does
nothing. Click it to open the menu; click it again, click anywhere else or press `Escape` to close it.

| In the menu | What it does |
|---|---|
| Header | the repo, the session the orb is attached to (Claude Code's `/rename` name, Copilot's session name, following a rename within a few seconds), the wake word, and the missed replies (click to mark them seen) |
| Running | what the agent is running in the background and for how long; only while something runs |
| Panels… | every panel you can open ([Panels](#panels)) |
| Panels on screen | hides the open panels, or brings them back (`P`); only while a panel is open |
| Release notes | shows or hides what changed in each release, with a speaker button on every change and release that explains it aloud and stops it when pressed again (`R`) |
| Settings | shows or hides the settings panel |
| Transcript | shows or hides the transcript (`T`) |
| Type | shows or hides the box to type a request in (`Enter` opens it) |
| Widgets | ticks your installed widgets on or off; `Arrange widgets` moves and resizes them ([Widgets](#widgets)) |
| Mute | mutes or unmutes speech (`M`, outside a call) |
| Speed | the voice speed, from 0.7 to 1.6 |
| Volume | how loud the current voice is, from 50% to 300%, remembered for each voice; turning up a very quiet voice also makes the orb move more |

What you set once is under `Look and speech` in the settings panel:

| Setting | What it does |
|---|---|
| Hearing | every installed transcription engine; switching loads it at once |
| Size | the orb's size, marked at normal; each skin keeps its own |
| Skin | every installed skin (`B` cycles them), and the skin's own options |
| Speech | every installed voice engine; switching loads it at once |
| Stream speech | plays a sentence while the engine is still rendering it, so speech starts sooner (see [Streaming speech](#streaming-speech)); greyed, with the reason, when the engine does not stream |
| Theme | every installed theme |
| Voice | the current engine's voices, when it offers them; each engine keeps its own choice |

The settings panel also has a `Calls (beta)` group, described in [Call mode](#call-mode).

Everything you change in either place is saved for this repo only, except the volume, `answer only to my voice`, the
echo test's result and your voiceprints, which hold for every repo on this machine.

### Keyboard shortcuts

They work while the orb window has focus and you are not typing in a text field.

| Key | What it does | Config key |
|---|---|---|
| `Space` (hold) | push to talk; during a call, stop | `ptt_key` |
| `M` | mute or unmute; during a call, the microphone | `mute_key` |
| none until you set one | start or end a call, with call mode on | `call_key` |
| `T` | show or hide the transcript | — |
| `R` | show or hide the release notes | — |
| `Enter` | open the box to type a request in, unless a control, panel or widget has focus | — |
| `B` | next skin | `skin_key` |
| `P` | hide the open panels, and bring them back as they were | `panels_key` |
| `Escape` | with a pop-out modal open, end the speech or else close the modal, never the turn; otherwise close the box you are typing in, the menu or the arrange mode; otherwise restore the orb and panels split; otherwise stop the speech or the agent's turn (during a call, only the speech) | — |

A skin can add keys of its own for its options.

### The window

With no panels, the orb has the whole window. With panels open, the orb takes about a third of it:

- Drag the divider to resize; dropped near an edge, it gives that side the whole window.
- Double-click the orb and it takes the whole window. Double-click a panel's tab and that panel does, with the orb out
  of sight and the menu button's dot carrying its state. Either again, or `Escape`, restores the split.

## Everyday use

**The orb follows the session, not just its own requests.** A turn typed in the terminal shows as working, with the
step it is on, and its reply is spoken too, as is the one the agent gives when a background task it started
finishes. The transcript lists everything: what was typed (in the orb or the terminal), what the agent said, and the
steps between them folded into one line.

**Replies you missed.** A reply that finishes while the window is unfocused counts as new, spoken or not: a badge
shows on the menu button and in the title, cleared when you look at the window, and "what did I miss?" reads them aloud.

**Talking while it works.** While the session is busy, the orb answers repeat, status and "what did I miss?" itself,
and holds anything else to send as your next request when the turn ends.

**Muting.** `Mute` in the menu or `M` mutes the orb: speech stops at once, no reply is rendered while
muted, and a reply that arrives muted is not read on unmute. A speaker button you click still reads its text. In a
call `M` mutes the microphone instead, and `Mute` in the menu still silences the orb.

**Closing.** Closing the window ends the orb: the server exits 20 seconds after its last window goes, and `orb stop`
ends it at once. The window keeps the outcome of your last try (what it heard, or why it could not listen) until the
next one.

### Commands

You rarely type these; the agent runs them as `uv run --project <agent-orb> python -m orb ...`, where `<agent-orb>` is the
plugin's folder (the skill tells the agent where that is).

| Command | What |
|---|---|
| `orb open [--agent claude\|copilot]` | start this session's orb server and window (one per agent per repo), on the same port every time |
| `orb stop [--agent claude\|copilot]` | stop this repo's orb and close its window at once |
| `orb panel show <file.html\|name\|transcript\|releases\|settings> [--title] [--name]` | show a panel |
| `orb panel close <name>` | close one |
| `orb panels list` | saved panels |
| `orb widgets list` | installed widgets, with their scope, which are on, and which names are also panels |
| `orb widget on\|off <name>` | show or hide one of your widgets over the orb, saved for this repo; with no orb open, sets it for the next one |
| `orb command <name> [argument…]` | run a built-in Claude Code command your `commands` list allows, such as `orb command compact keep the open questions`, in the attached session once its turn ends; the orb says whether it ran (see [Built-in commands](#built-in-commands)) |
| `orb voice on\|off\|toggle [--agent claude\|copilot]` | mute or unmute the orb's speech without closing it; with no orb open, sets it for the next one |
| `orb voice enroll [--agent claude\|copilot]` | enroll a voiceprint for the microphone in use, in the open orb (five phrases, hold to read) |
| `orb log [-n N] [--agent claude\|copilot]` | the newest lines (60 unless you say) of this repo's orb log |
| `orb engines [stop]` | the speech engines this copy's orbs share, and the orbs attached to each; `stop` closes them all (see [Shared engines](#shared-engines)) |
| `orb doctor [--no-engines]` | read-only checks: tools, browser, config, skin, theme, actions, widgets, agent links, Claude Code's notice wording, engine host, engines, wake word, server capture |

Every command also takes `--repo <path>` to act on another repo than the current one.

### Built-in commands

A built-in Claude Code command such as `/compact` sent as a request reaches the agent as text, not the command. So
`orb command`, and `orb.command` from a panel or widget, types the command into the session's own terminal instead,
the way Stop sends Escape, and then watches the session's transcript for the command having run:

- Only a command your `commands` list names runs (`compact` and `context` unless you say otherwise; a repo's own
  file cannot add one). `/clear` and `/model` are left off on purpose: `/model` from here also changes your
  default model.
- The argument is one line of text, at most 4000 characters, with no control or line-break characters, so it cannot
  add a keystroke of its own. Only `color`, `compact`, `effort`, `fast`, `model` and `rename` are passed one; any
  other command refuses it, since Claude Code can hand the whole line to the agent as your own words.
- The command waits for the session's turn to end, up to 10 minutes, so the agent can ask for a compaction in the
  middle of its own reply. One waits at a time.
- It is typed after anything already in the terminal's prompt, so a half-typed line goes with it; the transcript
  check then reports that it did not run. Its Return answers a dialog Claude Code has open in that terminal, such as
  a picker you opened by hand, with the dialog's highlighted choice.
- A compaction shows in the transcript only when it ends, so the plugin's `PreCompact` hook (`manual` only) records
  when it begins. A `/compact` that has not begun within 10 seconds of being typed is reported as not started, and
  until it ran or was given up, anything you say to the orb is told that the orb is waiting on `/compact` and that
  you can type it yourself. The hook is loaded when the session starts or the plugin reloads (`/reload-plugins`); a
  session whose last turn record says its `hooks.json` predates the entry (the file passes `--hooks-version 1` to the
  hook; an older one passes nothing) is waited on in the transcript alone, up to 5 minutes.
- Under Copilot the plugin's extension compacts the session itself once the turn ends, through Copilot's history API,
  instead of typing anything. Only `/compact` runs there: it counts as run once the session's event log shows a
  successful manual compaction, and Copilot logs no trace of the others.

Where it types: iTerm2 writes into the session's pty and leaves the windows alone; Terminal brings the session's tab
to the front and types through System Events; Windows writes key events into the session's console.

## Call mode

Call mode is in beta: it works, but expect rough edges, and it may change between releases.

In a call the microphone stays open and you speak without holding anything: a pause of 1.5 seconds (`wake.silence_s`)
sends what you said. It is off until you turn it on, with `call mode` under `Calls` in the settings panel or in your config:

```json
"call": { "on": true, "idle_s": 300 }, "call_key": "KeyC"
```

| Setting in the panel | Config | Default |
|---|---|---|
| call mode | `call.on` | `false` |
| end a call after … quiet seconds | `call.idle_s` | `300` |
| answer only to my voice | see below | off |

**Start and end.** With call mode on, a phone button appears beside the talk button: press it to start a call and
again to end it. You can also say "start a call" after the wake word, and during a call "end call", "end the call" or
"hang up". A short rising sound marks the start and a falling one the end. No key does it until you set `call_key`.
A call also ends after `idle_s` seconds in which nobody speaks and
the agent is neither working nor being read aloud, when its window closes or reloads, and after 20 seconds without
audio from the microphone. Until then the window keeps trying to get one back, as after a headset is unplugged.
A call needs the speech engines loaded and the browser's microphone, so it is refused while
[server capture](#server-capture) is on. The wake word does not listen during a call.

**While the agent works.** So that a long turn is not dead silence, the call plays a short, soft low tone after every 8
seconds in which the agent is working and there is nothing else to hear. It stops while you speak and while the orb does.

**When Claude Code needs you.** If Claude Code stops to ask permission to use a tool, to ask you a question or to have a
plan approved, the call plays a three-note chime, says what it asked for and shows the same words in the window, once
neither you nor the orb is speaking. You answer in Claude Code; nothing you say in the call approves it. Claude Code does
not report an approval until the approved step has finished, so the notice may come after you have answered, you are
reminded after a minute and then after twice as long each time that it "may still" be waiting, and the working tone
carries on either way. A subagent's prompt is told once, with no reminders.

Not announced: a sandboxed command asking for network access, a form or link an MCP server puts up, and Copilot's
permission prompts. In a session that was already running when you updated the plugin, run `/reload-plugins` or restart
it to get the notices.

`Mute` in the menu silences the working tone and the spoken words; the chime and the window's notice stay.

**During a call.** What you say while the agent works is sent when its turn ends. Saying only "stop" (once or several
times) or "cancel" stops the speech and the agent's turn, as do the Stop button, the round button and Space. `Escape`
ends the speech and does not stop the agent. A "stop" or "end call" acts once you have been quiet for
`wake.silence_s`. `M` mutes and unmutes the microphone, and the window says `mic muted`; `Mute` in the menu still
silences the orb.

**Talking over a reply.** On a microphone and speaker that have passed the echo test, start talking and the reply
pauses. A cough, or only "okay", "yeah", "right", "mm-hm" or "uh-huh", lets it carry on from where it was. Anything
else drops the rest of the reply and is sent. A very quick "stop" can be missed: say "stop there", which is sent like
anything else, or press `Escape` to end the speech. With `answer only to my voice` on, a voice the orb does not
recognize lets it carry on, and the window says so; but if the words include "stop" or "cancel", the speech ends, as
with `Escape`: nothing is sent and the agent is not stopped. A "stop" or "cancel" among other words does not count when
the sentence being read, or the one before it, says that word. A voice or a television nearby can hold a reply paused.

**The echo test** checks that the microphone does not hear the orb. Choose the microphone and speaker you will use as
the system's defaults, open the settings panel, press `Run the echo test` and stay quiet while it reads a short
passage twice. It passes, or says that the microphone still heard the orb (headphones usually fix this). If the
microphone does not hear even the first reading, it asks whether you heard it in headphones: `Yes, in headphones`
passes the pair, and `No` means the speaker was too quiet to tell (turn it up and run it again). The result is kept
for that microphone and speaker pair. Without a pass, a call still works but listens only between replies: what you say while the orb speaks is not
heard, and the call says so when it starts. Run the test again after changing what is plugged in or how loud it is,
including turning a voice up with the volume slider. The test reads with the current voice at its current volume, so run
it with your loudest one.

**Who it answers.** Anyone in the room can give the agent prompts during a call unless `answer only to my voice` is
on. The first call asks: `Only my voice` or `Anyone`. Your voice has to be enrolled first: the first call's question
takes you through five phrases. `wake.voice_auth` (see [Wake word](#wake-word)) turns it on as well, and then the box
cannot be unticked. "Stop", "cancel" and "end call" work from any voice either way.

**Voiceprints.** Under `Calls` in the settings, `Enroll on <microphone>` reads the five phrases, outside a call, for
the microphone in use; `orb voice enroll` does the same. Each microphone has one voiceprint, and enrolling again
replaces it. A voiceprint works best on the microphone it was made on, but a voice that matches any of them is accepted
on every microphone. The list shows each with when it was made and a `Delete` button. The last one cannot be deleted
while the orb answers only to your voice. A call on a microphone with no voiceprint of its own still starts, and the
window says so. Voiceprints stay on this computer. With server capture there is one, listed as `server capture`.

## Where your things live

Everything works with no setup: the default folders below are found automatically. The `*_dirs` settings are
optional extra folders you name in your config, for example a synced folder shared between machines.

`~` is your home folder (`%USERPROFILE%` on Windows). `<repo id>` is the repo's folder name plus a short hash;
`orb panels list` prints this repo's folder on its first line.

| What | This repo only | Every repo | Extra folders you name | Built in |
|---|---|---|---|---|
| Saved panels | `~/.config/orb/repos/<repo id>/panels/<name>/` | `~/.config/orb/panels/<name>/` | `panel_dirs` | `transcript`, `releases`, `settings` |
| Widgets | `~/.config/orb/repos/<repo id>/widgets/<name>/` | `~/.config/orb/widgets/<name>/` | `widget_dirs` | `agents` |
| Feeds | `~/.config/orb/repos/<repo id>/feeds/<name>/` | `~/.config/orb/feeds/<name>/` | — | — |
| Actions | `~/.config/orb/repos/<repo id>/actions/<name>/` | `~/.config/orb/actions/<name>/` | — | — |
| Skins | — | `~/.config/orb/skins/<name>/` | `skin_dirs` | `pulse` |
| Themes | — | `~/.config/orb/themes/<name>/` | `theme_dirs` | `default` |
| Speech engines | — | `~/.config/voice-engines/<kind>/<name>/`, shared with other tools | — | `moonshine`, `kokoro`, `silero`, `resemblyzer` |
| Settings | `~/.config/orb/repos/<repo id>/config.json` | `~/.config/orb/config.json` | — | the defaults in [Config](#config) |
| Voice volumes | — | `~/.config/orb/volumes.json` | — | — |
| Voiceprints, one for each microphone | — | `~/.config/orb/voiceprint/<engine>.json`, readable by you only | — | — |
| Calls: whether to answer only your voice, and which mic and speaker pairs passed the echo test | — | `~/.config/orb/call.json` | — | — |

When the same name exists in more than one place, the first found wins:

- **Panels:** this repo's folder, then your extra folders, then every repo's.
- **Widgets:** a widget's name is unique, so nothing is replaced. The built-in widgets' names are reserved, and of
  two widgets of one name the first found is kept: the built-in one, then this repo's folder, then your extra
  folders, then every repo's. The others are left out, and `orb widgets list` and `orb doctor` name each one and the
  folder to rename.
- **Feeds and actions:** this repo's folder, then every repo's.
- **Skins and themes:** your extra folders, then every repo's, then the built-in ones.
- **Speech engines:** yours, then the built-in ones.

Panels, widgets, skins, themes and engines come only from your own folders. A repo's own `.orb/panels/` or
`.orb/widgets/` is never loaded, and a repo can neither name nor provide an engine, so cloning a repo cannot put a
page beside yours or change what runs on your machine. `orb panels list` and `orb widgets list` say so when a repo
ships pages anyway.

What the orb keeps for itself, also under `~/.config/orb/`:

| Path | What |
|---|---|
| `state/<repo id>/` | runtime state (ports, tokens, the channel secret) and the logs; never in the repo |
| `browser-profile/` | the browser profile the orb window opens in |
| `sessions/` | which project folder each agent session belongs to |

Speech models download to `~/.cache/voice-engines/<kind>/<name>/`; Moonshine's go to the Hugging Face cache.

## Config

Four layers, weakest first; each overlays the one before it per key. `config.example.json` shows the common settings at
their defaults.

| # | File | Whose |
|---|---|---|
| 1 | built-in defaults | the plugin |
| 2 | `~/.config/orb/config.json` (Windows: `%USERPROFILE%\.config\orb\config.json`) | you, every repo |
| 3 | `<repo>/.orb/config.json`, optional | the repo's team; keys and `speak` only |
| 4 | `~/.config/orb/repos/<repo id>/config.json` | you, this repo only |

**Never put credentials in any of them.** Startup refuses a key that looks like one; credentials come from the
environment.

A repo's own file (layer 3) may set only `ptt_key`, `mute_key`, `skin_key`, `panels_key`, `call_key` and `speak`. Everything
else (engines and their settings, the skin, the theme, the wake word, widgets, folders) is yours
alone, so cloning a repo cannot change what runs on your machine, where requests go or what shows over the orb. A
repo file that sets one is read without it, and the orb says which key it ignored. A repo file that is not valid
JSON, gives an allowed key the wrong type, or holds a credential-named key stops the orb from opening until it is
fixed.

What you change in the orb window (the speed slider, the skin and its options, the voice toggle) goes to layer 4, so
a choice made in one repo stays there.

| Key | Default |
|---|---|
| `ptt_key` | `Space` (a `KeyboardEvent.code`) |
| `skin` | `pulse` |
| `skin_options` | `{}` — `{<skin>: {<option>: <value>}}` |
| `skin_sizes` | `{}` — `{<skin>: <scale, 0.5 to 2>}`, set from the size slider |
| `skin_key` | `KeyB` — cycles through the installed skins; the `skin` menu in settings picks one |
| `theme` | `default` — styles the controls and every panel; the `theme` menu in settings picks one |
| `label_place` | `top` — where the attached session's name sits while more than one session of the repo is live: `top`, `under-orb`, `top-left`, `bottom-left` or `bottom-right`; the `session name` menu in settings picks one |
| `tab_order` | `[]` — the order of the panel tabs, as panel names; dragging a tab saves it for this repo, and a panel not in it joins at the end |
| `speak` | `true` |
| `mute_key` | `KeyM` |
| `panels_key` | `KeyP` — hides the open panels, and brings them back as they were |
| `stt` | `{"engine": "moonshine", "moonshine": {}}` |
| `tts` | `{"engine": "kokoro", "speed": 1.18, "stream": false, "kokoro": {"voice": "default", "lang": "en-gb"}}` — `speed` is one number or per agent, `{"claude": 1.1, "copilot": 1.3}`; `stream` is `true` or `false`, see [Streaming speech](#streaming-speech) |
| `wake` | absent (push-to-talk only); see [Wake word](#wake-word) |
| `call` | `{"on": false, "idle_s": 300}` — see [Call mode](#call-mode); only your own files may set it |
| `call_key` | absent (no key); a `KeyboardEvent.code` that starts or ends a call |
| `capture` | absent (the browser records the microphone); `{"engine": "livekit"}` turns it on; see [Server capture](#server-capture) |
| `panel_dirs` | `[]` — extra folders for saved panels, absolute or `~/…`; only your own two files may set it |
| `theme_dirs` | `[]` — extra folders for themes, absolute or `~/…`, searched first; only your own two files may set it |
| `skin_dirs` | `[]` — extra folders for skins, absolute or `~/…`, searched first; only your own two files may set it |
| `widget_dirs` | `[]` — extra folders for widgets, absolute or `~/…`; only your own two files may set it |
| `commands` | `["compact", "context"]` — the built-in Claude Code commands `orb command` and `orb.command` may run, without the slash; replaces rather than adds; only your own files may set it |
| `render` | `{"max_dpr": 1.5, "max_megapixels": 1.5, "fps": 30, "idle_fps": 10}` — the orb canvas's budget: drawn at no more than `max_dpr` device pixels per CSS pixel and `max_megapixels` million pixels in all, at `fps` while listening, speaking or thinking in the focused window, and at `idle_fps` (never above `fps`) otherwise and in every window while a streamed reply renders; a hidden window does not paint. Raise them on a machine with GPU to spare |
| `widgets` | `{}` — per widget, `{"on": true, "x": 0.02, "y": 0.04, "width": 180, "height": 44}`: whether it shows and where, with `pane_width` and `pane_height` (the orb pane's size when it was placed, written by the orb) so the widget's size scales with the pane afterwards; merges per widget; only your own files may set it |

The four `*_dirs` lists add up across your files: a folder one file lists stays searched when another lists more.

An engine's settings sit in a block under its own name inside `stt` or `tts`, so a layer that says only
`"tts": {"engine": "voxtral"}` gets the `voxtral` block from the layers beneath it and nothing from `kokoro`'s.
The old flat shape (`tts.voice`, `tts.lang`) is still read, as the `kokoro` block, with a warning naming the file.

## Panels

A panel is any HTML page the agent writes. Ask the agent to show something ("show me a chart of…") and it writes one
and shows it; several panels become tabs. The skill (`skills/orb/SKILL.md`) tells the agent all of this.

Tabs narrow as more panels open, down to a minimum width. Past that, a "⌄ N more" button at the end of the tab bar
lists every open tab, with a box to filter them by title. The mouse wheel scrolls the tab bar, and the panel shown is
always scrolled into view. Drag a tab to move it; the order is kept for this repo in your own config (`tab_order`),
and a panel not in that order joins at the end.

<p align="center">
  <img src="docs/images/window.webp" width="960" alt="The orb window: the pulse orb on the left with a clock widget in its corner, and a panel on the right charting a week of build times, with an explain button">
</p>

A panel runs sandboxed: it gets the theme's stylesheet and these functions, and nothing else of the orb or the
session.

| Function | What |
|---|---|
| `orb.send(text, {speak})` | sends a request into the session from a click in the page, and resolves with the reply; one request per page waits while the agent is busy |
| `orb.speak(text)` | reads text aloud, with no agent turn |
| `orb.stop()` | stops the speech, or the turn in flight; in a call, only the speech |
| `orb.popout(file, data, {width})` | from a click, shows one of the page's own HTML files in a modal over the orb ([Pop-out modal](#pop-out-modal)) |
| `orb.action(name, args)` | runs one of your actions (below) and resolves with its answer |
| `orb.command(name)` | from a click, runs a built-in command your `commands` list allows ([Built-in commands](#built-in-commands)) and resolves once it ran |
| `orb.state`, `orb.on("state", fn)` | what the orb is doing: `idle`, `listening`, `transcribing`, `thinking`, `speaking` |
| `orb.data`, `orb.on("data", fn)` | the latest output of the panel's feed (below) |

### Panels that ask you to choose

Click an option to pick it and click again to change or clear it; `Send` submits every pick in one request and locks them
until the panel reloads, which the agent's update does, or gives them back if the send is refused. Picks last through a
reload of the panel. A reload of the whole orb window, or closing the panel, drops them.

A page only marks up what it asks:

| Attribute | On | What |
|---|---|---|
| `data-orb-question="Which database?"` | the box around a question | names the question in the request; unique in the panel |
| `data-orb-many` | the same box | lets several options be picked |
| `data-orb-option="Postgres"` | a button in the box | an option, named so in the request |
| `data-orb-send` | one button | sends every pick |
| `data-orb-decided` | a question's box | marks it decided and hides its options; `="against"` marks a choice against the recommendation |

A panel saved earlier with its own code for this keeps running that code until the agent next changes the panel.

### Pop-out modal

A panel or widget that needs more room than it has calls `orb.popout("detail.html", data)` from a click or key press.
The orb shows that file, from the page's own folder or one folder down, in a modal inside the orb window: sandboxed as
the page is, with the same theme and `orb.*` functions, and with `data` as its `orb.data` (the feed's output does not
reach it). A request sent from the modal is marked as the opening page's, and its actions are that page's. What needs a
click needs one inside the modal's page; the click that opened it does not count.

There is one modal, which blocks the rest of the orb; a later call from its own page replaces what it shows. Its `×` button, a click
on the dimmed backdrop and `Escape` close it, but while the orb is speaking the first `Escape` only ends the speech; a
press while you are typing in a field, or one the page calls `preventDefault()` on, does neither. It closes with the panel
or widget that opened it, and when the orb page reloads (a new theme or skin) or `orb stop` ends the orb. The call is
rejected without a click and for a file that is not the page's own or is not there.

`width` is the width in pixels of the modal's page, kept within 240–1200 and then within the orb window. Its height
follows the page's content as that changes, up to four fifths of the orb window; what does not fit scrolls. Drag its
bottom-right corner to resize it yourself: it then keeps that size until it is closed, and nothing is remembered.

**Saved panels** are folders with an `index.html` and a `panel.json` (`title`, `description`, and optionally
`allow`), in any of the panel folders in [Where your things live](#where-your-things-live). A saved panel reloads itself
when its files change.

A panel or widget loads, fetches and posts forms only to its own files, cdnjs, jsDelivr, unpkg and Google Fonts. One
that needs another origin lists it in its `panel.json` or `widget.json` as `"allow": ["https://api.example.com"]`
(https origins only, no paths); a one-off panel has no manifest, so it keeps the default.

**The menu's `Panels…` list** shows every panel you can open, sorted by title: the built-in `transcript`, `releases` and
`settings`, and every saved panel. Each row shows where it comes from (built in, yours for this repo, a custom folder
from `panel_dirs`, or global) and its folder on hover, and `open folder` shows it in your file manager. Click a row to
show the panel, or to close it if it is open. A panel with the same name as one earlier in the search order is listed
struck through: showing that name opens the earlier one.

**The `settings` panel** (the menu's `Settings` row) is for what you set once, not what you pick quickly. Under
`Look and speech` ([The menu](#the-menu)) it has collapsible sections for the folders the orb searches: panel, skin, theme and widget folders.
Each section starts closed with a summary on its header (`2 extra · 1 missing`), except one with a missing folder, which
starts open; the sections you leave open are remembered, and `open all` or `close all` does every one. A section lists
your extra folders first and adds or removes one in your file for this repo
(`~/.config/orb/repos/<repo id>/config.json`), then the two folders always searched. Type or paste the full path, or
press `Browse…` to choose it in the system's folder dialog (a web page cannot learn the path from a folder picker, so the
orb's server opens the dialog on your machine and hands the path back); nothing is added until you press `Add`. `remove`
keeps the row for an `Undo`. A folder set in another of your config files is shown but can only be removed there. Only
the orb's own window can change these folders, since they decide which code the orb loads: a panel's page holds no token
for it.

### Feeds and actions

A panel or widget carries no code that fetches data or changes anything; the only code the orb runs is yours, from
your own folders ([Where your things live](#where-your-things-live)).

**A feed keeps a page current.** It is a folder named after the panel or widget, holding a `feed.json` and whatever
it runs:

```json
{"command": ["python3", "gen.py"], "every": 300}
```

`command` is a list of words run in that folder without a shell; `every` is seconds, at least 30. While the page is
open the orb runs the command on that interval and hands the JSON it writes to `data.json` (or the file an optional
`"output"` names) to the page as `orb.data`. A non-zero exit reports its last stderr line on the page; a run still
going after 120 seconds is stopped.

**An action changes something.** A page that stars a story or signs in again calls `orb.action(name, args)`. Your
`actions.json`, in an actions folder named after the page, maps each name to a command:

```json
{"star": {"command": ["python3", "star.py"], "click": true, "seconds": 20}}
```

The orb runs the command in that folder with `args` as JSON on stdin and hands back what it prints as JSON; a
non-zero exit rejects with its last stderr line. `seconds` (20 unless set, 120 at most) is how long it may run. An
action needs a click unless it says `"click": false`, and the orb checks the click itself rather than taking the
page's word.

**Environment.** Every feed and action runs with `ORB_REPO`, `ORB_AGENT` (`claude` or `copilot`) and, while the orb
knows it, `ORB_SESSION`, so a feed about the attached session reads that instead of guessing. Such a feed writes its
JSON to the path in `ORB_OUTPUT` rather than `data.json`, so each orb on a repo gets its own reading; a feed whose
answer is the same for every orb keeps writing `data.json`, which they share.

## Widgets

A widget is a small page of your own floating over the orb, beside the microphone: a meter, a clock, a count. It is a
folder with an `index.html` and a `widget.json`:

```json
{"version": "1", "description": "what it shows and the orb.data it expects",
 "size": {"width": 160, "height": 48}, "corner": "top-right"}
```

`size` and `corner` (`top-left`, `top-right`, `bottom-left`, `bottom-right`) are optional: 160 by 48 pixels in the
top-left corner unless set. Widgets live in the widget folders in [Where your things live](#where-your-things-live).

An installed widget is off until you tick it on under `widgets` in the menu (or `orb widget on <name>`). Then it
appears at its corner, drags by its top edge, resizes by its bottom, left and right edges (one dimension) or its bottom-right grip (both), and the orb remembers where you put it
for this repo. It hides with the orb when a panel takes the whole window. No widget can cover the menu button: one
moved or resized toward that corner stops short of it.

**Arrange widgets**, in the menu while a widget is shown, covers each one: drag anywhere on it to move it, any edge or
its bottom-right corner to resize it, and `×` to hide it. The menu button reads `Done` meanwhile; clicking it, or
`Escape`, ends it.

A widget's page gets what a panel's gets: the theme, `orb.send`, `orb.speak`, `orb.action`, `orb.command`, `orb.popout`,
`orb.state` and `orb.data`. Its data comes from your own feed under the same name a panel's would
([Feeds and actions](#feeds-and-actions)), so one feed serves a name as a widget and as a panel. A widget brings only
a page; the orb runs no code from its folder.

The orb ships one widget of its own, `agents`: how many agents the attached session is running in the background,
with each one's description and how long it has run on hover. Its data comes from the orb, not from a feed, and it is
off until you tick it on like any other.

## Skins

A skin draws the orb. Drop a skin folder in one of the skin folders in
[Where your things live](#where-your-things-live); it appears in the `skin` menu in settings, and `skin_key` cycles through
every installed skin. The choice is saved for this repo. `pulse` is the default. How to write one:
`skins/README.md`.

<p align="center">
  <img src="docs/images/skins.webp" width="960" alt="Six orb skins on a dark stage: pulse's concentric rings; three glowing orbs, one in a nebula, one inside a ring of HUD ticks, one among stars; and a metallic biomechanical helmet with glowing eyes, shown in orange and in cyan">
</p>

`pulse`, top left, is the one that ships. The other five are custom skins written against the same contract, to show
what a skin can be: three orbs drawn with three.js and bloom, and a helmet made from a reference image laid over a 3D
relief, whose eyes, vents and halo follow the orb's state and the voice, shown in two of its colours. A skin is
yours to draw however you like.

<p align="center">
  <img src="docs/images/states.webp" width="960" alt="Three orb skins side by side, each going from idle to listening, thinking and speaking: pulse's rings, a glowing orb in a nebula, and a metallic helmet whose eyes and halo light up as it talks">
</p>

## Themes

A skin draws the orb; a theme styles everything around it. A theme is a folder in one of the theme folders in
[Where your things live](#where-your-things-live):

```
theme.json   {"name", "version", "description", "tokens": {"accent": "#00e5ff", ...}, "skin": "<name>",
              "tts": {"engine": "<engine>", "<engine>": {"voice": "<voice id>"}}}
orb.css      optional: the orb's controls (the menu and its button, mic, stop button, caption, panel tabs)
panels.css   optional: every panel
```

Fonts and images beside them are served too; name them with relative `url()`s, such as `url("fonts/hud.woff2")`.

**Tokens.** Every color and font on both pages is an `--orb-*` token: `stage` (behind the orb), `bg` (panels),
`surface`, `fg`, `dim`, `accent`, `line`, `edge`, `ok`, `warn`, `err`, `font`, `display` (headings; the body font
unless set), `mono`. A theme's tokens are written after the defaults and its sheets after them, so a theme with only
tokens recolors everything; a panel's own styles still come last and win. A selector that names something the orb no
longer has styles nothing.

**Switching.** The `theme` menu in settings switches it for this repo. When the theme names a skin that is installed, the
skin switches with it, once: picking another skin afterwards keeps the theme. A theme's `tts` works the same way: the
engine and voice it names switch with it when that engine is installed and loads, and are saved for this repo; a voice
picked afterwards stays. When they cannot be used, the current voice keeps speaking and the orb says why, and
`orb doctor` flags a theme naming an engine that is not installed. `default` is the original look, names `pulse` and
speaks in the built-in `kokoro`, with whichever voice was last picked for it.

**What an `orb.css` can name:** `#typed` (the box to type in); `#menu-button` and `#bar-state` (its state dot);
`.bar` (the menu) with `.bar-title` (its heading) and `.bar-btn` (its rows); `.bar-options` (the pickers in settings);
`#panels-list`; `#link-trouble`; `#mic`, `#stop`, `#caption`, `#hint` and `#notice` under the orb; `#panels`, `#tabs`,
`#tab-strip`, `.tab` and `.tab.active`, `#tab-more` and `#tab-list` with its `.tab-row`s, and `#divider` beside it; `#tasks-list`; and `body[data-state="listening"]` and the other
states.

## Speech engines

An engine is a folder, run as its own process:

```
~/.config/voice-engines/<kind>/<name>/        yours, shared with any other tool on this machine
<agent-orb>/engines/<kind>/<name>/            built in: capture/livekit, stt/moonshine, tts/kokoro, vad/silero, voiceprint/resemblyzer
  engine.json   { "name", "version", "kind", "run": ["uv", "run", "--script", "engine.py"], "env": ["SOME_API_KEY"], "max_seconds": 20 }
  engine.py     brings its own dependencies (inline script metadata); agent-orb installs nothing for it
```

**Privacy.** agent-orb ships only the local engines above. An engine you add runs with your permissions and does
whatever it is written to do: one that wraps a cloud service sends your recorded audio (speech-to-text) or every
reply's text (voice) to that service, under its terms. Check what an engine calls before you install it; an `env`
entry naming an API key is the usual sign that it talks to one.

**Choosing one.** `stt.engine` and `tts.engine` in your config name the engines, or pick from the settings panel's `hearing`
and `speech` menus. Your folder is searched first. An engine that is missing, fails to load or dies gives way to the
built-in default and the orb says why. A repo can neither name nor provide one.

### Shared engines

The orbs on a machine share their speech-to-text and voice engines, so a second window costs about nothing, where a
large local model would otherwise be loaded again for each one. The first orb that needs an engine starts a small
engine host (`python -m orb.engine_host`) that runs the engines, and later orbs attach to it. The host listens on the
loopback interface only, and what an orb says to it is accepted only with a secret kept in a file only you can read.

- **What is shared.** Two orbs share one engine process when their engine kind, engine name, load settings and the
  values of the variables the engine's `engine.json` lists in `env` are all equal. Load settings are what the engine
  reads once when it loads, such as Moonshine's `model`; orbs that differ in one run two processes. Orbs with
  different API keys run two processes too.
- **Voice and speed travel with each call.** A voice engine holds no voice: every sentence carries the voice, the
  language and the speed from the orb that speaks it. Orbs that differ only in these, and picking another voice or
  moving the speed slider in one orb, share one process, start none and change nothing in another orb; that orb's next
  sentence is the first to carry the change.
- **When it stops.** An orb holds an engine for as long as it lives. When the last orb using an engine goes, whether it
  closed or died (`kill -9`, a crash), the engine stays for 120 s, so an orb reopened straight away, or after a Claude
  Code restart, finds it warm; then it is closed. The host exits 10 s after it has no engines and no orbs. A new orb
  starts a new host if it arrives as one leaves.
- **Requests queue.** An engine answers one request at a time, so two orbs transcribing at the same moment take turns.
  A clip is short, so the wait is short.
- **Fallback stays per orb.** An engine that fails is replaced by the built-in default for the orb that saw it fail;
  switching engines in an orb's settings moves only that orb. The built-in default answering for a failed engine is
  shared like any other.
- **`share`.** An engine whose work happens elsewhere, so that sharing only makes two orbs' sentences take turns, sets
  `"share": false` in its `engine.json`. The host still runs it, but each orb gets its own process, which closes at
  once when its orb lets go.
- **Only the speech-to-text and voice engines are shared.** The wake word, voice detection, voiceprint and capture
  engines stay one per orb.
- **One host per copy.** Claude Code installs each plugin version to its own folder, and every copy of one version
  shares a host; a new version gets a new host, and the old one leaves once its orbs do. Copilot CLI replaces its
  plugin's files in place when it updates, and a git checkout is one folder, so each of those has a host of its own,
  keyed by its folder: a Copilot copy and a Claude Code copy never share a host or an engine. After a Copilot update,
  the next orb that opens from that copy stops the old host and starts one from the new files. Updating a git checkout
  in place, or editing an engine, changes nothing for an engine already running: run `orb engines stop` and the next
  sentence loads the current code.
- **`PATH`.** An engine gets the host's environment, plus the values the attaching orb has for the variables its
  `engine.json` lists in `env`, and nothing else of the orb's. `PATH` is therefore the one the host was started with,
  not your orb's, unless the engine lists `PATH` in `env`; an engine that needs a tool found through `PATH` (an
  `ffmpeg`, say) lists it there.
- **See it.** `orb engines` lists what this copy's host runs, sorted by kind, then name, then load settings, with the
  orbs using each:

  ```
  stt moonshine {"model": "base"}  engine pid 4121  2 orbs
    claude in /work/x (orb pid 3001)
    copilot in /work/x (orb pid 3050)
  stt moonshine {"model": "tiny"}  engine pid 4188  1 orb
    claude in /work/y (orb pid 3122)
  tts kokoro {}  engine pid 4160  no orbs, closes in 81 s
  ```

  `engine pid` is the engine's own process. An engine with no orbs and no countdown, which `orb doctor` reports, ends
  `no orbs, leaked`. With no host it prints `no shared speech engines are running`.
- **Stop it.** `orb engines stop` closes this copy's host and every engine in it, and returns once they are gone:

  ```
  closed stt moonshine {"model": "base"}  engine pid 4121
  closed tts kokoro {}  engine pid 4160
  stopped the engine host and its engines
  ```

  Each orb's next sentence attaches to a new host.
- **Checks.** `orb doctor` checks that every engine's `engine.json` speaks protocol 2, that the host answers and that
  every engine has an orb or a countdown, and attaches to the host to load the speech engines it is configured with. With no
  host running it starts one, whose engines close after the usual 120 s and the host 10 s after that. The host's log is `~/.config/orb/state/engine-host.<id>.log`,
  where `<id>` names the copy.

An engine's, skin's or theme's folder name is lowercase letters, digits, `-` and `_` (up to 64); a folder named any
other way is neither listed nor loaded.

**Writing one.** The host or the orb starts the engine, keeps it warm, and talks JSON lines on its standard input and
output. `engine.json` needs `"protocol": 2`, an integer; an engine without it is refused, with the reason, by `orb
doctor` and by the orb that tries to start it, which uses the built-in default instead for `stt`, `tts`, `vad` and
`voiceprint` and turns the feature off with the reason for `wake` and `capture`. It may also say `"share": false` (see [Shared engines](#shared-engines)) or `"stream": true` (see [Streaming speech](#streaming-speech)). Every reply is an object, and one carrying `error` is a failure.

| Kind | Request | Reply |
|---|---|---|
| any | `{"op": "load", "settings": {…}}`, once, first | `{"ok": true, "pid": <the engine's own process id>}`; a reply without an integer `pid` fails the load |
| `stt` | `{"op": "transcribe", "pcm": <base64 float32 16 kHz>}` | `{"text": …}` |
| `tts` | `{"op": "render", "text": …, "speed": …, "voice"?: …, "lang"?: …, "stream"?: true}` | `{"rate": …, "pcm": …}`; for an engine that declares `"stream": true`, any number of `{"rate": …, "pcm": …, "more": true}` lines first |
| `tts` with voices | `{"op": "voices"}` | `{"voices": [{"id", "label"}]}` |
| `wake`, `vad` | `{"op": "frame", "pcm": …}` | `{"score": …}` |
| `voiceprint` | `{"op": "embed", "pcm": …}` | `{"vector": […]}` |
| `capture` | `load` only, answered once the microphone is open: `{"ok": true, "pid": …, "device": …, "rate": …, "latency": <seconds of buffer>}` | then, unasked, one line per frame, `{"pcm": <base64 float32 16 kHz>, "level": <rms>}`, or a `{"notice": …}` |

- **The pid** is the engine's own process, not its launcher's: an engine run by `uv run` is a child of `uv`, and ending
  `uv` leaves the engine running.
- **`render`** takes `speed` (a number) with `voice` and `lang`, which are absent when the user has set none; an absent
  `voice` means the engine's default voice. The orb passes `voice` through as the user wrote it, so it is an id from
  your `voices` or any other value your engine documents; an engine that cannot take it answers `error`. `lang` is a
  hint for a voice that has no language of its own.
- **Streaming.** An engine that says `"stream": true` in `engine.json` is sent `"stream": true` with a `render` when the
  user has turned streaming on, and an engine that does not say it is never sent the key. It may then answer with any
  number of lines `{"rate": …, "pcm": …, "more": true}`, played in order, and then one last reply without `more`,
  which is the reply a request without `stream` gets and may carry the last audio or an empty `pcm`. `rate` is the same in
  every line of one render. An `{"error": …}` at any point ends the render; what was already played stays played. An
  engine that ignores `stream` and answers with one reply is correct. See [Streaming speech](#streaming-speech).
- **`voices`** is a catalogue and holds no choice: **its first entry is the engine's default voice**, what `render`
  uses when the request has no `voice`, and every `id` is valid as a `render` `voice`. An engine that does not answer
  `voices` simply has no voice menu. A `voice` the engine does not know is answered `{"error": "no <engine> voice named
  '<id>'"}`, in that wording. An engine holds no voice between calls.
- **Load settings** are the engine's block in the config, except `voice` and `lang` for a `tts` engine.
- **In `engine.json`**, `env` names the variables the engine needs (credentials never go in config), and an engine
  that needs a tool found through `PATH` lists `PATH` there too (see [Shared engines](#shared-engines)); `max_seconds`
  is the longest clip an STT engine accepts (a finite number, at least 5), and the orb cuts longer ones at quiet points; `frame_samples` is how many
  samples a `wake` or `vad` engine takes per frame.
- **Progress.** Before its `load` reply an engine may write lines `{"progress": "<what it is doing>"}`: one as it starts,
  before it imports anything slow, and at least every 10 s while it downloads. The orb shows the latest.
- **The exit contract.** Every engine exits within 5 seconds of its standard input closing, whatever it is doing. The
  host or the orb closes the input, waits 5 s, and kills the pid from the load reply. An engine busy in a call it
  cannot interrupt must end itself a little under that limit instead of waiting for the call. A `capture` engine streams
  until its input closes and arms its own 4 s timer when it does. A Python request/reply engine takes this block as it
  stands, right after its imports, and reads its requests with `for line in requests():` where it would read
  `sys.stdin`:

```python
# ---- exit contract: the same in every engine (engines/test_exit_contract.py) ----
import os
import queue
import sys
import threading

EXIT_BACKSTOP_S = 4.0


def requests():
    """The request lines, read on a thread of their own. When standard input closes, an idle engine stops at once;
    one busy in a call it cannot interrupt is ended by a timer, inside the 5 s the orb allows."""
    lines: queue.Queue = queue.Queue()

    def read() -> None:
        for line in sys.stdin:
            lines.put(line)
        timer = threading.Timer(EXIT_BACKSTOP_S, os._exit, args=(0,))
        timer.daemon = True
        timer.start()
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    while (line := lines.get()) is not None:
        yield line
# ---- end of the exit contract ----
```

A failed `load` is answered `{"error": …}` and the engine exits. A `stt` or `tts` call is timed from the orb's send, so
time queued behind another orb's call counts. A call not answered within 120 s fails; when the engine had it and went
silent, the engine is closed, and a call that ran out of time still waiting its turn leaves the engine running. A
streamed render has the same 120 s for the whole of it, and an engine silent for 30 s between two of its lines is closed
and the render fails, as `went quiet for 30 s after piece N`.

### Streaming speech

Without streaming, the orb renders a sentence and plays it once the whole render has returned, so the wait before the
first sound is the sentence's length times how long the engine takes per second of speech. To keep that wait short, a
reply's first sentence of more than 20 words is rendered in pieces. You may hear a slight break in the intonation at a
cut, or a pause if the engine renders slowly. With streaming, an engine
hands the orb the audio in pieces, and playback starts once a short lead of it is buffered (or once the reply is
rendered, when it is shorter), so a piece that arrives late does not leave a gap.

It is off unless both sides ask for it: the engine says `"stream": true` in its `engine.json`, and you turn on
`tts.stream` in your config or the `stream speech (start sooner)` box in settings. The box is greyed, with the reason, when
the selected engine does not stream, and the choice is kept for the engines that do. `orb doctor` says `streams` on the
`tts engine` line when both are on. Turning it off costs nothing else: the orb goes back to one render and one reply per
sentence, or per piece of a long first sentence.

An engine that renders slower than the audio it makes can stutter inside a sentence, where it used to pause between
sentences; that is what the box is for. If a streamed render fails after some of it has played, the orb ends that
sentence there instead of rendering it again with the default engine, which would repeat what you heard, says why, and
goes on to the next sentence.

## Wake word

Off unless a config layer has a `wake` section. Then the mic stays open while the orb is up (the browser's indicator
shows it), and the orb listens for the phrase while idle:

```json
"wake": { "engine": "openwakeword", "model": "hey_jarvis", "threshold": 0.5, "vad": "silero",
          "silence_s": 1.5, "prespeech_s": 4, "follow_up_s": 8,
          "voice_auth": false, "voiceprint": "resemblyzer", "voice_auth_threshold": 0.72 }
```

- `model` has no default: it names the wake model you installed, and the phrase the orb strips is read from it
  (`hey_jarvis` → "hey jarvis"). The rest default as shown.
- The wake engine is a `wake` engine folder you install (`~/.config/voice-engines/wake/<name>/`); agent-orb ships
  none. The models openWakeWord publishes (`hey_jarvis` among them) are CC BY-NC-SA 4.0, so using one is your own
  licence call. `silero` (the voice-activity detector) and `resemblyzer` (voiceprints) are built in.
- Two frames at or over `threshold` fire it. The recording keeps the second before and runs until `silence_s` of
  quiet, or gives up after `prespeech_s` with no speech. The phrase is stripped from the transcript. Frames are
  dropped in every state but idle, so the orb's own reply cannot wake it. Push-to-talk keeps working and takes
  precedence.
- For `follow_up_s` after the reply to something asked by the wake word, speech needs no wake word. A reply to the
  button, or to a turn typed in the terminal, opens no follow-up, nor does a reply with your own words queued behind it.
- `voice_auth: true` answers only a voice that matches one of your [voiceprints](#call-mode). Enroll with the orb
  open, from the settings or with `orb voice enroll`: five phrases to read while holding the button, one at a time in
  a box with a count, and it says what to do when its voice is on. `Cancel` in the box ends it with nothing saved.
  With `voice_auth` on and nothing enrolled, the wake word stays off and the orb says so; reopen the orb after
  enrolling. A voiceprint added or deleted while the wake word runs counts from the next phrase.
- A wake, voice-activity or voiceprint engine that fails, or bad settings, turn the wake word off for the session
  with the reason shown; push-to-talk is unaffected.

## Server capture

Off unless a config layer of yours has a `capture` section; a repo's file cannot set it. Then the orb's capture
engine records the microphone instead of the browser:

```json
"capture": { "engine": "livekit", "device": null, "buffer_ms": 500, "noise_suppression": true, "auto_gain": true }
```

- Turn it on when the browser loses your audio: the orb says "your mic audio is arriving with gaps". A Remote
  Desktop microphone does this in Chrome and Edge, which read it with a 100 ms buffer it overflows; the capture
  engine reads it with `buffer_ms` (500 by default) and keeps all of it. `orb doctor` opens the microphone for 3
  seconds and says how much of that time arrived as audio.
- `livekit` (built in) runs WebRTC's noise suppression and auto gain, as Chrome does; echo cancellation is not on yet.
  Its first start downloads about 30 MB. `device` is part of a microphone's name; absent, the system's default.
  On Windows it opens the microphone through WASAPI.
- The page then never opens the microphone, so Chrome asks for no permission. On a Mac the permission goes instead to
  the app the orb runs from (Terminal, iTerm2, your editor), under System Settings > Privacy & Security > Microphone.
- The microphone stays open while the orb is up. The words just before you press are kept, and the orb waits out the
  buffer after you let go, so the last word is whole.
- An engine that fails to start, or sends no audio for a couple of seconds past its buffer, hands the microphone back
  to the browser, and the orb says why. It then reopens the engine, after 5 s and backing off to every 30 s, and takes
  the microphone back once the engine sends audio again, nothing is being recorded and no call is on, saying
  `server capture is back`.

## Troubleshooting

**Start with `orb doctor`**: ask the agent to run it, or run `uv run --project <agent-orb> python -m orb doctor` yourself,
where `<agent-orb>` is the plugin's folder. It checks, without changing anything: `uv` and `node`, the browser,
your config, the skin and theme, panel actions, widgets, the Claude channel, the Copilot door, the speech
engines, the wake word when one is on, and server capture when it is on. Each failing line says what to do.
`--no-engines` skips loading the engines and opening the microphone, which is faster.

| What you see | What it means |
|---|---|
| **Not attached: start Claude Code in this repo with …** | Claude Code was started without the channel flag, or in another folder. Quit and restart it with the command shown. |
| **Not attached: Copilot is running here but the session on screen has not loaded the orb …** | Copilot is waiting for you to allow the agent-orb extension in the session it shows, or it was started without the plugin or experimental mode. Answer its prompt, or restart it with the command shown. |
| **Not attached: start Copilot in this repo with …** | No Copilot with the agent-orb plugin is running in this repo, or Copilot's experimental mode is off, so it never loaded the orb's extension. Start Copilot with the command shown. |
| **orb already open for … in …** | That repo already has an orb for that agent with its window open. Use that window, or stop it with `orb stop` to start another. |
| **no Chrome found** | Install it; the orb window needs it. |
| The mic permission prompt comes back | The orb's usual port was taken, so it started on a new one, and the browser asks again. |
| A voice or engine you picked is not used | It failed to load; the orb fell back to the built-in engine and its notice says why. `orb log` has the details. |

**Logs.** The server logs what happens: windows, states, what was heard, wake-word firings and follow-ups, requests
and replies, speech and how long it took to render, engine, voice and skin switches, and errors from the window. It
writes to `~/.config/orb/state/<repo id>/server.<agent>.log`, always on, rotating at 1 MB through 4 older files,
so it holds about 5 MB and drops the oldest. Once a minute it records how well the wake word kept up, and warns when
it was starved (fewer than four fifths of the frames the mic sent: an overloaded machine or a throttled window).
`orb log [-n N]` prints the newest lines. `server.<agent>.out` beside it holds the process's own output for the
current run.

## Uninstall

```
claude plugin uninstall agent-orb@nerdobaggins
claude plugin marketplace remove nerdobaggins
copilot plugin uninstall agent-orb@nerdobaggins
copilot plugin marketplace remove nerdobaggins
```

That removes the plugin. Your own files stay, so a reinstall picks up where you left off. To remove them too:

- `~/.config/orb/` holds your settings, panels, widgets, feeds, actions, skins, themes, voiceprints, the browser
  profile and the runtime state.
- `~/.cache/voice-engines/` holds the downloaded speech models; Moonshine's are in the Hugging Face cache.
- `~/.config/voice-engines/` holds engines you installed. Other tools may share it, so check before deleting it.

## Developing

Load the plugin from a checkout for one session instead of installing it:

```
claude --plugin-dir <path to agent-orb> --dangerously-load-development-channels plugin:agent-orb@inline
copilot --plugin-dir <path to agent-orb> --experimental
```

If you also installed it from the marketplace, disable that copy while you work from the checkout
(`claude plugin disable agent-orb@nerdobaggins`, `copilot plugin disable agent-orb@nerdobaggins`), so only one copy
is loaded.

```
uv sync --group dev
uv run playwright install chromium-headless-shell
uv run pytest
uv run pytest -m "not browser"
```

Every plugin test runs in a throwaway repo outside this one with the plugin loaded by `--plugin-dir`; the plugin is
never installed into agent-orb itself.

| Path | What |
|---|---|
| `.claude-plugin/`, `.mcp.json`, `hooks/`, `skills/` | the plugin, read unchanged by both agents |
| `orb/` | the Python package: CLI, server, config, state, the engine runner and the shared engine host, Stop hook, interrupt adapters, doctor (tests beside the code) |
| `channel/` | the Claude Code channel MCP server (Node, no dependencies) |
| `copilot/` | the routes of the Copilot extension's door (Node, no dependencies) |
| `web/` | the orb page, the push-to-talk worklet, the panel API, its choice questions (`choices.js`) and stylesheet |
| `engines/` | built-in speech engines, one folder each; `moonshine` and `kokoro` are the defaults (the `hearing` and `speech` menus in settings switch between installed engines), `fake` serves the tests |
| `skins/` | orb skins; `pulse` is the default |
| `themes/` | orb themes; `default` is the original look |

## Releasing

1. Pick the version: while the major version is 0, the minor version goes up when the release adds or changes
   behavior, the patch version when it only fixes.
2. Set it in `pyproject.toml` and `.claude-plugin/plugin.json`, run `uv lock` so `uv.lock` carries it too, move
   the changelog's Unreleased entries under `## <version> — <date>`, keep an empty `## Unreleased` above it for the
   next entry, and merge that pull request.
3. Tag the commit the merge left on `main` and publish that version's changelog section as its notes:
   ```
   git fetch origin
   git tag -a v<version> origin/main -m "agent-orb <version>"
   git push origin v<version>
   git show origin/main:CHANGELOG.md | awk '/^## <version> /{on=1; next} /^## /{on=0} on' |
     gh release create v<version> --title "agent-orb <version>" --notes-file -
   ```

## License and credits

agent-orb is MIT-licensed (`LICENSE`). The speech models are not part of this repo; each engine downloads its own on
first use, under its own license:

| Engine | Model | Through | License |
|---|---|---|---|
| `kokoro` (speech) | [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) | [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) (MIT) | Apache 2.0 |
| `moonshine` (hearing) | [Moonshine](https://github.com/moonshine-ai/moonshine), English | useful-moonshine-onnx | MIT |
| `silero` (voice activity) | [Silero VAD](https://github.com/snakers4/silero-vad) | [openWakeWord](https://github.com/dscripka/openWakeWord) (Apache 2.0) | MIT |
| `resemblyzer` (voiceprint) | [Resemblyzer](https://github.com/resemble-ai/Resemblyzer) | itself | Apache 2.0 |

The `livekit` capture engine downloads no model. It runs on the [LiveKit Python SDK](https://github.com/livekit/python-sdks)
(Apache 2.0), whose WebRTC audio processing is BSD 3-Clause, and reads the microphone through
[sounddevice](https://github.com/spatialaudio/python-sounddevice) (MIT).
