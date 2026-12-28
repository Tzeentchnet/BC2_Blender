# Improvement roadmap

Candidate work for the importer. The larger projects are done. Finished items
are removed, so nothing listed here is implemented yet. Current behavior and
limits are in the [user guide](user-guide.md#current-limitations); open format
questions are in [Validation and unknowns](validation-and-unknowns.md).

Many items come from a December 2026 review of
[openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter), a
GPL-3.0-or-later BC2 data exporter. "Probed" means we checked the claim
against PC retail data. "Not probed" means it rests on that project's work
alone and must be verified here before the docs call it **verified**.

## Smaller items

- **Terrain against the game:** compare imported roads and ground of both games
  with in-game images, and add the terrain normal maps.
- **Fog and exposure:** draw the fog of PC maps and offer the game's exposure limits.
  The fog values are already read. Compare the result with in-game images.
- **Remaining object shaders:** brick materials that use integer operations or an unknown
  vertex value, and billboards that mix several normals. See
  [What cannot be followed](shaders-and-materials.md#what-cannot-be-followed).
- **Highlights and reflections:** read strength and sharpness from the shader instead of
  using Blender's defaults. The formula is
  [known](shaders-and-materials.md#strength-and-sharpness). It only helps together with the
  sky reflection, which needs the game's cube maps in the material.
- **Shaders of a chosen map:** every PC map has its own version of shared shaders. Let the user
  choose the map when a vehicle or prop is imported alone, for example to get its snowy version.
  See
  [Material-database provenance and cache](shaders-and-materials.md#material-database-provenance-and-cache).
- **Object colors against the game:** compare decoded rocks, fences, vehicles, and
  buildings with in-game images.
- **BF1943 terrain tile gaps:** join outer terrain tiles, which stop one sample
  short of their bounds. The PC rule does not fit, because BF1943 tiles do not
  repeat their neighbor's first row.
- **Xbox 360 BC2 normals:** the BF1943 rule already runs on them, but nobody has checked
  the result.
- **Installed game search:** consider finding EA and Steam installs
  automatically.
- **BF1943 map recheck:** the map test passes on all five BF1943 maps. Still
  check the destroyed-part rule, the transform fix, and the map panel there.
- **One-piece props:** rigid and skinned props have health states but no parts,
  so **Destroyed** leaves them whole. Find out whether a prop with one
  component can be left out safely.
- **Destruction in the game:** compare the damaged and destroyed states with
  in-game images.
- **DBX byte arrays:** the value type handled as a fallback is a counted byte
  array. The count was 1 in all 3.6 million cases checked, so nothing is known
  to break today.
- **Selectable LODs:** only LOD0 is imported.
- **Collision meshes, ragdolls, and soot meshes:** optional extras.
- **More Granny curve types:** 36 PC clips and eight BF1943 clips still fail,
  mostly delta clips with `DaConstant32f` rotation or translation. See
  [Rejected clips](formats/granny-animation.md#rejected-clips).
- **BF1943 mip levels:** find the smaller levels of the RGB565 textures and of the sky
  cube maps. Only the full size is imported.

## Not planned

- Audio, HUD, gameplay logic, and bot navigation do not fit a Blender
  importer.
- Export stays secondary to import. See the
  [export roadmap](user-guide.md#export-roadmap) and
  [design constraints](import-export-design.md).

## Rules for every item

- Add synthetic tests, and keep game data out of the repository.
- Update the format docs in the same change, using their confidence labels.
- Record PC, Xbox 360, and BF1943 evidence separately.
- Credit ported code, and update the README's credits statement, which
  currently says no external code is bundled.
- Remove finished items from this page.
