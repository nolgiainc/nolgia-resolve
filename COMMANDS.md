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
| `match` | the hero clip's number: the others' colour and level are matched to it; the hero keeps its own white unless `neutral_hero` |
| `exposure` | `auto` (default: `match` with a hero, else `even`), `match`, `even` (halfway to the clips' median, at most a stop) or `keep` |
| `reference` | with `apply` or `inspect`: the path of a picture on this computer, or a list of up to 12, for the grade to match on REF TONE and REF COLOR (see "Reference match" below). With `match`, the hero is matched and every clip gets the hero's match. Only in a project that is not color managed |
| `look` | a look's slug or name from the library, or `none` |
| `lut` | instead of `look` (0.3.1): a LUT on this computer, by the id, name or full path `looks` lists (`installed_with_resolve`, `your_luts`) |
| `lut_input` | what that LUT takes in: `auto` (default: what the person set under Made for in the Grade window, else read from its header, title or file name; Resolve's Film Looks take Cineon), or `cineon`, `rec709`, `dwg`, `acescct`, or a camera log above |
| `folders` | more folders of the person's LUTs to look in, up to 20 (0.3.1); the Grade window's **Import a folder** remembers them, and **Import a look** remembers single files |
| `strength` | 0 to 1, or a percent (60 is 60%); default 1 |
| `contrast`, `saturation` | Primaries Contrast (pivot at DaVinci Intermediate mid grey, 0.336) and Saturation; 1 is none |
| `skin` | the skin line node (default true) |
| `exposure_trim` | stops added on top of the exposure the correction sets (or on top of none with `correct: false`), -3 to 3; default 0. The correction is measured without it |
| `luma_sat` | saturation against luma: `{shadows, shadow_end, top, top_start, top_end}`; `shadows` is the saturation at black (1 is none), back to 1 by DI luma `shadow_end` (default 0.22); `top` the saturation at the top, fading in from DI luma `top_start` to `top_end` (defaults 0.50, 0.66). Give `shadows`, `top` or both |
| `hue_bands` | 1 to 4 bands, each `{centre, width, hue, sat, lum, cmin, cmax}`: a band of hues `centre` ± `width` degrees (default 30) on DaVinci Intermediate's B-Y / R-Y plane turns by `hue` degrees, takes `sat` times its saturation and `lum` stops; with `cmin` only colours stronger than that chroma, with `cmax` only weaker ones (each fades over 0.04). Near greys are left alone |
| `vignette` | stops at the corners, -2 to 1 (negative darkens), fading in from 45% of the half diagonal; default 0 (off) |
| `sky` | a gradient from the top edge that only the bright, pale part of the frame takes: `{stops, end, l0, l1, cmax, tint}`, `stops` at the top edge (default -0.4), gone by `end` of the height (0.55), only where DI luma rises from `l0` to `l1` (0.48 to 0.56) and chroma is under `cmax` (0.09); `tint` `[r, g, b]` stops on top (default none) |
| `halation` | 0 to 1 (default 0, off): light over 2 stops above grey bleeds red-orange around itself, in scene light, before the look |
| `hold_top` | with a film print look on Rec.709 clips, CST IN holds the top of the range (default true); false gives the plain CST IN |
| `recipe` | `film print`: fills the general settings of a film print grade (see "Film steps" below); needs `lut` with a LUT that takes Cineon log |
| `grain` | refused, with the reason: the plugin cannot make grain (see "Film steps") |
| `neutral_hero` | also take the hero's white to neutral |
| `trust_white` | clip numbers `[3]` whose own white the correction uses even when it is far from the others' (see "Left as shot" below) |
| `frames` | frames measured per clip, 1 to 5 (default 3) |

`apply`, `look` and `fx` change clips, so they wait in the NOLGIA window for the
person's **Grade clips** click (the request window's rules: buttons on after a
second, only a click made after that counts); with no window open they do not
run. `looks` and `inspect` only read.

**`apply`.** Each clip gets a new local color version, `NOLGIA grade` (then
`NOLGIA grade 2`, ...), so the person's own grade stays in the clip's Versions
menu. In it, through `Graph.ApplyGradeFromDRX`, sixteen labelled serial nodes
(the plugin finds them by label). A step that is not asked for is an empty
node with its label, as SKIN is with `skin: false`:

| Node | Holds |
|---|---|
| 01 CST IN | the camera log to DaVinci Wide Gamut / DaVinci Intermediate: DaVinci Resolve's own Color Space Transform, tone mapping DaVinci (see "CST IN and CST OUT"); with `transform: "dctl"` NOLGIA's DCTL, which gives the same picture as Resolve's own colour management with no tone mapping; for Rec.709 clips under a film print look, the DCTL with the top held (see "Film steps") |
| 02 BALANCE | white balance on the Offset wheel, per channel (a CDL offset in log) |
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
| 14 GRAIN | always empty: the place for grain added by hand, before the look |
| 15 LOOK | the look at its strength: a DCTL that applies the look's .cube with `DEFINE_LUT` and mixes it |
| 16 CST OUT | DaVinci Wide Gamut / Intermediate to Rec.709, Rec.709-A on macOS and Gamma 2.4 on Windows and Linux (`output_gamma`): DaVinci Resolve's own Color Space Transform, set as Resolve's own DaVinci output transform; NOLGIA's display DCTL (a filmic tone curve, exactly invertible) with `transform: "dctl"` and under a look that ends on a display picture |

White balance and exposure are measured on frames exported after CST IN, in
scene light: the white is the least saturated bright pixels; skin is found
after the white's cast is taken out; exposure follows the white, averaged with
skin when the two agree within half a stop. A second measurement after the
first pass corrects what is left. A clip of another shape than the timeline's
is measured without the black bars DaVinci Resolve puts around it. In a colour
managed or ACES project CST IN and CST OUT are left to Resolve and nothing is
measured; the look is the project's working space version.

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
fitted and every clip gets its two files. The clip is measured again with the
two nodes on: `reference_match` has `before` and `after` (black, mid and white
per channel and of luma, chroma per band, skin) and their `gap` from the
pictures (tone over luma's black, mid and white; chroma over the bands). A
picture DaVinci Resolve cannot read stops the grade before anything changes.
`inspect` with `reference` reads the pictures' numbers only. The command
kind `grade_ref` is `grade` with `reference`: NOLGIA's API sends it when
`reference` is given, so a plugin without the match refuses it instead of
grading without it. The Grade window's own grade sends `reference` in `grade`.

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
with nothing white or grey in it), no measurement tells the two apart, and a
move made on the wrong guess paints the shot. Such a clip keeps its colour and
its exposure (a matched clip still takes the hero's own correction), still gets
the labelled nodes, and is named: `left_as_shot` on the clip (`gap_stops`, `from`,
`would_have_moved_stops`) and `left_as_shot` on the answer (`clips`, and `say`,
a sentence for the person). The person balances it by eye on 02 BALANCE and 03
EXPOSURE; or, when the palest bright thing in the shot really is white or
grey, `trust_white` with the clip's number corrects it as measured.

**Dark or bright on its own.** The correction evens clips against each other
or matches them to a hero; it has no level of its own to aim at, so a lone
clip three stops under gets no move. The grade names such a clip instead and
moves nothing for it. Its level is the key the correction already measured
(the mid tones' geometric mean in scene light, after CST IN), moved by the
stops on its 03 EXPOSURE node (the correction's and `exposure_trim`), against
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
its own a clip's color is balanced to its own white, not to the hero's; with
`reference`, the level is read before 04 REF TONE. The NOLGIA Grade window
says the same on its status line. With `correct: false`, or in a color
managed project, nothing was measured and nothing is named. Each grade keeps
its clips' levels on this computer (`exposure-levels.json` in NOLGIA's
settings folder), by clip and color version, for `inspect`.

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
residual_after_first_pass, second_pass?, left_as_shot?, exposure_hint?,
finished_picture, nodes: [{node, label, lut}]}], left_as_shot?,
exposure_hint?: {clips, middle_gray, hint_stops, say}, finished_picture: {outside,
unread, say, table, trimmed?}, steps?: {on, held_top, exposure_trim_stops},
recipe?: {name, filled, grain}, reference?: {pictures, strength, numbers, each,
hero, matched, not_matched?, units, say}, note?, warning?}`; with `reference`
each clip also has `reference_match: {matched, fitted_on, tone_dctl,
color_dctl, before, after, gap_before, gap_after, capped?}`. `exposure_stops` is what
the correction set; `exposure_trim` is on top of it. A clip's own `cst_out`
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
steps are left empty, as SKIN is.

The answer's `steps` says which are on (`on`), whether CST IN held the top
(`held_top`) and `exposure_trim_stops`.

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

*Grain* is not made. The plugin can put a DCTL on a node only as its LUT,
and DaVinci Resolve gives a DCTL used as a LUT no frame number (its
`TIMELINE_FRAME_INDEX` is 1 on every frame; only the ResolveFX DCTL effect
gets the real one), so grain from it would stand still on every frame like
dirt on the lens. `grain` is refused with that sentence; the empty GRAIN node,
before LOOK, is where to add grain by hand so the print takes it as film
would.

*The film print recipe.* `recipe: "film print"`, with `lut` a film print
look, fills the general settings of a film print grade in golden hour
daylight, each still overridable by giving it: `contrast` 0.90 and
`saturation` 0.95 (under the look: the print adds its own), `luma_sat`
`{shadows: 0.75, shadow_end: 0.20, top: 0.85, top_start: 0.52, top_end:
0.68}`, `vignette` -0.25, `halation` 0.15 and `hold_top` true. Its grain
(0.003 in the preview it comes from) is not in it; the answer's `recipe`
says so (`{name, filled, grain}`). A shot's own settings, its exposure trim,
hue bands and sky, are always given. The grade it comes from, as one call (a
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
name); and the project's colour science. Scripting names a Resolve FX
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
