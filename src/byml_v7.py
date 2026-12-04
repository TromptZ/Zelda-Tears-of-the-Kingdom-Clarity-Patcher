"""
BYML v7 reader/writer for Tears of the Kingdom tables.

Derived from ``C:\\Release_6GB_Patcher\\src\\byml_v7.py`` (Textures2K Patcher by
Trompt, AGPL-3.0-or-later).  The original file is read-only and only knows how
to find one named record and to overwrite a single 32-bit field; this copy adds
what the Clarity Patcher needs:

  * reading and writing a single ``NODE_F32`` (0xD2) leaf in place, by path
    ("/FogEnd", "/YFogColor/A"), without ever re-serialising the document;
  * ``apply_f32_changes()``, which writes a set of float fields and then proves
    that the snapshot of the table changed in exactly those fields and nowhere
    else (same nodes, same order, same types).

Why not a library: oead (the only maintained Python BYML library) supports
BYML v2-v4 (Breath of the Wild / Super Mario Odyssey) and rejects the v7
files Tears of the Kingdom uses; byml-v2 stops at v4 as well.  The v7 readers
that exist are C# (BymlLibrary) and Rust (TotkBits), neither usable from a
portable Python tool.

This module therefore never re-serialises a document: every other byte of the
table (ordering, alignment, key/string tables, unknown node types) is preserved
exactly as Nintendo/the pack author wrote it.  Anything unexpected raises
BymlError instead of guessing.
"""

import struct

LE = "<"
BE = ">"

# v7 node types (EPD / TotkMods research)
NODE_ARRAY = 0xC0
NODE_DICT = 0xC1
NODE_TABLE = 0xC2
NODE_DICT_REMAP = 0xC4
NODE_MONO_ARRAY = 0xC8
NODE_STRING = 0xA0
NODE_BOOL = 0xD0
NODE_S32 = 0xD1
NODE_F32 = 0xD2
NODE_U32 = 0xD3
NODE_S64 = 0xD4
NODE_U64 = 0xD5
NODE_F64 = 0xD6
NODE_NULL = 0xFF

TYPE_NAMES = {
    NODE_ARRAY: "Array", NODE_DICT: "Dict", NODE_TABLE: "Table",
    NODE_DICT_REMAP: "DictRemap", NODE_MONO_ARRAY: "MonoArray",
    NODE_STRING: "String", NODE_BOOL: "Bool", NODE_S32: "S32",
    NODE_F32: "F32", NODE_U32: "U32", NODE_S64: "S64", NODE_U64: "U64",
    NODE_F64: "F64", NODE_NULL: "Null",
}


class BymlError(Exception):
    pass


class BymlV7:
    """Read/write view over a v7 BYML buffer (little or big endian).

    The buffer may be ``bytes`` (read-only) or ``bytearray`` (writable); the
    write helpers refuse a read-only buffer instead of failing obscurely.
    """

    MAX_DEPTH = 16

    def __init__(self, data):
        if len(data) < 12:
            raise BymlError("file too small for a BYML header (%d bytes)" % len(data))
        magic = data[:2]
        if magic == b"YB":
            self.e = LE
        elif magic == b"BY":
            self.e = BE
        else:
            raise BymlError("not a BYML file (magic %r)" % magic)
        self.data = data
        self.version = self.u16(2)
        if self.version != 7:
            raise BymlError(
                "BYML version %d is not supported; this tool handles the v7 "
                "tables Tears of the Kingdom uses (BotW/SMO v2-v4 are a "
                "different format)" % self.version)
        self.key_off, self.str_off, self.root_off = struct.unpack_from(self.e + "III", data, 4)
        for name, off in (("key table", self.key_off), ("root", self.root_off)):
            if off and not 12 <= off < len(data):
                raise BymlError("%s offset 0x%X is outside the file" % (name, off))
        self._keys = None

    # -- primitives -------------------------------------------------------
    def u16(self, off):
        return struct.unpack_from(self.e + "H", self.data, off)[0]

    def u24(self, off):
        b = self.data
        if self.e == LE:
            return b[off] | b[off + 1] << 8 | b[off + 2] << 16
        return b[off + 2] | b[off + 1] << 8 | b[off] << 16

    def u32(self, off):
        return struct.unpack_from(self.e + "I", self.data, off)[0]

    def cstr(self, off):
        end = self.data.find(b"\0", off)
        if end < 0:
            raise BymlError("unterminated string at 0x%X" % off)
        return self.data[off:end].decode("utf-8", "replace")

    # -- structures -------------------------------------------------------
    def table(self, off):
        """0xC2 node: list of strings.  Offsets are relative to the node."""
        if self.data[off] != NODE_TABLE:
            raise BymlError("expected a string table at 0x%X, found type 0x%02X"
                            % (off, self.data[off]))
        n = self.u24(off + 1)
        if off + 4 + n * 4 > len(self.data):
            raise BymlError("string table at 0x%X is truncated" % off)
        return [self.cstr(off + self.u32(off + 4 + i * 4)) for i in range(n)]

    def keys(self):
        if self._keys is None:
            self._keys = self.table(self.key_off) if self.key_off else []
        return self._keys

    def entries(self, off):
        """Dictionary/array node -> [(key or index, type, value, value_offset)]."""
        t = self.data[off]
        if t not in (NODE_DICT, NODE_DICT_REMAP):
            raise BymlError("expected a dictionary at 0x%X, found type 0x%02X"
                            % (off, t))
        n = self.u24(off + 1)
        if off + 4 + n * 8 > len(self.data):
            raise BymlError("dictionary at 0x%X is truncated" % off)
        keys = self.keys()
        out = []
        for i in range(n):
            p = off + 4 + i * 8
            kidx = self.u24(p)
            vt = self.data[p + 3]
            val = self.u32(p + 4)
            key = keys[kidx] if kidx < len(keys) else None
            out.append((key, vt, val, p + 4))
        return out

    def array(self, off):
        if self.data[off] != NODE_ARRAY:
            raise BymlError("expected an array at 0x%X, found type 0x%02X"
                            % (off, self.data[off]))
        n = self.u24(off + 1)
        if off + 4 + n * 4 > len(self.data):
            raise BymlError("array at 0x%X is truncated" % off)
        return [(i, self.data[off + 4 + i * 4], self.u32(off + 4 + i * 4), off + 4 + i * 4)
                for i in range(n)]

    # -- leaves ------------------------------------------------------------
    def leaf(self, path):
        """(type, value_offset) of the leaf at `path`, or None.

        `path` is a slash separated path from the root: "/FogEnd" is a top
        level field, "/YFogColor/A" a field of the nested "YFogColor" table.
        """
        parts = [p for p in path.split("/") if p]
        if not parts:
            return None
        off = self.root_off
        for i, part in enumerate(parts):
            if self.data[off] not in (NODE_DICT, NODE_DICT_REMAP):
                return None
            hit = None
            for key, vt, val, voff in self.entries(off):
                if key == part:
                    hit = (vt, val, voff)
                    break
            if hit is None:
                return None
            vt, val, voff = hit
            if i == len(parts) - 1:
                return vt, voff
            if vt not in (NODE_DICT, NODE_DICT_REMAP):
                return None
            off = val
        return None

    def f32(self, path):
        """The float at `path`, or None when it is missing or not a float."""
        found = self.leaf(path)
        if found is None:
            return None
        vt, voff = found
        if vt != NODE_F32:
            return None
        return struct.unpack_from(self.e + "f", self.data, voff)[0]

    def _writable(self):
        if not isinstance(self.data, (bytearray, memoryview)):
            raise BymlError("this buffer is read-only; work on a bytearray to write")

    def set_f32(self, path, value):
        """Write a float at `path` in place; returns the value it had."""
        self._writable()
        found = self.leaf(path)
        if found is None:
            raise BymlError("no %r field in this table" % path)
        vt, voff = found
        if vt != NODE_F32:
            raise BymlError("%s is %s, expected F32"
                            % (path, TYPE_NAMES.get(vt, hex(vt))))
        old = struct.unpack_from(self.e + "f", self.data, voff)[0]
        struct.pack_into(self.e + "f", self.data, voff, float(value))
        return old

    def set_f32_if_present(self, path, value):
        """Write a float at `path` when it exists and is a float.

        Returns the old value, or None when the field is missing or has
        another type (the table is then left untouched).
        """
        self._writable()
        found = self.leaf(path)
        if found is None:
            return None
        vt, voff = found
        if vt != NODE_F32:
            return None
        old = struct.unpack_from(self.e + "f", self.data, voff)[0]
        struct.pack_into(self.e + "f", self.data, voff, float(value))
        return old

    # -- search -----------------------------------------------------------
    def find_record(self, name):
        """Find the dictionary stored under `name` (e.g. "TextureHeap").

        Returns (dict_offset, [(key, type, value, value_offset), ...]).
        Raises if the name is missing, ambiguous, or not a dictionary.
        """
        hits = []

        def walk_dict(off, depth):
            if depth > self.MAX_DEPTH:
                return
            for key, vt, val, _ in self.entries(off):
                if key == name and vt in (NODE_DICT, NODE_DICT_REMAP):
                    hits.append(val)
                if vt in (NODE_DICT, NODE_DICT_REMAP):
                    walk_dict(val, depth + 1)
                elif vt == NODE_ARRAY:
                    walk_array(val, depth + 1)

        def walk_array(off, depth):
            if depth > self.MAX_DEPTH:
                return
            for _, vt, val, _ in self.array(off):
                if vt in (NODE_DICT, NODE_DICT_REMAP):
                    walk_dict(val, depth + 1)
                elif vt == NODE_ARRAY:
                    walk_array(val, depth + 1)

        root_t = self.data[self.root_off]
        if root_t in (NODE_DICT, NODE_DICT_REMAP):
            walk_dict(self.root_off, 0)
        elif root_t == NODE_ARRAY:
            walk_array(self.root_off, 0)
        else:
            raise BymlError("root node is %s, not a dictionary or array"
                            % TYPE_NAMES.get(root_t, hex(root_t)))

        if not hits:
            raise BymlError("no %r record found in the table" % name)
        if len(hits) > 1:
            raise BymlError("%d %r records found, refusing to guess" % (len(hits), name))
        off = hits[0]
        return off, self.entries(off)

    def get_int(self, name, field="Size"):
        _, ents = self.find_record(name)
        for key, vt, val, voff in ents:
            if key != field:
                continue
            if vt == NODE_S32:
                return struct.unpack_from(self.e + "i", self.data, voff)[0], voff
            if vt == NODE_U32:
                return val, voff
            raise BymlError("%s.%s is %s, expected S32 or U32"
                            % (name, field, TYPE_NAMES.get(vt, hex(vt))))
        raise BymlError("%s has no %r field" % (name, field))

    def set_u32(self, voff, value):
        struct.pack_into(self.e + "I", self.data, voff, value)


def read_heaps(data):
    """Return {name: size} for every dictionary record that has a Size field."""
    d = BymlV7(data)
    out = {}
    root_t = data[d.root_off]
    if root_t not in (NODE_DICT, NODE_DICT_REMAP):
        raise BymlError("root node is not a dictionary")
    for key, vt, val, _ in d.entries(d.root_off):
        if vt in (NODE_DICT, NODE_DICT_REMAP):
            for k2, t2, v2, _ in d.entries(val):
                if t2 not in (NODE_DICT, NODE_DICT_REMAP):
                    continue
                size = None
                for k3, t3, v3, o3 in d.entries(v2):
                    if k3 == "Size" and t3 in (NODE_S32, NODE_U32):
                        size = struct.unpack_from(d.e + "i", data, o3)[0] if t3 == NODE_S32 else v3
                if size is not None:
                    out[k2] = size
    return out


def snapshot(data):
    """Flatten every leaf of the document to (path, type, value).

    Used to prove that a patch changed exactly the values it meant to and
    nothing else, whatever the layout of the table is.  `value` is the raw
    32-bit field of the node (for a float, its bits).
    """
    d = BymlV7(data)
    out = []

    def walk(t, v, path, depth):
        if depth > BymlV7.MAX_DEPTH:
            raise BymlError("document is deeper than %d levels" % BymlV7.MAX_DEPTH)
        if t in (NODE_DICT, NODE_DICT_REMAP):
            for key, vt, val, _ in d.entries(v):
                walk(vt, val, path + "/" + str(key), depth + 1)
        elif t == NODE_ARRAY:
            for i, vt, val, _ in d.array(v):
                walk(vt, val, "%s[%d]" % (path, i), depth + 1)
        else:
            out.append((path, t, v))

    root_t = data[d.root_off]
    walk(root_t, d.root_off, "", 0)
    return out


def apply_f32_changes(data, changes, require=False):
    """Write `changes` ({path: value}) into a copy of `data`, in place.

    Only fields that exist and are floats are written; with `require` a
    missing field is an error instead.  The result is proved with a snapshot
    taken before and after: the same nodes, in the same order, with the same
    types, and only the written fields changed.

    Returns (new_bytes, {path: (old_value, new_value)}).
    """
    buf = bytearray(data)
    before = snapshot(bytes(buf))
    b = BymlV7(buf)
    applied = {}
    for path, value in changes.items():
        old = b.set_f32_if_present(path, value)
        if old is None:
            if require:
                raise BymlError("no float field %r in this table" % path)
            continue
        applied[path] = (old, float(value))
    after = snapshot(bytes(buf))

    if len(before) != len(after):
        raise BymlError("the patch changed the number of nodes")
    for (p1, t1, v1), (p2, t2, v2) in zip(before, after):
        if p1 != p2 or t1 != t2:
            raise BymlError("the patch moved a node (%s -> %s)" % (p1, p2))
        if p1 in applied:
            want = struct.unpack(b.e + "I", struct.pack(b.e + "f", applied[p1][1]))[0]
            if v2 != want:
                raise BymlError("the patch did not take effect on %s" % p1)
        elif v1 != v2:
            raise BymlError("the patch touched unexpected node %s" % p1)
    return bytes(buf), applied
