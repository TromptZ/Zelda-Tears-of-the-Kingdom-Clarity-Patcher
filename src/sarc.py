"""
SARC archives and the game's RomFS, for the TotK Clarity Patcher.

What this module knows about the files it touches:

  * ``Pack/EnvPalette.pack.zs`` and ``Pack/CavePalette.pack.zs`` are zstd
    frames compressed with the game's ``pack.zsdic`` dictionary.  Decompressed
    they are SARC archives (the container Nintendo uses for its packs), whose
    members are the ``.bgyml`` palette tables.

  * A SARC is: 'SARC' + u16 header size + u16 byte-order mark (FFFE = little
    endian) + u32 file size + u32 data start, then an 'SFAT' table (one 16
    byte entry per member), then an 'SFNT' string table (the member names,
    each padded to a 4 byte boundary), then the member data itself, each
    member starting on an 8 byte boundary.

  * The zstd dictionaries live in ``Pack/ZsDic.pack.zs``, itself a SARC
    (compressed without a dictionary) holding ``zs.zsdic``,
    ``pack.zsdic`` and ``bcett.byml.zsdic``.

Everything here is read-only with regard to the game: the RomFS image is
opened 'rb' and never written; the dictionaries are taken in memory only.
"""

import hashlib
import json
import os
import struct

try:
    from compression import zstd
except ImportError:      # pragma: no cover - only on a runtime without PEP 784
    zstd = None

SARC_MAGIC = b"SARC"
SFAT_MAGIC = b"SFAT"
SFNT_MAGIC = b"SFNT"
BOM_LE = b"\xff\xfe"

HEADER_SIZE = 0x14
SFAT_FLAG = 0x000C
SFAT_EXTRA = 0x65
SFNT_HEADER = 8
NAME_ALIGN = 4
DEFAULT_DATA_ALIGN = 8

PACK_DICTIONARY = "pack.zsdic"
ZSDIC_PATH = "Pack/ZsDic.pack.zs"


class SarcError(Exception):
    """The file is not the SARC the game uses, or its tables are broken."""


class RomfsError(Exception):
    """The game's RomFS could not be read."""


def require_zstd():
    if zstd is None:
        raise RomfsError(
            "this build of Python has no zstd support (compression.zstd); "
            "use the runtime that ships with the patcher")
    return zstd


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def align_up(value, alignment):
    return (value + alignment - 1) // alignment * alignment


class SarcArchive:
    """A SARC archive: its members and the tables that describe them."""

    def __init__(self, data):
        self.data = bytes(data)
        if len(self.data) < HEADER_SIZE + 12:
            raise SarcError("the file is too small to be a SARC archive")
        if self.data[:4] != SARC_MAGIC or self.data[6:8] != BOM_LE:
            raise SarcError("not a SARC archive")
        self.header, self.size, self.data_start = struct.unpack_from("<HxxII", self.data, 4)
        if self.size != len(self.data):
            raise SarcError("the archive says it is %d bytes but holds %d"
                            % (self.size, len(self.data)))
        if self.data[self.header:self.header + 4] != SFAT_MAGIC:
            raise SarcError("the archive has no SFAT table")
        self.sfat_flag = struct.unpack_from("<H", self.data, self.header + 4)[0]
        self.count = struct.unpack_from("<H", self.data, self.header + 6)[0]
        self.sfat_extra = struct.unpack_from("<I", self.data, self.header + 8)[0]
        self.names_at = self.header + 12 + self.count * 16
        if self.data[self.names_at:self.names_at + 4] != SFNT_MAGIC:
            raise SarcError("the archive has no SFNT table")
        self.strings_at = self.names_at + SFNT_HEADER

        self.entries = []          # (name, node offset, tag, lo, hi)
        self._members = {}         # name -> (absolute start, absolute end)
        for i in range(self.count):
            node = self.header + 12 + i * 16
            tag, attr, lo, hi = struct.unpack_from("<4I", self.data, node)
            off = self.strings_at + (attr & 0xFFFFFF) * NAME_ALIGN
            end = self.data.find(b"\0", off, self.data_start)
            if end < 0:
                raise SarcError("a member name is not terminated")
            name = self.data[off:end].decode("utf-8", "replace")
            if hi < lo:
                raise SarcError("member %r has a broken extent" % name)
            self.entries.append((name, node, tag, lo, hi))
            self._members[name] = (self.data_start + lo, self.data_start + hi)

    # -- members ----------------------------------------------------------
    def names(self):
        return [e[0] for e in self.entries]

    def members(self):
        """[(name, bytes)] in SFAT order."""
        return [(name, self.data[lo:hi]) for name, (lo, hi) in self._members.items()]

    def member(self, name):
        lo, hi = self._members[name]
        return self.data[lo:hi]

    def member_range(self, name):
        return self._members[name]

    def has_member(self, name):
        return name in self._members

    def alignment(self):
        """The boundary the member data starts on (16, 8 or 4 bytes)."""
        for candidate in (16, 8, 4):
            if self._fits_alignment(candidate):
                return candidate
        return NAME_ALIGN

    def _fits_alignment(self, alignment):
        previous_end = None
        for _, _, _, lo, hi in self.entries:
            if lo % alignment:
                return False
            if previous_end is not None:
                if lo < previous_end or align_up(previous_end, alignment) != lo:
                    return False
            previous_end = hi
        return True

    # -- writing ----------------------------------------------------------
    def patch_members(self, replacements):
        """The archive with `replacements` ({name: bytes}) put in place.

        Only members of the same size are accepted: the patch never moves a
        byte of the archive, so every table, every padding byte and every
        offset stays exactly as it was.  This is what the game's own runtime
        expects from a mod's pack.
        """
        out = bytearray(self.data)
        for name, payload in replacements.items():
            if name not in self._members:
                raise SarcError("the archive has no member %r" % name)
            lo, hi = self._members[name]
            if len(payload) != hi - lo:
                raise SarcError("member %r changes size (%d -> %d bytes)"
                                % (name, hi - lo, len(payload)))
            out[lo:hi] = payload
        return bytes(out)

    def rebuild(self, members, alignment=None):
        """A new archive with `members` ([(name, bytes)]), same layout.

        The member names must be the ones this archive has: the string table
        is copied as it is, so every name keeps its place.  With the same
        member sizes the result is byte for byte this archive; different sizes
        move the members that follow and the SFAT offsets are updated, while
        the names stay where they are.
        """
        members = list(members)
        given = [name for name, _ in members]
        if given != self.names():
            raise SarcError("rebuild() keeps the member names; use build_sarc() "
                            "for an archive with other names")
        if alignment is None:
            alignment = self.alignment()

        data = bytearray()
        extents = {}
        for name, payload in members:
            if data:
                data += b"\0" * (align_up(len(data), alignment) - len(data))
            extents[name] = (len(data), len(data) + len(payload))
            data += payload

        out = bytearray(self.data[:self.data_start])
        out += data
        struct.pack_into("<I", out, 8, len(out))
        for i, (name, payload) in enumerate(members):
            node = self.header + 12 + i * 16
            tag = self.entries[i][2]
            attr = struct.unpack_from("<I", out, node + 4)[0]
            lo, hi = extents[name]
            struct.pack_into("<4I", out, node, tag, attr, lo, hi)
        return bytes(out)


def build_sarc(members, alignment=DEFAULT_DATA_ALIGN):
    """A fresh SARC archive with `members` ([(name, bytes)]).

    Used to build the synthetic archives of the self test; the layout follows
    the game's: 'SFAT' with 16 byte entries, 'SFNT' with 4 byte aligned names,
    member data on an alignment boundary.
    """
    members = list(members)
    if not members:
        raise SarcError("an archive needs at least one member")

    strings = bytearray()
    offsets = {}
    for name, payload in members:
        offsets[name] = len(strings)
        strings += name.encode("utf-8") + b"\0"
        strings += b"\0" * (align_up(len(strings), NAME_ALIGN) - len(strings))

    data = bytearray()
    extents = {}
    for name, payload in members:
        if data:
            data += b"\0" * (align_up(len(data), alignment) - len(data))
        extents[name] = (len(data), len(data) + len(payload))
        data += payload

    header = HEADER_SIZE
    sfat_at = header
    count = len(members)
    names_at = sfat_at + 12 + count * 16
    names_data_at = names_at + SFNT_HEADER
    data_start = align_up(names_data_at + len(strings), 16)

    out = bytearray(data_start + len(data))
    out[0:4] = SARC_MAGIC
    # the byte order mark of the game is the bytes FF FE (0xFEFF read as a
    # little endian number)
    struct.pack_into("<HHII", out, 4, header, 0xFEFF, len(out), data_start)
    out[sfat_at:sfat_at + 4] = SFAT_MAGIC
    struct.pack_into("<Hxx", out, sfat_at + 4, SFAT_FLAG)
    struct.pack_into("<H", out, sfat_at + 6, count)
    struct.pack_into("<I", out, sfat_at + 8, SFAT_EXTRA)
    for i, (name, payload) in enumerate(members):
        node = sfat_at + 12 + i * 16
        lo, hi = extents[name]
        struct.pack_into("<4I", out, node, 0, 0x01000000 | (offsets[name] // NAME_ALIGN), lo, hi)
    out[names_at:names_at + 4] = SFNT_MAGIC
    struct.pack_into("<I", out, names_at + 4, SFNT_HEADER)
    out[names_data_at:names_data_at + len(strings)] = strings
    out[data_start:data_start + len(data)] = data
    return bytes(out)


class Romfs:
    """Read-only access to the game's RomFS image and its index."""

    def __init__(self, romfs_dir):
        self.dir = os.path.abspath(romfs_dir)
        self.index_path = os.path.join(self.dir, "index.json")
        self.image_path = os.path.join(self.dir, "romfs.bin")
        if not os.path.isfile(self.index_path):
            raise RomfsError("the game folder has no romfs/index.json")
        if not os.path.isfile(self.image_path):
            raise RomfsError("the game folder has no romfs/romfs.bin")
        with open(self.index_path, "rb") as f:
            index = json.loads(f.read().decode("utf-8"))
        self.files = {e["path"]: e for e in index.get("files", [])}
        if not self.files:
            raise RomfsError("the RomFS index lists no files")
        self._image = None
        self._dictionaries = None
        self._pack_dictionary = None

    # -- reading ----------------------------------------------------------
    def _file(self):
        if self._image is None:
            self._image = open(self.image_path, "rb")
        return self._image

    def close(self):
        if self._image is not None:
            try:
                self._image.close()
            finally:
                self._image = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def has(self, path):
        return path in self.files

    def read(self, path):
        """The bytes of a RomFS file (read only, straight from the image)."""
        entry = self.files.get(path)
        if entry is None:
            raise RomfsError("the game files have no %s" % path)
        f = self._file()
        f.seek(entry["offset"])
        data = f.read(entry["size"])
        if len(data) != entry["size"]:
            raise RomfsError("%s is truncated in the game's files" % path)
        return data

    # -- zstd -------------------------------------------------------------
    def _zsdic_members(self):
        require_zstd()
        raw = self.read(ZSDIC_PATH)
        archive = SarcArchive(zstd.decompress(raw))
        return archive.members()

    def dictionaries(self):
        """{dictionary id: ZstdDict} of the game's Pack/ZsDic.pack.zs."""
        if self._dictionaries is not None:
            return self._dictionaries
        out = {}
        for name, payload in self._zsdic_members():
            if not name.endswith(".zsdic"):
                continue
            try:
                dictionary = zstd.ZstdDict(payload)
            except ValueError:
                continue
            out[dictionary.dict_id] = dictionary
        if not out:
            raise RomfsError("the game's dictionary pack holds no dictionary")
        self._dictionaries = out
        return out

    def dictionary(self, name=PACK_DICTIONARY):
        """The dictionary `name` ("pack.zsdic"), or None."""
        if self._pack_dictionary is not None:
            return self._pack_dictionary
        for member, payload in self._zsdic_members():
            if member == name:
                self._pack_dictionary = zstd.ZstdDict(payload)
                return self._pack_dictionary
        return None

    def decompress(self, raw, dictionary=None):
        """The contents of a zstd frame, with the game's dictionary."""
        require_zstd()
        info = zstd.get_frame_info(raw)
        if info.dictionary_id and dictionary is None:
            dictionary = self.dictionaries().get(info.dictionary_id)
        if info.dictionary_id and dictionary is None:
            raise RomfsError("the game's files need dictionary %d, which the game "
                              "does not have" % info.dictionary_id)
        if dictionary is None:
            return zstd.decompress(raw)
        return zstd.decompress(raw, zstd_dict=dictionary)

    def compress(self, payload, dictionary, level=19):
        """A zstd frame of `payload`, with the game's dictionary."""
        require_zstd()
        data = zstd.compress(payload, level=level, zstd_dict=dictionary)
        if zstd.decompress(data, zstd_dict=dictionary) != payload:
            raise RomfsError("the compressed file did not come back the same")
        if zstd.get_frame_info(data).dictionary_id != dictionary.dict_id:
            raise RomfsError("the compressed file does not carry the game's dictionary")
        return data
