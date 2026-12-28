# User guide

[Back to the project overview and quick start](../README.md).

This guide explains how to open a game, find and import assets, manage the
cache, and solve common problems. New to the extension? [How to import
assets](ui/USAGE.md) goes through it step by step, with pictures.

- [Supported source media](#supported-source-media)
- [Installation](#installation)
- [Workflow](#workflow)
- [Map names](#map-names)
- [Preferences and session settings](#preferences-and-session-settings)
- [Import settings](#import-settings)
- [Characters, vehicles, and animations](#characters-vehicles-and-animations)
- [Native Blender import support](#native-blender-import-support)
- [Modular character and vehicle organization](#modular-character-and-vehicle-organization)
- [Complete-map organization](#complete-map-organization)
- [Cache behavior](#cache-behavior)
- [Troubleshooting](#troubleshooting)
- [Current limitations](#current-limitations)
- [Export roadmap](#export-roadmap)
- [References and credits](#references-and-credits)

Notes on the file formats are in the [documentation index](README.md). Test
results are in [Validation and unknowns](validation-and-unknowns.md), and build
and test commands in [Development](development.md).

## Supported source media

- **PC retail ISO**: needs Windows, because the add-on uses the disc's Windows
  Installer database and `expand.exe`. A scan lists the archives and maps
  without unpacking the disc. Archives are indexed when you ask for them.
- **Installed PC game folder**: reads the `.fbrb` archives in place, including
  patched and Vietnam archives in `Package`. It works on any operating system,
  but was only tested on Windows, with one patched copy.
- **Xbox 360 ISO / XGD2**: works on any operating system. A scan indexes every
  asset. Meshes come in without source materials, and complete maps are not
  supported.
- **Battlefield 1943 Xbox LIVE package / STFS**: works on any operating system.
  Choose the package file itself, which has no file extension. A scan indexes
  every asset.

An ISO or package may also be inside a ZIP, if it is the only one there. The
add-on extracts it into the cache once, so allow space for its full size.
Encrypted ZIP files and ZIP files inside ZIP files are rejected.

The game files are only read, never changed.

Some parsers also recognize PS3 resources. PS3 discs and imports are unverified,
because the maintainer does not own that release. Do not take this as PS3
support.

## Installation

1. Build or download the extension ZIP.
2. In Blender 5.2, open **Edit > Preferences > Get Extensions**.
3. Use **Install from Disk** and select the ZIP.
4. Enable **Bad Company 2 Frostbite Importer** if Blender does not enable it automatically.

For a source checkout, install the repository root as an extension or add `bc2_frostbite_importer` as a legacy add-on during development.

## Workflow

Open the **Frostbite** tab in the sidebar of the 3D View. Press **N** if the
sidebar is hidden.

1. Under **Source**, use **Open Installed Game** to choose the folder of an
   installed PC game. Use **Open Disc Image or Package** to choose an ISO, the
   BF1943 package, or a ZIP that holds one of them. Scanning starts at once and runs
   in the background, also when you open another `.blend` file. The top of the sidebar
   shows its progress. **Cancel** stops it after the current archive and keeps what
   is already indexed.
2. To import a whole PC or BF1943 map, choose a level under **Complete Map** and
   click **Import Map**. The add-on indexes the archives that the map needs.
   Blender does not respond until the import is done.
3. To browse the objects of a PC map instead, choose the level and click **Index
   Map Objects**. This indexes the level's archive and the shared ones, but not
   its terrain.
4. For anything else on PC, click **Index All** to make every asset searchable. With
   a disc image it is called **Index All (Slow)**, because every archive has to be
   copied first. To index a single archive instead, select it under **PC Frostbite
   Archives** and click **Index Selected**. Xbox 360 and BF1943 assets are already
   indexed by the scan.
5. Under **Indexed Assets**, narrow the list. It changes as soon as you set a filter:
   - The search field finds text in the folder, the name, or the type of an asset. It
     looks for the text exactly as typed, but ignores upper and lower case.
   - **Content**: Characters, Vehicles, Weapons, Buildings, Props, Vegetation, Levels
     & Terrain, Effects, UI & Movies, Audio, or Other. With **Characters** on PC, the
     button **Show Complete Characters** lists the files that import whole soldiers.
   - **Type**: Meshes, Textures, Terrain, Animation, Entities & Levels (DBX), Audio,
     UI / Video, Data, or Other.
   - **Hide duplicates** shows one row for an asset that several archives contain.
     **Hide LOD data** hides the `*_lodN_data.res` meshes. Both are on by default.
   - The button beside the search field shows file sizes.
6. Select an asset. The box under the list shows its full path and what it will become
   in Blender. Click **Import Selected**, or **Extract Raw** to save the original file
   to the cache.

**Import Selected** and **Import Map** can each be undone in one step. An import
that fails removes everything it had created.

**File > Import > Bad Company 2 / Frostbite 1** can open and scan a source, import the
map that is chosen in the sidebar, and browse the indexed assets in a window with the
same filters and settings. To choose a map or index archives, use the sidebar.

**Scan** can be repeated at any time and keeps what you have indexed. **Rebuild
Catalog** starts over: archives must be indexed again, but files in the cache are
reused. Use it when Blender reports a damaged catalog.

## Map names

The level list shows the names from the game files. Shared folders such as
`mp_common` are left out, because they are not maps.

| Source | Levels |
|---|---|
| PC retail disc | 33: multiplayer maps such as `MP_001` and campaign maps such as `SP_04` |
| Installed PC game | Also those from patches and the Vietnam expansion. The tested copy has 74 |
| BF1943 | `CORAL_SEA`, `GUADAL_CANAL`, `IWO_JIMA_S`, `WAKE_ISLAND_S`, `WAKE_ISLAND_TUTORIAL` |

Many maps exist in several versions, one for each game mode. The last letters
tell them apart, as in `MP_005`, `MP_005GR`, and `MP_005SR`. The versions place
different objects.

**Vietnam maps** start with `NAM_` and are only in an installed game that has the
expansion, not on the retail disc. There are five, each in four versions:
`NAM_MP_002`, `NAM_MP_003`, `NAM_MP_005`, `NAM_MP_006`, and `NAM_MP_007`, followed
by `CQ`, `R`, `SDM`, or `SR`. They import like any other PC map. All 20 were
imported, saved, and reopened in Blender from one installed copy.

The name can also be typed by hand. A level in the list is not a promise that
everything in it is supported; see
[what was tested](validation-and-unknowns.md#real-media-observations).

## Preferences and session settings

Add-on Preferences store machine-wide configuration:

- the last selected source;
- the asset cache directory, with **Open Cache Folder** and
  [**Clean Up Cache**](#cache-behavior);
- the defaults for all [import settings](#import-settings);
- whether diagnostics are saved as text.

Choosing a source marks the preferences as changed, so Blender saves it on exit
if **Auto-Save Preferences** is on, the default. Otherwise save the preferences
yourself. After a restart, click **Scan** to load the last source again.

The sidebar keeps filters, selections, the map name, and import settings for the
Blender session. They stay when you open another file, and settings stored in
that file are ignored. **Reset to Preference Defaults** in **Import Settings**
discards your changes.

Imports always count problems and show the total at the top of the sidebar. A problem
is anything that could not be read or was only approximated, so an import with
problems can still look right. To see what they are, turn on **Save diagnostics as
text** in **Import Settings** or the preferences before importing. Each import then
adds JSON reports, which you can read in Blender's Text Editor. Animations that could
not be imported with a character or rigged mesh have their own report,
`BC2_<armature>_Animation_Diagnostics.json`. This setting is stored with the
preferences.

## Import settings

**Material mode** controls how much work materials take:

| Mode | Behavior |
|---|---|
| **Materials and Textures** | Creates the source materials with their textures. This is the default. |
| **Materials Only** | Creates materials with their source names, without textures. |
| **Simple Placeholders** | Skips source materials and creates neutral ones. |

A texture that you select yourself is imported in every mode.

**Destruction state** sets how destructible objects look in maps and in single
building or prop meshes:

- **Intact**, the default, shows objects undamaged.
- **Damaged** shows each part in its most damaged state that still has a mesh.
- **Destroyed** shows each part in its lowest health state and leaves out
  parts that are gone.

Maps leave the other parts out, so choose the state before importing. Single
meshes keep them in hidden collections. Vehicles are not affected. Small props
made of one piece have no separate parts and stay whole, even in **Destroyed**.
`destruction_state_unsupported` lists them, and
`destroyed_part_names_unmatched` lists parts whose names were not found.

**Part visibility** normally hides wrecked, damaged, and blurred parts.
**Show All Imported Parts** leaves them visible and overrides the destruction
state.

The closed **Geometry** section holds settings that you rarely need. At **Scale** 1,
one game unit is one meter. Lower **Terrain mesh resolution** for a coarser, lighter
terrain; 1024 keeps every sample of the `MP_001` playable area. **Convert Y-up to
Blender Z-up** turns Frostbite's axes into Blender's. **Flip texture V** converts
DirectX texture coordinates. **Include shadow-only geometry** adds geometry that the
game only uses for shadows and depth.

## Characters, vehicles, and animations

**PC characters:** select the soldier's `.dbx`, not a single mesh. **Show Complete
Characters** under **Indexed Assets** lists these files. The importer
creates one armature and puts the body, head, and headgear in separate visible
collections.

**PC vehicles:** select the vehicle's `.dbx` or its main `_Mesh.res`, such as
`T90_Mesh.res`. The result has named parts in their assembled positions, with
damaged, destroyed, and blurred alternatives hidden. Geometry whose name contains
`Wreck` twice is hidden too. Tracked vehicles get both tracks, each with its own
armature. Turn off **Import complete vehicles** to import only the mesh. A
part such as `T90Tracks_Mesh.res` is always imported alone.

**BF1943 vehicles:** select the vehicle's `.dbx`, such as `m4-sherman.dbx` or
`type97-chiha.dbx`. Tanks then get both tracks. Their `_Mesh.res` has another name than the
vehicle, so it imports only the hull and turret. Files that end in `_Wreck.dbx` are not
vehicles and open as text.

**Import related animations** is on by default for skinned meshes and PC
characters. It adds:

- clips in the folder of the mesh or its skeleton;
- for PC soldiers, the static, facial, kit, and revive clips that the character's
  animation trees name;
- for human soldiers, eight rifle clips: `StandIdle`, `StandRelaxedIdle`,
  `CrouchIdle`, walking and running forward and backward, and `SneakForward`.
  **Import core gameplay animations** turns these off.

Every clip must belong to exactly the same skeleton. If more than 64 clips match,
none are added and a message says so. Weapon, death, and cutscene clips are left
out; select them yourself if you need them. Only indexed archives are searched,
and Blender warns when others might hold more.

Facial clips are stored as small changes to a neutral face. The importer adds
them to the character's `FacePose`, so each Action works on its own. A
`DeltaAnimation` that you select yourself is only extracted, because only the
character's animation tree names its base pose.

Clips keep their own timing. The game speeds up and blends walk and run clips
while playing; the importer does not reproduce that. Imported clips never change
your scene's frame rate or frame range, unless **Match scene to imported clip** is
on. Clips play at their own speed at any scene frame rate, so keys can fall
between frames.

A clip imported onto an armature already in the scene uses the scale and axes of
that armature, not the current settings. If you edited its rest pose, the import
stops with a message. When several clips are imported together, only the last one
is shown; the others are stored as Actions. If the armature is missing, it is
created.

## Native Blender import support

| Asset | Current behavior |
|---|---|
| `MeshData` | One object per visible subset, with UVs, neutral materials, and vertex groups where available. PC and Xbox 360 layouts are supported. It does not say which materials it uses, so import the mesh set instead if you want textures. |
| `RigidMeshSet`, `TreeMeshSet` | Imports the best level of detail. PC and BF1943 get source materials and textures through the `.dbx` of the same name. Without one, the mesh gets neutral materials and a warning. Xbox 360 BC2 and PS3 stay geometry only. Trees do not move in the wind. |
| `CompositeMeshSet` | Imports named parts in their assembled positions, with source materials, and hides damaged, destroyed, and blurred parts. A vehicle's `_Mesh.res` imports the whole vehicle; see [above](#characters-vehicles-and-animations). |
| `SkinnedMeshSet` | PC and BF1943: mesh, armature, vertex groups, source materials, and related animations. Xbox 360 BC2 and PS3 stay geometry only. |
| PC soldier entity `.dbx` | The complete character: body, head, and headgear on one armature, with source materials and related animations. |
| PC or BF1943 vehicle entity `.dbx` | The complete vehicle: named parts, source materials, default and damaged states, and separate tracks. Pivots and parenting are not created. |
| PC or BF1943 `GrannyModel` | A native armature with the complete bone hierarchy. |
| PC or BF1943 `GrannyAnimation` | An Action on the matching armature, sampled at the clip's own rate, with root motion. On PC, 4,726 of 4,738 distinct clips can be read, and all 627 in BF1943. |
| `WaterMesh` | Water geometry. |
| `ITexture` | PC textures become a DDS image with a node material. |
| `XenonTexture` | Xbox 360 textures become a DDS image with a node material. DXT1, DXT3, DXT5, BC4, ARGB8888, RGB565, L8, and half-float cube maps are supported; other formats are rejected. |
| `TerrainHeightfield` | A terrain mesh with adjustable resolution, on PC and BF1943. |
| Other binary `.dbx` | An XML Text datablock for reading. Not every field is understood, and the text cannot be converted back. |
| PC complete map | Objects, terrain layers, decals, water, and the starting sun and sky, in the selected destruction state. |
| BF1943 complete map | The same as for PC. |
| Other resources | Extracts the original file to the cache and says so. |

What each resource type contains, and how its data is read, is in the
[resource type catalog](formats/resource-types.md) and the pages it links to.

## Modular character and vehicle organization

Character and vehicle imports create this collection structure:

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

All character modules are visible, so you can mix and match them by collection.
Tracked vehicles have extra `TRACK` components, each with its own `Rig`
collection.

Hidden vehicle parts are the damaged, destroyed, and blurred alternatives; show
their collections to use them. Pivots, parenting, and switching between states
are not created, because their source data is not understood.

## Complete-map organization

A map import creates a `BC2_<LEVEL>` collection with these child collections:
Direct, Forest, Middlegrowth, Rigid Group, Static Group, Terrain, Terrain Decals,
Water, Lighting, and Diagnostics. Repeated objects share
their mesh, so editing one mesh changes every copy.

**Object materials (PC and BF1943):** color, transparency, and bumps are rebuilt from the
game's own shaders. The material property `bc2_color_model` then reads
`decoded pixel shader`. The few other materials combine their textures by name, and the
property starts with `heuristic`. Highlights and reflections are approximate, and the
result has not been compared with the game. Surfaces without any highlight in the game, such
as leaves, wood, and plaster, have none in Blender either.

Some surfaces are meant to look odd: a part that the game never draws is invisible, such as
an invisible wall or the blurred rotor of the Zero Fighter, and lenses are black. Many
BF1943 objects look dark on their own, because that game lights its maps with a very bright
sun. Its maps bring that sun with them.

**Terrain (PC and BF1943):** the ground uses the game's own layer shaders, rebuilt as Blender
nodes. Roads, tracks, and other ground decals are separate objects in **Terrain
Decals**. They sit 3 to 19 cm above the ground, multiplied by the import scale, so
they do not flicker against it. Terrain normal maps, undergrowth, and craters made
during play are missing. Some materials fade with distance to the active camera,
as in the game.

Terrain whose shaders cannot be used gets one detail texture for each ground type
instead, or a plain color where no texture fits.

Trees cast many small shadows. If EEVEE cuts them off in straight lines and reports
"Shadow buffer full", raise **Render > Performance > Memory > Shadow Pool**, or render
with Cycles.

**Sun and sky (PC and BF1943):** with **Import sun and sky** on, the default, a map brings the
light it starts with: a sun lamp in **Lighting**, and a World with the map's sky.
This replaces the scene's World, so turn the option off to keep your own. Only the
camera sees the sky image; surfaces are lit by the game's simpler ambient colors.
The picture is usually darker than in the game, which adapts its exposure. Raise
**Render > Color Management > Exposure** to compensate. Fog is not drawn, but the
World's Mist Pass range is set for compositing on PC maps. Campaign maps change weather
during play and show only their starting state.

The sky of a BF1943 map has two parts: the World, and a dome object that adds its clouds to
the World behind it. With another World, or a gray one, that sky looks pale.

### Map diagnostics

A map import skips what it cannot read and finishes with the rest: a damaged
mesh, terrain tile, or material does not stop it. The closing message counts the
objects left out, and the
[diagnostics](#preferences-and-session-settings) name each one:

| Code | Left out |
|---|---|
| `reference_unresolved`, `mesh_unresolved`, `mesh_unsupported` | An object or its mesh |
| `placement_group_unsupported` | A whole group of placed objects |
| `material_unsupported`, `shader_database_unsupported` | Source materials; the mesh keeps a plain one |
| `terrain_unresolved`, `heightfield_unsupported`, `water_unsupported` | Terrain tiles or water |
| `terrain_material_unsupported`, `terrain_material_map_unsupported`, `terrain_layers_unsupported`, `terrain_masks_unsupported`, `terrain_decals_unsupported` | Terrain textures or decals |

The import fails only when nothing could be created or the level file itself
cannot be read.

These codes describe colors, terrain, and light:

| Code | Meaning |
|---|---|
| `object_shader_unsupported` | The shader of an object could not be read, so its color or bumps are approximate |
| `shader_alpha_unresolved` | A see-through surface was left opaque, because its shader could not be read |
| `visual_terrain_unsupported` | The layer file could not be read; terrain uses one texture for each ground type and has no decals |
| `terrain_shader_unsupported` | One terrain shader could not be rebuilt |
| `missing_shader_key` | The level's shader database lacks the shader |
| `missing_surface_shaders` | The game data names no shaders for the mesh. Its parts are matched by name where possible, otherwise magenta |
| `shader_set_unresolved` | The default shaders of a mesh could not be read; its parts can be magenta |
| `terrain_texture_unbound` | A shader reads a texture the game never assigns; 50% gray is used |
| `missing_terrain_texture`, `terrain_texture_import_failed` | A texture is missing or could not be loaded |
| `weather_state_ambiguous` | The map starts several weather states at once |
| `weather_unsupported`, `sky_shader_unsupported`, `missing_sky_texture`, `sky_texture_import_failed` | The light, the sky, or its image is missing |

## Cache behavior

Imports store textures, indexes, and copies of game archives in a cache folder.
Unless you change **Asset cache** in Add-on Preferences, it is:

| System | Default folder |
|---|---|
| Windows | `%LOCALAPPDATA%\BC2Blender\Cache` |
| Linux and macOS | `BC2Blender/Cache` in the system's temporary folder |

> **On Linux and macOS, choose another folder before you save your work.** The
> system may empty its temporary folder, and your `.blend` files would lose their
> textures.

Keep the cache outside the game folder; the add-on refuses to put it there. Each
source gets its own folder in the cache.

### How large it gets

| Source and action | Cache size |
|---|---:|
| BF1943: scan and one map | about 0.3 GB |
| Installed PC game: **Index All** | about 0.2 GB |
| Installed PC game: `MP_001` | about 0.9 GB |
| Installed PC game: all 20 Vietnam maps | about 2.3 GB |
| PC retail disc: `MP_001` | about 1.5 GB |
| PC retail disc: **Index All (Slow)** | about 11 GB |

These sizes were measured on one computer. The disc needs more space than an
installed game, because its cabinets and archives are copied first. Importing
also unpacks compressed archives, the largest to 592 MB. Unpacking a whole
installed game would take about 19 GB.

### Clean Up Cache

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

Several Blender windows can import from the same cache at the same time, also when it is
still empty. A window can wait up to a minute while another one writes.

The names of raw resources and textures include the archive or a hash of the
content. The same path in two archives therefore gives two files. Unused files
from older versions are counted under **Textures and raw files**.

## Troubleshooting

### Opening a source

| Message or problem | What to do |
|---|---|
| "The selected file is neither a supported PC ISO, Xbox 360 XDVDFS image, nor Xbox LIVE STFS package" | Choose the disc image, package, or ZIP itself. For an installed game, use **Open Installed Game**. |
| "The selected folder is not an installed Bad Company 2 PC game" | Choose the folder that contains `Dist`. |
| "The asset cache is inside the game folder" | Set **Asset cache** in Add-on Preferences to a folder elsewhere. |
| "PC ISO extraction currently requires Windows" | On other systems, use an installed game folder. |
| "ZIP must contain exactly one identifiable source member" | Extract the ZIP and choose the disc image or package. |
| "The archive changed since the folder was scanned" | The game was updated. Click **Scan**. |
| "The asset catalog is damaged" | Click **Rebuild Catalog**. |
| "The asset catalog is in use by another program" | Close other Blender windows that use the same source, then try again. |
| The disk is full | Use [**Clean Up Cache**](#clean-up-cache), or move the cache to another drive. |

### Finding assets

| Problem | What to do |
|---|---|
| The lists are empty after a restart | Click **Scan**. Archives that you indexed before are still indexed. |
| A PC asset cannot be found | Its archive is not indexed yet. Use **Index Map Objects**, **Index Selected**, or **Index All**. |
| It still cannot be found | Clear the search field and set **Content** and **Type** to show everything. For a second copy or a lower level of detail, turn off **Hide duplicates** or **Hide LOD data**. |
| There is no **Complete Map** panel | It appears once a PC or BF1943 source is scanned. Xbox 360 BC2 maps are not supported. |

### After an import

| Problem | What to do |
|---|---|
| Everything is gray | Switch the viewport to **Material Preview** or **Rendered**. If it is still gray, check **Material mode**, and import the mesh set instead of its `MeshData`. |
| "Extracted unsupported resource to ..." | Blender cannot show this type. The original file is in the cache. |
| Blender does not respond | Only scanning runs in the background. A map takes a while, most of all the first time. |
| Distant parts of a map are cut off | Raise **View > Clip End** in the sidebar. Blender shows 1,000 m by default, and `MP_001` is 2,048 m wide. |
| A map is too dark | Raise **Render > Color Management > Exposure**. |
| A BF1943 object is too dark | Add a sun lamp with a strength of about 18, as on the game's maps. |
| Objects are white or have no bumps, in a file from an older version | Import them again. Materials in saved files are not updated. |
| Your own World is gone | Undo, turn off **Import sun and sky**, and import again. |
| Objects are missing or look wrong | Turn on **Save diagnostics as text**, import again, and look up the codes in [Map diagnostics](#map-diagnostics). |
| Textures are missing in a saved file | The cache was deleted or moved. Import the same assets again with the same source and cache folder, or use **File > External Data > Find Missing Files** if you moved the cache. |
| A character has no animations | Index more archives. If there are Actions, pick one in the Action Editor; only the last one is shown. |

### Reporting a problem

[Open an issue](https://github.com/Tzeentchnet/BC2_Blender/issues) with:

- the versions of Blender and the add-on;
- the kind of source, such as a PC disc image or an installed game;
- the path of the asset or the name of the map;
- the message you saw, and the diagnostics text if there is one.

Do not attach game files.

## Current limitations

- **Geometry and materials**
  - Only the highest level of detail is imported with a mesh set or map.
  - PC and BF1943 meshes use the normals stored in the game data. The same rule is
    unverified for Xbox 360 BC2. Tangents are not imported.
  - PC and BF1943 object materials take color, transparency, and bumps from the game's
    shaders. Highlights are Blender's own, reflections of the surroundings are missing, and
    surfaces are seen as from close up. A few shaders cannot be read and use an approximation;
    see [What cannot be followed](shaders-and-materials.md#what-cannot-be-followed).
    Nothing has been compared with in-game images.
  - BF1943 objects that are imported alone look darker than in the game unless your lights
    are as strong as its sun.
  - PC maps have their own versions of shared materials. A PC object that is imported alone
    gets the version of one map, and of a map without snow if there is one. For the snowy
    version, import that map, or index only that map in a separate cache folder.
  - Some colors, including most on Vietnam maps, depend on values stored with the
    vertices. These are imported as `BC2 Vertex Value` attributes; removing them
    from a mesh changes its color.
  - Two BF1943 textures and its sky cube maps load only at full size, without their
    smaller mip levels.
- **Characters, vehicles, and animations**
  - Runtime pivots, part hierarchy, state switching, and vehicle rigs are not
    created.
  - Animations from Xbox 360 BC2 and PS3 are unverified. Clips with vector
    tracks, scale or shear that Blender cannot show, or unknown compression are
    rejected.
- **Maps**
  - Xbox 360 BC2 maps are disabled.
  - Terrain layers and decals import as unlit color, without normal maps,
    undergrowth, or craters. On BF1943, straight gaps of up to 8 m show between the
    outer terrain tiles.
  - Maps import their starting sun and sky, without moving clouds, fog,
    exposure, or weather changes.
  - The Blender material for water is an approximation.
  - Effects, game logic, collision, audio, local lights, and animation are not
    imported. One destruction state applies to the whole import, and collapse and
    debris are not simulated. See
    [Destruction states](formats/levels-and-maps.md#destruction-states).
- **Sources**
  - Fragmented STFS packages and console-signed `CON ` packages are rejected.
    Package signatures and hash tables are not checked.
  - ZIP files with more than 100,000 entries or a member larger than 16 GiB are
    unsupported.
  - Deleted archive entries are not listed.
- **Export:** writing modified resources, archives, cabinets, disc images, or
  packages is not implemented.

Open format questions are in
[Validation and unknowns](validation-and-unknowns.md#unsupported-or-incomplete-areas).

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

The PC render-state bit meanings, the `VisualTerrain` layout, and the way maps
choose their weather come from bc2-exporter. The extension is a Python 3
implementation designed for Blender and does not bundle code, executables, or
copyrighted game assets from those projects.

Battlefield, Frostbite, Electronic Arts, and DICE are trademarks of their respective owners. Use the importer only with game media and assets you are legally permitted to access.
