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

- **Terrain against the game:** compare imported PC roads and ground with
  in-game images, and add the terrain normal maps.
- **Fog and exposure:** draw the PC fog and offer the game's exposure limits.
  The fog values are already read. Compare the result with in-game images.
- **Xbox weather:** check whether BF1943 maps use the same weather resources.
- **Remaining object shaders:** PC object colors are decoded, but some foliage,
  bark, glass, and burning wrecks still use the older approximation. They read
  runtime constants or vertex fields the importer does not decode.
- **Object colors against the game:** compare decoded rocks, fences, and
  buildings with in-game images.
- **Import time:** decoding object colors slowed the `MP_007` test by about 30%.
- **Terrain tile gaps:** join outer terrain tiles, which stop one sample short
  of their bounds.
- **Texture color spaces:** use the PC sRGB flag for object materials whose
  shader is not decoded. Decoded ones already use it.
- **`SP_01` cliff grass:** one terrain shader reads an unknown constant.
- **Xbox normals:** PC normals are decoded, but Xbox 360 and BF1943 layouts
  need their own evidence.
- **Rejected character meshes:** ten PC MeshData resources, including the
  `US_03` and `US_04` LOD0 bodies, fail on a declared UV channel.
- **Combined opacity:** glass and other blended surfaces that multiply several
  texture channels stay opaque with a diagnostic.
- **Xbox render state:** decode the flags in version-117 databases, so BF1943
  stops guessing cutouts from names.
- **Installed game check:** test the folder source with a real installed and
  patched copy, including the `Package` load order. Then consider finding EA
  and Steam installs automatically.
- **BF1943 map recheck:** run the destroyed-part rule, the transform fix, and
  the map test on the five BF1943 maps. This needs the BF1943 package.
- **One-piece props:** rigid and skinned props have health states but no parts,
  so **Destroyed** leaves them whole. Find out whether a prop with one
  component can be left out safely.
- **Destruction in the game:** compare the damaged and destroyed states with
  in-game images.
- **MI28 check:** the MI28 integration test fails on its Main/MainMetal
  material.
- **DBX byte arrays:** the value type handled as a fallback is a counted byte
  array. The count was 1 in all 3.6 million cases checked, so nothing is known
  to break today.
- **Selectable LODs:** only LOD0 is imported.
- **Collision meshes, ragdolls, and soot meshes:** optional extras.
- **More Granny curve types:** extend coverage as real clips need them.
- **BF1943 code-5 textures:** five textures stay raw until their channels are
  verified.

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
