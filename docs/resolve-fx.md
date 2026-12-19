# Resolve FX nodes in a .drx

How the plugin writes a node that holds a Resolve FX (OFX) plugin, such as the
Color Space Transform, into the grade still (.drx) it applies with
`Graph.ApplyGradeFromDRX`. DaVinci Resolve's scripting cannot add a node or put
a Resolve FX on one; a .drx can. The writer is `nolgia_resolve/grading/drx.py`
(`drx.Ofx`, `drx.read_ofx`); its first user is `nolgia_resolve/grading/cst.py`.

Everything here was read from DaVinci Resolve Studio 21.1.1 on Windows: from
its own exports, from the names in its program file, and by applying written
.drx files and reading back the graph, the picture and Resolve's own export of
the result. "Rendered" below means a chart was graded through the setting in
Resolve and compared with NOLGIA's own Python of the same transform.

## The node

A node's own settings are `graph.7.10`: a list of `{1: id, 2: value}`. Every
corrector node has `0xC0000001 = {2: 2}`. A node with a Resolve FX on it has
five more, in this order:

| Setting | Value |
|---|---|
| `0xC0000049` | `{5: plugin id}` |
| `0xC000005E` | `{5: "OfxImageEffectContextFilter_<a new UUID>_<node id>"}` |
| `0xC0000063` | `{4: 0}` |
| `0xC0000087` | `{21: {1: 0x4F4659, 2: plugin id, 3: "OfxImageEffectContextFilter", 4: 1, 5: parameter, 5: parameter, ...}}` |
| `0xC00000D2` | `{4: 0}` |

The block in `0xC0000087` is Resolve's own `OFXParams` message, and each
parameter its `OFXParam` (`IP/VaCommon/Schemas/OfxParams.proto`, whose
descriptor is inside `Resolve.exe`):

| Field | OFXParams |
|---|---|
| 1 | `ofxparamversion`, uint32: `0x4F4659` |
| 2 | `pluginid`, text |
| 3 | `plugincontext`, text: `OfxImageEffectContextFilter` |
| 4 | `iseffectenabled`, bool: 1 |
| 5 | `ofxparams`, one `OFXParam` per parameter: `{1: name, 2: value, 3: keyframes}` |

The value is one field of `OFXParamValueType`:

| Field | Kind | Written by `drx.Ofx` from |
|---|---|---|
| 1 | int, sint32 (zigzag) | a Python `int` |
| 2 | double | a Python `float` |
| 3 | bool | a Python `bool` (a checkbox) |
| 4 | short, `{1: sint32}` | not written |
| 5 | string | a Python `str` (a choice is its name, as below) |
| 6, 7, 8 | 2D, 3D, 4D vectors of float | not written |

Resolve writes the parameters sorted by name and only those set on the node;
a parameter left out keeps the plugin's default, as on a plugin just dragged
onto a node. A value in the wrong field is not safe: a double written in field
1 (the int's field) made Resolve 21.1.1 crash on applying the .drx.

`drx.Ofx` names each instance with a new UUID and the node's id. On apply
Resolve puts its own in their place (its exports use one UUID for the whole
grade, each node's id after it). Grabbed as a still and exported again, every
node the plugin wrote is byte for byte the node Resolve exports, all but that
name (`tests/fixtures/resolve_cst_21_1_1.json`, checked by
`test_the_ofx_bytes_are_resolves_own`): the grade's own CST IN and CST OUT,
a Rec.709 CST IN, and a CST OUT with a custom Max. Output.

## Color Space Transform

Plugin id `com.blackmagicdesign.resolvefx.colorspacetransformv2`;
`resolvefxVersion` is a text parameter, `"3.2"` in Resolve 21.1.1. Writer:
`nolgia_resolve/grading/cst.py`.

### Color spaces and gammas

Each pair below was rendered in Resolve: a 144 patch chart (48 greys, 96
colors) through a Color Space Transform to DaVinci Wide Gamut / DaVinci
Intermediate with tone mapping None, against the plugin's own math
(`colour.py`, which gives the same picture as Resolve's own color
management). The difference is the largest on any patch, in 8-bit levels of
the DaVinci Intermediate code; 0.35 is the precision of the 16-bit stills.

| Camera (`camera`) | `inputColorSpace` | `inputGamma` | Largest difference |
|---|---|---|---|
| Sony S-Log3 / S-Gamut3.Cine (`slog3`) | `SGAMUT3CINE_COLORSPACE` | `SONY_SLOG3_GAMMA` | 0.29 |
| ARRI LogC3 (`logc3`) | `ALEXA3_COLORSPACE` | `LOGC_EI800_GAMMA` | 0.35 |
| ARRI LogC4 (`logc4`) | `ARRI_LOGC4_COLORSPACE` | `LOGC4_EI800_GAMMA` | 0.34 |
| Panasonic V-Log (`vlog`) | `VLOG_COLORSPACE` | `PANASONIC_VLOG_GAMMA` | 0.32 |
| Canon Log 2, Cinema Gamut (`clog2`) | `CANONLOG2_COLORSPACE` | `CANONLOG2_GAMMA` | 0.30 |
| Canon Log 3, Cinema Gamut (`clog3`) | `CANONLOG2_COLORSPACE` | `CANONLOG3_GAMMA` | 0.28 |
| Blackmagic Film Gen 5 (`bmdfilm5`) | `BMDPOCKET4KFILM_COLORSPACE` | `BMDFILMV5_GAMMA` | 0.31 |
| Apple Log (`applelog`) | `REC2020_COLORSPACE` | `APPLE_LOG_GAMMA` | 0.28 |
| Fujifilm F-Log (`flog`) | `REC2020_COLORSPACE` | `FLOG_OETF_GAMMA` | 0.26 |
| Fujifilm F-Log2 (`flog2`) | `REC2020_COLORSPACE` | `FLOG2_OETF_GAMMA` | 0.30 |
| Fujifilm F-Log2 C (`flog2c`) | `FGAMUT_C_COLORSPACE` | `FLOG2_OETF_GAMMA` | 6.94 on one saturated cyan patch, 1.6 on every other |
| DJI D-Log (`dlog`) | `DGAMUT_COLORSPACE` | `DJI_DLOG_GAMMA` | 0.31 |
| Nikon N-Log (`nlog`) | `REC2020_COLORSPACE` | `NLOG_OETF_GAMMA` | 0.29 |
| Sony S-Log3 / S-Gamut3 (`slog3sg3`) | `SGAMUT3_COLORSPACE` | `SONY_SLOG3_GAMMA` | 0.30 (Rec.709, below) |
| RED Log3G10 / REDWideGamutRGB (`log3g10`) | `RWG_COLORSPACE` | `RED_LOG3G10_GAMMA` | 0.31 (Rec.709, below) |
| Rec.709 (`rec709`) | `REC709_COLORSPACE` | `TWOPOINTFOUR_GAMMA` | round trip below |
| DaVinci Wide Gamut / Intermediate | `DWG_COLORSPACE` | `DAV_INTER_OETF_GAMMA` | |

The last two were measured another way (NOL-2868, `tests/e2e_camera.py`): the
same chart through CST IN and CST OUT, both with tone mapping None and no OOTF,
to Rec.709 Gamma 2.4, against `colour.py` and the same encoding. S-Log3 /
S-Gamut3: greys max 0.30 levels (23 patches), colors max 0.28 (6). RED
Log3G10: greys max 0.31 (18), colors max 0.19 (2). The counts are smaller
than the chart's 144 patches: only patches whose expected Rec.709 value is
inside 0.02 to 0.98 are compared.

Names that look right and are not: `CANONLOG_COLORSPACE` and
`CANONLOG3_COLORSPACE` are not Cinema Gamut (up to 136 levels off),
`BMDVIDEOV5_COLORSPACE` is not Blackmagic Wide Gamut Gen 5 (greys right,
colors up to 49 levels off), and `APPLE_WG_COLORSPACE` gives Apple Log
another picture than Resolve's own color management does (up to 96 levels).

Output gammas: `TWOPOINTFOUR_GAMMA` (Gamma 2.4) and `REC709_APPLE_GAMMA`
(Rec.709-A). Rec.709-A is gamma 1.961: its output is the Gamma 2.4 output
raised to 2.4 / 1.961, within 0.25 levels on every patch (2.0 gives up to
2.02, 2.2 up to 10.9). The plugin picks one by the system Resolve runs on
("CST OUT's output gamma" below).

Every gamma and color space name Resolve 21.1.1 has is in its program file in
two lists, `UNKNOWN_GAMMA` to `LAST_GAMMA` and `UNKNOWN_COLORSPACE` to
`LAST_COLORSPACE`; a name not in the table above has not been rendered.

### Tone mapping, gamut mapping and the other parameters

| Parameter | Kind | In Resolve's panel | Values |
|---|---|---|---|
| `inputColorSpace`, `inputGamma`, `outputColorSpace`, `outputGamma` | choice | Input and Output Color Space, Gamma | above |
| `invertTransform` | bool | reverses the transform | |
| `tmType` | choice | Tone Mapping Method | `TM_DRT_V2` (DaVinci), `TM_NONE`, `TM_SIMPLE`, `TM_CLIP`, `TM_DRT_V1`, `TM_DRT_V2_XYZ`; left out: `TM_DRT_V2` |
| `isSrcLumMaxCustomEnabled`, `srcLumMax` | bool, double | Use Custom Max. Input, Max. Input (nits) | left out: automatic, from the input gamma (10000 for DaVinci Intermediate) |
| `isDstLumMaxCustomEnabled`, `dstLumMax` | bool, double | Use Custom Max. Output, Max. Output (nits) | left out: automatic, from the output gamma |
| `srcLumAvg` | double | Adaptation | |
| `satRolloffStart`, `satRolloffLimit` | double | Sat. Rolloff Start, Limit (nits) | |
| `gmType` | choice | Gamut Mapping Method | `GM_NONE`, `GM_RCM_1` (Saturation Compression), `GM_CLIP`; left out: `GM_NONE` |
| `satKnee`, `satMax` | double | Saturation Knee, Saturation Max. | |
| `isRec2408ConversionEnabled` | bool | Use HDR Standard Conversions | |
| `isRec2390ScalingEnabled` | bool | Use HDR 203 Nits Diffuse White | |
| `doFwdOOTF` | bool | Apply Forward OOTF | left out: off |
| `doInvOOTF` | bool | Apply Inverse OOTF | left out: off |
| `doCAT` | bool | Use White Point Adaptation | |
| `isPreTMClippingFix`, `isLegacySceneProcessing` | bool | not shown | |
| `resolvefxVersion` | text | not shown | `"3.2"` |

Rendered: each tone mapping choice, the OOTF flags, a custom maximum input of
100, 1000, 4000 and 10000 nits, a custom maximum output of 40 nits, and
Saturation Knee and Max. (a double that Resolve takes changes the picture; a
flag on without its number changes nothing). The labels are read from the
program file, where each sits beside its parameter.

### What the plugin writes

Resolve's own color management (DaVinci YRGB Color Managed, Custom) tone maps
through a working luminance of 1000 nits (HDR 1000). Its DaVinci output
transform is this plugin with:

| Node | Settings |
|---|---|
| CST OUT | DWG / DI in; Rec.709 and the output gamma out; `tmType` `TM_DRT_V2`; `doFwdOOTF` on; `isSrcLumMaxCustomEnabled` on, `srcLumMax` 1000.0; `gmType` `GM_NONE` |
| CST IN, a camera | the camera's pair in; DWG / DI out; `tmType` `TM_DRT_V2`; `isDstLumMaxCustomEnabled` on, `dstLumMax` 1000.0 |
| CST IN, a Rec.709 clip | Rec.709 and Gamma 2.4 in; DWG / DI out; `tmType` `TM_DRT_V2`; `doInvOOTF` on; `isDstLumMaxCustomEnabled` on, `dstLumMax` 1000.0 |

Rendered against Resolve's own color management on the same chart, in 8-bit
levels:

| Comparison | Largest | Mean |
|---|---|---|
| CST OUT against the output transform, output DRT DaVinci | 0.00 | 0.00 |
| the same with Max. Input left automatic (10000 nits) | 25.65 | 3.39 |
| the same with `doFwdOOTF` off too (the plugin's defaults) | 50.55 | 13.49 |
| CST OUT, tone mapping None, against output DRT None | 0.00 | 0.00 |
| S-Log3 CST IN against the input transform, input DRT DaVinci | 0.00 | 0.00 |
| S-Log3 CST IN with Max. Output left automatic | 62.01 | 7.66 |
| F-Log CST IN against the input transform, input DRT DaVinci | 8.47 | 0.99 |
| S-Log3, CST IN and CST OUT against DRT DaVinci in and out | 5.48 (0.00 on greys) | 0.12 |
| a Rec.709 clip through CST IN and CST OUT and nothing else | 0.35 | 0.17 |
| the same with Saturation Compression on CST OUT | 52.45 | 6.47 |

Resolve's own input transform leaves F-Log as it is (0.26 from the plugin's
math): its top is below the working luminance. The Color Space Transform
lifts it toward 1000 nits.

Tone mapping DaVinci on CST IN against the same CST with tone mapping None,
for S-Log3: within 0.69 levels below DaVinci Intermediate 0.40, within 1.75
up to the 90% white (0.50), up to 36.46 above it.

The grade's whole tree (`Grader.tree`) for S-Log3, F-Log and a Rec.709 clip
was applied in Resolve and read back: 14 nodes, every label in place, CST IN
and CST OUT each `OFX: Color Space Transform` (`Graph.GetToolsInNode`). Its
picture differs from the two Color Space Transforms alone only on the skin
patches the SKIN node moves (10 of 144, up to 10 levels; greys 0.00).
Measuring (nodes 4 to 14 off) reads CST IN's own picture (0.00), and a look
at 60% is 0.6 of the look and 0.4 of none within 0.20 levels.

### CST OUT's output gamma

CST OUT's output gamma is Rec.709-A when DaVinci Resolve runs on macOS and
Gamma 2.4 on Windows and Linux (`cst.output_gamma`: `sys.platform` of the
Python Resolve runs the plugin in), unless the grade's `output_gamma` asks for
one. Everything else in CST OUT stays as in the table above. NOLGIA's display
DCTL, the CST OUT under a look that ends on a display picture, has a Rec.709-A
file too: the same rendering with gamma 1.961 in its last step
(`CST OUT/DWG to Rec.709-A (NOLGIA display).dctl`), so both ways give the
same output gamma.

Rendered in Resolve Studio 21.1.1 on Windows (`tests/e2e_output_gamma.py`,
`-nogui`, the 144 patch chart, frames exported as TIFF, 8-bit levels, patches whose
expected value is inside 0.02 to 0.98; the count of patches in brackets). A
grade with no `output_gamma` wrote `TWOPOINTFOUR_GAMMA` there and one with
`rec709-a` wrote `REC709_APPLE_GAMMA`, each read back from a gallery still
exported as .drx.

| Check | Greys: largest, mean | Colors: largest, mean |
|---|---|---|
| `output_gamma` `rec709-a` against the Gamma 2.4 grade re-encoded with gamma 1.961 | 0.26, 0.10 (36) | 0.28, 0.15 (16) |
| the same against gamma 2.0 instead | 1.88, 1.07 | 1.94, 1.55 |
| the same against gamma 2.2 instead | 10.80, 6.32 | 10.78, 9.02 |
| CST IN and CST OUT with no tone mapping and no OOTF, Rec.709-A, against `colour.py` at gamma 1.961 | 0.26, 0.10 (23) | 0.29, 0.17 (6) |
| the Rec.709-A display DCTL against the Gamma 2.4 display DCTL followed by Resolve's own Color Space Transform from Rec.709 / Gamma 2.4 to Rec.709 / Rec.709-A | 0.00, 0.00 (35) | 0.00, 0.00 (62) |
| the Rec.709-A display DCTL against `colour.dwg_to_display` at gamma 1.961 | 0.36, 0.13 (35) | 0.35, 0.19 (62) |
| a Rec.709 clip (CST IN Gamma 2.4) through a Rec.709-A CST OUT, against the clip re-encoded with gamma 1.961 | 0.34, 0.12 (45) | 0.31, 0.18 (96) |

The gamma each grey patch was encoded with, worked out from the two grades
(31 greys from 0.05 to 0.95): median 1.9605, from 1.9379 to 1.9790. A
Rec.709 clip still comes in at Gamma 2.4, how its file is encoded, so under
a Rec.709-A CST OUT it comes back as the same light in Rec.709-A code values
(18.97 levels from its own on the greys at most). The finished picture check
reads a Rec.709-A still as the Gamma 2.4 code values of the same light, the
terms of its table. macOS itself was not run: the default there is
`sys.platform` `darwin`, unit tested.

### The look pictures

The pictures in the Grade window and the clip preview go through the same
CST IN and CST OUT as the grade (`lattice.py`, NOL-2886). Where the grade
uses Resolve's own Color Space Transform, NOLGIA reads that transform from
Resolve as a lattice: a table of what the node does to each color on a
grid, 33 points a side for CST IN and 65 for CST OUT, filled in between by
tetrahedral interpolation. Where the grade uses a DCTL (`transform: "dctl"`,
or CST OUT under a look that ends on a display picture) the pictures use
the same math in `colour.py`. The Output gamma menu changes the pictures
too.

Resolve makes the lattice itself (`TimelineItem.ExportLUT`, its Generate
LUT). NOLGIA asks for it in the open project: a media pool folder and a
timeline of its own, each node applied to a tiny still there and exported,
then the timeline, the still and the folder deleted. The current timeline,
its playhead, the current media pool folder and the page stay as they
were. A lattice is kept on disk by the node's settings, the Resolve
version, the plugin version and the size, so a new Resolve reads it again.
NOLGIA asks only when a timeline is open: in an empty project (Resolve's
Untitled Project at start) the temporary timeline would leave unsaved
changes, and Resolve could ask to save it. Until a lattice is read (no
timeline open, Resolve refused), the line under the list says the
pictures are approximate and why, and NOLGIA's DCTL math stands in. In a
color managed project the grade has no CST nodes, and the pictures use
NOLGIA's Gamma 2.4 math as before.

Two other places were tried. A temporary project means switching projects:
in the probe, a marker added and not saved was gone after switching back,
so the person's unsaved work would be lost. A gallery still cannot be
rendered through a node from the API (only imported, exported and
deleted). A Solid Color generator on an empty timeline gave an item with no
node graph to grade.

Probe in Resolve Studio 21.1.1 on Windows (`-nogui`, a 1920 x 1080 16-bit
chart in Sony S-Log3 / S-Gamut3.Cine; 8-bit levels):

| Check | Mean | Largest |
|---|---|---|
| CST OUT Gamma 2.4, Resolve's 33 point export against a 33 point lattice image rendered through the same node | 0.14 | 0.37 |
| CST IN S-Log3, the same | 0.12 | 0.31 |
| CST IN S-Log3, the 33 point lattice on the chart's code values against Resolve's render | 0.14 | 0.44 |
| CST IN 33 and CST OUT 65 lattices against Resolve's render of both nodes | 0.15 | 1.47 |
| NOLGIA's DCTL math for both against the same render | 4.65 | 13.91 |

The project read before and after reading the lattices was the same in
every field: timelines, current timeline and playhead,
page, media pool clips, folders and current folder, stills, each item's
versions and node count, project and timeline settings. Reading two nodes
at 33 and 65 points took 2.4 s.

In the Grade window of a windowed Resolve Studio 21.1.1 on Windows
(`tests/pictures_resolve.py`, the same chart as a clip on a timeline, 18 of
18 checks), each picture was compared with Resolve's still of the clip
graded with the same look by the grade (no correction, no skin node), at
160 x 90. Away from edges (about 10,460 of 14,400 pixels) every look was
within 1 level:

| Look | Output gamma | CST OUT | Mean, all pixels | Mean away from edges |
|---|---|---|---|---|
| Kodak Vision3 250D 5207 | Gamma 2.4 | Resolve's own | 0.37 | 0.11 |
| Fujifilm Eterna 250D 8563 | Gamma 2.4 | Resolve's own | 0.35 | 0.11 |
| Kodak 2383 print | Gamma 2.4 | NOLGIA's display DCTL | 0.71 | 0.12 |
| Kodak Vision3 250D 5207 | Rec.709-A | Resolve's own | 0.52 | 0.10 |
| Fujifilm Eterna 250D 8563 | Rec.709-A | Resolve's own | 0.48 | 0.09 |
| Kodak 2383 print | Rec.709-A | NOLGIA's display DCTL | 0.84 | 0.13 |

The larger differences are on the chart's edges: a picture is made from
the frame made small first, Resolve's still is graded first and made
small after. The preview of Kodak Vision3 500T 5219 at 30% was within 1
level away from edges (mean 0.13). Reading the three lattices (CST IN for
S-Log3, CST OUT at both gammas) took 4.8 s, from the Edit page. The
project read before and after the pictures, the Output gamma change and
the preview was the same.
