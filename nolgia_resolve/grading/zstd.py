# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Read a Zstandard frame (RFC 8878), in Python's standard library alone.

DaVinci Resolve compresses the grade inside a .drx it exports (a gallery still) with Zstandard. Its scripting has no
call that reads a node's values or its Resolve FX settings, so the plugin reads the grade from such a still. This is
a decoder only, for single frames without a dictionary: raw, RLE and compressed blocks, Huffman coded literals, FSE
coded sequences and repeat offsets. Python 3.14's compression.zstd is used when it is there.
"""

MAGIC = 0xFD2FB528
SKIPPABLE = 0x184D2A50  # the low four bits are free

# Literals lengths and match lengths: (baseline, extra bits) per code (RFC 8878 3.1.1.3.2.1.1).
LL_CODES = [(i, 0) for i in range(16)] + [
    (16, 1), (18, 1), (20, 1), (22, 1), (24, 2), (28, 2), (32, 3), (40, 3), (48, 4), (64, 6), (128, 7), (256, 8),
    (512, 9), (1024, 10), (2048, 11), (4096, 12), (8192, 13), (16384, 14), (32768, 15), (65536, 16)]
ML_CODES = [(i + 3, 0) for i in range(32)] + [
    (35, 1), (37, 1), (39, 1), (41, 1), (43, 2), (47, 2), (51, 3), (59, 3), (67, 4), (83, 4), (99, 5), (131, 7),
    (259, 8), (515, 9), (1027, 10), (2051, 11), (4099, 12), (8195, 13), (16387, 14), (32771, 15), (65539, 16)]

# The predefined distributions (RFC 8878 3.1.1.3.2.2).
LL_DEFAULT = ([4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 2, 1, 1, 1, 1, 1,
               -1, -1, -1, -1], 6)
ML_DEFAULT = ([1, 4, 3, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
               1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -1, -1, -1, -1, -1, -1, -1], 6)
OF_DEFAULT = ([1, 1, 1, 1, 1, 1, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -1, -1, -1, -1, -1], 5)

MAX_OUTPUT = 64 * 1024 * 1024


class ZstdError(ValueError):
    pass


def decompress(data, max_output=MAX_OUTPUT):
    """Every frame in data, decoded and joined (skippable frames are skipped)."""
    try:
        from compression import zstd as std  # Python 3.14
    except ImportError:
        std = None
    if std is not None:
        try:
            return std.decompress(bytes(data))
        except Exception:
            pass  # fall through to our own reader, which says what it found wrong
    data = bytes(data)
    out, pos = bytearray(), 0
    while pos < len(data):
        if len(data) - pos < 4:
            raise ZstdError("trailing bytes after the last frame")
        magic = int.from_bytes(data[pos:pos + 4], "little")
        if magic & 0xFFFFFFF0 == SKIPPABLE:
            size = int.from_bytes(data[pos + 4:pos + 8], "little")
            pos += 8 + size
            continue
        if magic != MAGIC:
            raise ZstdError("not a Zstandard frame")
        frame, pos = _frame(data, pos + 4, max_output - len(out))
        out += frame
    return bytes(out)


# ------------------------------------------------------------------ bit readers

class _Forward(object):
    """Bits from the start, least significant first (FSE table descriptions)."""

    def __init__(self, data, pos, end):
        self.value = int.from_bytes(data[pos:end], "little")
        self.bit = 0
        self.start = pos

    def peek(self, n):
        return (self.value >> self.bit) & ((1 << n) - 1)

    def skip(self, n):
        self.bit += n

    def bytes_used(self):
        return (self.bit + 7) // 8


class _Backward(object):
    """Bits from the end: the last byte's highest set bit marks the start; read most significant first."""

    def __init__(self, data):
        if not data or data[-1] == 0:
            raise ZstdError("a bit stream without its end mark")
        self.value = int.from_bytes(data, "little")
        self.left = len(data) * 8 - (8 - data[-1].bit_length()) - 1

    def read(self, n):
        if n == 0:
            return 0
        self.left -= n
        if self.left >= 0:
            return (self.value >> self.left) & ((1 << n) - 1)
        return (self.value << -self.left) & ((1 << n) - 1)  # past the start: zeros

    def peek(self, n):
        if self.left >= n:
            return (self.value >> (self.left - n)) & ((1 << n) - 1)
        return (self.value << (n - self.left)) & ((1 << n) - 1)

    def skip(self, n):
        self.left -= n


# ------------------------------------------------------------------ FSE

def _read_ncount(data, pos, end, max_symbol, max_log):
    """An FSE table description -> (normalized counts, accuracy log, bytes read)."""
    bits = _Forward(data, pos, end)
    log = bits.peek(4) + 5
    bits.skip(4)
    if log > max_log:
        raise ZstdError("an FSE table of accuracy %d (at most %d here)" % (log, max_log))
    remaining = (1 << log) + 1
    threshold = 1 << log
    nbits = log + 1
    counts = []
    previous_zero = False
    while remaining > 1 and len(counts) <= max_symbol:
        if previous_zero:
            while True:
                repeat = bits.peek(2)
                bits.skip(2)
                counts.extend([0] * repeat)
                if repeat != 3:
                    break
            if len(counts) > max_symbol:
                break
        biggest = (2 * threshold - 1) - remaining
        low = bits.peek(nbits - 1)
        if low < biggest:
            count = low
            bits.skip(nbits - 1)
        else:
            count = bits.peek(nbits)
            if count >= threshold:
                count -= biggest
            bits.skip(nbits)
        count -= 1
        remaining -= -count if count < 0 else count
        counts.append(count)
        previous_zero = count == 0
        while remaining < threshold:
            nbits -= 1
            threshold >>= 1
    if remaining != 1 or len(counts) > max_symbol + 1:
        raise ZstdError("an FSE table description that does not add up")
    if bits.bytes_used() > end - pos:
        raise ZstdError("an FSE table description longer than its block")
    return counts, log, bits.bytes_used()


def _fse_table(counts, log):
    """[(symbol, bits to read, base of the next state)] for each state."""
    size = 1 << log
    symbols = [0] * size
    high = size - 1
    following = {}
    for s, c in enumerate(counts):
        if c == -1:
            symbols[high] = s
            high -= 1
            following[s] = 1
        else:
            following[s] = c
    step = (size >> 1) + (size >> 3) + 3
    position = 0
    for s, c in enumerate(counts):
        for _ in range(max(c, 0)):
            symbols[position] = s
            position = (position + step) & (size - 1)
            while position > high:
                position = (position + step) & (size - 1)
    if position != 0:
        raise ZstdError("an FSE table that does not fill")
    table = []
    for u in range(size):
        s = symbols[u]
        state = following[s]
        following[s] += 1
        nb = log - (state.bit_length() - 1)
        table.append((s, nb, (state << nb) - size))
    return table


def _rle_table(symbol):
    return [(symbol, 0, 0)]


# ------------------------------------------------------------------ Huffman

def _huffman_table(data, pos, end):
    """The literals' Huffman tree description -> ((max bits, [(symbol, bits)] by peek), bytes read)."""
    header = data[pos]
    if header < 128:
        size = header
        if pos + 1 + size > end:
            raise ZstdError("a Huffman description longer than its block")
        counts, log, used = _read_ncount(data, pos + 1, pos + 1 + size, 255, 6)
        table = _fse_table(counts, log)
        stream = _Backward(data[pos + 1 + used:pos + 1 + size])
        s1, s2 = stream.read(log), stream.read(log)
        weights = []
        while True:
            sym, nb, base = table[s1]
            weights.append(sym)
            s1 = base + stream.read(nb)
            if stream.left < 0:
                weights.append(table[s2][0])
                break
            sym, nb, base = table[s2]
            weights.append(sym)
            s2 = base + stream.read(nb)
            if stream.left < 0:
                weights.append(table[s1][0])
                break
            if len(weights) > 255:
                raise ZstdError("too many Huffman weights")
        read = 1 + size
    else:
        count = header - 127
        size = (count + 1) // 2
        if pos + 1 + size > end:
            raise ZstdError("a Huffman description longer than its block")
        weights = []
        for i in range(count):
            byte = data[pos + 1 + i // 2]
            weights.append(byte >> 4 if i % 2 == 0 else byte & 15)
        read = 1 + size
    total = sum(1 << (w - 1) for w in weights if w)
    if total == 0:
        raise ZstdError("a Huffman description with no symbol")
    max_bits = total.bit_length()
    rest = (1 << max_bits) - total
    if rest & (rest - 1):
        raise ZstdError("a Huffman description that cannot be completed")
    weights.append(rest.bit_length())
    if max_bits > 11:
        raise ZstdError("a Huffman code longer than 11 bits")
    decode = []
    for weight in range(1, max_bits + 1):
        for symbol, w in enumerate(weights):
            if w == weight:
                decode.extend([(symbol, max_bits + 1 - w)] * (1 << (w - 1)))
    return (max_bits, decode), read


def _huffman_stream(stream, table, count):
    max_bits, decode = table
    bits = _Backward(stream)
    out = bytearray(count)
    for i in range(count):
        symbol, nb = decode[bits.peek(max_bits)]
        out[i] = symbol
        bits.skip(nb)
    if bits.left != 0:
        raise ZstdError("a Huffman stream of the wrong length")
    return out


# ------------------------------------------------------------------ blocks

class _State(object):
    def __init__(self):
        self.huffman = None
        self.tables = {"ll": None, "of": None, "ml": None}
        self.reps = [1, 4, 8]


def _literals(data, pos, end, state):
    """-> (literals, position after the literals section)."""
    head = data[pos]
    kind, form = head & 3, (head >> 2) & 3
    if kind in (0, 1):
        if form in (0, 2):
            size, pos = head >> 3, pos + 1
        elif form == 1:
            size, pos = (head >> 4) + (data[pos + 1] << 4), pos + 2
        else:
            size, pos = (head >> 4) + (data[pos + 1] << 4) + (data[pos + 2] << 12), pos + 3
        if kind == 0:
            if pos + size > end:
                raise ZstdError("raw literals longer than their block")
            return bytearray(data[pos:pos + size]), pos + size
        return bytearray(data[pos:pos + 1]) * size, pos + 1
    width, length = {0: (10, 3), 1: (10, 3), 2: (14, 4), 3: (18, 5)}[form]
    value = int.from_bytes(data[pos:pos + length], "little")
    regenerated = (value >> 4) & ((1 << width) - 1)
    compressed = (value >> (4 + width)) & ((1 << width) - 1)
    pos += length
    stop = pos + compressed
    if stop > end:
        raise ZstdError("compressed literals longer than their block")
    if kind == 2:
        state.huffman, used = _huffman_table(data, pos, stop)
        pos += used
    elif state.huffman is None:
        raise ZstdError("literals that reuse a Huffman table there is none of")
    if form == 0:
        return _huffman_stream(data[pos:stop], state.huffman, regenerated), stop
    sizes = [int.from_bytes(data[pos + 2 * i:pos + 2 * i + 2], "little") for i in range(3)]
    pos += 6
    sizes.append(stop - pos - sum(sizes))
    if sizes[3] < 0:
        raise ZstdError("a Huffman jump table past its block")
    each = (regenerated + 3) // 4
    counts = [each, each, each, regenerated - 3 * each]
    out = bytearray()
    for size, count in zip(sizes, counts):
        out += _huffman_stream(data[pos:pos + size], state.huffman, count)
        pos += size
    return out, stop


def _seq_table(mode, data, pos, end, default, max_symbol, max_log, state, key):
    if mode == 0:
        table = _fse_table(*default)
    elif mode == 1:
        table = _rle_table(data[pos])
        pos += 1
    elif mode == 2:
        counts, log, used = _read_ncount(data, pos, end, max_symbol, max_log)
        table = _fse_table(counts, log)
        pos += used
    else:
        table = state.tables[key]
        if table is None:
            raise ZstdError("sequences that repeat a table there is none of")
    state.tables[key] = table
    return table, pos


def _log_of(table):
    return (len(table) - 1).bit_length()


def _block(data, pos, end, out, state):
    literals, pos = _literals(data, pos, end, state)
    head = data[pos]
    if head == 0:
        out += literals
        return
    if head < 128:
        count, pos = head, pos + 1
    elif head < 255:
        count, pos = ((head - 128) << 8) + data[pos + 1], pos + 2
    else:
        count, pos = data[pos + 1] + (data[pos + 2] << 8) + 0x7F00, pos + 3
    modes = data[pos]
    pos += 1
    ll, pos = _seq_table(modes >> 6, data, pos, end, LL_DEFAULT, 35, 9, state, "ll")
    of, pos = _seq_table((modes >> 4) & 3, data, pos, end, OF_DEFAULT, 31, 8, state, "of")
    ml, pos = _seq_table((modes >> 2) & 3, data, pos, end, ML_DEFAULT, 52, 9, state, "ml")
    bits = _Backward(data[pos:end])
    s_ll, s_of, s_ml = bits.read(_log_of(ll)), bits.read(_log_of(of)), bits.read(_log_of(ml))
    reps = state.reps
    lit = 0
    for n in range(count):
        of_code, ll_code, ml_code = of[s_of][0], ll[s_ll][0], ml[s_ml][0]
        if ll_code > 35 or ml_code > 52:
            raise ZstdError("a sequence code out of range")
        offset = (1 << of_code) + bits.read(of_code)
        base, extra = ML_CODES[ml_code]
        match = base + bits.read(extra)
        base, extra = LL_CODES[ll_code]
        length = base + bits.read(extra)
        if offset > 3:
            offset -= 3
            reps = [offset, reps[0], reps[1]]
        else:
            which = offset - 1 + (1 if length == 0 else 0)
            if which == 0:
                offset = reps[0]
            elif which == 1:
                offset = reps[1]
                reps = [reps[1], reps[0], reps[2]]
            elif which == 2:
                offset = reps[2]
                reps = [reps[2], reps[0], reps[1]]
            else:
                offset = reps[0] - 1
                reps = [offset, reps[0], reps[1]]
        if n != count - 1:
            _, nb, nxt = ll[s_ll]
            s_ll = nxt + bits.read(nb)
            _, nb, nxt = ml[s_ml]
            s_ml = nxt + bits.read(nb)
            _, nb, nxt = of[s_of]
            s_of = nxt + bits.read(nb)
        if lit + length > len(literals):
            raise ZstdError("a sequence with more literals than the block has")
        out += literals[lit:lit + length]
        lit += length
        if offset <= 0 or offset > len(out):
            raise ZstdError("a match that reaches before the start")
        start = len(out) - offset
        if match <= offset:
            out += out[start:start + match]
        else:
            for i in range(match):
                out.append(out[start + i])
    if bits.left > 0:
        raise ZstdError("a sequence stream with bits left over")
    state.reps = reps
    out += literals[lit:]


def _frame(data, pos, room):
    if pos >= len(data):
        raise ZstdError("a frame without its header")
    fhd = data[pos]
    pos += 1
    fcs_flag, single, checksum, dict_flag = fhd >> 6, (fhd >> 5) & 1, (fhd >> 2) & 1, fhd & 3
    if fhd & 8:
        raise ZstdError("a frame header with its reserved bit set")
    if not single:
        pos += 1  # the window descriptor: the whole output is kept, so no window is needed
    dict_size = (0, 1, 2, 4)[dict_flag]
    if dict_size and int.from_bytes(data[pos:pos + dict_size], "little"):
        raise ZstdError("a frame that needs a dictionary")
    pos += dict_size
    fcs_size = (1 if single else 0, 2, 4, 8)[fcs_flag]
    content = None
    if fcs_size:
        content = int.from_bytes(data[pos:pos + fcs_size], "little") + (256 if fcs_size == 2 else 0)
        pos += fcs_size
        if content > room:
            raise ZstdError("a frame of %d bytes, more than allowed here" % content)
    out = bytearray()
    state = _State()
    while True:
        if pos + 3 > len(data):
            raise ZstdError("a block header past the end")
        head = int.from_bytes(data[pos:pos + 3], "little")
        pos += 3
        last, kind, size = head & 1, (head >> 1) & 3, head >> 3
        if kind == 0:
            if pos + size > len(data):
                raise ZstdError("a raw block past the end")
            out += data[pos:pos + size]
            pos += size
        elif kind == 1:
            out += data[pos:pos + 1] * size
            pos += 1
        elif kind == 2:
            if pos + size > len(data):
                raise ZstdError("a compressed block past the end")
            _block(data, pos, pos + size, out, state)
            pos += size
        else:
            raise ZstdError("a reserved block type")
        if len(out) > room:
            raise ZstdError("more output than allowed here")
        if last:
            break
    if checksum:
        pos += 4  # xxHash64 is not checked: the protobuf inside is read field by field and checked there
    if content is not None and content != len(out):
        raise ZstdError("a frame that says %d bytes and holds %d" % (content, len(out)))
    return bytes(out), pos
