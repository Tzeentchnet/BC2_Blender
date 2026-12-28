# PC retail platform

## Container chain

The tested PC retail image uses this chain:

```text
ISO9660
  AUTORUN.DAT (Windows Installer database)
  C*.CAB (Microsoft Cabinet, LZX)
    installer record key
      installed *.fbrb path
```

The FbRB archives are not directly visible under their installed names on the
disc. The MSI database is required to connect an archive path to an installer
record and then to the cabinet holding that record.

## ISO9660 reader

The implemented reader uses 2048-byte sectors and starts volume-descriptor
processing at sector 16.

Verified/implemented behavior:

- Descriptor bytes `1..5` must equal `CD001`.
- Descriptor type `1` supplies the primary volume descriptor.
- The root directory record starts at byte `156` of that descriptor.
- Directory-record extent and size fields are stored in both little- and
  big-endian forms. The reader rejects records whose copies disagree.
- File version suffixes such as `;1` are removed.
- Lookup is case-insensitive and paths are normalized to `/`.
- Directory extents and file reads are bounded to the image size.

See [`iso9660.py`](../../bc2_frostbite_importer/core/iso9660.py).

## AUTORUN.DAT is an MSI database

Despite its extension, `AUTORUN.DAT` on the tested disc is queried through the
Windows Installer API. Four tables reconstruct the archive locations:

| Table | Used columns | Purpose |
|---|---|---|
| `Directory` | `Directory`, `Directory_Parent`, `DefaultDir` | Reconstruct the directory tree |
| `Component` | `Component`, `Directory_` | Map a component to its directory |
| `File` | `File`, `Component_`, `FileName`, `FileSize`, `Sequence` | Map an installer key to its installed path and size |
| `Media` | `DiskId`, `LastSequence`, `Cabinet` | Map file-sequence ranges to cabinets |

MSI names can contain both source and target forms separated by `:`, and short
and long names separated by `|`. The importer chooses the target/long form.
Installed paths are trimmed to the `Dist` or `Output` root when one is present.

Media rows define consecutive sequence ranges. A file's `Sequence` selects its
cabinet. Cabinet values beginning with `#` are embedded cabinets; the current
implementation only supports external cabinets present as ISO files.

The tested image exposes 625 unique `.fbrb` archives through this mapping.

See [`msi.py`](../../bc2_frostbite_importer/core/msi.py).

## Cabinet extraction

The tested cabinets use the `MSCF` format with LZX compression. Cabinet member
names are MSI file keys, for example an identifier resembling
`DistWin32..._fbrb`, rather than the final installed path.

The current extraction path:

1. Copies only the required cabinet from the ISO into the cache.
2. Calls Windows `expand.exe` with `-F:<installer-file-key>`. It runs inside the
   cache folder with relative paths, because it cannot open paths with
   characters outside its code page.
3. Verifies that the extracted member exists and has the MSI-declared size.
4. Atomically moves it into the archive cache.

Consequences:

- Extraction from the PC retail ISO currently requires Windows.
- The default background scan only builds the archive list. The add-on derives
  its editable map picker from folders containing both `level-00.fbrb` and
  `terrain-00.fbrb`; no bundled retail asset manifest is required. Folders
  ending in `_common` hold shared assets, not a level, and are left out.
- An FbRB is extracted and indexed when selected. **Index Map Objects** targets
  only the chosen level's `level-00` archive and `mp_common`, avoiding
  full-DVD expansion.
- A failed extraction reports the message that `expand.exe` printed, read in the
  console code page.
- Background cancellation is checked between archives. Windows
  `expand.exe` is allowed to finish the active cabinet-member extraction
  before the worker stops.
- Cache files are derivatives and can be regenerated from the ISO.

See [`source.py`](../../bc2_frostbite_importer/core/source.py).

## Installed game folder

**Implemented:** the importer also accepts an installed PC game. Choose the
game folder, its `Dist` folder, or `Dist/win32`. The archives are read in
place, so this path needs neither Windows Installer nor `expand.exe` and is not
limited to Windows.

- `*.fbrb` files below `Dist/win32` and `Package` are listed with paths
  relative to the game folder. Directory names match in any letter case. Two
  files whose paths differ only in case are rejected.
- The source fingerprint covers the path, size, and modification time of every
  archive and of `package.mft`, so a patched game gets a new catalog.
- An archive that changed after the scan is rejected until the next scan.
- Files are opened for reading only. A cache directory inside the game folder
  is refused.

### Bundle manifest and patched archives

`Dist/win32/package.mft` is a text file. A `BundleSource` line names a bundle,
and the `BundleTarget` lines after it list the archives to load:

```text
BundleSource game:levels/mp_006sdm/level-00.fbrb
BundleTarget game:levels/mp_006sdm/level-00.fbrb
BundleTarget game:levels/mp_common/level-00.fbrb
```

`game:` means `Dist/win32/`. **Verified (PC retail disc):** the manifest has 330
sources and 429 targets. All 33 levels list their own archive and then
`mp_common` or `sp_common`, and every listed archive exists. No level's terrain
archive is listed.

`package:` means `Package/`, which holds patched and add-on archives. This
comes from [openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter); the
disc manifest has no such line.

For a map, archives are searched in this order; the first one that holds an
asset wins:

1. The level's own archives, then its terrain archives.
2. The shared archives.

Within each step, the manifest's order is used. If the manifest does not name a
bundle, its `Package` copy is searched before its `Dist/win32` copy. Outside
map import, a `Package` copy of an asset is preferred once its archive is
indexed.

**Validation scope:** one installed and patched copy with the Vietnam expansion was
read. Its `InstallationData.xml` gives version 795745. It has 1,035 archives with
421,205 active assets, all of which index without an error, and 74 levels. Its
manifest has 899 sources and 1,692 targets, 940 of them in `Package`, and every
target exists. Where a bundle names its archive in both folders, 176 times, the
`Package` copy comes first. `MP_001`, `MP_009CQ`, and all 20 Vietnam maps pass
Blender import, save, and reopen; see
[Vietnam maps in Blender](../validation-and-unknowns.md#vietnam-maps-in-blender).
The patch changes some maps slightly: `MP_005` has 4,811 placements instead of
4,807.

A folder built from the disc's own archives for `MP_007` and `SP_04` gave the same
asset lists, level graphs, and placed MeshData bytes as the ISO, and was unchanged
afterwards.

See [`installed.py`](../../bc2_frostbite_importer/core/installed.py).

## Complete multiplayer maps

Whole-map import indexes the level and shared multiplayer archives
automatically. The verified `MP_001` dependency set is:

```text
Dist/win32/levels/mp_001/level-00.fbrb
Dist/win32/levels/mp_001/terrain-00.fbrb
Dist/win32/levels/mp_common/level-00.fbrb
```

The shared archive is not optional: it supplies common blueprints, meshes, and
textures referenced by the level. Archive selection is exact and
case-insensitive, and duplicate asset paths prefer the requested level archive
order.

PC complete-map assembly uses the level DX11 shader database for source-backed
materials. BF1943 complete-map assembly is also implemented from its Xbox LIVE
package; its distinct version-117 Xbox database supplies source material keys
and texture bindings while compiled Xenos shader arithmetic and exact UV
routing remain unsupported. See
[Levels and complete maps](../formats/levels-and-maps.md).

## PC resource conventions

Observed conventions, not universal guarantees:

- MeshData fields and geometry are little-endian.
- TerrainHeightfield bounds, resolution, and height samples are little-endian.
  The last row and column repeat the next tile's first; see
  [Tile edges](../formats/terrain-and-dbx.md#tile-edges).
- MeshData coordinates follow the tangent frame; see
  [PC texture coordinates](../formats/meshes.md#pc-texture-coordinates).
- `VisualTerrain` is little-endian and unaligned. See
  [PC VisualTerrain](../formats/terrain-and-dbx.md#pc-visualterrain).
- Bare `ITexture` headers are commonly 92 bytes and little-endian.
- DirectX UV orientation can require a V flip when creating Blender UVs.
- PC and Xbox versions of the tested MedKit geometry matched after byte-order
  handling.

## Export implications

Replacing a PC resource in place is not just an FbRB write:

1. The resource can change FbRB metadata, payload offsets, and compression.
2. The resulting archive can change the cabinet member size.
3. Rebuilding the cabinet can invalidate MSI file sizes and media layout.
4. Rebuilding or patching the ISO adds another allocation layer.

A first exporter should therefore target a separate mod workspace understood by
an existing mod loader. It should not rewrite retail ISOs, MSI databases, or
cabinets.
