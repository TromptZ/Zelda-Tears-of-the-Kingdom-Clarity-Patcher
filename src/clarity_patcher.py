#!/usr/bin/env python3
"""
TotK Clarity Patcher 1.0.0
==========================

Makes the sky of Tears of the Kingdom clearer: less fog, softer bloom and
lighter volumetric fog, written straight into the game's own palette tables.

What it does
------------
The game's look is driven by two packs of palette tables:

  * ``Pack/EnvPalette.pack.zs``  - 131 ``ResEnvPalette`` tables (the open
    world, the dungeons, the cutscene skies);
  * ``Pack/CavePalette.pack.zs``  - 19 ``CavePalette`` tables (the caves).

Both are SARC archives (compressed with the game's ``pack.zsdic`` zstd
dictionary) whose members are BYML v7 tables.  This tool reads the originals
from the game's ``romfs`` (read only), rewrites a handful of float fields in
place and writes the result as a mod the game loads from
``<game>\\mods\\<preset>\\romfs``.

Rules it never breaks
---------------------
  * only float fields that already exist are written: a table without
    ``FogEnd`` is copied unchanged, never given new fields;
  * ``FogEnd`` always stays at least 10 units beyond ``FogStart`` (and
    ``FogStart`` 0 stays 0, so only ``FogEnd`` moves);
  * the alpha of ``YFogColor`` stays between 0 and 1, so no shader ever gets
    an inverted value;
  * the game's files are never written: the tool only reads ``romfs`` and
    writes its own folders under ``mods``;
  * every file is written atomically (a temporary file, its SHA-256 checked,
    then renamed over the target) and the previous version is kept in a
    dated backup;
  * a folder under ``mods`` is only written when it carries this tool's
    marker file, so another mod is never overwritten;
  * nothing is written while the game is running.

Commands
--------
  ``clarity_patcher.py``             the window
  ``clarity_patcher.py --selftest``  the tests, in a temporary folder
  ``clarity_patcher.py --smoke``     opens the window and closes it again
  ``clarity_patcher.py --generate --game <folder> --presets balanced,crystal``
                                     without a window

Credits
-------
  * the BYML v7 reader is derived from the Textures2K Patcher by Trompt
    (AGPL-3.0-or-later), see src/byml_v7.py;
  * the SARC/RomFS reader follows the format the game's own runtime uses
    (build-kit/runtime/romfs.c and build-kit/tools/make_romfs_patches.py).
"""

import argparse
import ctypes
import hashlib
import json
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

try:                                  # Windows only; Linux has no wintypes.
    from ctypes import wintypes
except (ImportError, ValueError):     # pragma: no cover - depends on the OS
    wintypes = None

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def resource_path(rel):
    """A bundled file, from the sources or from a one-file PyInstaller build."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(HERE))
    return os.path.join(base, rel)


ASSETS_DIR = resource_path("assets")

import byml_v7
import sarc

VERSION = "1.0.0"
APP_NAME = "TotK Clarity Patcher"
STATE_NAME = "_clarity_patcher.json"
MANIFEST_NAME = "manifest.tsv"
DEFAULT_GAME_DIR = (r"C:\Zelda TotK" if os.name == "nt"
                    else os.path.expanduser("~/Zelda TotK"))
GAME_EXE = "totk.exe"

ENV_PACK = "Pack/EnvPalette.pack.zs"
CAVE_PACK = "Pack/CavePalette.pack.zs"

# The fields the tool touches.  Every role lists the names the game uses for
# it: the open world writes "BloomIntensity", the caves write "BloomIntencity"
# (a misspelling of Nintendo's), and a table only ever gets the fields it
# already has.
ENV_FIELDS = {
    "fog_end": ("/FogEnd",),
    "fog_start": ("/FogStart",),
    "yfog_alpha": ("/YFogColor/A",),
    "volume_mask": ("/VolumeMaskIntensity", "/CalcVolumeMaskIntencity"),
    "bloom": ("/BloomIntensity", "/BloomIntencity"),
}
CAVE_FIELDS = {
    "fog_end": ("/FogEnd",),
    "fog_start": ("/FogStart",),
    "volume_mask": ("/CalcVolumeMaskIntencity", "/VolumeMaskIntensity"),
    "bloom": ("/BloomIntencity", "/BloomIntensity"),
}


class Preset(object):
    """One clarity preset: the multipliers of the two palette packs."""

    def __init__(self, key, folder, env, cave):
        self.key = key
        self.folder = folder
        # env: fog_end, fog_start, yfog_alpha, volume_mask, bloom
        self.env = dict(zip(("fog_end", "fog_start", "yfog_alpha", "volume_mask", "bloom"), env))
        # cave: fog_end, volume_mask, bloom
        self.cave = dict(zip(("fog_end", "volume_mask", "bloom"), cave))


PRESETS = [
    Preset("subtle", "Clarity - Subtle (30%)",
           (1.8, 1.3, 0.70, 0.75, 0.75),
           (1.5, 0.75, 0.75)),
    Preset("balanced", "Clarity - Balanced (60%)",
           (3.0, 1.8, 0.40, 0.50, 0.50),
           (2.2, 0.50, 0.55)),
    Preset("crystal", "Clarity - Crystal Clear (85%)",
           (5.0, 2.5, 0.15, 0.25, 0.35),
           (3.0, 0.30, 0.40)),
]
PRESET_BY_KEY = dict((p.key, p) for p in PRESETS)

# --------------------------------------------------------------------------- #
# languages
# --------------------------------------------------------------------------- #
TEXT = {
    "en": {
        "title": "TotK Clarity Patcher",
        "subtitle": "Clearer skies, softer fog, gentler bloom  -  version {version}",
        "game_folder": "Game folder",
        "game_folder_help": "The folder that holds romfs\\index.json and romfs\\romfs.bin.",
        "browse": "Browse...",
        "ready": "Folder found: {path}",
        "not_ready": "This folder has no game files yet.",
        "presets": "Presets",
        "presets_help": "Pick what to generate. Each one becomes its own mod folder.",
        "caves": "Also apply to the caves (CavePalette)",
        "caves_help": "The caves get gentler values than the open world.",
        "language": "Language",
        "generate": "Generate mods",
        "open_mods": "Open mods folder",
        "log": "Log",
        "working": "Working...",
        "idle": "Ready.",
        "read_game": "Reading the game files (read only)...",
        "read_pack": "{pack}: {files} tables, {changed} changed",
        "backup": "The previous files were kept in {path}",
        "refuse_marker": "The folder {path} was not made by this tool; nothing was written there.",
        "written": "{name}: written ({size})",
        "done": "Done: {count} mod(s) written.",
        "failed": "Could not finish: {reason}",
        "game_running": "The game is running. Close TotK and try again.",
        "no_preset": "Pick at least one preset.",
        "no_game": "Choose the folder with the game's romfs first.",
        "preset_subtle": "Clarity - Subtle (30%)",
        "preset_subtle_help": "Fog 1.8x further, bloom 0.75x, volumetric fog 0.75x.",
        "preset_balanced": "Clarity - Balanced (60%) (Recommended)",
        "preset_balanced_help": "Fog 3x further, bloom 0.5x, volumetric fog 0.5x.",
        "preset_crystal": "Clarity - Crystal Clear (85%)",
        "preset_crystal_help": "Fog 5x further, bloom 0.35x, volumetric fog 0.25x.",
        "preview": "Preview",
        "preview_help": "Vanilla on the left; the selected preset on the right.",
        "preview_vanilla": "Vanilla (original)",
        "preview_none": "Select a preset above to preview",
    },
    "pt": {
        "title": "TotK Clarity Patcher",
        "subtitle": "Céu mais limpo, névoa mais leve, brilho mais suave  -  versão {version}",
        "game_folder": "Pasta do jogo",
        "game_folder_help": "A pasta que contém romfs\\index.json e romfs\\romfs.bin.",
        "browse": "Procurar...",
        "ready": "Pasta encontrada: {path}",
        "not_ready": "Esta pasta ainda não tem os arquivos do jogo.",
        "presets": "Predefinições",
        "presets_help": "Escolha o que gerar. Cada uma vira sua própria pasta de mod.",
        "caves": "Aplicar também às cavernas (CavePalette)",
        "caves_help": "As cavernas recebem valores mais suaves que o mundo aberto.",
        "language": "Idioma",
        "generate": "Gerar mods",
        "open_mods": "Abrir pasta de mods",
        "log": "Registro",
        "working": "Processando...",
        "idle": "Pronto.",
        "read_game": "Lendo os arquivos do jogo (somente leitura)...",
        "read_pack": "{pack}: {files} tabelas, {changed} alteradas",
        "backup": "Os arquivos anteriores foram guardados em {path}",
        "refuse_marker": "A pasta {path} não foi criada por esta ferramenta; nada foi escrito nela.",
        "written": "{name}: gravado ({size})",
        "done": "Concluído: {count} mod(s) gravado(s).",
        "failed": "Não foi possível terminar: {reason}",
        "game_running": "O jogo está aberto. Feche TotK e tente de novo.",
        "no_preset": "Escolha ao menos uma predefinição.",
        "no_game": "Escolha primeiro a pasta com o romfs do jogo.",
        "preset_subtle": "Clarity - Subtle (30%)",
        "preset_subtle_help": "Névoa 1,8x mais longe, brilho 0,75x, névoa volumétrica 0,75x.",
        "preset_balanced": "Clarity - Balanced (60%) (Recomendado)",
        "preset_balanced_help": "Névoa 3x mais longe, brilho 0,5x, névoa volumétrica 0,5x.",
        "preset_crystal": "Clarity - Crystal Clear (85%)",
        "preset_crystal_help": "Névoa 5x mais longe, brilho 0,35x, névoa volumétrica 0,25x.",
        "preview": "Prévia",
        "preview_help": "Vanilla à esquerda; a predefinição escolhida à direita.",
        "preview_vanilla": "Vanilla (original)",
        "preview_none": "Selecione um preset acima para visualizar",
    },
    "es": {
        "title": "TotK Clarity Patcher",
        "subtitle": "Cielo más claro, niebla más suave, brillo más tenue  -  versión {version}",
        "game_folder": "Carpeta del juego",
        "game_folder_help": "La carpeta que contiene romfs\\index.json y romfs\\romfs.bin.",
        "browse": "Buscar...",
        "ready": "Carpeta encontrada: {path}",
        "not_ready": "Esta carpeta todavía no tiene los archivos del juego.",
        "presets": "Preajustes",
        "presets_help": "Elige qué generar. Cada uno será su propia carpeta de mod.",
        "caves": "Aplicar también a las cuevas (CavePalette)",
        "caves_help": "Las cuevas reciben valores más suaves que el mundo abierto.",
        "language": "Idioma",
        "generate": "Generar mods",
        "open_mods": "Abrir carpeta de mods",
        "log": "Registro",
        "working": "Procesando...",
        "idle": "Listo.",
        "read_game": "Leyendo los archivos del juego (solo lectura)...",
        "read_pack": "{pack}: {files} tablas, {changed} modificadas",
        "backup": "Los archivos anteriores se guardaron en {path}",
        "refuse_marker": "La carpeta {path} no fue creada por esta herramienta; no se escribió nada allí.",
        "written": "{name}: escrito ({size})",
        "done": "Listo: {count} mod(s) escritos.",
        "failed": "No se pudo terminar: {reason}",
        "game_running": "El juego está abierto. Cierra TotK e inténtalo de nuevo.",
        "no_preset": "Elige al menos un preajuste.",
        "no_game": "Elige primero la carpeta con el romfs del juego.",
        "preset_subtle": "Clarity - Subtle (30%)",
        "preset_subtle_help": "Niebla 1,8x más lejos, brillo 0,75x, niebla volumétrica 0,75x.",
        "preset_balanced": "Clarity - Balanced (60%) (Recomendado)",
        "preset_balanced_help": "Niebla 3x más lejos, brillo 0,5x, niebla volumétrica 0,5x.",
        "preset_crystal": "Clarity - Crystal Clear (85%)",
        "preset_crystal_help": "Niebla 5x más lejos, brillo 0,35x, niebla volumétrica 0,25x.",
        "preview": "Vista previa",
        "preview_help": "Vanilla a la izquierda; el preajuste elegido a la derecha.",
        "preview_vanilla": "Vanilla (original)",
        "preview_none": "Selecciona un preset arriba para previsualizar",
    },
}

LANGUAGES = (("en", "English"), ("pt", "Português (Brasil)"), ("es", "Español"))


class Lang(object):
    """The words of the window, in one language."""

    def __init__(self, code="en"):
        self.code = code if code in TEXT else "en"
        self.words = TEXT[self.code]

    def t(self, key, **kwargs):
        text = self.words.get(key) or TEXT["en"].get(key, key)
        if kwargs:
            try:
                return text.format(**kwargs)
            except (KeyError, IndexError):
                return text
        return text


def detect_language():
    """The language of Windows, or the locale of a Linux desktop."""
    if os.name != "nt":
        locale = (os.environ.get("LC_ALL")
                  or os.environ.get("LANG") or "").lower()
        if locale.startswith("pt"):
            return "pt"
        if locale.startswith("es"):
            return "es"
        return "en"
    try:
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
    except Exception:
        return "en"
    primary = langid & 0x3FF
    if primary == 0x16:          # Portuguese
        return "pt"
    if primary == 0x0A:          # Spanish
        return "es"
    return "en"


# --------------------------------------------------------------------------- #
# the game must not run while we write
# --------------------------------------------------------------------------- #
TH32CS_SNAPPROCESS = 0x00000002


if wintypes is not None:

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _process_image(kernel32, pid):
    """The full path of a running process, or None when Windows hides it."""
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer,
                                               ctypes.byref(size)):
            return buffer.value
        return None
    finally:
        kernel32.CloseHandle(handle)


def _inside(path, folder):
    """True when path is a file inside folder (Windows path comparison)."""
    try:
        path = os.path.normcase(os.path.abspath(path))
        folder = os.path.normcase(os.path.abspath(folder))
        if folder.endswith(os.sep):
            return path.startswith(folder)
        return path.startswith(folder + os.sep)
    except Exception:
        return False


def process_is_running(exe_name=GAME_EXE, game_dir=None):
    """True when the game, or any program running from game_dir, is active."""
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot in (None, wintypes.HANDLE(-1).value):
            return False
        own_pid = os.getpid()
        wanted = exe_name.lower()
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return False
            while True:
                if entry.szExeFile.lower() == wanted:
                    return True
                if game_dir and entry.th32ProcessID != own_pid:
                    image = _process_image(kernel32, entry.th32ProcessID)
                    if image and _inside(image, game_dir):
                        return True
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    return False
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# the maths of a preset
# --------------------------------------------------------------------------- #
FOG_GAP = 10.0


def field_path(table, paths):
    """The first of `paths` the table really has (as a float), or None."""
    for path in paths:
        if table.f32(path) is not None:
            return path
    return None


def plan_changes(table, fields, multipliers, is_cave=False):
    """The new values of the fields of one table.

    `fields` maps a role to the names the field can have, `multipliers` the
    factors of the preset.  Returns {path: new value}.  Fields the table does
    not have are simply not in the answer, so the table keeps its own shape.

    The fog keeps its shape too: ``FogEnd`` stays at least 10 units beyond
    ``FogStart``; a ``FogStart`` of 0 stays 0 and only ``FogEnd`` moves.
    """
    changes = {}
    fog_end_path = field_path(table, fields["fog_end"])
    fog_start_path = field_path(table, fields.get("fog_start", ()))
    fog_end = table.f32(fog_end_path) if fog_end_path else None
    fog_start = table.f32(fog_start_path) if fog_start_path else None

    if fog_end is not None:
        if fog_start is None or fog_start == 0.0:
            # only the end of the fog moves
            new_end = fog_end * multipliers["fog_end"]
            new_start = 0.0 if fog_start_path else None
        else:
            new_start = fog_start * multipliers.get("fog_start", 1.0)
            new_end = fog_end * multipliers["fog_end"]
            if new_end < new_start + FOG_GAP:
                new_end = new_start + FOG_GAP
        if new_end < FOG_GAP:
            new_end = FOG_GAP
        changes[fog_end_path] = new_end
        if new_start is not None and fog_start_path:
            changes[fog_start_path] = new_start

    if "yfog_alpha" in fields:
        alpha_path = field_path(table, fields["yfog_alpha"])
        if alpha_path:
            alpha = table.f32(alpha_path)
            value = alpha * multipliers["yfog_alpha"]
            changes[alpha_path] = min(1.0, max(0.0, value))

    if "volume_mask" in fields:
        mask_path = field_path(table, fields["volume_mask"])
        if mask_path:
            value = table.f32(mask_path)
            changes[mask_path] = max(0.0, value * multipliers["volume_mask"])

    if "bloom" in fields:
        bloom_path = field_path(table, fields["bloom"])
        if bloom_path:
            value = table.f32(bloom_path)
            changes[bloom_path] = max(0.0, value * multipliers["bloom"])

    return changes


def patch_table(data, fields, multipliers, is_cave=False):
    """One palette table with the preset applied; (new bytes, what changed)."""
    table = byml_v7.BymlV7(data)
    changes = plan_changes(table, fields, multipliers, is_cave)
    if not changes:
        return data, {}
    return byml_v7.apply_f32_changes(data, changes)


# --------------------------------------------------------------------------- #
# writing files safely
# --------------------------------------------------------------------------- #
def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write(path, data):
    """Write `data` to `path` without ever leaving half a file behind."""
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    with open(tmp, "rb") as f:
        written = f.read()
    if hashlib.sha256(written).hexdigest() != hashlib.sha256(data).hexdigest():
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise IOError("the file could not be written completely")
    os.replace(tmp, path)


def backup_file(path, root):
    """Keep the file that is about to be replaced, with the date and time."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = os.path.join(root, stamp, os.path.basename(path))
    if os.path.exists(target):
        # two writes in the same second: the older backup stays untouched
        base, ext = os.path.splitext(target)
        number = 2
        while os.path.exists("%s-%d%s" % (base, number, ext)):
            number += 1
        target = "%s-%d%s" % (base, number, ext)
    with open(path, "rb") as f:
        data = f.read()
    atomic_write(target, data)
    return os.path.dirname(target)


def human_size(size):
    size = float(size)
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return ("%d %s" % (size, unit)) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024.0
    return "%.1f MB" % size


# --------------------------------------------------------------------------- #
# the mod folders
# --------------------------------------------------------------------------- #
def mod_root(game_dir):
    return os.path.join(game_dir, "mods")


def marker_path(mod_dir):
    return os.path.join(mod_dir, STATE_NAME)


def read_marker(mod_dir):
    path = marker_path(mod_dir)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def check_mod_folder(mod_dir, lang):
    """Make sure we may write in this folder; raise when we may not."""
    if not os.path.exists(mod_dir):
        return None
    if not os.path.isdir(mod_dir):
        raise IOError(lang.t("refuse_marker", path=mod_dir))
    if read_marker(mod_dir) is None:
        raise IOError(lang.t("refuse_marker", path=mod_dir))
    return read_marker(mod_dir)


def write_marker(mod_dir, preset, files, lang):
    marker = {
        "tool": APP_NAME,
        "tool_version": VERSION,
        "state_format": 1,
        "preset": preset.key,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files": files,
    }
    data = (json.dumps(marker, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write(marker_path(mod_dir), data)


def write_manifest(mod_dir, rows):
    """manifest.tsv: the path, size and hashes of every file of the mod."""
    lines = ["# path\tsize\tsha256\toriginal_sha256 (%s %s)" % (APP_NAME, VERSION)]
    for rel, size, sha, original in rows:
        lines.append("%s\t%d\t%s\t%s" % (rel, size, sha, original))
    data = ("\n".join(lines) + "\n").encode("utf-8")
    atomic_write(os.path.join(mod_dir, MANIFEST_NAME), data)


# --------------------------------------------------------------------------- #
# the work itself
# --------------------------------------------------------------------------- #
class PackResult(object):
    def __init__(self):
        self.tables = 0
        self.changed = 0
        self.fields = 0


def build_pack(romfs, pack_path, dictionary, fields, multipliers, is_cave=False):
    """The patched pack: (new bytes, original bytes, what changed)."""
    original = romfs.read(pack_path)
    data = romfs.decompress(original, dictionary)
    archive = sarc.SarcArchive(data)
    replacements = {}
    result = PackResult()
    for name, payload in archive.members():
        if not name.endswith(".bgyml"):
            continue
        result.tables += 1
        new_payload, applied = patch_table(payload, fields, multipliers, is_cave)
        if applied:
            replacements[name] = new_payload
            result.changed += 1
            result.fields += len(applied)
    if not replacements:
        return None, original, result
    patched = archive.patch_members(replacements)
    return patched, original, result


def generate(game_dir, presets, caves=True, lang=None, log=None):
    """Write the mods of `presets`; returns a short report."""
    lang = lang or Lang("en")
    log = log or (lambda text: None)
    romfs_dir = os.path.join(game_dir, "romfs")
    if os.path.isfile(os.path.join(romfs_dir, "index.json")):
        romfs = sarc.Romfs(romfs_dir)
    else:
        raise IOError(lang.t("not_ready"))
    written = []
    try:
        dictionary = romfs.dictionary(sarc.PACK_DICTIONARY)
        if dictionary is None:
            raise IOError(lang.t("not_ready"))
        log(lang.t("read_game"))
        for preset in presets:
            mod_dir = os.path.join(mod_root(game_dir), preset.folder)
            check_mod_folder(mod_dir, lang)
            if not os.path.isdir(mod_dir):
                os.makedirs(mod_dir, exist_ok=True)

            packs = [(ENV_PACK, ENV_FIELDS, preset.env, False)]
            if caves:
                packs.append((CAVE_PACK, CAVE_FIELDS, preset.cave, True))
            packs = [p for p in packs if romfs.has(p[0])]
            if not packs:
                continue

            # The marker comes first: from now on the folder belongs to this
            # tool, so a run that stops half way can be repeated.
            planned = [os.path.join("romfs", *p[0].split("/")).replace("\\", "/")
                       for p in packs]
            write_marker(mod_dir, preset, planned, lang)

            rows = []
            files = []
            for pack_path, fields, multipliers, is_cave in packs:
                patched, original, result = build_pack(romfs, pack_path, dictionary,
                                                       fields, multipliers, is_cave)
                log(lang.t("read_pack", pack=pack_path, files=result.tables,
                           changed=result.changed))
                if patched is None:
                    continue
                packed = romfs.compress(patched, dictionary)
                rel = os.path.join("romfs", *pack_path.split("/"))
                target = os.path.join(mod_dir, rel)
                if os.path.isfile(target):
                    backup_file(target, os.path.join(mod_dir, "backup"))
                atomic_write(target, packed)
                rows.append((rel.replace("\\", "/"), len(packed),
                             sarc.sha256(packed), sarc.sha256(original)))
                files.append(rel.replace("\\", "/"))
                log(lang.t("written", name=rel.replace("\\", "/"),
                           size=human_size(len(packed))))

            if not rows:
                continue
            write_manifest(mod_dir, rows)
            write_marker(mod_dir, preset, files, lang)
            written.append(preset.folder)
    finally:
        romfs.close()
    return written


def resolve_game(selected):
    """The folder with the mods and the folder with the romfs."""
    selected = os.path.abspath(selected)
    if os.path.isfile(os.path.join(selected, "index.json")):
        return os.path.dirname(selected), selected
    return selected, os.path.join(selected, "romfs")


def game_ready(selected):
    if not selected:
        return False
    romfs_dir = os.path.join(selected, "romfs")
    if not os.path.isfile(os.path.join(romfs_dir, "index.json")):
        romfs_dir = selected
    return (os.path.isfile(os.path.join(romfs_dir, "index.json"))
            and os.path.isfile(os.path.join(romfs_dir, "romfs.bin")))


# --------------------------------------------------------------------------- #
# the window
# --------------------------------------------------------------------------- #
BG = "#f3f3f3"
CARD = "#ffffff"
BORDER = "#e2e2e2"
TEXT_COLOR = "#1b1b1b"
MUTED = "#5a5a5a"
ACCENT = "#0f6cbd"
ACCENT_HOVER = "#115ea3"


def make_styles(root):
    from tkinter import ttk
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, foreground=TEXT_COLOR,
                    font=("Segoe UI", 10))
    style.configure("Card.TLabel", background=CARD, foreground=TEXT_COLOR,
                    font=("Segoe UI", 10))
    style.configure("Muted.TLabel", background=BG, foreground=MUTED,
                    font=("Segoe UI", 9))
    style.configure("MutedCard.TLabel", background=CARD, foreground=MUTED,
                    font=("Segoe UI", 9))
    style.configure("ReadyCard.TLabel", background=CARD, foreground="#107c10",
                    font=("Segoe UI", 9, "bold"))
    style.configure("Title.TLabel", background=BG, foreground=TEXT_COLOR,
                    font=("Segoe UI", 17, "bold"))
    style.configure("Sub.TLabel", background=BG, foreground=MUTED,
                    font=("Segoe UI", 9))
    style.configure("TCheckbutton", background=CARD, foreground=TEXT_COLOR,
                    font=("Segoe UI", 10))
    style.configure("TEntry", fieldbackground="white", bordercolor="#c8c8c8",
                    lightcolor="#c8c8c8", darkcolor="#c8c8c8")
    style.configure("TCombobox", fieldbackground="white")
    style.configure("Accent.TButton", background=ACCENT, foreground="white",
                    font=("Segoe UI", 10, "bold"), borderwidth=0, padding=(18, 9))
    style.map("Accent.TButton",
              background=[("active", ACCENT_HOVER), ("disabled", "#c6c6c6")],
              foreground=[("disabled", "#f0f0f0")])
    style.configure("TButton", font=("Segoe UI", 10), padding=(12, 7))
    style.configure("Horizontal.TProgressbar", background=ACCENT,
                    troughcolor="#e6e6e6", borderwidth=0)
    return style


class ClarityApp(object):
    """The window: pick a folder, pick the presets, write the mods."""

    def __init__(self, lang_code=None, game_dir=None):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.lang = Lang(lang_code or detect_language())
        self.root = tk.Tk()
        self.root.title("%s %s" % (APP_NAME, VERSION))
        self.root.configure(background=BG)
        self.root.minsize(760, 600)
        self.root.geometry("860x780")
        make_styles(self.root)

        icon = os.path.join(ASSETS_DIR, "icon.ico")
        if os.path.isfile(icon):
            try:
                self.root.iconbitmap(default=icon)
            except Exception:
                pass

        self.game_var = tk.StringVar(value=game_dir or self._guess_game_dir())
        self.lang_var = tk.StringVar()
        self.preset_vars = dict((p.key, tk.BooleanVar(value=True)) for p in PRESETS)
        self.caves_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar()
        self.queue = queue.Queue()
        self.busy = False
        self.worker_done = False

        self._build()
        self._retranslate()
        self.game_var.trace_add("write",
                                lambda *args: self._update_game_status())
        self._fit_to_screen()
        self.root.after(120, self._poll)

    def _fit_to_screen(self):
        """Keep the window inside the visible screen area, no clipping."""
        try:
            self.root.update_idletasks()
            need = int(self.root.winfo_reqheight())
            screen = int(self.root.winfo_screenheight())
            if screen > 0 and need > screen - 40:
                self.root.geometry("860x%d" % max(600, screen - 40))
        except Exception:
            pass

    # -- layout -----------------------------------------------------------
    def _guess_game_dir(self):
        return DEFAULT_GAME_DIR

    def _build(self):
        tk, ttk = self.tk, self.ttk
        root = self.root

        header = tk.Frame(root, bg=BG)
        header.pack(fill="x", padx=22, pady=(14, 2))

        title_row = tk.Frame(header, bg=BG)
        title_row.pack(fill="x")
        self.title_label = tk.Label(title_row, bg=BG, fg=TEXT_COLOR,
                                    font=("Segoe UI", 17, "bold"), anchor="w")
        self.title_label.pack(side="left", anchor="w")
        self.language_box = ttk.Combobox(title_row, state="readonly",
                                         width=20, textvariable=self.lang_var)
        self.language_box.pack(side="right", anchor="e", pady=(4, 0))
        self.language_box.bind("<<ComboboxSelected>>", self._language_changed)
        self.subtitle_label = tk.Label(header, bg=BG, fg=MUTED,
                                       font=("Segoe UI", 9), anchor="w")
        self.subtitle_label.pack(fill="x")

        body_outer = tk.Frame(root, bg=BG)
        body_outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(body_outer, bg=BG, highlightthickness=0, borderwidth=0)
        scroll = ttk.Scrollbar(body_outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        self.canvas = canvas
        self.scroll = scroll
        self.scroll_visible = False

        # the scrollbar is only a fallback for short screens: hide it while
        # everything fits, show it (and keep it in sync) when it does not
        def sync_scroll(event=None):
            box = canvas.bbox("all")
            if not box:
                return
            need = (box[3] - box[1]) > canvas.winfo_height() + 1
            if need and not self.scroll_visible:
                self.scroll.pack(side="right", fill="y", before=canvas)
                self.scroll_visible = True
            elif not need and self.scroll_visible:
                self.scroll.pack_forget()
                self.scroll_visible = False

        self._sync_scroll = sync_scroll

        body_holder = tk.Frame(canvas, bg=BG)
        window_id = canvas.create_window((0, 0), window=body_holder, anchor="nw")

        def on_holder(event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            sync_scroll()

        def on_canvas(event):
            canvas.itemconfigure(window_id, width=event.width)
            sync_scroll()

        body_holder.bind("<Configure>", on_holder)
        canvas.bind("<Configure>", on_canvas)

        body = tk.Frame(body_holder, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 4))

        # game folder
        self.card_game = self._card(body)
        self.card_game.pack(fill="x", pady=(0, 6))
        game_head = ttk.Frame(self.card_game, style="Card.TFrame")
        game_head.pack(fill="x", padx=16, pady=(8, 2))
        self.label_game = ttk.Label(game_head, style="Card.TLabel")
        self.label_game.pack(side="left")
        self.game_status = ttk.Label(game_head, style="MutedCard.TLabel")
        self.game_status.pack(side="right")
        row = ttk.Frame(self.card_game, style="Card.TFrame")
        row.pack(fill="x", padx=16, pady=(0, 10))
        self.game_entry = ttk.Entry(row, textvariable=self.game_var)
        self.game_entry.pack(side="left", fill="x", expand=True)
        self.browse_button = ttk.Button(row, command=self.browse)
        self.browse_button.pack(side="left", padx=(8, 0))

        # presets
        self.card_presets = self._card(body)
        self.card_presets.pack(fill="x", pady=(0, 6))
        self.label_presets = ttk.Label(self.card_presets, style="Card.TLabel")
        self.label_presets.pack(anchor="w", padx=16, pady=(8, 2))
        self.presets_help = ttk.Label(self.card_presets, style="MutedCard.TLabel")
        self.presets_help.pack(anchor="w", padx=16, pady=(0, 4))
        self.preset_checks = {}
        for preset in PRESETS:
            frame = ttk.Frame(self.card_presets, style="Card.TFrame")
            frame.pack(fill="x", padx=16, pady=1)
            frame.columnconfigure(0, minsize=200)
            check = ttk.Checkbutton(frame, variable=self.preset_vars[preset.key],
                                    command=self._update_preview)
            check.grid(row=0, column=0, sticky="w")
            help_label = ttk.Label(frame, style="MutedCard.TLabel")
            help_label.grid(row=0, column=1, sticky="w", padx=(12, 0))
            self.preset_checks[preset.key] = (check, help_label)
        ttk.Separator(self.card_presets, orient="horizontal").pack(fill="x", padx=16, pady=6)
        cave_frame = ttk.Frame(self.card_presets, style="Card.TFrame")
        cave_frame.pack(fill="x", padx=16, pady=(0, 8))
        cave_frame.columnconfigure(0, minsize=200)
        self.caves_check = ttk.Checkbutton(cave_frame, variable=self.caves_var)
        self.caves_check.grid(row=0, column=0, sticky="w")
        self.caves_help = ttk.Label(cave_frame, style="MutedCard.TLabel")
        self.caves_help.grid(row=0, column=1, sticky="w", padx=(12, 0))

        # preview: the original and the selected preset, side by side
        self.card_preview = self._card(body)
        self.card_preview.pack(fill="x", pady=(0, 6))
        preview_head = ttk.Frame(self.card_preview, style="Card.TFrame")
        preview_head.pack(fill="x", padx=16, pady=(6, 2))
        self.label_preview = ttk.Label(preview_head, style="Card.TLabel")
        self.label_preview.pack(side="left")
        self.preview_help = ttk.Label(preview_head, style="MutedCard.TLabel")
        self.preview_help.pack(side="left", padx=(8, 0))
        preview_row = ttk.Frame(self.card_preview, style="Card.TFrame")
        preview_row.pack(fill="x", padx=16, pady=(0, 6))
        self.preview_left = tk.Frame(preview_row, bg=CARD)
        self.preview_left.pack(side="left")
        self.preview_right = tk.Frame(preview_row, bg=CARD)
        self.preview_right.pack(side="left", padx=(12, 0))
        self.preview_vanilla_image = tk.Label(self.preview_left, bg=CARD, bd=0)
        self.preview_vanilla_image.pack()
        self.preview_vanilla_caption = ttk.Label(self.preview_left, style="MutedCard.TLabel")
        self.preview_vanilla_caption.pack(anchor="w", pady=(2, 0))
        self.preview_preset_image = tk.Canvas(self.preview_right, width=330, height=186,
                                              bg=CARD, bd=0, highlightthickness=0)
        self.preview_preset_image.pack()
        self.preview_preset_caption = ttk.Label(self.preview_right, style="MutedCard.TLabel")
        self.preview_preset_caption.pack(anchor="w", pady=(2, 0))
        self.preview_refs = {}
        self.preview_files = {
            "none": os.path.join(ASSETS_DIR, "preview_none.png"),
            "vanilla": os.path.join(ASSETS_DIR, "preview_vanilla.png"),
            "subtle": os.path.join(ASSETS_DIR, "preview_subtle.png"),
            "balanced": os.path.join(ASSETS_DIR, "preview_balanced.png"),
            "crystal": os.path.join(ASSETS_DIR, "preview_crystal.png"),
        }
        if not all(os.path.isfile(p) for p in self.preview_files.values()):
            self.card_preview.pack_forget()

        # actions
        actions = tk.Frame(body, bg=BG)
        actions.pack(fill="x", pady=(0, 8))
        self.generate_button = ttk.Button(actions, command=self.generate,
                                          style="Accent.TButton")
        self.generate_button.pack(side="left")
        self.open_button = ttk.Button(actions, command=self.open_mods)
        self.open_button.pack(side="left", padx=(8, 0))
        self.status_label = ttk.Label(actions, style="Muted.TLabel")
        self.status_label.pack(side="right")

        self.progress = ttk.Progressbar(body, mode="indeterminate")
        self.progress.pack(fill="x", pady=(0, 6))

        # log
        self.label_log = ttk.Label(body, style="TLabel")
        self.label_log.pack(anchor="w", pady=(0, 3))
        log_frame = tk.Frame(body, bg=CARD, highlightbackground=BORDER,
                             highlightthickness=1)
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, height=3, wrap="word", bg=CARD,
                                fg=TEXT_COLOR, relief="flat", borderwidth=0,
                                font=("Consolas", 9), padx=10, pady=8,
                                highlightthickness=0)
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        self.log_text.configure(state="disabled")

        self.root.protocol("WM_DELETE_WINDOW", self.close)

        def on_wheel(event):
            if isinstance(event.widget, tk.Text):
                return
            self.canvas.yview_scroll(int(-event.delta / 120), "units")

        self.root.bind_all("<MouseWheel>", on_wheel)

    def _card(self, parent):
        return self.tk.Frame(parent, bg=CARD, highlightbackground=BORDER,
                             highlightthickness=1)

    # -- words ------------------------------------------------------------
    def _retranslate(self):
        lang = self.lang
        self.title_label.config(text=lang.t("title"))
        self.subtitle_label.config(text=lang.t("subtitle", version=VERSION))
        self.label_game.config(text=lang.t("game_folder"))
        self.browse_button.config(text=lang.t("browse"))
        self.label_presets.config(text=lang.t("presets"))
        self.presets_help.config(text=lang.t("presets_help"))
        for preset in PRESETS:
            check, help_label = self.preset_checks[preset.key]
            check.config(text=lang.t("preset_" + preset.key))
            help_label.config(text=lang.t("preset_" + preset.key + "_help"))
        self.caves_check.config(text=lang.t("caves"))
        self.caves_help.config(text=lang.t("caves_help"))
        self.label_preview.config(text=lang.t("preview"))
        self.preview_help.config(text=lang.t("preview_help"))
        self.preview_vanilla_caption.config(text=lang.t("preview_vanilla"))
        self._update_preview()
        self.generate_button.config(text=lang.t("generate"))
        self.open_button.config(text=lang.t("open_mods"))
        self.label_log.config(text=lang.t("log"))
        self.language_box["values"] = [name for code, name in LANGUAGES]
        names = dict((code, name) for code, name in LANGUAGES)
        self.lang_var.set(names.get(self.lang.code, "English"))
        self._update_game_status()

    def _update_game_status(self):
        selected = self.game_var.get().strip()
        if game_ready(selected):
            game_dir, _ = resolve_game(selected)
            self.game_status.config(text=self.lang.t("ready", path=game_dir),
                                    style="ReadyCard.TLabel")
        else:
            self.game_status.config(text=self.lang.t("not_ready"),
                                    style="MutedCard.TLabel")

    def _update_preview(self):
        """The original on the left; the strongest selected preset on the right."""
        if not getattr(self, "preview_files", None):
            return
        try:
            for key, path in self.preview_files.items():
                if key not in self.preview_refs:
                    self.preview_refs[key] = self.tk.PhotoImage(file=path)
        except Exception:
            return

        self.preview_vanilla_image.config(image=self.preview_refs["vanilla"])
        self.preview_vanilla_caption.config(text=self.lang.t("preview_vanilla"))

        selected = None
        for preset in PRESETS:  # ascending intensity, so the last one wins
            if self.preset_vars[preset.key].get():
                selected = preset

        canvas = self.preview_preset_image
        canvas.delete("all")
        if selected is None:
            canvas.create_image(0, 0, anchor="nw", image=self.preview_refs["none"])
            canvas.create_text(165, 93, text=self.lang.t("preview_none"),
                               fill=MUTED, width=288, justify="center",
                               font=("Segoe UI", 10))
            self.preview_preset_caption.config(text="")
            return

        canvas.create_image(0, 0, anchor="nw", image=self.preview_refs[selected.key])
        self.preview_preset_caption.config(text=self.lang.t("preset_" + selected.key))

    # -- actions ----------------------------------------------------------
    def browse(self):
        from tkinter import filedialog
        start = self.game_var.get().strip() or DEFAULT_GAME_DIR
        if not os.path.isdir(start):
            start = DEFAULT_GAME_DIR if os.path.isdir(DEFAULT_GAME_DIR) else os.path.expanduser("~")
        chosen = filedialog.askdirectory(title=self.lang.t("game_folder"),
                                         initialdir=start, mustexist=False)
        if chosen:
            self.game_var.set(chosen)
            self._update_game_status()

    def _language_changed(self, _event=None):
        codes = dict((name, code) for code, name in LANGUAGES)
        self.lang = Lang(codes.get(self.lang_var.get(), "en"))
        self._retranslate()

    def log(self, text):
        self.queue.put(str(text))

    def _poll(self):
        while True:
            try:
                text = self.queue.get_nowait()
            except queue.Empty:
                break
            self.log_text.config(state="normal")
            self.log_text.insert("end", text + "\n")
            self.log_text.see("end")
            self.log_text.config(state="disabled")
        if self.busy and self.worker_done and self.queue.empty():
            self.busy = False
            self.worker_done = False
            self.progress.stop()
            self.status_label.config(text=self.lang.t("idle"))
            self.generate_button.config(state="normal")
        self.root.after(120, self._poll)

    def generate(self):
        if self.busy:
            return
        selected = self.game_var.get().strip()
        if not game_ready(selected):
            self.status_label.config(text=self.lang.t("no_game"))
            return
        presets = [p for p in PRESETS if self.preset_vars[p.key].get()]
        if not presets:
            self.status_label.config(text=self.lang.t("no_preset"))
            return
        game_dir, _ = resolve_game(selected)
        if process_is_running(GAME_EXE, game_dir):
            self.status_label.config(text=self.lang.t("game_running"))
            self.log(self.lang.t("game_running"))
            return

        caves = self.caves_var.get()
        self.busy = True
        self.worker_done = False
        self.generate_button.config(state="disabled")
        self.progress.start(12)
        self.status_label.config(text=self.lang.t("working"))
        self.log_text.config(state="normal")
        self.log_text.insert("end", "--- " + time.strftime("%Y-%m-%d %H:%M:%S") + " ---\n")
        self.log_text.config(state="disabled")

        def work():
            try:
                written = generate(game_dir, presets, caves=caves, lang=self.lang,
                                   log=self.log)
                self.log(self.lang.t("done", count=len(written)))
            except Exception as exc:
                self.log(self.lang.t("failed", reason=str(exc)))
            finally:
                self.worker_done = True

        threading.Thread(target=work, daemon=True).start()

    def open_mods(self):
        selected = self.game_var.get().strip()
        game_dir, _ = resolve_game(selected) if selected else (DEFAULT_GAME_DIR, "")
        path = mod_root(game_dir)
        try:
            if not os.path.isdir(path):
                os.makedirs(path, exist_ok=True)
            if os.name == "nt":
                os.startfile(path)
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            self.log(self.lang.t("failed", reason=path))

    def close(self):
        self.root.destroy()

    def run(self):
        self.root.mainloop()


# --------------------------------------------------------------------------- #
# the tests
# --------------------------------------------------------------------------- #
def build_byml(values):
    """A small BYML v7 table (the same layout the game uses)."""
    keys = []

    def collect(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key not in keys:
                    keys.append(key)
                collect(value)

    collect(values)

    key_strings = bytearray()
    key_offsets = {}
    for key in keys:
        key_offsets[key] = 4 + len(keys) * 4 + len(key_strings)
        key_strings += key.encode("utf-8") + b"\0"
        key_strings += b"\0" * ((-len(key_strings)) % 4)

    key_table = bytearray(bytes([0xC2]) + struct.pack("<I", len(keys))[0:3])
    for key in keys:
        key_table += struct.pack("<I", key_offsets[key])
    key_table += key_strings
    string_table = bytes([0xC2]) + struct.pack("<I", 0)[0:3]

    header_size = 16
    key_off = header_size
    str_off = key_off + len(key_table)
    nodes_at = str_off + len(string_table)

    dicts = []

    def collect_dicts(node, path):
        if isinstance(node, dict):
            dicts.append((path, node))
            for key, value in node.items():
                collect_dicts(value, path + "/" + key)

    collect_dicts(values, "")

    offsets = {}
    body_len = 0
    for path, node in dicts:
        offsets[path] = body_len
        body_len += 4 + len(node) * 8
    body = bytearray(body_len)

    for path, node in dicts:
        off = offsets[path]
        body[off] = 0xC1
        body[off + 1:off + 4] = struct.pack("<I", len(node))[0:3]
        for i, (key, value) in enumerate(node.items()):
            p = off + 4 + i * 8
            body[p:p + 3] = struct.pack("<I", keys.index(key))[0:3]
            if isinstance(value, dict):
                body[p + 3] = 0xC1
                body[p + 4:p + 8] = struct.pack("<I", nodes_at + offsets[path + "/" + key])
            elif isinstance(value, bool):
                body[p + 3] = 0xD0
                body[p + 4:p + 8] = struct.pack("<I", 1 if value else 0)
            elif isinstance(value, int):
                body[p + 3] = 0xD1
                body[p + 4:p + 8] = struct.pack("<i", value)
            else:
                body[p + 3] = 0xD2
                body[p + 4:p + 8] = struct.pack("<f", float(value))

    out = bytearray(nodes_at + len(body))
    out[0:2] = b"YB"
    struct.pack_into("<H", out, 2, 7)
    struct.pack_into("<III", out, 4, key_off, str_off, nodes_at + offsets[""])
    out[key_off:key_off + len(key_table)] = key_table
    out[str_off:str_off + len(string_table)] = string_table
    out[nodes_at:] = body
    return bytes(out)


def make_test_dictionary():
    """A small zstd dictionary, so the test needs nothing from the game."""
    from compression import zstd
    samples = []
    base = b"BGYML v7 synthetic palette FogEnd FogStart BloomIntensity VolumeMaskIntensity "
    for i in range(300):
        samples.append(base + bytes([i % 251]) * 200 + b"block%d" % i)
    return zstd.train_dict(samples, dict_size=16384)


def build_test_romfs(game_dir):
    """A whole RomFS (image, index and the two packs) in a folder."""
    from compression import zstd
    romfs_dir = os.path.join(game_dir, "romfs")
    os.makedirs(romfs_dir, exist_ok=True)

    dictionary = make_test_dictionary()
    dic_content = dictionary.dict_content

    env_table = build_byml({
        "FogColor": {"R": 0.492, "G": 0.82, "B": 0.654, "A": 0.0},
        "FogStart": 0.0,
        "FogEnd": 300.0,
        "YFogColor": {"R": 1.17, "G": 1.834, "B": 1.036, "A": 0.5},
        "VolumeMaskColor": {"R": 1.0, "G": 0.8, "B": 0.45, "A": 1.0},
        "VolumeMaskIntensity": 2.8,
        "BloomIntensity": 0.1,
        "BloomThreshold": 1.5,
        "BloomClampedLuminance": 18.0,
        "Exposure": 1.0,
    })
    env_table_night = build_byml({
        "FogColor": {"R": 0.079, "G": 0.199, "B": 0.174, "A": 0.0},
        "FogStart": -40.0,
        "FogEnd": 150.0,
        "YFogColor": {"R": 0.5, "G": 0.5, "B": 0.5, "A": 0.9},
        "VolumeMaskIntensity": 1.5,
        "BloomIntensity": 0.15,
    })
    env_table_bare = build_byml({
        "FogColor": {"R": 0.5, "G": 0.5, "B": 0.5, "A": 0.5},
    })
    cave_table = build_byml({
        "FogColor": {"R": 0.125, "G": 0.251, "B": 0.251, "A": 0.25},
        "FogStart": 0.0,
        "FogEnd": 80.0,
        "CalcVolumeMaskIntencity": 8.0,
        "BloomIntencity": 0.3,
        "BloomThreshhold": 0.6,
        "VolumeFogColor": {"R": 0.067, "G": 0.18, "B": 0.145, "A": 1.0},
    })

    env_members = [
        ("WorldMgr/ResEnvPalette/Bluesky_2_Morning2.game__wm__ResEnvPalette.bgyml", env_table),
        ("WorldMgr/ResEnvPalette/Bluesky_7_Night.game__wm__ResEnvPalette.bgyml", env_table_night),
        ("WorldMgr/ResEnvPalette/TitleMenu.game__wm__ResEnvPalette.bgyml", env_table_bare),
    ]
    cave_members = [
        ("WorldMgr/CavePalette/Default.game__wm__CavePalette.bgyml", cave_table),
    ]

    env_sarc = sarc.build_sarc(env_members)
    cave_sarc = sarc.build_sarc(cave_members)
    dic_sarc = sarc.build_sarc([("pack.zsdic", dic_content),
                                ("zs.zsdic", dic_content),
                                ("bcett.byml.zsdic", dic_content)])

    files = [
        (sarc.ZSDIC_PATH, zstd.compress(dic_sarc, level=19)),
        (ENV_PACK, zstd.compress(env_sarc, level=19, zstd_dict=dictionary)),
        (CAVE_PACK, zstd.compress(cave_sarc, level=19, zstd_dict=dictionary)),
    ]

    image = bytearray()
    index = {"status": "pass", "files": []}
    for path, payload in files:
        index["files"].append({"path": path, "offset": len(image), "size": len(payload)})
        image += payload

    with open(os.path.join(romfs_dir, "romfs.bin"), "wb") as f:
        f.write(bytes(image))
    with open(os.path.join(romfs_dir, "index.json"), "wb") as f:
        f.write(json.dumps(index, indent=1).encode("utf-8"))
    return dictionary


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def selftest():
    """The tests: a whole game in a temporary folder, written and checked."""
    from compression import zstd
    print("%s %s - self test" % (APP_NAME, VERSION))
    with tempfile.TemporaryDirectory(prefix="clarity-selftest-") as tmp:
        game_dir = os.path.join(tmp, "Zelda TotK")
        os.makedirs(game_dir, exist_ok=True)
        dictionary = build_test_romfs(game_dir)

        romfs = sarc.Romfs(os.path.join(game_dir, "romfs"))
        try:
            original_env = romfs.read(ENV_PACK)
            original_cave = romfs.read(CAVE_PACK)
            env_sarc = sarc.SarcArchive(romfs.decompress(original_env, dictionary))
            cave_sarc = sarc.SarcArchive(romfs.decompress(original_cave, dictionary))
        finally:
            romfs.close()
        original_env_members = dict(env_sarc.members())
        original_cave_members = dict(cave_sarc.members())

        # the archive reader agrees with the game's own layout
        check(env_sarc.rebuild(env_sarc.members()) == env_sarc.data,
              "the rebuilt archive is not the archive")
        check(cave_sarc.rebuild(cave_sarc.members()) == cave_sarc.data,
              "the rebuilt cave archive is not the archive")

        for preset in PRESETS:
            print("  preset %s" % preset.folder)
            written = generate(game_dir, [preset], caves=True, lang=Lang("en"),
                               log=lambda text: print("    " + text))
            check(len(written) == 1, "the preset wrote %d mods" % len(written))
            mod_dir = os.path.join(mod_root(game_dir), preset.folder)

            check(read_marker(mod_dir) is not None, "the marker file is missing")
            check(os.path.isfile(os.path.join(mod_dir, MANIFEST_NAME)),
                  "the manifest is missing")

            rows = {}
            with open(os.path.join(mod_dir, MANIFEST_NAME), "rb") as f:
                for line in f.read().decode("utf-8").splitlines():
                    if line.startswith("#"):
                        continue
                    path, size, sha, original = line.split("\t")
                    rows[path] = (int(size), sha, original)
            check(len(rows) == 2, "the manifest lists %d files" % len(rows))

            for rel, (size, sha, original) in rows.items():
                target = os.path.join(mod_dir, rel.replace("/", os.sep))
                check(os.path.isfile(target), "%s is missing" % rel)
                check(os.path.getsize(target) == size, "%s has another size" % rel)
                check(sha256_file(target) == sha, "%s has another hash" % rel)
            check(rows["romfs/" + ENV_PACK][2] == sarc.sha256(original_env),
                  "the manifest's original hash of the env pack is wrong")
            check(rows["romfs/" + CAVE_PACK][2] == sarc.sha256(original_cave),
                  "the manifest's original hash of the cave pack is wrong")

            # the written packs hold the new values
            for pack_path, archive, original_members, fields, multipliers in (
                    (ENV_PACK, env_sarc, original_env_members, ENV_FIELDS, preset.env),
                    (CAVE_PACK, cave_sarc, original_cave_members, CAVE_FIELDS, preset.cave)):
                rel = "romfs/" + pack_path
                with open(os.path.join(mod_dir, rel.replace("/", os.sep)), "rb") as f:
                    packed = f.read()
                data = zstd.decompress(packed, zstd_dict=dictionary)
                new_archive = sarc.SarcArchive(data)
                check(new_archive.names() == archive.names(),
                      "the archive of %s has other members" % pack_path)

                changed_members = 0
                for name, original_member in original_members.items():
                    new_member = new_archive.member(name)
                    if new_member == original_member:
                        check(not plan_changes(byml_v7.BymlV7(original_member),
                                               fields, multipliers, False),
                              "%s should have changed" % name)
                        continue
                    changed_members += 1
                    table = byml_v7.BymlV7(new_member)
                    old_table = byml_v7.BymlV7(original_member)
                    wanted = plan_changes(old_table, fields, multipliers, False)
                    for role, paths in fields.items():
                        for path in paths:
                            old = old_table.f32(path)
                            new = table.f32(path)
                            if old is None:
                                check(new is None, "%s gained the field %s" % (name, path))
                                continue
                            check(new is not None, "%s lost the field %s" % (name, path))
                            want = wanted.get(path)
                            check(want is not None,
                                  "%s: %s should not have been touched" % (name, path))
                            check(abs(new - want) < 1e-4,
                                  "%s: %s is %r, expected %r" % (name, path, new, want))
                    # the fog keeps its shape
                    fog_start_path = field_path(table, fields.get("fog_start", ()))
                    fog_start = table.f32(fog_start_path) if fog_start_path else None
                    fog_end_path = field_path(table, fields["fog_end"])
                    fog_end = table.f32(fog_end_path) if fog_end_path else None
                    if fog_end is not None:
                        if fog_start is None or fog_start == 0.0:
                            check(fog_end >= FOG_GAP - 1e-4,
                                  "%s: the fog ends at %r" % (name, fog_end))
                        else:
                            check(fog_end >= fog_start + FOG_GAP - 1e-4,
                                  "%s: the fog ends at %r, starts at %r"
                                  % (name, fog_end, fog_start))
                    if "yfog_alpha" in fields:
                        alpha_path = field_path(table, fields["yfog_alpha"])
                        alpha = table.f32(alpha_path) if alpha_path else None
                        if alpha is not None:
                            check(0.0 <= alpha <= 1.0,
                                  "%s: the sky fog alpha is %r" % (name, alpha))
                    # only the float fields changed, nothing else moved
                    changed_bytes = [i for i in range(len(new_member))
                                     if new_member[i] != original_member[i]]
                    allowed = set()
                    for role, paths in fields.items():
                        for path in paths:
                            found = old_table.leaf(path)
                            if found is not None:
                                allowed.update(range(found[1], found[1] + 4))
                    check(set(changed_bytes) <= allowed,
                          "%s: bytes outside the float fields changed" % name)
                check(changed_members >= 1, "no table of %s changed" % pack_path)

            # a table without the fields stays exactly as it was
            bare = "WorldMgr/ResEnvPalette/TitleMenu.game__wm__ResEnvPalette.bgyml"
            with open(os.path.join(mod_dir, "romfs", ENV_PACK.replace("/", os.sep)), "rb") as f:
                data = zstd.decompress(f.read(), zstd_dict=dictionary)
            new_archive = sarc.SarcArchive(data)
            check(new_archive.member(bare) == original_env_members[bare],
                  "a table without the fields was changed")

            # no half written files are left behind
            for root, dirs, files in os.walk(mod_dir):
                for name in files:
                    check(not name.endswith(".tmp"),
                          "a temporary file was left: %s" % name)

        # a folder of another mod is never touched
        foreign = os.path.join(mod_root(game_dir), "Some other mod")
        os.makedirs(foreign, exist_ok=True)
        with open(os.path.join(foreign, "keep.txt"), "wb") as f:
            f.write(b"do not touch")
        generate(game_dir, [PRESETS[0]], caves=True, lang=Lang("en"))
        check(os.path.isfile(os.path.join(foreign, "keep.txt")),
              "the folder of another mod was changed")

        # a folder with our name but without our marker is never written
        crystal = PRESETS[2]
        crystal_dir = os.path.join(mod_root(game_dir), crystal.folder)
        shutil.rmtree(crystal_dir, ignore_errors=True)
        os.makedirs(crystal_dir, exist_ok=True)
        with open(os.path.join(crystal_dir, "keep.txt"), "wb") as f:
            f.write(b"do not touch")
        try:
            generate(game_dir, [crystal], caves=True, lang=Lang("en"))
        except IOError as exc:
            check("not made by this tool" in str(exc), "the wrong error was raised")
        else:
            raise AssertionError("a folder of another mod was written")
        check(os.path.isfile(os.path.join(crystal_dir, "keep.txt")),
              "the folder of another mod was changed")
        check(read_marker(crystal_dir) is None,
              "a marker was written in a folder of another mod")

        # a second run keeps the previous files
        mod_dir = os.path.join(mod_root(game_dir), PRESETS[0].folder)
        generate(game_dir, [PRESETS[0]], caves=True, lang=Lang("en"))
        backups = os.path.join(mod_dir, "backup")
        check(os.path.isdir(backups), "the backup folder is missing")
        kept = []
        for root, dirs, files in os.walk(backups):
            kept.extend(files)
        check(kept, "the backup folder is empty")

    print("self test: everything passed")
    return 0


def smoke():
    """Open the window and close it again."""
    print("%s %s - smoke test" % (APP_NAME, VERSION))
    app = ClarityApp(lang_code=detect_language())
    app.root.after(400, app.close)
    app.run()
    print("smoke test: the window opened and closed")
    return 0


# --------------------------------------------------------------------------- #
def main(argv=None):
    parser = argparse.ArgumentParser(description="%s %s" % (APP_NAME, VERSION))
    parser.add_argument("--selftest", action="store_true",
                        help="run the tests in a temporary folder")
    parser.add_argument("--smoke", action="store_true",
                        help="open the window and close it again")
    parser.add_argument("--generate", action="store_true",
                        help="write the mods without a window")
    parser.add_argument("--game", default=DEFAULT_GAME_DIR,
                        help="the folder with the game's romfs")
    parser.add_argument("--presets", default="balanced",
                        help="the presets to write (subtle, balanced, crystal)")
    parser.add_argument("--no-caves", action="store_true",
                        help="leave the cave palettes alone")
    parser.add_argument("--lang", default="", choices=["", "en", "pt", "es"],
                        help="the language of the window")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()
    if args.smoke:
        return smoke()
    if args.generate:
        lang = Lang(args.lang or detect_language())
        keys = [k.strip() for k in args.presets.split(",") if k.strip()]
        presets = [PRESET_BY_KEY[k] for k in keys if k in PRESET_BY_KEY]
        if not presets:
            print("no known preset")
            return 2
        game_dir, _ = resolve_game(args.game)
        if process_is_running(GAME_EXE, game_dir):
            print(lang.t("game_running"))
            return 3
        written = generate(game_dir, presets, caves=not args.no_caves, lang=lang,
                           log=lambda text: print(text))
        print(lang.t("done", count=len(written)))
        return 0

    app = ClarityApp(lang_code=args.lang or detect_language())
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
