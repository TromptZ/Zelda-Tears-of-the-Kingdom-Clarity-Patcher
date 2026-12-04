# TotK Clarity Patcher

**Clearer skies. Lighter fog. Softer bloom. Zero performance cost.**

TotK Clarity Patcher rewrites the fog, bloom and volumetric fog values inside
Tears of the Kingdom's own environment palettes, so Hyrule looks crisp instead
of hazy. It patches data only — the game still runs every original shader,
texture and draw call — so the visual result costs nothing in FPS.

The tool ships as a portable Windows app: no installer, no Python to install,
no files to place by hand. Point it at your game folder, pick a preset, click
once, and the mod is generated ready to enable in-game.

---

## Contents

- [Features](#features)
- [Visual Comparison](#visual-comparison)
- [The three presets](#the-three-presets)
- [Caves and the Depths](#caves-and-the-depths)
- [Bloom reduction](#bloom-reduction)
- [Compatibility](#compatibility)
- [Performance](#performance)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [What the tool writes](#what-the-tool-writes)
- [Uninstalling](#uninstalling)
- [Command line](#command-line)
- [Building from source](#building-from-source)
- [Troubleshooting](#troubleshooting)
- [Credits](#credits)
- [License](#license)
- [More Tools for TotK PC Recomp](#more-tools-for-totk-pc-recomp)

---

## Features

- **Three strengths** — from a gentle haze lift to a fully crystal sky.
- **Covers the whole world** — 131 open-world, dungeon and cutscene palettes
  (`EnvPalette`), plus 19 cave and Depths palettes (`CavePalette`).
- **Selective by design** — only float values that already exist are changed.
  A palette without a given field is copied byte-for-byte, never given new
  fields.
- **Safe fog maths** — `FogEnd` always stays at least 10 units beyond
  `FogStart`; a fog start of `0` stays `0`, so the near field never clips.
- **Bounded sky colour** — the `YFogColor` alpha is clamped to `[0, 1]`, so no
  shader ever receives an inverted value.
- **Non-destructive** — the game's own files are opened read-only. The tool
  only writes inside `<game>\mods\<preset>\`.
- **Atomic writes** — every file is written to a temporary name, its SHA-256
  verified, then renamed into place. Previous versions are kept in a dated
  backup folder.
- **Respects other mods** — a mod folder is only written if it carries this
  tool's marker (`_clarity_patcher.json`); folders made by other tools are
  left untouched.
- **Won't write while playing** — generation is refused while `totk.exe` is
  running.
- **Three languages** — English, Português (Brasil) and Español, detected from
  Windows on first launch and switchable in the window.
- **Portable** — the bundled Python runtime means the app runs from any folder,
  including a USB drive.

---

## Visual Comparison

The cover shows the same spot in Vanilla and Crystal Clear (85 %) side by side.
Each grid below is a 2×2 comparison: top-left Vanilla, top-right Subtle (30 %),
bottom-left Balanced (60 %), bottom-right Crystal Clear (85 %).

![TotK Clarity Patcher cover](showcase/Cover_GameBanana.png)

| Cave | Depths |
| --- | --- |
| ![Cave comparison](showcase/Grid_01_Cave.png) | ![Depths comparison](showcase/Grid_02_Depths.png) |

| Great Sky Island | Lookout Landing |
| --- | --- |
| ![Great Sky Island comparison](showcase/Grid_03_Great_Sky_Island.png) | ![Lookout Landing comparison](showcase/Grid_05_Lookout_Landing_2.png) |

---

## The three presets

Each preset is generated as its own mod folder, so you can compare them and
keep the one you like best.

| Preset | Fog end | Fog start | Sky fog alpha | Volumetric fog | Bloom |
| --- | --- | --- | --- | --- | --- |
| **Clarity – Subtle (30 %)** | ×1.8 | ×1.3 | ×0.70 | ×0.75 | ×0.75 |
| **Clarity – Balanced (60 %)** | ×3.0 | ×1.8 | ×0.40 | ×0.50 | ×0.50 |
| **Clarity – Crystal Clear (85 %)** | ×5.0 | ×2.5 | ×0.15 | ×0.25 | ×0.35 |

- **Subtle (30 %)** — the fog sits further away and the haze thins out, but the
  atmosphere stays intact. Best for a first playthrough or a "vanilla-plus"
  look.
- **Balanced (60 %)** — the sweet spot: distant landmarks stay readable in
  rain and at dawn, bloom no longer smears bright edges, and the sky keeps its
  colour.
- **Crystal Clear (85 %)** — maximum visibility. Fog is pushed far back, the
  sky fog colour is almost neutral, and bloom is cut by 65 %. Best for
  exploring, screenshotting and hunting Koroks.

Presets multiply the values the game already has, so a palette that starts
clear stays clear and a palette that starts thick becomes usable — the
relative mood of every region is preserved.

### Caves and the Depths

The checkbox **Also apply to the caves (CavePalette)** is on by default. The
cave palettes are used by caves and by the Depths, and they get gentler
multipliers than the surface so the underground keeps its darkness:

| Preset | Fog end | Volumetric fog | Bloom |
| --- | --- | --- | --- |
| Subtle | ×1.5 | ×0.75 | ×0.75 |
| Balanced | ×2.2 | ×0.50 | ×0.55 |
| Crystal Clear | ×3.0 | ×0.30 | ×0.40 |

Uncheck it if you only want the surface changed.

---

## Bloom reduction

Bloom is reduced by every preset — by 25 % in Subtle, 50 % in Balanced and 65 %
in Crystal Clear — which removes the milky glow around bright objects such as
shrine entrances, Zonai devices and the sun.

The presets never force bloom to zero, because a completely disabled bloom
flattens torches, gloom and Guardian beams. If you do want it gone entirely,
open `src\clarity_patcher.py`, find the `PRESETS` table and set the last value
of the `env` tuple (the bloom multiplier) to `0.0`; the tool will write zero
bloom for every surface palette that has the field. No recompilation is needed.

---

## Compatibility

The palettes use the same BYML v7 layout across Tears of the Kingdom versions
**1.1.0, 1.2.1 and 1.4.3**, so the same presets work on all of them. The tool
reads the packs from *your* installation and never ships game data, so there is
no version-specific build to download.

Safety net: the patcher only rewrites fields it recognises. If a future game
update renames or removes a table's fog field, that table is left exactly as it
was instead of being guessed at, and the rest of the mod is still produced.

The generated mod follows the standard layout the port loads from
`<game>\mods\<name>\romfs\...`, the same one emulators and mod managers use.

---

## Performance

**No measurable FPS cost.** The tool edits existing 32-bit float values inside
palette data. It adds no shaders, no scripts, no textures, no draw calls and no
per-frame work — the engine reads the new numbers exactly where it read the old
ones. File size changes by only a few bytes.

Memory use is unchanged: the palette packs are a few hundred kilobytes in
total.

---

## Requirements

- Windows 10 or 11 (64-bit).
- Tears of the Kingdom with a `romfs` folder that contains `index.json` and
  `romfs.bin` (the PC port layout used by this build).
- About 100 MB of disk for the app, plus a few hundred kilobytes per generated
  mod.
- The game **closed** while generating.

No Python installation is required — the runtime is bundled in `python\`.

---

## Installation

1. Download and extract `TotK_Clarity_Patcher_v1.0.0.zip` anywhere you like
   (for example `C:\TotK_Clarity_Patcher`). Avoid extracting inside the game
   folder.
2. Double-click **`run.bat`**. The window opens without a console.
3. If Windows SmartScreen shows a warning, choose **More info → Run anyway**
   (the app is a local script runner, not an installer).

That's it — nothing is copied into the game until you click **Generate mods**.

---

## Usage

1. **Close the game.** The tool refuses to write while `totk.exe` is running.
2. Open **`run.bat`**.
3. Check the **Game folder** field. It defaults to `C:\Zelda TotK`; use
   **Browse…** if your installation lives elsewhere. The status at the
   top-right of the Game folder card turns green when `romfs\index.json` and
   `romfs\romfs.bin` are found.
4. Tick the presets you want (all three are ticked by default) and leave
   **Also apply to the caves (CavePalette)** ticked unless you only want the
   surface changed.
5. Click **Generate mods** and wait for the log to say *Done*.
6. Start the game and open the mod menu:
   **`F1` → `Mods`**.
7. Find the preset folder — `Clarity – Balanced (60 %)`, for example — and
   **enable** it. If you generated more than one preset, enable the one you
   want and make sure it sits at the top of the order (the top mod wins when
   two change the same file).
8. Load a save and look at the horizon. Changing presets only requires
   generating another one and switching it in the same menu.

**Tip:** generate all three once and compare a dawn sky at Lookout Landing —
the difference between Subtle and Crystal Clear is obvious within seconds. You
can delete the folders of the presets you don't use.

---

## What the tool writes

```
<game>\mods\Clarity - Balanced (60%)\
  _clarity_patcher.json          marker that identifies the folder as ours
  manifest.tsv                   path, size, SHA-256 and original SHA-256
  romfs\Pack\EnvPalette.pack.zs  surface, dungeon and cutscene palettes
  romfs\Pack\CavePalette.pack.zs cave and Depths palettes
  backup\20261204-101500\        previous files, when regenerating
```

- `manifest.tsv` lists each generated file with its size, its SHA-256 and the
  SHA-256 of the original read from `romfs.bin`, so the result can be verified
  at any time.
- `backup\` appears from the second generation onward and keeps every version
  the tool replaced, with the date and time in the folder name.
- Nothing outside the preset's own folder is ever modified.

---

## Uninstalling

Delete the preset folder under `<game>\mods\` (for example
`Clarity - Crystal Clear (85%)`) and disable it in **F1 → Mods**. The game is
back to its original look; the tool never touched the game's own files.

To remove the app itself, delete the `TotK_Clarity_Patcher` folder.

---

## Command line

The window is optional. From the project folder, with the bundled runtime:

```
python\python.exe src\clarity_patcher.py --generate --game "C:\Zelda TotK" --presets balanced,crystal
python\python.exe src\clarity_patcher.py --generate --game "C:\Zelda TotK" --presets subtle --no-caves
python\python.exe src\clarity_patcher.py --generate --game "C:\Zelda TotK" --presets crystal --lang pt
```

Useful switches:

| Switch | Meaning |
| --- | --- |
| `--generate` | Write the mods without opening the window |
| `--game <folder>` | The folder that holds `romfs\` |
| `--presets subtle,balanced,crystal` | Which presets to write |
| `--no-caves` | Leave `CavePalette` alone |
| `--lang en\|pt\|es` | Language of the messages |
| `--selftest` | Run the full test suite in a temporary folder |
| `--smoke` | Open and close the window (installation check) |

`--selftest` builds a synthetic game (RomFS, SARC archives, BYML v7 tables and
a zstd dictionary) in a temporary folder, generates all three presets and
verifies values, the manifest, the hashes and that no byte outside the float
fields changed. It needs nothing from the real game.

---

## Building from source

The app is plain Python 3.14; the only non-standard requirement is
`compression.zstd`, which ships with Python 3.14.

```
python src\clarity_patcher.py --selftest
python src\clarity_patcher.py --smoke
```

To rebuild the portable distribution, run:

```
powershell -ExecutionPolicy Bypass -File package.ps1
```

It copies a Python 3.14 runtime into `python\`, verifies `zstd` and `tkinter`,
and leaves the folder ready for `run.bat`. Use `-Python <folder>` to pick
another runtime and `-Force` to replace an existing one.

Source layout:

```
src\clarity_patcher.py   window, i18n, presets, safe writing
src\sarc.py              SARC archives, RomFS reader, zstd with the game dictionary
src\byml_v7.py           in-place BYML v7 reading and writing
assets\icon.ico          window icon
assets\preview_*.png     in-app comparison shots (Lookout Landing)
```

---

## Troubleshooting

**"The game is running. Close TotK and try again."**
Generation is blocked on purpose so the game never reads a half-written pack.
Close the game (check Task Manager for `totk.exe`) and click again.

**"This folder has no game files yet."**
The selected folder must contain `romfs\index.json` and `romfs\romfs.bin`.
Select the folder that holds `romfs`, not the `romfs` folder itself — although
selecting `romfs` directly also works.

**"The folder … was not made by this tool; nothing was written there."**
A folder with the same preset name already exists without this tool's marker.
Rename or delete it, or pick another preset name by editing `PRESETS` in
`src\clarity_patcher.py`.

**The mod is generated but nothing changed in game.**
Open **F1 → Mods**, make sure the preset is enabled and at the top of the
order. Some mod managers keep their own order file; put the Clarity folder
first.

**The sky looks washed out.**
Use a gentler preset (Balanced or Subtle). Fog and bloom are per-region
multipliers, so a region the game already rendered bright will stay bright.

**Antivirus complains about `pythonw.exe`.**
It is the standard Python launcher bundled with the app. Add the folder to your
antivirus exclusions if needed.

---

## Credits

- **BYML v7 reader** — derived from the **Textures2K Patcher** by **Trompt**
  (AGPL-3.0-or-later). That module does the hard part: reading and writing
  Tears of the Kingdom's v7 tables in place without re-serialising them.
- **SARC / RomFS / zstd handling** — follows the format used by the port's own
  runtime (`build-kit/runtime/romfs.c`) and the official mod tooling
  (`build-kit/tools/make_romfs_patches.py`).
- **Tears of the Kingdom** and all game data are property of Nintendo. This
  project ships no game files; it only reads the installation you already own.
- Thanks to the TotK modding community for documenting the BYML v7 node types
  and the `pack.zsdic` dictionary layout.

---

## License

GNU Affero General Public License v3.0 or later — see [LICENSE](LICENSE).

`src/byml_v7.py` is a derived work of the Textures2K Patcher and remains under
the same license.

---

## More Tools for TotK PC Recomp

- [Zelda: Tears of the Kingdom Save Manager](https://github.com/TromptZ/Zelda-Tears-of-the-Kingdom-Save-Manager)
  — back up, restore and move your saves between installs and emulators.
- [TotK 2K Texture Pack Patcher (6–8 GB VRAM)](https://gamebanana.com/tools/25209)
— optimizes and downscales the 2K texture pack so GPUs with 6–8 GB of VRAM can run it smoothly without crashing.


---

*Not affiliated with Nintendo. Use at your own risk; always keep a backup of
your saves.*
