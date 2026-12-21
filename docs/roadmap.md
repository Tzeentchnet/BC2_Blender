# Improvement roadmap

Candidate work for the importer, in suggested order. Nothing here is
implemented yet. Current behavior and limits are in the
[user guide](user-guide.md#current-limitations); open format questions are in
[Validation and unknowns](validation-and-unknowns.md).

Many items come from a December 2026 review of
[openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter), a
GPL-3.0-or-later BC2 data exporter. "Probed" means we checked the claim
against PC retail data. "Not probed" means it rests on that project's work
alone and must be verified here before the docs call it **verified**.

Effort is relative: small, medium, or large.

| # | Improvement | Benefit | Effort | Evidence |
|---:|---|---|---|---|
| 1 | [Stored normals](#1-stored-normals) | Better shading on nearly every mesh | Medium | Probed |
| 2 | [Source render state](#2-source-render-state) | Correct transparency, cutouts, and two-sided faces | Small to medium | Probed |
| 3 | [Wider map validation](#3-wider-map-validation) | Confidence beyond `MP_001` | Small to medium | Known gap |
| 4 | [Installed game folder](#4-installed-game-folder) | No disc image needed; PC data outside Windows | Medium | Not probed |
| 5 | [Second vertex stream](#5-second-vertex-stream) | Source UVs for the remaining materials | Medium | Probed |
| 6 | [Terrain layers and decals](#6-terrain-layers-and-decals) | Roads, tracks, and real ground blending | Large | Layout probed |
| 7 | [Sun, sky, and fog](#7-sun-sky-and-fog) | Maps open with their own lighting | Medium | Not probed |
| 8 | [Selectable destruction state](#8-selectable-destruction-state) | Show damaged or destroyed objects | Medium | Partly known |

## Next: better results from data already read

### 1. Stored normals

The importer applies smooth shading and ignores the normals in the vertex
data. In `mp_common`, 1,813 of 1,820 PC LOD0 subsets have stored normals, with
a median agreement of 0.99 with the geometry.

- Decode the normal per vertex layout, and apply it as Blender custom normals.
- Handle winding, axis conversion, and part or bone transforms together.
- Fall back to smooth shading where a layout has no usable normal.

**Done when:** normals are correct on rigid, composite, and skinned samples,
survive save and reopen, and don't noticeably slow a full map import. Xbox
layouts need their own evidence.

### 2. Source render state

Shader databases hold flags for transparency, decals, alpha test and its
cutoff, and two-sided faces. The importer skips them and partly guesses
cutouts from names. No unknown flag bits appeared in the three PC level
databases checked.

- Expose the flags on the resolved material and use them ahead of names.
- Keep name-based guessing only where no material key resolves, and label it.

**Done when:** all 33 PC map pairs are audited, with every disagreement
between the flags and the current guess listed and explained.

### 3. Wider map validation

Only `MP_001` has passed a full PC import, save, and reopen in Blender. The
destroyed-part rule was checked in map data on `MP_001` and `MP_006` only.

- Give the map integration test expected results for more PC levels, including
  a snow or desert map and a single-player map.
- Check the destroyed-part rule on all PC maps and the five BF1943 maps.

**Done when:** each added level has recorded counts and a passing run. This
is best done early, because items 1 and 2 affect every map.

## Then: easier access and fuller coverage

### 4. Installed game folder

Only disc images, packages, and ZIP files are accepted. An installed copy
already has the `.fbrb` archives on disk, so it needs no Windows Installer or
cabinet step.

- Add a read-only folder source beside the existing ones in `core/source.py`.
- Start with a folder picker; add automatic EA and Steam detection later.
- Decide how patched archives override the base game before listing assets.

**Done when:** the same asset resolves identically from the disc and from an
installed copy, and the source folder is never written to.

### 5. Second vertex stream

Layout records that use a second vertex stream are discarded: 60 of 121 in
`MP_001`. Most materials have another usable variant, so only 59 of 1,702
textured ones are fully affected, mainly terrain and undergrowth.

**Done when:** those materials either get their source UV route or a specific
diagnostic that explains why not.

## Larger projects

### 6. Terrain layers and decals

Terrain color currently comes from a material map plus matched detail
textures. Decals are counted but not built. The exporter's `VisualTerrain`
layout read all 23 files we tried to the last byte, including decal meshes,
layer combinations, and mask-atlas tiles.

Suggested stages, each useful alone:

1. A `VisualTerrain` parser with synthetic tests and no Blender changes.
2. Decal meshes for roads and tracks, with source materials.
3. Mask-atlas layer blending, replacing the filename-based texture choice.

**Done when:** each stage is checked against in-game references. Reading a
file to its end proves the layout, not the meaning of every field.

### 7. Sun, sky, and fog

The exporter chooses each level's weather state and reads sun angle, colors,
fog, and the sky panorama. RGBA16F sky textures already convert to EXR, so
the image side is partly in place.

**Done when:** a map can optionally import a sun lamp and sky world, and the
sun direction matches in-game shadows. Fog can stay an approximation.

### 8. Selectable destruction state

Maps import objects intact and omit destroyed parts. A choice of intact,
damaged, or destroyed would build on the same health data. Standalone building
imports could use it too.

**Done when:** each state shows a consistent set of parts, and parts are never
hidden on a name that did not match.

## Smaller items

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
