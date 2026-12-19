---
slug: resolve-grade
name: Correct, match and grade in DaVinci Resolve
category: Film assistant
app: resolve
min_app_version: "21.1"
beta: true
starter_prompt: "Use NOLGIA to grade my DaVinci Resolve timeline: colour manage the camera log, correct every clip, match them to the clip I pick, then give it a film look from NOLGIA's library at the strength I choose. Keep my own grade in each clip's versions."
---

# Correct, match and grade in DaVinci Resolve

Do a colourist's first pass and the look in one go, with the plugin's own
`grade` command (NOLGIA for DaVinci Resolve 0.3.0 and newer): colour
management from the camera's log, white balance and exposure measured from
each clip, every clip matched to a hero, and a look from NOLGIA's film look
library at a strength. It lands as labelled nodes in a new color version
of each clip (CST IN, BALANCE, EXPOSURE, CONTRAST, SAT, SKIN, LOOK, CST OUT, and
from 0.3.6 LUMA SAT, HUE, VIGNETTE, SKY, HALATION and GRAIN before LOOK),
so the person keeps working on it by hand and their own grade stays in the
clip's Versions menu. The grading itself costs no NOLGIA credits.

CST IN and CST OUT are DaVinci Resolve's own Color Space Transform (Resolve
FX), set as a colorist sets it: the camera's color space and gamma to
DaVinci Wide Gamut / DaVinci Intermediate in, back to Rec.709 out, tone
mapping DaVinci. CST OUT's output gamma is Rec.709-A when DaVinci Resolve runs
on macOS and Gamma 2.4 on Windows and Linux (the plugin's default); send
`output_gamma` (`gamma 2.4` or `rec709-a`) only when the person asks for the
other one, and tell them which the answer's `output_gamma` says was used. The person can open either node and read or change
every setting. Under a look that ends on a display picture (a print, a
reversal, a LUT that ends on Rec.709) CST OUT is NOLGIA's display DCTL,
because the look is made to show through it; the result says so.
`transform: "dctl"` gives NOLGIA's DCTLs for both, as before.

## Ask

1. Which clips: every clip on the timeline (default), the selected ones, or
   clip numbers as the Color page numbers them.
2. The hero clip to match to, if any. Offer a wide or establishing shot of
   the scene, well exposed, from its still: a wide shows the scene's light,
   its shadows and something white or grey, which is what the other shots are
   matched on. Never offer an insert or a close-up as the hero; it shares too
   little with the rest.
3. The look and its strength. Offer two or three from the library by name,
   with one line each from its description (`grade` with `action: "looks"`);
   default strength 100%, or what the person said ("60%"). When they name a
   LUT they have (Resolve's own Kodak 2383 or Fujifilm 3513DI Film Looks, a
   camera maker's LUT, their own show LUT), use it instead: give `lut` with
   its id, name or path from `installed_with_resolve` or `your_luts` (NOLGIA
   for DaVinci Resolve 0.3.1 and newer), and `folders` when it lives in a
   folder NOLGIA does not list yet. A maker's free LUT they do not have yet:
   give its page from `official_free_luts`; NOLGIA never downloads or ships
   it.
4. Only for a clip `inspect` marks `camera_sure: false`: which camera log
   it is in. Ask with its `camera_ask`, which names the clip and its
   choices; never ask about a clip NOLGIA is sure of.

## Build

1. `grade` with `action: "inspect"`: per clip, the camera (`camera`), how
   NOLGIA found it (`camera_found_by`: the clip's metadata in Resolve, the
   file's own metadata, a Sony sidecar, the file name's pattern, then the
   picture) and whether it is sure (`camera_sure`); their versions and
   nodes, and the project's colour science. Say in one line which camera
   each clip is. Ask the person only about the clips that are not sure
   (`camera_ask`). A colour managed or ACES project is fine: say that
   Resolve's colour management stays in charge and nothing is measured.
2. A before still: `preview` at a frame with the subject, in the hero clip.
3. `grade` with `action: "apply"`, `match`, `look` and `strength`, and the
   person's answers as `cameras` (clip number to camera, for example
   `{"5": "dlog"}`). Tell the person to look at Resolve: it waits for their
   **Grade clips** click. If it answers `needs_camera`, ask about those
   clips only, with each one's `camera_ask`, and send it again with
   `cameras`. If it answers `needs_lut`, the camera's log is not in
   Resolve's Color Space Transform and its maker's LUT is not on the
   computer: tell the person which LUT to get, as the answer says, and give
   its folder as `folders` when they have it.
4. The after still at the same frame. Say in two lines what moved, and give
   the per clip `balance_stops` and `exposure_stops`.
5. If the answer has `left_as_shot`, say which clips and why in its own words
   (`say`): the plugin leaves a shot alone when it cannot tell a camera's
   mistake from the scene's own colour, as a colourist would before guessing.
   Show that clip's still and ask: is the palest bright thing in it really
   white or grey (a shirt, paper, a wall)? If yes, send `apply` again for that
   clip with `trust_white`; if no, tell them it is theirs to set by eye on the
   BALANCE and EXPOSURE nodes against the hero, and offer to nudge it with
   them, a tenth of a stop at a time.
6. If the answer's `finished_picture` names clips in `outside`, give its
   `say` in your own words: the plugin read each clip's finished picture
   (every node on, what the viewer shows) against the scopes' table, and
   says where it sits outside it (shadows, highlights, clipping, skin; the
   parade is reported, never flagged). These are flags to look at, never
   targets: show that clip's after still and ask whether it is meant (a
   night scene, a bright window and a backlit face sit outside on
   purpose). Never call the grade wrong for them, and never change it to
   bring a number inside on your own. A clip in `unread` was not checked:
   say which and why.

## Change it

- Another look or strength: `grade` with `action: "look"` (only the LOOK node
  changes; their own changes to the other nodes stay). `look: "none"` switches
  it off. A LUT on their computer works the same way with `lut`; when the
  picture comes out wrong (washed out or crushed), the LUT expects another
  input: send it again with `lut_input` (`cineon`, `rec709`, or the camera
  log).
- By hand: the strength steps are in the LOOK node's LUT menu (NOLGIA Grade >
  Looks > the family), BALANCE and EXPOSURE are the Offset wheel, CONTRAST and
  SAT the Primaries.

## Deliver

Save the project. Tell the person: the hero, the look and strength, the table
of corrections per clip, which clips' finished picture sits outside the
scopes' table and on which rows, the version name on each clip and where their
own grade is, and that the files are in NOLGIA Grade in Resolve's LUT folder.
