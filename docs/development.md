# Development

[Back to the documentation index](README.md).

How to build the extension and run its tests. The project's rules for code and
documentation are in [`AGENTS.md`](../AGENTS.md). What the tests have shown so
far is in [Validation and unknowns](validation-and-unknowns.md).

The examples use PowerShell and expect `blender` on `PATH`. Otherwise write the
full path of `blender.exe` instead.

## Build the extension

```powershell
.\scripts\build_extension.ps1
```

If Blender is not on `PATH`:

```powershell
.\scripts\build_extension.ps1 `
  -BlenderPath "C:\Program Files\Blender Foundation\Blender 5.2\blender.exe"
```

The ZIP is written to `dist\` and named after the ID and version in
`blender_manifest.toml`. The script stops if that file already exists. ZIP files
are not committed. The package holds the add-on, the documentation, and the
license, without `dist\`, `scripts\`, `tests\`, `AGENTS.md`, and the README
pictures in `docs\images\`.

For a release, update the version in `blender_manifest.toml` and in
`bc2_frostbite_importer/__init__.py`, and give the **Unreleased** section of
[`CHANGELOG.md`](../CHANGELOG.md) its version and date.

## Tests without game files

These use made-up data and need no game.

The core tests cover the parsers and the cache. They need Python, and NumPy for
the accelerated paths:

```powershell
python -m compileall -q bc2_frostbite_importer
python -m unittest discover -s tests -v
```

The smoke test runs the add-on in Blender 5.2:

```powershell
blender --background --factory-startup --python tests\blender_smoke.py
```

It also uses the add-on the way a user does: it opens a made-up installed game and
a made-up BF1943 package, then indexes, imports, and cleans the cache through the
buttons' operators. New tests should do the same with `OperatorSession` from
[`tests/blender_operators.py`](../tests/blender_operators.py). Calling internal
functions skips the checks that an operator makes first.

GitHub runs these tests for every pull request and every push to `main`: the core
tests on Windows and Linux, and the smoke test and package build with Blender on
Windows. See [`tests.yml`](../.github/workflows/tests.yml).

A benchmark compares the accelerated and plain import paths:

```powershell
blender --background --factory-startup --python tests\benchmark_blender_import.py
```

## Tests with your own game files

These need a game that you own, so they only run on your computer. Keep the game,
the cache, and all output outside the repository, and do not write your local
paths into the documentation.

### Import checks

Each check opens the source, indexes, and imports through the add-on's operators.
It compares the result with recorded values, saves a `.blend`, opens it again, and
compares that too. The last lines show the results or an error.

```powershell
blender --background --factory-startup --python tests\<SCRIPT> -- `
  --iso <PC_SOURCE> --cache <CACHE_DIRECTORY> --output <OUTPUT_BLEND>
```

`<PC_SOURCE>` is a PC retail ISO or an installed game folder.

| Script | What it imports and checks |
|---|---|
| `blender_character_integration.py` | US Assault: body, head, and headgear on one armature, 23 materials, native images, `StandIdle` and `RunForward`, and sampled poses |
| `blender_scout_integration.py` | Beach US Scout: 11 skinned subsets, 147 bones, and 14 Actions, four of them facial clips added to `FacePose` |
| `blender_jap_infantry_integration.py` | Japanese infantry: eight subsets and 14 Actions, limits for eye and lid movement, and the end of the `WalkBackward` loop |
| `blender_raven_integration.py` | Raven: 17 bones, two UV layers, six Actions, and their authored scale |
| `blender_prop_material_integration.py` | Seven props from cutscene, building, weapon, wire, and vegetation folders, with source materials and images |
| `blender_vehicle_integration.py` | AH60: 36 named parts, visible and hidden states, part positions, UV layers, and the main, glass, interior, and minigun materials |
| `blender_mi28_integration.py` | MI28: 24 parts, its own UV layout, both main materials, and the windshield glass |
| `blender_vehicle_track_integration.py` | BMD3 and T90 with two separately placed tracks each, `T90_Mesh.res` importing the whole tank, and `T90Tracks_Mesh.res` staying alone |
| `blender_vehicle_family_integration.py` | Zero Fighter, Corsair, and UAV, plus the vertex layouts of AH60, AH64, MI28, M1A2, and T90 |
| `blender_map_integration.py` | One complete map; see below |
| `blender_bf1943_animation_integration.py` | BF1943 stationary-HMG clip on its skeleton. Use `--source <BF1943_PACKAGE>` instead of `--iso` |

The map check takes the level name, and any supported source with `--source`:

```powershell
blender --background --factory-startup --python tests\blender_map_integration.py -- `
  --source <SOURCE> --cache <CACHE_DIRECTORY> `
  --output <OUTPUT_BLEND> --level MP_001
```

- `MP_001`, `MP_005`, `MP_007`, and `SP_04` from the retail disc, and BF1943
  `CORAL_SEA` and `IWO_JIMA_S`, have recorded counts. Other levels run the general
  checks.
- `--terrain-resolution 128` makes the run lighter.
- `--destruction-state DAMAGED` or `DESTROYED` imports another state.
- `--no-materials` skips materials, and `--pack-images` stores the images in the
  `.blend`.

Several checks can run at the same time, also with the same cache.

### Catalog audits

These read many assets and write a report instead of a scene.

| Script | Run with | What it checks |
|---|---|---|
| `blender_map_material_catalog_audit.py` | Blender | All PC maps: placements, material keys, textures, UV routes, and terrain layers. The report can exceed 70 MB |
| `blender_vehicle_catalog_audit.py` | Blender | All PC vehicle meshes: geometry, materials, textures, and UV routes |
| `prop_material_catalog_audit.py` | Python | The materials of all PC props and trees |
| `bf1943_shader_catalog_audit.py` | Python | All BF1943 shader databases, and the materials of its five maps |

```powershell
blender --background --factory-startup --python tests\<SCRIPT> -- `
  --iso <PC_SOURCE> --cache <CACHE_DIRECTORY> --output <OUTPUT_JSON>

python tests\prop_material_catalog_audit.py `
  --iso <PC_SOURCE> --cache <CACHE_DIRECTORY> --output <OUTPUT_JSON>

python tests\bf1943_shader_catalog_audit.py `
  --source <BF1943_PACKAGE> --cache <CACHE_DIRECTORY>
```

The map audit can be split: add `--shard N/M`, and give each run its own cache
directory and output file.

An audit fails when something is unexplained, such as a structural error, a
missing texture, or a material without its key. Known gaps in the game data are
listed in the report instead.
