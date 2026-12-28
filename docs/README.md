# Bad Company 2 format notes

This directory records the format knowledge used by the Blender importer. It is
intended for people implementing another importer, extending this one, or
planning a conservative exporter.

The notes describe observed Battlefield: Bad Company 2 retail data and the
behavior implemented in this repository. Frostbite 1 games and builds can
differ. Do not assume that an observed field is universal without testing more
samples.

Using the Blender extension? [How to import assets](ui/USAGE.md) shows the steps with
pictures. The [user guide](user-guide.md) covers the workflow, settings, supported
assets, cache, troubleshooting, and limitations.
Changes in each version are in the [changelog](../CHANGELOG.md).

## Confidence labels

The documents use these terms deliberately:

- **Verified**: checked against supplied retail media, decoded output, or both.
- **Implemented**: behavior covered by the current parser and usually by a
  synthetic regression test.
- **Heuristic**: works on tested assets but is not a complete format
  specification.
- **Unknown**: not sufficiently understood for safe writing.

## Reading order

| Topic | Document |
|---|---|
| PC ISO, Windows Installer, cabinets, and installed game folders | [PC platform](platforms/pc.md) |
| Xbox 360 XGD2/XDVDFS layout | [Xbox 360 platform](platforms/xbox-360.md) |
| Cross-platform Frostbite archives | [FbRB archives](formats/fbrb.md) |
| Resource type names and current support | [Resource type catalog](formats/resource-types.md) |
| MeshData, mesh sets, and WaterMesh | [Meshes](formats/meshes.md) |
| Granny skeletons, skinning, and transform animation | [Granny characters and animation](formats/granny-animation.md) |
| ITexture, XenonTexture, tiling, and DDS | [Textures](formats/textures.md) |
| TerrainHeightfield, TerrainMaterialMap, VisualTerrain, binary DBX grammar, and semantic support boundaries | [Terrain and DBX](formats/terrain-and-dbx.md) |
| Level graphs, transforms, instancing, and building destruction research | [Levels and complete maps](formats/levels-and-maps.md) |
| Weather states, sun direction, light, sky, and fog | [Weather, sun, and sky](formats/weather.md) |
| Shader database findings and normal decoding | [Shaders and materials](shaders-and-materials.md) |
| NumPy acceleration and native Blender image loading | [Import performance](import-performance.md) |
| Import/export architecture, external writer evidence, and round-trip constraints | [Import and export design](import-export-design.md) |
| Evidence, test coverage, and open questions | [Validation and unknowns](validation-and-unknowns.md) |
| Building the extension and running its tests | [Development](development.md) |
| Candidate improvements and suggested order | [Improvement roadmap](roadmap.md) |

## Data path

The supported read paths are:

```text
ZIP -> cached source member -> one of the paths below
PC ISO9660 -> AUTORUN.DAT (MSI) -> CAB -> FbRB -> resource
PC game folder --------------------------> FbRB -> resource
Xbox XGD2 -> XDVDFS ---------------------> FbRB -> resource
Xbox LIVE -> STFS -----------------------> FbRB -> resource
```

The native paths converge at the FbRB parser. A ZIP wrapper is materialized
once because ISO9660, XDVDFS, and STFS require efficient random access; it
does not change the inner platform or resource interpretation. The importer
then catalogs active
entries in SQLite and dispatches selected resources to mesh, texture, terrain,
water, Granny skeleton/animation, modular entity assembly, or DBX readers.

Complete-map assembly is enabled for PC retail sources and the verified
BF1943 Xbox LIVE source. Both use the semantic level resolver, but archive
selection remains platform-specific. PC uses its DX11 shader database, and BF1943
its version-117 Xbox database. The importer reads the programs of both into the same
form. Xbox BC2 XGD2 maps remain disabled. Granny decoding likewise selects
byte order and file-info offsets from the platform; BF1943 big-endian
skeletons and animations are verified, while Xbox BC2 Granny compatibility
remains unknown.

The source media is always read-only. Cached ZIP source members, cabinets,
extracted archives, resources, and converted DDS files are derivatives that the
importer can create again. Saved `.blend` files load their textures from there; see
[Cache behavior](user-guide.md#cache-behavior).

## Implementation map

| Area | Implementation |
|---|---|
| ISO9660 | [`core/iso9660.py`](../bc2_frostbite_importer/core/iso9660.py) |
| XDVDFS | [`core/xdvdfs.py`](../bc2_frostbite_importer/core/xdvdfs.py) |
| STFS | [`core/stfs.py`](../bc2_frostbite_importer/core/stfs.py) |
| ZIP source wrapper | [`core/zip_source.py`](../bc2_frostbite_importer/core/zip_source.py) |
| MSI mapping | [`core/msi.py`](../bc2_frostbite_importer/core/msi.py) |
| Installed PC game folder | [`core/installed.py`](../bc2_frostbite_importer/core/installed.py) |
| Platform source abstraction | [`core/source.py`](../bc2_frostbite_importer/core/source.py) |
| Archive indexing, asset reads, and unpacked archives | [`core/repository.py`](../bc2_frostbite_importer/core/repository.py) |
| Cache contents and cleanup | [`core/cache.py`](../bc2_frostbite_importer/core/cache.py) |
| FbRB | [`core/fbrb.py`](../bc2_frostbite_importer/core/fbrb.py) |
| SQLite catalog | [`core/catalog.py`](../bc2_frostbite_importer/core/catalog.py) |
| Mesh and water | [`core/mesh.py`](../bc2_frostbite_importer/core/mesh.py) |
| Granny skeleton and animation | [`core/granny.py`](../bc2_frostbite_importer/core/granny.py) |
| Texture conversion | [`core/texture.py`](../bc2_frostbite_importer/core/texture.py) |
| Terrain | [`core/terrain.py`](../bc2_frostbite_importer/core/terrain.py) |
| Terrain layers and decals | [`core/visualterrain.py`](../bc2_frostbite_importer/core/visualterrain.py) |
| PC and BF1943 weather states | [`core/weather.py`](../bc2_frostbite_importer/core/weather.py) |
| DXBC reflection, instructions, and UV routes | [`core/dxbc.py`](../bc2_frostbite_importer/core/dxbc.py) |
| Decoding of object, terrain, decal, and sky shaders | [`core/shadergraph.py`](../bc2_frostbite_importer/core/shadergraph.py) |
| Shader nodes from decoded shaders | [`expression_nodes.py`](../bc2_frostbite_importer/expression_nodes.py) |
| DBX | [`core/dbx.py`](../bc2_frostbite_importer/core/dbx.py) |
| Character/vehicle assembly links | [`core/assembly.py`](../bc2_frostbite_importer/core/assembly.py) |
| Level resolution | [`core/level.py`](../bc2_frostbite_importer/core/level.py) |
| PC DX11 and BF1943 Xbox shader databases | [`core/shaderdb.py`](../bc2_frostbite_importer/core/shaderdb.py) |
| Reading of BF1943 Xbox shader programs | [`core/xenos.py`](../bc2_frostbite_importer/core/xenos.py) |
| Blender conversion | [`blender_addon.py`](../bc2_frostbite_importer/blender_addon.py) |
| Regression fixtures | [`tests/test_core.py`](../tests/test_core.py), [`tests/test_cache.py`](../tests/test_cache.py), [`tests/test_visual_terrain.py`](../tests/test_visual_terrain.py), [`tests/test_xenos.py`](../tests/test_xenos.py), [`tests/test_weather.py`](../tests/test_weather.py) |
| Blender smoke test | [`tests/blender_smoke.py`](../tests/blender_smoke.py), with made-up sources from [`tests/synthetic_sources.py`](../tests/synthetic_sources.py) |
| Operator access for Blender tests | [`tests/blender_operators.py`](../tests/blender_operators.py) |
| Automatic checks on GitHub | [`.github/workflows/tests.yml`](../.github/workflows/tests.yml) |

## General rules for format work

1. Select byte order from the platform when it is known. Use content
   heuristics only as a recovery path.
2. Bound every count, offset, and allocation before reading it.
3. Keep container offsets distinct from offsets into decompressed payloads.
4. Treat texture storage and texture meaning as separate problems. A DXT5
   resource is not necessarily an RGBA color texture.
5. Preserve unknown bytes and original metadata before attempting export.
6. Record whether a conclusion came from code, synthetic fixtures, or a real
   retail sample.
7. Never commit disc images, extracted game assets, shader bytecode, or other
   copyrighted payloads to this repository.
8. Treat cross-version tools as corroborating references only. Record which
   principles transfer, which findings are heuristic, and which versioned
   offsets or DCC choices are unsafe for BC2. Treat BC2-oriented external
   writers the same way until no-edit and in-game validation succeeds. See
   [Meshes](formats/meshes.md#declaration-and-dcc-interoperability-principles)
   and the
   [import/export design](import-export-design.md#external-writer-evidence).
