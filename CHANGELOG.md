# Changelog

What changed for users in each version. Downloads and checksums are on the
[releases page](https://github.com/Tzeentchnet/BC2_Blender/releases).

## Unreleased

### Before you update

- UV layers and materials of characters and many other meshes changed. Import
  them again if you rely on layer names. In files made with 0.9.0 or older, `UV1`
  on characters holds a field that is not a UV, and the real layers start at
  `UV2`.
- Imported clips no longer change your scene's frame rate and frame range. Turn on
  **Match scene to imported clip** to get that back.

### Added

- **Clean Up Cache** in the add-on preferences shows what uses the space and deletes
  what you choose. Leftover temporary files are deleted automatically after a day.
- **Rebuild Catalog** in the **Source** panel replaces a damaged catalog.
- Battlefield 1943 characters, props, and trees import directly with armatures,
  materials, and textures.
- The user guide has a troubleshooting section, map names, and cache sizes.

### Changed

- Importing a single asset from PC is faster once its archives are indexed. On one
  computer, a T-90 went from 23 to 8 seconds and a US Assault soldier from 91 to 21.
- On Vietnam maps, 90 percent of the materials get their color from the game's
  shaders, up from 17 percent.
- A map with damaged parts imports the rest and lists what is missing.
- A failed import leaves nothing behind, and **Import Selected** is one undo step.
- A scan continues when you close its window or open another file. Import settings
  stay for the whole session, and the last source is remembered.
- The archive list shows every archive. Shared folders are no longer listed as maps.

### Fixed

- Map objects lost their materials when a map used the same mesh with different
  ones.
- Textures that store other data in their alpha channel were too dark or black.
- Bumps were lit from the wrong direction, because normal maps used the wrong UV
  layer. Characters with DXT5 normal maps were also shaded wrongly.
- `UVMap` was not a texture coordinate on some PC meshes, and some soldier bodies,
  such as `US_03` and `US_04`, were rejected.
- PC terrain had gaps between its outer tiles.
- Many weapon animations failed to import.
- A clip imported onto an existing armature ignored its scale and axes.
- Boulders and gas cylinders on Battlefield 1943's Wake Island maps, and gas
  cylinders on Iwo Jima, were magenta. The cylinders are gray, because their color is
  not decoded.
- Battlefield 1943 terrain had spikes, and 160 textures were decoded in the wrong
  format.
- Patched and original versions of a file could replace each other in the cache.
- Textures could go missing when two Blender windows imported at the same time.
- One damaged archive stopped **Index All**, and the scan buttons could repeat the
  previous job.
- PC discs could not be unpacked into a cache folder with special characters in its
  path.
- The documentation link opened another project.

## 0.9.0 (2026-12-21)

- PC maps use the game's own terrain layers, roads and decals, sun, sky, and object
  colors. They also use the normals, cutouts, and transparency stored in the game.
- Buildings and props can be imported **Intact**, **Damaged**, or **Destroyed**.
- An installed PC game can be opened with the new **Folder** button.
- Map imports are faster: `MP_001` went from about 30 to 19 seconds on one computer.
- The map panel appears for Battlefield 1943.
- HDR textures, characters with more than four bone influences for each vertex,
  stretched map objects, and the MI28's metal were fixed.

## 0.8.0 (2026-11-02)

- Battlefield 1943: opens the Xbox LIVE package directly and imports its meshes,
  textures, terrain, vehicles, skeletons, animations, and all five maps.
- A disc image or package can be opened from a ZIP.

## 0.7.6 (2026-11-02)

First release on GitHub.

- Browses PC and Xbox 360 disc images without changing them.
- Imports meshes, textures, terrain, water, PC characters with animations, PC
  vehicles, and complete PC maps, with materials from the game's shader databases.
