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

Each parameter is `{1: name, 2: value}`, sorted by name. A value is `{3: int}`
for a checkbox (0 or 1) and a whole number, `{5: text}` for a choice (the name
Resolve keeps the choice under, below) and a text. A parameter left out keeps
the plugin's default, as on a plugin just dragged onto a node.

A node written this way is byte for byte the node Resolve exports with the same
settings, all but the instance UUID (`tests/test_grading.py`,
`test_the_ofx_bytes_are_resolves_own`).

## Color Space Transform

Plugin id `com.blackmagicdesign.resolvefx.colorspacetransformv2`;
`resolvefxVersion` is a text parameter, `"3.2"` in Resolve 21.1.

RESULTS
