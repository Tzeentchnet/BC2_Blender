# Mesh formats

## MeshData platform split

The tested MeshData structure is the same on PC and Xbox 360 except for byte
order:

| Platform | Byte order |
|---|---|
| PC | little-endian |
| Xbox 360 / PS3 convention | big-endian |

When platform metadata is unavailable, the parser scores both interpretations
using the mesh type and subset count. Platform-directed decoding is preferred.

## Header and subset records

The resource begins with:

| Offset | Type | Meaning |
|---:|---|---|
| `0x00` | `uint32` | mesh type |
| `0x04` | `uint16` | unknown |
| `0x06` | `uint8` | subset count |
| `0x07` | variable | first subset record |

Each subset begins with a NUL-terminated Latin-1 name, followed by:

| Relative field | Type | Meaning |
|---|---|---|
| `primitive_count` | `uint32` | triangle count in tested data |
| `vertex_count` | `uint32` | vertices in the subset |
| `index_offset` | `uint32` | first index, not byte offset |
| `vertex_offset` | `uint32` | byte offset into the shared vertex buffer |
| `stride` | `uint8` | bytes per vertex |
| `primitive_type` | `uint8` | `3` for triangle lists; `5` for triangle strips |
| `bones_per_vertex` | `uint8` | influence-layout hint |
| `palette_count` | `uint8` | bone palette entries |
| `palette_count_2` | `uint16` | duplicate count; must agree |
| palette | `uint16[]` | type-1 global bone indices or type-2 global part IDs |

Subset names containing `ZOnly` identify shadow/depth-only geometry in tested
assets and are skipped by default.

## PC normals and tangent frames

**Verified (PC).** Each vertex stores a half-float normal `XYZW` followed by a
half-float tangent `XYZW`, 8 bytes each. All values are little-endian. The
importer reads the normal's `XYZ` and does not import the tangent or either
`W`. Offsets are relative to the start of the vertex:

| Part | Bytes |
|---|---|
| Position | 8 for half-float (6 plus 2), 12 for float32 |
| Skin block, type-1 meshes with a palette | 8, or 16 with more than four influences |
| Optional unknown fields | multiples of 8 |
| Normal, then tangent | 8 + 8 |

The observed normal offsets are 8, 16, 24, and 32 with half-float positions,
and 12, 20, and 28 with float32 positions.

**Implemented:** the parser steps through the vertex in 8-byte units after the
position and skin block. It takes the first field that has unit length in at
least 90% of sampled vertices and is followed by a perpendicular unit field.
With more than four influences the tangent sits further on (bytes 56 or 64 in
tested data), so there any later step is accepted. No name or stride table is
involved.

Evidence, from the unique MeshData resources in the PC level archives
(all LODs, 3,176 resources):

- Shader layouts reached through the maps' surface keys declare field code
  `1032` at a single offset for 2,638 subsets. The parser finds the same
  offset for all 2,638.
- Of 7,172 parsed visible subsets, 7,169 have a normal. The other three are
  undergrowth.
- The median agreement with the geometric face normal is 0.997, which also
  confirms that winding and axis conversion match. Fifteen subsets disagree
  (below -0.1). They are mostly foliage and cables, plus one ammunition
  subset. Their stored values are imported unchanged.

The same offsets also locate the [texture coordinates](#pc-texture-coordinates)
and settle the position encoding. This corrected 21 subsets
in 20 resources, mostly simple low-detail props, that range scoring had read
as float32 and collapsed to near-zero size.

**Unknown:** the meaning of `W` and the optional fields before the normal.

### BF1943 packed normals

**Verified (BF1943 Xbox LIVE).** Normals, tangents, and stored binormals are one
big-endian `uint32` each, vertex format 43 of the
[shader layouts](../shaders-and-materials.md#pc-vertex-layout-records):

| Bits | Component | Divided by |
|---|---|---:|
| 0 to 10 | signed X | 1023 |
| 11 to 21 | signed Y | 1023 |
| 22 to 31 | signed Z | 511 |

**Implemented:** from byte 8 on, the parser looks for two neighboring four-byte fields
that hold unit vectors in all sampled vertices and stand at a right angle in more than
90% of them. The first one is the normal. The declared layouts name the same offset for
536 of 538 checked parts. Of 551 checked subsets, 537 get their stored normals. The rest,
such as meshes with fewer than eight vertices, use Blender's computed normals.

The same rule runs on every big-endian mesh. It is **not** checked on Xbox 360 BC2 or PS3
data.

### Tangent frame

**Verified (PC and BF1943).** This is how the frame in the vertices relates to the UVs. V is
the stored value, which starts at the top of a texture:

- The stored tangent points against rising U, in at least 98% of the parts.
- The binormal points against rising V. Some layouts store it (usage 6). The others store a
  sign (usage 7), and the vertex shader multiplies it with the cross product of tangent
  and normal.
- Both belong to the first UV field of the layout, in at least 95% of the parts.

The importer does not store tangents. Blender calculates its own from the UV map named
above, and the [normal map](../shaders-and-materials.md#normal-maps) is turned to fit.

## PC texture coordinates

The coordinate fields follow the tangent frame, so their offset moves with it.
A fixed offset per stride is wrong for many meshes.

**Verified (PC).** Little-endian half-float pairs of 4 bytes each start at:

| Normal offset `n` | First coordinate field | Reason |
|---|---|---|
| multiple of 8 (8, 16, 24, 32) | `n + 16` | after normal and tangent |
| 4 above a multiple of 8 (12, 20, 28) | `n + 24` | a stored binormal follows the tangent |

Of 6,058 declared layouts checked, 5,805 of the first kind and 249 of the
second follow this rule; 4 do not.

Up to four fields follow each other. Fields a mesh does not use are usually
flat. A type-2 part selector can sit between or after them. Coordinates are
always finite but not small: soldiers use values up to about 100, and other
meshes reach 28,448.

**Implemented (PC).** When the normal is not at byte 8, the importer reads the
fields from there. `bc2_uv_source` is then `pc_tangent_frame`. The layer order
follows how the shaders use the positions:

| Mesh | Order of the fields, first is `UVMap` |
|---|---|
| Static and composite, fourth field used | 2nd, 4th, 3rd, 1st |
| Type-1 vehicles with stride 48, fourth field used | 3rd, 4th, 1st, 2nd |
| Everything else | 1st, 2nd, 3rd, 4th |
| Trees (type 4) | only the first two; other data can follow |

A field that maps no surface never becomes `UVMap` while another one does. Zero
bytes after the part selector are padding and are not read. Meshes with the
normal at byte 8 keep the declarations listed under
[Vertex decoding](#vertex-decoding).

The positions come from the traced texture routes of the PC shader databases.
With four fields, occlusion reads the 2nd, detail the 4th, decals the 3rd, and
normal maps the 1st or 4th. Color reads the 4th, 2nd, or 1st, so the order is a
**heuristic** for the main layer. Materials with a traced route use the exact
byte offset instead.

Evidence, from 4,265 distinct PC meshes compared with 4,448 declared shader
layouts:

| Measurement | Before | Now |
|---|---:|---:|
| Meshes rejected ("PC declared UV channels are invalid") | 15 | 0 |
| Visible subsets decoded | 9,134 | 9,224 |
| `UVMap` is not a declared coordinate, of the subsets with a layout | 1,785 of 8,527 | 10 of 8,617 |
| `UVMap` lies inside the normal or tangent | 1,407 | 0 |
| Some routed coordinate is not decoded | 1,778 | 570 |

`UVMap` became a declared coordinate on 1,971 subsets and stopped being one on
none. Seven subsets lose a coordinate that a shader reads: five use a fifth
field, and two read zero padding. Complete-map import adds such fields from the
shader layout.

Big-endian meshes find their first UV fields with the
[topology-based selection](#vertex-decoding). BF1943 meshes with a shader get the declared
ones added, as described next.

## Choosing the vertex layout

**Implemented for PC and BF1943.** The shader database names the vertex layouts that a
material can be drawn with. They add the UV fields that the mesh alone does not reveal, and
they decide which program describes the mesh.

One material can have several layouts with the same vertex size, because simpler levels of
detail drop a UV map or bones and move the other fields. **Verified:** this is so for 95 of
2,909 pairs of material and size on PC and 27 of 1,058 on BF1943. BF1943 soldiers with 36
bytes per vertex, for example, have their UVs at byte 24 or at byte 32.

The importer compares the layouts with the stored vertices, in this order:

1. The size must match.
2. The normal is at the offset where the parser found it.
3. The part or bone index is at the offset where the parser found it.
4. Most of the declared UV fields hold readable coordinates.

A step in which no layout matches is skipped. If several are left, their UV fields are
combined. Fields that the parser found by itself come first and keep their order.

A UV field must be finite, but its size is not limited: BF1943 buildings use coordinates
from about -99 to 234. Earlier versions refused everything beyond 64.

## Locating the geometry payload

Unknown metadata can follow the subset records. The parser searches for three
integers:

```text
vertex_buffer_size
index_buffer_size
index_format              # 0 = uint16, 1 = uint32
```

A candidate is accepted only when:

```text
index_format in {0, 1}
candidate + 12 + vertex_buffer_size + index_buffer_size == resource_size
```

The search is bounded to at most 1 MiB beyond the parsed subset metadata. This
is a strong structural check but still a heuristic; a writer needs the actual
intermediate metadata schema.

The index buffer follows the vertex buffer and contains platform-endian
`uint16` or `uint32` indices according to `index_format`. Primitive type `3`
is a triangle list and consumes three indices per primitive. Primitive type
`5` is a triangle strip and consumes `primitive_count + 2` indices; winding
alternates and degenerate connector triangles are omitted.

**Verified:** the BF1943 Xbox LIVE sample uses 32-bit indices for reusable
edge-model MeshData and type-5 strips for tree foliage/shadow subsets. These
variants are implemented and covered by synthetic regression fixtures.

## Vertex decoding

The current importer intentionally decodes only the attributes needed for a
usable Blender preview:

- Position starts at byte zero of each vertex.
- Position is either three half-floats (6 bytes) or three floats (12 bytes).
  In automatic mode, PC meshes first use the
  [tangent frame](#pc-normals-and-tangent-frames), whose offset differs by
  encoding. Where that is absent or undecided, finite range, variation, implausible magnitude, and
  extreme axis imbalance are scored over distributed sample vertices.
  Selection is performed once across all subsets sharing a stride in one
  MeshData resource, not independently per subset.
- UV0 is a half-float pair. PC meshes with a moved tangent frame use the
  [fields after it](#pc-texture-coordinates). The rules below cover the other
  meshes: declaration rules, or a stride-aware heuristic whose general scan
  starts at byte 16, or after the tangent frame where that is known.
  Tested preferred offsets include 16, 20, 24, 28, 32, and 36 bytes depending
  on stride. Unknown little-endian type-2 composite declarations use the more
  constrained topology resolver documented below. Big-endian fallback
  candidates are scanned on four-byte boundaries and tested against decoded
  triangle topology: a candidate must give nonzero UV area on at least 25% of
  sampled triangles. This prevents a numerically plausible selector, bone
  field, or repeated part ID from outranking a real texture coordinate.
- Four-value fields that a decoded PC object shader reads are kept as color
  attributes; see [PC vertex values](../shaders-and-materials.md#pc-vertex-values).
- The common retail PC 48-byte static declaration stores
  `R16G16B16A16_FLOAT` inputs at bytes 24 and 32. The inspected vertex shaders
  consume their `.zw` halves as the object and repeating coordinates, while
  the `.xy` halves carry selector/atlas coordinates:

  | Shader route | Byte offset | Blender layer |
  |---|---:|---|
  | `v3.zw -> o8.xy` | 28 | `UVMap` |
  | `v4.zw -> o8.zw` | 36 | `UV1` |
  | `v4.xy -> o9.xy` | 32 | `UV2` |
  | `v3.xy -> o9.zw` | 24 | `UV3` |

  This declaration ordering is verified on Harbour and GasSilo.
  PileBricks and IND_Silo_Medium expose the same four physical fields in
  type-2 declarations with a separate part selector, but topology ranks them
  as `28/24/32/36`; their Blender layer names therefore differ. The table
  applies to meshes with the normal at byte 8. Material
  routing uses physical byte offsets rather than assuming a layer name. The
  importer uses the fixed ordering only when the declared object and
  repeating pairs decode structurally; other legitimate 48-byte declarations
  fall back to per-mesh detection.
- The retail PC stride-48 composite declaration whose repeated part-ID field
  is at byte 36 exposes four half-float shader-coordinate pairs:

  | Vertex input | Byte offset | Blender layer |
  |---|---:|---|
  | `v2.xy` | 24 | `UVMap` |
  | `v2.zw` | 28 | `UV1` |
  | `v3.xy` | 32 | `UV2` |
  | `v5.xy` | 40 | `UV3` |

  The importer identifies this declaration across related type-2 subsets from
  the verified byte-36 part field, including one-part subsets where the field
  offset cannot be inferred independently. Padding at byte 44 is not exposed
  as a coordinate layer. Which layer is a color UV remains shader-specific;
  for AH60 Main, byte 28 is the nondegenerate base-color channel.
- The retail PC MI28 uses a distinct stride-48 composite declaration. Its
  repeated part-ID field is at byte 32, between two packed coordinate inputs:

  | Vertex input | Byte offset | Blender layer |
  |---|---:|---|
  | `v3.xy` | 24 | `UVMap` |
  | `v3.zw` | 28 | `UV1` |
  | `v5.xy` | 36 | `UV2` |
  | `v5.zw` | 40 | `UV3` |

  This layout is **verified on PC retail MI28 LOD0**. The importer propagates
  the declaration identified by multi-part subsets to related one-part
  subsets with the same stride, including `lod0_Windshields_Glass`, where a
  repeated field cannot independently identify byte 32. The stored part
  metadata remains unset for those one-part subsets; only declaration
  selection is inherited.

  Both verified little-endian type-2 declarations above accept every finite
  half-float coordinate. They do not apply the generic `abs(value) <= 64`
  plausibility bound because the repeated part field already identifies the
  declaration structurally. The PC retail
  `Objects/Objects/_MP09/Dam/Dam_Mesh_lod0_data.res` `export_dam_Bars`
  subset uses the byte-32 declaration and contains authored byte-24
  coordinates reaching approximately `-138..138`. A synthetic regression
  retains a value of `150`. The magnitude bound remains in place for
  heuristic coordinate discovery, where it protects against interpreting
  unrelated packed fields as UVs.
- Unknown little-endian PC type-2 composite declarations with the normal at
  byte 8 use an **implemented heuristic**, not a vehicle-name table. Aligned
  half-float pairs are considered from byte 24 through the end of each vertex. The
  inferred repeated part-selector field is excluded. For all related subsets
  sharing the stride, each remaining field is scored by:

  - the fraction of source triangles with nonzero two-dimensional UV area;
  - the fraction of values within the approximately normalized
    `[-0.05, 1.05]` range.

  The highest deterministic score becomes `UVMap`. Adjacent and strongly
  supported physical coordinate fields are retained, up to six channels, and
  the resulting declaration is propagated to related one-part subsets where
  a repeated selector cannot be inferred independently. The subset's
  `part_index_offset` remains unset in that case; declaration propagation
  does not fabricate part metadata.

  This resolves recurring declarations without asset-specific exceptions.
  It is still preview-import evidence, not a safe writer specification:
  topology can identify useful coordinates but cannot establish every shader
  semantic or whether a constant declared field must be written back.
- Every imported subset records the implemented evidence source for its UV
  ordering: fields after the PC tangent frame, verified PC declaration,
  shader-layout candidates, vehicle shader-route candidates, topology
  fallback, stride heuristic, or no decoded coordinate. Blender stores this as
  `bc2_uv_source`; topology-selected
  channels are therefore not indistinguishable from shader/declaration
  evidence.
- Imports with source materials add the UV fields of the
  [matching vertex layouts](#choosing-the-vertex-layout). A complete map uses the
  layouts of all surfaces that share a MeshData path. A verified composite
  part-selector offset is always excluded. A shader route is mapped
  by physical byte offset to the resulting Blender layer. It is implemented
  read evidence, not proof that the union is a
  lossless writer declaration.
- PC type-1 vehicle meshes with stride 48 store the normal at byte 16 and four
  coordinate fields at bytes `32/36/40/44`. Track meshes such as BMD3, M1A2,
  M48, and T-54 leave the last two flat, and their shaders read color and
  normal from byte 32, so that field is `UVMap`. An earlier version put the
  flat byte-40 field first. Vehicle meshes that use all four fields keep the
  order `40/44/32/36`.
- PC type-0 stride-48 vehicle shaders can declare a fifth coordinate at byte
  40 in addition to the common `28/36/32/24` ordering. Vehicle imports retain
  byte 40 when it decodes as a bounded half-float pair. This is required by
  the verified Ka-52 wreck variant, whose normal/detail/mask samples route to
  byte 40. Direct nonvehicle imports without shader-layout context keep the
  four-field declaration; complete-map imports can append additional fields
  supplied by their compiled layouts.
- Two stride-64, byte-48-selector samples show why several physical channels
  are kept:

  | PC retail sample | Imported offset order | Evidence |
  |---|---|---|
  | Zero Fighter LOD0 | 36, 40, 44 | The normal is at byte 12, with a binormal. Pixel shader `401` samples normal, color, and repeated dirt/detail from byte 36. |
  | T90 LOD0 `Main`, `Lights` | 36, 44, 40, 32 | The normal is at byte 16. Pixel shader `94` uses byte 36 for base color, dirt, and generic mask; byte 32 for normal/detail; and byte 40 for symbols. |
  | T90 LOD0 `Glass`, `Wreck` | 32, 36, 40, 44 | The fourth field is flat, and these shaders read color from byte 32. |

  Zero Fighter vertex shader `1107` also consumes the byte-48 part selector.
  On its MainBody and glass subsets, the former byte-24 fallback is
  topologically degenerate while byte 36 is not.
- A retail PC survey parsed all 62 unique vehicle LOD0 MeshData resources in
  the indexed catalog with no failures: 21 type-0, nine type-1, and 32 type-2
  meshes. A separate shader/layout audit resolves every standard layout field
  through explicit widths, including field code `258` as an 8-byte
  two-component input. Representative recurring type-2 families include AH64 at selector
  byte 44 with primary byte 28, M1A2 at selector byte 40 with primary byte 28,
  Zero Fighter and T90 at selector byte 48 with primary byte 36, plus the
  exact AH60 and MI28 declarations above. This is broad parser evidence, not
  proof that every vehicle texture binding uses `UVMap`.
- The implemented little-endian type-1, palette-backed stride-48 skinned
  declaration exposes two half-float coordinate pairs:

  | Mesh byte offset | Blender layer |
  |---:|---|
  | 40 | `UVMap` |
  | 44 | `UV1` |

  This layout is verified structurally on the retail Raven and Parrot LOD0
  meshes and 50 inspected stride-48 character subsets. Raven's byte-40
  `UVMap` has nonzero UV area on all 1,130 triangles. Bytes 24 through 39
  contain packed tangent-frame data; applying the static stride-48
  28/36/32/24 mapping to this skinned layout produces degenerate or `-1..1`
  vector fields instead of texture coordinates. Skinned stride-48 meshes with
  the normal at byte 16, such as the `US_03` head, use bytes `32/36/40/44`.
- Skinned characters with stride 64 usually store the normal at byte 24 and
  four coordinate fields after the tangent. **Verified** for `US_01` from the
  declared layouts and the traced texture routes:

  | Vertex input | Byte offset | Blender layer | Shader use |
  |---|---:|---|---|
  | `v6.xy` | 40 | `UVMap` | color, normal, dirt color |
  | `v6.zw` | 44 | `UV1` | dirt mask, camouflage, cloth detail on some parts |
  | `v7.xy` | 48 | `UV2` | baked character occlusion |
  | `v7.zw` | 52 | `UV3` | declared, no traced use |

  Bytes 24 through 39 are the tangent frame. A constant channel is valid: the
  US head eyelash subset uses one.

  Byte 16 is **not** a coordinate. The layouts declare it as one field of 8
  bytes (code `8`) before the normal, and no traced texture route reads it. Its
  meaning is **unknown**. Earlier versions imported it as `UV1`, which moved
  the real fields one layer back. It also made 15 meshes fail, among them
  the `US_03` and `US_04` LOD0 bodies.
- For tested type-1 skinned layouts with a palette, four byte-sized palette
  indices and four byte weights immediately follow the position declaration.
  Half-float positions use index/weight offsets `8/12`; full-float positions
  use offsets `12/16`.
- When a type-1 subset has `bones_per_vertex > 4`, two four-byte index blocks
  are followed by two four-byte weight blocks. With half-float positions the
  indices are bytes `8..15` and the weights bytes `16..23`. This is
  **verified** on all 34 PC retail subsets that declare eight influences, in
  14 building `MatMask` meshes: every weighted index is inside its palette.
  Their stored weights are not normalized; the first is `255` and others are
  multiples of `64`, which suggests a destruction mask rather than ordinary
  skinning. The importer still normalizes them, so an exporter must keep the
  raw bytes. UV offsets declared for one skin block do not apply here. The
  importer uses the fields after the tangent frame. Without a frame, it
  searches after the weights, skips half vectors with unit length in at least
  90% of sampled vertices, and rejects channels with too little UV-triangle
  area.
- `bones_per_vertex == 1` in that skinned layout still uses the first
  per-vertex palette-index byte. A subset palette can contain multiple rigid
  attachment bones; assigning every such vertex to palette entry zero is
  incorrect.
- Weights are normalized to sum to one. If no usable weights exist, the first
  palette entry receives full weight.
- Type-4 tree meshes also carry palettes with `bones_per_vertex == 1`, but
  they do not use the validated skinned vertex declaration. The parser
  preserves its conservative first-palette-entry fallback instead of treating
  packed static vertex data as a bone index.

The full-float `12/16` layout is verified on BF1943 Xbox weapon MeshData.
Across the supplied package, all 1,209 MeshData resources parse after applying
the index-width, strip-topology, and full-float skin rules. This is importer
evidence, not a guarantee that every Frostbite 1 build uses the same
declarations.

The package-wide parser audit was repeated after adding topology-aware Xbox UV
selection. All 1,209 resources still parsed to the unchanged totals of
2,492,266 vertices and 1,851,115 nondegenerate triangles. Two corrective
samples establish why numeric range and span alone are insufficient:

| BF1943 Xbox sample | Vertex stride | Imported offsets | Structural evidence |
|---|---:|---:|---|
| Japanese infantry LOD0 body | 48 | `32, 36` | Byte 32 has nonzero UV-triangle area; the former byte-16 candidate is topologically degenerate |
| US Corsair LOD0 main frame | 32 | `16, 20` | Byte 16 spans the source atlas with nonzero UV-triangle area; the former byte-24 candidate has zero UV-triangle area |

All four audited Japanese infantry LODs select byte 32 for their primary
coordinate and retain byte 36 on body subsets where it is structurally usable.
All four Corsair LODs select bytes 16 and 20 on their compact main, propeller,
and glass subsets. These are **implemented preview heuristics** backed by
topology and the named visual samples, not
an exporter-safe claim about every big-endian MeshData layout. Meshes with a shader are
checked against its [declared layout](#choosing-the-vertex-layout) as well.

A later Coral Sea audit established semantic use for retained coordinates on
two additional big-endian families. Each coordinate is one four-byte pair of
big-endian binary16 values:

| BF1943 Coral Sea family | Stride | Retained offsets | Verified or implemented routing |
|---|---:|---|---|
| Japanese and US aircraft carriers | 36 | `24, 28, 32` | byte-24 `UVMap`: repeating metal/wood color, normal, US details, and generic mask; byte-28 `UV1`: packed/grayscale AO; byte-32 `UV2`: `colorpick` |
| `wake_1` and `wake_2` shoreline strips | 32 | `24, 28` | byte-24 `UVMap`: normalized `0..1` opaque wake control; byte-28 `UV1`: repeated seabed and foam |

All seven subsets on each carrier retain offsets `24, 28, 32`. The
stride-36 shader-layout record contains code-6 elements at those physical
offsets, and the linked Xenos vertex programs export all three pairs.
Representative pixel-program texture fetches then establish the route shown
above: base/normal/detail use one interpolator, `colorpick` and AO use two
distinct secondary interpolators, and packed AO uses a surface-specific
channel. The layout record alone does not identify the linker's packed
interpolator order. Comparative reconstruction against the source-authored
deck landmarks resolves byte 28 as AO and byte 32 as `colorpick`: this mapping
restores the continuous Japanese wood deck and rising-sun marking plus the US
deck lettering. Routing `colorpick` through byte 28 instead produces the
disproved broad palette bands.

Across the representative Japanese carrier, byte 24 reaches
approximately `-1.68..2.49`, while byte 28 remains approximately
`0.003..0.999` on the large atlas-backed subsets. `US_details_512` uses byte
24 rather than either atlas coordinate.

Both shoreline meshes retain offsets `24, 28`; byte 24 spans `0..1`, while
byte 28 repeats approximately `-7.016..6.965`.

These offsets, compiled fetches, and channels are **verified on the named package** from
the linked layouts, the decoded Xenos programs, and the Japanese and US deck landmarks. The
importer now takes them [from the program](../shaders-and-materials.md#object-shaders) and
has no rule for these meshes.

The seven BF1943 version-117 shader databases also contain 89-byte vertex
layout records linked by 16-byte references from program keys and named mesh
parts. The five level databases contain 44, 55, 61, 55, and 56 records
respectively; 65 layout references are unique across all seven databases.
The stream count is big-endian, while fields inside each retained 89-byte
record are laid out as in the
[PC records](../shaders-and-materials.md#pc-vertex-layout-records). All elements are
decoded. Beyond the PC formats, BF1943 uses these, each 4 bytes wide:

| Format | Type |
|---:|---|
| 13 | four bytes |
| 32 | instance index |
| 39 | packed vector of 10, 10, and 10 bits |
| 43 | [packed vector of 11, 11, and 10 bits](#bf1943-packed-normals) |

A record with any other format is rejected.

### Type-2 composite index streams and part IDs

Retail type-2 composite meshes use two index conventions. A subset whose
maximum index is below its declared vertex count is already local. Otherwise,
the subset can address a shared cumulative vertex stream:

```text
base = min(subset indices)
max(subset indices) - base < vertex_count
vertex byte address += base * stride
Blender face index = source index - base
```

The parser rejects a range that does not fit after rebasing. AH60 begins with
seven shared-stream subsets and later switches to subsets with explicit vertex
offsets and local indices. Across the surveyed retail type-2 LOD0 resources,
24 visible subsets require this correction.

The same type-2 subset palette contains **global composite part IDs**, not
type-1 local skin slots. Part membership is stored per vertex as four repeated
bytes in an aligned declaration field. The byte offset is declaration
dependent: verified stride-32/48/64 samples use offsets 28, 32, 36, 40, 44,
or 48. The implemented inference:

1. scans four-byte-aligned fields;
2. requires all four bytes to agree and the value to belong to the subset
   palette for every vertex;
3. groups identical candidate sequences;
4. chooses the unique sequence with the greatest distinct part coverage,
   preferring exact palette coverage.

A one-entry palette assigns that one part without guessing a field offset.
Triangles must have one part ID across all three vertices; crossing triangles
are rejected rather than duplicated or silently assigned. Per-part output
compacts positions, every retained UV channel, influences, and face indices.

The mesh-set resource names the parts in order. On PC, the first part list in
the resource belongs to LOD0:

| Field | Type | Meaning |
|---|---|---|
| part count | little-endian `uint32` | records that follow |
| per part: unknown | little-endian `uint32` | possibly a name hash |
| per part: name | NUL-terminated ASCII | see below |
| per part: placement | 18 little-endian `float32` | bounds and transform, below |

Names can have prefixes, as in `lod0|Door_Left`, `export|dam`, or
`x|lod1|ruin`. Only the text after the last `|` is the part name. A `lod1|`
prefix does not mean the list belongs to LOD1.

**Verified (PC retail):** on all 275 composite mesh sets, the stored bounds of
each listed part match the part's LOD0 geometry. The importer finds the list
by scanning for a count whose records are all valid; the bytes before it are
not decoded.

Other platforms, and PC data without such a list, use a **heuristic** scan for
ordered `lod0|` names. On PC that scan found no names for 27 of the 275 mesh
sets, and a wrong list for `Humvee_Wrecked`, `AH60_Sp`, and `RustyBoatNew_02`.

For records with decoded placement data, the bytes immediately after the name
terminator are 18 platform-endian `float32` values:

```text
bounds_min[3]
bounds_max[3]
linear_transform[3][3]  # row-major
translation[3]
```

PC records are little-endian; Xbox 360 and PS3 records are big-endian. Part ID
`n` maps to the `n`th record. Geometry remains in its authored local
coordinates and the 3x3 plus translation is applied as the Blender object
matrix. The matrix uses the same Frostbite-to-Blender basis conversion as map
placements, `(x, y, z) -> (x, -z, y)`; only the translation is multiplied by
the configured unit scale.

A survey of 156 retail type-2 LOD0 meshes decoded all 542 visible
palette-bearing subsets without an ambiguous field, and no triangle among
552,570 surveyed triangles crossed a part boundary. Ordered names covered 151
resources. Five resources without recognizable names use stable `Part_###`
fallbacks: MP09 Dam, static A10, static F18, static Su39, and the GMG QLZ
ground mount.

The decoded matrix is the mesh-set bind placement, not evidence of a runtime
pivot or hierarchy. Composite runtime pivots, parent links, state switching,
and animation remain unknown and are not inferred.

PC normals and coordinates are decoded as described in
[PC normals and tangent frames](#pc-normals-and-tangent-frames) and
[PC texture coordinates](#pc-texture-coordinates). Xbox normals,
tangents, colors, morph data, complete shader semantics, and every
vertex declaration variant are not yet decoded generically. Unknown PC
composite coordinate fields are topology-resolved as described above, but
that preview heuristic is not a complete vertex-layout specification and is
not exporter-safe.

### Declaration and DCC interoperability principles

Cross-version import research supports several implementation-agnostic rules,
but it does not supply BC2 numeric identifiers or offsets:

- locate vertex fields through a decoded declaration whenever one is
  available instead of inferring them from stride alone;
- preserve full- and half-float position encodings explicitly;
- retain each declared coordinate channel independently and apply a
  DirectX-to-DCC V conversion exactly once;
- keep tangent-frame and unknown fields separate from texture coordinates;
- for skinned type-1 subsets, treat four byte indices as local palette slots,
  map those slots to global skeleton bones, and normalize four byte weights by
  255;
- do not infer skinning merely because a palette-like field exists; rigid
  type-2 part membership is a separate model.

These principles are format-design guidance, not proof that declarations,
offsets, or object-type meanings transfer between Frostbite revisions. The
BC2 retail samples, shader input declarations, shared-index rebasing, ordered
part names, and bind records documented above remain authoritative.

DCC scale and axis changes are conversion policy, not source-format facts.
They must be derived from BC2 placement, terrain, skeleton, and animation
invariants. Filename-based standard materials likewise cannot replace the
source shader and material graph.

Retail shader declarations correct the earlier offset-24 interpretation for
`Objects/Objects/GasSilo/GasSilo` and
`Objects/Architecture/Industry/IND_Silo_Medium/IND_Silo_Medium`. Their object
maps use byte 28, while byte 36 supplies the tiled cylindrical detail ranges.
Bytes 24 and 32 remain preserved as shader selectors rather than being
discarded or mislabeled as the two color UVs.

The PC `US_01_Body` LOD0 sample verifies the skin block across 10,513
vertices in 13 visible stride-64 subsets. Every four-byte weight tuple sums to
255, every nonzero palette index is in range, 61 of the 147 source skeleton
bones are used, source bone indices range from 1 through 146, and all four UV
channels persist through Blender save/reopen.

The tested MedKit results were:

| Platform | Visual stride | Position representation | Result |
|---|---:|---|---|
| PC | 48 | half-float | 3,378 vertices, 3,130 triangles |
| Xbox 360 | 32 | half-float | geometry and UVs matched PC |

The mesh-wide rule is required by real map assets. Independent subset scoring
misclassified one half-float building-block subset as float data, expanding a
roughly 10 m object to more than 8 km, and misclassified one float bridge
subset as half-floats, expanding a roughly 71 m bridge to more than 100 km.
Shared-stride selection yields coherent bounds for both complete resources.

## Mesh-set resources

`RigidMeshSet`, `SkinnedMeshSet`, `CompositeMeshSet`, and `TreeMeshSet` locate
geometry by asset naming. The catalog looks for `<base>_lod%_data.res`,
prefers LOD0, and prefers a resource in the same FbRB. Composite payloads are
also read for the ordered part names and their 18-float bounds/bind-transform
payloads used by the type-2 split path.

For a direct PC or BF1943 STFS rigid/tree mesh-set import, the implemented
material path looks up only the same-partition DBX descriptor:

```text
Objects/Example/Prop_Mesh.res
Objects/Example/Prop_Mesh.dbx
```

The descriptor's primary mesh instance and `MeshShaderSetAsset` references
supply source surfaces; the persistent shader-key catalog supplies candidate
PC DX11 or BF1943 version-117 databases. This does not decode material
assignments from the mesh-set binary itself. Direct `MeshData` has no
deterministic owning descriptor and therefore remains a geometry import rather
than reverse-searching an arbitrary owner. In the tested PC retail catalog,
120 descriptorless rigid mesh sets were undergrowth; they preserve neutral
subset materials and report the limitation. BF1943 direct material lookup is
limited to the verified `XBOX360_STFS` source family. Xbox BC2 XGD2 and PS3
rigid/tree mesh sets remain geometry-only.

For robust multi-LOD or export support, continue decoding the mesh-set resource
and retain its explicit references, runtime pivots, skeleton linkage, and
material assignments. LOD0 part membership, names, bounds, and bind transforms
are retained, but they are not a decoded runtime hierarchy.

Direct BF1943 `SkinnedMeshSet` import uses the same skeleton and material path
as PC. All 42 skinned sets of the verified package import with an armature, 36
of them with source images. Xbox BC2 and PS3 skinned sets stay geometry-only.

The PC and BF1943 character path obtains the skeleton reference from the
matching DBX `Render.SkinnedMeshAsset` descriptor rather than decoding the
`SkinnedMeshSet` payload itself. The same descriptor's first `ShaderSets`
entry supplies the default surface table; normalized longest-name matching
assigns those surfaces to visible LOD0 subsets. See
[Granny characters and animation](granny-animation.md) and
[Shaders and materials](../shaders-and-materials.md).

## Vehicle track component instances

**Verified on PC retail BMD3, M1A2, and T90, and on the BF1943 M4 Sherman and Type 97
Chi-Ha. Implemented for `TrackComponentData` in high-level vehicle imports.**

Tracked vehicles do not store one already-assembled two-sided track mesh. Two
instances in the nested `VehicleEntityData.Components` graph reference the
same skinned mesh and skeleton:

```text
VehicleEntityData
  Components[] -> VehicleComponentData
    Components[] -> TrackComponentData
      Name
      Transform
      Mesh -> Render.SkinnedMeshAsset
      Skeleton -> GrannyModel
      ScrollFactor
```

The PC binary DBX numeric words are big-endian. `Transform` contains 16
`float32` words in column-major order; zero-based words 12, 13, and 14 are
translation X, Y, and Z. Placement uses the upper-left 3x3 and this
translation, converts `(x, y, z)` to Blender `(x, -z, y)`, and scales only the
translation. The unused fourth row is not treated as placement data. This is
important for T90, where the typed DBX renderer exposes non-finite marker
words as their integer fallback value.

| Vehicle | Instance | Source translation `(x, y, z)` |
|---|---|---|
| BMD3 | `Track Right` | `(-1.567699, 0.002113, -0.009618)` |
| BMD3 | `Track Left` | `(1.567699, 0.002113, -0.009618)` |
| M1A2 | unnamed instance 1 | `(-1.628634, -0.050659, -0.091767)` |
| M1A2 | unnamed instance 2 | `(1.613156, -0.063159, -0.091767)` |
| T90 | `Track Right` | `(-1.629941, 1.023512, -0.025497)` |
| T90 | `Track Left` | `(1.612939, 1.023512, -0.025497)` |
| BF1943 M4 Sherman | `Right Track` | `(-1.0, 0.0, 0.08)` |
| BF1943 M4 Sherman | `Left Track` | `(1.0, 0.0, 0.08)` |
| BF1943 Type 97 Chi-Ha | `Track Right` | `(-1.0, 0.0, 0.04)` |
| BF1943 Type 97 Chi-Ha | `Track Left` | `(1.0, 0.0, 0.04)` |

The asymmetry in the M1A2 values is direct evidence that a preview importer
must preserve both source instances rather than mirror one side or apply a
vehicle-name offset. The immediate chassis parent has an identity transform
in all three verified samples.

The importer creates one local source-backed armature per track instance,
binds a fresh instance of the shared skinned geometry, and applies the exact
component transform to that armature. BMD3's track resource has one LOD0
subset with 1,138 vertices and 1,096 triangles; its referenced skeleton has
eight bones. Component GUID, type, full 16-word transform, mesh path, and
skeleton path are retained as Blender metadata.

This does not reconstruct track motion. `ScrollFactor`, wheel-component
physics, runtime bone driving, and non-identity ancestor-transform composition
remain unsupported. Directly importing `BMD3Tracks_Mesh.res` correctly imports
one focused mesh component; only the high-level BMD3 entity supplies the two
vehicle instances and their placement. Export code must retain the two DBX
component records and their references rather than deriving them from the
mesh resource.

## WaterMesh

WaterMesh uses platform byte order: little-endian on PC and big-endian on Xbox
360. The implemented layout is:

| Location | Type | Meaning |
|---|---|---|
| start | `uint32` | body count |
| per body | `uint32` | vertex count |
| next | `float32[vertex_count][3]` | positions |
| next | `uint32` | index count |
| next | `uint32[index_count]` | triangle-list indices local to this body |

The index count must be divisible by three, every index must be below its
body's vertex count, and the final body must consume the resource exactly.
Multiple bodies are joined with rebased indices. Empty bodies are valid.

The verified Xbox 360 `MP_001` resource is 18,996 bytes: one body, 569
vertices, and 3,039 indices forming 1,013 triangles. The 32-bit interpretation
references all 569 vertices and consumes the payload exactly. The former
16-bit interpretation happened to produce 1,013 malformed triangles, but
referenced only vertices `0..306` and silently left 6,078 bytes unread, which
removed the harbor water from the imported topology. The same body/u32-index
layout is independently corroborated for all 36 PC terrain bundles by
[`bfbc2core/water.py`](https://github.com/mathewsbinny/bfbc2-tool-suite/blob/main/core/bfbc2core/water.py).

The current importer has no water UV or exact material decoding.

## Blender coordinate conversion

Frostbite mesh coordinates are treated as Y-up. With the default conversion:

```text
(x, y, z) -> (x, -z, y)
```

This is a rotation into Blender Z-up space. The optional unit scale is applied
at the same time. UV V is independently flipped by default to convert DirectX
texture orientation. This UV conversion is separate from placement transforms;
the importer does not reflect object matrices to change texture orientation.

## Complete-map mesh assembly

For whole-map import, visible MeshData subsets are combined into one Blender
mesh:

- subset vertex ranges are concatenated;
- triangle indices are offset into the combined vertex range;
- one material slot and polygon material index are retained per subset;
- available UV channels become Blender `UVMap`, `UV1`, `UV2`, and `UV3` in
  source declaration order;
- a MeshData resource is parsed only once;
- a Blender mesh datablock is created per geometry/shader-set variant;
- every placement of that variant links the same datablock.

The verified `MP_001` set contains 178 unique LOD0 MeshData resources and 211
geometry/material variants for 5,380 placed objects. All resources parse, with
observed strides of 32, 48, 64, 68, 72, and 76 bytes. Of their 430 visible
subsets, 229 use the common 28/36/32/24 static declaration; other subsets
retain their distinct detected or declaration-backed layouts.

In the common static layered permutation, identified OcRGB object bindings
use `UVMap` at byte 28 and repeating details use `UV1` at byte 36. Binding
routing remains shader-specific for other declarations.

This is Blender instancing, not reconstruction of Frostbite runtime culling or
destruction systems. See [Levels and complete maps](levels-and-maps.md).

## Native writer cross-check

The supplied BC2-oriented C++ tool includes a PC-style FBX-to-MeshData and
mesh-set writer. Unlike later-engine import-only references, it corroborates several
Frostbite 1 structures directly:

- four count-prefixed byte arrays between subset metadata and geometry sizes;
- 89-byte shader-database vertex-declaration records selected through mesh
  reference GUIDs;
- declaration words containing an element code and byte offset;
- little-endian `uint16` triangle indices;
- rigid, composite, and tree mesh-set records with part names, hashes, bounds,
  and transforms.

A **Verified (PC retail)** sample of 60 `MP_001` MeshData resources had all
four byte arrays end exactly at the geometry-size triplet. Five composite
resources matched the reference part hash for all 48 decoded parts. Two local
PC shader-database samples linked every surveyed mesh-reference GUID to an
89-byte record; the larger sample contained 61 generic declarations, of which
11 used element codes unknown to the external writer. Only 24 of 50 fully
recognized declarations filled the complete stride, making trailing padding
or unknown data an explicit preservation requirement.

The writer is not safe to adapt directly. It is host-little-endian, leaves
skinned generation unfinished, writes weights through an unsupported path,
does not enforce the 16-bit index limit, zeroes unknown declaration fields,
forces tangent/default signs, and replaces composite rotations with identity.
It also maps FBX control points to output vertices while selecting UVs and
normals from one polygon corner, so loop-specific seams require a separate
vertex-expansion pass. See the
[PC mesh writer evidence](../import-export-design.md#pc-mesh-writer-evidence).

## Writer requirements

A safe MeshData writer needs more than the current preview model:

- preserve unknown header and inter-buffer metadata;
- preserve the four count-prefixed subset-order arrays;
- preserve the raw declaration record, GUID, element offsets, and stride
  padding, or explicitly regenerate the complete declaration;
- retain all attributes and original quantization;
- preserve subset order, names, Z-only subsets, palettes, and mesh-set links;
- expand Blender loop/corner data when UVs, normals, tangents, materials, or
  weights require distinct output vertices;
- confirm alignment and offset units for every target platform;
- verify triangle winding and tangent handedness after coordinate and UV
  conversion;
- enforce the 16-bit index limit or reproduce the game's subset splitting.

Round-trip tests should compare untouched resources byte-for-byte before any
semantic editing is attempted.

See [`mesh.py`](../../bc2_frostbite_importer/core/mesh.py).
