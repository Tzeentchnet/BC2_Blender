# How to import assets

[Back to the project overview](../../README.md) | [User guide](../user-guide.md)

This guide takes you from an empty scene to a tank, a soldier, and a whole map from
*Battlefield: Bad Company 2* or *Battlefield 1943*. You need Blender 5.2 with the
extension [installed](../user-guide.md#installation), and your own copy of the game.
The game files are only read, never changed.

1. [Open your game](#1-open-your-game)
2. [Index the assets](#2-index-the-assets-pc-only) (PC only)
3. [Find and import an asset](#3-find-and-import-an-asset)
4. [Import a whole character](#4-import-a-whole-character)
5. [Import a whole map](#5-import-a-whole-map)
6. [Change the import settings](#6-change-the-import-settings)
7. [Save your work](#7-save-your-work)

Also: [the File menu](#use-the-file-menu),
[single archives](#index-only-some-archives),
[preferences](#preferences-and-cache), and
[common problems](#common-problems).

## 1. Open your game

Point at the 3D View, press **N** to show the sidebar, and click the **Frostbite**
tab.

![The Frostbite tab before a game is opened, with the buttons Open Installed Game and Open Disc Image or Package](first-run.png)

| Your copy | Click | Choose |
|---|---|---|
| Installed PC game | **Open Installed Game** | The folder that contains `Dist` |
| PC disc image (needs Windows) | **Open Disc Image or Package** | The `.iso` file |
| Xbox 360 disc image | **Open Disc Image or Package** | The `.iso` file |
| Battlefield 1943 from Xbox LIVE | **Open Disc Image or Package** | The package file, which has no file extension |

A disc image or package may also be inside a ZIP. The add-on scans the game at once.
You can keep working in Blender meanwhile.

The top of the sidebar always tells you what is going on: what was found, how far a
scan is, and how an import ended.

## 2. Index the assets (PC only)

A PC game keeps its assets in about a thousand archives. An asset can only be found
once its archive is indexed. Xbox 360 discs and Battlefield 1943 are indexed by the
first scan, so go on to [step 3](#3-find-and-import-an-asset).

| After the scan | While indexing |
|---|---|
| ![The sidebar after a scan. It found 74 maps and 1,035 archives, and nothing is indexed yet. The Indexed Assets section offers Index All](scanned.png) | ![The sidebar while indexing, with a progress bar at 44 percent, the name of the current archive, and a Cancel button](indexing.png) |

- **Installed game:** click **Index All**. It took about 20 seconds and 0.2 GB on one
  computer.
- **Disc image:** the button is called **Index All (Slow)**, because every archive has
  to be copied from the disc first. That needs about 11 GB. To save time and space,
  choose a level and click **Index Map Objects**, or
  [index only some archives](#index-only-some-archives).

You only do this once for each copy of the game. **Cancel** keeps what is already
indexed. If you only want a [whole map](#5-import-a-whole-map), skip this step.

## 3. Find and import an asset

This example imports the AH-64 helicopter.

1. Open **Indexed Assets** and type `ah64` in the search field.
2. Set **Content** to **Vehicles** and **Type** to **Meshes**.
3. Click `AH64_Mesh.res`. The box under the list shows its full path and what it will
   become in Blender.
4. Click **Import Selected**. Blender does not respond until it is done.
5. Switch the viewport to **Material Preview** to see the textures. If you do not see
   the object, press **Home** to show everything.

![The AH-64 in the 3D View. The sidebar lists one search result, AH64_Mesh.res, and says that it imports as a vehicle with named parts](import-vehicle.jpg)

If you do not like the result, **Edit > Undo** removes the whole import in one step.

A number of problems in the message, such as "12 problems", does not mean that the import
failed. It counts details that could not be read or were only approximated, often in materials. To read them, turn on
**Save diagnostics as text** in **Import Settings** and import again. The report is then
in Blender's Text Editor.

### What to look for

Meshes whose names end in `_Mesh.res` are the best choice, because they bring their
materials. These examples are from the PC game, except for the last one:

| To import | Search | Content | Type | Select |
|---|---|---|---|---|
| A vehicle | `ah64` | Vehicles | Meshes | `AH64_Mesh.res` |
| A weapon | `M95` | Weapons | Meshes | `BU_sni_M95_Mesh.res` |
| A building | `House_01_10x8` | Buildings | Meshes | `House_01_10x8_Mesh.res` |
| A tree | `PalmTree_02` | Vegetation | Meshes | `PalmTree_02_Mesh.res` |
| A texture | `Raven` | Characters | Textures | `Raven_01.res` |
| An animation clip | `StandIdle` | Characters | Animation | `StandIdle.res` |
| A soldier | `Objects/Soldiers/US/` | Characters | Entities & Levels (DBX) | `Assault.dbx` |
| A Battlefield 1943 tank with its tracks | `sherman` | Vehicles | Entities & Levels (DBX) | `m4-sherman.dbx` |

An animation clip goes onto its armature. If that is not in the scene, it is created.

Tips for the list:

- The search finds the text exactly as you type it, in the folder, the name, or the type
  of an asset. Upper and lower case are the same. Point at a row to see its full path.
- The button beside the search field shows file sizes.
- **Hide duplicates** shows an asset once when several archives contain it.
- **Hide LOD data** hides the `*_lod0_data.res` files. They hold the bare geometry of the
  `_Mesh.res` files, without materials.
- **Extract Raw** saves the original file to the cache instead of importing it. This also
  happens when you import a type that Blender cannot show, such as audio.

## 4. Import a whole character

A soldier is made of several meshes. To get the body, head, and headgear on one
armature, import the soldier's `.dbx` file instead of a mesh. This works with the PC game.
With Battlefield 1943, import a character's mesh as in
[step 3](#3-find-and-import-an-asset).

1. Set **Content** to **Characters** and click **Show Complete Characters**.
2. Select a soldier, such as `Objects/Soldiers/US/Assault.dbx`. To see only the US
   soldiers, search for `Objects/Soldiers/US/`.
3. Click **Import Selected**.

![A US Assault soldier in the 3D View, imported with 3 components, 23 mesh objects, and 15 animations. The sidebar lists the files of the US soldiers](import-character.jpg)

The character comes with animations. To play another one, select the armature and pick
an Action in the Action Editor. The folder also holds files that are not soldiers, such
as `ParachuteData.dbx`. They become a text.

More: [characters, vehicles, and animations](../user-guide.md#characters-vehicles-and-animations).

## 5. Import a whole map

This works with the PC game and Battlefield 1943.

1. Open **Complete Map** and choose a **Level**. Multiplayer maps start with `MP_`,
   campaign maps with `SP_`, and Vietnam maps with `NAM_`. See
   [map names](../user-guide.md#map-names).
2. Click **Import Map**. You do not need to index anything first. Blender does not respond
   until the map is done, which can take minutes the first time.
3. Switch the viewport to **Material Preview**.
4. If distant parts are cut off, raise **End** under **Clip** in the sidebar's **View** tab,
   for example to 5,000 m.

![The harbor map MP_001 in the 3D View. The sidebar reports 5,380 objects, 178 unique meshes, and 13 terrain tiles](import-map.jpg)

A map also brings its sun and sky, which replace the World of your scene. Turn off
**Import sun and sky** first to keep your own.

To import single objects of a map instead, click **Index Map Objects** and find them
under **Indexed Assets**.

## 6. Change the import settings

Set these before you import. They stay the same until you close Blender.

![The Import Settings section with material mode, destruction state, part visibility, options for lighting, vehicles, and animations, and a closed Geometry section](import-settings.png)

| Setting | Use it to |
|---|---|
| **Material mode** | Import faster without textures, or with plain materials |
| **Destruction state** | Get buildings, props, and maps **Intact**, **Damaged**, or **Destroyed** |
| **Part visibility** | Also show the wrecked and damaged parts, all at once |
| **Import sun and sky** | Bring a map's light, or keep your own |
| **Import complete vehicles** | Get a whole vehicle, or only the mesh that you select |
| **Import related animations** | Add matching clips to characters and rigged meshes |
| **Import core gameplay animations** | Also add eight basic clips to soldiers, such as idling, walking, and running |
| **Match scene to imported clip** | Set the scene's frame rate and length to those of the clip |
| **Save diagnostics as text** | Get a report that lists the problems of an import |
| **Geometry** | Change the scale, the terrain resolution, and the axes, or add shadow-only geometry |

**Reset to Preference Defaults** undoes your changes. All settings are explained in the
[user guide](../user-guide.md#import-settings).

## 7. Save your work

> **Textures are not stored in your `.blend` file.** They are loaded from the add-on's
> cache folder. Before you delete the cache or move the file to another computer, use
> **File > External Data > Pack Resources**.

On Linux and macOS, [choose another cache folder](#preferences-and-cache) first, because
the system may empty the default one.

After a restart, click **Scan** in the **Source** section to continue with the same game.
What you indexed is still there.

## Use the File menu

**File > Import > Bad Company 2 / Frostbite 1** has the main steps too. An entry is gray
until you can use it.

![The import menu with entries to open a game, scan it, import the map MP_001, and browse each type of asset](import-menu.png)

**Import Map** imports the level that is chosen in the sidebar. Each **Browse** entry
opens a larger list with the same filters and settings:

![The Browse Bad Company 2 Assets window. A search for M95 among weapon meshes found two, and the first is selected](browse-dialog.png)

## Index only some archives

You only need this if you do not want to index the whole PC game. Open **PC Frostbite
Archives**, search for a name, select an archive, and click **Index Selected**.

![The PC Frostbite Archives section with 454 of 1,035 archives indexed. Rows with a check mark show how many assets they hold](archives.png)

A check mark means that the archive is indexed. The number is how many assets it holds.
The folders tell you what is inside: `levels/mp_001/level-00`, for example, holds objects
of the map `MP_001`.

An import can only use what is indexed. If an asset comes without its textures, armature,
or animations, they are in another archive: index that one too, or click **Index All**.

## Preferences and cache

Open **Edit > Preferences > Add-ons** and expand **Bad Company 2 Frostbite Importer**.

![The add-on preferences with the last source, the asset cache folder, the buttons Open Cache Folder and Clean Up Cache, and the import defaults](preferences.png)

- **Asset cache** is the folder for textures and other files that the add-on creates.
  It can grow to many gigabytes, so choose a drive with enough space. Set it before
  you start.
- **Clean Up Cache** shows what uses the space and deletes what you tick. Read
  [the warning about saved files](../user-guide.md#clean-up-cache) first.
- **Import Defaults** are the settings that each Blender session starts with.

## Common problems

| Problem | What to do |
|---|---|
| The folder is "not an installed Bad Company 2 PC game" | Choose the folder that contains `Dist`. |
| An asset cannot be found | Clear the search field, and set **Content** and **Type** to show everything. If it is still missing, its archive is not indexed yet: use **Index All**. |
| Everything is gray | Switch the viewport to **Material Preview**. |
| A mesh has no textures | Import the `_Mesh.res` file instead of the `_lod0_data.res` file. Meshes from Xbox 360 discs never have the game's materials. |
| "Extracted unsupported resource to ..." | Blender cannot show this type. The original file is in the cache. |
| There is no **Complete Map** section | Open and scan a PC game or Battlefield 1943. Maps from Xbox 360 discs are not supported. |
| A character has few or no animations | Click **Index All** and import it again. |

[Troubleshooting](../user-guide.md#troubleshooting) in the user guide has more messages
and solutions. What the add-on can and cannot import is in the
[support table](../user-guide.md#native-blender-import-support).
