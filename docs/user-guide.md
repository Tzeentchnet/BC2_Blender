# Detailed usage and validation

[Back to the project overview and quick start](../README.md).

This guide covers the full workflow, settings, native import behavior, cache,
limitations, export roadmap, and development validation for the **Bad Company
2 Frostbite Importer**.

## Technical documentation

The reverse-engineering notes for importer and exporter authors live in
the [documentation index](README.md). They cover the PC and Xbox 360 source
containers, MSI and cabinet indirection, FbRB archives, supported resource
formats, shader-derived material behavior, validation evidence, round-trip
design constraints, and cross-version evidence boundaries.

## Supported source media

- **Xbox 360 ISO / XGD2**: pure-Python XDVDFS reader. A scan indexes the active entries in all Frostbite `.fbrb` archives.
- **Battlefield 1943 Xbox LIVE package / STFS**: pure-Python, read-only LIVE/PIRS STFS reader. A direct extensionless XBLA package is indexed without extracting its files first.
- **PC retail ISO**: ISO9660 reader plus Windows Installer metadata and Microsoft LZX cabinet extraction. A background scan catalogs archive names and discovers map folders without unpacking the entire DVD; selected archives are indexed on demand.

- **Installed PC game folder**: reads the `.fbrb` archives in place, including patched and Vietnam archives in `Package`. It works on any operating system, but was only tested on Windows, with one patched copy.

Each ISO or package may instead be selected as a ZIP containing exactly one
identifiable ISO or STFS package. The add-on materializes that member once
into the fingerprinted asset cache, then reuses the normal random-access
reader. The original ZIP remains read-only. Encrypted ZIP members and
ambiguous archives with multiple source candidates are rejected explicitly;
nested ZIPs are not followed. Allow cache space for the member's complete
uncompressed size.

PC retail-disc extraction currently requires Windows because the installer
database and `expand.exe` are used for the original cabinets. Xbox 360 XGD2,
STFS, and ZIP access are platform-independent.

Several parsers also contain PS3-oriented resource and byte-order recognition
paths. PS3 disc access and end-to-end imports are unverified because the
maintainer does not own the PS3 release. Recognizing a variant must not be
interpreted as verified PS3 support.

## Installation

1. Build or download the extension ZIP.
2. In Blender 5.2, open **Edit > Preferences > Get Extensions**.
3. Use **Install from Disk** and select the ZIP.
4. Enable **Bad Company 2 Frostbite Importer** if Blender does not enable it automatically.

For a source checkout, install the repository root as an extension or add `bc2_frostbite_importer` as a legacy add-on during development.

## Workflow

1. Open **File > Import > Bad Company 2 / Frostbite 1**, or use the **Frostbite** tab in the 3D View sidebar.
2. Use **File** to choose a PC/Xbox 360 ISO, the BF1943 Xbox LIVE package, or a
   ZIP containing one source file. Use **Folder** to choose an installed PC
   game. Keep the asset cache outside the game folder. The add-on immediately scans it in a background worker.
   Blender remains interactive, progress appears in the status area, and
   **Cancel After Current Archive** stops ZIP preparation between copy chunks
   or archive indexing at the next safe archive boundary. Xbox assets are
   indexed during that scan. The scan continues when you close its window or
   open another file.
3. The default PC scan reads installer metadata only. It populates the archive
   list and an editable map picker from
   folders containing both `level-00.fbrb` and `terrain-00.fbrb`, except shared
   ones such as `mp2_common`; it does not
   extract every cabinet member or build a bundled game-data manifest.
   **Index All (Slow)** remains an explicit action in the archive panel.
4. To browse objects associated with a PC map, choose a discovered
   level and click **Index Map Objects**. PC preparation uses the level
   `level-00` archive and shared `mp_common`, plus `sp_common` for
   single-player levels. BF1943 objects are already indexed by the scan. To
   assemble the complete map instead of browsing it, choose a PC or BF1943 level
   and click **Import Map**. BF1943 maps use the level `reduced-level-00`, its
   terrain archive, and `levels-common-00`. After a scan, the picker selects the
   first discovered level if the current name is not in the source.
   The PC resolver/material
   path passes a 33-map retail audit, and `MP_001`, `MP_005`, `MP_007`, and
   `SP_04` pass Blender save/reopen checks.
   All five BF1943 graphs resolve; Coral Sea and Iwo Jima pass Blender
   full-material save/reopen checks using their decoded Xbox material keys
   and texture bindings.
5. For any other PC bundle, select it in **PC Frostbite Archives** and click
   **Index Selected Archive**. This operation also runs in the background.
   The list shows every archive of the source.
6. For individual assets, combine the **Content group** filter
   (Characters, Vehicles, Weapons, Buildings, Props, Vegetation, Levels &
   Terrain, Effects, UI & Movies, Audio, or Other) with the resource-type
   filter:
   - Meshes
   - Textures
   - Terrain
   - Animation
   - Levels / DBX
   - Audio
   - UI / Video
   - Other data
   The word-search field remains active alongside both filters, so a search
   such as `Raven` within **Characters** and **Meshes** narrows the complete
   result set before pagination.
   **Collapse identical paths** is enabled by default and shows one row when
   the same virtual resource path is packaged in several archives.
   **Hide LOD variants** is also enabled by default and hides internal
   `*_lodN_data.res` mesh payloads; disable either option and refresh the list
   when the individual archive copies or LOD resources are needed.
   Rows use a compact type icon so more of the asset name remains visible.
   Enable **Sizes** beside the search field only when file sizes are needed.
7. Select an asset and click **Import Selected**, or use **Extract Raw**.
   **Import Selected** and **Import Map** can be undone in one step. An import
   that fails removes everything it had created.

The map picker is derived locally from archive names and remains editable. It
does not by itself prove that every discovered level is supported. On the
validated PC retail sample, all 33 level/terrain pairs complete the structural
and material audit. Complete Blender construction and save/reopen are verified
for `MP_001`, `MP_005`, `MP_007`, and `SP_04`. On the verified BF1943 Xbox LIVE sample, all
five discovered graphs resolve and two representative scenes pass
save/reopen. Xbox BC2 maps are not enabled. The manual **Scan Source** action
reapplies the lightweight catalog scan while preserving a valid source catalog
and its previously indexed assets instead of resetting them. **Rebuild
Catalog** discards that catalog and scans the source again. Use it when Blender
reports a damaged catalog. Archives you had indexed must then be indexed again,
but files already extracted to the cache are reused.

### Preferences and session settings

Add-on Preferences store machine-wide configuration:

- the last selected PC/Xbox 360 ISO, Xbox LIVE package, source ZIP, or installed
  game folder;
- the asset cache directory, with **Open Cache Folder** and
  [**Clean Up Cache**](#cache-behavior);
- default axis conversion, UV flip, scale, Z-only, terrain-resolution,
  material, composite-visibility, destruction-state, sun-and-sky,
  linked-vehicle, and related-animation options;
- whether detailed JSON diagnostics Text datablocks are created.

Choosing a source marks the preferences as changed, so Blender saves it on exit
if **Auto-Save Preferences** is on, the default. Otherwise save the preferences
yourself. After a restart, click **Scan** to load the last source again.

The source path is not stored in new `.blend` scene settings. The
**Frostbite** sidebar keeps filters, selections, map input, status, and current
import-option overrides for the Blender session. They stay when you open another
file, and settings stored in that file are ignored. Use **Reset to Preference
Defaults** in **Import Settings** to discard those overrides. The File > Import
asset browser displays the same settings instead of bypassing them.

Detailed diagnostics Text datablocks default to off. Importers still collect
diagnostics and report warning/error counts in Blender and in the Frostbite
status display. Enable the preference when a persistent JSON issue report is
needed.

Material mode controls dependency work:

| Mode | Behavior |
|---|---|
| **Materials and Textures** | Resolves source surfaces, shader bindings, and texture images. This preserves the previous default behavior. |
| **Materials Only** | Creates source-named materials and metadata without loading shader databases for texture bindings or converting images. |
| **Simple Placeholders** | Skips source material lookup and creates neutral subset/terrain materials. |

Directly importing a selected texture still creates an Image in every mode.
**Composite Visibility** can preserve the verified default-state hiding rules
or show every imported part while retaining the original state metadata.

**Destruction State** sets how destructible objects look in maps and in single
building or prop meshes:

- **Intact**, the default, shows objects undamaged.
- **Damaged** shows each part in its most damaged state that still has a mesh.
- **Destroyed** shows each part in its lowest health state and leaves out
  parts that are gone.

Maps leave the other parts out, so choose the state before importing. Single
meshes keep them in hidden collections. **Show All Imported Parts** overrides
this setting. Vehicles are not affected. Small props made of one piece have no
separate parts and stay whole, even in **Destroyed**.
`destruction_state_unsupported` lists them, and
`destroyed_part_names_unmatched` lists parts whose names were not found.

For a complete PC character, select its high-level soldier `.dbx` rather than
an individual mesh set. The importer follows `Meshes3p`, creates one shared
armature, and places every linked LOD0 body, head, and headgear module in a
separate visible collection. Selecting a vehicle entity `.dbx` follows its
`CompositeMeshAsset`, applies the mesh-set LOD0 bind transforms, and creates
named source-part collections with damaged, destroyed, and blurred
alternatives hidden by default. Geometry whose individual source, object, or
mesh name contains `Wreck` at least twice is also hidden independently of its
part collection. A single occurrence does not hide either an object or its
part collection. The **Show All Imported Parts** option leaves these variants
visible without changing their decoded state metadata. On verified PC tracked
vehicles, the same high-level import also follows each nested
`TrackComponentData`: the shared skinned track mesh is instantiated once per
source component, bound to that component's referenced track skeleton, and
placed with its exact DBX transform. A direct vehicle `CompositeMeshSet`
selection ending in `_Mesh.res` uses the same complete assembly path by
default only when a same-folder, same-name `.dbx` resolves as a vehicle and
its primary component references that exact selected mesh. This deterministic
rule makes the normal `T90_Mesh.res` browser workflow include both source
tracks without a broad reverse-reference search. **Import linked vehicle
assembly** can be disabled in the session or Add-on Preferences to retain the
previous focused mesh-set behavior. Component resources such as
`T90Tracks_Mesh.res` remain focused because they have no validated matching
vehicle entity.

**Import related animations** defaults to enabled for direct PC
`SkinnedMeshSet` imports and modular character `.dbx` imports. The importer
searches the mesh's and referenced skeleton's exact parent folders. For a PC
soldier mesh, it also reverse-matches bounded `Objects/Soldiers` descriptors
through `Meshes3p`, then follows the character-specific static, facial,
kit-joint, and revive animation-tree links and their explicit clip lists. For
human soldiers, it also follows the explicit `Shared` link only as far as the
rifle base-set tree and selects eight verified locomotion clips: `StandIdle`,
`StandRelaxedIdle`, `CrouchIdle`, forward/backward walk and run, and
`SneakForward`. Other weapon, AI-behavior, death, and cutscene branches remain
excluded. Resource paths are deduplicated, and every tree and clip must
reference the exact skeleton. This imports Raven's six verified clips and 14
bounded Actions for each validated Beach Scout/Japanese infantry mesh without
loading the hundreds of clips that can share `ske01`.

The locomotion Actions preserve their resource timing rather than applying an
invented preview slowdown: the verified walk cycles are 29 inclusive frames
over about 0.9333 seconds at 30 Hz, while the run cycles are 19 inclusive
frames over about 0.6 seconds. The game animation graph may phase or scale
these clips from runtime movement parameters; that state-machine behavior is
not reconstructed. Quadratic curve boundaries use clamped Granny control
windows, so the inclusive loop endpoint does not skip the final control or
distort feet and body orientation.

The four facial motion resources are source-additive deltas, not complete
rest-pose Actions. The character facial tree's replacement array identifies
its authored `FacePose`; the importer bakes `FacePose @ delta` into each
standalone 46-track Blender Action. Selecting a dead-pose or blink Action
therefore retains the character-specific neutral face instead of distorting it.
The `bc2_additive` metadata records the source encoding, while
`bc2_additive_baked` and `bc2_baked_base_asset_path` record the standalone
bake.

Imported clips never change your scene's frame rate or frame range, unless
**Match scene to imported clip** is on. Clips play at their own speed at any
scene frame rate, so keys can fall between frames. Turn the option on to set the
scene to the clip that is shown after the import.

A clip imported onto an armature already in the scene uses the scale and axes of
that armature, not the current settings. If you edited its rest pose, the import
stops with a message. When several clips are imported together, only the last one
is shown; the others are stored as Actions.

Only indexed assets are searchable; Blender reports a warning when unindexed
archives mean discovery may be incomplete. Direct soldier reverse lookup is
limited to 256 descriptors and caches the selected compressed archive payload
once before bounded random reads. **Index All (Slow)** provides full catalog
coverage, while the session checkbox or its Add-on Preference default can
disable automatic Action import. A second default-on checkbox controls the
eight core gameplay Actions independently. A combined 64-clip safety limit
prevents unexpectedly broad discovery from locking Blender.

Direct `CompositeMeshSet` imports remain focused when linked vehicle assembly
import is disabled or the exact same-name validation does not succeed.
Importing a selected absolute `GrannyAnimation` adds one Action to the
matching armature; if that armature is absent, the referenced skeleton is
created automatically. A directly selected `DeltaAnimation` is only extracted.
It needs the base pose that its character tree names, and applying it over the
generic rest pose would be incorrect.

The provided BC2 Xbox example indexes 630 Frostbite archives and 251,251
active assets. The provided PC example exposes 625 extractable Frostbite
archives through the installer database. The verified BF1943 Xbox LIVE
package indexes 85 archives and 29,850 active assets.

## Native Blender import support

| Asset | Current behavior |
|---|---|
| `MeshData` | Creates one Blender mesh object per visible subset, including UVs, neutral subset materials, and available bone-weight vertex groups. PC little-endian and Xbox 360 big-endian layouts are supported. A direct `MeshData` has no deterministic owning descriptor, so the importer does not guess source material references. |
| PC or BF1943 rigid and tree mesh sets | Resolves a matching LOD `MeshData` resource, preferring LOD0, then follows the same-name DBX descriptor into source surfaces and the persistent shader-key catalog. PC uses DX11 databases; BF1943 STFS uses its indexed version-117 databases; all 165 rigid and 13 tree sets of the verified package import, 145 and 13 of them with images. Direct imports retain material, binding, texture, UV-route, and shader-database provenance. Descriptorless resources remain geometry with neutral materials and an explicit warning; Xbox BC2 and PS3 imports remain geometry-only. Tree wind/runtime vegetation semantics are not implemented. |
| `CompositeMeshSet` | Resolves LOD0 geometry and source materials, corrects shared/global index streams, separates verified source part IDs into named collections, applies decoded mesh-set bind transforms, and hides decoded damaged/destroyed/blurred parts plus geometry or collections with two `Wreck` occurrences in one name by default. A single `Wreck` occurrence alone remains visible. A vehicle `_Mesh.res` is promoted by default to its same-name entity assembly only when that entity's primary component references the selected mesh; the session/Add-on Preference can disable this. |
| PC or BF1943 `SkinnedMeshSet` | Resolves LOD0 geometry, the DBX skeleton reference, the default surface set, and source texture bindings; preserves declaration-specific UV layers, creates named vertex groups and source materials, adds Armature modifiers, and imports bounded related Actions when enabled. PC uses DX11 databases. BF1943 uses its version-117 databases, Xbox Granny skeletons, and topology-selected coordinates; all 42 skinned sets of the verified package import with an armature, 36 of them with images. Xbox BC2 and PS3 mesh sets remain geometry-only. |
| PC soldier entity `.dbx` | Resolves every `Meshes3p` body/head/headgear component at LOD0, applies per-component shader-set overrides, binds all modules to one verified skeleton, creates modular component collections, follows character-specific static/facial/kit/revive animation links, and optionally selects eight verified rifle locomotion clips through the explicit shared base-set link. |
| PC vehicle entity `.dbx` | Resolves the linked composite LOD0 mesh, source-backed materials, ordered named part collections, mesh-set bind transforms, and DBX-backed default/damaged/alternate states without inventing runtime pivots or parenting. Nested `TrackComponentData` instances are preserved separately: each resolves its shared skinned mesh and explicit skeleton, receives a source-backed local armature, and uses the exact component transform. Matching shader databases are selected by source/duplicate-path/material-key provenance and cached; compatible shader variants route texture bindings to physical UV offsets. Verified AH60 and MI28 families retain dedicated arithmetic while other vehicle glass uses a semantic transmissive fallback. Unknown composite UV declarations remain an explicitly marked cross-subset topology fallback rather than a vehicle-name exception. |
| PC or BF1943 `GrannyModel` | Creates a native Blender armature while preserving the complete source hierarchy, local transforms, source flags, and physics-joint metadata. BF1943 uses its verified big-endian wrapper/container and Xbox-specific file-info offsets. |
| PC or BF1943 `GrannyAnimation` | Resolves the referenced skeleton and creates a Blender 5.2 layered/slotted Action sampled at the source time step with root motion, quaternion continuity, and representable bone scale. Degrees 0-3, the documented PC codecs, and BF1943 `DaKeyframes32f` are implemented. Of the distinct clips, 4,726 of 4,738 on PC and all 627 in BF1943 parse, including weapon clips. |
| `WaterMesh` | Creates native water geometry from every body using platform-endian 32-bit triangle indices. |
| `ITexture` | Converts PC texture resources to DDS and creates an Image plus node material. |
| `XenonTexture` | Untiles Xbox 360 surfaces, fixes compressed-block byte order, converts to DDS, and creates an Image plus node material. DXT1, DXT3, DXT5, BC4 (format code 3), ARGB8888, and L8 headers are recognized. Grouped, padded mip allocations import their base level so Blender can generate lower display mips. |
| `TerrainHeightfield` | Creates a Blender terrain mesh with configurable sampling, on PC and BF1943. The 1024-edge default preserves the complete `MP_001` playable heightfield; lower settings are explicit previews. |
| Other binary `.dbx` | Converts the implemented Frostbite binary subset to XML in a Blender Text datablock for inspection. Arbitrary instances and fields are not converted into native Blender data, and the XML is not editable round-trip source. |
| PC complete map | Resolves direct and compact-group placements into linked Blender objects; imports all level heightfields, water, terrain layers, ground decals, and the starting sun and sky; combines mesh subsets; and applies the selected material mode and destruction state. A JSON diagnostics Text datablock and diagnostic empty are created only when detailed diagnostics are enabled. |
| BF1943 complete map | Resolves the same static placement foundation from `reduced-level-00`, terrain, and `levels-common-00`; imports heightfields and water; preserves linked mesh reuse; and uses verified version-117 Xbox material keys and texture bindings. The Coral Sea carrier has a verified three-UV base/palette/AO fetch path. Complete Xenos shader arithmetic and general physical UV routing remain unsupported, so other generated Blender roles/graphs are preview heuristics with a persistent diagnostic. |
| Other resources | Extracts the original resource to the cache without pretending that a native import succeeded. |

DBX XML visibility is not the same as native import support. The exact binary
encodings, semantically interpreted fields, ignored runtime systems, and
round-trip blockers are documented in
[Terrain and DBX](formats/terrain-and-dbx.md).

The axis option converts Frostbite Y-up coordinates to Blender Z-up
coordinates. DirectX V coordinates can be flipped during mesh import.

Blender's bundled NumPy is used when available for bulk mesh, topology, UV,
terrain, and Xbox texture operations. The importer retains pure-Python
fallbacks. Converted textures remain file-backed DDS images loaded through
Blender's native image subsystem instead of expanding pixels in Python.
Full-material imports also persist each inspected shader database's material
keys in the asset catalog. Later imports exclude known nonmatching databases
and symbolically trace only variants that can satisfy the selected asset's
surfaces, rather than reprocessing every indexed level shader.

### Modular character and vehicle organization

High-level assembly imports create this collection structure:

```text
BC2_<Assembly>
  Rig                         # characters only
  Components
    00_<Module>
      mesh subsets            # character component
      Parts                   # composite vehicle component
        000_<SourcePart>
        001_<SourcePart>
```

All character modules are visible by default so body, head, and headgear can
be mixed and matched at the collection level. `RandomGroup` is retained as
component metadata rather than used to hide optional modules. Vehicle parts
are split only where retail part IDs and triangle membership agree; ordered
`lod0|PartName` records provide names, local bounds, and authoritative bind
transforms. Those transforms place movable parts in the assembled vehicle.
Tracked vehicles can add sibling `TRACK` component collections, each with a
local `Rig` collection. These are distinct source instances even when both
refer to the same mesh and skeleton; the importer does not infer mirroring or
hard-code vehicle offsets.
Nested DBX component health states and low/high-RPM model fields identify the
default model; lower-health, destroyed, and blurred alternatives remain
available in collections but are hidden in the viewport and render by
default. Runtime pivots, parenting, state switching, and animation hierarchy
are not synthesized.

### Complete-map organization

The PC and BF1943 map importers create a `BC2_<LEVEL>` collection with Direct,
Forest, Middlegrowth, Rigid Group, Static Group, Terrain, Terrain Decals (PC
only), Water, Lighting (PC only), and Diagnostics child collections. Repeated placements share mesh datablocks.
`MP_001` resolves to 5,380 placed static objects backed by 178 unique MeshData
resources and 211 geometry/material variants.

The retail-wide structural/material audit completes all 33 discovered map
pairs: 192,022 serialized placements, 6,508 mesh/material variants, 1,194
unique MeshData paths, 14,553 assigned subset materials, and 61,352 texture
bindings. Every assigned subset resolves an exact shader key and every binding
references an indexed texture. This broad parser result is separate from the
saved/reopened scene validation of `MP_001`, `MP_005`, `MP_007`, and `SP_04`.

Mesh materials use exact database keys and retain every recovered binding as
metadata. DXBC `RDEF` reflection preserves the pixel-shader parameter name for
each texture slot. For most PC objects, Base Color is rebuilt from the game's own
pixel shader; `bc2_color_model` then reads `decoded pixel shader`. Otherwise the
importer uses the parameter names together with source texture
families to construct primary-color, layered detail/OcRGB, occlusion, cutout,
and normal graphs. The MedKit and AmmoBox repeat their detail normal eight times
and add it at 0.4 strength, as their shader does. Other DXT5 normals use the
same alpha/green decode at full strength. Graphs that still approximate unimplemented
shader arithmetic are labeled in material custom properties.

The common retail PC stride-48 static declaration retains object, repeating,
selector, and atlas coordinate pairs at byte offsets 28, 36, 32, and 24 as
`UVMap`, `UV1`, `UV2`, and `UV3`. Layered static shaders sample object
`OcRGB` through `UVMap` and repeating detail textures through `UV1`.
Complete-map imports also retain finite extra UV fields declared by the
selected source shaders, while never exposing a verified composite part
selector. Material nodes route by physical byte offset. Many PC meshes store
these pairs further on, after their normal and tangent; see
[PC texture coordinates](formats/meshes.md#pc-texture-coordinates). A sole non-atlas
decal binding can provide Base Color when no color/detail binding exists;
shared decal atlases are used only where the shader color is decoded.
Placement matrices are reconstructed from the source column-major transform
without the former X/Z reflection, so signs and other readable texture
content are no longer mirrored. Sparse shader-set overrides are merged over
mesh defaults; this restores the complete default SmallFactory surface set
while retaining its intended metal substitutions. The distinct retail PC
stride-48 composite declaration used by AH60 retains four shader-coordinate
pairs at offsets 24, 28, 32, and 40. The MI28 uses another stride-48
composite declaration: its repeated part selector is at byte 32 and its four
shader-coordinate pairs are at 24, 28, 36, and 40.

On PC, terrain uses the game's own layer shaders, rebuilt as Blender nodes, and
roads, tracks, and other ground decals are separate objects in **Terrain
Decals**. Decals sit 3 to 19 cm above the ground, multiplied by the import
scale, so they do not flicker against it. Only unlit color is rebuilt: terrain
normal maps, undergrowth, and craters made during play are missing. Some
materials fade with distance to the active camera, as in the game. Terrain
diagnostics are:

| Code | Meaning |
|---|---|
| `visual_terrain_unsupported` | The layer file could not be read; terrain uses the fallback below and has no decals |
| `terrain_shader_unsupported` | One shader could not be rebuilt |
| `missing_shader_key` | The level's shader database lacks the shader |
| `terrain_texture_unbound` | A shader reads a texture the game never assigns; 50% gray is used |
| `missing_terrain_texture`, `terrain_texture_import_failed` | A texture is missing or could not be loaded |

With **Import sun and sky** on, the default, a PC map also brings the light it
starts with: a sun lamp in **Lighting**, and a World with the map's sky. This
replaces the scene's World, so turn the option off to keep your own. Only the
camera sees the sky image; surfaces are lit by the game's simpler ambient
colors. The picture is usually darker than in the game, which adapts its
exposure. Raise **Render > Color Management > Exposure** to compensate. Fog is
not drawn, but the World's Mist Pass range is set for compositing. Campaign
maps change weather during play and show only their starting state.

`weather_state_ambiguous` reports a map that starts several states at once.
`weather_unsupported`, `sky_shader_unsupported`, `missing_sky_texture`, and
`sky_texture_import_failed` mean the light, the sky, or its image is missing.

BF1943 terrain, and PC terrain that cannot use its shaders, falls back to the
physical-material map, decoded to file-backed L8 images. Its texture
lookup follows the referenced material-map partition, so mode variants reuse
their authored base terrain family. Evidence-backed semantic matching covers
184 of 223 classes across the 33-map audit; the other 39 remain explicit color
fallbacks rather than receiving arbitrary textures. Neither method is an
exporter specification.

A map import skips what it cannot read and finishes with the rest: a damaged
mesh, terrain tile, or material does not stop it. The closing message counts the
objects left out, and the diagnostics name each one:

| Code | Left out |
|---|---|
| `reference_unresolved`, `mesh_unresolved`, `mesh_unsupported` | An object or its mesh |
| `placement_group_unsupported` | A whole group of placed objects |
| `material_unsupported`, `shader_database_unsupported` | Source materials; the mesh keeps a plain one |
| `terrain_unresolved`, `heightfield_unsupported`, `water_unsupported` | Terrain tiles or water |
| `terrain_material_unsupported`, `terrain_material_map_unsupported`, `terrain_layers_unsupported`, `terrain_masks_unsupported`, `terrain_decals_unsupported` | Terrain textures or decals |

The import fails only when nothing could be created or the level file itself
cannot be read.

The validated `MP_001` scene reopens with 5,380 placements, 211 linked mesh
datablocks, 13 terrain tiles, one water mesh, 418 exact shader-key matches, 417
connected Base Color graphs, and 208 available file-backed images.
Terrain and water remain in the heightfield's already-world-space frame; a
ground-contact check measures a -0.02-unit median forest-origin offset. All 485
visible subset slots resolve by source naming. The diagnostics Text preserves
the ten distinct nonvisual-reference descriptions from 24 raw placements, 176
dynamic UV transforms, 19 object shaders without a decoded color, and eight
unresolved opacities.

BF1943 level discovery finds `CORAL_SEA`, `GUADAL_CANAL`, `IWO_JIMA_S`,
`WAKE_ISLAND_S`, and `WAKE_ISLAND_TUTORIAL`. All five static graphs resolve.
Reduced-resolution Blender runs saved and reopened Coral Sea with 2,889
placements, 29 linked variants, 71 source materials, 90 source images, one
terrain tile, and one water mesh, and Iwo Jima with 3,672 placements, 111
linked variants, 263 source materials, 206 source images, 13 terrain tiles,
and one water mesh. These checks verify construction, material identity,
texture selection, and persistence, not Xbox renderer parity. Each scene
retains an explicit `unsupported_xbox_shader_bytecode` diagnostic
because complete compiled arithmetic and general physical UV routing remain
unknown.

The Coral Sea integration additionally verifies byte-24 `UVMap`, byte-28
`UV1`, and byte-32 `UV2` across all 14 Japanese/US carrier materials.
Compiled texture fetches route repeating base/normal/detail through byte 24,
surface-specific packed AO through byte 28, and `colorpick` through byte 32.
The verified pixel path multiplies base color by the source palette and
applies that AO selection. This restores the Japanese continuous wood deck
and rising-sun marking plus the US deck lettering. The integration also
covers all 40
shoreline-wake placements, every jetty source color, and `sky_CS` as the
skydome color instead of the bound water-noise texture. The wake image is an
opaque grayscale control rather than source alpha; the preview derives
dithered foam opacity and labels those materials `BC2 Shoreline Wake`.
Complete carrier lighting and wake scrolling/flow arithmetic remain
unsupported and are not exporter-safe semantics.

The validated PC US Assault assembly resolves 23 visible subsets across
`US_01_Body`, `US_01_Head`, and `US_01_Headgear`, binds all three modules to
one 147-bone `ske01` armature, resolves all 23 materials, and loads 56 unique
file-backed source images. The body retains its verified 10,513 vertices,
9,883 triangles, and 13 exact material keys. Its stride-64 vertex declaration
maps source UVs at byte offsets 40, 44, 48, and 52 to Blender `UVMap`, `UV1`,
`UV2`, and `UV3`. Color and normals use `UVMap`, dirt masks and camouflage
`UV1`, and occlusion `UV2`. Representative retail DX11 permutations establish
red/green normals in DXT1 textures, alpha/green normals in DXT5 textures, 15x dirt sampling, camouflage and
cloth modulation, source dirt masks, and baked occlusion. The Blender graph
reproduces those high-level relationships while labeling the remaining
lighting/specular and per-surface blend differences as approximations.

In files made with version 0.9.0 or older, `UV1` on these characters holds a
field that is not a UV, and the real layers start at `UV2`. Import the
character again if you rely on layer names. Characters whose main normal map is
a DXT5 texture also had wrong shading in those versions.

The validated AH60 vehicle assembly creates 36 ordered source-part
collections and 66 surface fragments totaling 27,388 triangles. Its 34
healthy/static part collections are visible by default; only the two blurred
high-RPM rotor alternatives are hidden at collection level. Single-`Wreck`
part names such as `NoseWreck` and `WreckPartTail` remain visible. The 11
geometry fragments whose source subset contains `Wreck` twice are also hidden,
including fragments split into otherwise healthy part collections. Fragments
with one `Wreck` occurrence remain visible inside single-`Wreck` part
collections. Known
doors, rotors, wheels, and wings use their decoded retail bind transforms.
The import resolves 11 source materials and 15 file-backed images using a
matching retail level DX11 database. The reported
`01_lod0_WreckPartTail_Main.001` piece is verified as authored LOD0 with 948
vertices and 722 triangles, compared with 434/251 at LOD1 and 56/34 at LOD2.
Retail shader disassembly routes AH60 Main color through byte-28 `UV1`,
symbols through byte-32 `UV2`, dirt through byte-40 `UV3`, detail through
byte-24 `UVMap`, and the generic mask through `UV1` repeated 15 times.
Dedicated graphs also drive transmissive dirty glass, the dark
interior/cockpit diffuse scales, and the minigun's symbol color, repeated
generic mask, and green-channel specular control. No vehicle rig, runtime
pivot, or parent hierarchy is fabricated.

The validated MI28 vehicle assembly creates 24 source-part collections and 44
surface fragments totaling 21,032 imported triangles. Its LOD0 MeshData uses
the byte-32 composite part selector and exposes byte 24/28/36/40 as
`UVMap`/`UV1`/`UV2`/`UV3`. Retail `MP_005` shader disassembly routes the main
normal/detail through `UVMap`, color and the generic mask (10x on Main, 20x on
MainMetal) through `UV1`, Russian symbols through `UV2`, and dirt through
`UV3`. Main and MainMetal receive their recovered color graphs. The textureless
`06_lod0_Windshields_Glass` surface receives a transmissive view-angle glass
graph rather than an opaque fallback.

The validated Zero Fighter import creates 24 objects totaling 8,459 triangles.
Its stride-64 LOD0 declaration uses a byte-48 composite part selector and
byte-36 primary `UVMap`; the previous byte-24 fallback was degenerate. Outer
and interior glass now receive shared transmissive vehicle-glass graphs, with
the sky texture retained as an environment binding instead of becoming Base
Color. A retail survey parses all 62 unique vehicle LOD0 MeshData resources
without failure and exercises recurring byte-32, byte-36, byte-40, byte-44,
and byte-48 selector families. Unknown declarations remain topology-driven
preview heuristics, not exporter-safe format specifications.

## Cache behavior

The cache location is set in Add-on Preferences. Each source gets its own
folder there. Game files are never changed.

**Clean Up Cache**, next to **Open Cache Folder**, shows how much space each
kind of cached file uses and deletes the kinds you tick:

| Kind | Contents | Ticked at first | After deleting it |
|---|---|---|---|
| Temporary files | Left behind by an interrupted run | Yes | Nothing changes |
| Unpacked archives | Copies that make repeated imports from an archive faster | Yes | Made again when an import needs them |
| Installer cabinets | Cabinets and the installer database from the PC disc image | Yes | Copied again when needed |
| Extracted archives | `.fbrb` archives from the PC disc image | No | Extracted again, which takes longer |
| Sources from ZIP files | The disc image or package inside a ZIP | No | Extracted again; scan the source again |
| Catalogs of other sources | Archive and asset lists of every source except the selected one | No | Scan and index those sources again |
| Textures and raw files | Converted textures and raw resources | No | See the warning below |

> **Saved `.blend` files load their textures from the cache.** Before you delete
> **Textures and raw files**, or the cache folder itself, open the files you want
> to keep and use **File > External Data > Pack Resources**. Otherwise their
> textures are missing until you import the same assets again.

The cleanup only deletes files that the add-on created. Files in use by another
Blender window are kept and reported. It does not run during a scan. Temporary
files older than a day are also deleted when you next open their source.

Several Blender windows can import from the same cache at the same time.

An import unpacks a compressed archive when it reads a lot from it, usually one
or two for a single asset. In the tested installed game, the largest unpacked
archive takes 592 MB, and unpacking the whole game would take about 19 GB. The
three archives of `MP_001` take about 730 MB.

The names of raw resources and textures include the archive or a hash of the
content. The same path in two archives therefore gives two files. Unused files
from older versions are counted under **Textures and raw files**.

ZIP source preparation requires the member's complete uncompressed size and
reports byte progress; cancellation takes effect between 4 MiB copy chunks and
removes the partial temporary file. With a PC disc image, **Index All (Slow)**
stores a copy of every cabinet and archive. Archive indexing runs in a
background worker so Blender UI events continue to be processed. A damaged archive is
reported and skipped, also when only its checksum is wrong. Cancellation
takes effect between archives; an active `expand.exe` cabinet extraction is
allowed to finish before the worker stops.

## Current limitations

- Native Granny conversion covers validated PC little-endian and BF1943 Xbox
  big-endian v7 skeletons and transform animations. Xbox BC2 and PS3 Granny
  variants remain unverified. Vector tracks, nondecomposable scale/shear, and
  codecs outside the documented set are rejected explicitly. Degree-0
  `DaConstant32f` and BF1943 sampled `DaKeyframes32f` scale/shear are supported
  when Blender location/rotation/scale channels can represent them. The
  runtime meaning of BF1943 wrapper ranges is unknown and preserved only as
  metadata.
- PC modular character materials are validated with the complete US Assault
  body/head/headgear set. Shared character bindings use `MP_001`'s duplicated
  DX11 database; standalone AH60 bindings fall back to the matching `MP_004`
  database. AH60 and MI28 graph relationships plus Zero Fighter glass are
  verified. Other vehicle glass uses a semantic approximation, and exact
  Frostbite environment lighting, generic per-binding UV routes, and every
  alternate vehicle kit still require additional validation.
- PC materials take transparency, cutouts, and two-sidedness from the game's
  shader data. Surfaces that combine several textures for opacity, including
  most building glass, stay opaque and are listed in the diagnostics. Xbox 360
  and BF1943 cutouts are still guessed from names.
- PC meshes use the normals stored in the game data. Xbox 360 and BF1943
  meshes still use smooth normals computed by Blender, because their stored
  layout is not verified. Tangents are not imported.
- Composite part membership, ordered LOD0 records, bounds, and mesh-set bind
  transforms are imported. Initial visibility uses DBX health/model states
  plus explicit wreck/damaged/blurred names. Runtime pivots, parent hierarchy,
  state switching, rigs, and animation remain unverified and are not
  synthesized.
- The PC resolver, LOD0 MeshData, assigned materials, texture references, and
  terrain material maps pass a structural audit across all 33 discovered
  map pairs. Full Blender scene construction and save/reopen validation cover
  `MP_001`, `MP_005`, `MP_007`, and `SP_04`. All five verified BF1943 graphs resolve, and Coral Sea
  plus Iwo Jima pass full-material Blender save/reopen checks. Their
  version-117 Xbox databases provide source material keys and texture
  bindings. The Coral Sea carrier's base/palette/AO routes are verified from
  its linked layout and compiled programs; complete Xenos arithmetic and
  general physical UV routing remain unsupported. Xbox BC2 whole-map assembly
  remains unverified and disabled.
- Most PC object materials take their color from the game's own pixel shader,
  without lighting, reflections, or highlights. Glass, some foliage and bark,
  and burning wrecks do not decode and keep an approximate color. They are
  listed in the diagnostics as `object_shader_unsupported`. Decoded colors have
  not been compared with in-game images. Some colors, including most on Vietnam
  maps, depend on values stored with the vertices. These are imported as
  `BC2 Vertex Value` attributes; removing them from a mesh changes its color.
- Characters, the vehicle surfaces with verified graphs, and all Xbox 360 and
  BF1943 materials do not use decoded colors. Their general shader constants,
  exact UV sources, swizzles, and blend arithmetic are not decoded.
  Unresolved bindings and subset matches are retained in diagnostics rather
  than silently guessed.
- Console texture formats outside the listed formats are rejected explicitly.
  Eleven BF1943 textures stay raw: five code-5 textures, whose channel masks
  are not yet verified, and six RGBA16F ones, which are only verified on PC.
- Xbox LIVE/PIRS STFS files must be consecutive in logical block space.
  Fragmented STFS files and console-signed `CON ` packages are rejected
  explicitly. Package RSA signatures and hash tables are not authenticated.
- A ZIP must resolve to one supported source member. Encrypted members,
  nested ZIPs, ambiguous source choices, more than 100,000 entries, and
  members larger than 16 GiB are unsupported.
- PC terrain layers and decals import as unlit color, without normal maps,
  undergrowth, or runtime craters, and additive decals are approximated. They
  have not been compared with in-game images. BF1943 terrain uses matched
  detail textures and has no decals. On BF1943, straight gaps of up to 8 m show
  between the outer terrain tiles. Water geometry is complete; its Blender
  material remains an explicit approximation.
- PC maps import their starting sun and sky, without clouds in motion, fog,
  exposure, or weather changes. BF1943 maps import no light.
- Effects, game logic, collision, audio, local lights, and animation are not
  reconstructed by the static map importer. One destruction state applies to
  the whole import, one-piece props cannot be destroyed, and collapse and
  debris are not simulated. See
  [Destruction states](formats/levels-and-maps.md#destruction-states).
- Deleted Frostbite archive entries are intentionally omitted from the asset browser.
- Writing modified resources, rebuilding `.fbrb` archives, cabinets, disc
  images, or STFS packages is not implemented.

## Export roadmap

Export is intentionally secondary to reliable import. Future work can add:

1. Blender mesh-to-`MeshData` writing with strict vertex-layout preservation.
2. DDS-to-`ITexture` / `XenonTexture` encoding.
3. DBX round-tripping.
4. Lossless `.fbrb` repacking.
5. Optional mod-folder output compatible with existing BC2 mod loaders.

Original source media and packages should remain read-only. Any future write
support should target a separate mod workspace.

## References and credits

Format behavior was studied and validated against:

- [AnirohDev/FBOneTools](https://github.com/AnirohDev/FBOneTools)
- [Powback/Bad-Company-2-Map-Editor](https://github.com/powback/Bad-Company-2-Map-Editor)
- [openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter)
- Local Frostbite research tools supplied for this project

The PC render-state bit meanings, the PC `VisualTerrain` layout, and the way maps
choose their weather come from bc2-exporter. The extension is a Python 3
implementation designed for Blender and does not bundle code, executables, or
copyrighted game assets from those projects.

Battlefield, Frostbite, Electronic Arts, and DICE are trademarks of their respective owners. Use the importer only with game media and assets you are legally permitted to access.

## Development and validation

Build installable extension packages into `dist\`:

```powershell
.\scripts\build_extension.ps1
```

If Blender is not on `PATH`, provide its executable explicitly:

```powershell
.\scripts\build_extension.ps1 `
  -BlenderPath "D:\Blender Foundation\Blender 5.2\blender.exe"
```

The script reads the package name and version from
`blender_manifest.toml`. Existing versions remain in `dist\`, and generated ZIP
files are not committed. The package holds the add-on, the documentation, and the
license, without `dist\`, `scripts\`, `tests\`, and `AGENTS.md`.

Run the dependency-free core tests from the repository root:

```powershell
python -m unittest discover -s tests -v
```

Run the Blender-facing smoke test with Blender 5.2:

```powershell
blender --background --factory-startup --python tests\blender_smoke.py
```

It also uses the add-on the way you do: it opens a made-up installed game and a
made-up BF1943 package, then indexes, imports, and cleans the cache through the
buttons' operators. New tests should do the same with `OperatorSession` from
[`tests/blender_operators.py`](../tests/blender_operators.py). Calling internal
functions skips the checks that an operator makes first.

GitHub runs these checks for every pull request and every push to `main`: the
core tests on Windows and Linux, and the smoke test and package build with
Blender on Windows. It has no game files, so the checks below only run on your
computer.

An optional reproducible performance benchmark is also available:

```powershell
blender --background --factory-startup --python tests\benchmark_blender_import.py
```

The tests cover installed-folder reading, stored PC normals, PC render state,
PC terrain layers and decals, weather, object and terrain shader decoding,
PC/Xbox mesh byte order, shared composite index streams,
source part-ID inference, lossless splitting, little-/big-endian composite
bind records, modular DBX resolution, repeated skinned-track component
transforms, and vehicle state classification,
accelerated and fallback Xbox texture paths, DDS generation, terrain sampling,
DBX conversion, an end-to-end
synthetic XDVDFS -> FbRB -> MeshData path, bounded Granny skeleton/animation
fixtures including a degree-3 `D3I1K32fC32f` curve, big-endian Xbox wrappers
with 1/2/6-component records, and `DaKeyframes32f`, bounded
mesh/skeleton-folder related-clip discovery, PC coordinate fields after the
tangent frame, character
binding roles and packed-normal graphs, the BF1943 big-endian version-117
shader graph with mixed binding fields and corruption cases, and
Blender-native mesh, armature, Action, material, and image creation.

For optional validation with legally owned PC media:

```powershell
blender --background --factory-startup `
  --python tests\blender_map_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND> --level MP_001
```

This saves and reopens the map blend, then verifies placement, linked-mesh,
terrain, and diagnostics counts. Images remain native file-backed DDS resources
unless `--pack-images` is supplied. `--iso` also accepts an installed game
folder. `MP_005`, `MP_007`, and `SP_04` also have
recorded counts.

For optional BF1943 map and Action validation with a legally owned Xbox LIVE
package:

```powershell
blender --background --factory-startup `
  --python tests\blender_map_integration.py -- `
  --source <BF1943_STFS_PACKAGE> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND> --level CORAL_SEA `
  --terrain-resolution 128

python tests\bf1943_shader_catalog_audit.py `
  --source <BF1943_STFS_PACKAGE> --cache <CACHE_DIRECTORY>

blender --background --factory-startup `
  --python tests\blender_bf1943_animation_integration.py -- `
  --source <BF1943_STFS_PACKAGE> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

The map check validates source geometry, placement instancing, decoded
material bindings, file-backed images, terrain, water, diagnostics, and
save/reopen, including the documented carrier layout/fetch exception. The
shader-catalog audit parses all seven databases and verifies all-five-map key
coverage plus every resolved texture reference. Neither check claims complete
Xenos arithmetic or general exact UV routing. The animation check
resolves the stationary-HMG clip's referenced skeleton, validates sampled
source poses, and saves/reopens the armature and Action. Keep all generated
blends and cache data outside the repository.

To audit material resolution across every discovered PC map:

```powershell
blender --background --factory-startup `
  --python tests\blender_map_material_catalog_audit.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_JSON>
```

To split the work, add `--shard N/M` and give each run its own cache directory
and output file.

The audit checks all assigned subset materials, level-local shader keys,
bindings, texture availability, physical/semantic UV routes, and terrain
layers. The detailed JSON can exceed 70 MB and should remain a local
validation derivative.

The direct PC prop-material integration check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_prop_material_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It saves and reopens seven direct mesh sets spanning Barrack interiors and
furniture, an unrelated building prop, MedKit, textureless BarbWire, and an
Acacia tree. The check verifies 20 assigned source materials, 30 distinct
per-sample file-backed image references, provenance-ranked `SP_02`, `MP_001`,
`MP_003`, and `SP_006` shader databases, explicit UV-route diagnostics, and
the absence of named-asset material dispatch.

For a catalog-wide reference report after **Index All (Slow)**:

```powershell
python tests\prop_material_catalog_audit.py `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_JSON>
```

The audit indexes any remaining DX11 material-key inventories without tracing
unrequested shader variants, resolves every cataloged PC rigid/tree descriptor,
and records exact, unique-partition, and missing material references. It does
not copy game payloads into the repository.

The equivalent PC character integration check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_character_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It imports the US Assault body, head, and headgear on `ske01`, then adds
`StandIdle` and `RunForward`; checks bind invariance, sampled pose matrices,
four source coordinate channels, corrected LegStandard/MOLLE/pouches UV
routing, all 23 component materials, source-backed DDS images, Base Color and
packed-normal graphs; then saves, reopens, and verifies the modular metadata,
armature, skinned subsets, materials, modifiers, and Actions.

The Raven mesh/animation integration check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_raven_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It targets only `sp_common` and `sp_003_B`, imports the stride-48 Raven with
its 17-bone armature, discovers six unique exact-skeleton clips, verifies the
authored 0.8 `exportAnimation` scale, and checks that all six Actions survive
save/reopen.

The shared-human-skeleton graph rule is checked with the Scout integration:

```powershell
blender --background --factory-startup `
  --python tests\blender_scout_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It imports the 11-subset Scout on the 147-bone `ske01` rig. The mesh-folder
`FacePose` and `Us_Scout_SkeletonPose` become 46- and 147-track Actions; the
authored facial tree adds `DeltaBlink`, `DeltaEyeIdle`, and two dead-pose
deltas with 4, 6, 21, and 14 source tracks, baked over the 46-track
`FacePose`. The explicit shared rifle tree adds eight 39-track core locomotion
Actions. All 14 survive save/reopen.

The Japanese infantry graph and additive conversion check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_jap_infantry_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It imports eight Japanese infantry mesh subsets on the 147-bone `ske01` rig,
resolves the regular soldier entity's facial and kit-joint trees, verifies the
same six character-specific Action classes plus eight core rifle locomotion
Actions, and checks save/reopen persistence. It also compares
`dead_pose2_Delta` against the Japanese `FacePose` baseline: maximum, p99, and
mean mesh displacement must remain below 0.012, 0.005, and 0.0004 Blender
units, with explicit eye/lid vertex coverage. `WalkBackward` additionally
verifies 29 frames at 30 Hz, a final-to-first right-toe rotation mismatch below
`1e-4` radians, and a hips loop-matrix error below `2e-4`.

The equivalent AH60 vehicle integration check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_vehicle_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It verifies 36 named source-part collections, 27,388 total triangles, the
34-visible/2-hidden part state, all 11 double-`Wreck` fragments hidden,
single-`Wreck` collections and their healthy fragments visible, known
door/rotor/wheel bind
translations, authored WingLeft LOD0 topology, its four declared coordinate
layers, verified Main/glass/interior/minigun graphs, source-backed materials
and images, assembly metadata, and save/reopen persistence without introducing
an unverified vehicle armature.

The BMD3 track-component integration check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_vehicle_track_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It verifies the repeated-track source pattern on BMD3, M1A2, and T90, then
imports BMD3 as one composite body plus two independently transformed track
instances. Each BMD3 track retains 1,138 vertices, 1,096 triangles, its own
source-backed eight-bone rig, the shared mesh/skeleton references, distinct
component GUID, exact lateral placement, and save/reopen persistence. The
same test selects `T90_Mesh.res`, validates promotion to `T90.dbx`, imports
both separate 1,282-vertex/990-triangle track rigs, and verifies their exact
asymmetric placement after save/reopen. Selecting `T90Tracks_Mesh.res` is
also verified not to promote.

The equivalent MI28 UV and glass integration check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_mi28_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It verifies 24 source parts, 44 surface fragments, 21,032 imported triangles,
the byte-32 part selector and 24/28/36/40 coordinate layout across all ten
LOD0 subsets, shader-verified Main/MainMetal texture routing and color
constants, the 36-vertex transmissive windshield, and save/reopen persistence.

The broader vehicle declaration/material check is:

```powershell
blender --background --factory-startup `
  --python tests\blender_vehicle_family_integration.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND>
```

It imports and reopens Zero Fighter, Corsair, and UAV. The runner verifies
Zero Fighter's 24 objects, 8,459 triangles, byte-48 selector, byte-36 primary
UV, and semantic glass; Corsair `_CM` color, cube environment, byte-24
color/normal, byte-28 decal, and `(128, 64)` normal repeat; and UAV byte-28
color/detail with `(8, 8)` detail repeat. It also checks the recurring AH60,
AH64, MI28, M1A2, and T90 declaration families directly from retail
resources.

The structural all-vehicle audit is:

```powershell
blender --background --factory-startup `
  --python tests\blender_vehicle_catalog_audit.py -- `
  --iso <PC_ISO> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_JSON>
```

It enumerates all 62 unique indexed PC vehicle LOD0 resources, parses their
geometry, resolves subset surfaces and source material keys, records database
provenance, layout/variant evidence, texture roles, physical UV routes,
fallbacks, and explicit unsupported cases. It fails on parse errors,
unexpected resolver failures, unresolved subset assignment without a source
explanation, or shader routes to absent layers. Material partitions absent
from every indexed retail database and source descriptors that omit shader
sets/references are reported separately as source limitations.
