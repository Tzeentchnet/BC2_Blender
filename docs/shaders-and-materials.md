# Shaders and materials

## Audit status

The whole document was last audited on 2026-11-02 against the shader parser,
catalog/repository lookup, Blender material construction, unit tests, smoke
assertions, and named retail-media audit scripts. The BF1943 results come from
that audit. PC sections added or changed since then were checked with the work
they describe.

On 2026-12-21 the 132 dependency-free tests, the Blender 5.2.2 factory-startup
smoke test, and the retail `MP_001`, AH60, and MI28 integrations passed. Other
numeric retail results remain recorded evidence from the named Blender
5.2/5.2.2 runs. The sections on object shaders, render states, and BF1943 were rewritten and
checked on 2026-12-28.

The terms **verified**, **implemented**, **heuristic**, and **unknown** follow
the [documentation confidence labels](README.md#confidence-labels). The full
validation inventory and current unsupported boundaries are in
[Validation and unknowns](validation-and-unknowns.md).

> **Highlights and sky reflections are not captured in all materials at this time.** This
> applies to both games. Color, transparency, and bumps come from the game's shaders, but the
> shine of most glossy materials is Blender's default. It can look more even, grayer, or, at
> flat angles, brighter than in the game. Surfaces without any shine in the game, such as
> leaves and wood, are matte in Blender too. See
> [Reflections and highlights](#reflections-and-highlights).

## Why shader inspection is required

Texture format is not material meaning. Frostbite material metadata and shader
database entries determine:

- which resource is bound to each slot;
- which UV set and scale are used;
- channel swizzles;
- color-space treatment;
- tangent-space reconstruction;
- how detail normals are combined with the base normal.

The material importer performs mesh-to-shader-database association for
resolved PC complete-map, character, vehicle, and direct rigid/tree surfaces;
BF1943 complete-map surfaces; and BF1943 direct mesh sets with deterministic
descriptor surfaces. It preserves every recovered binding and reads the
[shader programs](#object-shaders) of the surface for its color, opacity, and
normal map. It does this for PC DX11 and for BF1943 Xbox shaders. Texture names
decide only where a program cannot be followed.

## Import material modes

The Blender adapter implements three dependency policies. They do not change
the parser's interpretation of source material records:

- **Materials and Textures** is the implemented full path described in this
  document. It resolves source surfaces, reads the applicable PC DX11 or
  BF1943 Xbox shader database, converts referenced texture resources, and
  builds Blender graphs.
- **Materials Only** resolves subset-to-surface identity and creates named
  materials with source-reference metadata, but does not read shader databases
  to resolve texture bindings and does not load or convert texture images.
  Terrain material-map names may be retained as metadata, but the terrain uses
  a simple material rather than an image-driven layer graph.
- **Simple Placeholders** bypasses source surface and terrain-material
  resolution and creates neutral materials. Geometry, UVs, source part
  metadata, and transforms are unchanged.

Direct import of an `ITexture` or `XenonTexture` remains an explicit image
operation and is not disabled by the mesh/map material mode. `Ps3Texture`
uses the same dispatch entry, but PS3 media, storage variants, and converted
output have not been validated; recognizing that type name is not verified
native support. Only **Materials and Textures** should be used when validating
the shader and texture behavior documented below.

## BF1943 Xbox shader database

**Verified and implemented for one Battlefield 1943 Xbox LIVE package.** The
seven cataloged `Dx9ShaderDatabase` resources use a version-117 sequential
stream. The parser is selected from the catalog's `xbox360` platform and
resource type; it is not selected by guessing byte order from the payload.
All seven resources consume exactly to EOF:

| Resource | Bytes | Material entries | Recovered material bindings |
|---|---:|---:|---:|
| `systems/ui/shaders.res` | 20,709 | 11 | 1 |
| `Scenes/UIBackground/shaders/single.res` | 68,650 | 3 | 2 |
| `Levels/Coral_sea/Shaders/Single.res` | 2,333,734 | 299 | 1,174 |
| `Levels/Guadal_Canal/Shaders/Single.res` | 3,871,864 | 563 | 2,663 |
| `Levels/Iwo_Jima_s/Shaders/Single.res` | 4,358,425 | 594 | 2,752 |
| `Levels/Wake_island_s/Shaders/Single.res` | 4,019,811 | 544 | 2,553 |
| `Levels/Wake_island_tutorial/Shaders/Single.res` | 3,964,783 | 551 | 2,582 |

The structure is:

1. At file-relative offset `0x00`, a big-endian `uint32` version (`117`),
   followed by a one-byte zero flag. The first unaligned big-endian section
   count begins at offset `0x05`.
2. Parameter blocks: a big-endian `uint32` count, then records whose
   big-endian `uint32` size includes the size field. Known record-relative
   fields are a 20-byte header, six one-byte counts, a two-byte footer,
   140-byte texture records, 56-byte properties, and 40-byte properties.
   Texture records contain a four-byte little-endian source binding value and
   a 136-byte NUL-padded Latin-1 path. The low byte is the texture slot; the
   complete value is retained because higher bytes occur in the source.
   Remaining bytes up to the declared block size are bounded opaque metadata.
3. Binding tables: a big-endian count; each record begins with a big-endian
   `uint16 k` and has `4k + 2` following bytes.
4. Register tables: a big-endian count; each record begins with a big-endian
   `uint32 k` and has `4k` following bytes.
5. Vertex and pixel shader sections: each record has a 16-byte reference,
   big-endian code size, code bytes, and three big-endian section indices.
   A vertex record additionally ends with a big-endian element count,
   `12 * count` bytes, and 16 bytes of declaration metadata.
6. Programs: big-endian count plus fixed 48-byte records. Record-relative
   offsets `0x10` and `0x14` hold the
   [render state and alpha reference](#bf1943-render-state-and-coverage);
   `0x20` and `0x24` select vertex and pixel shaders; `0x28` and
   `0x2C` select parameter blocks. A second equal count introduces 92-byte
   Xbox program keys: entry, fragment, and layout references occupy the first
   48 bytes and 44 permutation bytes follow.
7. Vertex layouts: a big-endian count plus 89-byte records, like the
   [PC records](#pc-vertex-layout-records) but with Xbox format codes. Their
   16-byte references are validated against program keys and mesh-part names.
   Records with an unknown format are rejected. None occurs in the seven databases.
8. Three name maps (entry, fragment, and mesh part) contain a big-endian count
   followed by NUL-terminated names and 16-byte references. Entry groups then
   map each entry reference to a big-endian count and big-endian `uint16`
   program indices.

The parser checks every shader, program, parameter, table, layout, fragment,
entry, and group reference. Every program must belong to exactly one entry
group, and the entry named by its 92-byte key must agree. Synthetic fixtures
cover the mixed binding value, declaration tail, 92-byte key, render state,
unsafe count, program-index, and key-count failures. Made-up Xenos programs cover
the coverage tracer.

Program offset `0x2C` is the material parameter block in every inspected
program with textures; offset `0x28` added no texture in any of the 17,697
program records across the seven resources. Materials merge the texture records from
all programs linked to their exact entry. Xbox variants retain their program,
shader, parameter-group, and partial-layout links. The arithmetic of the programs is
described under [Object shaders](#object-shaders).

### BF1943 render state and coverage

**Verified on the named BF1943 package and implemented.** The program records
hold the same render-state word as the
[PC records](#pc-render-state-and-coverage), at the same offsets. Offsets are
relative to the 48-byte record, and all values are big-endian:

| Offset | Type | Meaning |
|---:|---|---|
| `0x00` | 16 bytes | reference |
| `0x10` | `uint32` | render-state flags, with the PC bit meanings |
| `0x14` | `uint32` | alpha reference, 0 to 255 |
| `0x18` | `uint32` | **unknown**; almost every record has its own value |
| `0x1C` | `uint32` | 0 in every level program |

Evidence from the 17,647 programs of the five level databases:

- No bit outside the known PC set occurs. The usual values are `0x180` (opaque),
  `0x190` (alpha test), and `0x1D0` (alpha test, two-sided).
- The variants of a material never disagree, and none of the 841 different
  material keys has another state or other coverage in another level.
- The alpha references are sensible for their materials: 127 (0.5) for palm
  fronds, 76 (0.3) and 51 (0.2) for acacia, and 25 (0.1) for beech leaves.

The console compares the alpha of the first pixel shader output with the
reference. [`core/xenos.py`](../bc2_frostbite_importer/core/xenos.py) follows that
alpha, and any kill instruction, back to texture slots and channels. This trace is the
fallback where the [arithmetic](#object-shaders) cannot be followed. The pixel shaders are
big-endian containers with the magic `0x102A1100`:

| Offset | Type | Meaning |
|---:|---|---|
| `0x04`, `0x08` | `uint32` | offset and size of the physical part |
| `0x18` | `uint32` | offset of the shader header |
| header + `0x00`, `0x04` | `uint32` | offset of the microcode in the physical part, and its size |

A value written under a condition, or in code that a forward jump can skip, adds
its channels to the earlier ones. Loops, calls, and backward jumps are rejected as
unsupported; none occurs. All 3,797 pixel shaders of the five levels trace without an
error.

| Source state | Material keys | Name rule used before |
|---|---:|---|
| Opaque | 622 | matched 123, mostly ground shaders with "grass" in the name |
| Alpha test on a texture channel | 94 | missed 73 |
| Blended or decal flag | 95 | missed 90 |
| Alpha test for distance fade only | 30 | matched 2 |

The traced channels are:

- **Color alpha** for all leaves, fronds, bushes, and tree billboards, and for
  infantry hair and tank tracks.
- **Mask red** (`_Gm`) for razor wire, chain-link fences, broken wood, and the holes
  in `DetailsMetal`.
- **Noise only, or none** for bark, which stays opaque.

Coverage is then applied by the
[same steps as on PC](#pc-render-state-and-coverage). A palm frond's shader is named
`Frond`, which the older name rule did not know, so palms had solid leaf cards.

Tree materials were compared with the previous importer in Blender, not with the
game.

### BF1943 map material coverage

The production all-map audit resolves the source DBX key
`mesh Name + "/" + shader partition` against each level database:

| Level | Unique surface keys | Exact | Unique full-partition suffix | Missing/ambiguous | Resolved binding instances |
|---|---:|---:|---:|---:|---:|
| `CORAL_SEA` | 79 | 78 | 0 | 1 | 352 |
| `GUADAL_CANAL` | 257 | 253 | 0 | 4 | 1,307 |
| `IWO_JIMA_S` | 288 | 277 | 2 | 9 | 1,407 |
| `WAKE_ISLAND_S` | 245 | 236 | 1 | 8 | 1,192 |
| `WAKE_ISLAND_TUTORIAL` | 249 | 240 | 1 | 8 | 1,212 |

Every binding on every resolved surface points to an indexed `XenonTexture`
resource in the selected level/common archive family. Missing or ambiguous
material keys remain explicit magenta diagnostics; the importer does not use
last-name fuzzy matching across meshes. Two gas cylinder meshes name no surface at
all and are [matched by name](formats/levels-and-maps.md#direct-placement-chain)
within the keys of their exact mesh.

On the five maps, all 1,031 distinct materials get their color from the
[shader program](#object-shaders).

Blender 5.2.2 full-material save/reopen validation produced:

| Scene | Source materials | Source images |
|---|---:|---:|
| Coral Sea | 71 | 94 |
| Guadalcanal | 237 | 215 |
| Iwo Jima | 263 | 226 |
| Wake Island | 228 | 215 |
| Wake Island tutorial | 232 | 222 |

All textures of these maps load. Terrain materials are not counted, but their images are. These results establish source-backed material
identity and texture selection, not visual parity with the original Xbox renderer.

#### Coral Sea carriers, wakes, and jetty

**Verified on the named BF1943 package.** Earlier versions rebuilt these surfaces
with hand-made graphs, whose texture roles and UV channels were worked out from
renders. They are now read from the shaders. A save/reopen test checks every
placement, and the decoded programs confirm or correct the earlier findings:

- Carrier hulls (14 surfaces) read the byte-24, byte-28, and byte-32 UV fields, for
  the repeating metal or wood, the baked occlusion, and the color palette.
- The two shoreline wakes, on 40 placements, blend the seabed texture with foam. The
  `wake` texture controls the opacity.
- The skydome is not lit and reads its own `sky_CS` texture. It is added to the World behind
  it; see [BF1943 sky](formats/weather.md#bf1943-sky).
- The jetty reads its diffuse textures.

### BF1943 direct character and vehicle materials

**Implemented and verified on the named BF1943 package.** Direct BF1943
mesh-set imports use the same persistent shader-key catalog as map
imports. The source-kind gate is limited to `XBOX360_STFS`; Xbox BC2 XGD2 and
PS3 standalone material lookup remain disabled and unverified. Direct
`MeshData` still has no deterministic descriptor and remains geometry-only.

The Japanese infantry LOD0 descriptor resolves five source materials and 17 source
images. The US Corsair resolves 24 source parts and four materials.

Vehicles such as the Willys jeep used to come out partly white. Its tires, seats, and
spare wheel have no texture with a color-like name: their color is the sum of a dark
constant and a noise texture. Only the shader says so.

## PC DX11 shader database

The implemented reader parses parameter groups, material keys, texture binding
indices, compiled vertex/pixel shader records, `RDEF` resource bindings, and
the block-5 vertex-layout/variant relationships. On the tested `MP_001`
database:

| Measurement | Result |
|---|---:|
| File size | 26,905,158 bytes |
| Material keys | 8,222 |
| Unparsed trailing bytes | 0 |

Material lookup is case-insensitive. Binding indices are preserved; list order
is not substituted for the original `tN` slot. Each material binding also
retains all reflected pixel-shader parameter names observed across its linked
rendering permutations and the reflected resource dimension. Indices above
255 preserve their source value while their low byte identifies the actual
DX11 slot; this is how bindings such as `t261` are associated with reflected
cube resource `t5` without losing source metadata. This distinguishes names
such as
`texture_Texture`, `texture_RepeatingNormalMap`,
`texture_Layer1_Detail2`, and `texture_OcclusionTexture`.

Parameter groups also hold constants and samplers; see
[Object shaders](#program-and-constants).

Block-5 layouts retain their reference, strides, field codes, physical byte
offsets, streams, and packed input components; see
[PC vertex-layout records](#pc-vertex-layout-records). An unknown field format,
an undeclared stream, or a field beyond its stride fails explicitly. Material
variants retain their block-table index, vertex shader, pixel shader,
parameter group, and linked layout.

Two analyzers read the programs, and neither is a general decompiler. One rebuilds the
[color, opacity, and normal](#object-shaders). The older one, described here, finds the UV
field of single textures. It follows texture sample coordinates through direct
moves, component swizzles, source modifiers, and affine `mul`/`add`/`mad`
chains from pixel inputs, through matching vertex outputs, to vertex input
components. The input signature and block-5 layout then map those components
to physical vertex byte offsets. Immediate scale/offset values are retained.
Conditional branches are merged: if one path zeros an output while the other
forwards a coordinate, the physical origin is retained but the transform is
marked unknown. Saturation, absolute-value modifiers, dynamic indexing, and
unsupported provenance follow the same conservative rule where possible; they
are never presented as exact affine transforms. An unimplemented instruction
invalidates live temporary-register provenance, preventing a later sample from
being assigned a stale physical source.

Negate and absolute-value modifiers live in an extended operand token of type
`1`. Versions before December 2026 looked for type `0` and ignored every
modifier. The fix did not change any recorded map count.

### PC vertex-layout records

Each block-5 group-2 record is 89 bytes. Offsets are relative to the record:

| Offset | Type | Meaning |
|---:|---|---|
| `0x00` | 16 bytes | reference |
| `0x10` | 16 x 4 bytes | elements: format, usage, byte offset, stream |
| `0x50` | `uint8` | element count |
| `0x51` | 4 x `uint8` | stream ids; `0xFF` is unused |
| `0x55` | 4 x `uint8` | stream strides |

| Format | Type | | Format | Type |
|---:|---|---|---:|---|
| 1 to 4 | `float32` x 1 to 4 | | 15 | `int16` x 2 |
| 5 to 8 | `float16` x 1 to 4 | | 19 | normalized `int16` x 2 |
| 12 | `uint8` x 4 | | 21 | normalized `int16` x 4 |

| Usage | Meaning |
|---:|---|
| 0 | generic, including UVs and [vertex values](#pc-vertex-values) |
| 1 | position |
| 2, 3 | bone indices, bone weights |
| 4, 5, 6, 7 | normal, tangent, binormal, binormal sign |
| 8, 9, 10 | rows of a per-instance transform |

The record layout and names come from
[openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter).

**Verified (PC retail):** checked on the DX11 databases of all 33 levels.

- All 3,693 records use known formats and declared streams. Every element
  starts where the previous one in its stream ends, and none exceeds its
  stride.
- 1,886 records have one stream. In 1,708 others, stream 1 holds only the
  three rows of an instance transform, 24 or 48 bytes. The mesh's own fields
  stay in stream 0. The other 99 are three-stream layouts: 33 for terrain
  patches and 66 with eight half4 fields, whose purpose is **unknown**.
- For all 47,123 pairs of vertex shader and layout, every `TEXCOORD` input of
  the compiled shader exists in the decoded layout.

**Implemented:** all streams are decoded, but only `half2` fields in stream 0
count as mesh UVs. Where plain and instanced variants could be compared (same
material, stride, pixel shader, and texture slot), all 120,281 routes agree.
Instanced variants are therefore traced only when the material has no plain
variant with that stride.

In `MP_001`, 59 of 1,702 textured materials have multi-stream layouts only.
Five undergrowth materials now get source UV routes. The other 54 are terrain
patch shaders. Their streams hold a grid coordinate and heights, so they have
**no stored UV to route**. No mesh placed by the importer uses them.

### PC render state and coverage

Each 48-byte PC block-4 record holds a render-state word and an alpha
reference. Offsets are relative to the record, and both values are
little-endian:

| Offset | Type | Meaning |
|---:|---|---|
| `0x00` | 16 bytes | reference |
| `0x10` | `uint32` | render-state flags |
| `0x14` | `uint32` | alpha reference, 0 to 255 |
| `0x20`, `0x24` | `int32` | vertex and pixel shader index |
| `0x2C` | `int32` | parameter-group index |

| Flag | Meaning | Used by the importer |
|---:|---|---|
| `0x1` | transparent pass | yes |
| `0x2` | decal | yes |
| `0x10` | alpha test at `reference / 255` | yes |
| `0x40` | no culling (two-sided) | yes |
| `0x4`, `0x80`, `0x100` | depth behavior | no |
| `0x400` to `0x10000` | color blend mode 1 to 7 | yes |
| `0x20000` to `0x800000` | alpha-channel blend mode 1 to 7 | no |

The bit meanings come from
[openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter), which read
them from the retail client. **Verified here:** no other bit occurs in the
406,117 records of the 33 PC level databases. The cutoffs also match values
recovered separately from shader code: 127 (0.5) for background trees and 51
(0.2) for jungle foliage. Transparency, decal, alpha test, cutoff, and
two-sidedness agree across every variant of a material, except for 25 surface
references whose variants disagree on transparency. There the variant chosen
for the mesh decides.

**Implemented:** the flags say that coverage matters, but not where it comes
from. The opacity is a result of the pixel shader, like the color, and is rebuilt as
[Blender nodes](#opacity). Where a program cannot be followed that far, the importer
traces which texture channels reach its `discard` tests, or the output alpha when
there is no `discard`. Results are stored as texture paths, because one material's
variants bind the same texture to different registers. The importer then:

- connects the channel when exactly one remains, or when exactly one of them
  is an alpha channel;
- ignores noise textures, which only fade detail levels by distance. Bark is
  the usual case, and it stays opaque;
- keeps the material opaque and reports `shader_alpha_unresolved` when several
  channels are combined.

Leaves are the usual case for this. Their opacity also contains a fade value that the
game writes and the importer does not know.

The alpha-test cutoff and backface culling follow the source in all cases.
`bc2_render_state` and `bc2_alpha_mode` record the result on each material.

| Blend mode | Blender result |
|---:|---|
| 0 | opaque |
| 1 | alpha blending, with the dithered method |
| 2 | adds the light of the surface to what is behind it |
| 4, 5 | multiplies what is behind it; mode 5 is **heuristic** |

The decal flag alone does not blend. **Verified (PC retail):** every decal material
that blends also has the transparent flag. Three have the decal flag only, such as the
lights of the Humvee, and are drawn opaque.

**Heuristic:** names such as "leaf" or "barbwire" select color alpha only when
there is no usable state. Every material of the BF1943 levels and of the 33 PC levels
has one.

The older name rule compared with the source, for all 14,555 subsets of the 33 PC
maps:

| Source state | Subsets | Name rule |
|---|---:|---|
| Opaque | 12,644 | wrongly cut 109 |
| Alpha test on a texture channel | 1,034 | missed 558 |
| Blended | 524 | missed 521 |
| Alpha test for distance fade only | 353 | wrongly cut 6 |

### Material-database provenance and cache

Standalone material lookup no longer starts from `MP_001`, scans databases in
path order, or uses a hard-coded `MP_004` fallback. Candidate databases are
ranked by:

1. the selected mesh/archive level;
2. archives containing another indexed copy of the same virtual mesh path;
3. the persistent exact material-key index;
4. deterministic remaining `Dx11_Single.res` discovery.

On PC, the databases of snow maps come after all others, whatever their rank. They are only
used first for a mesh whose copies are all in folders of snow maps.

This is the generic standalone prop/vehicle path. PC shared-character import
separately indexes the known `MP_001` duplicate of the common character
permutations; that bounded retail rule is documented below and is not a
fallback applied to unrelated standalone assets.

An exact key remains preferred. If a mesh-set key is absent because the retail
database compiled the same referenced shader beneath a component mesh prefix,
the importer may use a **unique match of the complete shader-partition
suffix**. A last-name-only match is not allowed, and multiple complete-suffix
matches remain unresolved.

The source-fingerprint catalog records each scanned shader-database asset and
its case-insensitive material keys. Reindexing an archive deletes dependent
rows through foreign keys. Selectively parsed databases are cached for the
repository session by asset ID, normalized requested material keys, and
normalized shader partitions. The selected archive/resource pair is preserved
on each Blender material as `bc2_shader_database_source`; differing
definitions found while multiple candidate databases are loaded produce a
diagnostic rather than silently replacing the higher-ranked source.

Three tested Barrack DBX surfaces use `cheap_Wood`, `cheap_WoodPlanks`, and
`cheap_MetalStairs` partition names while the same mesh's shader database keys
omit the `cheap_` prefix. If exact lookup fails, the importer tries that one
narrow alias and records both requested and resolved keys. It does not apply
general fuzzy shader-key matching.

**The same key can hold different shaders on different maps.** **Verified (PC):** the track
shader of the M1A2 in `MP_012CQ` and of the T-90 in `SP_02`, two snow maps, blends in
`tanktracks_Snow`. The T-90 in `MP_001` and the M1A2 in `SP_005` have plain tracks.

An installed copy with the Vietnam expansion has 107 level databases. Snow maps share 12,773
keys with other maps, and for 628 of them they bind a set of textures that no other map has.
Of these, 519 include a snow texture. They belong to houses, walls, sandbags, road signs,
weapons, characters, and tank tracks. This is why snow maps come last when an object is
imported alone. Complete maps always use their own database.

A database counts as one of a snow map when at least 50 of its keys contain `snow`. **This rule
is heuristic**, but the data leaves no doubt: 23 databases have 142 to 394 such keys, and the
other 84 have at most 5. The snow maps are `MP_007`, `MP_008`, `MP_012`, `MP_SP_002`,
`SP_004_B`, `SP_02`, and `SP_04`, with their variants. The rule is not applied to BF1943.

The 107 databases describe 2,412 meshes that the catalog holds. With this rule, 318 materials
of 105 meshes moved from a snow map to another map, and 47 of these meshes bind different
textures there. No material was lost, and what still comes from a snow map exists nowhere else.

The resolved key is constructed from the mesh asset `Name`, `/`, and the
surface shader partition path:

```text
mesh asset Name + "/" + surface Shader partition
```

This form is verified across the `MP_001` static mesh set, not just inferred
from a texture filename. See
[`shaderdb.py`](../bc2_frostbite_importer/core/shaderdb.py).

## Direct prop material resolution

**Implemented for PC `RigidMeshSet` and `TreeMeshSet` resources with an
indexed same-name DBX descriptor.** Direct prop import now uses the same
data-driven chain as complete-map and vehicle materials:

1. resolve `<mesh-set partition>.dbx` deterministically;
2. follow its `MeshShaderSetAsset` and `SurfaceShader` references;
3. construct the complete requested material key and shader partition;
4. query the persistent shader-key catalog and provenance-ranked databases;
5. parse only the requested variants and retain binding, route, and database
   provenance on the Blender material.

There is no Barrack, building, furniture, weapon, or vegetation material table
and no asset-name dispatch. The persistent `shader_databases` and
`shader_material_keys` catalog tables are the reusable reference index.
Reindexing their owning archives invalidates stale rows through foreign keys.
Per-import Blender material/image caches then reuse already resolved shader
keys and source texture paths.

A survey of one PC retail catalog produced this evidence. All 623 non-voice
archives were indexed; `streaming_vo_ru-00.fbrb` and `vo-00.fbrb` were the
only unindexed archives:

| Resource type | Unique mesh sets | Same-name descriptors resolved | Resolved source surfaces | Exact catalog keys | Unique full-partition matches | No catalog match |
|---|---:|---:|---:|---:|---:|---:|
| `RigidMeshSet` | 1,295 | 1,175 | 2,449 | 2,223 | 117 | 109 |
| `TreeMeshSet` | 57 | 57 | 204 | 199 | 4 | 1 |

All 1,232 available descriptors parsed and resolved without an exception.
Five rigid descriptors exposed no surface table and retained explicit resolver
diagnostics. The 110 unmatched rigid/tree surfaces remain diagnostic
materials; the importer does not invent a fuzzy material-key alias for them.

The 120 rigid mesh sets without a same-name descriptor are undergrowth
resources in the tested catalog. Direct import preserves their previous
geometry and neutral subset materials and reports that no owning descriptor
was found. It does not reverse-search an arbitrary map or terrain owner.
Direct `MeshData` has the same ownership ambiguity and remains a geometry
operation. BF1943 STFS mesh sets with deterministic descriptor surfaces can
use their indexed version-117 database; Xbox BC2 and PS3 rigid/tree mesh sets
remain geometry-only.

The save/reopen integration set spans cutscene props, layered Barrack objects,
building pieces, a weapon pickup, textureless geometry, and vegetation:

| PC retail sample | Assigned subset materials | File-backed images | Selected shader database |
|---|---:|---:|---|
| `BarrackInterior_Mesh.res` | 6 of 6 | 8 | `SP_02` |
| Barrack `Objects_Mesh.res` | 4 of 4 | 3 | `SP_02` |
| Barrack `Tables_Mesh.res` | 3 of 3 | 2 | `SP_02` |
| `MedKit_Mesh.res` | 1 of 1 | 2 | `MP_001` |
| `Barn_Door_Mesh.res` | 2 of 2 | 9 | `MP_003` |
| `BarbWire_Mesh.res` | 1 of 1 | 0 | `SP_02` |
| `Acacia_01_Mesh.res` (`TreeMeshSet`) | 3 of 3 | 6 | `SP_006` |

BarrackInterior resolves `Floor`, `Glass`, `Roof`, `WoodPlanks_NoSoot`,
`Metal_NoSoot`, and `TnTShader12`. All materials of these samples get their color from
their shader and produce no diagnostics. The catalog evidence is reproducible with
[`prop_material_catalog_audit.py`](../tests/prop_material_catalog_audit.py);
the Blender save/reopen evidence uses
[`blender_prop_material_integration.py`](../tests/blender_prop_material_integration.py).

## How materials are stored

Color textures are loaded with **Channel Packed** alpha, so a gloss or mask
channel does not darken the color. The importer keeps one native DDS image per asset
path.

One Blender material is made per shader key and vertex declaration. It stores its
shader key, selected variant and database source, surface reference, binding
indices, reflected parameter names, source paths, roles, traced UV routes, color model,
and normal model as custom properties.

The node tree holds the nodes of the decoded shader. Textures that the shader binds but
does not use for color, opacity, or normal, such as reflections, stay in the material as
unconnected image nodes with the custom properties `bc2_binding_index` and
`bc2_asset_path`. Their UV map is the traced one, or `UVMap` with
`bc2_uv_route_source` set to `fallback`.

### Fallback materials

A program that [cannot be followed](#what-cannot-be-followed) leaves the material to
**heuristic** rules:

- **Color** is one texture, chosen by its role: the first color texture, else the first
  detail texture, else the only decal texture if it is no atlas. Layers are not mixed.
- **Normal** is the first texture with the normal role. DXT5 holds X in alpha and Y in
  green, others in red and green.
- **UV map** is the traced one, else `UVMap`.

Roles come from two sources:

- source texture families such as `Nm_`, prefix/suffix `Dt`, `Msk_`,
  suffix `Oc`, `OcRGB`, `Occ_RGB`, `Occlusion`, `RGB_`, `_CM`, roughness, specular,
  symbol/decal, environment-map, and other common color suffixes;
- reflected pixel-shader parameter names from the exact material
  permutations. Bindings at or above 256 are the engine's own, such as reflections.

An unsuffixed texture paired by path with an `_Nm` resource is treated as its
color partner. A remaining `texture_Texture` binding can be primary color only
after normal, mask, noise, occlusion, and detail families have been excluded.

## PC US_01 skinned-character materials

### Descriptor and database selection

`Characters/US/US_Models/US_01_Body_Mesh.dbx` contains two
`MeshShaderSetAsset` references. The first is the default appearance; the
second contains kit-upgrade overrides. A direct component import uses the
first set.

The high-level `Objects/Soldiers/US/Assault.dbx` entity supplies a `Meshes3p`
array linking `US_01_Body_Mesh`, `US_01_Head_Mesh`, and
`US_01_Headgear_Mesh`. Each entry can carry its own `MeshShaderSet` override
and `RandomGroup`. Assembly import resolves those overrides, retains random
groups as collection metadata, and binds all three LOD0 modules to the shared
147-bone `ske01` armature.

The shared `mp_common` archive contains the mesh, descriptor, skeleton, and
textures, but no DX11 shader database. Retail level shader databases duplicate
the shared character permutations. The importer deterministically indexes:

```text
Dist/win32/levels/mp_001/level-00.fbrb
Levels/mp_001/shaders/Dx11_Single.res
```

on demand for PC character materials. All 13 visible `US_01_Body` LOD0
surfaces resolve by exact database key. The full Assault assembly adds three
head and seven headgear subsets, including the face, eye, eyelash, teeth, and
headgear families absent from the body LOD. All 23 visible component materials
resolve in the retail integration scene.

### Verified visible binding families

Representative exact bindings are:

| Surface family | Source roles observed |
|---|---|
| `ArmStandard`, `LegStandard` | primary normal, repeated cloth-detail normal, dirt color, base texture, camouflage, repeated cloth detail, dirt mask, baked occlusion |
| `Gloves` | primary and cloth-detail normals, dirt color/mask, glove base, cloth detail, leather auxiliary, specular, baked occlusion |
| `MOLLE`, `Kits`, `Pouches` | primary and cloth-detail normals, base, repeated cloth detail, dirt color/mask, baked occlusion; MOLLE also binds a material mask |
| `Boots`, `Buckles`, `Straps`, pads, holster, grenades | primary normal where present, base color, dirt color/mask, baked occlusion, with source specular on selected families |
| Beretta attachment | dummy/base color, dirt color, and dirt mask; the inspected binding has no primary normal |

### Verified character UV declaration

The relevant skinned vertex layouts declare four texture-coordinate sources:

| Vertex input | Mesh byte offset | Blender layer |
|---|---:|---|
| `v6.xy` | 40 | `UVMap` |
| `v6.zw` | 44 | `UV1` |
| `v7.xy` | 48 | `UV2` |
| `v7.zw` | 52 | `UV3` |

**Verified** from the traced texture routes of all `US_01` stride-64 materials
in the `MP_001` database:

| Texture role | Byte | Layer |
|---|---:|---|
| Base color, primary normal, specular, dirt color (15x) | 40 | `UVMap` |
| Dirt mask, camouflage | 44 | `UV1` |
| Cloth color and normal on `LegStandard`, MOLLE, pouches | 44 | `UV1` |
| Cloth color and normal on the other parts | 40 | `UVMap` |
| Baked occlusion | 48 | `UV2` |

The offsets are those of a mesh with its normal at byte 24. They move with the
[tangent frame](formats/meshes.md#pc-texture-coordinates), so other characters
can use bytes 32 to 44 for the same layers. The eyeball and some face materials read
occlusion from the first field.

Earlier versions treated byte 16 as the second coordinate. It is one 8-byte
field of unknown meaning that no traced route reads. On `LegStandard`, MOLLE,
and pouches its first two values are equal on every vertex, which produced
zigzag bands where detail and camouflage were routed through it.

Declared coordinates are decoded even when a channel is constant, as on the
head's eyelash subset.

### Normals, cloth, and dirt

**Verified (PC retail)** in the character shaders of the `MP_001` database, and read from
each shader by the importer:

- A normal map holds Y in green. X is in red for all 239 uses of a DXT1 texture and in
  alpha for all 116 uses of a DXT5 one. Z is `sqrt(max(1 - x*x - y*y, 0))`.
- A second cloth normal is repeated by surface: 7x for `ArmStandard`, 8x for
  `LegStandard`, 10x for gloves, 5x for MOLLE and pouches, 15x for kits. Its X and Y are
  added to those of the first before Z is computed.
- Dirt color is sampled at 15x UV and multiplied by 2.5, and a separate dirt map
  selects where it lies.
- Baked occlusion is sampled through the third UV channel and multiplies the
  final color.
- Camouflage repeats `(2, 3)` on `ArmStandard` and `(2, 4)` on `LegStandard`.

**Heuristic:** roughness and specular strength of characters are chosen by the name of
the surface, for example skin or metal.

### Validation result

The retail integration scene resolves 23/23 visible materials across body,
head, and headgear and loads 56 unique file-backed DDS images. The 13 body
subsets retain all four UV layers and connected Base Color graphs. Every
surface with a source primary normal has a connected normal graph. All
three modules share one armature; materials, images, UV layers, modifiers,
component metadata, `StandIdle`, and `RunForward` persist after save/reopen.

## Standalone composite-vehicle materials

A standalone vehicle entity has no selected level from which to infer a DX11
database, while shared archives can contain its mesh, shader descriptors, and
textures but not the matching compiled level material record. The importer
uses the provenance-ranked lookup above, adds the selected database archive to
texture lookup precedence, and retains the exact database source. This is
shared behavior for direct mesh sets and modular vehicle assemblies, not a
vehicle-name or fixed-level table.

Earlier versions had separate hand-made graphs for the AH60, MI28, Corsair, and
minigun and a general one for vehicle glass. They are removed. The general decoder gives
the same textures, UV fields, and repeats, which the tests check:

| Surface | Texture and repeat | UV field |
|---|---|---|
| AH60 `Main` | `Ah60Blackhawk_C`, and `Msk_Generic` 15x | byte 28 |
| | `Symbols_Us` | byte 32 |
| | `DirtMaskRGB` | byte 40 |
| | `Ah60Blackhawk_D` | byte 24 |
| Minigun `Main` | `Symbols_Us` | byte 28 |
| | `MiniGun_C`, and `Msk_Generic` 13x | byte 24 |
| MI28 `Main`, `MainMetal` | `Mi28Havoc_N`, `Mi28Havoc_D` | byte 24 |
| | `Mi28Havoc_C`, and `Msk_Generic` 10x or 20x | byte 28 |
| | `Symbols_Rus` | byte 36 |
| | `DirtMaskRGB` | byte 40 |
| Corsair `main` | `corsair_cm`, `corsair_nm`, and `Nm_General_002` 128x64 | byte 24 |
| | `VehicleDecals` | byte 28 |
| UAV `UAV_Main` | `UAV_D`, and `Dt_Dirt_002` 8x | byte 28 |

Some surfaces look odd and are right. The MI28 cockpit is plain black in its shader, and
the blurred rotor of the Zero Fighter writes zero opacity, so it cannot be seen.

### PC retail vehicle material audit

**Verified sample scope:** one indexed PC retail catalog, all 62 unique vehicle
LOD0 MeshData resources, and all 35 indexed `Dx11_Single.res` databases. This
is a structural declaration/material audit, not 62 saved and visually compared
Blender scenes.

| Measurement | Result |
|---|---:|
| Vehicle LOD0 resources | 62 |
| Mesh types | 21 type-0, 9 type-1, 32 type-2 |
| Subsets/surfaces inspected | 240 |
| Colors read from the shader | all with a shader |
| Implementation failures | 0 |
| Explicit source-limit records | 18 |

Fifteen referenced keys or complete shader partitions were absent from every indexed
database, while other source descriptors omitted a local shader set or shader
reference. The audit retains these as source limitations instead of substituting an
unrelated same-name material.

The reproducible catalog report is generated by
[`blender_vehicle_catalog_audit.py`](../tests/blender_vehicle_catalog_audit.py).
Representative saved-scene checks use
[`blender_vehicle_integration.py`](../tests/blender_vehicle_integration.py),
[`blender_mi28_integration.py`](../tests/blender_mi28_integration.py), and
[`blender_vehicle_family_integration.py`](../tests/blender_vehicle_family_integration.py).

### PC retail all-map material audit

**Verified sample scope:** one PC retail disc, all 33 folders containing both
`level-00.fbrb` and `terrain-00.fbrb`, plus the applicable `sp_common` and
`mp_common` archives. This is a parser/material-resolution audit, not 33 saved
and visually compared Blender scenes. Save/reopen integration covers
`MP_001`, `MP_005`, `MP_007`, and `SP_04`.

| Measurement | Result |
|---|---:|
| Maps completed | 33 of 33 |
| Serialized placements | 192,022 |
| Mesh/material variants | 6,509 |
| Unique MeshData paths | 1,194 |
| Assigned visible subsets | 14,555 |
| Texture bindings | 61,362 |
| Missing indexed textures | 0 |
| Terrain heightfields | 321 |
| Water meshes | 33 |

All assigned subsets matched a descriptor surface by longest suffix and
resolved an **exact** material key. No `cheap_` alias or complete-partition
fallback was required. Two unused `ness` surfaces in the shared MP_005
industry-skyline descriptor have no shader reference and are reported for both
`MP_005` and `MP_005SR`; they do not correspond to an assigned visible subset.

Where the color of these subsets comes from:

| Source of the color | Subsets |
|---|---:|
| Decoded shader that is lit | 14,194 |
| Decoded shader that is not lit | 356 |
| Shader reads an unknown constant: `TimberBark1`, `TimberInside` | 4 |
| No program draws a color: `TVFilter_shader_01` | 1 |

The older tracing of single texture coordinates is used only for
[fallback materials](#fallback-materials) and the custom properties. It gives 28,478
bindings an exact scale and offset, 25,853 only the UV field, and 7,031 nothing. No
route names a UV field that the mesh lacks.

The reproducible report is generated by
[`blender_map_material_catalog_audit.py`](../tests/blender_map_material_catalog_audit.py).

## Sparse shader-set overrides

`MeshShaderSet` overrides are not always complete surface tables. The tested
`IND_SmallFactory` placement override contains only three cheap-metal LOD
surfaces, while the mesh's default set contains the building's other surface
families. The resolver merges an override over the default by normalized
surface name instead of replacing the entire set.

This preserves the intended cheap-metal substitutions while resolving all
eleven visible SmallFactory LOD0 subsets. It also eliminates the magenta
diagnostic materials previously created for the omitted Glass, Template, Wall,
Wood, Concrete, Ground, grate, diamond plate, and corrugated-metal surfaces.

## Terrain layer and decal shaders

**Implemented for PC and BF1943.** Each terrain cell names a shader for its combination of
layers, and each decal section names its own. The parser is
[`shadergraph.py`](../bc2_frostbite_importer/core/shadergraph.py); node creation
is in [`expression_nodes.py`](../bc2_frostbite_importer/expression_nodes.py).
The file layout is in
[VisualTerrain](formats/terrain-and-dbx.md#visualterrain).

The blend rules exist only in the compiled programs, DXBC on PC and
[Xenos](#xbox-360-programs) on BF1943. The importer runs the vertex and pixel
program symbolically. Light colors become white or black, shadows become fully
lit, [reflections and highlights](#reflections-and-highlights) are removed, and
what remains is the unlit color and opacity as exact arithmetic on
textures, masks, and positions. That arithmetic is rebuilt as Blender nodes.
An instruction, constant, or input outside the known set fails explicitly, and
the terrain keeps its material-map color.

Facts read from the programs, **verified** on PC retail and BF1943:

- Terrain vertex input 0 is an `int16[2]` grid coordinate. Inputs 1 and 2 hold
  four mask UV pairs. The slot is `(semantic - 1) * 2 + component // 2`, and the
  pixel shader reads only slots below the masked layer count.
- Vertex `constants[0]` and `constants[1]` hold world scale and offset;
  `constants[2]` maps world to heightfield coordinates.
- The pixel constants have names in the shader database, and their order
  differs from shader to shader. The importer finds them by name:
  `heightmapScaleAndOffsetXZ` (the mapping to the heightfield),
  `heightmapWorldScaleY` (stored default 500), and
  `heightmapPixelSizeAndAspect`. Names that start with `dynamicMask` belong to
  the masks filled at run time.
- The slope comes from the height differences to neighboring samples. With the
  value 1 for sample spacing, height scale, and aspect, every program that reads
  a slope computes the exact upward component of the ground normal: 0.707 on a
  45-degree slope. This was measured on all BF1943 combinations and on 75 of `MP_001`,
  `MP_005`, and `SP_01`.
- Decal pixel output is multiplied by its opacity, which is divided out again.

What differs from the game:

| Term | Blender result |
|---|---|
| Crater and track masks filled at run time | none |
| Terrain normal maps | not used; only the unlit color is recovered |
| Distance fades | distance to the Blender camera |
| Decal blend modes | as for [objects](#pc-render-state-and-coverage) |
| Decals that write depth only or have zero opacity | not created |
| A texture register with no bound texture | 0.5 |

On PC, all 1,182 combinations in the 23 distinct terrain files of the 33 maps
decode. Two `MP_004` combinations read the unbound
`texture_ColorDetail2`. On BF1943, all 144 combinations of the five maps decode in
all 284 lit programs, and so does every decal program. Shader variants of one
key almost always agree on the color; the importer uses the lit one. One
combination, `Wake_Grey` for the deep sea floor, has no lit program. It is black,
and its other programs write plain white because they only draw depth.

This is a preview of unlit color, **not** an
exporter-safe terrain material. The compiled arithmetic is simplified on
import and cannot be turned back into the original shader.

The same method rebuilds the sky of both platforms from its own shader; see
[Weather, sun, and sky](formats/weather.md#sky).

## Object shaders

**Implemented for PC and BF1943.** Many object textures hold packed masks that the pixel
shader blends into a color. The importer runs the vertex and pixel program of a surface
symbolically, as for [terrain](#terrain-layer-and-decal-shaders), and rebuilds color,
opacity, and normal map as Blender nodes. The code is `object_surface` in
[`shadergraph.py`](../bc2_frostbite_importer/core/shadergraph.py); Xbox programs are read
by [`xenos.py`](../bc2_frostbite_importer/core/xenos.py) into the same form.

`bc2_color_model` is `decoded pixel shader`, or `decoded unlit pixel shader` for a surface
that light does not change.

### Program and constants

- A program counts as lit when its vertex or pixel shader reads
  `outdoorLightTopColor`. Among lit programs that fit
  [the vertex layout of the mesh](formats/meshes.md#choosing-the-vertex-layout), the
  importer takes the fewest vertex streams, then the most textures, then the shortest
  pixel program. This choice is **heuristic**. Among four PC maps, 54 material and stride
  groups had differently written programs, and all gave the same color.
- Without a lit program, the first one whose color depends on a texture, on the view, or
  on a vertex value is used. Otherwise it is one with a constant color: a lamp, or a
  surface that is black in the game. The other programs write plain white, because they
  only draw depth or shadow.
- Material constants keep the values stored with the material. The game overwrites some
  by name, and these are treated separately: `sunDir` is a light direction, `fadeFactor`
  is 1, and `cellScaleAndOffset`, `dynamicMask*`, `g_*`, and `heightmap*` are unknown.

**Verified** on all 33 PC level databases and the seven BF1943 databases: parameter groups
have the same layout on both platforms, little-endian on PC and big-endian on Xbox. Offsets
are relative to the group:

| Offset | Content |
|---:|---|
| `0x00` | `uint32` size of the group, followed by a 20-byte header |
| `0x18` | `uint8`: number of registers, first register, 0, number of textures, named constants, system textures |
| `0x1E` | `uint8` number of samplers |
| `0x20` | the arrays in this order, then up to 12 bytes of padding |

| Array | Record | Fields |
|---|---:|---|
| Textures | 140 bytes | `uint32` index (little-endian on Xbox too), 136-byte path |
| Named constants | 56 bytes | 32-byte name, `uint32` hash, `uint8` register at `0x24`, `uint8` component count at `0x25`, four `float32` defaults at `0x28` |
| System textures | 40 bytes | **unknown** |
| Samplers, PC | 60 bytes | `uint32` register, a `D3D11_SAMPLER_DESC`, `uint32` 0 |
| Samplers, Xbox | 8 bytes | register, three filter bytes, addressing of U, V, W, 0 |

Addressing is 1 wrap, 2 mirror, 3 clamp, 4 border on PC and 0 wrap, 1 mirror, 2 clamp on
Xbox. Image nodes follow it. Blender has one setting for both axes, so clamping on one
axis is done with nodes.

### Color

- Lighting is neutral, and [reflections and highlights](#reflections-and-highlights)
  are left out.
- The surface is viewed straight on, at distance zero, so view-dependent tints and
  distance fades are not reproduced.
- World position is kept, for example for grime masks spread across the map. A shader
  that uses the surface normal for color, such as snow on faces that point up, gets
  Blender's normal without the normal map.
- Transparent shaders multiply the color by opacity, which is divided out again.
- Textures use the sRGB flag stored in the game file, on both platforms.
- A surface that light does not change becomes an emission shader.
- Many BF1943 shaders end with a factor of 0.5. It belongs to the material and is kept.
  The levels have bright suns (`KeyColorIntensity` 6 to 7), and their maps
  [bring that light](formats/weather.md#light). Objects that are imported alone **look darker
  in Blender than in the game** until the lights are as strong.

### Opacity

The opacity of the pixel shader is used for alpha test and blending; see
[render state](#pc-render-state-and-coverage). Glass depends on the view angle there, and
that is kept. The nodes work out the view direction from the camera distance and the world
position, so it also holds for objects that are moved or placed by a map.

A constant opacity below the cutoff means that the game never draws the surface. **Verified
(PC retail):** this holds for the backs of concrete road signs, for occluders such as
`TnTShader1`, and for invisible walls. They are imported fully transparent, and
`bc2_alpha_mode` is `source alpha test hides the surface`.

### Normal maps

**Implemented for PC and BF1943.** The importer looks for the term with the sun direction
in the program. What the sun direction is multiplied with is the normal, in terms of the
normal maps and the tangent frame of the mesh. This gives the channels, repeats, strength,
and mixing of several maps without looking at texture names.

- Around the frame, the shader's tangent points against rising U and its binormal against
  rising V; see [Tangent frame](formats/meshes.md#tangent-frame).
- Some shaders bind a normal map and do not bend the light with it; it only decides where
  snow or dirt lies. That is so for 30 PC and 8 BF1943 materials. They get no normal map.
- MedKit and AmmoBox are an example of a special mix: they repeat `Nm_General_001` 8x and
  add it to the vertex normal with weight 0.4. Other shaders use the same texture with
  weight 1 or 0.827.

`bc2_normal_model` is `decoded pixel shader` or
`decoded pixel shader; no normal map`.

### PC vertex values

**Verified (PC retail):** two field codes without a usage hold four plain
numbers per vertex: code `4` is four `float32` and code `8` is four `float16`,
both little-endian. What they mean depends on the shader. Most Vietnam map
objects have code `8` at byte 8 and use it to blend texture layers or to tint
the surface.

**Implemented:** the importer keeps the fields that a decoded shader reads as
mesh color attributes named `BC2 Vertex Value <byte offset>`. The material lists
them as `[offset, code]` pairs in `bc2_vertex_values`. Values are stored as
32-bit floats without conversion, and values that are not finite become 0. Other
fields are not imported, and only fields in vertex stream 0 are read.

### Reflections and highlights

The decoded color of objects, terrain, and decals leaves out two kinds of light
that shaders mix into it:

- **Reflections.** A cube map reads as black. PC shaders declare it with resource
  dimension 9 or 10, Xbox fetches with dimension 3. If nothing else is left of the color,
  the surface is a mirror: it becomes metallic, with the tint of its reflection.
- **Highlights.** Anything that depends on `outdoorLightDir` is removed: sums
  keep their other terms, and products with it become 0. A shader that uses the
  sun direction to choose between two different colors is rejected. If nothing else is
  left, the surface is black, as with scope tubes and lenses.

Over eight PC levels, no object, terrain, or decal color became darker by
removing highlights, which confirms that they are only ever added. How strong and sharp
they are is **not** read from the shader. Blender's own highlight takes their place. The
[last part of this section](#strength-and-sharpness) says what the shaders contain.

A surface without any highlight or reflection is matte: its
**Specular IOR Level** becomes 0. Otherwise Blender's default sheen turns leaves that are seen from the side into pale
mirrors. The importer looks at the arithmetic, not at names. Diffuse light only multiplies
and adds the sun direction. A highlight also divides by the length of the sum of sun and
view direction, or raises their angle to a power. A program that does either, or reads a
cube map, is glossy.

Lit materials of two level databases, without terrain:

| Database | Glossy | Matte | Examples of matte |
|---|---:|---:|---|
| `WAKE_ISLAND_S` | 245 | 195 | leaves, bark, wood, plaster, concrete, stone |
| `MP_001` | 1,323 | 221 | leaves, bark, wood, trash |

Terrain agrees with this. Of the 1,182 PC combinations, only the 8 with the layer
`MudPuddles` in `SP_003_B` are glossy, and none on BF1943. Glossy decals are oil and water
puddles on BF1943 and the highway of `SP_009` on PC.

#### Strength and sharpness

**Verified** in the lit object programs of `WAKE_ISLAND_S` and `MP_001`, and **not used** by
the importer: each program that has a highlight has exactly one, a power of the angle between
the normal and the half vector.

```text
highlight = (n + 4) / 8 * cos(half angle)^n * cos(sun angle)
color     = paint + strength * (highlight - paint)
```

| Database | Programs with a highlight | Exponent `n` is a number | `n` comes from a texture | Factor `(n + 4) / 8` found |
|---|---:|---:|---:|---:|
| `WAKE_ISLAND_S` | 195 | 160 | 35 | 195 |
| `MP_001` | 1,292 | 768 | 524 | 559 |

The factor keeps the energy of a highlight the same at every sharpness, so the numbers fit the
Principled BSDF: the roughness is `(2 / (n + 2))^(1/4)`, and the reflectance is about
`strength`. Seen straight on, EEVEE and Cycles then give the brightness of the formula to within
8 percent. At 60 degrees Blender was 3 to 17 times brighter in five test cases, more so for
sharp highlights. Its reflectance rises much faster at flat angles than in the tank shaders,
where it at most doubles.

The hulls of the BF1943 tanks use `n` = 119.4 and a strength of 0.025 times a grime mask, and
their tracks 82.1 and a third of the blue channel. Blender's defaults correspond to `n` = 13
and 0.04.

The importer keeps the defaults because highlights are only half of the gloss. The reflection
of the sky is a separate term, and on the tank hulls it is the stronger one. It changes the
paint before any light falls on it:

```text
paint = 1 - (1 - paint) * (1 - 3 * sky * green * (0.6 + 0.4 * mask))
```

Blender's default sheen stands in for this today. The exact highlight alone would take it
away. Both need to change together, which means drawing the game's sky cube map in the color
of the material.

### Xbox 360 programs

**Verified (BF1943):** the five level databases have 1,416 distinct programs. All are read
without an error. They are big-endian. In addition to the
[container fields](#bf1943-render-state-and-coverage), these are used:

| Offset | Type | Meaning |
|---:|---|---|
| `0x00` | `uint32` | magic, `0x102A1100` for a pixel and `0x102A1101` for a vertex program |
| `0x10`, `0x14` | `uint32` | offsets of the constant names and of the literal values |
| shader header + `0x08` | `uint32` | control word; bit `0x40000` means that the pixel position is passed in a register |
| shader header + `0x0C` | `uint32` | bits 8 to 15: the number of that register |
| shader header + `0x14` | `uint32` | bits 5 to 9: number of interpolators |

- The sign of X in the position register is negative on back faces.
- Some programs write the constant 0 as `0 < -abs(x)` with any register for x. It counts as
  0 on both platforms, although no PC object program was seen to use it.
- Terrain samplers are named without the prefix `texture_`, for example
  `sampler_heightmap` and `sampler_maskTileMap`.
- Vertex data comes from fetch instructions. The importer replaces their addresses by the
  fields of the vertex layout.
- Bone weights are raw bytes that the shader divides by 255.
- In operations with one constant and one register, the absolute and negate bits apply to
  both.
- Predicates, `kill`, and forward jumps are followed. Loops and calls are rejected; none
  occurs.

### What cannot be followed

A shader is rejected when it reads an unknown constant or vertex field, or uses an
operation that is not supported. A mesh may also lack a UV field that the shader needs. The
material then uses the [fallback rules](#fallback-materials), and the diagnostics list
`object_shader_unsupported`. Known cases:

- 33 PC brick materials (`MaterialMasking/*`) use an integer addition (opcode 30). No mesh
  placed on the 33 maps uses them. The BF1943 brick materials read an unknown vertex value.
- Billboards that mix normals of several directions, 17 on PC and 6 on BF1943, and about
  ten decals and bricks use the heuristic normal map.

Counts are in
[Validation and unknowns](validation-and-unknowns.md#object-shader-colors).

This is a preview of unlit color, **not** an exporter-safe material.

## Material-map terrain fallback

Terrain without a readable `VisualTerrain` or shader uses the older approximation
described here. No PC retail or BF1943 map needs it.

The decoded 4096 x 4096 `MP_001` physical-material index map names
`defaultmaterial`, Grass, Dirt, Tarmac, Gravel, Stone, and SeaBed. Blender
stores the indices in a native file-backed L8 DDS with nearest sampling and
selects source textures recovered from the level shader database.

The 33-map PC retail audit expands the observed vocabulary to 16 class names:
default, grass, dirt, tarmac, gravel, stone, seabed, forest, sand, rock, snow,
water, concrete, mud, jungle, and field. Selection uses ordered semantic
filename families within the terrain shader partition. It rejects bindings
classified as normal, mask, noise, occlusion, roughness, specular, decal, or
environment data. Unknown class names no longer inherit the default-ground
patterns.

Mode variants frequently reuse a base terrain partition. The importer derives
the shader prefix from the resolved material-map parent folder, so
`MP_001SR` uses `terrains/mp_001/mp_001/`, `MP_004SDM` uses
`terrains/mp_004/mp_004/`, and equivalent CQ/GR/SDM/SR variants share their
authored family without a map-name table.

Across 223 named layers, 184 select an indexed source texture and every map
selects at least one. The 39 explicit fallbacks are 16 SeaBed, seven Dirt,
five Tarmac, four Sand, four Water, and three Concrete layers for which no
evidence-backed filename family is available in that map's candidates.

The result is marked `resolved terrain material map`, not an exact shader
reproduction. Class-to-texture matching and the 16 m detail repeat are
**heuristic**. The terrain DBX separately defines full, group, and spline
decals with material references, tiled source mask bounds, pixels-per-meter
values, and Road spline links. Runtime `VisualTerrain` records and a
2048 x 1024 BC4 (format code `3`) `MaskTileAtlas` compile those authoring records, but
this fallback does not use them. These terrain decals are also separate from the
mesh-material `Decal_Atlas_001` binding. None of this preview
selection is an exporter-safe terrain-material specification.

## Material interoperability boundary

Filename suffixes such as `_d`, `_s`, and `_n` are at most a last-resort
research hint. They do not identify a complete Frostbite material and cannot
replace:

- `MeshShaderSet` and DBX texture references;
- shader-database material keys and variants;
- DXBC reflection, constants, and coordinate routes;
- color-space state, channel swizzles, and packed normal formats;
- camouflage, dirt, occlusion, detail repeats, cutout thresholds, or layered
  arithmetic.

Converted PNG or DDS filenames are cache or interchange artifacts, not source
material provenance. Exact resource bindings and shader evidence remain
authoritative.

## Generalization work still needed

- strength and sharpness of highlights, and reflections of the surroundings;
- light with the strength of the game, so that BF1943 materials get their brightness;
- the integer operations and vertex values of the brick shaders;
- billboards that mix several normals;
- standalone material lookup for Xbox BC2 and PS3 sources. These platforms remain
  geometry-only, and PS3 material behavior is unvalidated.

Shader bytecode and extracted game resources should remain local research
inputs. Commit summaries and independently written format facts, not copied
bytecode or game payloads.
