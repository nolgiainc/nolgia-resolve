# Each clip's camera

Before it grades, NOLGIA reads which camera recorded each clip, so CST IN
converts from the right log. The code is `nolgia_resolve/grading/camera.py`;
the command is in COMMANDS.md ("Each clip's camera").

Each clip gets an answer with three parts:

- `camera`: the log CST IN converts from, `rec709` for a picture that is not
  log, or none.
- `found_by`: the signal that gave it, in words.
- `sure`: true only when the camera's own metadata names its log, or when
  the picture measures clearly and that leaves one camera.

A clip that is not sure stops the grade with a question that names the clip
and its choices. NOLGIA never guesses a log.

## The signals, in order

1. DaVinci Resolve's clip properties. All of them. A log named in
   Gamma Notes, Color Space Notes, Camera Type, Camera Manufacturer or
   another property the camera fills is sure. A log in a property a person
   types (Clip Name, Comments, Keywords, Description) is a hint, and the
   picture must confirm it.
2. The file's own metadata. NOLGIA walks the MP4 or QuickTime boxes and
   reads only the small ones that carry metadata: `moov/udta` (`©mak`,
   `©mod`), `moov/meta` with Apple's keys (`com.apple.quicktime.make`,
   `com.apple.quicktime.model`), and `xml ` or `uuid` boxes with Sony's
   NonRealTimeMeta XML. It skips the media and reads 4 MB at most. Sony's XML
   names the log (`CaptureGammaEquation`: `s-log3-cine`, `s-log3`) and the
   gamut (`CaptureColorPrimaries`: `S-Gamut3.Cine`, `S-Gamut3`).
3. A Sony sidecar. The XML a Sony camera writes next to the clip
   (`C0001M01.XML`).
4. The file name. A camera's naming pattern names the maker, never the
   log: `DJI_0001.MP4` is DJI, `C0001.MP4` is Sony, `.braw` is Blackmagic,
   `.R3D` is RED, and `A001C002` is a cinema camera of any of four makers.
5. The picture. When nothing names the log, NOLGIA measures three frames
   of the clip as recorded (below).

A maker with one log NOLGIA maps (RED: Log3G10) is sure once the picture
measures as log. A DJI Osmo is taken as D-Log M. A DJI clip from another
model whose picture is log asks: D-Log M or D-Log.

## Log or not: the rule

NOLGIA reads the clip's frames as code values (no grade on them) on a 160 by
90 grid and takes five numbers:

| Number | What it is |
|---|---|
| floor | the darkest 1% of Rec.709 luma |
| top | the brightest 0.5% of each pixel's largest channel |
| color | the 90th percentile of max minus min channel, over pixels with luma 0.1 to 0.9 (0 when they are under 2% of the picture) |
| contrast | luma, 95th percentile minus 5th |
| median | luma, 50th percentile |

The verdict, checked in this order:

1. Not log when the floor is under 0.02. No log curve puts black that low.
2. Not log when the top reaches 0.985 with color of 0.22 or more. A log
   recording does not reach the top of the range with strong color.
3. Log when the floor is 0.025 to 0.20, the top is at most 0.90, and
   either:
   - the color is 0.04 to 0.09, at most half the contrast, and the median is
     at most 0.60; or
   - the picture is dark and flat: the median within 0.03 of the floor, color
     at most 0.05, the floor at least 0.05 and the top at most 0.80.
4. Unclear otherwise. The grade asks.

## Black bars

A clip of another shape than the timeline's (a vertical phone clip on a 16:9
timeline, a 4:3 clip, a scope clip) comes out of DaVinci Resolve between black
bars. That black is no camera's: read with the picture, it put the floor at 0
and called a log clip not log. NOLGIA leaves the bars out before it takes the
numbers, and so does every other measurement of a clip: white balance,
exposure, the reference match and the finished picture's check.

A bar is a row or column at the frame's edge whose samples all have one value,
at most a quarter of the range. Resolve puts such a clip in the middle, so its
bars are the same on both sides: on each axis the smaller of the two is left
out, then 1% more of the picture. A frame with no bars is read whole, exactly
as before.

Bars baked into the file are left out the same way when they decode to one
even value: every made picture below between such bars reads as it does
alone. A compressed file's bars may not: an H.264 test clip's baked bars came
out of DaVinci Resolve near black but with many small differences, so that
clip is read whole, as before.

A Rec.709 picture's own black, crushed to one even value in full rows, looks
the same. At one edge only (a night sky) it is read. At both edges the smaller
of the two is left out like a bar, and the rule reads the rest. With 2, 5 or 8
of 27 rows crushed at both edges of each made Rec.709 picture (270 pictures),
all 270 read not log before, on the crushed rows' floor of 0. Now 97 read not
log, 171 unclear and 2 log: a filmic night street at +1 and +2 stops with 8
rows gone at each edge.

So a picture with bars left out never settles a log by itself. When it measures
as log and the clip's maker or model leaves one log (an iPhone's Apple Log, a
DJI Osmo's D-Log M), the grade asks which it is, that log or Rec.709, instead
of taking the log. A file name that names the log still settles it, as does
metadata that names it. Unclear asks as always. A full frame is unchanged.

## Where the thresholds come from

`tests/camera_footage.py` makes the test footage and prints this table. Six
made scenes (an interior with a window, a day exterior with sky and a glint,
a night street, fog, snow, a portrait) at five exposures (-2 to +2 stops),
with a little noise, recorded:

- in every log NOLGIA maps through Resolve's Color Space Transform (15), from
  scene light through the camera's gamut and curve, read both ways DaVinci
  Resolve may hold a log file: the curve's code values as they are, and
  scaled from video range;
- not log, three ways: BT.709's curve clipped, BT.709 with an S curve, and a
  filmic rendering with a toe and a highlight roll off.

The logs only the maker's LUT converts (D-Log M, OM-Log400) are not in it:
NOLGIA has no formula for their curves.

| Recorded | Pictures | Log | Not log | Unclear |
|---|---|---|---|---|
| log | 900 | 208 | 0 | 692 |
| not log | 90 | 0 | 34 | 56 |

By scene:

| Scene | Log: log / unclear | Not log: not log / unclear |
|---|---|---|
| interior | 52 / 98 | 11 / 4 |
| day | 70 / 80 | 9 / 6 |
| night | 74 / 76 | 10 / 5 |
| fog | 0 / 150 | 0 / 15 |
| snow | 0 / 150 | 0 / 15 |
| portrait | 12 / 138 | 4 / 11 |

No picture is called the wrong one. The unit test
(`tests/test_camera.py`) runs a smaller set (three exposures, a 48 by 27
picture) and checks that nothing is called wrong. The same rule on the full
set at four grid sizes and noise seeds (3960 pictures) also calls nothing
wrong.

What this means for a person: in this set, no clip in fog or snow measured
clearly, and few portraits did, so for those NOLGIA asks. Of the log pictures of
the interior, day and night scenes, 196 of 450 measured as log; the rest
ask. A clip in a normal profile with deep blacks measured as
not log.

## A log Resolve's Color Space Transform does not have

DaVinci Resolve 21.1.1's Color Space Transform has no DJI D-Log M and no OM
System OM-Log. For those, CST IN is a NOLGIA DCTL that points at the maker's
own conversion LUT (from the log to Rec.709) and takes its picture back to
DaVinci Wide Gamut / Intermediate through the exact inverse of NOLGIA's
display rendering. The clip's CST OUT is then that rendering, so the clip
shows as the maker's LUT makes it. NOLGIA looks in Resolve's LUT folder
first, then in the person's folders. A conversion LUT names Rec.709 or
BT.709 in its file or folder name. Resolve installs
`Olympus OM-Log400_to_BT.709_v1.0.cube`; DJI's D-Log M LUT comes from DJI.
With no LUT on the computer, the grade refuses that clip by name and says
which LUT to get.

The DCTL's result uses the pixel once more, times zero
(`o.x + 0.0f * p_R`). In DaVinci Resolve 21.1.1, a DCTL in a node's LUT whose
result came from the pixel only through `APPLY_LUT` did not compile:
Resolve's log said "Error Processing DaVinci CTL" and the node passed its
input through. In two probes, 15 such DCTLs failed, whatever else changed
(the file names, no path in the comment, a UI parameter, the LUT next to the
DCTL). Three whose result also used the pixel compiled, one of them a DCTL
that only applies the LUT.

A log NOLGIA has no CST IN for at all (Sony S-Log2, Leica L-Log, Samsung
Log, Canon Log, REDlogFilm, HLG, PQ) is refused by name.
