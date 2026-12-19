# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Write DaVinci Resolve grade stills (.drx) with a whole labelled node tree.

Resolve's scripting cannot add nodes, but Graph.ApplyGradeFromDRX applies a
saved grade with its node tree. A .drx is XML; each version's <Body> is the hex
of one marker byte (0x81) and a Zstandard frame holding a protobuf message.
This module writes the frame with raw (stored) blocks, which every Zstandard
decoder reads, so it needs nothing outside Python's standard library.

What is known of the message (read from Resolve Studio 21.1.1 exports, then
checked by applying written files and reading the graph and the picture back):
  graph.7    one per node: 1 id, 2 number, 4/5 position, 6 label, 9 the grade
  graph.8    one per link: 1 from node, 3 to node, 7 link id
  graph.9    the input; graph.10 the output (3.1 = node count + 1, 3.4 = last node)
  a grade's parameters are {1: id, 2: value} with value {1: float} | {2: int} | {5: text}
  graph.7.10 a node's own settings, the same {1: id, 2: value}; a Resolve FX plugin on the node (OFX)
             is five of them (OFX_* below), its parameters by name in OFX_PARAMS's field 21

Resolve's own exports (a gallery still exported as .drx) compress the frame; read_still reads them (zstd.py) and
read_tree gives a serial tree's nodes back as Carried nodes, which write back as they were but for their place.
"""

import re
import struct
import time
import uuid

from . import zstd

# Parameter ids (Resolve 21.1.1), each checked in Resolve: set here, read in the palette.
SATURATION = 0x06000005          # Primaries Saturation, 1.0 = 50 in the palette
OFFSET = (0x0600007D, 0x0600007E, 0x0600007F)  # Offset wheel R, G, B; 1.0 moves code values by OFFSET_CODE
CONTRAST = 0x860000C1            # Primaries Contrast, 1.0 = none
PIVOT = 0x860000C0               # Primaries Pivot (code value)
KEY_OUTPUT_GAIN = 0x0C30001D     # Key palette, Key Output Gain (scales the key, not the node's LUT)
LUT_KIND = 0x860000A0            # 6 = .cube, 8 = .dctl
LUT_PATH = 0x860000A1            # relative to Resolve's LUT folder, backslashes

OFFSET_CODE = 0.18333            # measured: Offset 0.1 moves every code value by 0.01833

# A node's own settings (graph.7.10), as Resolve Studio 21.1.1 writes a node with a Resolve FX plugin on it.
NODE_KIND = 0xC0000001           # {2: 2} on every corrector node
OFX_PLUGIN = 0xC0000049          # the plugin's id, text
OFX_INSTANCE = 0xC000005E        # "<context>_<a new UUID>_<node id>", text
OFX_STATE = 0xC0000063           # {4: 0}
OFX_PARAMS = 0xC0000087          # {21: OFXParams}: OFX_MAGIC, plugin id, context, enabled, each OFXParam
OFX_TAIL = 0xC00000D2            # {4: 0}
OFX_MAGIC = 0x4F4659
OFX_CONTEXT = "OfxImageEffectContextFilter"

F32, INT, STR = "f", "i", "s"

# The empty timeline (track) grade of a still, as Resolve writes it.
TRACK_BODY = bytes.fromhex(
    "0a6a08ffffffff0f10011a4808800f10b8081d0000803f20800f28b808350000803f38800f40b80848ffffffff0f7a240000803f"
    "0000000000000000000000000000803f0000000000000000000000000000803f2080c60a4a0408021040520408031040580160fe"
    "b3c49d0d1a2020be0128b401380140554a00520c0a0a08818080800c1202100260ff99e2ce06")

NODE_SPACING = 240
CORRECTOR = 44                   # graph.7.8 of a corrector node
GRADE_TAIL = bytes.fromhex("0304050612")  # graph.7.9.2, as Resolve writes it on every corrector node
OFX_SETTINGS = (OFX_PLUGIN, OFX_INSTANCE, OFX_STATE, OFX_PARAMS, OFX_TAIL)  # what a Resolve FX adds to a node


def _varint(value):
    if value < 0:
        value += 1 << 64
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def encode(fields):
    """[(field, wire type, value)] -> protobuf bytes; a list value is a nested message."""
    out = bytearray()
    for field, wire, value in fields:
        out += _varint((field << 3) | wire)
        if wire == 0:
            out += _varint(value)
        elif wire in (1, 5):  # 8 or 4 bytes, as given
            out += value
        elif wire == 2:
            if isinstance(value, list):
                value = encode(value)
            out += _varint(len(value)) + value
        else:
            raise ValueError("wire type %d" % wire)
    return bytes(out)


def decode(data):
    """protobuf bytes -> [(field, wire type, value)], one level (for tests and checks)."""
    out, i = [], 0
    while i < len(data):
        key, i = _read_varint(data, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _read_varint(data, i)
        elif wire == 5:
            value, i = data[i:i + 4], i + 4
        elif wire == 1:
            value, i = data[i:i + 8], i + 8
        elif wire == 2:
            n, i = _read_varint(data, i)
            value, i = data[i:i + n], i + n
        else:
            raise ValueError("wire type %d" % wire)
        out.append((field, wire, value))
    return out


def _read_varint(data, i):
    result = shift = 0
    while True:
        byte = data[i]
        i += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, i


def zstd_stored(data):
    """A Zstandard frame of raw blocks: single segment, content size given, no checksum."""
    out = bytearray(b"\x28\xb5\x2f\xfd\xa0") + struct.pack("<I", len(data))
    if not data:
        return bytes(out + (1).to_bytes(3, "little"))
    pos = 0
    while pos < len(data):
        chunk = data[pos:pos + 128 * 1024]
        pos += len(chunk)
        last = 1 if pos >= len(data) else 0
        out += (last | (len(chunk) << 3)).to_bytes(3, "little") + chunk
    return bytes(out)


def unstored(frame):
    """Read back a frame zstd_stored wrote (raw blocks only)."""
    if frame[:4] != b"\x28\xb5\x2f\xfd" or frame[4] != 0xA0:
        raise ValueError("not a stored Zstandard frame from this module")
    size = struct.unpack("<I", frame[5:9])[0]
    out, i = bytearray(), 9
    while True:
        header = int.from_bytes(frame[i:i + 3], "little")
        i += 3
        if (header >> 1) & 3:
            raise ValueError("compressed block")
        n = header >> 3
        out += frame[i:i + n]
        i += n
        if header & 1:
            break
    if len(out) != size:
        raise ValueError("size mismatch")
    return bytes(out)


def param(pid, kind, value):
    if kind == F32:
        inner = [(1, 5, struct.pack("<f", float(value)))]
    elif kind == INT:
        inner = [(2, 0, int(value))]
    else:
        inner = [(5, 2, value.encode("utf-8"))]
    return (3, 2, [(1, 0, pid), (2, 2, inner)])


# An OFX parameter's value, as DaVinci Resolve's own schema has it (OFXParamValueType in
# IP/VaCommon/Schemas/OfxParams.proto, read from Resolve.exe 21.1.1): one field of int sint32 (1), double (2),
# bool (3), short (4), string (5), 2D, 3D and 4D float vectors (6, 7, 8). A choice is its name as a string.
OFX_INT, OFX_DOUBLE, OFX_BOOL, OFX_STRING = 1, 2, 3, 5


def _zigzag(n):
    return (n << 1) ^ (n >> 63)


def ofx_value(value):
    """One OFX parameter value -> its OFXParamValueType fields."""
    if isinstance(value, bool):
        return [(OFX_BOOL, 0, int(value))]
    if isinstance(value, int):
        if not -(1 << 31) <= value < (1 << 31):
            raise ValueError("a whole number OFX parameter is 32 bits")
        return [(OFX_INT, 0, _zigzag(value))]
    if isinstance(value, float):
        return [(OFX_DOUBLE, 1, struct.pack("<d", value))]
    if isinstance(value, str):
        return [(OFX_STRING, 2, value.encode("utf-8"))]
    raise ValueError("an OFX parameter is a bool, an int, a float or a text, not %r" % (value,))


class Ofx(object):
    """A Resolve FX (OFX) plugin on a node: its id and its parameters by name, as the plugin names them: a bool (a
    checkbox), an int, a float, or a text (a choice is the name Resolve keeps it under). A parameter left out keeps
    the plugin's default, as on a plugin just dragged onto a node. docs/resolve-fx.md has what is known of each."""

    def __init__(self, plugin, params):
        self.plugin = plugin
        self.params = dict(params)

    def settings(self, node_id, grade_id=None):
        """The node's own settings (graph.7.10) after NODE_KIND, as [(setting id, value fields)]. The instance is
        named "<context>_<UUID>_<node id>". Resolve's own exports use one UUID for a grade (grade_id); the plugin
        writes a new one per node, and Resolve puts one of its own in their place on applying the .drx."""
        values = []
        for name in sorted(self.params):  # Resolve writes them sorted by name
            try:
                inner = ofx_value(self.params[name])
            except ValueError as err:
                raise ValueError("OFX parameter %s: %s" % (name, err))
            values.append((5, 2, [(1, 2, name.encode("utf-8")), (2, 2, inner)]))
        block = [(1, 0, OFX_MAGIC), (2, 2, self.plugin.encode("utf-8")), (3, 2, OFX_CONTEXT.encode("utf-8")),
                 (4, 0, 1)] + values
        instance = "%s_%s_%d" % (OFX_CONTEXT, grade_id or uuid.uuid4(), node_id)
        return [(OFX_PLUGIN, [(5, 2, self.plugin.encode("utf-8"))]),
                (OFX_INSTANCE, [(5, 2, instance.encode("utf-8"))]),
                (OFX_STATE, [(4, 0, 0)]),
                (OFX_PARAMS, [(21, 2, block)]),
                (OFX_TAIL, [(4, 0, 0)])]


def read_ofx(settings):
    """A node's own settings (graph.7.10 bytes) -> {"plugin": id, parameter name: value}, or {} without a plugin."""
    out = {}
    for _f, _w, v in decode(settings):
        setting = dict((ff, vv) for ff, ww, vv in decode(v))
        if setting.get(1) != OFX_PARAMS:
            continue
        block = [vv for ff, ww, vv in decode(setting[2]) if ff == 21][0]
        for ff, ww, vv in decode(block):
            if ff == 2:
                out["plugin"] = vv.decode("utf-8")
            elif ff == 5:
                pair = dict((a, c) for a, b, c in decode(vv))
                field, wire, value = decode(pair[2])[0]
                if field == OFX_STRING:
                    value = value.decode("utf-8")
                elif field == OFX_BOOL:
                    value = bool(value)
                elif field == OFX_INT:
                    value = (value >> 1) ^ -(value & 1)
                elif field == OFX_DOUBLE:
                    value = struct.unpack("<d", value)[0]
                out[pair[1].decode("utf-8")] = value
    return out


class Node(object):
    """One corrector node: a label and its parameters, and a Resolve FX plugin (ofx) when it has one."""

    def __init__(self, label, offset=None, saturation=None, contrast=None, pivot=None, lut=None, key_gain=None,
                 ofx=None):
        self.label = label
        self.offset = offset            # (r, g, b) Offset wheel values (OFFSET_CODE per unit)
        self.saturation = saturation    # 1.0 = no change
        self.contrast = contrast
        self.pivot = pivot
        self.lut = lut                  # path relative to the LUT folder, "/" or "\\"
        self.key_gain = key_gain
        self.ofx = ofx                  # an Ofx

    def params(self):
        out = []
        if self.saturation is not None and abs(self.saturation - 1.0) > 1e-6:
            out.append((SATURATION, F32, self.saturation))
        if self.offset is not None:
            for pid, value in zip(OFFSET, self.offset):
                if abs(value) > 1e-7:
                    out.append((pid, F32, value))
        if self.pivot is not None and self.contrast is not None and abs(self.contrast - 1.0) > 1e-6:
            out.append((PIVOT, F32, self.pivot))
            out.append((CONTRAST, F32, self.contrast))
        if self.key_gain is not None and abs(self.key_gain - 1.0) > 1e-6:
            out.append((KEY_OUTPUT_GAIN, F32, self.key_gain))
        if self.lut:
            path = self.lut.replace("/", "\\")
            out.append((LUT_KIND, INT, 8 if path.lower().endswith(".dctl") else 6))
            out.append((LUT_PATH, STR, path))
        return out

    def fields(self, i, x, y):
        """The node's message (graph.7) as node i of the tree, at x, y."""
        grade = [(1, 0, 1)] + [param(*p) for p in self.params()]
        fields = [(1, 0, i), (2, 0, i), (4, 0, x), (5, 0, y)]
        if self.label:
            fields.append((6, 2, self.label.encode("utf-8")))
        settings = [(NODE_KIND, [(2, 0, 2)])] + (self.ofx.settings(i) if self.ofx else [])
        fields += [(7, 0, 1), (8, 0, CORRECTOR),
                   (9, 2, [(1, 2, [(1, 0, 1), (3, 0, 1), (6, 2, [(2, 2, grade)])]), (2, 2, GRADE_TAIL)]),
                   (10, 2, [(1, 2, [(1, 0, sid), (2, 2, value)]) for sid, value in settings])]
        return fields


def node_position(i, count):
    """One row, left to right. (Resolve 21.1.1 lays a serial tree applied from a still out in one row itself.)"""
    return 190 + NODE_SPACING * (i - 1), 180


def graph_body(nodes, width=1920, height=1080):
    """The clip grade message for serial nodes, in order."""
    res = [(1, 0, width), (2, 0, height), (3, 5, struct.pack("<f", 1.0)), (4, 0, width), (5, 0, height),
           (6, 5, struct.pack("<f", 1.0)), (7, 0, width), (8, 0, height), (9, 0, 0xFFFFFFFF)]
    g = [(1, 0, 1), (2, 0, 1), (3, 2, res)]
    for i, node in enumerate(nodes, start=1):
        x, y = node_position(i, len(nodes))
        g.append((7, 2, node.fields(i, x, y)))
    n = len(nodes)
    for i in range(1, n):
        g.append((8, 2, [(1, 0, i), (3, 0, i + 1), (5, 0, 64), (6, 0, 64), (7, 0, i)]))
    g.append((9, 2, [(1, 0, 1), (2, 0, 80), (3, 2, [(1, 0, 1), (2, 0, 64), (3, 0, 1), (4, 0, 1)])]))
    g.append((10, 2, [(1, 0, 2), (2, 0, 64), (3, 2, [(1, 0, n + 1), (2, 0, 64), (3, 0, 2), (4, 0, n)])]))
    g.append((11, 0, 1))
    top = [(1, 2, g),
           (3, 2, [(4, 0, 190), (5, 0, 180), (7, 0, 1), (8, 0, 84), (9, 2, [(2, 2, b"\x06")]),
                   (10, 2, [(1, 2, [(1, 0, 0xC0000001), (2, 2, [(2, 0, 2)])])])])]
    return encode(top)


_VERSION = """  <ListMgt::LmVersion DbId="{id}">
   <FieldsBlob/>
   <Name/>
   <HasCorrection>{has}</HasCorrection>
   <VerType>{kind}</VerType>
   <ImplVersion>1</ImplVersion>
   <IncludedInRecording>true</IncludedInRecording>
   <FlatPassEnabled>false</FlatPassEnabled>
   <RGBAOutputEnabled>false</RGBAOutputEnabled>
   <Body>{body}</Body>
   <UseVersionClipProcParams>true</UseVersionClipProcParams>
  </ListMgt::LmVersion>
"""


def _xml_text(text):
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def drx_text(nodes, width=1920, height=1080, label="NOLGIA grade"):
    body = (b"\x81" + zstd_stored(graph_body(nodes, width, height))).hex()
    track = (b"\x81" + zstd_stored(TRACK_BODY)).hex()
    return ('<?xml version="1.0" encoding="UTF-8"?>\r\n<!--DbAppVer="21.1.1.0010" DbPrjVer="17"-->\r\n'
            '<Gallery::GyStill DbId="%s">\n <FieldsBlob/>\n <SrcHint>%s</SrcHint>\n <SrcType>1</SrcType>\n'
            ' <GalleryPath/>\n <Label>%s</Label>\n <RecTC>00:00:00:00</RecTC>\n <SrcTC>00:00:00:00</SrcTC>\n'
            ' <DpxDescriptor>50</DpxDescriptor>\n <Width>%d</Width>\n <Height>%d</Height>\n <BitDepth>10</BitDepth>\n'
            ' <PAR>1</PAR>\n <Endianship>1</Endianship>\n <CreateTime>%s</CreateTime>\n <pClipFullVer>\n'
            % (uuid.uuid4(), _xml_text(label), _xml_text(label), width, height, time.strftime("%Y-%m-%dT%H:%M:%S.000"))
            + _VERSION.format(id=uuid.uuid4(), has="true", kind=0, body=body)
            + " </pClipFullVer>\n <pTrackVer>\n"
            + _VERSION.format(id=uuid.uuid4(), has="false", kind=1, body=track)
            + " </pTrackVer>\n <PrimaryCCMode>0</PrimaryCCMode>\n <TrackThumbnails/>\n <ReelName/>\n</Gallery::GyStill>\n")


def write(path, nodes, width=1920, height=1080, label="NOLGIA grade"):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(drx_text(nodes, width, height, label))
    return path


# ------------------------------------------------------------------ reading a grade back

class DrxError(ValueError):
    pass


def read_still(text):
    """The clip grade message (pClipFullVer's body) of a .drx: Resolve's own export or this module's."""
    found = re.search(r"<pClipFullVer>.*?<Body>([0-9a-fA-F]+)</Body>", text, re.S)
    if found is None:
        raise DrxError("the .drx has no clip grade")
    raw = bytes.fromhex(found.group(1))
    if not raw or raw[0] != 0x81:
        raise DrxError("the .drx grade is not in the form this plugin knows (marker %r)" % raw[:1])
    try:
        return zstd.decompress(raw[1:])
    except zstd.ZstdError as err:
        raise DrxError("the .drx grade could not be read: %s" % err)


def _fields_of(data):
    return [(f, w, v) for f, w, v in decode(data)]


def _first(fields, number, default=None):
    return next((v for f, w, v in fields if f == number), default)


def _settings_of(data):
    """graph.7.10 -> [(setting id, value bytes)] in order."""
    out = []
    for _f, _w, v in decode(data or b""):
        entry = _fields_of(v)
        out.append((_first(entry, 1), _first(entry, 2, b"")))
    return out


def _grade_params(grade9):
    """graph.7.9 -> its grade's parameters as [(param id, value fields bytes)] (empty for an empty node)."""
    sub = _first(_fields_of(grade9), 1)
    if sub is None:
        return []
    six = _first(_fields_of(sub), 6)
    if six is None:
        return []
    params = _first(_fields_of(six), 2)
    out = []
    for f, _w, v in decode(params or b""):
        if f == 3:
            entry = _fields_of(v)
            out.append((_first(entry, 1), _first(entry, 2, b"")))
    return out


def _value(value_fields):
    field, _wire, value = decode(value_fields)[0]
    if field == 1:
        return struct.unpack("<f", value)[0]
    if field == 5:
        return value.decode("utf-8", "replace")
    return value


def _edit_grade_params(grade9, keep):
    """graph.7.9 with only the grade parameters keep(param id) is true for; every other field as it was."""
    out = []
    for f, w, v in decode(grade9):
        if f != 1:
            out.append((f, w, v))
            continue
        sub = []
        for f1, w1, v1 in decode(v):
            if f1 != 6:
                sub.append((f1, w1, v1))
                continue
            six = []
            for f6, w6, v6 in decode(v1):
                if f6 != 2:
                    six.append((f6, w6, v6))
                    continue
                params = [(f2, w2, v2) for f2, w2, v2 in decode(v6)
                          if f2 != 3 or keep(_first(_fields_of(v2), 1))]
                six.append((f6, w6, encode(params)))
            sub.append((f1, w1, encode(six)))
        out.append((f, w, encode(sub)))
    return encode(out)


class Carried(object):
    """A node read back from a grade: written back with every field it had, but in its new place (its number and
    position) and with any Resolve FX instance named anew, as Resolve does on applying a .drx."""

    def __init__(self, fields):
        self.raw = list(fields)
        self.label = (_first(self.raw, 6, b"") or b"").decode("utf-8", "replace")

    @property
    def grade(self):
        return _first(self.raw, 9, b"")

    @property
    def settings(self):
        return _first(self.raw, 10, b"")

    def params(self):
        return [(pid, _value(v)) for pid, v in _grade_params(self.grade)]

    def lut(self):
        """The LUT or DCTL on the node, as written ("\\" between folders), or ""."""
        return next((v for pid, v in self.params() if pid == LUT_PATH), "")

    def ofx(self):
        return read_ofx(self.settings)

    def _replace(self, number, value):
        self.raw = [(f, w, value if f == number else v) for f, w, v in self.raw]

    def drop_lut(self):
        """Take the LUT or DCTL off the node, leaving every other parameter of its grade."""
        self._replace(9, _edit_grade_params(self.grade, lambda pid: pid not in (LUT_KIND, LUT_PATH)))

    def set_ofx(self, ofx):
        """Put a Resolve FX (an Ofx) on the node in place of any it had; None takes it off."""
        self.new_ofx = (ofx,)

    def fields(self, i, x, y):
        out = [(1, 0, i), (2, 0, i), (4, 0, x), (5, 0, y)]
        if self.label:
            out.append((6, 2, self.label.encode("utf-8")))
        for f, w, v in self.raw:
            if f in (1, 2, 4, 5, 6, 12):
                continue  # its place and label (above), and a stamp Resolve writes itself on every node
            out.append((f, w, self._settings_bytes(i) if f == 10 else v))
        return out

    def _settings_bytes(self, i):
        settings = _settings_of(self.settings)
        if hasattr(self, "new_ofx"):
            ofx = self.new_ofx[0]
            kept = [(sid, value) for sid, value in settings if sid not in OFX_SETTINGS]
            settings = kept + ([(sid, encode(value)) for sid, value in ofx.settings(i)] if ofx is not None else [])
        else:
            # A Resolve FX carried as it was, its instance named for this node.
            instance = encode([(5, 2, ("%s_%s_%d" % (OFX_CONTEXT, uuid.uuid4(), i)).encode("utf-8"))])
            settings = [(sid, instance if sid == OFX_INSTANCE else value) for sid, value in settings]
        return encode([(1, 2, [(1, 0, sid), (2, 2, value)]) for sid, value in settings])


def read_tree(message):
    """The clip grade message -> its nodes as Carried, in order from the input to the output. Only a serial tree of
    corrector nodes (each joined to the next, nothing in parallel or layered) is read; anything else raises DrxError
    saying what it found."""
    top = _fields_of(message)
    graph = _first(top, 1)
    if graph is None:
        raise DrxError("the grade has no node graph")
    g = _fields_of(graph)
    nodes, links = {}, []
    for f, _w, v in g:
        if f == 7:
            fields = _fields_of(v)
            nodes[_first(fields, 1)] = fields
        elif f == 8:
            links.append(_fields_of(v))
    if not nodes:
        raise DrxError("the grade has no nodes")
    for fields in nodes.values():
        if _first(fields, 8) != CORRECTOR:
            raise DrxError("the grade has a node that is not a corrector node (a mixer or a key node), so it is not a "
                           "single row of nodes")
    first = _first(_fields_of(_first(_fields_of(_first(g, 9, b"")), 3, b"")), 4)
    last = _first(_fields_of(_first(_fields_of(_first(g, 10, b"")), 3, b"")), 4)
    following = {}
    for link in links:
        source, target = _first(link, 1), _first(link, 3)
        if _first(link, 5, 64) != 64 or _first(link, 6, 64) != 64 or source in following:
            raise DrxError("the grade's nodes are not joined in a single row (a node feeds two others, or a key "
                           "input is used)")
        following[source] = target
    order, at = [], first
    while at in nodes and at not in order:
        order.append(at)
        at = following.get(at)
    if len(order) != len(nodes) or not order or order[-1] != last or len(links) != len(nodes) - 1:
        raise DrxError("the grade's %d nodes are not a single row from the input to the output" % len(nodes))
    return [Carried(nodes[i]) for i in order]
