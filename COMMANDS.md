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
traceback in `error`. The code runs on the plugin's own thread, one command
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
| `action` | `apply` (default), `look`, `looks` or `inspect` |
| `clips` | `all` (default), `selected`, `current`, or clip numbers `[1, 3]` (1 is the first clip in timeline order, as the Color page numbers them) |
| `camera` | `auto` (default: the clip's metadata, a Sony sidecar XML or the file name) or `slog3`, `logc3`, `logc4`, `vlog`, `clog2`, `clog3`, `bmdfilm5`, `applelog`, `flog`, `flog2`, `flog2c`, `dlog`, `nlog` (0.3.1), `rec709` |
| `correct` | `apply`: measure and set white balance and exposure (default true) |
| `match` | the hero clip's number: the others' colour and level are matched to it; the hero keeps its own white unless `neutral_hero` |
| `exposure` | `auto` (default: `match` with a hero, else `even`), `match`, `even` (halfway to the clips' median, at most a stop) or `keep` |
| `look` | one of NOLGIA film looks by its id or name as `looks` lists it under `film_looks` (`kodak-vision3-250d`, or the name), a look's slug or name from NOLGIA's own library, or `none`; a word that names a film stock both have (`Vision3 250D`) is decided when the grade runs (below) |
| `film_look` | instead of `look`: one of NOLGIA film looks by its id, that look only (the Grade window sends it) |
| `lut` | instead of `look` (0.3.1): a LUT on this computer, by the id, name or full path `looks` lists (`installed_with_resolve`, `your_luts`) |
| `lut_input` | what that LUT takes in: `auto` (default: read from its header, title or file name; Resolve's Film Looks take Cineon), or `cineon`, `rec709`, `dwg`, `acescct`, or a camera log above |
| `folders` | more folders of the person's LUTs to look in, up to 20 (0.3.1); the Grade window's **Add folder** remembers them |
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

`apply` and `look` change clips, so they wait in the NOLGIA window for the
person's **Grade clips** click (the request window's rules: buttons on after a
second, only a click made after that counts); with no window open they do not
run. `looks` and `inspect` only read.

**`apply`.** Each clip gets a new local color version, `NOLGIA grade` (then
`NOLGIA grade 2`, ...), so the person's own grade stays in the clip's Versions
menu. In it, through `Graph.ApplyGradeFromDRX`, fourteen labelled serial nodes
(the plugin finds them by label). A step that is not asked for is an empty
node with its label, as SKIN is with `skin: false`:

| Node | Holds |
|---|---|
| 01 CST IN | the camera log to DaVinci Wide Gamut / DaVinci Intermediate (a DCTL; it gives the same picture as Resolve's own colour management); for Rec.709 clips under a film print look, the version with the top held (see "Film steps") |
| 02 BALANCE | white balance on the Offset wheel, per channel (a CDL offset in log) |
| 03 EXPOSURE | exposure on the Offset wheel (one stop is 0.0733 in DaVinci Intermediate), with `exposure_trim` on top |
| 04 CONTRAST | Primaries Contrast and Pivot |
| 05 SAT | Primaries Saturation |
| 06 LUMA SAT | `luma_sat` (a DCTL) |
| 07 HUE | `hue_bands` (a DCTL) |
| 08 SKIN | the skin line DCTL (skin hues only) |
| 09 VIGNETTE | `vignette` (a DCTL) |
| 10 SKY | `sky` (a DCTL that reads the pixels around) |
| 11 HALATION | `halation` (a DCTL that reads the pixels around) |
| 12 GRAIN | always empty: the place for grain added by hand, before the look |
| 13 LOOK | the look at its strength: a DCTL that applies the look's .cube with `DEFINE_LUT` and mixes it |
| 14 CST OUT | DaVinci Wide Gamut / Intermediate to Rec.709 gamma 2.4 (a DCTL with a filmic tone curve, exactly invertible) |

White balance and exposure are measured on frames exported after CST IN, in
scene light: the white is the least saturated bright pixels; skin is found
after the white's cast is taken out; exposure follows the white, averaged with
skin when the two agree within half a stop. A second measurement after the
first pass corrects what is left. In a colour managed or ACES project CST IN
and CST OUT are left to Resolve and nothing is measured; the look is the
project's working space version.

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
seconds, cost, clips: [{clip, name, camera, camera_found_by, version,
your_version, balance_stops: [r, g, b], exposure_stops, matched_on, measured,
residual_after_first_pass, second_pass?, left_as_shot?, finished_picture,
nodes: [{node, label, lut}]}], left_as_shot?, finished_picture: {outside,
unread, say, table, trimmed?}, steps?: {on, held_top, exposure_trim_stops},
recipe?: {name, filled, grain}, note?, warning?}`. `exposure_stops` is what
the correction set; `exposure_trim` is on top of it. When `camera` is `auto` and a
clip says nothing about its log, it fails with `result: {needs_camera: [...],
choices: [...]}`: ask the person.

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

**NOLGIA film looks (`look` with a film look's id or name, or `film_look`).**
NOLGIA's shared set, the same looks and names in every NOLGIA editor, read
from `GET /film-looks` with the sign in. A look of NOLGIA's own library by its
slug or name is always that look, so a grade made with it applies as it was.
Any other word, and a name both have, is decided when the grade runs, against
the list: the film look with that id or name, or the one film stock the word
names (`Vision3 250D` names `Kodak Vision3 250D`). NOLGIA's own library has
the same stock as two shared looks (Kodak Vision3 250D 5207 (NOLGIA) and
Kodak Vision3 500T 5219 (NOLGIA)); a word that names such a stock gets the
shared look, and NOLGIA's own instead when signed out, when the list has no
such look, or when a strength under 100% is asked where the shared look takes
none on a clip's camera. The result then has `look` (the own look's slug) and
`look_note`, the sentence saying which look went on and why. `film_look` (the
Grade window's pick) is that shared look only: it never changes to another.

The list's plan for the clip's camera and the look decides what the LOOK node
gets, in this order, and whether it takes a strength: the plan's
`has_strength` (with `strength_file`, the file the strength mixes, always the
last here) and the list's `strength_min` and `strength_max`. The plugin has no
rule of its own for it, so it is right with either list:

| Clip | LOOK node | Strength: the list before 2026-12-04 | Strength: the list now |
|---|---|---|---|
| a camera log, a film stock | the camera log (the exact inverse of CST IN), the stock's file made for that camera | none: whole | none: whole |
| Rec.709, a film stock | the picture on NOLGIA's Rec.709 rendering, the stock's Rec.709 file | none: whole | 10% to 100%, mixing the file with that picture |
| a camera log, a grade | the camera log, the camera's conversion to Rec.709, the grade | 10% to 100%, mixing the grade with the conversion's picture | the same |
| Rec.709, a grade | the picture on NOLGIA's Rec.709 rendering, the grade | 10% to 100% | the same |

Where the plan has no strength, `strength` below 100% is refused for those
clips, by name ("… is laid whole on clip 2 in Rec.709: NOLGIA's list gives it
no strength there …"), unless a look word let NOLGIA's own look of that stock
go on instead (above). A plan this plugin cannot lay (a strength on a file
other than the last, or a strength on a film stock from a camera's log) is
refused as one to update NOLGIA for DaVinci Resolve for.

Then CST OUT's exact inverse, so CST OUT shows the files' picture: the full
order is CST IN, the corrections, LOOK, CST OUT, as for every look. The camera
is the one `camera` or detection gives `apply`; `look` reads it from each
clip's CST IN, and skips a clip whose CST IN NOLGIA did not set. Refused, by
name, before any clip changes or any file is fetched: signed out; a colour
managed or ACES project; a word the list has no look for; a clip whose camera
has no file in the set (`looks` lists `film_look_cameras.not_covered`; the
plugin's Fujifilm F-Log2 C is not in the set either); a strength below 100%
where the list gives none; a strength below the list's lowest (10%); a file
NOLGIA has not stored yet (409); a file that fails its checks; a network that
does not answer.

Waiting on the network: an Agent's grade reads the list on the plugin's worker
thread before it runs (the same `prepare` step `import` uses to fetch files),
so Resolve's main thread does not wait on it; the Grade window reads it on a
thread of its own when it opens (its group shows "Getting NOLGIA film looks…"
meanwhile) and grades with the list it shows. A file is fetched on Resolve's
main thread, as the grade needs it: before each, the window (the Grade
window's status line, or the NOLGIA window's for an Agent's grade) shows
"Getting NOLGIA film looks: <file> (<size>)…". Every call waits at most 10 s
for an answer, and a file's download at most 30 s in all; then it ends in a
sentence ("… (no answer in 10 s). Check the connection, then try again." or
"<file>: the download took longer than 30 s, so it was stopped. …") and
nothing was changed.

Each file is fetched once: `GET /film-looks/files/{nlut_sha256}` gives a
short-lived link, never logged, stored or shown; the packed file (about 0.75 to
1.3 MB) comes from that link over HTTPS only, without the sign in, and a
redirect to another host, port or scheme is refused. It must have the list's
size and SHA-256, unpack to one table, and its `.cube` text must hash to the
header's and the list's `cube_sha256`. That text (about 7.4 MB at 65 points)
is written to `NOLGIA Grade/NOLGIA film looks/Set <n>/<file>` (a `.part` then a
rename) beside the LOOK node's DCTLs (`<look> for <camera input>.dctl` when
whole, `<look> for <camera input> <n>%.dctl` at the 10% steps otherwise). A
file already there with the list's `cube_sha256` is not fetched again.

The result of `apply` and `look` adds `film_look`: `{id, name, kind, set,
folder, files: [{file, bytes, fetched}], downloaded_bytes}`, and each clip
`film_look: {files, strength}` with the files in order and `strength` either
`"whole"` or the number.

Which look a grade holds: the LOOK node's LUT. In the Color page, NOLGIA's own
look sits under `NOLGIA Grade > Looks > <family>` (`Kodak Vision3 250D 5207
NOLGIA 60%`), a shared one under `NOLGIA Grade > NOLGIA film looks > Set <n>`
(`Kodak Vision3 250D for Sony S-Log3`, the camera in the name). `inspect` says
the same per clip as `look`. A grade already made keeps the file its LOOK node
points at; nothing NOLGIA does later moves it to the other look.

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
folders and in `folders`), each `{id, name, group, folder, input, output,
path}`; and `official_free_luts`: the makers' own free LUT pages (Fujifilm,
ARRI, Panasonic, RED, Nikon), links only, with `official_note`. Signed in,
`film_looks` (`{id, name, kind, detail, strength, first_use_bytes}`, from the
list, in its order), `film_looks_group` (`NOLGIA film looks`),
`film_look_set`, `film_look_cameras` (`covered` and `not_covered`, by the
list's camera names) and `film_looks_note`. Each film look's `strength_on`
lists the list's cameras where it takes a strength, and `strength` says it in
words. `film_looks_same_stock` pairs NOLGIA's own look with the shared look of
the same stock (`{own, own_name, film_look, name, strength_on}`, with
`film_looks_same_stock_note`). With `camera`, the own look of such a pair is
left out of `looks` where the shared look takes a strength on that camera (it
does as much there); everywhere else both are listed, so no look that takes a
strength is ever taken away. Signed out or unreachable, `film_looks` is empty
and `film_looks_note` says why; `looks` itself never fails for it.

**`inspect`.** Per clip: the camera log found and how, the current color
version and its nodes (label, LUT, tools), and `look`: which look its LOOK
node holds (`{library: "NOLGIA film looks", name, camera, strength}` or
`{library: "NOLGIA's own looks", slug, name, strength}`, or null for another
LUT or none); and the project's colour science.

The files live in `NOLGIA Grade` in Resolve's LUT folder (`CST IN`, `CST OUT`,
`Corrections`, `Looks/<family>`, `Looks ACEScct/<family>`), written by the
plugin when first needed: each look as a 33 point `.cube` and its strengths as
small `.dctl` files at 10% steps; `LUTs at strength` holds the DCTLs that point
at LUTs on this computer; `NOLGIA film looks/Set <n>` holds NOLGIA film looks'
files, fetched on first use, and their DCTLs.
