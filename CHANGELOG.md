# Changelog

Every change a user of agent-orb can notice; a pull request no user would notice has no entry. Each pull request
that has one adds it under Unreleased.

## Unreleased

### Added

- Call mode, in beta and off until you turn it on: start a call with the phone button, by saying "start a call" after
  the wake word, or with a key you set as `call_key`, and speak without holding anything. On a microphone and speaker that pass
  the echo test on the settings page, talking over a reply pauses it. Anyone in the room can give prompts unless
  `answer only to my voice` is on. Skins can draw a new `call` state; `pulse` does.
- In a call, a soft tone every 8 quiet seconds says the agent is still working, and when Claude Code stops for your
  permission, a question or a plan, a chime and a spoken notice tell you to answer on screen, with reminders while it
  seems unanswered ([#772](https://github.com/NerdoBaggins/agent-orb/issues/772)).
- A voiceprint for each microphone, listed, added and deleted under `Calls` in the settings. A voice matching any of
  them is accepted, by calls and the wake word, on every microphone. A voiceprint you already have is kept, as
  "unknown microphone".
- `render.max_megapixels` (default 1.5) sets how many pixels the orb canvas may hold. On a machine with GPU to spare, raise
  it with `render.max_dpr` to draw a full-screen orb at the display's full ratio instead of upscaling it
  ([#719](https://github.com/NerdoBaggins/agent-orb/issues/719)).
- A volume slider in the menu, next to speed, from 50% to 300%. It is remembered for each voice, in every repo, so a
  quiet voice can be turned up once
  ([#417](https://github.com/NerdoBaggins/agent-orb/issues/417)).

### Changed

- A reply that opens with a long sentence starts being spoken sooner: without speech streaming, that sentence is now
  rendered in shorter pieces ([#722](https://github.com/NerdoBaggins/agent-orb/issues/722)).

- Panels that ask you to choose share one way of doing it: you pick, change your mind, and send everything in one request.
  A panel saved with code of its own for this keeps it until the agent next changes that panel
  ([#728](https://github.com/NerdoBaggins/agent-orb/issues/728)).

### Fixed

- `orb open` opens the window again when the running server's window count changes while it looks, where it could say
  "already open" and open nothing ([#656](https://github.com/NerdoBaggins/agent-orb/issues/656)).
- On Linux, a file named like a browser in the folder you run `orb open` from no longer counts as an installed browser
  ([#277](https://github.com/NerdoBaggins/agent-orb/issues/277)).
- A reply is spoken when Claude Code compacts its conversation while working on it, where it was lost, and the transcript
  no longer shows the summary as something you typed ([#798](https://github.com/NerdoBaggins/agent-orb/issues/798)).
- The time beside "working" counts from the start of the running turn when a finished background task or another
  session started it ([#744](https://github.com/NerdoBaggins/agent-orb/issues/744)).
- The reply to a message from another Claude session is now spoken, even when the turn before it was one you asked for
  through the orb ([#741](https://github.com/NerdoBaggins/agent-orb/issues/741)).
- A panel that asks you to choose now says when each choice was processed, and keeps its explain button on items
  already decided ([#723](https://github.com/NerdoBaggins/agent-orb/issues/723)).
- A choice panel the agent writes keeps your picks locked until its update arrives, so a pick made just after Send is
  no longer lost when the panel reloads ([#726](https://github.com/NerdoBaggins/agent-orb/issues/726)).
- A new skin or theme reloads the orb, which now comes back on the panel tab that was open instead of the first one
  ([#714](https://github.com/NerdoBaggins/agent-orb/issues/714)).
- On Windows, `orb engines stop` waits for an engine that was still loading to be gone before it returns, as it
  already did on Linux and macOS ([#547](https://github.com/NerdoBaggins/agent-orb/issues/547)).

## 0.9.0 — 2026-12-11

### Upgrading

- The orb's Chrome now runs with every extension turned off, including one you installed in its profile on purpose.
  Quit the orb's Chrome once and open the orb again for this to take effect
  ([#657](https://github.com/NerdoBaggins/agent-orb/issues/657)).
- Panel tabs now sit in `#tab-strip` inside `#tabs`, which no longer scrolls itself, and a tab is 72 to 220 pixels
  wide. A theme that styled `#tabs > .tab` or relied on `#tabs` scrolling should target `#tab-strip` instead
  ([#636](https://github.com/NerdoBaggins/agent-orb/issues/636)).

### Added

- Panel tabs narrow as more open, and past a minimum width a "⌄ N more" button lists every open tab with a filter. The
  mouse wheel scrolls the tab bar and the panel shown is kept in view. Drag a tab to move it; the order is kept for
  this repo in your config (`tab_order`) ([#636](https://github.com/NerdoBaggins/agent-orb/issues/636)).
- When more than one session of the repo is running (Copilot, or Claude Code including its worktrees), the orb names
  the one it is attached to in faint text. Settings → session name places it at the top, under the orb, or in a
  corner, where it keeps clear of widgets ([#532](https://github.com/NerdoBaggins/agent-orb/issues/532),
  [#618](https://github.com/NerdoBaggins/agent-orb/issues/618)).

### Fixed

- Under Copilot, when one Copilot hosts several sessions of the repo, the orb attaches to the session Copilot is
  showing, and follows when another is brought forward; before, it stayed with whichever session loaded the orb first
  ([#529](https://github.com/NerdoBaggins/agent-orb/issues/529)).
- When a Copilot is running in the repo but no orb extension answers, the orb says Copilot is running and has not
  loaded the orb, to allow the extension or restart Copilot with the plugin, rather than to start Copilot
  ([#532](https://github.com/NerdoBaggins/agent-orb/issues/532)).
- On macOS, iCloud Passwords no longer offers AutoFill on the orb's type box: the orb's window no longer runs the
  extensions Chrome sync installed into its profile, and the box asks the browser not to autofill or correct it
  ([#657](https://github.com/NerdoBaggins/agent-orb/issues/657)).
- `orb open` on an orb whose window was just closed no longer leaves a dead window when the server was about to stop:
  it gives the reopened window the full 20 seconds to connect, and starts a new server if the old one has already
  stopped ([#649](https://github.com/NerdoBaggins/agent-orb/issues/649)). Those 20 seconds now count from when the
  server starts listening, so a slow start no longer uses them up before the first window can connect
  ([#658](https://github.com/NerdoBaggins/agent-orb/issues/658)).
- On Windows, the orb's link to its agent session, Copilot's or Claude Code's, no longer dies when its record file is
  held open while it is replaced: it tries again for about two seconds, and if that fails it lets go and binds again
  three seconds later ([#630](https://github.com/NerdoBaggins/agent-orb/issues/630)).
- A panel or widget fed by a feed that writes its output in more than one step (a shell redirect, or a script that
  truncates and then writes) no longer flashes "kept the last data; data.json is not JSON" while the orb's own run of
  that feed is going: output that run changes is read once the run ends, so a feed that writes early and keeps running
  shows its new data when it exits ([#551](https://github.com/NerdoBaggins/agent-orb/issues/551)).
- A pop-out modal follows its page's content height reliably, including a page that animates its height
  ([#446](https://github.com/NerdoBaggins/agent-orb/issues/446)).
- Speech that has already run out of time is refused before it reaches the engine, so a healthy engine is no longer
  retired, with its connections hung up, for a request that came too late
  ([#652](https://github.com/NerdoBaggins/agent-orb/issues/652)).
- In a streamed reply, after a speech engine is replaced, its replacement's start-up no longer counts against the
  30-second silence limit, so an engine slower to load than that speaks instead of being abandoned in turn
  ([#561](https://github.com/NerdoBaggins/agent-orb/issues/561)).
- Two overlapping starts of a stopped engine launch it once, instead of leaving a stray engine process running
  ([#673](https://github.com/NerdoBaggins/agent-orb/issues/673)).
- An orb that connects to an engine host just as the host shuts down for being idle starts a new host instead of
  failing (seen on Windows as `WinError 10054`); a host that answers with something unreadable is reported as that,
  not as one that kept shutting down ([#646](https://github.com/NerdoBaggins/agent-orb/issues/646),
  [#669](https://github.com/NerdoBaggins/agent-orb/issues/669)).
- On Linux and macOS, `orb engines stop` waits for an engine that was still loading, so it is gone when the command
  returns ([#538](https://github.com/NerdoBaggins/agent-orb/issues/538)).

### Thanks

- [ceeeeb-hao](https://github.com/ceeeeb-hao), for tracing the parallel test hang to Playwright
  ([microsoft/playwright-python#3399](https://github.com/microsoft/playwright-python/issues/3399)); the fix shipped in
  0.7.0 ([#166](https://github.com/NerdoBaggins/agent-orb/issues/166)).

## 0.8.0 — 2026-12-11

### Upgrading

- A panel or widget now loads, fetches and posts forms only to its own files, cdnjs, jsDelivr, unpkg and Google
  Fonts. A saved panel or widget that reaches another origin lists it in an `"allow"` list in its `panel.json` or
  `widget.json`, as `https://host` or `https://host:port`: plain `http://` (a local service included), paths and `*`
  are refused, so a page that needs one of those can no longer reach it. A one-off panel has no manifest and cannot
  add origins. An edited `allow` takes effect in a widget at once, and in a panel when it is shown again
  ([#506](https://github.com/NerdoBaggins/agent-orb/issues/506)).
- A file in a panel or widget folder that is a link to somewhere outside that folder is no longer served; copy it in
  instead. A link to a file inside the folder still works, and so does a page whose own `index.html` links to a build
  output elsewhere.
- Skin and theme files are served under a path of their own. A skin reaches its own files through relative imports or
  `env.url("<file>")`, and a theme's CSS through relative `url()`s. Any absolute `/skin/…` or `/theme/…` URL, in an
  import, a fetch, an image or a `url()`, no longer loads, and a skin whose files fail to load is replaced by the
  built-in orb.

### Changed

- The built-in engines that install packages run from pinned lock files (`uv run --locked`). Kokoro checks each model
  file against its published SHA-256 as it downloads and keeps only a match; files already in its cache are not checked
  again
  ([#507](https://github.com/NerdoBaggins/agent-orb/issues/507)).
- An unknown action's error tells the panel or widget only that the action is missing; where its `actions.json` would
  live goes to the orb's log.
- The channel declares no npm packages; it uses Node's own modules only.
- Every pull request runs the full test suite on Linux, macOS and Windows in CI
  ([#341](https://github.com/NerdoBaggins/agent-orb/issues/341)).
- The test suite runs at most four browser tests at once, whatever `-n` it is given
  ([#485](https://github.com/NerdoBaggins/agent-orb/issues/485)).

### Fixed

- The resemblyzer voiceprint engine loads again on a fresh install
  ([#505](https://github.com/NerdoBaggins/agent-orb/issues/505)).
- On Linux and macOS, a process that has exited but not yet been reaped no longer counts as running: stopping the
  engine host stops waiting for such an engine, and a server, channel or engine host left that way is treated as gone
  ([#496](https://github.com/NerdoBaggins/agent-orb/issues/496)).

## 0.7.0 — 2026-12-09

### Upgrading

- The bar is now a menu. A custom theme's `orb.css` that styled the corner pill styles a different thing: `.bar` is
  now the menu that opens below the button, with `.bar-title` as its heading and `.bar-btn` as its rows, and
  `.bar-options` now styles the pickers in the settings panel. The button itself is the new `#menu-button`, which holds
  `#bar-state`, the state dot. Move pill styling from `.bar` to `#menu-button`, and check that your `.bar` rules suit a
  list of rows. Size, theme, skin, the speech engines, the voice and streaming speech are in the settings panel now,
  not the bar
  ([#399](https://github.com/NerdoBaggins/agent-orb/issues/399)).
- No widget can cover the menu button any more: a widget moved or resized toward the top-right corner stops short of
  it, so check the layout of one you had placed there ([#399](https://github.com/NerdoBaggins/agent-orb/issues/399)).
- `agents` is now a built-in widget name, and built-in widget names are reserved. A widget of yours called `agents` is
  left out, and `orb widgets list` and `orb doctor` name its folder; rename the folder to keep it. Two widgets of one
  name are no longer resolved by replacing one with the other: the built-in is kept, then this repo's, then your
  `widget_dirs`, then every repo's ([#390](https://github.com/NerdoBaggins/agent-orb/issues/390)).
- A custom engine must speak protocol 2, and one that does not is refused, as described under Changed: add
  `"protocol": 2` to its `engine.json`, report its `pid` in the `load` reply, take `voice` and `lang` with each
  `render`, list the default voice first in `voices`, and drop `current` and the `voice` op. It must also exit within
  5 s of its standard input closing, even in the middle of a call.
- A custom speech-to-text or voice engine now runs in a host the orbs share, and gets the host's environment plus only
  the variables its `engine.json` lists in `env`. List every variable it reads there, `PATH` too if it runs a tool
  found through `PATH`. An engine that cannot be shared between orbs says `"share": false`
  ([#203](https://github.com/NerdoBaggins/agent-orb/issues/203)).
- A custom engine's `max_seconds` must be a finite number of at least 5; anything else is refused when it loads
  ([#315](https://github.com/NerdoBaggins/agent-orb/issues/315)).
- A skin is drawn at no more than 1.5 device pixels per CSS pixel and at 30 or 10 frames a second, as described under
  Changed; raise these with the `render` settings. A skin that sizes its canvas by `devicePixelRatio` should size it by
  the frame's new `dpr` instead, or it draws off-centre and blinks on a Retina screen
  ([#333](https://github.com/NerdoBaggins/agent-orb/issues/333), [#367](https://github.com/NerdoBaggins/agent-orb/issues/367)).
- Config that held NaN, infinity or an integer too large for a float in a wake setting, a feed's `every` or
  `tts.speed` is now refused with an error naming the setting; the wake word stays off with the reason. Replace the
  value with a finite number ([#299](https://github.com/NerdoBaggins/agent-orb/issues/299),
  [#316](https://github.com/NerdoBaggins/agent-orb/issues/316)).
- A panel or widget that called `orb.speak` from a speaker button is now heard while the orb is muted. Mute silences
  replies only ([#401](https://github.com/NerdoBaggins/agent-orb/issues/401)).

### Added

- `orb doctor` checks that the installed Claude Code still words a notice about an agent waiting on its own
  background work the way the agents list reads it, and warns naming the wording it lost; without that wording the
  list drops such agents ([#408](https://github.com/NerdoBaggins/agent-orb/issues/408)).
- `orb.popout(file, data)`: a panel or widget shows one of its own pages in a modal inside the orb window, from a click
  or key press, with the same theme and `orb.*` functions and the data it passes as `orb.data`. It is as high as its
  content, up to four fifths of the window, and you can drag its corner to resize it until it is closed. Its `×` button, a click
  outside it and `Escape` (which ends any speech first, unless you are typing or the page uses the key) close it.
  ([#371](https://github.com/NerdoBaggins/agent-orb/issues/371), [#403](https://github.com/NerdoBaggins/agent-orb/issues/403)).
- A widget's bottom edge resizes its height alone, and its left and right edges resize its width alone; the top edge
  still moves it and the bottom-right grip still resizes both ([#370](https://github.com/NerdoBaggins/agent-orb/issues/370)).
- A built-in `agents` widget: how many agents the attached session is running in the background, with each one's
  description and how long it has run on hover. Tick it on under `widgets` in the menu.
  Widget names are unique: the built-in names are reserved, and of two widgets of one name the built-in, then this
  repo's, then your `widget_dirs`, then every repo's is kept. Each one left out is reported by `orb widgets list`
  and `orb doctor` with the folder to rename ([#390](https://github.com/NerdoBaggins/agent-orb/issues/390)).
- Streaming speech, off until you turn it on. An engine that says `"stream": true` in its `engine.json` can send a
  sentence's audio in pieces, and with `tts.stream` set (the `stream speech (start sooner)` box in settings) the orb starts
  playing once a short lead of audio is buffered instead of waiting for the whole sentence, so speech starts sooner
  and a late piece does not leave a gap.
  The box is greyed, with the reason, when the selected engine does not stream. A render that fails midway ends its
  sentence and speech goes on with the next. Engine protocol stays 2: `stream` is optional in the manifest and in the
  `render` request, and an engine that ignores it is still correct. `orb doctor` says `streams` on the `tts engine` line
  when both are on ([#322](https://github.com/NerdoBaggins/agent-orb/issues/322)).
- `orb open` returns once the window is open, without waiting for the speech engines. The window works in text and says
  what each engine is doing while it loads, speech turns on when they finish, and an engine that fails to load
  leaves the window open with the reason. A load is timed by silence, 30 s between the lines an engine writes, so a
  first-run download that keeps reporting is no longer cut off after 5 minutes
  ([#203](https://github.com/NerdoBaggins/agent-orb/issues/203)).
- The orbs on a machine now share one set of speech-to-text and voice engines, where each used to start its own (two
  orbs with a large speech-to-text model held two copies of it in memory). Orbs share an engine when its name, load
  settings and declared environment variables match; voice, language and speed travel with each sentence, so changing
  them in one orb touches no other. An engine stays up while any orb uses it and closes 120 s after the last one
  goes, whether that orb closed or died, and the engine host exits 10 s after its last engine. `orb engines` lists
  what is running and which orbs use it, `orb engines stop` closes the host and every engine, `orb doctor` checks the
  host and every engine's protocol, and an engine's `engine.json` can say `"share": false` to get one process per orb
  ([#203](https://github.com/NerdoBaggins/agent-orb/issues/203)).
- Server capture: with `"capture": {"engine": "livekit"}` in your config, the built-in `livekit` engine records the
  microphone instead of the browser, with a 500 ms buffer and WebRTC noise suppression, so a Remote Desktop microphone loses no
  audio. `orb doctor` checks how much of the microphone's audio arrives
  ([#196](https://github.com/NerdoBaggins/agent-orb/issues/196)).
- `orb command <name> [argument]`, and `orb.command(name)` for panels and widgets, run a built-in Claude Code
  command such as `/compact keep the open questions` in the attached session; a page's command takes no argument.
  The orb types it into the session's terminal once its turn ends and checks the transcript that it ran. Only the
  commands in your new `commands` config list run, `compact` and `context` unless you add more
  ([#181](https://github.com/NerdoBaggins/agent-orb/issues/181)).
- `orb command compact` and `orb.command("compact")` run under Copilot CLI too, so a widget's compact button
  compacts a Copilot session: the plugin's extension compacts the session once the turn in progress ends
  ([#221](https://github.com/NerdoBaggins/agent-orb/issues/221), [#225](https://github.com/NerdoBaggins/agent-orb/issues/225)).

### Changed

- Skins get the voice level scaled against its recent peak, less a noise floor, so a quiet engine or a low mic gain
  moves every skin nearly as fully as a loud one, and background noise stays still ([#416](https://github.com/NerdoBaggins/agent-orb/issues/416)).
- The orb skill tells agents that panels cannot use the clipboard, so a panel an agent writes no longer has a copy
  button that copies nothing; the agent copies the text on the host and says it is on your clipboard
  ([#228](https://github.com/NerdoBaggins/agent-orb/issues/228)).
- Mute silences replies only: a speaker button you click, in the transcript or a panel's `orb.speak`, reads its text
  while the orb is muted ([#401](https://github.com/NerdoBaggins/agent-orb/issues/401)).
- The bar that opened on hover is replaced by one small button in the same corner. Hover does nothing; a click opens a
  menu below it with the running tasks, panels, release notes, settings, transcript, type, widgets, mute and speed, and
  the button again, a click outside or `Escape` closes it. The button shows the orb's state, with badges for unread
  replies and mute. Size, theme, skin and its options, the speech engines, the voice and streaming speech moved to the
  settings panel, and link trouble shows as a notice over the orb. The count of background tasks is no longer shown
  while the menu is closed. A theme's `.bar` now styles the menu
  ([#399](https://github.com/NerdoBaggins/agent-orb/issues/399)).
- No widget can cover the menu button, and `Arrange widgets` in the menu covers each widget so a drag anywhere on it
  moves it, any edge resizes it and `×` hides it ([#399](https://github.com/NerdoBaggins/agent-orb/issues/399)).
- Under Copilot, a request from the orb now starts with a short `[orb]` mark instead of a 190-character instruction, and
  the rule that the last message is read aloud reaches the agent once, as part of its system message, so the
  conversation shows the user's own words ([#383](https://github.com/NerdoBaggins/agent-orb/issues/383)).
- Engines now speak protocol 2, with no way back: `engine.json` needs `"protocol": 2`, an engine's `load` reply carries
  its own `pid`, `render` takes `voice` and `lang` with each call, and `voices` lists the default voice first and no
  longer has `current` or a `voice` op. An engine without `"protocol": 2` is refused with a message naming its file; the
  orb uses the built-in default instead (a refused wake or capture engine turns that feature off) and `orb doctor` names
  it. Kokoro's voice setting is now `"default"`, the
  first entry in its voice list, so the voice menu marks it.
- Every engine now exits within 5 s of its standard input closing, even in the middle of a call, and whatever started it kills one
  that does not, by the `pid` it reported.
- A leftover `engines` key in your config is now ignored with the usual unknown-key warning.
- The orb canvas no longer draws at full Retina resolution on every animation frame, which took most of the GPU from
  a GPU-bound speech engine and made its speech stutter. It draws at most 1.5 device pixels per CSS pixel and about
  1.5 megapixels, at 30 fps while listening, speaking or thinking in the focused window and 10 fps otherwise, at
  10 fps in every window while a streamed reply renders, and not at all in a hidden window. The new `render` settings
  raise these; `idle_fps` never goes above `fps`. A stopped reply now logs its render time and render factor, as a
  finished one does. ([#333](https://github.com/NerdoBaggins/agent-orb/issues/333))

### Fixed

- The default skin, pulse, moves with your voice while the orb is listening; it used to react only to its own
  speech.
- A `<channel` or `</channel` tag in text a panel or widget sends reaches the agent escaped as `&lt;channel`, so it
  cannot open or close the orb's own wrapper. A request you type that quotes `</channel>` shows in the transcript in
  full.
- A panel's or widget's `orb.send`, `orb.speak`, `orb.command`, `orb.popout` and clicked actions count only a click or
  key press in that page itself, never one elsewhere in the orb window, and the orb takes back the focus a page takes
  while the pointer is not over it and nothing tabbed into it. A page has at most one request waiting while the agent
  is busy, and it is dropped when the page closes.
- After Stop, the `stopping…` caption clears when the turn ends, instead of staying up for 4 seconds
  ([#432](https://github.com/NerdoBaggins/agent-orb/issues/432)).
- In split view, the panels list no longer runs off the window's left edge
  ([#398](https://github.com/NerdoBaggins/agent-orb/issues/398)).
- A panel with the same name as an enabled built-in widget, such as `agents`, no longer leaves that widget marked
  `refresh failed` for good when the panel's feed fails ([#392](https://github.com/NerdoBaggins/agent-orb/issues/392)).
- A one-off page shown from the root of a drive other than your home's, such as `D:\`, is no longer served together
  with every file beside it: every filesystem root counts as shared
  ([#349](https://github.com/NerdoBaggins/agent-orb/issues/349)).
- The orb's calls to itself on the loopback address no longer go through an HTTP proxy you have configured, which
  Python always did and Node did when told to use one ([#275](https://github.com/NerdoBaggins/agent-orb/issues/275)).
- Push-to-talk no longer hangs on a press during which the orb turned busy: the press is refused with a notice. A mic
  open that fails after a newer one replaced it no longer shows its error and ends the live press, and the mic opens
  the system's default device instead of one a saved Chrome ranking prefers
  ([#133](https://github.com/NerdoBaggins/agent-orb/issues/133), [#135](https://github.com/NerdoBaggins/agent-orb/issues/135),
  [#73](https://github.com/NerdoBaggins/agent-orb/issues/73)).
- The plugin's hooks, which run at every turn of every session it is enabled in, now stop at a deadline of their own,
  and the Stop hook reads only what the transcript gained since the last Stop instead of the whole transcript every
  turn ([#207](https://github.com/NerdoBaggins/agent-orb/issues/207)).
- The orb no longer stays thinking after Claude Code finishes an orb request whose turn the Stop hook cannot match (a
  message typed into the terminal mid-turn, a full disk, a transcript cut mid-character), which queued every later
  request behind it until Stop. A message typed mid-turn that the transcript identifies keeps the turn the orb's, so
  its reply is still spoken ([#172](https://github.com/NerdoBaggins/agent-orb/issues/172)).
- A widget under the bar could not be moved ([#397](https://github.com/NerdoBaggins/agent-orb/issues/397)).
- The task list and the `agents` widget left out an agent that was still running after reporting early, because it was
  waiting on background work of its own or had unread messages, and one that had finished and been resumed
  ([#405](https://github.com/NerdoBaggins/agent-orb/issues/405)). A running task also no longer loses its start time.
  An agent started before the current Claude Code process is no longer listed.
- Stopping a reply mid-sentence no longer leaves the voice silent. The stopped sentence used to keep rendering,
  and every reply asked for meanwhile queued behind it, so the orb showed speaking with no sound until it was
  reopened. A stopped sentence now gets a short time to finish in the background; one that runs on past that is
  ended by restarting its engine. A streamed sentence that gives no audio in time ends the reply with a notice
  saying so, and its engine is restarted so the next reply does not wait behind it ([#387](https://github.com/NerdoBaggins/agent-orb/issues/387)).
- A `/compact` the orb typed that Claude Code did not take is reported after 10 seconds, not after 5 minutes. A
  `PreCompact` hook records when a manual compaction begins, since the transcript shows it only when it ends. While a
  typed command is unconfirmed, the orb says it is waiting on `/<name>` and that you can type it yourself, instead of
  "I'll send that next" ([#382](https://github.com/NerdoBaggins/agent-orb/issues/382)).
- A skin's frame now carries `dpr`, the canvas's pixels per CSS pixel, which the render cap can set below the
  screen's own. A WebGL skin that sizes itself by `devicePixelRatio` fights the orb over the canvas size on a Retina
  screen, drawing off-centre and blinking; sizing by `frame.dpr` draws it steady.
- Under Copilot, the orb now speaks the answer rather than a note about it. When Copilot ended a turn with
  `task_complete`, the orb spoke its summary, which was often a one-line description of what Copilot had done
  ("Findings panel shown.") while the answer sat unspoken in the same message. The orb now speaks that message's
  text and falls back to the summary only when there is none, and each orb request tells Copilot that the summary
  must hold the whole answer, never a description of the turn ([#318](https://github.com/NerdoBaggins/agent-orb/issues/318)).
- An engine's `max_seconds` must now be a finite number of at least 5 seconds, the length of the window the orb
  searches for a quiet point to cut a long clip at; anything else is refused when the engine loads, with its
  `engine.json` named. A value under 5 could make transcription never return, and infinity crashed it
  ([#315](https://github.com/NerdoBaggins/agent-orb/issues/315)).
- The wake settings `threshold`, `silence_s`, `prespeech_s`, `follow_up_s` and `voice_auth_threshold` must now be
  finite numbers: NaN, infinity or an integer too large for a float is refused, and the wake word stays off with the
  reason. A NaN `threshold` used to keep the wake word from ever firing, a NaN `voice_auth_threshold` refused every
  speaker, and an infinite `follow_up_s` never closed the follow-up window
  ([#316](https://github.com/NerdoBaggins/agent-orb/issues/316)).
- Server capture comes back after a dropout. When the microphone went silent and the orb fell back to the browser's
  microphone, it stayed there until the orb restarted, which over Remote Desktop loses about a quarter of the audio.
  The orb now reopens server capture every few seconds, backing off to every 30 s, and switches back once it delivers
  audio, saying `server capture is back`. A capture engine that fails to load at start is retried the same way
  ([#357](https://github.com/NerdoBaggins/agent-orb/issues/357)).
- A feed's `every` and `tts.speed`, one number or a table per agent, must now be finite numbers: NaN, infinity
  or an integer too large for a float is refused at load with the file named. NaN and infinity used to make a feed
  never run and were clamped as a speed. A speed or size from the window that large no longer closes its socket
  ([#299](https://github.com/NerdoBaggins/agent-orb/issues/299)).
- A speech engine no longer outlives the orb that started it and keeps using the processor: engines now notice their
  input closing while they are loading or answering a call, and end within 5 s
  ([#165](https://github.com/NerdoBaggins/agent-orb/issues/165)).
- The mic button starts on a mouse press even when Chrome sends no pointer event for it, which had left every click
  ignored while the talk key still worked ([#249](https://github.com/NerdoBaggins/agent-orb/issues/249)).
- On Windows, `orb command` and the orb's Stop keep reaching a Claude Code session after Claude Code updates itself
  while the session runs, instead of refusing it as "not a Claude Code process"
  ([#219](https://github.com/NerdoBaggins/agent-orb/issues/219)).
- The transcript shows the newest turns when you come back to it from another panel's tab or the orb-only view,
  instead of staying where it was until the next turn arrives; if you had scrolled up, it stays where you left it
  ([#240](https://github.com/NerdoBaggins/agent-orb/issues/240)).
- A reply's numbered list no longer has its numbers cut off at its left edge, which happened past item nine and,
  with a monospace theme font, from item one. Lists in replies, bulleted ones too, are indented a little deeper
  ([#239](https://github.com/NerdoBaggins/agent-orb/issues/239)).
- The Copilot transcript no longer shows only the last few turns: the orb reads the last 16 MB of a session's log when
  it attaches and then keeps its newest 4000 events, so one compaction or a few large events no longer push the
  conversation out of view; 4000 events that are not messages still do
  ([#231](https://github.com/NerdoBaggins/agent-orb/issues/231), [#236](https://github.com/NerdoBaggins/agent-orb/issues/236)).
- Stop while the orb is transcribing now drops what you said, instead of sending it to the agent once transcription
  ends ([#132](https://github.com/NerdoBaggins/agent-orb/issues/132)).
- When a push-to-talk or wake-word clip arrives with stretches of lost audio, the orb now says so ("your mic audio
  is arriving with gaps (50% of it lost)") instead of "didn't catch that". Chrome loses audio this way from a
  Remote Desktop microphone ([#195](https://github.com/NerdoBaggins/agent-orb/issues/195)).
- The agent now runs the orb as `python -m orb`, so Windows Smart App Control no longer blocks every orb
  command ("An Application Control policy has blocked this file"). The `orb` command still works where nothing
  blocks it ([#188](https://github.com/NerdoBaggins/agent-orb/issues/188)).
- With Copilot 1.0.105 or later, when Copilot gives up on a turn because it can't get a response from its model, the
  orb now ends the request and shows Copilot's reason. It no longer stays thinking for up to 30 minutes and shows the
  session as busy until the next prompt ([#184](https://github.com/NerdoBaggins/agent-orb/issues/184)).

## 0.6.0 — 2026-11-03

### Upgrading

- `panel_dirs`, `skin_dirs`, `theme_dirs` and `widget_dirs` now add up across your config files, so a folder one file
  lists stays searched when another file lists more. Your file for one repo
  (`~/.config/orb/repos/<repo id>/config.json`) can no longer narrow or clear the list in your file for every repo
  (`~/.config/orb/config.json`): a folder listed there is searched in every repo, and removing it there removes it from
  all of them. If you relied on a later file replacing an earlier one's list, remove the folders you no longer want from
  the file that lists them.
- `settings` is now a built-in panel name. Rename the folder of any saved panel called `settings`: it is listed struck
  through and cannot be opened. A page shown with `--name settings` now opens the built-in settings panel instead, so
  give it another name.

### Added

- A `panels` menu in the bar lists every panel you can open, sorted by title: the built-in transcript, release notes and
  settings, and your saved panels. Each shows where it comes from (built in, yours for this repo, a custom folder, or
  global) and its folder, with an `open folder` button; a panel hidden by an earlier one of the same name is struck
  through ([#139](https://github.com/NerdoBaggins/agent-orb/issues/139)).
- A `settings` panel, opened from a bar button or the panels menu, for what you set once: collapsible sections for the
  panel, skin, theme and widget folders. Add a folder by typing the path or choosing it with `Browse…` (the system's
  folder dialog), remove one with an `Undo` that puts it back in its old place, and click a section's speaker for the
  agent to explain it. A section with a missing folder opens itself, and which sections you leave open are remembered
  ([#139](https://github.com/NerdoBaggins/agent-orb/issues/139)).

### Changed

- The four folder lists add up across config files, as described under Upgrading
  ([#139](https://github.com/NerdoBaggins/agent-orb/issues/139)).
- `settings` is a built-in panel name, as described under Upgrading
  ([#139](https://github.com/NerdoBaggins/agent-orb/issues/139)).

### Fixed

- The orb skill now says an `.orb-speaker` button holds a word and never an icon, so a panel an agent writes no longer
  shows two speakers on a button ([#153](https://github.com/NerdoBaggins/agent-orb/issues/153)).

## 0.5.0 — 2026-10-31

### Added

- A release notes panel: press `R` or use the bar's `release notes` button to see what changed in each release. Click
  the speaker beside a change or a release to hear it explained (it becomes a stop button until it is done, and the other speakers wait), and
  `A−` or `A+` to make the text smaller or larger
  ([#114](https://github.com/NerdoBaggins/agent-orb/issues/114)).
- Type a request without leaving the orb: `Enter` or the bar's `type` button opens a box under the caption. `Enter`
  sends, `Shift+Enter` starts a new line, and `Escape` closes it and keeps the draft. What you type reaches the agent
  as your own words, waits its turn, and is answered aloud. While the box is open a panel can't take the focus from
  it: one that keeps trying is closed with a notice, and a widget is turned off
  ([#120](https://github.com/NerdoBaggins/agent-orb/issues/120)).

### Changed

- The orb reaches Copilot through the plugin's own Copilot extension, behind a per-start secret like the Claude Code
  channel's, instead of through `copilot --ui-server`, whose port takes no credential. Start Copilot with
  `copilot --experimental`, or run `/experimental on` in Copilot once: Copilot loads extensions only in experimental
  mode. The `copilot_port` setting and `ORB_COPILOT_PORT` are gone: drop them, and `--ui-server`, from any shell
  function that starts Copilot for the orb ([#111](https://github.com/NerdoBaggins/agent-orb/issues/111)).

### Fixed

- A quick tap on the talk key or the mic button on the first use of a session no longer leaves the mic recording
  ([#123](https://github.com/NerdoBaggins/agent-orb/issues/123)).
- An engine's warnings are now in the server log that `orb log` prints, as plain text, instead of raw in the output
  file: ASCII text that an engine writes as UTF-16 or with colour codes, such as the Kokoro engine's GPU warnings,
  no longer comes out garbled ([#66](https://github.com/NerdoBaggins/agent-orb/issues/66)).

## 0.4.0 — 2026-10-30

### Changed

- The orb opens only in Chrome (Chromium on Linux); it no longer falls back to Microsoft Edge, which was never
  verified ([#97](https://github.com/NerdoBaggins/agent-orb/issues/97)).

### Fixed

- A widget can be moved by any of its edges, not only the top one, so one placed under the bar can be moved again;
  the side and bottom edges are invisible until hovered
  ([#93](https://github.com/NerdoBaggins/agent-orb/issues/93), [#95](https://github.com/NerdoBaggins/agent-orb/issues/95)).
- A 2D skin, such as `pulse`, is no longer drawn stretched when the orb opens with a panel already showing
  ([#91](https://github.com/NerdoBaggins/agent-orb/pull/91)).

## 0.3.0 — 2026-10-29

### Added

- Each entry of the session's feed in the transcript shows the local time the session log gives it (`HH:MM:SS`),
  with a date line before the first timed entry and wherever the day changes; a time-zone change redraws them
  ([#57](https://github.com/NerdoBaggins/agent-orb/pull/57)).

### Changed

- The voice speed slider in the toolbar is labelled "speed"
  ([#80](https://github.com/NerdoBaggins/agent-orb/pull/80)).

### Fixed

- A request spoken or sent while the orb was reading out a reply to a wake-word request is sent once the
  follow-up window ends; on Windows the timer could fire a tick early and leave it waiting
  ([#82](https://github.com/NerdoBaggins/agent-orb/pull/82)).

## 0.2.0 — 2026-10-28

### Added

- The Kokoro voice renders on an NVIDIA GPU when its CUDA libraries load, and on the CPU otherwise
  ([#61](https://github.com/NerdoBaggins/agent-orb/pull/61)).
- Skin and theme folders added or removed while the orb is open reach the bar's pickers on the next page poll,
  without reloading the page ([#41](https://github.com/NerdoBaggins/agent-orb/pull/41)).
- Several Copilot sessions can each have an orb: the orb dials `ORB_COPILOT_PORT` when the shell that started
  Copilot set it, else `copilot_port` ([#31](https://github.com/NerdoBaggins/agent-orb/pull/31),
  [#32](https://github.com/NerdoBaggins/agent-orb/pull/32)).

### Changed

- The open toolbar is a narrow column at the right edge, wrapping into a second column in a short window, and
  its dropdown lists use the theme's colors ([#77](https://github.com/NerdoBaggins/agent-orb/pull/77)).
- The hint for starting Copilot names only what the orb needs, `copilot --ui-server --port N`, without `--yolo`
  or `--continue` ([#34](https://github.com/NerdoBaggins/agent-orb/pull/34)).
- A panel is capped at 1,000 files, 255-character paths and a 200-character title, besides the 8 MB and
  64-character name it already had; `orb panel show` refuses one over a cap and names it, except that a one-off
  page's name not given with `--name` is shortened to 64 characters and a title not given with `--title` to 200
  ([#36](https://github.com/NerdoBaggins/agent-orb/pull/36)).
- The README lists what the orb does up front, follows a newcomer's path from first run to uninstall, and says
  speech stays local with the built-in engines while an engine you add may send audio or text to a service
  ([#29](https://github.com/NerdoBaggins/agent-orb/pull/29),
  [#30](https://github.com/NerdoBaggins/agent-orb/pull/30)).

### Fixed

- On Windows the orb server starts with a hidden console, so there is no console window whose closing ends the
  orb ([#59](https://github.com/NerdoBaggins/agent-orb/pull/59)).
- Releasing a dragged toolbar slider away from the bar no longer leaves its controls taking space while
  invisible ([#77](https://github.com/NerdoBaggins/agent-orb/pull/77)).
- A skins, themes or panels folder that cannot be listed, or a widgets folder that cannot be reached, no longer
  crashes the orb: it is reported by name, a
  chosen skin or theme in it falls back to the default saying why, and `orb doctor` fails naming an unlistable
  skins or themes folder. A saved panel or widget that is a link the orb cannot follow is reported by name
  ([#37](https://github.com/NerdoBaggins/agent-orb/pull/37)).
- Panels with between about 750 KB and 8 MB of files show instead of failing at the server's 1 MB body limit
  ([#36](https://github.com/NerdoBaggins/agent-orb/pull/36)).
- A blank `orb.send` from a panel is refused with a reason instead of leaving its promise pending forever
  ([#35](https://github.com/NerdoBaggins/agent-orb/pull/35)).
- Requests reach the agent in the order they were made: a typed, panel or spoken request is queued before its
  wait notice goes out, so a later one cannot overtake it
  ([#39](https://github.com/NerdoBaggins/agent-orb/pull/39)).

## 0.1.0 — 2026-10-27

The first release: a local voice window for Claude Code and GitHub Copilot CLI.

- Push to talk, with the button or Space, and the reply read aloud.
- Local transcription and voice with the built-in engines; your own speech engines plug in as folders.
- Voice, engine and speed chosen from the bar and saved per repo; `M` mutes, `Escape` stops.
- Status, repeat and "what did I miss?" answered while the agent works; other requests wait for the turn to end.
- A transcript of every exchange, typed or spoken, with the agent's steps folded in.
- Panels the agent writes, shown beside the orb with tabs, explain buttons and live data from your own feeds;
  actions for buttons that change something without the agent.
- Widgets floating over the orb, skins and themes, and an optional wake word that can answer only your voice.
