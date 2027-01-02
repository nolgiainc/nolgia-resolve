# NOLGIA for DaVinci Resolve: commands

The command contract of the NOLGIA plugin for DaVinci Resolve Studio
(app id `resolve`): what each command takes and returns. How to install and
use the plugin is in the [README](README.md).

Commands reach the plugin through the NOLGIA API (`POST /bridge/commands`
with `"app": "resolve"`, a `kind` and `args`) and the MCP tools built on it.
Every command answers `{status, result}` or `{status: "failed", error}`; a
failed `run` also carries `result: {value: null, stdout, stderr}`.

Frames count from 0 at the start of the timeline. `info` gives the
timeline's start timecode and start frame: Resolve's own scripting API
numbers frames from the start timecode (01:00:00:00 at 24 fps is frame
86400), so `run` code that calls Resolve directly uses those numbers.

## `info`

No arguments. Result:

```
{
  app: "resolve", app_version, product, studio,  // Resolve's GetVersionString, GetProductName, IsStudio
  page,                                           // media, cut, edit, fusion, color, fairlight, deliver (or photo)
  document: {name},                               // the open project's name
  project: {name, folder, database, width, height, fps,
            in_library: bool,                     // false for a project never saved with a name
            unsaved_changes: null,                // Resolve's scripting cannot tell
            changed_by_nolgia_since_save: bool, note} | null,
  timeline: {name, fps, width, height, start_timecode, start_frame, end_frame, duration_frames,
             current_timecode, current_frame,
             tracks: {video: [{index, name, items, enabled, locked}], audio: [...], subtitle: [...]},
             selected_clips: [{name, track: "V1", start_frame, end_frame}],
             clip_under_playhead: {name, track, start_frame, end_frame} | null,
             markers} | null,
  current_timecode,                               // null without a timeline
  timelines: [{name, current}],
  media_pool: {root, root_clips, current_bin, bins: [{name, clips, bins}]},
  render: {presets: [...], format_and_codec: {format, codec}, jobs, rendering}
}
```

## `run`

| Argument | |
|---|---|
| `language` | `"python"` (the default; anything else fails) |
| `code` | the Python to run |
| `timeout_seconds` | optional; the plugin also stops in time to report before the command expires |

The code sees `resolve`, `project_manager`, `project`, `media_pool`,
`timeline` (the current one, or `None`), `fusion` and `result`. Result:
`{value, stdout, stderr}`, where `value` is what the code put in `result`,
made JSON (Resolve objects become their names). A failure returns the
traceback in `error`. Each run starts afresh, at the top level of a module:
a NameError adds the names the run had (anything an earlier run defined is
gone), and `return` outside a function adds to set `result` instead. The code runs on the plugin's own thread, one command
at a time; `nolgia_resolve.disconnect()` and `nolgia_resolve.close_window()`
switch NOLGIA off from code.

## `preview`

| Argument | |
|---|---|
| `frame` | optional, from 0 at the start of the timeline |
| `timecode` | optional, instead of `frame`, e.g. `"01:00:05:12"` |
| `timeline` | optional timeline name (`camera` is accepted as the same thing: it is what the MCP preview tool calls it); default the current timeline |
| `width` | optional, 16 to 1920; default 1280, never wider than the timeline |

Default frame: the current one (Resolve has no playhead for scripts on the
Media and Fusion pages, so the plugin switches to the Edit page for the
moment it needs). Result: `{asset_id, width, height,
mime_type, timeline, frame, timecode}`. The still is uploaded to the NOLGIA
library: a PNG; when that would be over about 3.6 MB (too big for an agent
to see inline), Resolve's own JPEG of the frame if it has the size asked
for, else a PNG with fewer colour levels. The playhead and the current
timeline are put back.

## `import_asset`

Exactly one of:

| Argument | |
|---|---|
| `asset_id` | one asset from the NOLGIA library |
| `asset_ids` | several assets, a list of 1 to 100 ids, imported in this order |
| `project_id` | every ready video, image and audio asset of a NOLGIA project, oldest first (at most 200) |
| `color_preset` | a NOLGIA color preset by slug (`GET /color-presets`), e.g. `kodak-portra-400`, installed as a LUT |

and optionally:

| Argument | |
|---|---|
| `bin` | the media pool bin (under the top bin) to import into; made when missing; default `NOLGIA imports` |
| `append` | `true` to add the media to the end of the current timeline, in order (a new timeline named `NOLGIA timeline` when none is open, made from the clips) |
| `apply_to` | for a single LUT: `current` (the video clip under the playhead), `selected` (the clips selected in the timeline), `current_track` (every clip on the video track of the clip under the playhead) or `all` (every video clip in the timeline) |
| `node` | the grade node to set the LUT on, from 1; default 1 |
| `with_matte` | `false` to bring a green screen or keep-me result in without its matte (see below); default `true` |

Images, video and audio are imported into the bin. With `append`, each clip
goes after the timeline's last clip, whatever its track (that is how Resolve
21.1.1 appends), in the order given; Resolve leaves its playhead at the end.
A `.cube` file from the library (by name, type or content) and a color preset
are installed as LUTs instead: into a `NOLGIA` folder in the LUT folder
Resolve reads (on Windows `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\LUT`,
the folder for all users, which every user may write to; see the main README
for macOS and Linux), named after the preset or the file, then Resolve's LUT
list is refreshed. A color
preset replaces its own older copy; a library LUT never replaces another
file (it gets a number). 3D models are refused. With `project_id`, other
kinds of assets are skipped and listed in `skipped`.

A green screen or keep-me render's result names the matte its composite used
(`matte_layer_asset_id`, a grey MP4, white = the person). Unless `with_matte`
is `false`, that matte is downloaded too and attached to the clip as its clip
matte (`MediaStorage.AddClipMattesToMediaPool`): on the Color page it sits
under the clip in the Media Pool, and any node takes it as a key (right-click
the node > Add Matte), so the person can go over anything. The clip's entry
carries `matte` (`asset_id`, `path`, `clip_matte: true`). Where Resolve will
not attach it, the matte comes into the bin as its own clip (`clip_matte:
false`, its `name`). A matte that cannot be downloaded never fails the import
(`matte_error`).

Result for media:

```
{
  imported: [clip names, in order],
  asset_ids: [ids, in order],
  assets: [{asset_id, name, kind, path, already_in_bin?}],   // kind: image, video, audio or lut
  kind: "video" | "image" | "audio" | "mixed",
  bin,
  path,                                   // with a single asset only
  skipped?: [{asset_id, name, why}],      // project_id only
  appended?: {timeline, new_timeline, items: [{name, track: "V1" | "A1", start_frame, end_frame}]}
}
```

Result for a LUT (`color_preset`, or a single `.cube` asset):

```
{
  imported: [LUT name], kind: "lut", path, lut: "NOLGIA/Kodak Portra 400.cube",
  color_preset?, asset_ids?: [id],
  applied_to?: [{name, track, start_frame, end_frame}], not_applied?: [{..., why}], node?
}
```

`lut` is the path under the LUT folder (Resolve 21.1.1's own `GetLUT()` then
reports it as `NOLGIA\Kodak Portra 400.cube` on Windows). When `apply_to` is
given and no clip took the LUT, the command fails, with the result above (the
LUT stays installed). `current` and `current_track` need a video clip under
the playhead; on the Media and Fusion pages, which have no playhead for
scripts, the plugin switches to the Edit page for the moment it needs.

## `export`

| Argument | |
|---|---|
| `format` | `png` (one frame) or `mp4` (H.264, with the timeline's audio) |
| `frames` | optional: `"24"` or `"0-119"` (also `24`, `[0, 119]`, `{"start": 0, "end": 119}`); `png` default the current frame, `mp4` default the whole timeline |
| `filename` | optional; default the project's name |
| `timeline` | optional timeline name; default the current timeline |

Renders at the timeline's size and uploads the file. Result: `{asset_id,
format, filename, frames: [first, last], width, height, timeline}`, plus
`timecode` for `png`. Renders go to a temporary folder (never over a file of
yours) that is removed afterwards; the render job is removed from the render
queue, the Deliver page's settings, the page Resolve was on and the
playhead are put back (rendering opens the Deliver page and moves the
playhead).

## `save`

No arguments (a `path` is refused: Resolve keeps projects in its project
library). Saves the open project. Result: `{project, saved: true}`.

A project Resolve made itself (New Project, Untitled Project) is not in the
project library until it is saved with a name (`info` reports `in_library:
false`), and Resolve's `SaveProject()` on it opens the Save dialog, which
blocks every script until someone closes it. `save` refuses such a project
instead, with a message asking the person to save it once by hand (File >
Save Project).

## `open`

| Argument | |
|---|---|
| `project` | the project's name (`name` is accepted too) |
| `folder` | optional project folder path, e.g. `Clients/ACME`; default the current folder |

Result: `{project, folder}`, or `{project, already_open: true}`. Resolve's
scripting cannot tell whether the open project has unsaved changes, so with
the NOLGIA window open the person is asked first (Open project or Deny);
without a window it is refused only when NOLGIA itself changed the project
since it was last saved.

When the open project has never been saved (`in_library: false`): an empty
one (no timelines, clips or bins) is simply loaded over, which Resolve does
not question; one with content is refused in every mode, with a message to
save it with a name (File > Save Project) or close it by hand first, because
loading over it could make Resolve ask about saving it and a script cannot
close such a project (Resolve 21.1.1's `CloseProject()` answers False and
renames it).

`import_asset`, `preview` and `export` fail with a plain message while
Resolve shows only its Project Manager (no page open, `info` says `page:
null`); `open` works from that state.

## `sync`

Newer than 0.3.10. Needs DaVinci Resolve Studio 21.1.2 or later. Cameras and
recorders that lie anywhere on a timeline, each with its own sound, are lined
up by what they heard. It uses Resolve's own Auto Align Clips, runs on the
computer and costs no credits.

| Argument | |
|---|---|
| `action` | `"find"` (default: says where each clip belongs and changes nothing) or `"sync"` |
| `timeline` | optional timeline name; default the current timeline |
| `leave_tracks` | optional tracks that stay as they are, e.g. `["A4"]`; default the music and effects tracks, by their names or their clips' names; `[]` for none |

`sync` works on a copy named `<timeline> synced`, which is open afterwards.
The timeline itself is never changed. A camera's picture and its sound move
together, and so do the files a recorder wrote side by side. A clip whose
place is taken goes to the next free track, because Resolve cuts away what a
moved clip lands on. When a clip would start before the timeline does,
everything moves right. After the move every clip is read back: its track,
start, length and links. If one is not where it belongs, the copy is deleted
and the command fails.

Result: `{changed, timeline, copy?, reference, synced, say?, notes, clips:
[{name, tracks, start_seconds, status, moved_seconds?, to_tracks?, scene?,
why?}]}`. `status` is one of:

| `status` | |
|---|---|
| `reference` | the recording the others were lined up with |
| `synced` | found and placed |
| `check` | placed, and somebody has to look at the lips: `why` is `music` (it was performed to a song, and a chorus comes more than once) or `apart` (two comparisons did not agree) |
| `not_found` | its sound is in none of the others |
| `no_sound`, `off`, `short`, `locked`, `speed`, `left` | not compared: no sound, switched off, under 2.5 s, on a locked track, at another speed, or linked to a clip on a track that stays |

Recordings that share no sound with each other are separate scenes, and each
scene is lined up on its own. Resolve compares whole files. It does not say
how sure it is, whether a sound comes twice, or how far two clocks run apart
over an hour, and `notes` says so where it matters.

## `transcribe`

Newer than 0.3.10. Needs DaVinci Resolve Studio 21.1.1 or later. What people say
on a timeline, in the time of the timeline as it is cut, with Resolve's own
speech to text. It runs on the computer and costs no credits.

| Argument | |
|---|---|
| `timeline` | optional timeline name; default the current timeline |
| `language` | optional code such as `"en"`, `"es"` or `"ja"`; default what the project is set to |
| `words` | `true` adds every word with its times |
| `leave_tracks` | optional tracks not to listen to; default the music and effects tracks; `[]` for none |

Result: `{timeline, language, fps, speakers, words_heard, sentences:
[{start_seconds, end_seconds, start_frame, end_frame, speaker, text}],
words?, notes?}`. It transcribes a copy of the timeline and deletes the copy,
so a transcript somebody corrected by hand stays as it is. An answer over 1 MB
cannot be sent, and an hour of talk with `words` comes close. The word list is
then cut short, after it the sentences, and `notes` says at what time.

## `subtitles`

Newer than 0.3.10. Needs DaVinci Resolve Studio 21.1.2 or later. Captions on a
subtitle track of the timeline, free and on the computer.

| Argument | |
|---|---|
| `timeline`, `language`, `leave_tracks` | as for `transcribe` |
| `chars` | optional, 10 to 60 letters on a line; default 42, or 26 when the picture is taller than wide |
| `lines` | optional, 1 or 2; default 2 |
| `captions` | optional captions to lay instead of listening, such as a translation: `[{start_seconds, end_seconds, text}]` |

A caption ends where a sentence or a clause ends, stays up long enough to
read, and holds one speaker. This adds a track to the timeline itself and
changes nothing else on it. Resolve shows one subtitle track at a time, so a
track that was on is switched off, with its captions as they were. The track
is named `NOLGIA subtitles`, then `NOLGIA subtitles 2` and so on.

Result: `{changed, timeline, track, captions, language, srt_path, lines:
[{start_seconds, end_seconds, start_frame, end_frame, text}], say, notes?}`.
The same captions are saved as an SRT file in `Documents/NOLGIA
imports/Subtitles`.

## `scene_cuts`

Newer than 0.3.10. Needs DaVinci Resolve Studio 21.1.1 or later. Finds every
change of shot in a finished video, with Resolve's own scene cut detection,
free and on the computer.

| Argument | |
|---|---|
| `action` | `"find"` (default: lists the cuts and changes nothing) or `"cut"` |
| `timeline` | optional timeline name; default the current timeline |

`cut` keeps a copy named `<timeline> scene cuts` with a cut at each of them,
and opens it. Result: `{changed, timeline, copy?, cuts, shots, at: [{frame,
seconds, timecode, track}], say?}`.

## `grade`

Colour grading done by the plugin itself, in this Resolve (0.3.0 and newer):
colour management from the camera's log, white balance and exposure measured
from each clip, shot matching to a hero clip, and a look at a strength: from
NOLGIA's own film look library, or (0.3.1 and newer) a LUT already on this
computer, such as DaVinci Resolve's own Film Looks or the person's own LUTs. It
costs no NOLGIA credits.

| Argument | |
|---|---|
| `action` | `apply` (default), `look`, `looks`, `inspect` or `fx` (see "Resolve FX (`fx`)" below) |
| `clips` | `all` (default), `selected`, `current`, or clip numbers `[1, 3]` (1 is the first clip in timeline order, as the Color page numbers them) |
| `camera` | `auto` (default: each clip's own, see "Each clip's camera" below) or one camera for every clip: `slog3`, `slog3sg3`, `logc3`, `logc4`, `vlog`, `clog2`, `clog3`, `bmdfilm5`, `applelog`, `flog`, `flog2`, `flog2c`, `dlog`, `nlog` (0.3.1), `log3g10`, `dlogm`, `omlog400`, `rec709` |
| `cameras` | one clip's camera each, over `camera` and what NOLGIA finds: `{"5": "dlog"}` (clip number to camera) or `[{"clip": 5, "camera": "dlog"}]`; with `apply` and `fx`. A plugin older than this ignores it |
| `transform` | `native` (default): CST IN and CST OUT are DaVinci Resolve's own Color Space Transform (Resolve FX); `dctl`: NOLGIA's own DCTLs, as before. See "CST IN and CST OUT" below |
| `output_gamma` | CST OUT's output gamma: `auto` (default: Rec.709-A when DaVinci Resolve runs on macOS, Gamma 2.4 on Windows and Linux), `gamma 2.4` or `rec709-a`. Also with `fx` when it writes CST OUT. See "CST OUT's output gamma" below |
| `correct` | `apply`: measure and set white balance and exposure (default true) |
| `match` | the hero clip's number: the others' colour and level are matched to it; the hero keeps its own white unless `neutral_hero`. Not with `scenes` (each scene has its own) |
| `scenes` | `apply` only (0.3.8): up to 100 scenes, each `{"clips": [clip numbers], "match": its hero (optional), "correct": false (optional)}`, each corrected on its own in one call (see "Scenes" below). With no `clips`, the call grades the scenes' clips. Not with `reference` |
| `exposure` | `auto` (default: `match` with a hero, else `even`), `match`, `even` (halfway to the clips' median, at most a stop) or `keep`. With `auto` and `even` a clip whose level sits more than 1 stop from its hero's (or the median) keeps its exposure; `match`, when given, moves it all the same, up to 2 stops (see "Another light" below) |
| `reference` | with `apply` or `inspect`: the path of a picture on this computer, or a list of up to 12, for the grade to match on REF TONE and REF COLOR (see "Reference match" below). With `match`, the hero is matched and every clip gets the hero's match. Only in a project that is not color managed. Not with `scenes` |
| `look` | a look's slug or name from the library, or `none` |
| `lut` | instead of `look` (0.3.1): a LUT on this computer, by the id, name or full path `looks` lists (`installed_with_resolve`, `your_luts`) |
| `lut_input` | what that LUT takes in: `auto` (default: what the person set under Made for in the Grade window, else read from its header, title or file name; Resolve's Film Looks take Cineon), or `cineon`, `rec709`, `dwg`, `acescct`, or a camera log above |
| `folders` | more folders of the person's LUTs to look in, up to 20 (0.3.1); the Grade window's **Import a folder** remembers them, and **Import a look** remembers single files |
| `strength` | 0 to 1, or a percent (60 is 60%); default 1 |
| `contrast`, `saturation` | Primaries Contrast (pivot at DaVinci Intermediate mid grey, 0.336) and Saturation; 1 is none |
| `skin` | the skin line node (default true) |
| `exposure_trim` | stops added on top of the exposure the correction sets (or on top of none with `correct: false`), -3 to 3; default 0. The correction is measured without it |
| `balance_trim` | (0.3.8) `[r, g, b]` stops added on top of the balance the correction sets (or on top of none with `correct: false`), each -1 to 1; default none. The correction is measured without it |
| `luma_sat` | saturation against luma: `{shadows, shadow_end, top, top_start, top_end}`; `shadows` is the saturation at black (1 is none), back to 1 by DI luma `shadow_end` (default 0.22); `top` the saturation at the top, fading in from DI luma `top_start` to `top_end` (defaults 0.50, 0.66). Give `shadows`, `top` or both |
| `hue_bands` | 1 to 4 bands, each `{centre, width, hue, sat, lum, cmin, cmax}`: a band of hues `centre` ± `width` degrees (default 30) on DaVinci Intermediate's B-Y / R-Y plane turns by `hue` degrees, takes `sat` times its saturation and `lum` stops; with `cmin` only colours stronger than that chroma, with `cmax` only weaker ones (each fades over 0.04). Near greys are left alone |
| `vignette` | stops at the corners, -2 to 1 (negative darkens), fading in from 45% of the half diagonal; default 0 (off) |
| `sky` | a gradient from the top edge that only the bright, pale part of the frame takes: `{stops, end, l0, l1, cmax, tint}`, `stops` at the top edge (default -0.4), gone by `end` of the height (0.55), only where DI luma rises from `l0` to `l1` (0.48 to 0.56) and chroma is under `cmax` (0.09); `tint` `[r, g, b]` stops on top (default none) |
| `halation` | 0 to 1 (default 0, off): light over 2 stops above grey bleeds red-orange around itself, in scene light, before the look |
| `per_clip` | (0.3.8) a shot's own settings, clip by clip, in one call: an object keyed by clip number as the Color page numbers them (`{"2": {...}, "3": {...}}`), each entry one or more of `exposure_trim`, `balance_trim`, `hue_bands` and `sky`, in place of the call's own for that clip; up to 200 clips (see "A shot's own settings" below) |
| `hold_top` | with a film print look on Rec.709 clips, CST IN holds the top of the range (default true); false gives the plain CST IN |
| `recipe` | `film print`: fills the general settings of a film print grade (see "Film steps" below); needs `lut` with a LUT that takes Cineon log |
| `grain` | (0.3.8) grain made inside Resolve by Fusion's own Film Grain, under the grade, `apply` only: `"light"` (MasterStrength 0.0100, Rec.709 clips only), a number from 0.002 to 0.05 (Fusion's MasterStrength), or `false` (NOLGIA's grain taken off); not given, nothing about grain changes (see "Grain" below) |
| `neutral_hero` | also take the hero's white to neutral |
| `trust_white` | clip numbers `[3]` whose own white the correction uses even when it is far from the others' (see "Left as shot" below) |
| `frames` | frames measured per clip, 1 to 5 (default 3) |

`apply`, `look` and `fx` change clips, so they wait in the NOLGIA window for the
person's **Grade clips** click (the request window's rules: buttons on after a
second, only a click made after that counts); with no window open they do not
run. `looks` and `inspect` only read.

`grade` has other command kinds, each `grade` with the same arguments, the
same click and the same answer: `grade_lut` (0.3.1, see "A LUT on this
computer" below), `grade_fx` (0.3.7, `action: "fx"`, see "Resolve FX"),
`grade_ref` (0.3.7, `reference`, see "Reference match") and `grade_scenes`
(0.3.8). NOLGIA's API sends a call that has `scenes`, `per_clip`,
`balance_trim` or `grain` as `grade_scenes`, with `reference` or without,
because a plugin from 0.3.0 to 0.3.7 does not list that kind and the API
refuses the command before anything is queued, instead of an older plugin
grading the call without the fields it does not know (`scenes` with no
`clips` would grade every clip of the timeline as one group; 0.3.7 takes
`grade_ref`, so a call with `reference` and one of these fields must not go
as `grade_ref`). `grade`, `grade_lut` and `grade_ref` still take every field
when an agent sends them directly.

**`apply`.** Each clip gets a new local color version, `NOLGIA grade` (then
`NOLGIA grade 2`, ...), so the person's own grade stays in the clip's Versions
menu. In it, through `Graph.ApplyGradeFromDRX`, sixteen labelled serial nodes
(the plugin finds them by label). A step that is not asked for is an empty
node with its label, as SKIN is with `skin: false`:

| Node | Holds |
|---|---|
| 01 CST IN | the camera log to DaVinci Wide Gamut / DaVinci Intermediate: DaVinci Resolve's own Color Space Transform, tone mapping DaVinci (see "CST IN and CST OUT"); with `transform: "dctl"` NOLGIA's DCTL, which gives the same picture as Resolve's own colour management with no tone mapping; for Rec.709 clips under a film print look, the DCTL with the top held (see "Film steps") |
| 02 BALANCE | white balance on the Offset wheel, per channel (a CDL offset in log), with `balance_trim` on top |
| 03 EXPOSURE | exposure on the Offset wheel (one stop is 0.0733 in DaVinci Intermediate), with `exposure_trim` on top |
| 04 REF TONE | `reference`: the clip's black, mid and white per channel taken to the reference pictures' (a DCTL) |
| 05 REF COLOR | `reference`: the clip's color in shadows, mids and highlights taken to the reference pictures', luma kept (a DCTL) |
| 06 CONTRAST | Primaries Contrast and Pivot |
| 07 SAT | Primaries Saturation |
| 08 LUMA SAT | `luma_sat` (a DCTL) |
| 09 HUE | `hue_bands` (a DCTL) |
| 10 SKIN | the skin line DCTL (skin hues only) |
| 11 VIGNETTE | `vignette` (a DCTL) |
| 12 SKY | `sky` (a DCTL that reads the pixels around) |
| 13 HALATION | `halation` (a DCTL that reads the pixels around) |
| 14 GRAIN | always empty: the place for grain added by hand, before the look (`grain` is made under the grade, in a Fusion composition on the clip: see "Grain") |
| 15 LOOK | the look at its strength: a DCTL that applies the look's .cube with `DEFINE_LUT` and mixes it |
| 16 CST OUT | DaVinci Wide Gamut / Intermediate to Rec.709, Rec.709-A on macOS and Gamma 2.4 on Windows and Linux (`output_gamma`): DaVinci Resolve's own Color Space Transform, set as Resolve's own DaVinci output transform; NOLGIA's display DCTL (a filmic tone curve, exactly invertible) with `transform: "dctl"` and under a look that ends on a display picture |

White balance and exposure are measured on frames exported after CST IN, in
scene light: the white is the least saturated bright pixels; skin is found
after the white's cast is taken out; exposure follows the white, averaged with
skin when the two agree within half a stop. With no usable white, skin counts
only when the key (the mid tones' level) agrees with it within half a stop:
on a frame with no person in it, warm foliage or an orange vest passes the
skin test. When they disagree, the clip's exposure is kept and named in
every mode (see "Another light" below). When the frame is too dark for its
key (night), skin is the only reading: it is kept and named too, unless the
person gave `exposure: "match"`, which takes the skin reading as before,
clamped at 2 stops (a lamp lit face against a black night is a real shot). A
second measurement after the first pass corrects what is left. A clip of
another shape than the timeline's is measured without the black bars DaVinci
Resolve puts around it; every reading above (white, skin, key, the scenes'
own) is made on those same stills. In a colour managed or ACES project CST IN
and CST OUT are left to Resolve and nothing is measured; the look is the
project's working space version.

**The match.** A clip matched to its hero takes the colour move that its white
and skin ask for against the hero's, the two averaged (`matched_on.colour`:
`white+skin`, or `white` when one of the two clips has no skin). White and skin
pick their pixels by how they look, and a camera's warm or cool cast changes
which pixels look neutral, so on their own they see a third to all of such a
cast. So on the first pass a matched clip also has the whole picture as a
witness: four bands of brightness (8 to 20, 20 to 45, 45 to 70 and 70 to 97
percent of its pixels), the median colour of every pixel of each, against the
same bands of the hero. The whole picture is believed only when its bands ask
for one move within 0.3 stop and the clip is in its hero's light (its level
within 1 stop of the hero's by the white and by the key), and only with three
bands or more read in both. Believed and more than 0.3 stop from what white
and skin ask, its move goes on first, white and skin are read again on the same
frames with it on, and their move is added once (`matched_on.colour`: `the
whole picture, then white and skin`). Believed and agreeing within 0.3 stop, a
move past the bound below is made, since the cast is in every part of the
picture (`white and skin, and the whole picture says the same`). Where the
whole picture acted, `matched_on.whole_picture` gives `move_stops` (its move,
red, green, blue) and `bands_apart_stops` (how far its bands disagree).
Anywhere else (not believed, or agreeing with a move inside the bound), a clip
named in `trust_white`, the hero, a scene with no hero and the check after the
first pass: white and skin alone, exactly as before. Exposure is measured as
above either way. The frames' grids are the stills the clip is measured on,
black bars left out, kept in memory for the first pass only; no answer, log
line or file holds them. In DaVinci Resolve Studio 21.1.1 on Windows, a
made-up cool cast of 0.6 stop between two framings of one place was left at
0.52 stop by white and skin alone (0.3.7) and at 0.02 stop with the whole
picture; a third framing with no cast got the same move as in 0.3.7
(`tests/grade038_resolve.py`).

**Reference match (`reference`).** DaVinci Resolve reads each picture on
this computer: a bin and a timeline of their own, the picture graded with the
CST IN a Rec.709 clip gets in this grade (the exact inverse of its CST OUT),
exported as a 16-bit still and read in DaVinci Wide Gamut / Intermediate;
then they are deleted and the person's timeline, playhead, bin and page are
put back. Nothing is uploaded. Bars around a picture of another shape than the
timeline are left out. Several pictures are one sample, each weighted the
same. After BALANCE and EXPOSURE are set (and checked), each clip is measured
as corrected and the match is fitted: REF TONE takes each channel's 2nd, 50th
and 98th percentile (black, mid, white) to the pictures' with a monotone curve;
REF COLOR takes the chroma (b - y, r - y) mean and spread in three luma bands
(the pictures' own thirds) to theirs with a 2 x 2 map per band, luma kept, and
pulls the clip's skin to their skin when both have skin. Moves are held: two
stops a point, slopes 0.33 to 3, spreads x0.5 to x2, chroma means 0.08, skin
0.04. Each node is a DCTL in NOLGIA Grade/Steps with its numbers in its header
(one line is the fit as JSON) and `strength` in it. With `match`, the hero is
fitted and every clip gets its two files. A clip with its own settings
(`per_clip`) keeps them under the match: its trims, hue bands and sky are on
when it is measured and when the two nodes are laid. The clip is measured again with the
two nodes on: `reference_match` has `before` and `after` (black, mid and white
per channel and of luma, chroma per band, skin) and their `gap` from the
pictures (tone over luma's black, mid and white; chroma over the bands). A
picture DaVinci Resolve cannot read stops the grade before anything changes.
`inspect` with `reference` reads the pictures' numbers only. The command
kind `grade_ref` is `grade` with `reference`: NOLGIA's API sends it when
`reference` is given, so a plugin without the match refuses it instead of
grading without it. The Grade window's own grade sends `reference` in `grade`.
`reference` does not go with `scenes`: the match is fitted on one hero and
given to every clip, and scenes give each place its own hero, so the call is
refused before anything changes; grade each scene in its own call, its clips
as `clips`, its hero as `match`. A call with `reference` and `per_clip`,
`balance_trim` or `grain` is sent as `grade_scenes` (0.3.8), so a 0.3.7
plugin refuses it instead of grading without those fields.

**CST IN and CST OUT (`transform`).** By default both are DaVinci Resolve's
own Color Space Transform (Resolve FX), written into the .drx as Resolve
writes it, so the person can open the node and read or change every setting.
They are set so the two together give the picture Resolve's own color
management gives with its DaVinci tone mapping in and out, at its 1000 nit
working luminance:

- CST IN: the camera's color space and gamma in, DaVinci Wide Gamut and
  DaVinci Intermediate out, tone mapping DaVinci, Max. Output 1000 nits. For
  S-Log3 this is exactly Resolve's own input transform (0.00 levels apart on a
  144 patch chart, in 8-bit levels). Against the plugin's DCTL it is within
  0.7 levels below DaVinci Intermediate 0.40 and within 1.75 up to the 90%
  white (0.50); above, the tone mapping rolls the highlights off (up to 36
  levels on the chart's brightest S-Log3 patch). For F-Log, whose top is below
  1000 nits, Resolve's own input transform leaves the picture as it is and
  the Color Space Transform lifts the top toward 1000 nits (up to 8.5 levels).
- CST OUT: DaVinci Wide Gamut and DaVinci Intermediate in, Rec.709 and Gamma
  2.4 out, tone mapping DaVinci from Max. Input 1000 nits, Apply Forward
  OOTF, no gamut mapping. This is exactly Resolve's own output transform
  (0.00 levels apart on every patch). On macOS the output gamma is Rec.709-A
  (below).
- A Rec.709 clip comes in through CST OUT's exact inverse (Apply Inverse
  OOTF, Max. Output 1000 nits): an untouched grade gives the clip back within
  0.35 levels, the precision of the stills.

Against the DCTL path of 0.3.6, the finished picture of an S-Log3 chart
differs by up to 13 levels on greys (5 on average) and more on saturated
colors (49 on average, up to 158 on the chart's most saturated patches):
NOLGIA's display rendering has its own filmic curve and gamut compression,
Resolve's has neither. The names each camera is written under, and every
number, are in `docs/resolve-fx.md`.

Two cases keep NOLGIA's DCTL, each for a stated reason:

- CST OUT under a look that ends on a display picture: a print, reversal,
  process, black and white or creative look, or a LUT on this computer whose
  input is not DaVinci Wide Gamut or ACEScct (a camera LUT to Rec.709, a
  Rec.709 look). Such a look comes back to DaVinci Wide Gamut through the
  inverse of NOLGIA's display rendering, so only that rendering shows it as it
  was made. The result's `cst_out` says `why`. Negative looks are scene
  referred and work with the Color Space Transform.
- CST IN for a Rec.709 clip when CST OUT is the DCTL: the clip goes in through
  the inverse of the same rendering, so an untouched grade gives the clip
  back; under a film print look that is the variant with the top held.

**CST OUT's output gamma (`output_gamma`).** It follows the system DaVinci
Resolve runs on, as a colorist who tested the plugin sets it: Rec.709-A on
macOS, Gamma 2.4 on Windows (and on Linux), unless `output_gamma` asks for one (`gamma 2.4` or `rec709-a`; the Grade window's
**Output gamma**). Rec.709-A is the same light as Gamma 2.4, encoded with
gamma 1.961 as Resolve's own Color Space Transform encodes it: each code
value is the Gamma 2.4 one raised to 2.4 / 1.961. NOLGIA's display DCTL has a
Rec.709-A file too (`CST OUT/DWG to Rec.709-A (NOLGIA display).dctl`), so a
look that ends on a display picture gets the same output gamma as every other
grade. A Rec.709 clip still comes in at Gamma 2.4, which is how its file is
encoded; under a Rec.709-A CST OUT it comes back as the same light, encoded
for Rec.709-A. The answer's `output_gamma` says which was used (`used`) and
why (`chosen_by`: `asked`, or the default on the system), and the Grade
window's status line says it too. The finished picture is read as the Gamma
2.4 code values of the same light, which are the table's terms. In a color
managed project Resolve's own color management sets the output gamma and the
answer's `note` says `output_gamma` was not used. The numbers are in
`docs/resolve-fx.md`.

`transform: "dctl"` gives NOLGIA's DCTLs for both nodes, as in 0.3.6. A clip
graded before keeps its DCTL nodes: nothing but a new grade changes them, and
`look` on such a clip only changes its LOOK node. `look` setting a display
look on a clip whose CST OUT is the Color Space Transform says so in `say`:
the look is on, but shows as made only after grading the clip again with it.

**Left as shot.** The correction makes a colour move on its own only up to 0.6
stops between two channels, which covers a camera's white balance drifting
between shots of one scene. Past that the "white" it measured is as likely the
scene's own colour as a camera's mistake (the ground in late sun, a close-up
with nothing white or grey in it), and a move made on the wrong guess paints
the shot. Only the whole picture tells the two apart, for a matched clip where
it is believed (see "The match"): a cast in every band is a camera's and is
corrected; warmth in the bright things alone, the darks and mids where the
hero's are, is not believed and the clip is left as shot. Otherwise no
measurement tells them apart. Such a clip keeps its colour and its exposure (a
matched clip still takes the hero's own correction), still gets the labelled
nodes, and is named: `left_as_shot` on the clip (`gap_stops`, `from`,
`would_have_moved_stops`) and `left_as_shot` on the answer (`clips`, and `say`,
a sentence for the person). A clip left as shot after the whole picture's move
was tried also has `whole_picture_matched` true: its white still sat
`gap_stops` from the hero's with the rest of the picture matched, and the
sentence says so; `would_have_moved_stops` is then the whole move and white
and skin's together. The person balances it by eye on 02 BALANCE and 03
EXPOSURE; or, when the palest bright thing in the shot really is white or
grey, `trust_white` with the clip's number corrects it as measured.

**Dark or bright on its own.** The correction evens clips against each other
or matches them to a hero; it has no level of its own to aim at, so a lone
clip three stops under gets no move. The grade names such a clip instead and
moves nothing for it. Its level is the key the correction already measured
(the mid tones' geometric mean in scene light, after CST IN), moved by the
stops on its 03 EXPOSURE node (the correction's and `exposure_trim`, the
clip's own with `per_clip`), against
middle gray (0.18 in scene light, 0.336 in DaVinci Intermediate). That node is
an Offset in DaVinci Intermediate, which doubles scene light plus 0.0075 per
stop, so in the shadows a stop of trim raises the key by more than a stop: a
clip two stops under reaches middle gray with a trim of 1.8. At 1.5 stops
or more either way, the clip gets `exposure_hint`: `stops` (negative is
dark), `about` ("about 2 stops dark", one decimal at most), `key`, `say` and
`grade_with`, the arguments that bring it to middle gray: `{clips: [n],
exposure: "keep", exposure_trim}`. `exposure_trim` goes on every clip of a
call, so that call grades the one clip on its own, and with `exposure: "keep"`
the trim counts from the clip as shot; the trim stops at 3 stops either way (`trim_cut`),
and `say` names the rest for the 03 EXPOSURE node by hand. The answer's own
`exposure_hint` holds `clips`, `middle_gray`, `hint_stops` and `say`: one line
per clip (ten at most) and a note that a night scene or a bright beach can sit
there on purpose, so the raise is the person's word. With `match`, graded on
its own a clip's color is balanced to its own white, not to the hero's (with
`scenes`, its scene's hero's); with
`reference`, the level is read before 04 REF TONE. The NOLGIA Grade window
says the same on its status line. With `correct: false`, or in a color
managed project, nothing was measured and nothing is named. Each grade keeps
its clips' levels on this computer (`exposure-levels.json` in NOLGIA's
settings folder), by clip and color version, for `inspect`.

**Another light: exposure kept.** The correction makes a level move on its
own only up to 1 stop, which covers a camera's exposure drifting between
shots of one scene, a cloud, a wider framing. Past that the clip is as likely
shot in another light (a dark forest against a sunlit one, a snow field
against a face in the shade) as badly exposed, and lifting a dark scene to a
bright one washes it out. So with `exposure: "auto"` and a hero, such a clip
keeps its exposure; its colour is still matched when it is within its own
trust (above). With no hero (`auto` or `even`), a clip more than 1 stop from
the median of its clips (its scene's, with `scenes`) is kept, not pulled.
`exposure: "match"`, given by the person, makes the move all the same,
clamped at 2 stops. The check after the first pass leaves a kept exposure
alone. The clip is named: `exposure_kept` on the clip (`why`: `another
light`; `gap_stops`, `side` (`under` or `over`), `from` (the clip it was
compared with, or the median) and `would_have_moved_stops`), its
`matched_on.exposure` says it, and `exposure_kept` on the answer (`clips`,
and `say`, a sentence for the person: the clip sits so many stops under or
over clip H, is taken as shot in another light, and `exposure: "match"`
forces the move). A clip whose readings of its level disagree (above) is
named the same way, with `why` `the readings disagree` (and `skin_stops`,
`key_stops`), kept whatever `exposure` says, or `the skin reading alone, and
the frame too dark for its key to confirm it` (and `skin_stops`), kept with
`auto` and `even`, its `say` adding that `exposure: "match"` takes the skin
reading all the same; with `exposure: "match"` that clip is moved on its skin
reading.

**One rule for a clip's level.** A clip's level is read against two things,
and each figure says what it counts from: against its hero (or the median of
its clips, its scene's with `scenes`), more than 1 stop apart is taken as
another light and the exposure is kept (`exposure_kept`); against middle gray
(0.18), 1.5 stops or more is named dark or bright (`exposure_hint`). Neither
moves a level on its own. A clip that is both gets one sentence with both
figures and both ways to move it (`exposure: "match"` to its hero's level, or
the `grade_with` that takes it to middle gray): its `exposure_hint.say` is
that sentence, its `exposure_hint.kept` says why it was kept, and the
answer's `exposure_kept.say` and `exposure_hint.say` each hold it once. The
Grade window's status line names a kept clip too, and a clip that is both
once.

**The finished picture (0.3.6).** Last, the grade reads what it made, as a colourist
checks a grade on the scopes before calling it done: the same frames it
measured (no extra frames), exported with every node on, so the Rec.709
picture CST OUT makes, what the viewer shows. It reads them against the table
of NOLGIA's colour standard for the final picture and says what sits outside
it. It only reports: it moves no wheel and switches no node. Each clip's
`finished_picture` holds `read`, `frames`, `points` (the grid points read,
160 x 90 a frame, all frames pooled), `waveform` (luma percentiles in % of the
range: `p0.1` the bottom, `p1`, `p5` the shadows, `p50` the middle, `p95` and
`p99` the highlights, `p99.9` the top), `rows`, `outside` (the names of the
rows outside the table) and, when one is, `say`: one sentence for the person.
Each row has a `value` and a `status`: `inside`; `outside`, with `by` (how
far, in the row's unit) and for some rows `side` (`under` or `over`);
`reported` (shown, never flagged: the parade and saturation); or `not_read`,
with `why`.

| Row | `value` and the rest | The table |
|---|---|---|
| `shadows` | where the darkest 5% of the frame sit, in % of the range | about 5 to 10% above black; flagged under 3% or over 15% |
| `highlights` | the % of the frame over 90%; `reach`, where the brightest 1% start | stop under about 90%; the top tenth is for the sun, lamps, windows and speculars, about 2% of the frame at most |
| `clipping` | the most of any channel's pixels at its very bottom or top (at or under 1/255 of the range, at or over 254/255), in %; `channels`, `[at black, at white]` per channel; `pixels`, how many were counted: every pixel of the frames, since the grid is too coarse for 0.1% | none unless meant: at most 0.1% |
| `parade` | `tops` and `bottoms`, each channel's 99.5th and 0.5th percentile (red, green, blue); `tops_apart`, `bottoms_apart` | a neutral object is level across red, green and blue. `reported` only, never flagged: the check cannot find a neutral object in a frame, and on a whole frame warm light that was meant, a coloured thing or a look's own tint parts the channels. Tops apart with level bottoms is light or a coloured thing in the frame; apart at the bottoms too is colour reaching into the blacks |
| `skin` | skin highlights, the 90th percentile of the skin's level; `median`, `points`, `share` (% of the points), `hue_off_skin_line_deg` (a guide, not a rule) | about 50 to 75% (one official source) |
| `saturation` | `mean` and `p95` of (max - min) / max | no row: `reported` |

Skin is read at the points the grade's own measurement took as skin (found by
colour after CST IN, with the white's cast taken out; the plugin has no face
finder), so sand, wood or a tan wall can pass for it. With `correct: false`
nothing was measured, and `skin` is `not_read`. The answer's own
`finished_picture` holds `outside` and `unread` (clip numbers), `say` (the
clips' sentences, ten at most, and that these are flags for the person to look
at, never targets: a night scene, a bright window, a backlit face or a look can
sit outside the table on purpose) and `table` (what each row reads, in words).
When Resolve exports no frame, or the still cannot be read, that clip's
`finished_picture` is `{read: false, why}` and the grade succeeds all the same.
In a colour managed or ACES project nothing is read: Resolve's own output
transform makes the display picture there. When an answer would pass the 1 MB
NOLGIA takes, each clip keeps only `{read, outside}` and the answer's
`finished_picture` says `trimmed`. `look` does not read the finished picture.

Result: `{project, timeline, color_science, hero, look, strength, lut_folder,
seconds, cost, clips: [{clip, name, camera, camera_found_by, camera_sure,
camera_label?, camera_maker?, camera_model?, camera_measured?, cst_in,
cst_in_why?, cst_out?, version,
your_version, balance_stops: [r, g, b], exposure_stops, matched_on, measured,
residual_after_first_pass, second_pass?, left_as_shot?, exposure_kept?,
exposure_hint?, scene?, hero?, exposure_trim_stops?, balance_trim_stops?,
steps_on?, grain?, finished_picture, nodes: [{node, label, lut}]}],
left_as_shot?, exposure_kept?: {clips, say}, exposure_hint?: {clips,
middle_gray, hint_stops, say}, scenes?: [{scene, clips, hero, correct,
matched, kept, left_as_shot, not_measured?, in_no_scene?}], finished_picture:
{outside, unread, say, table, trimmed?}, steps?: {on, held_top,
exposure_trim_stops, balance_trim_stops?, per_clip?}, recipe?: {name, filled,
grain}, grain?, reference?: {pictures, strength, numbers, each, hero, matched,
not_matched?, units, say}, note?, warning?}` (`grain`: see "Grain" below);
with `reference` each clip also has `reference_match: {matched, fitted_on,
tone_dctl, color_dctl, before, after, gap_before, gap_after, capped?}`.
`exposure_stops` and `balance_stops` are what the correction set;
`exposure_trim` and `balance_trim` are on top of them. A clip's own `cst_out`
is there when it differs from the answer's (a camera that comes in through its
maker's LUT). When `camera` is `auto` and NOLGIA is not sure of a clip's
camera, it changes nothing and fails with `result: {needs_camera: [{clip,
name, camera, camera_found_by, camera_sure, camera_choices, camera_ask,
camera_measured?, camera_unmapped?}], choices: [...]}`: ask the person about
those clips, with `camera_ask`, and send it again with `cameras`. When a
clip's camera needs its maker's LUT and there is none on the computer, it
changes nothing and fails with `result: {needs_lut: "dlogm", clips: [...]}`.

**Each clip's camera.** With `camera: "auto"`, NOLGIA reads each clip's
camera before it grades, in this order, and says how it found it
(`camera_found_by`) and whether it is sure (`camera_sure`):

1. DaVinci Resolve's clip properties, all of them (Camera Type, Camera
   Manufacturer, Gamma Notes, Color Space Notes and the rest). A log named
   in the camera's own properties is sure; one in a name or a note a person
   typed (Clip Name, Comments, Keywords) is a hint the picture must confirm.
2. The file's own metadata, read from its MP4 or QuickTime boxes without
   reading its media (4 MB at most): the make and model, Apple's metadata
   keys, and Sony's NonRealTimeMeta XML, whose CaptureGammaEquation and
   CaptureColorPrimaries name the log and the gamut.
3. A Sony sidecar XML next to the clip (C0001M01.XML).
4. The file name: a camera's pattern (`DJI_0001.MP4`, `C0001.MP4`,
   `A001C002`, `.braw`, `.R3D`) names the maker, never the log.
5. The picture, when nothing names the log: three frames of the clip as
   recorded, measured for what a log recording has (blacks lifted off the
   floor, a top well under the range, little color for its contrast). The
   rule and its thresholds are in docs/camera-detect.md; what it cannot
   tell, it calls unclear. A clip with a grade is measured in its new
   version, every node empty, and only when the grade runs: `inspect`
   changes nothing, so it says such a clip was not measured.

The answer is sure when the camera's own metadata names its log, or when the
picture measures clearly and leaves one camera: not log, or log from a maker
with one log NOLGIA maps (RED's Log3G10), or a model taken to record one (a
DJI Osmo: D-Log M). Anything else asks instead of guessing,
for example a DJI clip with no log in its metadata whose picture is log: D-Log
M or D-Log.

**A log DaVinci Resolve's Color Space Transform does not have.** DJI D-Log M
(`dlogm`) and OM System OM-Log400 (`omlog400`) are not in Resolve 21.1.1's
Color Space Transform. Their CST IN is a NOLGIA DCTL that points at the
maker's own conversion LUT on the computer (Resolve's LUT folder first, then
the person's folders; a conversion LUT names Rec.709 or BT.709) and takes its
Rec.709 picture back to DaVinci Wide Gamut / Intermediate through the exact
inverse of NOLGIA's display rendering. That clip's CST OUT is then that
rendering, so the clip shows as the maker's LUT makes it, and its result says
why (`cst_in_why`, `cst_out.why`). Resolve installs OM System's OM-Log400 to
BT.709 LUT; DJI's D-Log M LUT comes from DJI. NOLGIA never copies a maker's
LUT. A log neither has (Sony S-Log2, Leica L-Log, Samsung Log, Canon Log,
REDlogFilm, HLG, PQ) is refused by name.

**Film steps (0.3.6; optional, between SAT and LOOK).** A plugin older than
0.3.6 does not know these fields: it grades without them, with eight nodes
and no `steps` in its answer. What a colourist adds under
a film print look, in the order they work, each off unless asked: saturation
against luma (`luma_sat`), hue bands (`hue_bands`), the vignette
(`vignette`), the sky (`sky`) and halation (`halation`). Each is a DCTL the
plugin writes from its settings into `NOLGIA Grade/Steps` (Resolve's scripting
cannot set a DCTL's values, so other settings make another file; a file stays
for the clips that use it), working in DaVinci Wide Gamut / Intermediate. SKY
and HALATION read the pixels around each pixel: one pass of a DCTL cannot run
a true Gaussian blur that wide for a sane cost, so each reads a fixed set of
points that sample a Gaussian, in opposite pairs, and averages them. SKY
softens its qualifier over 24 points (sigma 6 px at 1080 lines, scaled to the
frame); HALATION reads 32 points at sigma 0.4% of the frame width and 48 at
three times that: about 75 and 240 texture reads a pixel. In ACES projects the
steps are left empty, as SKIN is, and so are a clip's own hue bands and sky
from `per_clip` (its trims are set).

The answer's `steps` says which are on (`on`, a step on for any clip),
whether CST IN held the top (`held_top`) and `exposure_trim_stops`, and when
they are given `balance_trim_stops` and `per_clip` (the clips with settings of
their own).

*The top held.* CST IN for Rec.709 footage is otherwise the exact inverse of
CST OUT, so a clipped channel (display 255, a backlit rim of hair) comes back
at +6.5 stops while the other two stay near grey, and the gamut step's inverse
throws the lowest channel below zero; a print look fed Cineon log turns that
pixel pure yellow. So when the look is a LUT that takes Cineon log (a film
print look, such as Resolve's own Rec709 Kodak 2383 D65) and the clip is
Rec.709, CST IN is `CST IN/Rec.709 top held (NOLGIA display).dctl`: each
channel above 1.8 stops over 18% grey is folded (slope 0.2 far above it, one
stop of soft knee, so display white lands near +3.5 stops), then the gamut
step's inverse, and nothing below zero in linear light. Under the fold it is
the plain CST IN, except that a saturated colour the plain inverse takes below
zero in linear Rec.709 comes in at zero there. Every other grade (a camera
log, NOLGIA's own looks, a Rec.709 or working space LUT, no look) keeps the
plain transforms, so an untouched grade still gives the clip back unchanged.
`hold_top: false` turns it off.

*Grain* is not made on a node. The plugin can put a DCTL on a node only as
its LUT, and DaVinci Resolve gives a DCTL used as a LUT no frame number (its
`TIMELINE_FRAME_INDEX` is 1 on every frame; only the ResolveFX DCTL effect
gets the real one), so grain from it would stand still on every frame like
dirt on the lens. Node 14 GRAIN stays empty, before LOOK, for grain a person
adds by hand. `grain` makes it inside Resolve instead, with Fusion's own Film
Grain:

*Grain (`grain`, 0.3.8, sent by NOLGIA's API as `grade_scenes`; plugins 0.3.6
and 0.3.7 refuse that kind, and older plugins do not know it).* On each clip the grade grades,
the plugin adds a Fusion composition named `NOLGIA grain` holding Fusion's
Film Grain as the tool `NolgiaGrain`, wired MediaIn1 > NolgiaGrain >
MediaOut1, sets it and reads every input back. The Fusion page feeds the Color
page, so the grain sits under the whole grade, not after the look: the grade
shapes it, and its strength in the finished picture depends on the grade and
on the camera. It is on the clip, outside its color versions, so the clip's
other versions show it too. Node 14 stays empty.

| `grain` | |
|---|---|
| `"light"` | MasterStrength 0.0100: measured in DaVinci Resolve Studio 21.1.1 on a Rec.709 take under the film print grade (the call below), where it matches the light grain of the approved preview of that grade. In Resolve's render it is 1.09 to 1.15 times that preview's grain on a flat sky, a white shirt and a road, lighter in the blacks (Film Grain's log processing), close to monochrome, different on every frame, and it moves no level. Rec.709 clips only (see below) |
| a number, 0.002 to 0.05 | Fusion's MasterStrength as given, for a person who knows what they want, on any clip. The grain is linear in it (measured from 0.006 to 0.016) |
| `false`, `0`, `"off"`, `"none"` | NOLGIA's grain taken off each clip the call grades that has it |
| not given (`null`, `""`) | nothing about grain is done, read or said: the call grades, asks and answers exactly as without the field, and NOLGIA's grain from an earlier grade stays as it is |

`grain` goes with `apply` only (a `false` or `0` on another action is
nothing, as before). Film Grain's other inputs are set to what they were when
the light grain was measured: MasterXSize 1.0, MasterRoughness 0.15,
MasterOffset 0.01, Monochrome 1 and LogProcessing 1. (`Strength` is not one of
its inputs: Fusion takes a value for it and does nothing, so every input is
read back after it is set.)

*Only for Rec.709 clips, `"light"`.* On a camera log clip the grain goes in
before CST IN, which enlarges it by an amount nobody has measured, so
`"light"` is refused there, with one sentence that says so and asks for a
number, before anything changes: when the call is checked if `camera` is a
log, or, with `camera: "auto"`, naming the clips once their cameras are found
(see "Each clip's camera"; a new version made to read a clip's camera is taken
back, as when the camera read asks).
In a colour managed project a clip whose camera the plugin cannot tell counts
as not Rec.709. A number is always allowed, and the request window then says
that on a log clip CST IN enlarges it.

*A later grade.* A grade adds a new color version and never changes what an
earlier one made, and the composition sits on the clip, outside every
version. So leaving `grain` out leaves NOLGIA's grain as it is, and only
`grain: false` takes it off (as `look: "none"` is the one way to switch LOOK
off). A clip that has NOLGIA's grain gets the new strength in the same
composition, never a second one.

*Whose composition.* NOLGIA's is found by its name and its tools together:
named `NOLGIA grain` and holding exactly MediaIn1, NolgiaGrain (Film Grain)
and MediaOut1. A clip with any other Fusion composition (the person's own
work, a Fusion title, or NOLGIA's renamed or with a tool added) is the
person's: it is left exactly as it is, with no grain, and named by number in
the request window (the plugin reads the clips' compositions, and changes
nothing, before it asks) and in the answer. `false` takes off only NOLGIA's;
when Resolve keeps that composition, its grain is passed through (off)
instead. The person's one Grade clips click covers the grain with the rest of
the grade.

*When it is made, and when it fails.* The grain goes on after every node is
set, the shots' own trims and the reference match included, on every clip
the call grades (every scene's clips, with `scenes`), so the correction and
the reference match are measured as before, and
before the finished picture is read, so `finished_picture` reads the picture
with it. A Fusion call that fails on one clip is that clip's and never fails
the grade: the composition the plugin added is taken off again. A read-back
that differs from what was set is a failure too, and that clip's grain is
taken off rather than left at a strength nobody asked for.

*The answer.* Each clip's `grain`: `{done, composition?, strength?,
passed_through?, inputs?, theirs?, why?, differs?, left?}`, where `done` is
`added`, `updated`, `left as it is`, `taken off`, `passed through`, `nothing to
take off` or `failed` (with `why`, `differs`, `{input: {asked, read}}` when a
read-back differs, and `left`, what of NOLGIA's is on the clip after it); and
the answer's own `grain`: `{asked, strength, how, grain_node, added, updated,
left, failed, say}` (with `false`: `taken_off`, `passed_through` and `failed`).
`inspect` gives each clip's `grain`: `{read, compositions, ours, strength?,
passed_through?, inputs?, theirs?}`.

*Run in Resolve.* In DaVinci Resolve Studio 21.1.1 on Windows (`-nogui`, the
click taken as given), `grain: "light"` on a made-up Rec.709 clip added the
composition `NOLGIA grain` (MediaIn1, NolgiaGrain, MediaOut1), and Resolve's
own scripting and `inspect` both read MasterStrength 0.0100 back; GRAIN stayed
empty and the finished picture was read. `"light"` with an S-Log3 clip in the
call was refused with the sentence above and changed nothing
(`tests/grade038_resolve.py`). It was not run under a person's click.

*A web copy erases it.* At 1280x720, crf 24 and 4000k the light grain is gone
from the sky and what is left on a shirt and a road stands still (two frames
in a row correlate 0.96); at 1080p and crf 12 it holds. Judge it at full size.

None of this was run in DaVinci Resolve under a person's click. The Fusion
calls that add the composition, put the tool in it, wire it, set and read
its inputs and pass it through were run by script, with nobody's hands, in a
window-less Resolve Studio 21.1.1 on a copy of a Rec.709 timeline;
`GetFusionCompNameList`, `GetFusionCompByName`, `RenameFusionCompByName` and
`DeleteFusionCompByName` (in Resolve's scripting API) were not. The plugin's
own code is checked against stand-ins of Resolve's Fusion objects in the unit
tests (`tests/test_grading_grain.py`).

*The film print recipe.* `recipe: "film print"`, with `lut` a film print
look, fills the general settings of a film print grade in golden hour
daylight, each still overridable by giving it: `contrast` 0.90 and
`saturation` 0.95 (under the look: the print adds its own), `luma_sat`
`{shadows: 0.75, shadow_end: 0.20, top: 0.85, top_start: 0.52, top_end:
0.68}`, `vignette` -0.25, `halation` 0.15 and `hold_top` true. Its grain
(0.003 in the preview it comes from) is not in it; the answer's `recipe`
says so (`{name, filled, grain}`). A shot's own settings, its exposure and
balance trims, hue bands and sky, are always given (clip by clip with
`per_clip`, below). The grade it comes from, as one call (a
Rec.709 take, measured correction off, as in the preview it comes from):

```json
{"action": "apply", "clips": "all", "camera": "rec709", "correct": false, "skin": false,
 "lut": "Rec709 Kodak 2383 D65", "recipe": "film print", "exposure_trim": 0.3,
 "hue_bands": [{"centre": 161, "width": 12, "hue": 5, "sat": 0.9, "cmax": 0.13},
               {"centre": 116, "width": 13, "hue": -3, "sat": 1.25, "lum": 0.18}],
 "sky": {"stops": -0.6, "end": 0.66, "l0": 0.47, "l1": 0.55, "tint": [-0.24, -0.04, 0.2]}}
```

`skin: false` because that grade has no skin line step (the first band does
the separating); the recipe leaves SKIN as it is. The first band keeps a warm
ground (sand) apart from skin: it turns it 5 degrees toward yellow and takes a
tenth of its saturation, only where its chroma is under 0.13. The second keeps
a red prop red under the print, which turns red toward oxblood. The sky
darkens 0.6 stop at the top edge with a cool tint. None of this was run in
DaVinci Resolve yet: the maths is checked against the preview it was made
from (Python twins of every DCTL, in the tests), not on Resolve's GPU.

*A shot's own settings (`per_clip`, 0.3.8).* A colourist grades a scene under
one look and then trims it shot by shot. `per_clip` lets one call, and so one
Grade clips click, do both: for each clip that needs them it holds that shot's
own `exposure_trim`, `balance_trim`, `hue_bands` and `sky`, keyed by the
clip's number as the Color page numbers them (`"2"` or `2`). A value given for
a clip replaces the call's own for that clip only; `hue_bands: []`, `sky:
false`, `exposure_trim: 0` and `balance_trim: [0, 0, 0]` mean none on that
clip even when the call has one. Each value is checked as the call's own is.
The look and the general settings (`luma_sat`, `vignette`, `halation`,
`contrast`, `saturation`, `strength`) stay one per call. It is refused, with a
sentence that names the clip, for a clip the call does not grade (the hero of
`match` is graded too), any other field, an empty entry, and more than 200
clips. Each clip is still measured, and checked after the first pass, with no
trim on; its trims go on last. A clip with its own hue bands or sky gets its
own DCTL in `NOLGIA Grade/Steps`, and a clip graded earlier keeps pointing at
its own file. Before the click the NOLGIA window says every clip's own
settings, a line a clip; clips with the same settings share a line only when
the lines would not fit what the window shows. An example, a three clip scene
shot on S-Log3: the wide hero (clip 1) with a sky gradient, a close-up (clip
2) a third of a stop up with a little blue taken out, and a second wide (clip
3) with neither:

```json
{"action": "apply", "clips": [1, 2, 3], "match": 1, "camera": "slog3",
 "lut": "Rec709 Kodak 2383 D65", "recipe": "film print",
 "per_clip": {"1": {"sky": {"stops": -0.6, "end": 0.66, "tint": [-0.24, -0.04, 0.2]}},
              "2": {"exposure_trim": 0.3, "balance_trim": [0.04, 0, -0.06]}}}
```

The window then has these two lines under "A shot's own settings, in place of
the ones above for that clip only:": "Clip 1: its own sky gradient (-0.60
stop)." and "Clip 2: exposure trim +0.30 stop, balance trim R +0.04 G 0 B
-0.06 stop." Each clip's result says what it got: `exposure_trim_stops` and
`balance_trim_stops` when not zero, and `steps_on`, the optional nodes on for
that clip; the answer's `steps.per_clip` lists the clips with settings of
their own. These keys are given when the call has `per_clip` or
`balance_trim`, and they are kept when a long answer is cut. With neither, a
call grades and answers exactly as 0.3.7 does. In DaVinci Resolve Studio
21.1.1 on Windows, on made-up S-Log3 clips (`tests/grade038_resolve.py`), the
call's `balance_trim` and a clip's own `balance_trim` and `exposure_trim` read
back from Resolve's stills on 02 BALANCE and 03 EXPOSURE within 0.01 stop of
what was asked, and CST IN did not move. A clip's own hue bands and sky are
checked against the stand-in Resolve of the unit tests only.

*Scenes (`scenes`, 0.3.8).* A colourist matches the shots of one place and one
light to a hero of that place, never a dark forest to a sunlit snow field.
`scenes` lets one call, and so one Grade clips click and one answer, do that
for every place on the timeline: a list of up to 100 scenes, each `{"clips":
[clip numbers], "match": its hero, "correct": false}`, `match` and `correct`
optional. Each scene is corrected as its own group: its clips are matched to
its own hero; with no `match` each clip's white goes to neutral and its level
is evened among the scene's own clips (the median is the scene's, not the
call's); `correct: false` leaves that scene's balance and exposure as shot and
measures nothing in it, while the look and the other steps still apply. A
scene without `correct` takes the call's. The check after the first pass
settles each clip on its own scene's hero. `exposure`, `trust_white`,
`neutral_hero`, the look and the general settings stay one per call, and
`per_clip`, `balance_trim` and `grain` work as they do without scenes. With no
`clips` the call grades the scenes' clips; when it gives `clips`, every
scene's clips must be among them, and the call's clips that no scene names are
one more scene with no hero. It is refused, with a sentence that names the
scene or the clip, for a clip in two scenes, a scene's `match` that is not one
of its own clips, `scenes` with the call's own `match` (give each scene its
own), `scenes` with `reference` (grade each scene in its own call, its hero as
`match`), an empty scene, any other field in a scene, more than 100 scenes, and a
scene clip the call does not grade. An example, a timeline with three places:
a dark forest (clips 1 and 2, hero 1), a sunlit snow field (clips 3 to 6, hero
5) and a low sun shot that is its own light (clip 7), left as shot under the
same look:

```json
{"action": "apply", "camera": "rec709", "lut": "Rec709 Kodak 2383 D65", "recipe": "film print",
 "scenes": [{"clips": [1, 2], "match": 1},
            {"clips": [3, 4, 5, 6], "match": 5},
            {"clips": [7], "correct": false}]}
```

Before the click the NOLGIA window says every scene, a line a scene: "Scene 1,
clips 1 and 2: matched to clip 1, its hero.", "Scene 2, clips 3, 4, 5 and 6:
matched to clip 5, its hero." and "Scene 3, clip 7: balance and exposure left
as shot, as asked; the look and the other steps still apply." Each
clip's result says its `scene` (counted from 1) and, when its scene has one,
its `hero`; the answer's `scenes` lists each scene with its `clips`, `hero`,
`correct` and how many of its clips were `matched` (corrected: to the hero, or
with no hero to neutral and the scene's median), `kept` (their exposure kept,
their colour corrected) and `left_as_shot`, with `not_measured` when some
could not be measured and `in_no_scene` on the scene made of the call's clips
that no scene named. The answer's `hero` is null. These keys are kept when a
long answer is cut. In DaVinci Resolve Studio 21.1.1 on Windows, one
`grade_scenes` call graded two made-up places (three clips, and two clips two
stops darker) each to its own hero, with one approval request and one answer;
the darker place's hero stayed 2.0 stops under the other's
(`tests/grade038_resolve.py`). It is also checked against the stand-in
Resolve of the unit tests and, offline, on the cached measurements of a 17
clip film.

*All of it in one apply.* The call above with `"per_clip": {"2":
{"exposure_trim": 0.3}, "5": {"sky": {}}}` and `"grain": "light"` (NOLGIA's
API sends it as `grade_scenes`) grades the three places with one Grade clips
click: clip 2 a third of a stop up, the snow hero (clip 5) with its own sky
gradient at the defaults (-0.4 stop), and the light grain on all seven clips.
Before the click the window says the clips, the colour management, every
scene, what happens to a white too far off and to a level in another light,
the recipe and its settings, the shots' own settings, the look, the new
version, the grain and the finished picture's check, in that order
(`tests/test_grading_whole_call.py` pins every line). The answer has each
clip's `scene`, `hero`, trims, `steps_on`, `grain` and `finished_picture`, and
the call's `scenes`, `steps.per_clip`, `grain` and `finished_picture`.

**`look`.** Sets another look or LUT (or strength) on the LOOK node of clips
NOLGIA graded, found by its label, leaving every other node as it is; `none`
switches the node off. Result: `{look, user_lut, strength, lut, changed,
skipped}`.

**A LUT on this computer (`lut`, 0.3.1).** The command kind `grade_lut` is
`grade` with the same arguments; NOLGIA's API sends `grade_lut` when `lut`,
`lut_input` or `folders` is given, so a 0.3.0 plugin (which does not have the
kind) refuses it instead of grading without the LUT. NOLGIA never copies, ships or
changes the file: it writes a small DCTL in `NOLGIA Grade/LUTs at strength`
that points at the file (`DEFINE_LUT` with its full path), takes the clip from
DaVinci Wide Gamut / Intermediate to what the LUT takes in (Cineon for
Resolve's Film Looks, a camera log, Rec.709 through CST OUT, or the working
space as it is), applies it, brings a display-referred result back through
CST OUT's exact inverse, and mixes it at `strength`. Checked in Resolve 21.1.1
on its own Rec709 Kodak 2383 D65 and Fujifilm 3513DI D65 at 100% and 50%: a
144-patch chart matches a Python reading of the same file to 0.0015 (one
saturated patch 0.009). It refuses, by name: a file whose path has a bracket,
comma, semicolon or quote (Resolve stops on such a DCTL with an error dialog
that holds it until someone clicks OK); a LUT for a log NOLGIA has no transform
for (D-Log M, Log3G10, L-Log, OM-Log, HLG, PQ, the older Blackmagic Film); in a
colour managed project, a LUT that is not for the working space; in ACES, one
not for ACEScct. DCI-P3 versions of the Film Looks are not listed.

**`looks`.** The library (`slug`, `name`, `family`, `description`,
`emulates`) with `names_note` (the stock and camera names line), the cameras;
`installed_with_resolve` (the LUTs that come with Resolve, under Resolve's own
names) and `your_luts` (the person's own: any other LUT in Resolve's LUT
folders, in `folders`, and the looks and folders the person imported in the
Grade window), each `{id, name, group, folder, input, input_found_by, output,
path}`. `input_found_by` says how the input is known: `its header`, `its
title`, `its file name`, an assumption, or the person's own choice under Made
for. A LUT the person imported has `imported` (`file` or `folder`); a LUT they
removed from the list is not listed. Then `official_free_luts`: the makers' own
free LUT pages (Fujifilm, ARRI, Panasonic, RED, Nikon), links only, with
`official_note`.

**`inspect`.** Per clip: the camera and how it was found, whether NOLGIA is
sure (`camera_sure`, and `camera_ask` with `camera_choices` when it is not),
what CST IN would be for it (`camera_cst_in`), the current color
version and its nodes (label, LUT, tools, and `fx`: the Resolve FX on it, by
name), and its Fusion compositions with NOLGIA's grain read back (`grain`, see
"Grain"); and the project's colour science. Scripting names a Resolve FX
(`GetToolsInNode`) but cannot read its settings, so for up to 10 clips a call
that have one, inspect grabs a gallery still of the clip, exports it as .drx,
deletes the still and decodes the clip's grade from the file: each node with
a Resolve FX gets `fx_settings` (for the Color Space Transform, the plain
names below), and the clip gets `conversions` (the nodes that convert into the
working space, out of it, or between two other spaces) and
`double_conversion`. `fx_note` on the answer says how the settings were read.
A clip whose current color version a NOLGIA grade made on this computer has
`exposure_hint` when that grade named it (see "Dark or bright on its own"),
with `from` saying which grade; the answer then has `exposure_hint` too.
inspect measures nothing for it and changes nothing: scripting cannot read
whether a node is on, so it reads the level that grade kept, and a change
made by hand since is not seen.

**Resolve FX (`fx`).** The command kind `grade_fx` is `grade` with `action:
"fx"`: it puts DaVinci Resolve's own Color Space Transform on a node of each
clip's grade, which Resolve's scripting cannot do (it cannot add a node or set
a Resolve FX). NOLGIA's API sends `grade_fx` for it, so a plugin without it
refuses the kind instead of the action.

| Argument | |
|---|---|
| `fx` | `Color Space Transform` (also `cst`), the one Resolve FX NOLGIA has mapped; any other is refused with that list |
| `place` | `cst_in`, `cst_out`, `cst_in_and_out` (that node or both, in place of what is there) or `after` (a new node after the node labelled `after`) |
| `after`, `label` | with `place: "after"`: the label to put it after, and the new node's label (default `CST`, up to 32 characters) |
| `settings` | the transform's settings by name: `input_color_space`, `output_color_space` (`davinci_wide_gamut`, `rec709`, `rec2020`, `sgamut3cine`, `sgamut3`, `awg3`, `awg4`, `vgamut`, `cinema_gamut`, `bmd_wide_gamut`, `fgamut_c`, `dgamut`, `rwg`), `input_gamma`, `output_gamma` (`davinci_intermediate`, `gamma_2_4`, `rec709_a`, `slog3`, `logc3`, `logc4`, `vlog`, `clog2`, `clog3`, `bmdfilm5`, `applelog`, `flog`, `flog2`, `dlog`, `nlog`, `log3g10`), `tone_mapping` (`davinci`, `none`), `gamut_mapping` (`none`, `saturation_compression`), `max_input_nits`, `max_output_nits` (1 to 10000), `forward_ootf`, `inverse_ootf` |
| `camera`, `cameras` | the log CST IN converts from, for every clip or one clip each, when NOLGIA is not sure. A clip that comes in through its maker's LUT (`dlogm`, `omlog400`) is refused here: `apply` puts that LUT on CST IN |
| `clips` | as for `apply` |

What it does, clip by clip:
- A clip whose current version has NOLGIA's labelled nodes (one CST IN, one
  CST OUT) keeps them as they are: NOLGIA reads the grade back from a gallery
  still exported as .drx, every node with its own values, and writes it again
  with the change. A clip with no NOLGIA grade gets NOLGIA's sixteen labelled
  nodes, empty but for CST IN and CST OUT.
- `cst_in_and_out` puts NOLGIA's own settings for the clip's camera on both
  (the same as a new `apply` makes). `cst_in` and `cst_out` keep that node's
  own settings when it already has the Color Space Transform, else NOLGIA's,
  and change what `settings` names; CST IN must still convert into DaVinci
  Wide Gamut / Intermediate and CST OUT out of it. The camera for CST IN is
  `cameras` for that clip, else `camera`, else the camera of NOLGIA's DCTL on
  CST IN, else the clip's own ("Each clip's camera"), its picture measured
  when the clip has no grade.
- A NOLGIA DCTL on a replaced node is taken off; the node's other values
  (its wheels, its key) stay. So a clip never converts twice.
- `after` writes all four of the input and output color space and gamma it is
  given; whatever else is not given Resolve sets itself (`left_to_resolve`).
- In a new color version (`NOLGIA grade 2`, ...). The nodes are read back from
  Resolve: same labels, no LUT on a replaced node, Resolve's Color Space
  Transform on it. Anything else puts the clip back on its earlier version and
  deletes the new one (the clip is in `skipped` with why).
- Refused, by name: a colour managed or ACES project for `cst_in`, `cst_out`
  and `cst_in_and_out` (Resolve converts the clip itself); a label not found or
  found twice; a node tree that is not one row of serial nodes.

Result: `{fx, place, settings, changed, skipped, say?, after?, label?,
left_to_resolve?}`; per clip in `changed`: `version`, `your_version`, `from`,
`changed` (each node's `was` and `now`), `nodes` (as read back), `conversions`
and `double_conversion`. `say` names a Rec.709 clip with only one side
swapped (its CST IN is the exact inverse of its CST OUT), a LOOK made to show
through NOLGIA's display DCTL under Resolve's own CST OUT, and a clip that now
converts more than once.

The files live in `NOLGIA Grade` in Resolve's LUT folder (`CST IN`, `CST OUT`,
`Corrections`, `Looks/<family>`, `Looks ACEScct/<family>`), written by the
plugin when first needed: each look as a 33 point `.cube` and its strengths as
small `.dctl` files at 10% steps; `LUTs at strength` holds the DCTLs that point
at LUTs on this computer.
