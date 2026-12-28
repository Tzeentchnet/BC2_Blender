# Bad Company 2 Frostbite Importer for Blender 5.2

Bring assets from **Battlefield: Bad Company 2** and the Xbox LIVE Arcade
release of **Battlefield 1943** into Blender from legally owned source media.
The extension browses the game archives, imports supported assets as native
Blender data, and never writes to the source file.

No game files are included.

## Highlights

- Browse PC retail, Xbox 360 XGD2, and BF1943 Xbox LIVE Frostbite archives
  from direct source files or a ZIP containing one source file.
- Import meshes, textures, terrain, and water from both platforms.
- Import PC characters and verified BF1943 characters with source materials,
  native armatures, and Actions.
- Import verified BF1943 composite vehicles with source textures and
  default-state part visibility.
- Assemble PC vehicles with named parts, authored transforms, and supported
  track components.
- Build PC and BF1943 map scenes with source-backed material keys, texture
  bindings, placed objects, terrain, and water. PC maps include the game's
  terrain layer blending, roads, ground decals, sun, and sky.
- Import the maps of the Vietnam expansion from an installed game.
- Color most PC objects from the game's own pixel shaders, and use the normals,
  cutouts, and transparency stored in the PC game data.
- Import maps and buildings intact, damaged, or destroyed.
- Extract unsupported resources as raw files for inspection.

Support varies by asset and platform. See the
[detailed support table](docs/user-guide.md#native-blender-import-support)
before planning a large import.

## Requirements

- **Blender 5.2**
- A legally owned copy as one of these:
  - a **PC retail ISO**, **Xbox 360 XGD2 ISO**, or BF1943 **Xbox LIVE STFS
    package**, either directly or as the only identifiable source member in a
    ZIP
  - an **installed PC game folder**, including the Vietnam expansion (tested with
    one patched copy)
- Free disk space for the reusable asset cache

PC retail ISO extraction currently requires Windows because it uses the disc's
Windows Installer database and `expand.exe`. Installed game folders, Xbox 360
XGD2, and STFS reading are platform-independent.

> **BF1943 status:** Meshes, characters, vehicles, props, animations, and all
> five maps import from the one package that was tested. Of its 1,510 textures,
> 11 can only be extracted as raw files. Colors are approximate, because most of
> the Xbox shader code is not decoded. See the
> [test results](docs/validation-and-unknowns.md#battlefield-1943-xbox-live-package).

> **PS3 status:** Some parsers recognize PS3 resources, but PS3 discs and imports
> are unverified, because the maintainer does not own that release.

## Installation

1. Build or download the extension ZIP.
2. In Blender, open **Edit > Preferences > Get Extensions**.
3. Choose **Install from Disk** and select the ZIP.
4. Enable **Bad Company 2 Frostbite Importer** if needed.

Developers working from a source checkout can install the repository root as
an extension. Build and test commands are in
[Development](docs/development.md).

## Quick start

1. Open the **Frostbite** tab in the 3D View sidebar. Press **N** if the sidebar is
   hidden.
2. Use **File** to choose the PC/Xbox 360 ISO, BF1943 Xbox LIVE package, or a
   ZIP containing one of those files, or **Folder** to choose an installed PC
   game. Scanning runs in the background, so Blender remains usable.
3. For a PC or BF1943 map, select a level and choose **Import Map**. To browse a PC
   map's individual objects first, choose **Index Map Objects**.
4. For other PC content, choose an archive and select
   **Index Selected Archive**. Xbox assets are indexed during the initial scan.
5. Filter or search the asset list, select an item, and choose
   **Import Selected** or **Extract Raw**.

**File > Import > Bad Company 2 / Frostbite 1** can open a source file, import the
map chosen in the sidebar, and browse indexed assets. Installed games, the list of
maps, and archive indexing are only in the sidebar.

Search options, material modes, and complete characters and vehicles are explained
in the [user guide](docs/user-guide.md#workflow). If something does not work, see
[Troubleshooting](docs/user-guide.md#troubleshooting).

## Good to know

- Source media is always read-only.
- The cache can grow to many gigabytes, especially after **Index All (Slow)** or
  map imports. **Clean Up Cache** in the add-on preferences shows what uses the
  space and deletes what you choose.
- Saved `.blend` files load their textures from the cache unless you pack them.
  Deleting the cache breaks those files. On Linux and macOS, the default cache is in
  the temporary folder, so choose another one.
- A source inside a ZIP is extracted into the cache once and needs space for its
  full size.
- Complete maps import from PC and BF1943. Xbox 360 BC2 maps are disabled, and its
  meshes come without source materials.
- Maps can be imported intact, damaged, or destroyed, but one-piece props stay
  whole and collapse is not simulated.
- Decoded PC colors are unlit and have not been compared with the game. Glass
  and some foliage keep an approximate color.
- Static map import does not recreate game logic, collision,
  audio, local lights, fog, weather changes, or every shader effect.
- A map import skips damaged or unsupported parts and lists them. A failed import
  leaves nothing behind.
- If Blender reports a damaged catalog, use **Rebuild Catalog** in the **Source**
  panel.
- Export and archive rebuilding are not implemented.

Read the [complete limitations](docs/user-guide.md#current-limitations) and
[cache behavior](docs/user-guide.md#cache-behavior) for details.

## Documentation

- [User guide](docs/user-guide.md): workflow, settings, cache, and
  [troubleshooting](docs/user-guide.md#troubleshooting)
- [Changelog](CHANGELOG.md)
- [Format and architecture documentation](docs/README.md)
- [PC platform notes](docs/platforms/pc.md)
- [Xbox 360 platform notes](docs/platforms/xbox-360.md)
- [Validation evidence and open questions](docs/validation-and-unknowns.md)
- [Building and testing](docs/development.md)
- [Improvement roadmap](docs/roadmap.md)

## License

Copyright (C) 2026 TzeentchNet

This program is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It comes without any warranty. The full text is in [`LICENSE`](LICENSE).

## Credits and legal

Format behavior was studied and validated with help from:

- [AnirohDev/FBOneTools](https://github.com/AnirohDev/FBOneTools)
- [Powback/Bad-Company-2-Map-Editor](https://github.com/Powback/Bad-Company-2-Map-Editor)
- [openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter)
- Local Frostbite research tools supplied for this project

The PC render-state bit meanings and the PC `VisualTerrain` layout come from
bc2-exporter, as does the way maps choose their weather. This project does not
bundle code, executables, or copyrighted game assets from those sources.

Battlefield, Frostbite, Electronic Arts, and DICE are
trademarks of their respective owners. Use the importer only with media and
assets you are legally permitted to access.
