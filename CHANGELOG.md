# Changelog

What changed for users in each version. Downloads and checksums are on the
[releases page](https://github.com/Tzeentchnet/BC2_Blender/releases).

## 0.10.0 (2026-12-28)

### Before you update

- UV layers and materials of characters and many other meshes changed. Import
  them again if you rely on layer names. In files made with 0.9.0 or older, `UV1`
  on characters holds a field that is not a UV, and the real layers start at
  `UV2`.
- Import Battlefield 1943 assets and PC glass, vehicles, and characters again to get
  their new materials. Saved files are not updated.
- Imported clips no longer change your scene's frame rate and frame range. Turn on
  **Match scene to imported clip** to get that back.

### Added

- **Clean Up Cache** in the add-on preferences shows what uses the space and deletes
  what you choose. Leftover temporary files are deleted automatically after a day.
- **Rebuild Catalog** in the **Source** panel replaces a damaged catalog.
- Battlefield 1943 characters, props, and trees import directly with armatures,
  materials, and textures.
- Battlefield 1943 objects take color, transparency, bumps, and normals from the game's
  own shaders and meshes. Many look darker than before, because the game lights them with
  a very bright sun. Its maps take longer to import, for example 19 instead of 5 seconds
  for Wake Island.
- Battlefield 1943 maps bring their own sun and sky. As with PC maps, this replaces the
  World of your scene. Turn off **Import sun and sky** to keep it.
- The ground of Battlefield 1943 maps blends sand, grass, cliffs, mud, and seabed as in the
  game, instead of hard-edged patches of one texture each. Roads, tire tracks, leaves, oil,
  and puddles are there too.
- PC glass, blended surfaces, and bumps come from the game's shaders too, including
  vehicles and characters.
- **Show Complete Characters** lists the files that import a whole soldier.
- The sidebar says what the selected asset will become in Blender, and shows its full
  path.
- **File > Import** can open an installed game.
- [How to import assets](docs/ui/USAGE.md) explains the steps with pictures. The user
  guide has a troubleshooting section, map names, and cache sizes.

### Changed

- Importing a single asset from PC is faster once its archives are indexed. On one
  computer, a T-90 went from 23 to 8 seconds and a US Assault soldier from 91 to 21.
- On Vietnam maps, every material with a shader gets its color from it, up from
  17 percent.
- The sidebar is easier to use:
  - Messages are at the top and no longer cut off, and a scan shows its progress.
  - Filters and searches apply at once, so the refresh buttons are gone.
  - **Index All** is offered as soon as a game is opened. Sections that cannot be used
    yet are hidden.
  - An empty list explains why it is empty.
  - The browse window fits on the screen and has its own **Import Selected** button.
- Many buttons and settings have clearer names:

  | Before | Now |
  |---|---|
  | **Folder** | **Open Installed Game** |
  | **File** | **Open Disc Image or Package** |
  | **Index Selected Archive** | **Index Selected** |
  | **Content group**, **Resource type** | **Content**, **Type** |
  | **Levels / DBX** | **Entities & Levels (DBX)** |
  | **Collapse identical paths** | **Hide duplicates** |
  | **Hide LOD variants** | **Hide LOD data** |
  | **Composite visibility** | **Part visibility** |
  | **Import linked vehicle assembly** | **Import complete vehicles** |
  | **Include Z-only subsets** | **Include shadow-only geometry** |
  | **Create detailed diagnostics Text datablocks** | **Save diagnostics as text**, now also in the sidebar |

- A map with damaged parts imports the rest and lists what is missing.
- A failed import leaves nothing behind, and **Import Selected** is one undo step.
- A scan continues when you close its window or open another file. Import settings
  stay for the whole session, and the last source is remembered.
- The archive list shows every archive. Shared folders are no longer listed as maps.

### Fixed

- The sidebar seemed stuck during a scan until the mouse moved over it.
- Only the first animation that could not be imported was reported. **Save diagnostics
  as text** now lists all of them.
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
  cylinders on Iwo Jima, were magenta.
- Leaves and other dull surfaces, such as wood, plaster, and the ground, had a sheen that
  the game does not have. Leaves seen from the side turned into pale squares.
- PC vehicles, buildings, and props that were imported on their own could come with the
  materials of a snow map, for example an M1A2 or T-90 with white tracks. Maps without snow now
  come first.
- Glass and other surfaces that change with the viewing angle looked wrong on objects away
  from the center of the scene, for example almost everywhere on maps.
- One ground texture blend of `SP_01` was missing.
- Parts of Battlefield 1943 vehicles, such as the tires, seats, and spare wheel of the
  jeep, were white.
- The steel barricades on Battlefield 1943 beaches showed scrambled pieces of their texture.
- Battlefield 1943 palms and other trees had solid leaf cards. Leaves, fences, razor
  wire, and hair are now cut out with the values stored in the game, and one-sided
  surfaces hide their back.
- Battlefield 1943 terrain had spikes, 160 textures were decoded in the wrong
  format, and 11 could not be imported, among them the skies.
- Patched and original versions of a file could replace each other in the cache.
- Textures could go missing, or an import could fail with a database error, when several
  Blender windows imported at the same time, most of all into an empty cache.
- Surfaces that the game never draws, such as invisible walls and occluders, were visible.
- Materials held some textures twice.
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
