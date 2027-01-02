# NOLGIA for DaVinci Resolve

NOLGIA's plugin for DaVinci Resolve. It connects DaVinci Resolve on your computer to
NOLGIA, so NOLGIA Agent can look at your project, make changes in it, render
previews and move files between the app and your NOLGIA library. Tell it what
you want in the NOLGIA window's chat, right inside Resolve. You can also use
Claude, Cursor, Codex or another agent with NOLGIA connected (through NOLGIA's
MCP server).

```
your agent --MCP--> mcp.nolgia.ai --> api.nolgia.ai <--(the plugin connects out)-- DaVinci Resolve on your computer
```

The plugin always connects out to NOLGIA; nothing connects in to your
computer. It only takes commands while you are signed in and have it switched
on, and it lists every command it runs.

A script plugin for DaVinci Resolve Studio 21.1 and newer (since 21.1 Resolve
runs Python scripts only in the Studio edition). It needs Python 3.8 or
newer and nothing outside Python's standard library. It is tested on
Windows and macOS (0.2.8 on macOS 26.6.2 with Resolve Studio 21.1.1). It is
written for Linux too, but has not been run there yet (see
[Tested on](#tested-on)).

Which Python runs it: Resolve runs a Scripts menu script in its own
`fuscript` program with a Python it finds on the computer. On Windows,
Resolve 21.1 took the one named in `PYTHON3HOME` (or `PYTHONHOME`) when set,
else the one in the registry (a per-user install before a machine-wide one;
`PATH` plays no part), not its own bundled Python 3.14. What it picks on a
Windows computer with no Python installed has not been checked. On macOS,
Resolve 21.1.1 ran it on its own bundled Python 3.14 (3.14.4, from
`Contents/Resources/ResolvePython`), not on the Homebrew Python 3.14.7 or
Apple's Python 3.9 also on that Mac, so a Mac needs no Python installed.

## Install and use

1. Get `nolgia-resolve-<version>.zip` from [nolgia.ai/plugins/davinci-resolve](https://nolgia.ai/plugins/davinci-resolve)
   (or the [releases](https://github.com/nolgiainc/nolgia-resolve/releases) here)
   and unzip it. Safari unzips it by itself, into a folder named up to the
   first dot (`nolgia-resolve-0`); `sh ~/Downloads/nolgia-resolve-0*/install.sh`
   finds that folder or the one a double-click makes.
2. Close the NOLGIA window if it is open, quit DaVinci Resolve (DaVinci
   Resolve > Quit DaVinci Resolve, or Command-Q on a Mac) and run the
   installer: on Windows double-click `install.cmd`; on macOS or Linux run
   `sh install.sh` in Terminal, in the unzipped folder. (With NOLGIA 0.2.2 or
   older open, a quit leaves Resolve running with no windows; if that
   happened, force quit it with Option-Command-Esc on a Mac or Task Manager
   on Windows. 0.2.3 and newer finish the quit themselves, see Known limits.
   If Resolve is still open, the installer says so and installs anyway.) It
   copies `NOLGIA.py` and `nolgia_resolve.zip` from the `Utility` folder into
   Resolve's Scripts folder for your user, so it needs no administrator
   rights. To do it by hand, copy those two files into:
   - Windows: `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility`
   - macOS: `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility`
   - Linux: `~/.local/share/DaVinciResolve/Fusion/Scripts/Utility`
3. Start Resolve, open the Workspace > Scripts menu and choose NOLGIA. The
   NOLGIA window opens. Lost it? Choose NOLGIA again: the open window comes
   back in front. On Windows that includes a minimized window and one that
   is off your screens.
   Above the chat, **What NOLGIA can do here** names what the plugin does,
   one button each. **Grade: looks and correction** opens NOLGIA Grade (see
   Colour grading). **Add looks to the LUT menu** puts every look in a node's
   LUT menu. **Bring in from NOLGIA**, **Send to NOLGIA**, **Open or save a
   project** and **Copy camera cards** put a request for NOLGIA Agent in the
   chat box, for you to change and send. Those four show once you are signed
   in, before the first message of a chat, in place of the chat's examples;
   New chat brings them back. **Hide** gives that room to the chat (the
   examples come back), and **Show** brings the list back.
4. Click Sign in. Your browser opens a NOLGIA page; check that the code
   matches the one in the NOLGIA window and approve it.
5. Keep the NOLGIA window open and connected, and tell NOLGIA Agent what
   to do in the window's chat (or ask your own agent). One line under the
   chat says where your request stands: working (on which step, for how
   long), waiting for you, finished with a short summary, or failed with
   what failed. Show details lists each request with the commands it ran.
   Click Pause or close the window to stop at any time; Resume starts again.

NOLGIA works in Resolve only while its window is open: closing it switches
NOLGIA off. When you open it again it reconnects by itself unless you left
it paused. To remove the plugin, delete the two files.

When a newer version is out, the window says so under its top line, with what
changed. Update opens the plugin's page on nolgia.ai, with the download and the
steps, and Not now hides the line until the next version. The plugin reads the
newest version from NOLGIA's public list when the window opens and about every
6 hours, without your sign in. It installs nothing by itself.

## The NOLGIA Agent chat

The NOLGIA window has a chat with your NOLGIA Agent: type what you want done in
this Resolve and press Enter (or Send). The Agent works in your open project
through the plugin, so every command it sends shows under your message in
Details, and its reply comes back in the chat. Before the first message the window
suggests a few things to ask; a click puts one in the box.

- **One chat per install.** The chat is a NOLGIA Agent chat like the ones on
  nolgia.ai/agent (Open on nolgia.ai opens it there), pinned to this Resolve:
  every turn tells the Agent the conversation is about this window. New chat
  starts another. The window shows the last three turns; the whole chat is on
  nolgia.ai. It remembers the chat in `chat.json` next to `settings.json`
  (with the account and API it belongs to; a chat pinned to another install
  is never taken over); signing out forgets it.
- **One message is one turn.** While NOLGIA Agent works, Send waits (you can
  type your next message meanwhile); Stop ends the turn. A question from the
  Agent comes with its answers as buttons below the chat.
- **What it costs.** The window says what a turn typically costs on your
  NOLGIA Agent's model and the most a turn's own work is billed ("about 120
  credits a turn on your model, never more than 200 for its own work" on
  Claude Opus 5.5, from NOLGIA). Anything the Agent generates with NOLGIA is
  priced as usual. Each reply shows what its turn cost.
- **What it needs.** NOLGIA connected and Allow NOLGIA Agent on (the window
  offers the one click when either is off), and a NOLGIA Agent on your
  account (open nolgia.ai/agent once to start it).

The chat uses the same API routes as nolgia.ai's chat (`POST /agent/sessions`
with `app: {app: "resolve", instance_id}`, `POST /agent/messages`, the reply
read with `GET /agent/messages/{id}` until it settles, and
`POST /agent/sessions/{id}/interrupt`), with the window's sign in. The chat
itself is [`core/chat.py`](nolgia_resolve/core/chat.py), the same file as the
Blender plugin's (it runs on its own thread and never calls Resolve); how the
window shows it is [`nolgia_resolve/chatview.py`](nolgia_resolve/chatview.py)
and [`nolgia_resolve/panel.py`](nolgia_resolve/panel.py).

## When something goes wrong

A failure shows as one plain sentence in the NOLGIA window, with at most one
button. The button is the thing to do next. Where there is no button, NOLGIA
tries again by itself. The sentence never holds a status number or a system
error.

| What happened | The window says | The button |
|---|---|---|
| NOLGIA no longer takes your sign in | "NOLGIA did not accept your sign in. Sign in again." | Sign in |
| Your sign in ran out | "Your NOLGIA sign in expired. Sign in again." | Sign in |
| The sign in ended while a message was on its way | "The message was not sent because the sign in ended. Signing in again puts it back in the box." | Sign in, on the top line |
| The chat did not load because this computer is offline | "NOLGIA could not be reached (this computer is not online), so the chat did not load." | Try again |
| The chat did not load because NOLGIA was busy | "NOLGIA could not answer just now, so the chat did not load." | Try again |
| A reply could not be read for a moment | "NOLGIA could not answer just now, and the reply shows here once it does." | None: the window reads it again by itself |
| The connection dropped | "Cannot reach NOLGIA (the connection broke). Trying again in 5 s." | None: the window connects again by itself |

- **Try again** only reads the chat again. It sends nothing and costs nothing.
- **The reason in brackets** is one of these: this computer is not online, no
  answer in time, the connection was refused, the connection broke, or the
  secure connection could not be checked. When the plugin does not know the
  reason, it leaves the brackets out.
- **A command that failed** says what failed on the line under the chat. Show
  details lists the command with its error.
- **For support:** the status number and the system's own error are in
  `nolgia.log`, in the NOLGIA folder named under Settings. It never holds
  your sign in.

## Colour grading

NOLGIA grades in Resolve the way colourists do, and it costs no NOLGIA
credits: the plugin's own code does the work on your computer.

- **Grade: looks and correction** in the NOLGIA window (or **Grade** beside
  the chat while What NOLGIA can do here is hidden) opens the NOLGIA Grade
  window: the film look
  library to browse (each look with what it does), a strength slider, the
  camera log, which clips, a hero clip to match to, and **Correct and grade**.
  **Find each clip's camera** lists every clip with the camera NOLGIA reads
  it as and how it knows, before you grade; pick a clip there to set its
  camera yourself.
  **Change look only** swaps the look or its strength on clips NOLGIA graded;
  **Add all looks to the LUT list** puts every look in Resolve's LUT browser
  (as **Add looks to the LUT menu** does from the NOLGIA window): right-click
  a node > LUT > NOLGIA Grade > Looks. A look you graded with is there too.
  The same list has the LUTs already on your computer (see below): **Add
  folder** adds a folder of your own LUTs, **Open download page** opens a
  maker's page for its free LUTs. It works without signing in.
- Or ask NOLGIA Agent in plain words ("correct every clip and match them to
  clip 3, then give it a warm print look at 60%"), or your own agent through
  NOLGIA's MCP tools (the `grade` command, [`COMMANDS.md`](COMMANDS.md)). An
  agent's grade waits for your **Grade clips** click in the request window.
  The grading is free; a NOLGIA Agent turn is billed as usual.

Every clip gets a new color version, **NOLGIA grade**, so your own grade
stays in the clip's Versions menu. In it, labelled nodes you can keep
working on:

    CST IN > BALANCE > EXPOSURE > REF TONE > REF COLOR > CONTRAST > SAT
      > LUMA SAT > HUE > SKIN > VIGNETTE > SKY > HALATION > GRAIN > LOOK
      > CST OUT

REF TONE and REF COLOR are empty unless you match to reference pictures.
The film steps (LUMA SAT to HALATION) are empty unless asked for, and GRAIN
always is (grain is made under the grade); see
[`COMMANDS.md`](COMMANDS.md) for them and for the `film print` recipe.

- **CST IN** takes the camera's log to DaVinci Wide Gamut / DaVinci
  Intermediate: Sony S-Log3, ARRI LogC3 and LogC4, Panasonic V-Log, Canon Log
  2 and 3, Blackmagic Film Gen 5, Apple Log, since 0.3.1 Fujifilm F-Log,
  F-Log2 and F-Log2 C, DJI D-Log and Nikon N-Log, and now Sony S-Log3 with
  S-Gamut3 and RED Log3G10 (or Rec.709). NOLGIA reads each clip's camera from
  its metadata in Resolve, the file's own metadata, a Sony sidecar, the file
  name and last the picture, and asks about a clip it is not sure of instead
  of guessing ([`docs/camera-detect.md`](docs/camera-detect.md)). DJI D-Log M
  and OM System OM-Log400, which Resolve's Color Space Transform does not
  have, come in through the maker's own LUT. It is DaVinci
  Resolve's own Color Space Transform (Resolve FX): the camera's color space
  and gamma in, DaVinci Wide Gamut / DaVinci Intermediate out, tone mapping
  DaVinci into the 1000 nit working luminance Resolve's own color management
  uses. With `transform: "dctl"` it is
  NOLGIA's DCTL instead, from the maker's published curve and primaries; on a
  144 patch chart those give the same picture as Resolve's own colour
  management (every camera within 0.0014 in DaVinci Intermediate, the
  precision of a 16-bit still).
- **BALANCE** and **EXPOSURE** are the Offset wheel (a CDL offset in log, the
  colourist's printer lights), measured from each clip's own frames; with a
  hero, each clip's white and level are matched to the hero's. With
  `scenes`, one call matches each place on the timeline to its own hero, and
  a clip whose level sits more than a stop from its hero's is taken as shot in
  another light: it keeps its exposure and is named for you. `per_clip` gives
  a shot its own exposure and balance trims, hue bands and sky in the same
  call. **CONTRAST** and **SAT** are the Primaries' Contrast, Pivot and
  Saturation.
- A clip that is dark or bright on its own, 1.5 stops or more from middle
  gray after the correction, is named with its stops ("about 2 stops dark")
  in the grade's answer and on the Grade window's status line. Nothing moves
  for it: a night scene can be dark on purpose. To raise it, set its
  EXPOSURE node, or ask NOLGIA for an exposure trim on that clip. The stop
  above counts from the clip's hero (or the median of its clips), the 1.5
  stops from middle gray; a clip that is both kept and named gets one
  sentence that gives both numbers and both ways to move it.
- **REF TONE** and **REF COLOR** match the clip to one or more reference
  pictures: **Match to pictures** in the Grade window (**Add pictures**, or
  paste a path), or `reference` for an agent. DaVinci Resolve reads each
  picture on your computer, in a timeline of its own that is deleted after;
  nothing is uploaded and it costs no credits. The window keeps the list on
  this computer. REF TONE takes the clip's black, mid and white per channel
  to the pictures'; REF COLOR takes its color in shadows, mids and highlights
  to theirs, luma kept, and skin to their skin. Both are fitted on the clip
  after BALANCE and EXPOSURE, so switching them off shows the corrected clip.
  With a hero clip, the hero is matched and every clip gets the same match.
  The Strength slider sets them as it sets the look, and the look pictures
  and the preview show the match. `reference` does not go with `scenes`:
  grade each scene in its own call, its hero as `match`.
- **SKIN** pulls skin hues onto the skin line (only skin hues move).
- **LUMA SAT**, **HUE**, **VIGNETTE**, **SKY** and **HALATION**, when asked
  for: saturation against luma, hue bands, the corners, a gradient only the
  sky takes, and halation in scene light, each a DCTL written from its
  settings. **GRAIN** stays empty: a DCTL used as a LUT gets no frame number
  in Resolve, so grain from one would not change from frame to frame; it is
  there for grain you add by hand. Grain from the plugin (`grain`, off unless
  asked) is Fusion's own Film Grain, in a Fusion composition named NOLGIA
  grain on each clip, under the whole grade; `"light"` is measured for
  Rec.709 clips, a number is Fusion's MasterStrength, and a clip with a Fusion
  composition of your own is left as it is. Under a film print look (a LUT
  that takes Cineon log), CST IN for Rec.709 clips holds the top of the
  range, so a clipped highlight cannot turn pure yellow under the print.
- **LOOK** is a look from the library at a strength. Resolve's Key Output
  Gain does not scale a node's LUT, so the strength is a small DCTL around the
  look's LUT (`DEFINE_LUT`, mixed); the same folder holds every 10% step to
  pick from the node's LUT menu, and the DCTL has a Strength slider in the
  DCTL plugin.
- **CST OUT** is the same Color Space Transform the other way: DaVinci Wide
  Gamut / DaVinci Intermediate to Rec.709 Gamma 2.4, set so it gives exactly
  the picture of Resolve's own DaVinci output transform (tone mapping DaVinci
  from 1000 nits, the forward OOTF). On macOS its output gamma is Rec.709-A
  instead (the same light, encoded with gamma 1.961); the Grade window's
  Output gamma (or `output_gamma`) picks either on any system. A Rec.709 clip comes in through its
  exact inverse, so an untouched grade gives it back. Under a look that ends
  on a display picture (a print, a reversal, a LUT that ends on Rec.709) it
  stays NOLGIA's own display rendering, a DCTL with a filmic tone curve and a
  soft gamut compression, exactly invertible: such a look comes back to
  DaVinci Wide Gamut through that rendering's inverse, so only that rendering
  shows it as it was made. `transform: "dctl"` gives the DCTLs for both.

**The film look library** is NOLGIA's own: 26 looks written as code, baked to
LUTs on your computer. A look named after a film stock is NOLGIA's emulation of
it, modelled on the maker's published technical data (characteristic curves,
density range and the colour behaviour each sheet describes) and named in the
industry's style with "(NOLGIA)". Print: Kodak 2383 print (and warm and cool
timings), Fujifilm Eterna-CP 3513DI print, Classic Print. Negative: Kodak
Vision3 50D 5203, 250D 5207, 200T 5213 and 500T 5219, Fujifilm Eterna 250D 8563
and Eterna Vivid 160, Kodak Portra 400, Kodak Ektar 100, Fujifilm Superia X-TRA
400. Reversal: Fujifilm Velvia 50 and Provia 100F. Process: Bleach Bypass, Cross
Process. Black and white: Kodak Tri-X 400, Ilford HP5 Plus, Ilford Ortho Plus 80.
Creative: Neutral Film, Teal and Orange, Faded Film, Day for Night, Golden Hour.
They are built for the DaVinci Wide Gamut / Intermediate working space (and
ACEScct in ACES projects) and installed in `NOLGIA Grade` in Resolve's LUT
folder when first used. Resolve's own Film Looks LUTs stay Resolve's: NOLGIA can
point a node at them on your computer and never copies them. Film stock and
camera names are trademarks of their owners and describe the look each
emulates. NOLGIA is not affiliated with or endorsed by them.

**The film LUTs you already have** (0.3.1) sit in the same list, on the same
strength dial, under their own names:

- **Installed with DaVinci Resolve**: the LUTs that come with Resolve, such as
  its Film Looks (Rec709 Kodak 2383 and Fujifilm 3513DI, at D55, D60 and D65)
  and the camera makers' conversions.
- **Your LUTs**: any other `.cube` in Resolve's LUT folders, the looks you
  import, and the folders you add (or `folders` for an agent). They come first,
  right after NOLGIA's own looks.
- **Free from the maker**: links to the makers' own free LUT pages (Fujifilm,
  ARRI, Panasonic, RED, Nikon). NOLGIA links only; download them there, then
  add their folder.

NOLGIA never copies, ships or changes these files. The LOOK node gets a small
DCTL that points at your file, takes the clip to what the LUT expects (Cineon
for Resolve's Film Looks, a camera log, or Rec.709), applies it and mixes it at
the strength you set. What a LUT takes in is read from its header, title or
file name (a LUT that names nothing is taken as a Rec.709 look; an agent can
say otherwise with `lut_input`). A LUT for a log NOLGIA cannot convert yet is
left out of the list, and one whose path has a bracket, comma, semicolon or
quote is refused by name (see Known limits).

**Import your own looks** (NOL-2862). In the Grade window:

- **Import a look** opens DaVinci Resolve's own file dialog. Pick one or more
  `.cube` files.
- **Import a folder** takes every `.cube` in a folder and the folders in it.
- The box under them takes a pasted path to a file or a folder: click **Add**.

NOLGIA reads each file whole before it lists it. A file is refused by name, with
the reason, when it is not a 3D LUT (a 1D LUT, or a 3D LUT with a 1D shaper),
when its `LUT_3D_SIZE` line is missing or outside 2 to 129, when its rows are
not three numbers each or not size³ of them, when a byte order mark (BOM) stands
right before a line DaVinci Resolve needs, or when its path has a bracket,
comma, semicolon or quote. The files stay where they are: NOLGIA remembers
their paths and never copies them.

Imported looks are listed under Your LUTs with a picture, in the preview and on
the Strength dial, like NOLGIA's own. **Made for** says what the picked LUT
expects: Rec.709, Cineon log (film print LUTs), a camera log, or DaVinci Wide
Gamut or ACEScct. NOLGIA reads it from the file. When it is wrong, set it there.
Your choice is kept, and the picture, the preview, the grade and an agent's
`lut` all use it. A LUT you import that names a log NOLGIA cannot read stays in
the list without a picture until you set Made for. **Remove from the list**
takes the picked LUT off the list; the file is not touched. Import it again to
bring it back. A folder goes off the list with its last LUT. How the file
dialogs work and what was measured in Resolve: `docs/import-looks.md`.

## Settings

The NOLGIA window's top line says whether NOLGIA is connected, with Pause
(Resume when paused) and Settings beside it. Settings unfolds the switches
below and Sign out:

- **Pause** and **Resume**: NOLGIA can send commands to this Resolve only while
  it is connected. Pause stops that until you click Resume.
- **Allow NOLGIA Agent**: also let your NOLGIA Agent in the cloud work here, not
  only the agent apps you run yourself.
- **Ask before running code**: show every piece of Python NOLGIA wants to run
  in a NOLGIA request window and wait for you to click Run code or Deny.
  Closing that window leaves the request waiting (Show request brings it back).
  Its buttons look off for 1 second after a request shows, and only a click
  pressed on a button after that answers: Return and Space never do, and a
  click counts only for the request shown when the buttons turned on. The
  window's log (`nolgia.log`) says when the buttons turn on, names the
  request for every answer, and logs every click on the buttons it refused,
  with its request and why. A press that started before the window opened is
  no click on the buttons at all, so it never answers and has nothing to log.
- **Sign out**: disconnect and forget the sign in on this computer.

Keys stay in the NOLGIA windows: nothing in them takes the keyboard but the
chat box and a one pixel box that takes every key typed there and forgets it.
So Space, Return, letters, the arrows and the editing shortcuts never reach
Resolve from there (in 0.2.8 Space in the request window started playback).
Escape, the function keys and Resolve's other Command or Control shortcuts
still reach Resolve, as from any text box in it. No key ever answers a
request.

While Resolve plays it runs no script (see Known limits), and a click made
in a NOLGIA window meanwhile reaches the window only when playback stops.
Each click says when it was made, so one more than a second old never counts:
not on Run code or Deny, not on Pause or any switch. The log names each one,
and the request's buttons look off again for a second after playback; click
again then.

The sign in and the switches are kept in `settings.json` in a NOLGIA folder
for your user: `%APPDATA%\NOLGIA\resolve` on Windows,
`~/Library/Application Support/NOLGIA/resolve` on macOS and
`~/.config/nolgia/resolve` on Linux. On macOS and Linux the file is readable
only by you (mode 600); on Windows it sits in your own `%APPDATA%`. Next to it
is a log of what the plugin did (`nolgia.log`, never the token). A saved sign
in is only ever sent to the API it came from.

Python that NOLGIA runs in Resolve runs on your computer with your
permissions, like any script. Turn on Ask before running code if you want to
see it first.

## What your agent can do

The full arguments and results are in
[`COMMANDS.md`](COMMANDS.md). Frames count from 0 at the start
of the timeline (Resolve's own API numbers frames from the start timecode,
01:00:00:00 at 24 fps being frame 86400; `info` gives both).

| Command | Arguments | Result |
|---|---|---|
| `info` | none | Resolve's version and edition, the current page, the open project, the current timeline (frame rate, size, start timecode, length, current timecode, tracks with their clip counts, selected clips, the clip under the playhead), the other timelines, the media pool's bins with clip counts, the render presets, `current_timecode`. Resolve's scripting cannot tell whether a project has unsaved changes, so `unsaved_changes` is null (and `changed_by_nolgia_since_save` says what NOLGIA did). |
| `run` | `language: "python"`, `code`, `timeout_seconds?` | `{value, stdout, stderr}`; `value` is whatever the code puts in `result` (the code sees `resolve`, `project_manager`, `project`, `media_pool`, `timeline` (the current one, or None) and `fusion`; Resolve objects come back as their names). A failure returns the traceback. |
| `preview` | `frame?` or `timecode?`, `timeline?` (or `camera`), `width?` (16 to 1920) | a still of a frame of the timeline (default the current frame of the current timeline), never wider than the timeline, uploaded: `{asset_id, width, height, mime_type, timeline, frame, timecode}`. A PNG; when that would be too big for your agent to see inline (about 3.6 MB), Resolve's own JPEG of the frame when it has the size asked for, else a PNG with fewer colour levels. |
| `import_asset` | one of `asset_id`, `asset_ids` (up to 100, in order), `project_id` (a NOLGIA project's ready video, image and audio, oldest first) or `color_preset` (a NOLGIA color preset's slug); `bin?`, `append?`, `apply_to?`, `node?` | media goes into the `NOLGIA imports` bin (or `bin`), in order, and with `append: true` onto the end of the current timeline (a new `NOLGIA timeline` when none is open): `{imported, asset_ids, assets, kind, bin, appended?}`. A `.cube` file or a color preset is installed as a LUT and, with `apply_to` (`current`, `selected`, `current_track`, `all`), set on grade node `node` (default 1): `{imported, kind: "lut", path, lut, applied_to?}`. |
| `export` | `format` (`png`, `mp4`), `frames?` (`"24"` or `"0-119"`), `filename?`, `timeline?` | renders at the timeline's size and uploads it: `png` one frame (default the current one), `mp4` H.264 with the timeline's audio (default the whole timeline): `{asset_id, format, filename, frames, width, height, timeline}`. It renders into a temporary folder, never over your files, and puts the render queue and the Deliver page's settings back. |
| `save` | none | saves the open project: `{project, saved}` |
| `open` | `project`, `folder?` | opens another project: `{project, folder}`. With the NOLGIA window open it always asks you first (Resolve cannot tell whether there are unsaved changes). |
| `sync` | `action` (`find`, `sync`), `timeline?`, `leave_tracks?` | lines cameras and recorders up by their sound, with Resolve's own Auto Align Clips: where each clip belongs, and with `sync` a copy of the timeline with every clip there. Free. Needs Resolve 21.1.2. |
| `transcribe` | `timeline?`, `language?`, `words?`, `leave_tracks?` | what people say on a timeline, as sentences with their times and speakers, with Resolve's own speech to text. Free. Needs Resolve 21.1.1. |
| `subtitles` | `timeline?`, `language?`, `chars?`, `lines?`, `captions?`, `leave_tracks?` | captions on a subtitle track of their own, and the same as an SRT file; `captions` lays ones your agent wrote, such as a translation. Free. Needs Resolve 21.1.2. |
| `scene_cuts` | `action` (`find`, `cut`), `timeline?` | every change of shot in a finished video, and with `cut` a copy of the timeline cut there. Free. Needs Resolve 21.1.1. |
| `dit` | `subcommand` (`offload`, `verify`, `manifest`, `inventory`, `rename`, `undo`, `report`) and its fields, or `action: "status"`/`"cancel"` with `job_id` | camera-card DIT through the NOLGIA CLI, the same contract as the Adobe plugin's (see above). Writes (`offload`, `rename` with `apply`, `undo`) are planned with the CLI's dry run and wait for your Approve in the NOLGIA window; with no window open they do not run. It hands back a job within about 2 s so Resolve's window stays responsive; follow it with `status`. Workflow: `presets/resolve/dit.md`. |
| `grade_fx` | `action: "fx"`, `fx` (`Color Space Transform`), `place` (`cst_in`, `cst_out`, `cst_in_and_out`, `after`), `after?`, `label?`, `settings?`, `camera?`, `cameras?`, `clips` | DaVinci Resolve's own Color Space Transform on a node of each clip's grade, in a new color version; a NOLGIA DCTL on that node is taken off, and the nodes are read back to show the clip converts once. Waits for the Grade clips click. Free. |
| `grade` | `action` (`apply`, `look`, `looks`, `inspect`), `clips`, `camera`, `cameras?`, `match`, `look` or `lut` (with `lut_input?`, `folders?`), `strength`, `contrast`, `saturation`, `skin`, `exposure_trim?`, `balance_trim?`, `luma_sat?`, `hue_bands?`, `vignette?`, `sky?`, `halation?`, `per_clip?`, `scenes?`, `hold_top?`, `recipe?`, `grain?`, `reference?` | colour management, measured white balance and exposure, matching to a hero clip (or each scene to its own, `scenes`), optional film steps and a library look or a LUT on this computer at a strength, as labelled nodes in a new color version of each clip (see Colour grading). `apply` and `look` wait for the person's Grade clips click in the NOLGIA window. Free. |
| `grade_lut`, `grade_ref`, `grade_scenes` | the same as `grade` | `grade` itself, with every argument, the same Grade clips click and the same answer. NOLGIA's API sends `grade_lut` for a call with `lut`, `lut_input` or `folders` (0.3.1), `grade_ref` for one with `reference` (0.3.7) and `grade_scenes` for one with `scenes`, `per_clip`, `balance_trim` or `grain` (0.3.8), with `reference` or without, so a plugin too old to know those fields is refused before anything is queued, instead of grading without them. |

**LUTs.** NOLGIA's film-look color presets come from the API it uses
(`GET /color-presets`, public). `import_asset` installs a LUT into a `NOLGIA`
folder in the LUT folder DaVinci Resolve reads, named after the preset or the
file (`Kodak Portra 400.cube`), and refreshes Resolve's LUT list. A color
preset replaces its own older copy; a LUT from your library never replaces
another file. The LUT folder:

- Windows: `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\LUT\NOLGIA`.
  This is Resolve's LUT folder for all users of the computer; Resolve 21.1
  did not read LUTs from a folder under `%APPDATA%`. Resolve's installer lets
  every user write there, so no administrator rights are needed.
- macOS: `/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT/NOLGIA`
  (Resolve's documented LUT folder), or, when that cannot be written without
  administrator rights, `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT/NOLGIA`.
  Resolve's installer lets every user write the first one, and Resolve 21.1.1
  read the LUTs from it; the folder in your home has not been tried.
- Linux: `/opt/resolve/LUT/NOLGIA`, else `~/.local/share/DaVinciResolve/LUT/NOLGIA`
  (not yet tried).
- Anywhere: `NOLGIA_LUT_DIR`, or Resolve's own `BMD_RESOLVE_LUT_DIR`, when set.

Imported media stays on disk where Resolve can find it, in
`Documents/NOLGIA imports/<project>/<asset id>/` (or `NOLGIA_IMPORT_DIR`).
Resolve does not import 3D models.

## Without the NOLGIA window (render machines, scripts, tests)

With Resolve open (or started without its window, `Resolve -nogui`) and
Preferences > System > General > External scripting set to Local, run
the installed `NOLGIA.py` with Resolve's own Python:

```bat
rem Windows
set NOLGIA_TOKEN=nol_...
"C:\Program Files\Blackmagic Design\DaVinci Resolve\ResolvePython\ResolvePython.exe" "%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\NOLGIA.py" --serve
```

```sh
# macOS
NOLGIA_TOKEN=nol_... "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Applications/ResolvePython" \
  ~/"Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/NOLGIA.py" --serve
# Linux: /opt/resolve/bin/ResolvePython ~/.local/share/DaVinciResolve/Fusion/Scripts/Utility/NOLGIA.py --serve
```

It connects, runs commands until it is switched off (`nolgia_resolve.disconnect()`
from `run` code, or Ctrl+C) or Resolve closes, and exits with 0 after a
normal stop and 3 when it could not connect or NOLGIA stopped accepting the
sign in. Without a window nobody can approve code, so it refuses to connect
while Ask before running code is on, and refuses `open` after NOLGIA changed
the project since it was last saved.

| Variable | Effect |
|---|---|
| `NOLGIA_TOKEN` | use this token instead of signing in (never saved) |
| `NOLGIA_API_URL` | API to talk to (default `https://api.nolgia.ai/v1`) |
| `NOLGIA_BRIDGE_AUTOCONNECT=1` | connect as soon as the NOLGIA window opens |
| `NOLGIA_ASK_BEFORE_RUN=0/1` | set Ask before running code (for this run; not saved) |
| `NOLGIA_ALLOW_AGENT=0/1` | set Allow NOLGIA Agent (for this run; not saved) |
| `NOLGIA_UPDATE_CHECK=0` | do not look for a newer version of the plugin |
| `NOLGIA_INSTANCE_ID` | fixed session id for this Resolve |
| `NOLGIA_KEEPER=0` | no keeper (see Known limits): while Resolve plays, NOLGIA may show this Resolve as not connected |
| `NOLGIA_CONFIG_DIR` | where the settings, sign in and log are kept |
| `NOLGIA_IMPORT_DIR` | where imported media is kept |
| `NOLGIA_LUT_DIR` | the LUT folder to install into (Resolve must read it) |
| `NOLGIA_PREVIEW_MAX_BYTES` | the size above which previews are made smaller |

## Known limits

- Grading: Resolve's scripting cannot add nodes, set a DCTL's sliders, or
  change Key Output Gain on a node's LUT, so the node tree comes from a grade
  still NOLGIA writes (`ApplyGradeFromDRX`) and strengths are DCTLs. A grade
  replaces the tree of a new color version, never yours. Exposure as an
  Offset in DaVinci Intermediate lifts the deepest blacks a little when it
  brightens (the toe of the curve is linear), as printer lights do in log.
  Matching shots of different framings is a starting point: the values sit on
  the BALANCE and EXPOSURE nodes for you to adjust. In colour managed and ACES
  projects nothing is measured, and SKIN and the film steps are left empty in
  ACES. Grain sits under the whole grade, so its size in the finished
  picture depends on the grade and the camera: `grain: "light"` is measured
  on Rec.709 clips only, and a web copy at 720p and a low bitrate erases
  light grain; it was not yet run under a person's Grade clips click.
  Scenes, a shot's own settings (`per_clip`, `balance_trim`), grain and the
  whole picture witness were run in DaVinci Resolve Studio 21.1.1 on Windows
  on made-up clips (`tests/grade038_resolve.py`), not on footage and not on
  macOS. The exposure kept for a clip more than a stop from its hero's, and
  a clip's own hue bands and sky, were checked against the unit tests'
  stand-in Resolve and offline only. SKY takes row 0 as the top of the
  frame: Blackmagic's DCTL README does not say which way `p_Y` runs, and the
  run in Resolve for 0.3.6 darkened the sky, not the ground. While a grade
  runs (a few seconds a clip) the NOLGIA window does not answer.
- LUTs on the computer (0.3.1): DaVinci Resolve 21.1.1 stops with an "Error
  Processing DaVinci CTL" dialog, which holds Resolve until someone clicks OK,
  on a DCTL whose `DEFINE_LUT` path has a bracket or a comma in it. So NOLGIA
  refuses a LUT whose folder or file name has a bracket, comma, semicolon or
  quote, and says which: move or rename it. A LUT for a log NOLGIA has no
  transform for (DJI D-Log M, RED Log3G10, Leica L-Log, OM-Log, HLG, PQ, the
  older Blackmagic Film) is left out rather than guessed, and so are the
  DCI-P3 versions of Resolve's Film Looks. In a colour managed project only a
  LUT for the working space goes on LOOK; in ACES only one for ACEScct.
- Importing your own looks (NOL-2862): only 3D `.cube` files of 2 to 129
  points a side. A 1D LUT and a 3D LUT with a 1D shaper are refused by name. So
  is a file that starts with a byte order mark (BOM) right before `LUT_3D_SIZE`
  or `LUT_3D_INPUT_RANGE`: DaVinci Resolve then shows no look and no error. Save
  the file as UTF-8 without BOM. A
  picked file in another format (`.3dl`, `.dat`) is refused by name too; in a
  folder, files that are not `.cube` are passed over. A look you import that
  names a log NOLGIA has no transform for is listed without a picture until
  you set Made for. The first time the Grade window opens after an update, it
  reads every `.cube` in the folders you added once; after that only new or
  changed files.
- Resolve's scripting cannot tell whether a project has unsaved changes, so
  `info` says `unsaved_changes: null`, and `open` asks you first.
- Commands run one at a time on the NOLGIA script's own thread, the only one
  that calls Resolve. A long `run` holds the NOLGIA window until it ends; a
  render does not (the plugin checks on it between clicks).
- Rendering opens Resolve's Deliver page and moves the playhead, and about
  half a second after Resolve reports the render complete it moves the
  playhead to the start once more; the plugin waits a second, then puts the
  page and the playhead back. Adding clips to a timeline leaves Resolve's
  playhead at its end. On the Media and Fusion pages Resolve has no timeline
  playhead for scripts, so `preview`, a `png` export and `apply_to:
  "current"` switch to the Edit page for a moment and back. Resolve 21.1.1
  sometimes answers a playhead move with True without moving (right after a
  timeline is made), so the plugin reads the playhead back and sets it again.
- In a fresh Resolve session `ExportCurrentFrameAsStill` answers False until
  the Color page has been shown once. The first time a still export fails,
  the plugin shows the Color page for a moment, comes back and exports
  again, so `preview` and a `png` export work from the first command.
- A project Resolve made itself (New Project, Untitled Project) is not in the
  project library until you save it with a name, and `SaveProject()` on it
  opens Resolve's Save dialog, which blocks every script until someone
  closes it. So `save` refuses such a project and asks you to save it once
  by hand (File > Save Project); `info` reports it as `in_library: false`.
  `open` loads another project over an *empty* unsaved one (Resolve has
  nothing to ask about), but refuses when the unsaved project has content,
  because Resolve could then ask about saving it and a script cannot close
  such a project: in Resolve 21.1.1 `CloseProject()` on it answers False,
  renames it with a timestamp and leaves an "Untitled Project" in the
  library, and `Quit()` opens the save question. Save it with a name or
  close it by hand first.
- When Resolve starts it shows only its Project Manager: no page is open
  (`info` reports `page: null`), and media calls do nothing. `import_asset`,
  `preview` and `export` say so and ask you to open or create a project
  (`open` works from there).
- `append` adds each clip after the timeline's last clip, whatever its
  track, so audio and pictures follow one another rather than overlap.
- Resolve runs a Scripts menu script in its own `fuscript` program, with the
  Python it finds on the computer (on the Windows test machine that was an
  installed Python 3.11, not Resolve's own 3.14). The plugin needs Python
  3.8 or newer: its unit tests pass on 3.8, 3.9, 3.10 and 3.11, and it ran
  under 3.11 inside Resolve and under Resolve's own 3.14 with `--serve`.
- Resolve runs no script while it plays: every call into it waits until
  playback stops (in Resolve Studio 21.1.1 on Windows even a new connection
  did), and the NOLGIA window waits with it, holding Python's lock, so the
  plugin's own threads stop too. So a small helper program, the keeper,
  runs beside the plugin (the same Python, through Resolve's own script
  runner; it writes `keeper.py` in the NOLGIA folder to start it). When the
  plugin has been held up for 5 seconds it sends the session's heartbeat
  itself, so NOLGIA keeps showing this Resolve as connected. A command sent
  meanwhile waits for it, and nothing runs until playback stops. A command
  whose time ran out meanwhile does not run late; the plugin says so. The
  keeper never asks for commands and never closes the session, and it ends
  with the plugin. `NOLGIA_KEEPER=0` turns it off.
- Resolve finds new scripts when it starts, so restart it after installing or
  updating.
- Resolve does not finish a quit (DaVinci Resolve > Quit DaVinci Resolve,
  Command-Q, the close button of its main window) while a script's window is
  open: it closes the project, opens a new Untitled Project, asks script
  windows to close and, as the script is still running at that moment, gives
  the quit up and stays open with no windows. That happens with any script
  window, even a minimal one that closes at once, and never without one
  (Resolve Studio 21.1.1 on Windows 11; the same on the owner's Mac). Only a
  script's own `resolve.Quit()` finishes it. So the NOLGIA window finishes
  the quit itself, but only on Resolve's own quit sequence: a Close less than
  0.5 seconds after the window first saw the project change (it reads the
  project on every tick) to one it had not seen, named "Untitled Project",
  with no timelines, no clips and no bins, not saved in the project library,
  and (on Windows, where it can be read) with none of Resolve's own windows
  left on screen. In Resolve 21.1.1 on Windows 11 that gap was 0.02 to 0.03
  seconds; the window logs it on every quit it finishes, and logs a later
  Close too, so a missed quit shows why. Opening any other project and
  closing the NOLGIA window never quits Resolve, and neither does anything
  the window cannot read. On macOS one case still quits Resolve by mistake:
  New Project (an empty, unsaved "Untitled Project") and the NOLGIA window
  closed less than 0.5 seconds after the new project opens, for example a
  click on its close button while Resolve is still busy making the project.
  On Windows Resolve's main window rules that out. If Resolve's interface is
  in another language its new project has another name, and a quit then
  stays as it was before 0.2.3.

## Tested on

Newer than 0.3.10 (January 2, 2027): `sync`, `transcribe`, `subtitles` and
`scene_cuts` (NOL-3311). On Windows with DaVinci Resolve Studio 21.2.2, on
clips whose true times were measured outside Resolve: 18 cameras and recorders
at 23.976 and 25 fps, on timelines of 23.976, 25 and 29.97 fps, came within
one frame of where they belong, with two scenes, a recorder with two
microphones, a clip already cut into pieces and a locked track among them. An
hour long recorder with a 40 minute camera took 5 seconds. Of three takes
performed to one song, one went to the wrong chorus; all three were marked to
check. The captions, the words' times in drop frame ten minutes in, and five
of five scene cuts were on the right frames. Cancel in Resolve's own progress
window, and closing the NOLGIA window halfway, left the project as it was.
Resolve blocks its other windows while it transcribes. Not run on macOS yet.

0.3.10 (January 2, 2027): the NOLGIA window says when a newer version is out
(NOL-3286). A LUT that gives its own input range looks the same on the clip as
in the preview (NOL-3287). A LUT that cannot be imported says why in fewer
words (NOL-3117). On macOS 27.2 with DaVinci Resolve Studio 21.1.1: a note of
200 characters shows in full in the smallest window, and Not now hides the
line. Four LUT files, each used in four ways on a chart of 960 colors, match
the preview to within 0.35 of 255 levels in Resolve's own 16 bit frames. On
Windows with DaVinci Resolve Studio 21.1.1: the same two checks. There the
LUTs match to within 0.66 of 255 levels, except S-Log3, where 13 of the 960
colors differ by more than 1 and by 38 at most. Those colors are very
saturated, and a LUT without its own range shows the same.

0.3.9 (January 1, 2027): when something fails, the NOLGIA window says what
happened in plain words and shows the button that helps. On macOS 27.2 with
DaVinci Resolve Studio 21.1.1 (its own Python 3.14.4): the way forward kit 14
of 14 against a stand-in NOLGIA (`tests/wayforward_mac.py`), and a grade of
two camera clips through the Grade window. On Windows with DaVinci Resolve
Studio 21.1.1 (December 20, 2026): the way forward kit, 15 of 15 against a
stand-in NOLGIA. The sentences for a computer that is offline at sign in
changed after that run and have been read on the Mac only.

0.3.8 (December 20, 2026): the grade work held since 0.3.6. `scenes` grades
each place on the timeline against its own hero in one call, with one approval
and one report. A clip whose level sits more than a stop from its hero's (or
from the median of its clips) is taken as shot in another light: its exposure
is kept and it is named for you, where 0.3.7 moved it. A skin reading sets a
level only when the clip's key agrees. `per_clip` gives a shot its own
exposure and balance trims, hue bands and sky in the same call, and
`balance_trim` trims a clip's white balance. `grain` (off unless asked) is
Fusion's own Film Grain under the whole grade; `"light"` is for Rec.709 clips
and is refused on log. A warm or cool cast between two shots of one scene is
now checked against the whole picture and mostly taken back. Fixed from 0.3.7:
the first grade of a DJI D-Log M clip with its maker's LUT left CST IN without
effect. Unit tests (691) on Python 3.9 and 3.14. Run in DaVinci Resolve Studio
21.1.1 on Windows 11 on made-up clips with a stand-in NOLGIA: scenes, a shot's
own settings, grain and the cast check (11 of 11: two scenes graded to their
own heroes under one approval, trims read back within 0.007 stop, grain at
strength 0.0100, light grain on an S-Log3 clip refused, a cast's spread
between shots from 0.518 stop to 0.018); then 0.3.7's own kits again: camera
detection (12 of 12, the D-Log M clip 0.90 levels from its LUT where 0.3.7 was
37.78 off), black bars (8 of 8), the exposure hint (12 of 12), output gamma
(13 of 13) and the reference match (18 of 18). The `fx` kit scored 10 of 13,
the same as 0.3.7: its made-up S-Log3 chart reads as not log. A clip's own hue
bands and sky, the exposure kept for another light, and scenes on log cameras
other than S-Log3 ran in unit tests only. Not run: a Mac, real camera footage,
Linux, Resolve versions other than 21.1.1, a person's Grade clips click, and
NOLGIA Agent driving this build in a live turn.

0.3.7 (December 19, 2026): the fixes and requests from a tester's call. CST IN
and CST OUT are now DaVinci Resolve's own Color Space Transform (`transform:
"native"`, the default; `"dctl"` keeps the DCTLs of 0.3.6), and CST OUT's
output gamma is Rec.709-A on macOS and Gamma 2.4 on Windows and Linux
(`output_gamma` to choose). NOLGIA Agent can put Resolve's Color Space
Transform on a node itself (`grade` action `fx`). The NOLGIA Grade window
shows a picture for every look and the look on the clip under the playhead,
both made with the grade's own transforms; it imports your own LUTs (a file,
several or a folder) and matches clips to reference pictures measured on this
computer (REF TONE and REF COLOR, after EXPOSURE). Before a grade, each clip's
camera is found, and NOLGIA asks about a clip it is not sure of. Black bars
are left out of every measurement. A clip 1.5 stops or more from middle gray
is named with the raise it would take, and nothing moves until you ask. The
NOLGIA window comes back when NOLGIA is chosen again. It says plainly when a
request is working, waiting for you, finished, failed or stopped, with one
sign and one word for each. It shows every group of the plugin's tools as
buttons, and its switches fold under Settings. Unit tests (579) on Python
3.9 and 3.14. Run in DaVinci Resolve Studio 21.1.1 on Windows 11, one kit per
change, each in a throwaway project with a stand-in NOLGIA: the window coming
back (14 of 14); native CST on a 144 patch chart against Resolve's own color
management (the output transform 0.00 of 255 apart, camera inputs 0.26 to 0.35
apart except F-Log2 C, up to 6.94 on one patch); the `fx` action (13 of 13);
look pictures and the clip preview (10 of 10 and 13 of 13, then 18 of 18
against Resolve's own stills, within 1 level away from edges); output gamma
(13 of 13); the request line (11 of 11); camera detection (12 of 12); your own
LUTs (16 of 17: NOLGIA's preview at 50% strength was 3 levels off in one color
where the test allows 2; Resolve's grade is not affected); the reference match
(18 of 18); the tools as buttons (13 of 13); the exposure hint (12 of 12);
black bars (8 of 8); the window's design (12 of 12). The finished picture
check's settled still and the settings lock ran in unit tests only. Not run: a
Mac, real camera footage, Linux, Resolve versions other than 21.1.1, and
NOLGIA Agent driving this build in a live turn.

0.3.6 (November 29, 2026): the film steps and the finished picture. `grade`
`apply` takes what a colourist adds under a film print look, each off unless
asked for: `exposure_trim`, saturation against luma (`luma_sat`), hue bands
(`hue_bands`), the vignette, a gradient only the sky takes (`sky`) and
halation, as DCTLs written from their settings on five new labelled nodes,
with an empty GRAIN node for your own grain. The version now has fourteen
nodes (eight before). Under a film print look CST IN for Rec.709 clips holds
the top of the range, so a clipped highlight no longer turns pure yellow under
the print, and `recipe: "film print"` fills the general settings of such a
grade. Last, the grade reads the picture it made against the scopes' table
(shadows, highlights, clipping, skin) and names the clips that sit outside it
in `finished_picture`; it only reports. The plugin makes no grain: `grain` is
refused with the reason. Unit tests (41 new in tests/test_grading.py) on
Python 3.9 and 3.14. Run in DaVinci Resolve Studio 21.1.1 on Windows 11 before
the tag, with this release's code (built before its version number changed, so
it answered as 0.3.5): on a three-clip Rec.709 timeline, after a person's
Grade clips click in the NOLGIA window, one `apply` with the film print
recipe, Resolve's own Rec709 Kodak 2383 D65 as the `lut`, an exposure trim,
two hue bands and a sky gradient graded the three clips in 5.3 seconds, each
with its fourteen nodes in a `NOLGIA grade` version (LUMA SAT, HUE, VIGNETTE,
SKY and HALATION on, SKIN and GRAIN empty, the top held in CST IN). Resolve's
stills of three frames against the same settings worked out outside Resolve
from its ungraded stills: 0.42 to 0.46 of 255 apart on average, 99 in 100
pixels within 1.5. `finished_picture` named one clip (highlights reaching 91%,
a little red clipped at black). `export` rendered the timeline's 121 frames to
H.264. `skin` with the film steps, `vignette` and `halation` at other values
than the recipe's, a camera log clip with the film steps, colour managed and
ACES projects were not run in Resolve for this release. Not yet on macOS.

0.3.5 (November 27, 2026): the grade leaves a shot as it was shot when its
white is too far off to trust. `grade` `apply` makes a colour move on its own
measurement only up to 0.6 stops between two channels, which covers a camera's
white balance drifting between the shots of one scene. Past that the clip
keeps its colour and its exposure (a matched clip still takes the hero's own
correction), still gets the eight nodes, and is named: `left_as_shot` on the
clip and on the answer, with a sentence for the person. `trust_white` with the
clip's number corrects it as measured when the palest bright thing in it
really is white or grey. Before, a close-up with nothing white or grey in it
was moved as far as the measurement said (on the scene below, 0.88 stops
toward blue and two stops brighter). The Grade workflow's text now offers a
wide shot as the hero, never an insert. Unit tests (four new in tests/test_grading.py) on Python 3.9 and 3.14,
and the engine's own measurement and correction run outside Resolve on stills
of a real three-shot Sony S-Log3 scene: two shots corrected as before, the
third left as shot. The node build did not change. Run in DaVinci Resolve
Studio 21.1.1 on Windows 11 after the tag, on that scene's S-Log3 clip with
the Kodak 2383 print look: `grade` `apply` corrected and matched two shots
and left the third as shot (its white 0.91 stops from the hero's), each clip
with its eight nodes in a `NOLGIA grade` version; switching the LOOK node
off and on gave back the identical still. Not yet on macOS.

0.3.4 (November 3, 2026): a green screen or keep-me result comes in with its
matte. Since nolgia-api #1423 such a render names the matte its composite used
(a grey MP4, white = the person); `import_asset` downloads it too and attaches
it to the clip as its clip matte, so on the Color page any node takes it as a
key (right-click the node > Add Matte). `with_matte: false` brings the clip in
alone. Unit tests against the mock API, and an e2e check (tests/e2e_resolve.py)
that reads the clip matte back with `GetClipMatteList`. Run in DaVinci Resolve
Studio 21.1.1 on Windows 11 against the mock API (33 of 33 e2e checks):
Resolve attached the matte and `GetClipMatteList` listed it. Not yet on macOS.

0.3.3 (November 3, 2026): the cost line under the chat says what a turn
typically costs on your model and the cap on a turn's own work ("about 120
credits a turn on your model, never more than 200 for its own work" on Claude
Opus 5.5, from nolgia-api #1378) instead of the flat minimum ("each turn from
70 credits"); the line has room for four lines. The shared core matches
NOLGIA for Blender 0.2.5. Unit tests against the mock API; not run in DaVinci
Resolve, and not yet on macOS.

0.3.2 (November 2, 2026): a clip NOLGIA keeps as the model's original. Since
nolgia-api #1363 an asset's download link is the file the model delivered. A
Seedance 2.5 720p original is H.264 High 4:4:4 in a QuickTime file, which
editors do not decode, so the plugin imports such a clip as its 8-bit H.264
copy; an HEVC 10-bit original (Seedance 2.5 1080p, every Topaz restore) is
imported as the model made it. Checked by the unit tests (the copy is fetched
for a 4:4:4 original, the original for HEVC 10-bit) and against the live API's
asset records; the import itself was not run in Resolve for this release, and
not yet on macOS.

0.3.1 (November 2, 2026): the film LUTs already on the computer. Run in
DaVinci Resolve Studio 21.1.1 on Windows 11: the list read from Resolve's LUT
folder (its Film Looks and the camera makers' LUTs that come with it) and from
a folder added with Add folder; Resolve's Rec709 Kodak 2383 D65 and Fujifilm
3513DI D65 and Sony's SLog3SGamut3.CineToCine+709 on three S-Log3 clips, and a
LUT from the added folder at 90% with Change look only; the strength DCTL on
the 2383 and 3513DI at 100% and 50% against a Python reading of the same
`.cube` on a 144 patch chart (mean difference 0.0005, max 0.0015, one saturated
patch 0.009); the new camera transforms (F-Log, F-Log2, F-Log2 C, D-Log,
N-Log) against Resolve's own colour management (within 0.0014); and a DCTL
pointing at a path with a bracket or a comma, which Resolve 21.1.1 stops on
with an error dialog (so NOLGIA refuses those paths). Not yet run on macOS or
Linux, and not yet against the real NOLGIA API (`lut`, `lut_input` and
`folders` for `nolgia_app_grade` are waiting for review).

0.3.0 (November 2, 2026): colour grading (the `grade` command and the NOLGIA
Grade window). Run in DaVinci Resolve Studio 21.1.1 on Windows 11 (Python
3.11 in Resolve's script runner, and Resolve's own Python 3.14 for scripts):
the camera transforms against Resolve's own colour management (a 144 patch
chart, all eight logs and ACEScct); every DCTL against its Python twin (within
0.0014); the node tree applied from a written still, read back by label and in
the Primaries palette; correction and matching on three S-Log3 clips made from
our own footage with a second camera's mistakes added (clip 1 a stop under and
cool, clip 2 half a stop over and green): clip 1's cast was found within 0.05
stop on every channel, clip 2's green within 0.02 stop (its red and blue moved
up to 0.1 stop more, where its whites differ from the hero's); the look library and the strength steps on the same clips; the
NOLGIA Grade window driven by window messages; and the agent path against the
mock API, with the request window approved by a click (window messages) after
its buttons came on. Unit tests (tests/test_grading.py). Not yet run on macOS
or Linux, and not yet against the real NOLGIA API (its `nolgia_app_grade` tool
is waiting for review).

0.2.10 (November 2, 2026): the chat shows work NOLGIA Agent finished in the
background as one grey line, "Background work finished. NOLGIA is reporting
what it produced.", never that row's own text, which is the Agent's
instructions and the raw output of the work (in NOLGIA for Blender it showed
the pod's shell commands, 2026-11-01). NOLGIA's API serves that line for every
plugin version since the same day. It also takes the shared core from NOLGIA
for Blender 0.2.4 (its fix for a Blender crash: this plugin passes the no-op
`NoQuiet`, so nothing waits here), where the network thread now waits for a
command without waking every 0.5 s. Unit tests (210, with the core compared to
nolgia-blender) and the mock API; not yet run in DaVinci Resolve itself, which
was recording another demo.

0.2.9 (October 30, 2026), from the owner's fifth Mac test, where Space in the
request window started Resolve's playback and the plugin then answered
nothing until it stopped: the session fell off NOLGIA's list, commands were
refused as not connected, and clicks made meanwhile were handled minutes
later (a Deny from 5 minutes before; one landed on Pause and switched NOLGIA
off). Measured first in Resolve Studio 21.1.1 on Windows 11: while a
timeline plays, every script call waits until it stops (a fresh connection
too); a plain Python thread beside a UIManager window ran not once in 20.6 s
of playback; and Resolve keeps every timer event and click meanwhile and
hands them over in order after the stop (22 s of playback: 440 timer events
and the click from its middle within 0.2 s), each stamped with when it
happened (`ev["when"]`, on Windows the clock of `time.monotonic()`). 0.2.9:

- keys stay in the NOLGIA windows (Settings);
- a click more than a second old never counts, by its own time; a press counts
  only if it was made after the request's buttons turned on; kept timer events
  do no work, so the window catches up at once; after a hold up the request's
  buttons look off again for a second;
- the keeper keeps the session live while Resolve plays (Known limits);
- a command read just after a hold up counts its time from the hold up's start,
  and one whose time ran out does not run.

Unit tests (tests/test_panel.py, tests/test_keeper.py, tests/test_runtime.py)
and Resolve Studio 21.1.1 on Windows 11 through window messages only, 0.2.8
against 0.2.9 with Ask before running code on and a `run` request showing
(results in the release notes). On macOS it waits for its re-test.

0.2.8 (October 30, 2026), reconnecting, the same change as nolgia-blender
0.2.3 in the shared core (from the owner's fourth Mac test, where After
Effects lost its connection while macOS showed another Space and was silent
for 5 minutes): the first network failure after a working connection is
tried again at once; after that, network failures wait at most 10 s
(NOLGIA's own 429 and 5xx still up to 60 s); a failed heartbeat's wait ends
as soon as a poll gets through; and a heartbeat that is due is also sent
each time a poll comes back, since a poll's answer is network input, which
wakes the app however slow its timers are. Unit tests (tests/test_reconnect.py,
with a relay that breaks every connection or refuses them for a while) and
Resolve Studio 21.1.1 on Windows 11 with the NOLGIA window minimized behind
that relay, through window messages only (results in the release notes). On
macOS it passed the owner's fifth Mac test (October 30, 2026): 10 minutes in
another Space, and back 3 to 11 seconds after a 120 second network cut.

0.2.7 (October 30, 2026), from the owner's fourth Mac test: 0.2.6 turned the
request window's buttons off for their first second, and Resolve then
delivers nothing for a click on them, so its "Ignored a click" line (which
also lacked the request) could never be written. 0.2.7 keeps the buttons on
but makes them look off for that second, asks Resolve for each button's
Pressed as well as its Clicked, and refuses (and logs, with the request and
why) a click that came before the buttons turned on or whose press did; it
also logs "Approval buttons on for request <id> at +1.0 s". Checked in
Resolve Studio 21.1.1 on Windows 11 with window messages posted to the
request window: a click 0.39 s after the window opened and a press at 0.3 s
released at 1.5 s were refused and logged with the request; Return and Space
answered nothing; a click 1.6 s after it opened was approved and logged. A
button with Events (Clicked, Pressed, Released) reported Pressed, Released
and Clicked for a click; a disabled button reported nothing. Unit tests and
the in-app test. On macOS it waits for its re-test.

0.2.6 (October 29, 2026), from the owner's third Mac test, where a DIT copy
request was approved about 3 s after the NOLGIA request window opened with
nobody clicking: the request window's buttons stay off for 1 s each time a
request shows (a press on a button that is off never becomes a click, even
if the release comes later), neither button is a default button or takes
keyboard focus, and an answer counts only for the request the buttons were
turned on for; every answer is logged with its request. Sizes in a DIT plan
read as the CLI writes them (601.5 KB, 9.3 MB, not "601500 bytes"). Checked in
Resolve Studio 21.1.1 on Windows 11, with real mouse and keyboard input and
with window messages posted to the request window, at its Copy and verify
button: 0.2.5 approved a click 0.3 s after the window opened and a press at
0.3 s released at 1.5 s (both ways), and Space once an earlier click had
left the reused button with keyboard focus (posted messages); 0.2.6 approved
none of these. Neither approved with the pointer resting on the button, a
press made before the window opened and released on the button, or Return.
0.2.6 approved a click 1.5 s after the window opened (posted messages, and
the in-app test's Run code click). Unit tests and the in-app test (12/12).
On macOS it waits for its re-test.

0.2.5 (October 29, 2026): the NOLGIA window finishes Resolve's quit only
when it closes less than 0.5 s after Resolve's new Untitled Project opens
(1.5 s in 0.2.4), reads the project on every tick, and logs the gap. Checked
in Resolve Studio 21.1.1 on Windows 11, deciding as on Windows and as on
macOS: quitting Resolve with the NOLGIA window open quit it both ways (gap
0.031 and 0.032 s); a new "Untitled Project" made by a script and the window
closed 0.61 s later left Resolve open (the log gives 0.610 s), closed at once
it quit Resolve deciding as on macOS (0.016 s) and left it open on Windows;
opening a saved project and closing the window at once, or closing only the
NOLGIA window, left it open. While Resolve saves the project on a quit the
window's ticks stop for about 1.6 s. Unit tests and the in-app test (12/12).
On macOS it waits for its re-test.

0.2.4 (October 29, 2026): the NOLGIA window finishes Resolve's quit only on
Resolve's own quit sequence (see Known limits); in 0.2.3 on macOS, closing
the NOLGIA window within 1.5 seconds of opening another project would have
quit Resolve too. Checked in Resolve Studio 21.1.1 on Windows 11, once as
the window decides on Windows and once as it decides on macOS (with
Resolve's windows not read): quitting Resolve with the NOLGIA window open
quit it both ways (the new Untitled Project opened 0.02 to 0.03 s before
the window closed), also from Resolve's own Untitled Project at start;
opening a saved project with a timeline and closing the NOLGIA window 0.5 s
later left Resolve open (the log says why); a new "Untitled Project" made
by a script and the window closed 3 s later left it open; on Windows also
at once. Unit tests and the in-app test (12/12). On macOS it waits for its
re-test.

0.2.3 (October 29, 2026), from the owner's second Mac test (of 0.2.2): when the
window is dragged shorter than its minimum, the chat's thread, the text box
and the Activity list give up height and scroll instead of the text box
covering the chat, and the height is put back on every tick (50 ms) instead
of every half second; the NOLGIA request window shows a plain-English plan (a
DIT copy, opening a project) as plain text and only code as Python. Checked
in Resolve Studio 21.1.1 on Windows 11 with the window's minimum lowered to
let it shrink as macOS does (to 628 px there): at every height from 780 down,
0.2.2's thread ran 23 px under the text box and 0.2.3's ended above it; the
height came back in one tick; the in-app test passed (12/12). Quitting
Resolve with the NOLGIA window open now quits it: with 0.2.2's window open,
closing Resolve's main window left Resolve running with no windows (still
after 60 s), and with no script running it quit in 7 s; with 0.2.3's window
open it quit in 8 s, and in 10 s with the NOLGIA window minimized, while
closing only the NOLGIA window, also right after opening another project,
left Resolve open.
On macOS it waits for its re-test.

0.2.2 on macOS 26.6.2 (Apple silicon) with DaVinci Resolve Studio 21.1.1, on
October 29, 2026 (the owner's second Mac test): installed over 0.2.1 with
install.sh; the sign in page named DaVinci Resolve and connected nothing
until Connect; the session carried the Mac's own name and macOS; info and
run commands; a DIT offload approved in the NOLGIA request window and
verified. One failure: dragged below its minimum, the window sat at 646 pt
for about 0.75 s before its height came back, and the text box covered the
chat meanwhile (fixed in 0.2.3).

0.2.1 on macOS 26.6.2 (Apple silicon) with DaVinci Resolve Studio 21.1.1, on
October 29, 2026: installed over 0.1.1 with install.sh, signed in, connected,
and a live NOLGIA Agent turn from the window's chat (it added the newest
NOLGIA clip to the timeline, 70 credits); Enter sends, the thread and
Activity scroll, Open this chat on nolgia.ai opens the browser.

0.2.1 (October 29, 2026): the chat says "Answer with a button below" only
when the Agent's question offers answers (a live turn on 0.2.0 ended with an
open question and the hint showed with no buttons under it). Unit tests.

0.2.0 (the NOLGIA Agent chat) on October 29, 2026, on Windows 11 with
DaVinci Resolve Studio 21.1.1 (build 10): the unit tests; the in-app test
against the mock API, which now also drives the chat in the window (its
first look, a turn working and its reply, a long thread, a question's answer
buttons, out of credits, Allow NOLGIA Agent off); and live NOLGIA Agent
turns against the real API, sent from the window's chat (one on the released
0.2.0: the Agent added a library clip to a new timeline, 70 credits).

Earlier versions:

Windows 11 with DaVinci Resolve Studio 21.1.1 (build 10), on October 5,
2026, against the mock API:

- headless (`NOLGIA.py --serve` under Resolve's own Python 3.14, Resolve open
  with External scripting set to Local): every command, in a throwaway
  project (`tests/e2e_resolve.py`, 31 checks);
- in the app: installed with `install.cmd`, the NOLGIA window run inside
  Resolve the way the Scripts menu runs it, commands run from the window,
  the request window's Run code button, closing the window
  (`tests/inapp_resolve.py`, 10 checks);
- by hand, on October 6, 2026, with External scripting left at None: NOLGIA
  appears at the top level of the Workspace > Scripts menu, choosing it opens
  the NOLGIA window, Sign in opens the browser and the codes match, and the
  connected session then answered `info` through NOLGIA's MCP server. So the
  External scripting preference is needed only to run the plugin from
  outside Resolve, not for the menu.

And against the real NOLGIA API (api.nolgia.ai) the same day, in a
throwaway project, headless and in the app: `info`, `run`, `preview`,
`import_asset` of library assets, of a list of them and of the
`kodak-portra-400` color preset applied to clips, `export` of a frame and
of a two second H.264 MP4, `save`, `open`; `status`, `info`, `run`,
`preview` and `export` went through NOLGIA's MCP server (mcp.nolgia.ai) as
an agent's would, the rest through `POST /bridge/commands`
(`tests/e2e_resolve.py --api prod`, 30 checks;
`tests/inapp_resolve.py --api prod`, 11 checks). Every asset the
runs made was deleted afterwards.

macOS 26.6 (Apple silicon) with DaVinci Resolve Studio 21.1.1 (build 10),
on October 7, 2026, against the mock API: `tests/e2e_resolve.py`
(32 checks) and `tests/inapp_resolve.py` (11 checks), which installs
the download with `install.sh` and runs the NOLGIA window inside the open
Resolve; and against the real API (31 checks headless, 12 in the app). The
in-app test also ran on the published `nolgia-resolve-0.1.0.zip` as a person
gets it: downloaded with the quarantine flag a browser sets, unzipped into
Downloads, installed with `sh ~/Downloads/nolgia-resolve-0.1.0/install.sh`
(11 checks against the mock API, 12 against the real one). Not yet run on
Linux.

DIT in 0.1.1 (the `dit` command kind running the NOLGIA CLI 0.3.1), on
October 15, 2026, against the real API through `POST /bridge/commands`:
on Windows 11 with DaVinci Resolve Studio 21.1.1, a dry-run plan, an
offload approved in the NOLGIA request window, `verify` of the shoot folder,
`inventory` and an import of the copies into a bin; on macOS 26.6.2 (Apple
silicon) with Resolve 21.1.1 and the published `nolgia-resolve-0.1.1.zip`
installed with `install.sh`, the same steps plus a `rename` dry run and
`report --verify`.

## Development

The plugin is standard library Python in
[`nolgia_resolve/`](nolgia_resolve/). Its `core/` is a copy
of the Blender plugin's [`core/`](https://github.com/nolgiainc/nolgia-blender/tree/main/core)
(nolgiainc/nolgia-blender), kept the same by
[`tests/test_core_copy.py`](tests/test_core_copy.py), which
lists the few places they may differ (the app's constants, the argument
checks, the app's name in messages): copy a fix made in one to the other.
The unit tests run with plain Python 3.8 or newer against stand-ins for
Resolve and its UIManager (which follow what Resolve 21.1.1 was seen to do)
and the mock API, including the macOS and Linux paths and installer with the
platform patched:

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
```

On threads: every Resolve call is made from the script's main thread, one
command at a time (the network threads never call Resolve). Simple read
calls from a background Python thread did work in Resolve 21.1.1, both from
ResolvePython and inside the app, but nothing documents the API as thread
safe. Inside the app, UIManager's `RunLoop()` holds Python's lock most of the
time, so the window's timer (every 50 ms, delivered to the dispatcher's
`On.Timeout`) sleeps a few milliseconds each tick to let the network threads
run.

The end-to-end test builds the download, starts Resolve without its window
(or uses the open one with `--use-running`), makes a throwaway project, runs
`NOLGIA.py --serve` under Resolve's own Python against the mock API, drives
every command through it, then deletes the project and the LUTs it
installed. The in-app test installs the download with its installer and runs
the NOLGIA window inside the open Resolve (through Fusion's `RunScript`, as
the Scripts menu does) against the mock API. Both need External scripting
set to Local. From WSL they use the Windows Resolve (paths through
`wslpath`, variables through `WSLENV`). On Windows, the bring back test runs
the window the same way, minimizes it, hides it and moves it off screen with
Win32, chooses NOLGIA again and reads the window back:

```sh
python3 tests/e2e_resolve.py
python3 tests/inapp_resolve.py
python3 tests/inapp_resolve.py --download ~/Downloads/nolgia-resolve-0.1.0   # a release, unzipped
python3 tests/bringback_resolve.py
```

Build the download (Python 3, standard library). Releases are tagged
`resolve-v<version>` with the zip attached as `nolgia-resolve-<version>.zip`.

```sh
python3 build.py      # dist/nolgia-resolve-0.1.1.zip
```

## This repository

| Path | What it holds |
|---|---|
| [`NOLGIA.py`](NOLGIA.py), [`nolgia_resolve/`](nolgia_resolve/), [`install/`](install/) | The script plugin and its installers |
| [`COMMANDS.md`](COMMANDS.md) | What each command takes and returns |
| [`build.py`](build.py) | Builds the download zip |
| [`tests/`](tests/) | Unit tests, the end-to-end test and the in-app test |
| [`presets/resolve/`](presets/resolve/) | The Film assistant workflows for DaVinci Resolve and the rules they share |
| [`tools/mock_bridge_server.py`](tools/mock_bridge_server.py) | An in-memory mock of the NOLGIA API that the tests run against |

The mock API is the same file in every NOLGIA plugin repository ([Blender](https://github.com/nolgiainc/nolgia-blender), [After Effects, Premiere Pro and Illustrator](https://github.com/nolgiainc/nolgia-adobe), [Photoshop](https://github.com/nolgiainc/nolgia-photoshop) and [DaVinci Resolve](https://github.com/nolgiainc/nolgia-resolve));
copy a change to it into the others.

This plugin used to live in the `resolve/` folder of
[nolgiainc/nolgia-plugins](https://github.com/nolgiainc/nolgia-plugins), with
the other NOLGIA plugins. On October 16, 2026 it moved here with its history,
its branches and its releases. The releases on nolgia-plugins stay where they
are, so links to them keep working. Issues and pull requests belong here.

## License

GPL-3.0-or-later ([`LICENSE`](LICENSE)).
