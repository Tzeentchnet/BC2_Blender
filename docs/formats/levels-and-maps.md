# Levels and complete-map assembly

## Scope

The implemented whole-map path targets both the **PC retail** build and the
verified **Battlefield 1943 Xbox LIVE** package. PC resolver, MeshData,
material, and terrain-material-map coverage has been audited across all 33
discovered level/terrain archive pairs. Four maps pass Blender import, save,
and reopen: `MP_001`, `MP_005`, `MP_007`, and `SP_04`. All five BF1943 level graphs resolve, and
representative one-tile and 13-tile maps pass Blender construction and
save/reopen validation.

Both paths import the verified static visual foundation:

- direct blueprint placements;
- Forest, Middlegrowth, Rigid, and Static compact model groups;
- all indexed terrain heightfields;
- the level WaterMesh;
- on PC, the sun, ambient light, and sky of the state the map starts in; see
  [Weather, sun, and sky](weather.md);
- PC mesh surface sets and texture bindings from the level DX11 shader
  database;
- BF1943 mesh surface keys and texture bindings from the level version-117
  Xbox shader database.

Dynamic game logic, effects, weather changes, collision, AI, destruction state, audio,
and runtime culling are not reconstructed as Blender scene behavior.

BF1943 material reconstruction is intentionally narrower than PC. Its
per-level `Dx9ShaderDatabase` supplies verified material keys, source binding
values, and texture paths. Complete-map import uses those records and reports
`unsupported_xbox_shader_bytecode` because compiled Xenos arithmetic,
reflected parameter names/dimensions, physical UV routing, and exact channel
semantics remain unknown. Geometry, placement transforms, terrain,
physical-material maps, water, material identity, and texture selection are
source-backed; Blender role assignment and node arithmetic remain preview
heuristics and are not exporter-safe.

Composite membership is independently verified from BC2 retail data, but it
remains mesh-local. It does not establish a level placement matrix, compact
group, blueprint, instance record, runtime parent, or pivot.

## BF1943 archive and map evidence

**Verified sample scope:** one extensionless BF1943 Xbox LIVE package. The
source kind is `XBOX360_STFS`; Xbox BC2 XGD2 whole-map behavior has not been
verified and remains disabled.

For a selected BF1943 map, preparation materializes and indexes:

```text
Dist/xenon/levels/<level>/reduced-level-00.fbrb
Dist/xenon/levels/<level>/terrain-00.fbrb
Dist/xenon/levels/levels-common-00.fbrb
```

Discovery requires both the per-level `reduced-level-00.fbrb` and
`terrain-00.fbrb`. Each root DBX is `Levels/<LEVEL>.dbx` with primary type
`GameSharedResources.LevelData`, so the same semantic placement resolver is
used after source-specific archive selection.

| BF1943 level | Placements | Mesh/material variants | Heightfields |
|---|---:|---:|---:|
| `CORAL_SEA` | 2,889 | 29 | 1 |
| `GUADAL_CANAL` | 5,265 | 103 | 13 |
| `IWO_JIMA_S` | 3,672 | 111 | 13 |
| `WAKE_ISLAND_S` | 4,328 | 98 | 1 |
| `WAKE_ISLAND_TUTORIAL` | 4,419 | 101 | 1 |

All five graphs also resolve one terrain material map and one WaterMesh.
These are structural resolver results, not five claims of visual parity.

Two Blender 5.2.2 factory-startup runs used 128-edge terrain previews and
**Materials and Textures**, then saved and reopened the scenes:

| BF1943 validation scene | Placements | Linked mesh variants | Terrain tiles | Water | Source materials | Source images |
|---|---:|---:|---:|---:|---:|---:|
| `CORAL_SEA` | 2,889 | 29 | 1 | 1 | 71 | 90 |
| `IWO_JIMA_S` | 3,672 | 111 | 13 | 1 | 263 | 210 |

The Coral Sea result used 28 unique MeshData paths; Iwo Jima used 109.
Collection membership, linked mesh reuse, nonempty terrain/water geometry,
material binding metadata, file-backed source images, diagnostics, and
persistence after reopen were checked. Iwo Jima retains one
`missing_surface_shaders` source limitation; its two subsets are
[matched by name](#direct-placement-chain). Both scenes retain the explicit
`unsupported_xbox_shader_bytecode` diagnostic and two texture failures, one
with format code `5` and one with code `13`. The reduced terrain setting validates scene construction and tile
placement, not full-resolution terrain fidelity. See
[Shaders and materials](../shaders-and-materials.md#bf1943-map-material-coverage)
for all-five-map key and binding coverage.

## Modular entity assembly versus map placement

High-level soldier and vehicle DBX imports are separate from complete-map
placement resolution. They follow deterministic asset links but do not search
a level graph for transforms.

Character assembly uses:

```text
GameSharedResources.SoldierEntityData
  Meshes3p[]
    Mesh -> Render.SkinnedMeshAsset
    MeshShaderSet -> optional component override
    RandomGroup -> required/optional grouping metadata
```

Each linked component resolves its own LOD0 MeshData and materials. The
importer requires every module to reference the same skeleton, creates that
armature once, and binds body, head, and headgear to it. All modules remain
visible; `RandomGroup` is preserved as collection metadata for user-controlled
mix-and-match rather than interpreted as a runtime randomizer.

Vehicle assembly uses:

```text
GameSharedResources.VehicleEntityData
  Mesh -> Render.CompositeMeshAsset
  Components[] -> nested vehicle components
    HealthStates[] -> Health + MeshName
    LowRpmModel/HighRpmModel -> MeshName
    TrackComponentData
      Transform
      Mesh -> Render.SkinnedMeshAsset
      Skeleton -> GrannyModel
```

The composite LOD0 is split using verified type-2 global part IDs and ordered
mesh-set part records. Each record supplies local bounds and a 3x3 plus
translation bind transform, which places authored local geometry into the
retail vehicle bind pose. Nested DBX health states mark the highest-health
named mesh as the default and lower-health named meshes as damaged;
low-/high-RPM records keep the static rotor visible and the blurred alternative
hidden. Explicit destroyed/damaged names provide a conservative fallback for
components whose state graph names only the destruction mesh. `Wreck` must
occur at least twice in one name to trigger that fallback; a single occurrence
often identifies a destructible vehicle section rather than destroyed
geometry.

On verified PC BMD3, M1A2, and T90 entities, the nested graph also contains two
`TrackComponentData` instances. Both instances reference one shared track mesh
and skeleton but retain distinct component GUIDs and transforms. High-level
vehicle import preserves both records, creates one source-backed local track
armature per instance, and applies each exact transform. No side, reflection,
or vehicle-specific offset is inferred. The immediate chassis parent is
identity in the three verified samples; composition through an unverified
non-identity ancestor remains unsupported.

Non-default collections are preserved with their source transforms and
metadata but hidden in both viewport and render. This creates an editable
retail-like default assembly, not a complete runtime vehicle rig. The local
track armatures come directly from explicit source skeleton references, but
track scrolling/wheel driving, runtime pivots, parent links, automatic damage
switching, rotor animation, and destruction animation remain unknown and are
not synthesized. Geometry objects are also checked
independently after part splitting: a source, object, or mesh name containing
at least two case-insensitive `Wreck` occurrences is hidden in the viewport
and render even if its part ID places the fragment in an otherwise healthy
collection. Occurrences are counted within each individual name rather than
summed across duplicate metadata names. A single occurrence does not trigger
object- or collection-level hiding by name. A collection can still be hidden
by an independently decoded damage or alternate state.

Selecting a high-level entity `.dbx` invokes these assembly paths. By default,
selecting a vehicle `CompositeMeshSet` whose virtual path ends in `_Mesh.res`
also tries one deterministic candidate: the same-folder path with `_Mesh.res`
replaced by `.dbx`. The importer promotes the selection to a complete vehicle
assembly only when that DBX resolves as `VehicleEntityData` and its primary
vehicle component references the exact selected mesh path. Missing,
nonvehicle, or nonmatching candidates leave the selection as a focused mesh
import. Malformed matching DBX data fails explicitly rather than silently
falling back.

This implemented rule is naming- and structure-based, not an arbitrary
reverse-reference search. It is verified on PC retail `T90_Mesh.res`, whose
promotion imports both `TrackComponentData` instances. Selecting
`T90Tracks_Mesh.res` remains focused because `T90Tracks.dbx` is absent.
**Import linked vehicle assembly** defaults on in both session settings and
Add-on Preferences; disabling it restores focused direct
`CompositeMeshSet` behavior. Other DBX documents still open as XML Text
datablocks. Character mesh sets remain focused because a body mesh can
participate in multiple normal or upgraded soldier entities.

## Research: PC building destruction assemblies

**Verified scope:** PC retail `MP_001` level and `mp_common` archives. A survey
of `Objects/Buildings` found 37 DBX documents with part components, including
standalone subcomponents. This is not a survey of the whole game or evidence
for Xbox 360 behavior.

The PC `IND_Warehouse` blueprint, used by 21 direct `MP_001` placements,
contains an authored destruction graph:

```text
Entity.ObjectBlueprint.Object
  -> GameSharedResources.StaticModelEntityData
       Mesh -> Render.CompositeMeshAsset -> CompositeMeshSet and LOD0 MeshData
       Components[] -> GameSharedResources.PartComponentData
         HealthStates[] -> GameSharedResources.HealthStateData
           Health, MeshName, Effects[]
       PartLinks[] -> GameSharedResources.PartLinkData
```

In this sample, the component array has 57 parts and the part-link array has
112 links. Both endpoint indices on every link match the corresponding
component names in `Components[]`, for 224 of 224 endpoints. These component
indices are not the global mesh part IDs. State `MeshName` values instead
match ordered mesh-set part names case-insensitively.

| PC building sample | Components | Distinct named mesh swaps | Empty lowest-health mesh names | Single-state parts |
|---|---:|---:|---:|---:|
| `IND_Warehouse` | 57 | 20 | 36 | 1 |
| `House_09_15x12` | 21 | 20 | 0 | 1 |
| `IND_SmallFactory` | 107 | 0 | 106 | 1 |

For the warehouse, all 77 named health-state meshes match the 77 LOD0
mesh-set records and have triangles in the decoded type-2 MeshData. All seven
visible subsets split into valid part IDs, with no out-of-range IDs or
unmatched named states. All 77 recorded bind transforms are identity in
this particular sample; other buildings must not be assumed to share that
property. The separate `House_09_15x12` and `IND_SmallFactory` samples also
matched all their named states to parts with triangles.

For example, warehouse `RoofPart_4` names `RoofPart_4` at health `100` and
`RoofPart_4_dest` at health `0`. The latter state references smoke and metal
debris effects. Other components instead have an empty `MeshName` at health
`0`; a preview can represent those states as no mesh, rather than inventing a
replacement. The single `ruin` component has only one named state, at health
`0`. The other highest thresholds are `1` for 18 parts and `100` for 38 parts;
do not assume that `100` is the universal healthy threshold or that `0` alone
means a mesh is hidden.

**Prototype validation:** a local Blender 5.2.2 scene was assembled from one
actual `MP_001` warehouse placement. It was saved and reopened with separate
highest-health and lowest-health views, and an individual-state view containing
all 113 health-state collections. Switching one named swap and one empty
state was checked after reopening. This is an analytical preview, not a
shipped importer feature or proof that all lowest-health states can occur
simultaneously in game. It uses neutral materials and does not recreate
particle timing, physics, or collapse behavior.

The prototype applies each mesh-set bind transform before the level placement:
`world = level_placement @ part_bind @ vertex`, with the existing
Frostbite-to-Blender basis conversion. The warehouse's sampled bind transforms
are identity; its level placement includes rotation and translation. Mesh-set
part records contain 18 little-endian `float32` values immediately after the
NUL-terminated LOD part name, as detailed in [Meshes](meshes.md). The DBX
fields above are semantic fields in a variable-length element stream, not
fixed-offset structures. DBX numeric arrays use big-endian elements of their
encoded width; the current reader does not preserve the exact raw type and
width of each decoded health value.

**Unknown:** runtime threshold comparison, the initial visibility of
single-state parts, the meaning and timing of whole-building collapse,
part-link propagation, spawned physics, effect timing, and Xbox 360
equivalence. The importer shows single-state parts in every state. The warehouse
stores `DestroyRuinPartPercentage = 75` and
`ManyPartsDestroyedPercentage = 80`, but their runtime semantics are not
established. Effects referenced by a health state corroborate a relationship
between damage and effects; they do not prove that particles conceal a
transition. These previews are not an exporter-safe destruction specification.

### Destruction states

**Implemented:** a map, and a directly imported building or prop, can show
its destructible objects in one of three states. Each entry of the blueprint
entity's `Components[]`, including nested components, shows one of its own
health states:

| Destruction state | Health state shown for each component |
|---|---|
| Intact (default) | The highest `Health` |
| Damaged | The lowest `Health` that still names a mesh |
| Destroyed | The lowest `Health`, which often has no mesh |

The three choices are **heuristic** presets. Nothing in the data says that a
whole object is ever in one of them, and the game changes each component
separately.

`MeshName` is matched case-insensitively to the ordered
[mesh-set part names](meshes.md). A part stays visible if any component shows
it. A component with a single state always shows that state, and a part that no
state names always stays. The rule applies to any composite with health states,
not only buildings.

A name that matches no part never hides anything in its place. The component
shows its nearest healthier state that does match, and the mesh is reported as
`destroyed_part_names_unmatched`. Rigid and skinned meshes have no separate
parts, so their health states cannot be matched. They stay whole, and are
reported as `destruction_state_unsupported` when the chosen state would have
changed them.

Compact model groups have no component graph in the sampled levels. For a
grouped `<Object>_Mesh`, the importer reads the sibling blueprint
`<Object>.dbx` and uses its health states only when exactly one entity there
has the same `Mesh` reference. Otherwise the grouped object keeps every part.
All 947 grouped composite placements in `MP_001` and 1,005 in `MP_006` had one
such entity. Direct imports of an `<Object>_Mesh.res` use the same sibling
rule. Vehicles are excluded and keep their
[assembly rules](#modular-entity-assembly-versus-map-placement).

**Verified (PC retail):** the rule was run on all 33 PC maps. Totals count each
map's mesh variants once, not each placement.

| | Intact | Damaged | Destroyed |
|---|---:|---:|---:|
| Composite variants with hidden parts, of 1,962 | 823 | 823 | 1,962 |
| Their LOD0 triangles, of 5,344,485 | 4,689,204 | 4,371,576 | 2,272,892 |
| Variants left without triangles | 0 | 0 | 425 |
| Unmatched part names | 0 | 0 | 0 |
| Rigid or skinned variants that stay whole | - | 20 | 1,123 |

The last row matters for **Destroyed**: 16,124 placements, mostly small
single-piece props, stay whole. Of the 2,292 components surveyed, most have
one mesh and an empty lowest state, so **Damaged** leaves them whole too. No
component has two states with the same `Health`. How the states look has not
been compared with the game.

In maps, hidden parts are **omitted** from the mesh and listed in its
`bc2_hidden_parts` property. A fully destroyed object keeps its placement with
an empty mesh. Reimport to change the state, or set **Composite Visibility**
to **Show All Imported Parts** to keep every part. A direct import keeps the
hidden parts in hidden collections. The map or root collection records the
choice in `bc2_destruction_state`. The same rule runs for BF1943 maps but has
not been checked on BF1943 media.

## Required PC archives

A PC level is offered in the add-on's map picker when the MSI archive catalog
contains both `Dist/win32/levels/<name>/level-00.fbrb` and
`terrain-00.fbrb`. Names ending in `_common` are left out: `mp2_common` and
`nam_common` have such a pair in an installed game but are shared assets without
a level document. This implemented discovery rule found 33 candidates on the
validated retail disc without extracting their FbRB contents. Discovery alone
is only a selection heuristic; the separate all-map audit described below is
the evidence that the current resolver/material path completes on this sample.

A multiplayer level is not self-contained. `MP_001` requires these indexed
archives:

```text
Dist/win32/levels/mp_001/level-00.fbrb
Dist/win32/levels/mp_001/terrain-00.fbrb
Dist/win32/levels/mp_common/level-00.fbrb
```

The shared `mp_common` archive is required for common blueprints, meshes, and
textures. For the tested disc it is about 300 MB and contains 15,861 active
assets. Level-specific archives alone resolve only 831 direct placement
occurrences; including `mp_common` resolves all verified static visuals.

Single-player levels additionally stage
`Dist/win32/levels/sp_common/level-00.fbrb` before `mp_common`. This is an
implemented archive-family rule and prevents a fresh single-player map import
from depending on a previous **Index All** operation. Both common archives
remain available because single-player graphs can use shared multiplayer
resources.

Game-mode names do not necessarily name a distinct terrain family. The
resolved `TerrainMaterialMap` path is authoritative for terrain shader lookup:
for example, `MP_001SR` references
`Terrains/mp_001/MP_001-MaterialMap.res`, so its material-key prefix is
`terrains/mp_001/mp_001/`, not `terrains/mp_001sr/mp_001sr/`. CQ, GR, SDM,
and SR variants are handled by this source path rather than a hard-coded
variant-name table.

All three tested map archives have gzip-compressed FbRB payloads. Seeking an
entry inside such a stream otherwise requires inflating from byte zero for
every read. Whole-map preparation therefore materializes each decompressed
payload once in the source-fingerprint cache and performs later resource reads
as direct bounded seeks.

For `MP_001`, the three decompressed payloads total about 730 MB:

| Archive | Decompressed payload |
|---|---:|
| level | 136,168,592 bytes |
| terrain | 5,691,061 bytes |
| `mp_common` | 587,886,688 bytes |

The repository also caches parsed FbRB metadata per archive while it remains
open. Both caches are disposable derivatives of the source ISO.

## Main level document

The entry point is:

```text
Levels/<LEVEL_NAME>.dbx
```

For `MP_001`, the primary `LevelData` instance has 3,344 local object
references. Every local reference resolves. Of these, 2,485 are
`Entity.ReferenceObjectData` instances.

### Direct placement chain

```text
LevelData.Objects
  -> Entity.ReferenceObjectData
  -> ReferencedObject external path/GUID
  -> Entity.ObjectBlueprint.Object
  -> Static/Dynamic/Rigid/Ladder model entity
  -> Mesh external path/GUID
  -> Render mesh partition
  -> LOD0 MeshData
```

The direct path produces:

| Outcome | Count |
|---|---:|
| Visual placements | 2,461 |
| Nonvisual effect/weather references | 24 |
| Unique referenced blueprint partitions | 144 |
| Unique direct mesh references | 131 |

The 24 nonvisual references are reported in import diagnostics rather than
represented by success-shaped placeholder meshes.

**Implemented:** a placement, blueprint, mesh, or shader set that cannot be read
leaves out only what depends on it, with one entry per reference in the
diagnostics. A group member without a readable mesh is skipped, and the members
after it keep their own transforms. A group whose counts do not agree is left
out as a whole, because its transforms can no longer be assigned. Unreadable
terrain, water, or weather is left out in the same way. The import fails when
the level document itself cannot be read or when nothing at all could be
created. The [user guide](../user-guide.md#map-diagnostics) lists the
codes.

An entity or placement can provide a `MeshShaderSet` override. That override is
part of the resolved mesh-variant key because identical geometry can use
different surface sets. A tested override can be sparse rather than a complete
replacement: the resolver starts with the mesh's default shader set and
replaces surfaces whose normalized names occur in the selected override,
preserving unmatched defaults. Override-only names are appended.

`IND_SmallFactory` demonstrates why this matters. Its placement override
contains only three `cheap_metal` LOD variants, while the default set supplies
Glass, Template, Wall, Metal Light, grate, Wood, Metal Diamond, Concrete,
Ground, Corrugated Metal, and their LOD variants. Replacing the default set
left eight of eleven visible LOD0 subsets magenta. Merging the sparse override
resolves all eleven while retaining the intended metal substitutions.

**Verified and implemented:** the default set, which is the first `ShaderSets[]`
entry of the mesh, can be in another DBX partition. A reference with a path is
read from that partition, and a bare GUID from the mesh's own document.
`Boulder_10` to `Boulder_17` in BF1943 name `Boulder_10/Boulder_Ryss` as their
default, which maps `BoulderBeachHead` to `Boulder_wake`. The two Wake Island maps
place these meshes without an override, 139 times each, and their shader databases
hold the exact key of each mesh. `CORAL_SEA`, `GUADAL_CANAL`, and `IWO_JIMA_S`
override the set. No placed mesh changed its surfaces on those three maps or on
the 74 maps of an installed PC game. A default set that cannot be read is reported
as `shader_set_unresolved`; the mesh and any override are kept.

**Heuristic, BF1943 only:** `Gascylinder_large` and `Gascylinder_small` on the Wake
Island maps, and `Gascylinder_small` on `IWO_JIMA_S`, have empty `ShaderSets[]` and
`SurfaceShaders[]` arrays. The shader database of each map has two keys that start
with the exact mesh name, and their last names, such as `Gascylinder_large_metal`,
end the names of the two subsets. For a mesh without any surface, the importer
takes the keys with its exact mesh name and assigns a subset only when its name
ends with the last name of one key; the longest name wins, and a tie or no match
leaves the subset magenta. The match is recorded as `database_name`, and
`missing_surface_shaders` is still reported, because nothing in the descriptor
confirms the link. These keys bind normal, mask, occlusion, and decal textures but
no color texture, so the cylinders are neutral gray. An exporter must not treat
the assignment as source data.

## Compact model groups

Four level entity types store many placements compactly:

| Entity type | Member types | Placements |
|---|---:|---:|
| `GameSharedResources.ForestEntityData` | 6 | 878 |
| `GameSharedResources.MiddlegrowthModelGroupEntityData` | 3 | 390 |
| `GameSharedResources.RigidModelGroupEntityData` | 2 | 97 |
| `GameSharedResources.StaticModelGroupEntityData` | 39 | 1,554 |
| **Total** | **50** | **2,919** |

The level DBX stores member definitions and `SpawnDatas`. A related external
Composite Havok DBX stores parallel arrays:

```text
Transforms
Assets
Enums
```

The verified ordering rule is:

1. Iterate `MemberDatas` in serialized DBX order.
2. For each member, iterate its `SpawnDatas` in serialized order.
3. Pair that flattened spawn with the same-index Havok transform, asset, and
   enumeration.

Across all four tested groups, the flattened DBX enumeration sequence exactly
matches the Havok `Enums` array. Transform, asset, and enumeration counts also
match the spawn count. The resolver rejects a mismatch instead of guessing.
Enumerations are unique and cover 1 through 2,919, but each individual group's
serialized order is not necessarily numerically sorted.

## Placement transforms

**Verified (PC retail):** all placements in the 33 PC maps have axis scales
between 0.1 and 10. Transform words must be read as big-endian `float32`. The
generic DBX text shows very small floats as large integers, which once
stretched 56 placements across eight maps by up to about 190,000 times. See
[numeric arrays](terrain-and-dbx.md#numeric-values-in-float-fields).

A placement transform is a 16-value column-major numeric DBX field. Its source
matrix is reconstructed as:

```text
| value[0]  value[4]  value[8]   value[12] |
| value[1]  value[5]  value[9]   value[13] |
| value[2]  value[6]  value[10]  value[14] |
| value[3]  value[7]  value[11]  value[15] |
```

The source translation is therefore
`(value[12], value[13], value[14])`. Earlier importer versions exchanged X and
Z in both the basis and translation. Serialized identity then became a
negative-determinant reflection, mirroring readable texture content and
placing objects at the wrong terrain coordinate.

The default Y-up to Blender Z-up conversion applies:

```text
(x, y, z) -> (x, -z, y)
```

to both the basis and translation. It is a proper rotation with determinant
`+1`; it does not reflect the source. The complete-map regression verifies
positive world-matrix determinants for the reported GasSilo, Silo, and
SmallFactory placements.

TerrainHeightfield bounds and WaterMesh vertices are already serialized in the
same level coordinate frame as visual placements. `MP_001` also serializes a
terrain entity translation of approximately `(0, -89.2776, 0)`, but applying
that value moved terrain and water down a second time. The importer therefore
retains the converted source translation as custom metadata and deliberately
does not apply it to either geometry type.

This is validated geometrically rather than by an arbitrary corrective offset:
after import, all 878 forest placement origins have terrain hits and their
median vertical difference is approximately `-0.02` Blender units. Applying the
serialized translation would leave terrain about 89 units too low.
Water remains at its source elevation, approximately `130.5..133.25`.

Three targeted placement origins now agree with the full-resolution central
heightfield within one meter:

| Enumeration | Asset | Vertical offset |
|---:|---|---:|
| 4,419 | GasSilo | approximately `-0.44` |
| 4,808 | IND_Silo_Medium | approximately `+0.07` |
| 5,777 | IND_SmallFactory | approximately `+0.15` |

## Retail-wide structural and material audit

**Verified sample scope:** one PC retail disc. The audit indexes the archives
selected by the runtime map-preparation policy, resolves every discovered
level graph, parses each unique LOD0 MeshData/material variant, checks all
assigned surface keys and texture references, and parses every terrain
material map.

| Measurement | Result |
|---|---:|
| Completed level/terrain pairs | 33 of 33 |
| Serialized placements | 192,022 |
| Mesh/material variants | 6,508 |
| Unique MeshData paths parsed | 1,194 |
| Assigned visible subsets | 14,553 |
| Exact shader-key resolutions | 14,553 |
| Texture bindings / missing indexed textures | 61,352 / 0 |
| Resolved heightfield paths | 321 |
| Resolved WaterMesh paths | 33 |
| Terrain material classes / source-textured classes | 223 / 184 |

Mesh/material variants here are resolver definitions, which also differ by their
health states. A scene shares one mesh between those that look the same.

All subset/surface assignments used the longest normalized suffix; no
index-order fallback was required. The audit also retains 791 expected
nonvisual references and two missing shader-reference reports for the same unused MP_005
industry-skyline surface in its base and SR graphs.

This establishes broad parser and source-resolution coverage. It does not
claim visual parity for 33 generated Blender scenes: arbitrary shader
arithmetic, 345 routes to currently unexposed vertex offsets, 7,029 semantic
UV fallbacks, and approximated terrain terms remain explicit limitations. The
39 unmatched terrain classes now matter only where a map falls back to its
material map. `MP_001` has the
strictest saved-scene checks, including terrain contact and named placements.
`MP_005`, `MP_007`, and `SP_04` have recorded counts for placements, meshes,
triangles, images, and diagnostics, plus finite-transform and scale checks.

## Mesh and instance strategy

The verified `MP_001` static visual foundation contains:

| Item | Count |
|---|---:|
| Direct visual placements | 2,461 |
| Compact-group placements | 2,919 |
| **Total placed objects** | **5,380** |
| Unique MeshData resources | 178 |
| Resolved mesh/material variants | 211 |
| Unique decoded vertices | 378,856 |
| Unique decoded triangles | 247,147 |

All 178 LOD0 resources parse. Observed vertex strides are 32, 48, 64, 68, 72,
and 76 bytes. Position encoding is selected once for all related subsets with
the same stride in a MeshData resource. This prevents one ambiguous subset from
being decoded as floats while sibling subsets use half-floats. The validated
bridge and building-block regressions otherwise expanded roughly 71 m and
10 m assets to tens of kilometers.

The Blender adapter parses each MeshData path once. It combines visible subsets
into one mesh datablock, retains a material slot per subset, and creates one
datablock per resolved geometry/shader-set variant. Every placement using that
variant links to the same datablock. This preserves instancing instead of
duplicating geometry 5,380 times.

Subset-to-surface matching uses:

1. normalized exact subset/surface names;
2. the longest normalized surface name that is a suffix of the subset name;
3. the longest normalized surface name contained in the subset name;
4. a single-subset/single-surface fallback;
5. serialized index matching only when subset and surface counts agree;
6. an explicit diagnostic material when no match is defensible.

The chosen match method and shader key are stored on each mesh datablock.

In the current `MP_001` validation, all 485 visible subset slots resolve by
source naming:

| Match method | Subsets |
|---|---:|
| Longest suffix | 485 |
| Explicitly unresolved | 0 |

No index fallback was needed for this map. Sparse override merging supplies
the default surfaces that were previously missing from building variants.

The real-media validation also asserts that no placed object's world extent
exceeds 4,000 units. The largest remaining objects are explicitly named
backdrop/skyline assets; the corrected scene contains no accidental
kilometer-scale ordinary prop caused by mixed position decoding.

## Blender collection layout

A whole-map import creates:

```text
BC2_<LEVEL>
  Direct
  Forest
  Middlegrowth
  Rigid Group
  Static Group
  Terrain
  Terrain Decals
  Water
  Lighting
  Diagnostics
```

The Diagnostics collection contains an empty pointing to a JSON Text datablock.
That text records counts, all unresolved nonvisual, shader, texture, and surface
issues, and every resource that was left out. Source references, entity types,
enumerations, and the original 16 transform values are retained as custom
properties on placed objects.

The saved validation scene reopens with these collection counts:

| Collection | Objects |
|---|---:|
| Direct | 2,461 |
| Forest | 878 |
| Middlegrowth | 390 |
| Rigid Group | 97 |
| Static Group | 1,554 |
| Terrain | 13 |
| Terrain Decals | 2 |
| Water | 1 |
| Lighting | 1 |
| Diagnostics | 1 |

## Remaining map work

- PC terrain color and decals come from `VisualTerrain` and the compiled
  shaders. They have not been compared with in-game images, and terrain normal
  maps and undergrowth are not imported. BF1943 terrain still uses the
  physical-material approximation, without decals.
- Water geometry imports with its complete 32-bit topology, including the
  `MP_001` harbor. Its material is an explicit approximation.
- Shader binding recovery does not yet recover every shader constant,
  arithmetic operation, UV source, swizzle, or permutation.
- BF1943 Xbox shader databases provide verified material identity and texture
  selection. Compiled Xenos arithmetic, physical UV routing, reflected
  parameter semantics, and original-renderer parity remain unsupported;
  Blender node roles and UV choices are explicit preview heuristics.
- Static cull trees are visibility structures and are not required for the
  verified placement set; importing them as visibility metadata is optional
  future work.
- Changing destruction states after import, collision, local lights, particles, fog, sound, animation,
  and game logic remain outside the current static scene foundation.

See also [Terrain and DBX](terrain-and-dbx.md),
[Shaders and materials](../shaders-and-materials.md), and
[`level.py`](../../bc2_frostbite_importer/core/level.py).
