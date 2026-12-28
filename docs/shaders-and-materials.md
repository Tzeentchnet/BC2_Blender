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
5.2/5.2.2 runs.

The terms **verified**, **implemented**, **heuristic**, and **unknown** follow
the [documentation confidence labels](README.md#confidence-labels). The full
validation inventory and current unsupported boundaries are in
[Validation and unknowns](validation-and-unknowns.md).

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
descriptor surfaces. It preserves every recovered binding and builds
source-driven Blender graphs. PC DX11 records additionally expose reflected
resource names, dimensions, variants, and bounded UV-route analysis. This is
not equivalent to recovering arbitrary shader arithmetic: the MedKit
`plastic` surface below remains the only path whose complete detail-normal
calculation has been reproduced exactly. Most PC object colors are decoded
separately; see [PC object shader colors](#pc-object-shader-colors). Xbox
compiled shader arithmetic is not interpreted.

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
   offsets `0x20` and `0x24` select vertex and pixel shaders; `0x28` and
   `0x2C` select parameter blocks. A second equal count introduces 92-byte
   Xbox program keys: entry, fragment, and layout references occupy the first
   48 bytes and 44 permutation bytes follow.
7. Vertex layouts: a big-endian count plus 89-byte records. Their 16-byte
   references are validated against program keys and mesh-part names. The
   partial reader retains the declared stride and verified code-6 UV elements
   with physical byte offsets; all unknown elements remain opaque. The
   internal declaration blob uses mixed/little-endian fields and is not
   presented as a complete Xbox vertex-semantic specification.
8. Three name maps (entry, fragment, and mesh part) contain a big-endian count
   followed by NUL-terminated names and 16-byte references. Entry groups then
   map each entry reference to a big-endian count and big-endian `uint16`
   program indices.

The parser checks every shader, program, parameter, table, layout, fragment,
entry, and group reference. Every program must belong to exactly one entry
group, and the entry named by its 92-byte key must agree. Synthetic fixtures
cover the mixed binding value, declaration tail, 92-byte key, unsafe count,
program-index, and key-count failures.

Program offset `0x2C` is the material parameter block in every inspected
program with textures; offset `0x28` added no texture in any of the 17,697
program records across the seven resources. Materials merge the texture records from all programs linked to their exact
entry. Xbox variants retain their program, shader, parameter-group, and
partial-layout links. Binding parameter names and dimensions are not
fabricated, and the Xenos bytecode is not passed to the PC DXBC analyzer.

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
within the keys of their exact mesh. Texture roles, Blender node arithmetic, UV channel,
and repeat scale remain clearly labeled preview heuristics when Xbox bytecode
does not supply verified semantics. Each BF1943 map records one
`unsupported_xbox_shader_bytecode` diagnostic for that narrower limitation;
the database and its texture bindings are no longer marked unsupported.

Blender 5.2.2 full-material save/reopen validation produced:

| Scene | Source materials | Source images | Explicit texture failures |
|---|---:|---:|---:|
| Coral Sea | 71 | 90 | 2 |
| Iwo Jima | 263 | 210 | 2 |

The two failures in each scene are a format-code-5 texture, whose 16-bit
channel layout remains unknown, and the RGBA16F sky cube map (code `13`), which
is only verified on PC. Other decoded
materials survive save/reopen with binding metadata and file-backed images.
These results establish source-backed material identity and texture
selection, not visual parity with the original Xbox renderer.

#### Coral Sea role-correction evidence

**Implemented and verified on the named BF1943 package.** A second Coral Sea
save/reopen run checked the reported carrier, shoreline-wake, jetty, and
skydome placements by their source enumeration rather than adding
placement-name exceptions. The shared role rules now interpret these observed
families as follows:

| Observed binding family | Blender preview role | Evidence |
|---|---|---|
| Jetty `_Df` | color | All three placement `3011` surfaces retain their source diffuse graph |
| `_Gm` | mask | The carrier's generic mask remains on its repeating byte-24 coordinate |
| `colorpick` | palette | Carrier palette color multiplies repeating metal/wood color through byte-32 `UV2` |
| `CombinedAOs` and infix `_AO_` | occlusion | Carrier AO uses byte-28 `UV1`; the compiled fetch swizzle selects a surface-specific packed channel, while `Jap_version_AO_01` preserves RGB color |
| `Test_seabed2` on the wake shader | color | The source seabed repeats through byte-28 `UV1` |
| Opaque grayscale `wake` | mask | Byte-24 `UVMap` supplies an inverted red-channel foam/opacity control; the material is renamed `BC2 Shoreline Wake` and uses dithered transparency |
| Shared `Textures/Sky/` | environment | Carrier sky binding `261` remains metadata rather than becoming hull color |
| Local `sky_*` outside `Textures/Sky/` | color | Placement `2546` selects `sky_CS`, the first source color, instead of the later water-noise binding |

The first role-only correction still routed every carrier binding through
byte 24 and treated `colorpick` as an unused mask. A second pass retained only
bytes 24 and 28 and reconstructed `CombinedAOs` with `max(R,G,B)`. User
review disproved that pass: it produced oversized atlas blocks and incorrect
carrier/turret shading.

The carrier mesh DBXs map their seven subset names exactly to `Jap_A` through
`Jap_G` or `US_A` through `US_G`. Their entity-level `Material` fields are
physics materials, and their `MeshShaderSet` overrides are null. The
per-surface shader DBXs are stripped from the reduced archives, so the
version-117 database is the detailed visual source.

The linked stride-36 Xbox layout retains UV pairs at bytes `24`, `28`, and
`32`. Xenos texture fetches distinguish the repeating base, palette, and AO
interpolators, and the pixel programs explicitly multiply repeating base
color by `colorpick`. The layout record does not by itself expose the linker's
packed secondary-interpolator order. Comparative renders against the
source-authored deck landmarks resolve byte 24 for repeating
`Hull_Metal_02`/`wood`, normals, `US_details_512`, and `_Gm`; byte 28 for AO;
and byte 32 for `colorpick`. This produces the continuous Japanese wood deck
with its rising-sun marking and the US deck lettering; the opposite secondary
assignment produces the reported broad palette bands. AO fetch swizzles
select:

| Carrier surfaces | `CombinedAOs` channel |
|---|---|
| `Jap_A`, `Jap_D` | blue |
| `Jap_E`, `Jap_F`, `Jap_G` | green |
| `US_A`, `US_B`, `US_C`, `US_D` | alpha |
| `US_E`, `US_F`, `US_G` | red |
| `Jap_B`, `Jap_C` using `Jap_version_AO_01` | RGB color-vector modulation |

This base/palette/AO path is **implemented from compiled-program, source
layout, and visible landmark evidence**. Blender still approximates the
surrounding Xenos lighting, reflection, shadow, and material arithmetic, so
the result is not a claim of complete source-renderer parity or exporter-safe
shader reconstruction.

The same follow-up covers both wake materials across all 40 placements.
The `wake` resource has no varying source alpha, so the earlier direct-alpha
graph was incorrect. The implemented preview derives a clamped opacity as
`(0.75 - wake.red) * 4`, uses that control to blend repeated seabed toward
white foam, and preserves the explicit format-code-5 conversion diagnostic
for `mudslide_01_RGBM`. These are **implemented preview heuristics**, not
decoded Xenos arithmetic; exact scrolling, flow, blend constants, and
exporter-safe semantics remain unknown.

### BF1943 direct character and vehicle materials

**Implemented and verified on the named BF1943 package.** Direct BF1943
mesh-set imports now use the same persistent shader-key catalog as map
imports. The source-kind gate is limited to `XBOX360_STFS`; Xbox BC2 XGD2 and
PS3 standalone material lookup remain disabled and unverified. Direct
`MeshData` still has no deterministic descriptor and remains geometry-only.

The Japanese infantry LOD0 descriptor resolves five source materials and 17
source images. `_AO` texture stems are classified as `OCCLUSION`, so
`Jap_Body_Color` and `Jap_Head_Color` provide Base Color while
`Jap_Body_AO` and `Jap_Head_AO` multiply that color instead of replacing it.
Bindings at or above 256 and paths under `Textures/Sky/` are retained as
`ENVIRONMENT`, not treated as color textures. Its body uses topology-selected
byte-32 `UVMap` plus byte-36 `UV1`; the former byte-16 choice had zero UV
triangle area.

The US Corsair direct import resolves 24 source parts, four materials, and
seven source images while default-state visibility hides damaged, alternate,
and blurred parts. Its verified preview routes are:

| Source binding | Preview role | Physical route |
|---|---|---|
| `corsair_nm` (`1`) | normal | byte-16 `UVMap` |
| `MetalPaint_t02_Nm` (`2`) | repeated normal | byte-16 `UVMap`, scale `(128, 64)` |
| `VehicleDecals` (`3`) | decal | byte-20 `UV1` |
| `corsair_cm` (`4`) | color | byte-16 `UVMap` |
| `Sky_Beach_Generic_RGBA16f` (`261`) | environment | metadata/native approximation |
| `Generic_t03_Gm` (`6`) | mask | byte-16 `UVMap` |

The compact stride-32 mesh exposes bytes 16 and 20 on every audited Corsair
LOD. The former byte-24 candidate was numerically bounded but had zero UV
triangle area and sampled a nearly uniform region of `corsair_cm`. The roles
and routes above are evidence-backed Blender preview behavior, not recovered
Xenos arithmetic or an exporter-safe declaration.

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

Block-5 layouts retain their reference, strides, field codes, physical byte
offsets, streams, and packed input components; see
[PC vertex-layout records](#pc-vertex-layout-records). An unknown field format,
an undeclared stream, or a field beyond its stride fails explicitly. Material
variants retain their block-table index, vertex shader, pixel shader,
parameter group, and linked layout.

The bounded pure-Python DXBC analyzer is **implemented**, but it is not a
general decompiler. It follows texture sample coordinates through direct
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
| `0x400` to `0x10000` | color blend mode 1 to 7 | recorded only |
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
from. The importer follows texture channels through the pixel shader to its
`discard` tests, or to the output alpha when there is no `discard`. Results are
stored as texture paths, because one material's variants bind the same texture
to different registers. The importer then:

- connects the channel when exactly one remains, or when exactly one of them
  is an alpha channel. It adds the source cutoff for alpha-tested surfaces;
- ignores noise textures, which only fade detail levels by distance. Bark is
  the usual case, and it stays opaque;
- enables backface culling unless the source is two-sided;
- keeps the material opaque and reports `shader_alpha_unresolved` when several
  channels are combined, as in most window glass, or when a blended surface
  takes its opacity from no texture.

`bc2_render_state` and `bc2_alpha_mode` record the result on each material.
Verified vehicle glass and wake graphs keep their own alpha.

**Heuristic:** names such as "leaf" or "barbwire" select color alpha only when
there is no usable state. That is always the case for Xbox databases, whose
flags are not decoded. Blender's dithered method also approximates additive
and other blend modes as ordinary transparency.

An earlier 33-map audit compared the source with the older name rule for all
14,374 subsets assigned at the time:

| Source state | Subsets | Name rule |
|---|---:|---|
| Opaque | 12,452 | wrongly cut 109 |
| Alpha test on a texture channel | 1,034 | missed 558 |
| Blended or decal | 535 | missed 532 |
| Alpha test for distance fade only | 353 | wrongly cut 6 |

Every disagreement falls into one of these groups:

- **Missed cutouts:** grilles, nets, wire, razor wire, reeds, flags, and
  background trees, whose names contain none of the keywords.
- **Missed blending:** glass, smoke, waterfalls, light cones, ground decals,
  and skyline images.
- **Wrongly cut:** solid parts whose path contains a keyword. These are fence
  posts under "barbwire", the `BarbWire1` shader, tarpaulins, a sign, boulder
  and trench grass ground shaders, and one bark.

All 1,034 alpha-tested subsets resolve to one channel. Of the 535 blended
subsets, 107 do and 428 stay opaque with a diagnostic.

### Material-database provenance and cache

Standalone material lookup no longer starts from `MP_001`, scans databases in
path order, or uses a hard-coded `MP_004` fallback. Candidate databases are
ranked by:

1. the selected mesh/archive level;
2. archives containing another indexed copy of the same virtual mesh path;
3. the persistent exact material-key index;
4. deterministic remaining `Dx11_Single.res` discovery.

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
`Metal_NoSoot`, and `TnTShader12`. Its `Wood_C`, `Door`, and `Wallpaper_C`
bindings have compiled shader routes to physical byte offsets that the
current mesh declaration did not expose. They use the existing semantic UV
fallback and retain `shader_uv_route_unavailable` diagnostics. Acacia retains
the physical source channels for five bindings with dynamic transforms, but
uses the existing transform fallback and records
`shader_uv_transform_unsupported`. These are preview-import limitations, not
exporter-safe shader specifications. The catalog evidence is reproducible with
[`prop_material_catalog_audit.py`](../tests/prop_material_catalog_audit.py);
the Blender save/reopen evidence uses
[`blender_prop_material_integration.py`](../tests/blender_prop_material_integration.py).

## MedKit material resolution

The mesh metadata document is:

```text
Objects/Weapons/Projectiles/MedKit/MedKit_Mesh.dbx
```

It names a `plastic` surface whose shader partition references:

```text
Objects/Weapons/Handheld/MedKit/Shaders/plastic
```

The level shader database used for validation is:

```text
Levels/mp_001/shaders/Dx11_Single.res
```

The observed database material key is:

```text
Objects/Weapons/Projectiles/MedKit/MedKit_Mesh/
Objects/Weapons/Handheld/MedKit/Shaders/plastic
```

This key is recovered automatically during whole-map and direct rigid-prop
import.

## Verified DX11 bindings

The full textured variants use these resources:

| Slot | Shader name | Frostbite asset | Meaning |
|---|---|---|---|
| `t2` | `texture_RepeatingNormalMap` | `Textures/_GENERAL/Nm_General_001` | repeating detail normal |
| `t3` | `texture_Texture` | `Objects/Weapons/Handheld/AmmoBox/Textures/AmmoBox_01` | color texture |

Observed textured variant indices:

- block records: `1714`, `1748`, `3328`, `11992`
- vertex shaders: `175`, `315`
- pixel shaders: `34`, `361`

Z-only/constant-output variants use pixel shader `639` and no textures.

The inspected pixel shaders are `ps_5_0` DXBC generated by Microsoft HLSL
Shader Compiler `9.27.952.3022`. Multiple lighting variants use the same detail
normal decode and blend.

## DXT5nm detail-normal decode

`Nm_General_001` is BC3/DXT5 storage, but RGB is not a conventional XYZ normal.
The shader:

1. Multiplies its normal-map UVs by 8.
2. Samples green and alpha.
3. Decodes X from alpha and Y from green.
4. Reconstructs positive Z.
5. Transforms the tangent-space result through the TBN basis.
6. Adds it to the base vertex normal with weight `0.4`.
7. Normalizes the final vector.

Equivalent equations:

```text
x = alpha * 2 - 1
y = green * 2 - 1
z = sqrt(max(1 - x*x - y*y, 0))

detail_world = TBN * (x, y, z)
final_normal = normalize(base_normal + 0.4 * detail_world)
```

The `0.4` is not equivalent to setting a generic normal-map node's strength to
`0.4`; it weights the transformed detail vector before addition and final
normalization.

The scale and weight belong to this shader, not to the texture. **Verified (PC
retail):** only the MedKit and AmmoBox `plastic` shaders combine
`Nm_General_001` this way. Other shaders repeat it 1, 2, 3, or 10 times and use
weight 1 or 0.827. The importer therefore selects this recipe by shader key,
and earlier versions wrongly applied it to every user of the texture.

## Measured effect

For the decoded PC texture:

| Measurement | Value |
|---|---:|
| mean reconstructed Z | `0.94615` |
| mean final deviation from base normal | `4.68 degrees` |
| 95th percentile final deviation | `9.51 degrees` |
| maximum final deviation | `17.44 degrees` |
| incorrect raw-RGB mean Z | `-0.0110` |

The near-zero raw-RGB Z explains why a conventional RGB normal-map node looked
far too strong even with an arbitrary reduced strength.

## PC and Xbox consistency

After PC decode and Xbox untile/block conversion:

- green correlation is `1.0`;
- alpha correlation is `0.99937`;
- correlation with inverted Xbox green is `-1.0`;
- best orientation is direct, with no horizontal or vertical image flip;
- mean decoded-normal difference is `0.081 degrees`.

The compiled shader uses green directly. No shader-side green inversion is
present. If an importer flips mesh UV V when moving from DirectX to Blender,
it should not also invent a normal green inversion for this material.

## Blender implementation model

The implemented graph for the MedKit and AmmoBox `plastic` shaders:

1. Feed unscaled UVs to the diffuse texture.
2. Scale normal UVs by `(8, 8)`.
3. mark the normal image as non-color data;
4. separate green and alpha;
5. decode signed X/Y and reconstruct Z;
6. re-encode the tangent vector only as needed for Blender's Normal Map node;
7. use Normal Map strength `1.0` for the tangent-to-world transform;
8. multiply the resulting detail vector by `0.4`;
9. add Geometry Normal and normalize;
10. connect the normalized result to Principled BSDF Normal.

The Normal Map node uses the UV layer that samples the normal texture. An
earlier version left it on the active layer, which gives the wrong light
direction whenever a mesh samples normals from another layer. On `MP_009CQ`,
that affected 146 of 170 normal maps. Only the MedKit and AmmoBox graph keeps the
active layer, because its shader scales those coordinates.

Color textures are loaded with **Channel Packed** alpha, so a gloss or mask
channel does not darken the color.

The importer caches one material per shader key plus decoded physical
declaration and one native DDS image per asset path. Each material stores its
shader key, selected variant/database source, surface reference, binding
indices, reflected parameter names, source paths, inferred roles, physical
routes/transforms, color model, and normal model as custom properties. In
**Materials and Textures** mode, all resolved bindings receive image nodes
even when their meaning remains unclassified.

Role resolution combines two independent evidence sources:

- source texture families such as `Nm_`, prefix/suffix `Dt`, `Msk_`,
  suffix `Oc`, `OcRGB`, `Occ_RGB`, `Occlusion`, `RGB_`, `_CM`, roughness, specular,
  symbol/decal, environment-map, and other common color suffixes;
- reflected pixel-shader parameter names from the exact material
  permutations.

An unsuffixed texture paired by path with an `_Nm` resource is treated as its
color partner. A remaining `texture_Texture` binding can be primary color only
after normal, mask, noise, occlusion, and detail families have been excluded.
Duplicate path/slot records from alternate render passes are retained as
metadata but do not create duplicate color layers.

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

Primary-color choice is not "the first color-looking texture." The importer
scores remaining candidates against the surface name and its paired primary
normal. This selects `Glove_01` rather than the auxiliary `leather_C`, and
selects resources such as `Boots_01_LOW`, `AssaultKit_01`, and
`Beretta_dummy` when their shader surface names differ.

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
can use bytes 32 to 44 for the same layers. Exceptions the importer does not
follow: the eyeball and some face materials read occlusion from the first
field.

Earlier versions treated byte 16 as the second coordinate. It is one 8-byte
field of unknown meaning that no traced route reads. On `LegStandard`, MOLLE,
and pouches its first two values are equal on every vertex, which produced
zigzag bands where detail and camouflage were routed through it.

Declared coordinates are decoded even when a channel is constant, as on the
head's eyelash subset.

Declaration semantics must keep coordinate and tangent-frame fields separate,
and each recognized UV channel should receive a DCC V conversion exactly once.
A standard material assembled only from `_d`, `_s`, and `_n` filenames cannot
reproduce BC2's layered shader graph.

### Normal packing and layer arithmetic

The inspected `ps_5_0` permutations store Y in green. X depends on the texture
format, and Z is reconstructed:

```text
x = red * 2 - 1        DXT1
x = alpha * 2 - 1      DXT5
y = green * 2 - 1
z = sqrt(max(1 - x*x - y*y, 0))
```

**Verified (PC retail):** in the character shaders of the `MP_001` database, all
239 uses of a DXT1 normal map read red/green and all 116 uses of a DXT5 one read
alpha/green. The importer follows the format for primary and detail normals of characters. Earlier
versions read red from DXT5 primary normals. BF1943 characters use 16 DXT1
normal maps and one DXT5 detail normal, whose alpha also holds X; that rule is
**heuristic** there, because Xbox shaders are not decoded.

Cloth-detail normals are usually DXT5. The shaders repeat
them by surface: 7x for `ArmStandard`, 8x for `LegStandard`, 10x for gloves,
5x for MOLLE and pouches, and 15x for kits. The importer decodes both packed
normals, transforms them through Blender normal-map nodes, adds the detail
deviation to the primary normal, and normalizes. This reproduces the verified
packing and repeated-detail relationship; it is labeled an approximation
because the game combines the tangent vectors before its complete lighting
calculation and some permutations weight detail with base alpha.

Representative color permutations also establish:

- dirt color is commonly sampled at 15x UV and multiplied by `2.5`;
- a separate source dirt map selects between dirt and the clean material;
- baked occlusion is sampled through the third UV channel and multiplies the
  final color;
- `ArmStandard` camouflage repeats `(2, 3)`;
- `LegStandard` camouflage repeats `(2, 4)`;
- cloth detail modulates the base/camouflage result.

The Blender graph preserves those source relationships. Frostbite uses
surface-specific dirt remaps, hard-coded tints, specular exponents, distance
terms, outdoor lighting, and alternate render permutations. Those parts are
represented conservatively with Principled roughness/specular settings and
are explicitly recorded as approximations in material custom properties.

### Validation result

The retail integration scene resolves 23/23 visible materials across body,
head, and headgear and loads 56 unique file-backed DDS images. The 13 body
subsets retain all four UV layers and connected Base Color graphs. Every
surface with a source primary normal has a connected packed-normal graph. All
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

The AH60's `MP_004` records exactly match its composite mesh/shader keys. The
validated import resolves 11 visible surface families, including Main, Wreck,
metal, cockpit/interior, glass, lights, minigun, and blurred rotors, and loads
15 file-backed images. The material graph uses the same reflected texture-role
pipeline as complete maps. This solves source bindings, not vehicle runtime
behavior; rotor animation, damage switching, lighting constants, and exact
blend arithmetic remain outside the current scope.

### Verified Corsair and UAV generic routes

These two reported failures are resolved by shared shader evidence rather
than family overrides:

- PC retail Corsair material keys resolve from the `SP_01` database. The
  `_CM` suffix is recognized as color, reflected cube dimension `9` is
  retained as `ENVIRONMENT`, and the standard stride-48 variant routes
  `corsair_nm`, `Nm_General_002`, and `corsair_cm` through byte 24. It routes
  `VehicleDecals` through byte 28. The repeated general normal uses immediate
  scale `(128, 64)`.
- PC retail UAV material keys occur in several level databases. Compatible
  variants route both `UAV_D` and `Dt_Dirt_002` through byte 28; the latter
  retains its immediate `(8, 8)` repeat. With the decoded
  `24/28/32/40` subset declaration, byte 28 becomes Blender `UV1`.

The route is stored as a physical source offset and mapped to
`UVMap`/`UV1`/... only after the target subset declaration is known. Material
cache keys include stride and physical offset order so the same shader key
cannot reuse a graph built for an incompatible declaration.

### Verified AH60 Main, glass, interior, and minigun graphs

The earlier generic role pipeline recovered the correct `MP_004` material
keys and textures but misinterpreted several families. AH60 Main routed every
binding through byte-24 `UVMap`, `Glass` had no color-producing binding, the
pale `Interior_D` atlas was connected without the shader's dark scale, and the
channel-packed `MiniGun_C` texture was incorrectly promoted to Base Color
because of its `_C` suffix.

Retail pixel-shader disassembly establishes the following behavior:

| Surface | Pixel shaders | Verified relationship |
|---|---|---|
| AH60 Main | `1229`, `1792` | Blends `Ah60Blackhawk_C` to `Symbols_Us` by symbol alpha, adds the blue dirt channel plus a constant bias, applies `Ah60Blackhawk_D` modulation, and samples `Msk_Generic` at 15x for its outdoor-light term |
| AH60 Glass | `978`, `1135`, `2110` | Opacity combines a view-angle Fresnel term with the red channel of `DirtMaskRGB`; the lit permutations multiply reflected light by the same opacity |
| AH60 Interior | `174`, `910` | `Interior_D` supplies color and the direct diffuse term uses a `0.2` scale |
| AH60 CockpitInterior | `1538`, `1589` | Uses the same `Interior_D` atlas with a darker `0.05` direct diffuse scale |
| Minigun Main | `23`, `1869` | `Symbols_Us` supplies RGB/alpha color, `Msk_Generic` adds a repeated low-amplitude surface term, and `MiniGun_C` green controls specular response rather than color |

AH60 Main vertex shaders `428`, `554`, `748`, and `1310` agree on:

```text
pixel v6.xy <- vertex v2.zw <- byte 28 (UV1)
pixel v6.zw <- vertex v3.xy <- byte 32 (UV2)
pixel v7.xy <- vertex v5.xy <- byte 40 (UV3)
pixel v7.zw <- vertex v2.xy <- byte 24 (UVMap)
```

The recovered pre-light relationship is:

```text
base = lerp(sample(Ah60Blackhawk_C, UV1).rgb,
            sample(Symbols_Us, UV2).rgb,
            sample(Symbols_Us, UV2).a)
base += sample(DirtMaskRGB, UV3).b * 0.1 + 0.045
base *= lerp(1.0, sample(Ah60Blackhawk_D, UVMap).rgb * 2.0, 0.482)
lighting mask = sample(Msk_Generic, UV1 * 15).rgb
```

The imported Blender graph reproduces the recoverable pre-light color. The
generic mask remains attached at its verified coordinate and scale, while its
outdoor-light interaction remains Blender-native. On the reported
`01_lod0_WreckPartTail_Main.001` piece, byte-24 has 280 degenerate UV
triangles out of 722; byte-28 has none. That is valid source data for
different shader inputs, not evidence that LOD1 was selected.

The recovered minigun pre-light color is:

```text
base = lerp(0.072, sample(Symbols_Us, UV1).rgb,
                    sample(Symbols_Us, UV1).a)
base += sample(Msk_Generic, UVMap * 13).rgb * 0.006
specular mask = sample(MiniGun_C, UVMap).g
```

Paired retail vertex shaders `1400` and `1583` both write
`o6.xyzw = v2.zwxy`. The packed stride-48 `TEXCOORD3` input places the
byte-24 half-float pair in `v2.xy` (`UVMap`) and the byte-28 pair in
`v2.zw` (`UV1`). Consequently pixel input `v6.xy`, used by `Symbols_Us`,
comes from `UV1`, while `v6.zw`, used by `Msk_Generic` and `MiniGun_C`,
comes from `UVMap`. This swizzle is why treating all three bindings as
secondary UVs produces incorrect minigun texturing.

The source specular exponent is `20`. Blender approximates that response with
Principled roughness `0.3` and feeds `MiniGun_C` green to Specular IOR Level.
The glass graph uses Principled transmission with Fresnel plus dirt-red
opacity. These graphs preserve the exact source texture roles, UV channels,
repeat factor, and immediate constants; Frostbite's outdoor-light buffers and
reflection environment remain Blender-native approximations.

### Verified MI28 Main, MainMetal, and glass graphs

The PC retail MI28 in `MP_005` uses the byte-32 part-selector declaration
documented in the mesh notes. Main vertex shaders `751` and `1049` forward the
packed byte-24/28 input to pixel `v8` and byte-36/40 input to pixel `v9`.
Pixel shader `3` samples:

| Binding | Texture | Coordinate |
|---:|---|---|
| `t1` | `Mi28Havoc_N` | byte-24 `UVMap` |
| `t2` | `Mi28Havoc_C` | byte-28 `UV1` |
| `t3` | `Symbols_Rus` | byte-36 `UV2` |
| `t4` | `DirtMaskRGB` | byte-40 `UV3` |
| `t5` | `Mi28Havoc_D` | byte-24 `UVMap` |
| `t6` | `Msk_Generic` | byte-28 `UV1` repeated 10x |

MainMetal pixel shaders `513` and `762` read the same UV channels with bindings
shifted to `t2` through `t7`, but have their own constants:

| Constant | Main `3`/`1454` | MainMetal `513`/`762` |
|---|---:|---:|
| `Msk_Generic` repeat | 10 | 20 |
| Dirt red factor | 0.3 | 0.3 |
| Dirt bias | 0.045 | 0.040 |
| `Mi28Havoc_D` modulation | 0.725 | 1.0 (full) |

These values are **verified on PC retail `MP_005`** in the disassembly of all
four pixel shaders. **Implemented from verified shader evidence**, the Blender
graph blends the base color to Russian symbols by symbol alpha, adds the dirt
term, then applies the `Mi28Havoc_D` modulation. The generic mask remains at
its verified coordinate and scale while its outdoor-light interaction remains
Blender-native. MainMetal's environment reflection (`t1`) is not
reconstructed.

MI28 Glass has no material texture binding. Pixel shader `1221` computes a
cubic view-angle opacity; lit permutations `1346` and `1655` multiply the
same opacity into reflected-light output. The Blender graph therefore uses
Principled transmission and Fresnel-driven alpha without inventing a color
texture. This is a recoverable appearance approximation: Frostbite's
distance-fade factor, reflection environment, and exact cubic response are not
reconstructed.

### Implemented semantic vehicle-glass fallback

Vehicle glass outside the exact AH60 and MI28 families no longer falls
through to an opaque generic material. The **implemented** fallback requires
vehicle identity plus a glass shader/path or a surface name identifying
glass, a window, a windshield, or a windscreen. This includes retail Cobra
`Windows`/`Interior_Windows` and Vodnik `Windows_Inside`; it is not applied to
nonvehicle materials.

Sky or environment textures, and vehicle-glass binding indices at or above
`256`, are retained with the `ENVIRONMENT` role instead of being promoted to
Base Color. The Blender graph uses a dark neutral tint, Principled
transmission `1.0`, roughness `0.12`, IOR `1.45`, and dithered
Fresnel-controlled opacity. When a source mask exists, its red channel is
combined with the Fresnel term. Surface or shader identities containing
`inside` or `interior` receive an additional `0.1` opacity scale.

The PC retail Zero Fighter provides direct evidence for this shared policy:

- outer `Glass` binds the beach sky/environment at `t257` and
  `Msk_Generic` at `t2` and `t0`;
- inner `GlassInside` binds `Msk_Generic` at `t1` and `t0`;
- pixel shader `905` combines the source mask with view-angle opacity;
- pixel shader `980` uses the same relationship with a `0.1` opacity scale.

The Zero Fighter relationship is **verified**; applying the policy to other
vehicle glass is **semantic/heuristic**. The environment binding is preserved
as metadata and an image node but is not treated as a two-dimensional color
map. Exact Frostbite cube reflection, lighting buffers, distance fade, and
shader-specific opacity curves remain unreconstructed. The AH60 and MI28
verified families reuse the shared graph builder while retaining their
family-specific metadata and evidence.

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
| Shader databases checked | 35 |
| Implementation failures | 0 |
| Explicit source-limit records | 18 |
| Opaque constant/control-style surfaces without texture color | 8 |
| Binding records without one provable physical route | 76 |

Every standard shader layout encountered used an implemented field width,
including the eight-byte two-component code `258`. No route derived from a
compatible shader variant pointed to a physical coordinate absent from the
retained subset declaration.

The zero implementation-failure count does not mean every retail source has a
complete material. Fifteen referenced keys or complete shader partitions were
absent from every indexed database, while other source descriptors omitted a
local shader set or shader reference. The audit retains these as source
limitations instead of substituting an unrelated same-name material.

The 76 bindings without one provable physical route include alternate-pass
duplicates whose texture has another routed binding, semantic glass masks,
animated rotor/track variants, and HUD/control shaders. They remain explicit
fallbacks, not exporter-safe declaration evidence. Saved/reopened
full-material validation covers AH60, MI28, Zero Fighter, Corsair, and UAV;
the tracked-vehicle placement runner uses placeholder materials and therefore
does not extend shader validation to BMD3 or T90 tracks.

The reproducible catalog report is generated by
[`blender_vehicle_catalog_audit.py`](../tests/blender_vehicle_catalog_audit.py).
Representative saved-scene checks use
[`blender_vehicle_integration.py`](../tests/blender_vehicle_integration.py),
[`blender_mi28_integration.py`](../tests/blender_mi28_integration.py), and
[`blender_vehicle_family_integration.py`](../tests/blender_vehicle_family_integration.py).

### Verified representative map families

FXC disassembly of retail `MP_001` permutations established these patterns:

| Family | Observed bindings | Shader behavior relevant to Blender |
|---|---|---|
| Background trees | `texture_Texture4` ambient occlusion, `texture_Texture` tree atlas | atlas color and alpha are sampled from the source UV; alpha is tested at `0.5`; ambient occlusion is sampled separately |
| Jungle bark | `texture_Texture` normal, `texture_Texture2` bark color, `texture_Texture3` noise | normal and color use the same UV; noise controls distance/fade behavior rather than Base Color |
| Jungle foliage | `texture_Texture` leaf atlas, `texture_Texture2` noise | atlas alpha participates in a cutout test at `0.2`; noise contributes to the fade threshold |
| Layered props | `texture_Texture` object `OcRGB`, reflected `Layer*Detail*` textures, optional mask and normal atlases | detail colors are combined under object-map channel control; channel packing varies by permutation; object UV, repeated detail UV, and selector/atlas pairs are distinct |
| Wire and razor-wire cutouts | `texture_Texture` bound to `Dt_WireFence_001` or `Dt_RazorWire` | both use byte-36 `UV1`; wire fence repeats it 15 times and razor wire repeats it 10 times before sampling and alpha testing |

PC materials first try the [decoded shader color](#pc-object-shader-colors). The
layered graph described here is the fallback for shaders that do not decode.

The Blender layered graph reproduces the recoverable high-level relationship:
it mixes reflected detail-color layers with OcRGB channels and multiplies by
source occlusion. For the common stride-48 static declaration, `OcRGB` samples
byte-28 `UVMap`, repeated detail/general-normal bindings sample byte-36 `UV1`,
selector-driven detail/decal bindings use byte-32 `UV2`, and normal atlases
use byte-24 `UV3`. Some detail bindings multiply `UV1` by two in the retail
shader; those per-permutation constants are not all reproduced yet. Exact
hard-coded tints, channel packing, world-space mask coordinates, lighting, and
every permutation remain approximations. Identified foliage/cutout families
use the traced coverage channel and source cutoff with Blender's dithered
surface mode; see [PC render state and coverage](#pc-render-state-and-coverage).

The wire-fence and razor-wire rules are exact immediate constants recovered
from every retail `MP_001` lighting and alpha-only permutation inspected.
Their vertex shaders forward `TEXCOORD4.zw`, sourced from the second half of
the byte-32 vector, so the effective coordinate starts at byte 36. Fence pixel
shaders multiply that coordinate by `15`; razor-wire pixel shaders multiply
it by `10`. Blender applies those verified routes wherever the shared
`Dt_WireFence_001` and `Dt_RazorWire` texture families are bound, rather than
special-casing one mesh placement.

The wrecked Truck uses the distinct byte-24/28/32 composite declaration.
Retail shader `Main` samples `Truck_c` from byte-28 `UV1`, `DirtMaskRGB` from
byte-32 `UV2`, and its generic mask from `UV1` repeated 30 times. Routing the
primary color through byte-24 `UVMap` selected the wrong atlas region and
caused the reported black appearance.

In fallback graphs, `Decal_Atlas_001` is classified as `DECAL` and retained as an
unconnected source node, because its atlas selectors and coordinates are unknown
there. A decoded shader color samples it at the shader's own coordinates.
It must not be promoted to primary color merely because no ordinary color
binding exists. Sampling the complete atlas through a repeating detail UV
produced the reported red/white striping on GasSilo and IND_Silo_Medium; their
base graph now comes from the reflected detail layers controlled by OcRGB.

A distinct generic fallback covers a material with no color/detail binding and
exactly one unique non-atlas `DECAL` path. That image becomes Base Color while
retaining its `DECAL` role and physical route. This restores the HighwaySign
and IndSign `Decal1` graphs and source decal meshes without promoting shared
atlases such as `Decal_Atlas_001`.

In the saved `MP_001` validation scene, 418 material keys resolve exactly. Of
those, 417 produce a connected Base Color graph. The remaining binding-only
material is an invisible-wall shader with no texture binding.

Other DXT5 textures classified as normals use an explicitly labeled heuristic
alpha/green DXT5nm decode at full strength, without a repeat of its own. Non-DXT5 normal candidates use a
standard RGB tangent-normal node. Missing keys, textures, and undecidable
subset/surface matches are written to the map Diagnostics text.

### PC retail all-map material audit

**Verified sample scope:** one PC retail disc, all 33 folders containing both
`level-00.fbrb` and `terrain-00.fbrb`, plus the applicable `sp_common` and
`mp_common` archives. This is a parser/material-resolution audit, not 33 saved
and visually compared Blender scenes. Save/reopen integration covers
`MP_001`, `MP_005`, `MP_007`, and `SP_04`.

The audit resolves every level graph, parses each unique mesh/material
variant, selects the level-local DX11 database, checks subset/surface identity,
classifies each binding and shader route, verifies referenced texture assets,
and parses the terrain material map:

| Measurement | Result |
|---|---:|
| Maps completed | 33 of 33 |
| Serialized placements | 192,022 |
| Mesh/material variants | 6,508 |
| Unique MeshData paths | 1,194 |
| Assigned visible subsets | 14,553 |
| Descriptor surfaces inspected | 19,494 |
| Texture bindings | 61,352 |
| Missing indexed textures | 0 |
| Terrain heightfields | 321 |
| Water meshes | 33 |

All 14,553 assigned subsets matched a descriptor surface by longest suffix and
resolved an **exact** material key. No `cheap_` alias or complete-partition
fallback was required. Two unused `ness` surfaces in the shared MP_005
industry-skyline descriptor have no shader reference and are reported for both
`MP_005` and `MP_005SR`; they do not correspond to an assigned visible subset.

Binding roles across the sample are:

| Role | Bindings |
|---|---:|
| `COLOR` | 4,805 |
| `DECAL` | 2,949 |
| `DETAIL` | 20,950 |
| `ENVIRONMENT` | 325 |
| `MASK` | 5,537 |
| `NOISE` | 1,346 |
| `NORMAL` | 12,482 |
| `OCCLUSION` | 12,215 |
| `SPECULAR` | 6 |
| `UNKNOWN` | 737 |

For complete maps, standard block-5 layouts now contribute additional
stride-keyed physical UV candidates before material construction. Existing
mesh declaration/topology channels remain first; finite candidates are
appended, and a verified composite part-selector offset is never exposed as a
UV. Shader routing then selects a Blender layer by its physical byte offset.
This reduced routes to unavailable offsets from 4,905 in the preliminary
geometry-only pass to 345 without an asset-name dispatch table.

Every binding received one explicit route status:

| Route status | Bindings | Meaning |
|---|---:|---|
| `physical` | 28,360 | A traced physical coordinate is decoded and its affine transform is known. |
| `dynamic_transform` | 25,618 | The physical coordinate is decoded, but runtime/non-affine transform terms prevent an exact Blender transform. |
| `semantic_fallback` | 7,029 | No unique traced route is available; the graph uses the documented semantic fallback. |
| `unavailable_offset` | 345 | The shader route names a physical byte offset that the mesh decoder does not expose. |

There were no shader-route analyzer errors. These counts measure evidence and
known limitations; they do not mean all 61,352 bindings reproduce arbitrary
DXBC arithmetic. In particular, `semantic_fallback` and
`unavailable_offset` remain preview-import boundaries and are not safe vertex
declaration evidence for an exporter.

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

## PC terrain layer and decal shaders

**Implemented for PC.** Each terrain cell names a shader for its combination of
layers, and each decal section names its own. The parser is
[`shadergraph.py`](../bc2_frostbite_importer/core/shadergraph.py); node creation
is in [`expression_nodes.py`](../bc2_frostbite_importer/expression_nodes.py).
The file layout is in
[PC VisualTerrain](formats/terrain-and-dbx.md#pc-visualterrain).

The blend rules exist only in DXBC, so the importer runs the vertex and pixel
programs symbolically. Light colors become white or black, shadows become fully
lit, [reflections and highlights](#reflections-and-highlights) are removed, and
what remains is the unlit color and opacity as exact arithmetic on
textures, masks, and positions. That arithmetic is rebuilt as Blender nodes.
An instruction, constant, or input outside the known set fails explicitly, and
the terrain keeps its material-map color.

Facts read from the programs, **verified** on PC retail:

- Terrain vertex input 0 is an `int16[2]` grid coordinate. Inputs 1 and 2 hold
  four mask UV pairs. The slot is `(semantic - 1) * 2 + component // 2`, and the
  pixel shader reads only slots below the masked layer count.
- Vertex `constants[0]` and `constants[1]` hold world scale and offset;
  `constants[2]` maps world to heightfield coordinates. Pixel `constants[0]`
  repeats that mapping.
- Decal pixel output is multiplied by its opacity, which is divided out again.

What differs from the game:

| Term | Blender result |
|---|---|
| Crater and track masks filled at run time | none |
| Terrain normal maps | not used; only the unlit color is recovered |
| Distance fades | distance to the Blender camera |
| Blend mode 2, additive decals | drawn as alpha blending |
| Blend mode 4 | multiplies the ground color; **heuristic**, inferred from `Oil_puddle` |
| Decals that write depth only or have zero opacity | not created |
| A texture register with no bound texture | 0.5 |

Of 1,104 combinations in the 21 distinct terrain files with a level database,
all but one decode: `SP_01` `Grass_Default_Cliffs_area` reads an unknown
constant and uses the fallback. Two `MP_004` combinations read the unbound
`texture_ColorDetail2`. Every decal shader decodes. Shader variants of one key
almost always agree on the color; the importer uses the lit one.

This evidence covers PC only. It is a preview of unlit color, **not** an
exporter-safe terrain material. The compiled arithmetic is simplified on
import and cannot be turned back into the original shader.

The same method rebuilds the PC sky from its own shader; see
[Weather, sun, and sky](formats/weather.md#sky).

## PC object shader colors

**Implemented for PC.** Many object textures hold packed masks that the pixel
shader blends into a color. The importer decodes that blend with the method used
for terrain, in `object_surface` in
[`shadergraph.py`](../bc2_frostbite_importer/core/shadergraph.py), and builds Base
Color from the result. Such materials have `bc2_color_model` set to
`decoded pixel shader`.

How the color is recovered:

- A program counts as lit when its vertex or pixel shader reads
  `outdoorLightTopColor`. Among lit programs with the mesh's vertex stride, the
  importer takes the fewest vertex streams, then the most textures, then the
  shortest pixel program. This choice is **heuristic**. Among four maps, 54
  material and stride groups had differently written programs, and all gave the
  same color.
- Lighting is neutral. [Reflections and highlights](#reflections-and-highlights)
  are left out.
- The surface is viewed straight on, at distance zero, so view-dependent tints
  and distance fades are not reproduced.
- Some shaders use the surface normal for color. `MP007_Stone` puts snow on faces
  that point up. Blender's normal is used there, without the normal map.
- World position is kept, for example for grime masks spread across the map.
- Transparent shaders multiply the color by opacity, which is divided out again.
- Textures use the sRGB flag stored in the game file.

Vertex layout fields, **verified** on PC retail: the low byte of the field code is
the data format and the high byte is the usage.

| Usage | Meaning |
|---:|---|
| 1 | position |
| 3 | bone weights |
| 4 | normal |
| 5 | tangent |
| 6 | binormal |
| 7 | binormal sign |

`boneVectors` holds three matrix rows per bone. `boneMatrices` only selects which
part is shown.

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

- **Reflections.** A cube map reads as black. Shaders declare it with resource
  dimension 9 or 10.
- **Highlights.** Anything that depends on `outdoorLightDir` is removed: sums
  keep their other terms, and products with it become 0. A shader that uses the
  sun direction to choose between two different colors is rejected.

Over eight PC levels, no object, terrain, or decal color became darker by
removing highlights, which confirms that they are only ever added.

A shader is rejected when it reads an unknown constant or vertex field, or when
its color uses no texture, as with most glass. A mesh may also lack a UV field
that the shader needs. The material then keeps its earlier approximate graph and
the diagnostics list `object_shader_unsupported`. Counts are in
[Validation and unknowns](validation-and-unknowns.md#pc-object-shader-colors).

Characters, the vehicle surfaces with verified graphs, and all Xbox 360 and
BF1943 materials do not use this path. Only the color is decoded this way;
normals and opacity still follow the rules above. This is a preview of unlit
color, **not** an exporter-safe material.

## Material-map terrain fallback

BF1943 terrain, and PC terrain without a readable `VisualTerrain` or shader,
use the older approximation described here.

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
mesh-material `Decal_Atlas_001` binding discussed above. None of this preview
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

Do not globally classify every DXT5 resource as DXT5nm. A general material
resolver needs to:

- recover exact UV sources, constants, and swizzles per shader permutation;
- decode nonstandard block-5 layouts and dynamic/non-affine coordinate
  transforms instead of retaining semantic fallbacks;
- distinguish every color, masks, specular, terrain, and normal role;
- reproduce coverage that combines several texture channels, such as glass;
- reconstruct cube/environment sampling instead of preserving it as metadata
  beside a Blender-native approximation;
- extend the verified BF1943 standalone material lookup to separately
  validated Xbox BC2 or PS3 sources; those platforms remain geometry-only and
  PS3 material behavior is unvalidated;
- retain variant-specific behavior instead of applying one universal graph.

Shader bytecode and extracted game resources should remain local research
inputs. Commit summaries and independently written format facts, not copied
bytecode or game payloads.
