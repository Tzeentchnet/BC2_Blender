# Terrain and DBX formats

## TerrainHeightfield

The tested TerrainHeightfield starts with a platform-endian spatial and
metadata header followed by platform-specific height samples:

| Offset | Type | Meaning |
|---:|---|---|
| `0x00` | `float32[6]` | min X, min Y, min Z, max X, max Y, max Z |
| `0x18` | `uint32` | square resolution |
| `0x1C` | `uint32[5]` | LOD metadata; partially understood |
| `0x30` | `uint8` | zero in tested resources |
| `0x31` | `uint16[resolution * resolution]` | height samples in platform-selected byte order |

Verified byte order:

| Platform/sample | Header | Height samples |
|---|---|---|
| PC retail | little-endian | little-endian |
| BF1943 Xbox LIVE | big-endian | big-endian |

The verified BF1943 resource has a 2048 x 2048 grid whose bounds, resolution,
metadata, and height samples are all big-endian. Tested PC resources use
little-endian headers and samples. Header byte order is selected from the known
platform and validated against finite ordered bounds, a resolution from 2
through 8192, and the available byte length. When platform metadata is
unavailable, both header interpretations are scored. The implementation uses
big-endian samples for the `xbox360` platform based on the BF1943 evidence; the
sample order of Xbox BC2 terrain remains **unknown** because no Xbox BC2
heightfield was used to verify that rule. Byte order is never selected from an
apparent smoothness score.

Sample conversion is:

```text
x = min_x + column * (max_x - min_x) / resolution
z = min_z + row    * (max_z - min_z) / resolution
y = min_y + raw_u16 * (max_y - min_y) / 65535
```

On PC, the last column and the last row are placed on `max_x` and `max_z`
instead; see [Tile edges](#tile-edges).

The core parser returns positions as `(x, z, height)`. Blender's default axis
conversion creates `(x, -z, height)`. Each grid quad is split along its
top-left to bottom-right diagonal, matching the retail terrain query.

The Blender setting limits the number of vertices per edge to 1024 and now
defaults to 1024. If downsampling is requested, the parser distributes exactly
the requested number of sample indices evenly across the source edge and
always includes its first and final serialized rows and columns. NumPy-backed position and topology
generation keeps a full 1024 x 1024 tile practical; a pure-Python fallback
remains available.

An exporter must retain the original resolution and raw samples. A downsampled
preview mesh is not a reversible terrain representation.

The PC `MP_001.Heightfield-000` resource has 129,818 bytes after its samples.
The suffix begins with a table of little-endian offsets `0, 2, 4, ...` and is
probably LOD data; it remains undecoded.

### Tile edges

Samples are one cell apart, so the last one would lie one cell short of the
maximum bound. What it holds differs by platform.

**Verified (PC):** the last row and column repeat the first row and column of
the next tile. Across 318 tiles of 30 maps, this is exact for all 288 pairs of
equally large neighbors; 245 of those edges are not flat. The importer
therefore places the last samples on the maximum bound, which closes the gaps.
On `MP_009CQ`, all 18 tile seams are then 0.0 m wide. The game's own
coordinate for these samples was not checked.

**Verified (BF1943):** the last samples do not repeat the neighbor. On
Guadalcanal they differ by about one ordinary step: 0.01 to 0.42 m on average
and up to 6.6 m. Iwo Jima's outer edges are flat, so they show nothing. The
importer keeps the plain spacing there, and gaps one cell wide remain: 8 m
between outer tiles and 1 m next to the central tile.

Xbox BC2 terrain has not been checked and keeps the plain spacing.

### `MP_001` terrain composition

The PC map uses 13 heightfields:

| Resource range | Resolution | Role |
|---|---:|---|
| `MP_001.Heightfield-000` | 1024 x 1024 | high-resolution central terrain |
| `Heightfield-001` through `-012` | 64 x 64 each | twelve low-resolution outer cells |

The center spans approximately `(-512, -512)` through `(512, 512)` in the X/Z
plane. The outer cells extend the verified terrain footprint to approximately
`(-1024, -1024)` through `(1024, 1024)`.

The serialized terrain entity translation is approximately
`(0, -89.2776, 0)` in Frostbite coordinates. Heightfield and WaterMesh
coordinates already match placement world heights, so applying this
translation would move them down a second time. The importer retains it as
metadata and deliberately does not apply it.

The former fixed-step 256 setting selected only 206 vertices from this
1024-wide source. More importantly, triangulating a coarse sample can bridge
sharp depressions: comparison against the full source measured local
overestimation of approximately 55 m, with about 6.8% of source samples more
than 1 m below the coarse triangles. `MP_001.Heightfield-000` therefore
defaults to its complete 1,048,576-vertex source grid. This fixes local high
terrain shelves; it is not a global Z-offset correction.

The former byte-`0x2C` parser started five bytes before the sample grid and
then selected big-endian words by apparent smoothness. On PC MP_001 that
produced a false height range of approximately `0.12..482.43` m and adjacent
jumps up to `482.31` m. The verified byte-`0x31` little-endian grid is
approximately `109.30..276.49` m, with a maximum adjacent edge of `39.93` m
and maximum isolated four-neighbor deviation of `8.16` m. Correcting the
header boundary, byte order, spacing, and quad diagonal removes the imported
terrain spikes rather than filtering authored samples.

The BF1943 Coral Sea heightfield provides separate big-endian evidence. Its
source bounds are `(-1024, 0, -1024)` through `(1024, 250, 1024)`. Reading
the serialized samples as little-endian produced raw adjacent-difference
percentiles of `2,048` (p50) and `45,567` (p95); big-endian decoding produced
`8` (p50) and `162` (p95). The former interpretation created the reported
spiky Blender terrain even though the triangle indices were correct. A
regenerated 512-edge preview has an observed height span of `179.770` m and
an adjacent-height p95 of `2.457` m. The save/reopen integration now rejects
Coral Sea when p95 exceeds 25% of the observed span. This validates the sample
byte order for that BF1943 package, not for Xbox BC2 or PS3.

The associated WaterMesh has 569 vertices and 1,013 triangles. Its unplaced
height is approximately 130.5 through 133.25. Its triangle list uses 32-bit
indices; the corrected topology references every vertex and restores the
previously missing harbor surface.

## TerrainMaterialMap

The PC terrain DBX resolves `Terrains/mp_001/MP_001-MaterialMap.res` as a
`TerrainMaterialMapAsset`. This is a custom indexed-material resource, not an
`ITexture`. The implemented parser selects platform byte order and validates
the following structure:

| Field | Type | Meaning |
|---|---|---|
| map side | `uint32` | square output dimension in pixels |
| tile count | `uint16` | number of encoded 512 x 256 tiles |
| tile body size | `uint32` | compressed byte count for one tile |
| tile body | `byte[]` | row payloads concatenated in row order |
| row sizes | `uint16[256]` | compressed byte count for each tile row |
| name table size | `uint32` | byte count after the final tile |
| name table | `byte[]` | NUL-separated ASCII material names |

Each tile row expands to 256 bytes. A normal byte is literal. Two equal bytes
followed by a count byte encode `count + 1` copies of that value. Each expanded
byte stores two four-bit material indices: the low nibble is the left pixel
and the high nibble is the right pixel. Tiles are placed left-to-right, then
top-to-bottom.

The verified `MP_001` resource is little-endian, has a 4096 x 4096 output and
128 tiles, and names these indices:

```text
defaultmaterial
Grass
Dirt
Tarmac
Gravel
Stone
SeaBed
```

The importer uses this map for color only when the
[`VisualTerrain`](#visualterrain) or the shaders of a map cannot be read. It
writes the decoded indices to a file-backed L8 DDS, samples it
with nearest filtering over global `-1024..1024` terrain UVs, and selects
source detail textures recovered from the level shader database. Current
source-backed layer choices cover default ground, grass, dirt, tarmac,
gravel, stone, seabed, forest, sand, rock, snow, water, concrete, mud, jungle,
and field families. Mode variants can share a terrain partition: the importer
derives the shader-key prefix from the parent folder of the resolved
`TerrainMaterialMap` path, not from the level-scene name. For example,
`MP_001SR` resolves the `terrains/mp_001/mp_001/` shader family.

This graph is an implemented physical-material approximation. Its 16 m detail
repeat is estimated. Filename-family selection is heuristic, unknown class
names remain textureless, and normal, mask, noise, occlusion, decal, and
environment bindings are not used as layer color candidates. A 33-map PC
retail audit resolved source textures for 184 of 223 named layers; the other
39 remain explicit colored fallbacks. Material indices and names are preserved
as custom metadata so later work can replace the graph without re-decoding the
resource. This evidence does not establish an exporter-safe relationship
between a class name and a shader texture.

## Terrain visual decals and blending

The physical-material index map above is not the complete visual blend model.
The retail Xbox 360 `MP_001` terrain DBX provides verified structural evidence
for a separate decal hierarchy:

| Instance type | Count | Observed role |
|---|---:|---|
| `Terrain.TerrainFullDecal` | 9 | terrain-wide material layer with optional tiled masks |
| `Terrain.TerrainGroupDecal` | 2 | ordered child-decal group |
| `Terrain.TerrainSplineDecal` | 20 | material layer linked to a level spline |

A full decal retains its terrain-material reference, enable flag,
`MaskTextureType`, pixels-per-meter value, grid-cell size/resolution, and
authoring mask entries. Each mask entry has `PosMin`, `PosMax`, a source PNG
name, and an enable flag. The runtime archive does not contain those PNGs.
Instead it contains `MP_001.MaskTileAtlas.res` and `MP_001.Visual.res`.

The Xbox atlas header identifies a 2048 x 1024, one-mip texture with format
code `3` and a 1,048,576-byte block payload. In BF1943 this code is
[one-channel BC4](textures.md#format-code-3), which fits a mask atlas and is
implemented by the texture decoder. The `VisualTerrain` of this Xbox BC2 disc
is **unknown**: only the PC and BF1943 files were checked against the
[layout below](#visualterrain).

The level DBX separately contains 22 `TerrainSplineData` records: 20 Road, one
River, and one Lake plane. Spline control points use a four-component
`Position` value whose first three components are the Frostbite position.
Plane-point records reference the affected control point and retain segment
count, left/right edges, and user-mask values. The spline decals link the Road
splines to road, road-line, and dirt-road materials.

The public
[`Bad-Company-2-Map-Editor`](https://github.com/Powback/Bad-Company-2-Map-Editor)
corroborates the spline relationships, but only triangulates a plane when
`PlaneType` is `Lake`; it does not implement Road/River rendering, full decals,
the mask atlas, or blend arithmetic. The importer does not read these authoring
records for color. It uses the compiled `VisualTerrain` described next. If a
map has none, the diagnostics list the full/group/spline record counts.

## VisualTerrain

`<terrain>.Visual.res` holds the compiled decal meshes and the layer choice
for every terrain cell. The layout comes from
[openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter), which
describes the PC files. The parser is
[`visualterrain.py`](../../bc2_frostbite_importer/core/visualterrain.py).

| Source | Byte order | Evidence |
|---|---|---|
| PC retail | little-endian | **verified**: every distinct file behind the 33 maps reads to its exact last byte |
| BF1943 | big-endian | **verified**: the four distinct files of the five maps read to their exact last byte; the two Wake Island maps share one |
| Xbox BC2 and PS3 | **unknown** | not checked |

The records are the same on both platforms. The BF1943 files:

| Terrain | Tiles | Cells per side: main tile / outer tiles | Layer combinations |
|---|---:|---:|---:|
| `Coral_sea` | 1 | 128 | 12 |
| `Guadal_Canal` | 13 | 128 / 8 | 34 |
| `Iwo_Jima_s` | 13 | 128 / 8 | 30 |
| `Wake_island_s` | 1 | 128 | 34 |

Integers and floats have the byte order of the platform and are unaligned.
`text` is a
NUL-terminated string. The file has no header or stored offsets, so each part
starts where the previous one ends:

| Order | Type | Meaning |
|---:|---|---|
| 1 | `uint32` | tile count `N` |
| 2 | decal mesh x `N` | full decal geometry, one per tile |
| 3 | decal mesh x `N` | the same sections with fewer triangles |
| 4 | `uint32` + records | layer combinations |
| 5 | `uint32` + records | layer tiles; the count equals `N` |

bc2-exporter treats part 3 as zero padding. That holds only for tiles without
decals, whose empty meshes are four zero words. Where a tile has decals, part 3
is a second, coarser mesh.

### Decal mesh

| Order | Type | Meaning |
|---:|---|---|
| 1 | `uint32` | section count |
| 2 | sections | see below |
| 3 | `uint32` | vertex count |
| 4 | `uint32` | vertex bytes, always vertex count x 28 |
| 5 | `uint32` | index count |
| 6 | bytes | vertices |
| 7 | `uint32[]` | indices, a triangle list |

A section is three `text` fields (shader key, a second name, undergrowth
shader), then `uint32` first index, `uint32` triangle count,
`float32[6]` bounds, and a `uint32` flag. On BF1943 the second name ends in
`_Zonly`, as shaders that only draw depth do; the importer ignores it. Using the
flag as a draw order is **heuristic**.

| Vertex offset | Type | Meaning |
|---:|---|---|
| `0x00` | `float32[3]` | world position |
| `0x0C` | `float32[2]` | texture coordinate |
| `0x14` | `float16[4]` | component 3 is opacity; 0-2 are **unknown** |

### Layer combinations

| Order | Type | Meaning |
|---:|---|---|
| 1 | `text` x 2 | terrain shader key, undergrowth shader key |
| 2 | `uint32` | layer count |
| 3 | `uint32` | masked layer count |
| 4 | `uint32` + groups | undergrowth groups |

Each undergrowth group is a `uint32` count of items. An item is three `text`
names, `float32[12]` parameters, and two bytes. They are parsed but their
meaning is **unknown**, and undergrowth is not created.

### Layer tile

`G` is the grid size; the tile is split into `G` x `G` square cells.

| Relative offset | Type | Meaning |
|---:|---|---|
| `0x00` | `float32[6]` | minimum XYZ, maximum XYZ in world space |
| `0x18` | `uint32` | mask slot pitch in pixels |
| `0x1C` | `uint32` | slot border in pixels |
| `0x20` | `uint32` | slots across the atlas |
| `0x24` | `uint32` | slots down the atlas |
| `0x28` | `uint32` | `G` |
| `0x2C` | `uint16[G*G][4]` | atlas slot for each of four masked layers |
| `0x2C + 8*G*G` | `uint8[G*G][4]` | cells covered by that slot, per axis |
| `0x2C + 12*G*G` | `uint32` | `G` again |
| `0x30 + 12*G*G` | `uint8[G*G]` | layer combination index |
| `0x30 + 13*G*G` | `text` x 2 | heightfield path, mask atlas path |

The cell index is `row * G + column`. Columns run along +X and rows along +Z.
This orientation is **verified** two ways: cell combinations line up best with
the physical-material map in this orientation, and masks continue across cell
edges.

### Mask atlas

The PC `MaskTileAtlas` is an L8 texture, the BF1943 one is
[BC4](textures.md#format-code-3), which loses some precision. Slots have a
66-pixel pitch and a one-pixel border on both, leaving 64 usable pixels. The
BF1943 atlases are 1024 pixels wide, with 15 slots across and 15 or 7 down. A slot can cover several cells.
It then spans a block of `n` x `n` cells aligned to multiples of `n`, where `n`
is the `uint8` above. The importer unpacks the slots into one RGBA image per
cell size at the density of the finest slot, with masked layers 0-3 in R, G,
B, and A.

How the layers combine is not in this file. It exists only in the compiled
shaders; see
[Terrain layer and decal shaders](../shaders-and-materials.md#terrain-layer-and-decal-shaders).

This reader is for preview. It keeps the unknown fields it reads, but no writer
exists. Unpacking the atlas, dropping undrawn decals, and lifting decals off
the ground are one-way changes and must not be used to rebuild a
`VisualTerrain`.

See [`terrain.py`](../../bc2_frostbite_importer/core/terrain.py).

## Binary DBX

### Scope: binary syntax versus Blender semantics

The implementation has three distinct DBX layers:

1. [`core/dbx.py`](../../bc2_frostbite_importer/core/dbx.py) decodes an
   implemented binary subset into an immutable element tree.
2. [`core/assembly.py`](../../bc2_frostbite_importer/core/assembly.py),
   [`core/level.py`](../../bc2_frostbite_importer/core/level.py), and selected
   Blender helpers interpret a small, named set of fields from that tree.
3. When a selected DBX is not a recognized character or vehicle assembly, the
   add-on serializes the generic tree to a Blender XML Text datablock for
   inspection.

These layers must not be conflated. An element visible in the XML view is
**syntactically decoded**, not necessarily **semantically imported**. Likewise,
fields ignored by a recognized assembly do not automatically become Blender
objects or metadata.

The core tree is:

```text
DbxDocument
  DbxElement(tag, attributes, value, children, container)
```

It preserves element and attribute order, tag text, attribute text, rendered
values, child order, and whether a node was encoded as a container. It is not
a lossless binary model.

### Container header and offset bases

The implemented layout uses fixed big-endian header, offset, and numeric
storage; `parse_dbx` has no platform byte-order argument.
The generic reader has been used on the cited PC retail documents and for
Xbox 360 terrain-DBX inspection. Native complete-map and modular
character/track behavior remains PC-scoped where stated elsewhere; PS3 DBX
coverage is unknown.

| File offset | Width | Implemented interpretation |
|---:|---:|---|
| `0x00` | 8 bytes | ASCII marker `{binary}` |
| `0x08` | `uint32` | unknown header word 0 |
| `0x0C` | `uint32` | unknown header word 1 |
| `0x10` | `uint32` | combined string-offset/table span, called `relocation_offset` in the parser |
| `0x14` | `uint32` | string count |
| `0x18` | `uint32[string_count]` | string offsets |
| `0x18 + 4 * string_count` | variable | UTF-8 string table |
| `0x18 + relocation_offset` | variable | element stream |

The third header word is not established as a general Frostbite relocation
table definition. The current reader uses it only to derive the string-table
length:

```text
string_table_size = relocation_offset - string_count * 4
```

Each string offset is relative to the start of the string table, not the file
or element stream. The parser accepts at most 1,000,000 strings, requires
nondecreasing in-range spans, removes one trailing NUL when present, and
decodes UTF-8 with replacement for invalid bytes. That replacement behavior
is useful for inspection but is lossy.

String zero is normally empty and is reserved by the element grammar as the
container-close code. All later string references use unsigned LEB128
indices.

### Element stream

An element record begins with:

```text
prefix_index       unsigned LEB128
type_and_count     uint8
attributes         attribute_count pairs of unsigned LEB128 indices
payload            depends on value_type
```

`type_and_count` stores the value type in its high nibble and the attribute
count in its low nibble. Each attribute pair is `(name_string_index,
value_string_index)`, so one record can encode at most 15 attributes.

A zero `prefix_index` is a one-field close record: it closes the most recently
opened container and has no type byte or payload. A nonzero prefix resolves
the element tag through the string table. Names such as `partition`,
`instance`, `field`, `array`, `item`, and `complex` are therefore data strings,
not separate binary opcodes.

There is no decoded element count or separate element-stream length. The
parser treats every byte after `0x18 + relocation_offset` through end of file
as an element or close record.

Implemented payload handling is:

| High nibble | Consumed payload | Tree representation | Status |
|---:|---|---|---|
| `0xA` | one marker byte | open container with children | **Implemented**; marker value is discarded |
| `0x2` | one unsigned LEB128 string index | string, or `None` for an empty string | **Implemented**, but the original index is discarded |
| `0x7` | unsigned LEB128 count, unsigned LEB128 width, raw values | slash-delimited rendered numbers | **Implemented** only for widths 2, 4, and 8 |
| any other nibble | one discarded marker byte and one payload byte | `false`, `true`, or a decimal byte value | **Fallback only**; the actual scalar type is not identified |

The final row is not evidence that every other DBX value type is a two-byte
scalar encoding. An unobserved type with a different payload length could
desynchronize the remainder of the document. Such nibbles are not format
support and are not exporter-safe.

Numeric-array count is bounded to 10,000,000. Values are fixed big-endian:

| Element width | Current rendering |
|---:|---|
| 2 bytes | unsigned `uint16` decimal |
| 4 bytes | heuristic signed `int32` or `float32` |
| 8 bytes | `float64` |

The 4-byte heuristic interprets each word both as `>i` and `>f`. It chooses
integer text when the field name is one of:

```text
CompositeMeshPartNames
Hash
HashedName
HashedWaveName
Id
OnRoadMaterialNameHashes
OriginalHashedWaveName
```

It also chooses integer text for selected integer-looking bit patterns or when
the float interpretation is non-finite; otherwise it emits the finite float.
The exact implemented choice is:

```text
integer = int32_be(word)
floating = float32_be(word)
use_integer =
    field_name in known_hash_fields
    or (integer >> 24) == 0
    or (integer >> 23) in {255, -1}
    or not finite(floating)
```

Here `field_name` is the value of the record's first attribute, not a
type-checked lookup of an attribute literally named `name`.
This is an **implemented rendering heuristic**, not preserved source type
information. It is why unused transform words can appear as large decimal
integers even when the meaningful 3x3 and translation values decode as
floats.

#### Numeric values in float fields

A positive `float32` below about 2.4e-38 also has a zero top byte, so the
heuristic renders it as an integer. For example, word `0x00025000` is about
2.1e-40 but is rendered as `151552`. **Verified (PC retail):** this happens in
the near-zero rotation terms of real placement transforms.

**Implemented:** placement, grouped Havok, and vehicle-component transforms
convert integer text back to the original word and read it as `float32`
(`float32_from_text`). The generic tree and XML output still show the integer
text. BF1943 maps use the same code but were not rerun with this change. Other
consumers of generic DBX float fields must do the same.

The parser rejects unmatched close records, unclosed containers, documents
with zero or multiple roots, and roots whose tag is not `partition`.
`DbxDocument` indexes direct child `instance` elements by case-insensitive
`guid` and resolves the root's `primaryInstance` attribute. Generic parsing
does not validate `ref` targets, instance types, required fields, or external
partition paths. Duplicate instance GUIDs are not rejected; lookup retains the
last direct child with that GUID.

### XML inspection view

`dbx_to_xml` serializes the same tree, escaping attribute and text content.
Containers retain paired start/end tags even when empty; non-container nodes
with no rendered value become self-closing tags. The view preserves useful
names, references, and ordering, but omits binary value types, widths,
markers, string indices, element offsets, and raw bytes.

The Blender importer reads selected DBX files with a 256 MiB resource limit.
XML inspection is available only when the complete binary stream survives the
implemented decoder; it is not a raw-byte fallback for an unsupported value
encoding.
An unrecognized selected DBX becomes an XML Text datablock. A recognized
character or vehicle DBX becomes an assembly instead; unsupported sibling
fields in that recognized document are ignored rather than copied into a
second XML Text datablock.

### DBX fields interpreted by the Blender importer

The following matrix is the implemented semantic surface. Direct field names
are case-sensitive because `DbxElement.child` compares the stored `name`
attribute exactly. The bounded animation-list scanner is the exception: it
normalizes its supported array names with `casefold`.

| Area | Recognized structure and fields | Implemented Blender behavior |
|---|---|---|
| Mesh descriptors | primary instance `guid`, `Name`, `Skeleton`, `ShaderSets[]`; each selected shader set's `SurfaceShaders[]` entries use `Name` and `Shader` | Resolves LOD geometry, a PC Granny skeleton, subset surface order, shader references, and optional `MeshShaderSet` overrides |
| Character entities | primary `id`/`guid` attributes and `Meshes3p[]`; each complex entry uses `Mesh`, optional `MeshShaderSet`, and `RandomGroup` | Imports body/head/headgear components and binds them to one verified skeleton |
| Character animation links | `AnimTree3p`; linked fields `StaticPose`, `KitJointsAnimTree`, `ReviveAnimTree`, `FacialAnimations`, nested local `AnimTree`, and `Shared` | Finds the bounded character-specific animation trees and the explicitly linked shared tree |
| Animation-tree descriptors | primary `Skeleton`; references nested under arrays named `AnimationList`, `AimAnimationList`, misspelled `ReplacmentAnimations`, corrected `ReplacementAnimations`, and `BaseSetAnimTrees` | Resolves explicit clips and replacement poses; shared gameplay import remains a bounded named-clip policy |
| Vehicle entities | primary `id`/`guid`/`type` attributes with type ending in `VehicleEntityData`; `Mesh`, optional `MeshShaderSet`, and `Components[]` | Imports the main composite mesh and traverses the component graph |
| Vehicle state components | `HealthStates[]` entries with `Health` and `MeshName`; direct complex children containing `MeshName`; nested `Components[]` | Classifies default, alternate, damaged, and destroyed source part names |
| Vehicle tracks | component `guid`/`type` attributes with type ending in `TrackComponentData`; `Name`, 16-word `Transform`, `Mesh`, `Skeleton`, and nested `Components[]` | Creates one source-backed skinned track instance and local armature per component |
| Direct PC/BF1943 map placements | level primary `Objects[]`; `Entity.ReferenceObjectData` `guid`/`type` attributes and fields `Transform`, `ReferencedObject`, optional `MeshShaderSet`, and `Enumeration` | Creates linked static mesh placements |
| Blueprint and mesh references | blueprint `Object`; target `Name`, `Mesh`, and optional `MeshShaderSet`; mesh `ShaderSets[]` and surface fields above | Resolves the visual mesh and material variant for a placement |
| Compact PC/BF1943 map groups | four implemented group instance types; `PhysicsData`, nested `Asset`, `MemberDatas[]`, `MeshEntityType`, `Mesh`, `MeshShaderSet`, `SpawnDatas[]`, `Enumeration`; companion DBX `Name`, `Transforms`, `Enums`, and `Assets` | Reconstructs Forest, Middlegrowth, Rigid, and Static grouped visual placements and validates source order |
| Terrain links | `TerrainEntityData` fields `TerrainAsset` and `Transform`; terrain primary `MaterialMap` | Resolves heightfield/material-map/water resources, largely by resource naming after the DBX link |
| Terrain decal inventory | instance types `TerrainFullDecal`, `TerrainGroupDecal`, and `TerrainSplineDecal` | Counts records for diagnostics only; does not render or semantically decode them |

The four compact-group types are
`GameSharedResources.ForestEntityData`,
`GameSharedResources.MiddlegrowthModelGroupEntityData`,
`GameSharedResources.RigidModelGroupEntityData`, and
`GameSharedResources.StaticModelGroupEntityData`.

This table is deliberately narrower than the set of tags that the generic
reader can display.

### Syntactically visible but not semantically imported

The following major families are not interpreted into native Blender data at
this time. The list is categorical rather than an exhaustive inventory of all
retail instance type names.

| DBX family | Current behavior |
|---|---|
| Arbitrary instances and fields outside the matrix above | Preserved only in the generic tree/XML view when that view is created; ignored by known assembly and map consumers |
| Vehicle wheels, `TrackWheelComponentData`, engines, gearboxes, steering, suspension, weapons, cameras, seats/entry/exit points, radar, interaction, and component enable/enumeration rules | No runtime vehicle rig or behavior; track `ScrollFactor` and wheel/bone driving are not applied |
| General vehicle child transforms, pivots, constraints, health switching, detachable/loose-part behavior, and destruction sequencing | Not reconstructed; only verified mesh-set bind transforms, named state visibility, and direct track transforms are applied |
| Havok shapes, collision meshes, rigid bodies, constraints, fake hinges/springs, and physics materials | Not imported; the group path consumes only the companion placement arrays |
| Soldier gameplay, AI, kit/weapon logic, damage, movement state machines, and arbitrary animation-graph nodes, conditions, blends, transitions, or playback-rate logic | Not imported; only the explicit mesh and bounded clip-reference links above are followed |
| PC weather system, start state, sun, ambient light, and sky | Imported as a sun lamp and World; see [Weather, sun, and sky](weather.md) |
| Local lights, particles, effects, sounds, weather changes, triggers, objectives, spawn/game-mode logic, dynamic culling, and other non-visual level systems | Ignored by complete-map visual assembly; references without a supported static mesh are reported or skipped |
| Terrain full/group/spline decal contents, spline geometry, authoring mask entries, and layer order | Not read from DBX. PC and BF1943 maps use the compiled [`VisualTerrain`](#visualterrain) instead |
| Unknown value-type nibbles, exact scalar types, and unsupported numeric widths | No reliable binary decode; the generic fallback must not be treated as proof of correctness |
| DBX editing, binary writing, or XML-to-DBX conversion | Unsupported |

### Lossiness and export warning

The typed tree and XML view are useful for paths, GUIDs, shader references,
placement graphs, and object metadata. They are not sufficient for DBX writing
because the current decoder loses or guesses:

- both unknown header words and the original consumed boundary/count words;
- the element type/attribute-count byte and original attribute indices;
- exact scalar value types and unrecognized type-specific payload layouts;
- container/scalar marker bytes;
- numeric-array source widths once values become slash-delimited text;
- original string bytes, NUL layout, table offsets, and indices;
- string-value indices and the distinction between empty text and no value;
- integer-versus-float intent and non-finite 4-byte words;
- element byte offsets and original raw encodings.

A DBX exporter should extend the intermediate representation to preserve raw
encodings, exact scalar types, and unknown nodes. Do not attempt XML-to-DBX
conversion from the current output.

The supplied Frostbite 1 DBX converter reinforces this warning. In synthetic
testing, its own generated XML was silently rejected by its XML-to-DBX path
because of newline normalization. After bypassing only that check, an
unedited `float32` changed value, a very small float field was omitted without
an error, and an ampersand produced invalid XML. This is **Verified
(synthetic)** evidence that the converter is an inspection aid, not a
round-trip implementation.

### Validation scope

The synthetic binary regression verifies the marker/header/string-table path,
one attributed `partition` container, balanced close handling, immutable-tree
construction, and XML parity for that fixture. Most semantic unit tests build
`DbxElement` trees directly so they test field traversal rather than every
binary value encoding. Retail PC integrations exercise real character,
vehicle, animation-tree, mesh-descriptor, and level DBX documents; the terrain
decal inventory also includes Xbox evidence. This is broad semantic evidence,
not full DBX type coverage or a cross-game binary specification.

## Cross-tool evidence

The external DBX converter understands similar string-table, LEB128, and
numeric-array concepts, but rebuilds scalar types and strings heuristically.
Its failures and the raw-preserving adaptation requirements are recorded in
the [DBX writing evidence](../import-export-design.md#dbx-writing-evidence).

See [`dbx.py`](../../bc2_frostbite_importer/core/dbx.py) and
[Levels and complete maps](levels-and-maps.md).
