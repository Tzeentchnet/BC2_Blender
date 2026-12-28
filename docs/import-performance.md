# Import performance

## Design goal

Acceleration must preserve decoded output and must not make the dependency-free
core unusable outside Blender. NumPy is therefore optional:

- Blender 5.2's bundled NumPy enables accelerated paths automatically.
- Core modules continue to import and run when NumPy is absent.
- Pure-Python paths remain regression-tested against accelerated output.
- Unsupported or malformed data still raises the same explicit parser errors.

## Blender mesh construction

The original Blender adapter used `Mesh.from_pydata`, assigned UVs one loop at
a time, and enabled smooth shading one polygon at a time.

The accelerated path converts parsed tuples to contiguous NumPy arrays and
uses Blender RNA bulk access:

- `vertices.foreach_set("co", ...)`
- `loops.foreach_set("vertex_index", ...)`
- `polygons.foreach_set("loop_start", ...)`
- `polygons.foreach_set("loop_total", ...)`
- `MeshUVLoopLayer.uv.foreach_set("vector", ...)`
- `polygons.foreach_set("use_smooth", ...)`
- `normals_split_custom_set_from_vertices(...)` for stored PC normals

Axis conversion and unit scaling are vectorized before coordinates are sent to
Blender. Terrain uses the same topology helper. Bone assignments are grouped by
bone and identical weight so `VertexGroup.add` can receive batches of vertex
indices.

Whole-map import combines MeshData subsets into one datablock per resolved
geometry/material variant. `MP_001` has 5,380 static visual placements but only
178 unique MeshData resources and 211 shader-set variants. Placement objects
link those shared datablocks instead of duplicating geometry per instance.

If NumPy is unavailable, the adapter retains `from_pydata`, per-loop UV
assignment, and per-polygon smoothing.

## Xbox texture conversion

Xbox untile address calculations are vectorized with NumPy for allocations of
at least 1024 blocks or pixels. Work is limited to chunks of 262,144 source
elements so large L8 textures do not require one set of full-surface coordinate
arrays.

The 16-bit byte swap used by compressed BC blocks is also vectorized for inputs
of at least 4096 bytes. Smaller inputs use the Python path to avoid array setup
overhead.

Both implementations produce bytes, and parity tests cover:

- pitches of 1, 4, 8, and 16 bytes;
- L8, uncompressed color, and BC block-sized addressing behavior;
- inputs large enough to cross vectorization chunk boundaries;
- accelerated and fallback 16-bit swaps.

## Native Blender image path

Converted resources are written atomically to source-specific DDS cache files
and loaded with:

```python
bpy.data.images.load(dds_path, check_existing=True)
```

This is the preferred Blender 5.2 path because it:

- keeps the image file-backed with `Image.source == "FILE"`;
- delegates DDS and BC-format handling to Blender's native image subsystem;
- avoids constructing four-channel Python or NumPy float pixel buffers;
- allows Blender to reuse an image already loaded from the same absolute path;
- preserves the cache as a disposable derivative of the source ISO.

The importer does not read `Image.pixels`, decode DDS into Python RGBA, or pack
images into the `.blend` by default. Packing is useful for standalone example
files but adds memory, save-time, and file-size costs to the normal browsing
workflow.

## Material workload controls

The session material mode makes dependency cost explicit:

- **Materials and Textures** performs source surface resolution, shader
  database reads, texture extraction/conversion, and Blender image/node
  creation.
- **Materials Only** retains source-named material assignments while skipping
  shader-binding discovery and texture image work.
- **Simple Placeholders** skips source material dependency resolution and uses
  neutral materials.

All three modes parse and create the selected geometry. Directly importing a
texture remains an image conversion operation regardless of this setting.
Detailed diagnostics Text datablocks (**Save diagnostics as text**) are also
optional and disabled by default, but diagnostics are still collected and the
number of problems is reported; disabling the Text output is not an
error-suppression mode.

## Repository and map caches

An open `AssetRepository` caches parsed FbRB metadata by archive ID. A gzip
payload can only be read from its start, so reading one asset costs everything
stored before it. Compressed payloads are therefore unpacked once into the
source's cache folder, and later reads seek directly to the asset.

A whole-map import unpacks its archives before it reads them. For other
imports, `AssetRepository` adds up how much each archive has had to decompress.
Once that reaches the size of the whole payload, the archive is unpacked. The
total work is then at most about twice the best possible choice, and an archive
with one small read is never stored. If the archive cannot be unpacked, for
example because the disk is full, reads continue from the compressed file.

Time for a single import, before and after this rule. The source was an
installed PC game with a complete catalog and no unpacked archives, and four
imports ran at once on one machine (one run each, Blender 5.2.2). **First**
also builds the shader-key inventory; **later** already has it:

| Asset | First, before | First, after | Later, before | Later, after | Archives unpacked |
|---|---:|---:|---:|---:|---:|
| `Raven_Mesh.res` | 19.7 s | 16.5 s | 10.7 s | 7.3 s | 2 (569 MB) |
| `Tables_Mesh.res` (prop) | 3.8 s | 2.5 s | 3.8 s | 2.5 s | 1 (178 MB) |
| `BU_lmg_M60_Mesh.res` | 18.5 s | 5.6 s | 18.5 s | 5.6 s | 1 (588 MB) |
| `T90_Mesh.res` | 77.4 s | 59.7 s | 23.4 s | 7.7 s | 1 (588 MB) |
| `US_Scout_Mesh.res` | 84.4 s | 65.4 s | 31.9 s | 16.0 s | 2 (862 MB) |
| `Soldiers/US/Assault.dbx` | 147.4 s | 73.6 s | 90.5 s | 20.8 s | 1 (588 MB) |

The first T90 import reads from 110 archives. Unpacking every one of them would
have stored 11 GB, and this rule unpacks one.

For the three `MP_001` archives, one measured run spent about 7.35 seconds
materializing approximately 730 MB of payloads. The complete level resolver
then fell from approximately 165 seconds with repeated gzip traversal to about
1.0 second with direct cached reads. These numbers are hardware- and
cache-dependent, but the asymptotic difference is structural.

Parsed metadata caches are cleared when a fresh disc scan resets the catalog.
Materialized payload files are fingerprint-scoped disposable derivatives and
are reused across Blender sessions while their size matches the archive
metadata.

Each cached file is written under a temporary name of its own and renamed when
it is complete, so several Blender windows can fill the same cache. If another
window already wrote the file and is reading it, its copy is used.

The catalog is shared in the same way. Each of these steps is one SQLite transaction, so
another window sees either all of it or nothing:

- creating the tables of a new catalog;
- writing the archive list of a source. A window that finds the same list keeps it;
- indexing one archive. An archive that is already indexed is skipped, so its assets keep
  their numbers while another window uses them.

A window waits up to 60 seconds for another one. Earlier versions emptied the catalog and
filled it in many steps. A second window could then lose textures or stop with a database
error.

Direct PC soldier animation discovery unpacks earlier than the general rule. If
a preferred archive contains multiple `Objects/Soldiers` descriptor candidates,
the importer materializes that compressed payload once before testing bounded
`Meshes3p` reverse references. This avoids restarting gzip traversal for every
candidate while retaining the lightweight catalog: the scan still does not
parse or cache every DBX document, texture, or resource payload.

Choosing an ISO scans it immediately. Xbox scanning already indexes every
archive. The default PC scan reads the MSI archive records without extracting
each FbRB. Map choices are derived from
archive folders that contain both `level-00.fbrb` and `terrain-00.fbrb`.
**Index Map Objects** then indexes only the selected level's `level-00`
archive and `mp_common`; textures and other dependencies remain limited to
those relevant archives until import. **Index All** is an explicit action that
reads every archive metadata table. For a disc image it is labeled **Index All
(Slow)**, because it also extracts every archive.

Disc scans, targeted archive indexing, and optional full PC indexing run in a
worker thread with a worker-owned repository and SQLite connection. Blender's
modal operator handles progress and result application on the main thread and
passes unrelated UI events through. Cancellation is checked between archives,
so an active PC cabinet extraction finishes before cancellation takes effect.
Reopening or manually scanning an unchanged source reuses the valid catalog
and indexes only requested or still-pending archives.

Mesh resource bytes are parsed once per unique path during a map import.
Converted DDS images and Blender material datablocks are also reused by source
path and shader key respectively. Whole-map progress covers archive indexing,
direct-reference resolution, compact groups, mesh/material construction,
placement creation, terrain, and water.

PC level databases reuse a few terrain programs under many keys. The shader
parser decodes each distinct program once per file. For `MP_001` this cut the
parse from 8.3 s to 3.2 s with identical output, on one test machine. Assigning
terrain layers takes about 3 s there, mostly spent creating shader nodes.

The level database holds about 8,000 materials and a map uses a few hundred, so
UV routes are traced when a material first reads them. Decoded instructions and
object shaders are reused, vertex fields are unpacked in bulk, and mesh lookups
use the catalog's path index.

Blender updates a material's whole node tree after every change, so the time per
node grows with the size of the graph. Decoded shader nodes are placed in one
call, and inputs that already hold the right value are left alone. Creating nodes
is now the largest single cost of a map import.

Time to import a map, with archives already indexed and cached (two runs each,
old and new side by side, Blender 5.2.2):

| Map | Before | After |
|---|---:|---:|
| `MP_001` | 29.1 to 30.3 s | 18.9 to 19.3 s |
| `MP_007` | 28.3 to 28.8 s | 19.1 to 19.6 s |

Both versions create the same meshes, materials, objects, and images on `MP_001`,
`MP_005`, `MP_007`, and `SP_04`.

Reading opacity and normal maps from the shaders later did not slow PC maps down: `MP_001`
took 14.2 to 14.4 s before and 14.2 s after, on another day. The same holds since matte
surfaces and named terrain constants were added: 18.0 to 19.1 s before and 18.1 to 19.1 s
after, alternating both versions on one day.

BF1943 maps used to have simple materials. `WAKE_ISLAND_S` went from 5.2 to 5.7 s to 19.3 to
19.6 s on that day. Object materials have about 18,600 shader nodes and the ground about
8,000, and creating and linking them takes most of the added time.

## Selective shader-database discovery

**Implemented:** direct full-material imports persist the complete material-key
inventory of every inspected PC DX11 shader database in the SQLite catalog.
BF1943 complete-map imports persist the same inventory for inspected
version-117 Xbox databases. A subsequent lookup considers:

- indexed databases containing an exact requested key or a unique matching
  shader-partition suffix;
- unindexed databases whose contents are not known yet;
- source-archive and duplicate-mesh provenance when ranking those candidates;
- on PC, whether a database belongs to a snow map. Those come last, see
  [Material-database provenance and cache](shaders-and-materials.md#material-database-provenance-and-cache).

An asset from a shared archive whose materials only exist on snow maps is therefore looked up
on all other maps first. With 107 unread databases, that took 51 seconds, once for each cache.

Known indexed databases that cannot resolve any remaining surface are skipped.
The shader database parser still validates the complete container structure,
but it decodes texture bindings only for requested material keys or shader
partitions. For PC DX11 only, it symbolically traces the DXBC coordinate routes
of those materials when they are first read.
Xbox bytecode is never sent through the DXBC analyzer. While a database is parsed, a Xenos
pixel shader is traced for coverage once for all the variants that share it, and only if one
is cut out or blended; all 3,797 programs of the five BF1943 levels take about two seconds.
Color, opacity, normal map, and texture coordinates are read when a material first needs
them, and decoded instructions are reused.
Missing source keys remain explicit diagnostics; they no longer force every known nonmatching
database to be parsed again. Catalog records are invalidated automatically
when their owning archive is reindexed.

The same catalog is the reusable material reference index for complete maps,
characters, vehicles, and direct PC rigid/tree props. A prop import contributes
no asset-specific material table: its same-name DBX descriptor supplies
surface keys, and the shared `shader_material_keys` inventory supplies
candidate databases. One retail survey with all non-voice archives indexed
resolved 2,543 of 2,653 rigid/tree source surfaces through exact or unique
complete-partition catalog matches. The 110 unmatched surfaces stay explicit
rather than causing all 35 known shader databases to be reparsed or accepting
a fuzzy last-name match.

This optimization is separate from NumPy. The expensive path was Python DXBC
symbolic execution over unrelated shader variants, not vertex upload. The
bulk string reader used by shader-database indexing also replaces
byte-at-a-time C-string reads without changing the decoded text or bounds.

## Measured Blender 5.2 results

The reproducible benchmark is
[`tests/benchmark_blender_import.py`](../tests/benchmark_blender_import.py).
Repeated Windows runs used Blender 5.2.2 LTS and bundled NumPy 2.3.4.

| Operation | Observed result |
|---|---:|
| 65,536 vertices, 130,050 triangles, UVs, smooth flags | 5.2x to 6.2x faster |
| 1024 x 1024 Xbox L8 untile | 41x to 69x faster |
| Initial native 1024 x 1024 L8 DDS load | 45 to 55 ms, file-backed |
| Reuse of the same native DDS image | 16 to 22 microseconds |

Stored normals added about 5% to a full `MP_001` import, save, and reopen (25.6
seconds against 24.4, one run each, side by side) and 2.6% to the saved file
size.

These are directional microbenchmarks, not performance guarantees. Hardware,
Blender builds, mesh layout, cache state, and asset size affect timings.

One PC retail T90 test on Blender 5.2.2 LTS with bundled NumPy 2.3.4 measured
the complete direct `T90_Mesh.res` operator path. It created 63 mesh objects,
two track armatures, seven materials, and 15 file-backed images:

| T90 full-material condition | Observed result |
|---|---:|
| Previous implementation under `cProfile` | 633.88 seconds |
| Selective implementation under `cProfile`, copied catalog with shader-key tables cleared | 29.66 seconds |
| Selective implementation under `cProfile`, populated shader-key catalog | 3.66 seconds |
| Selective implementation without profiler, copied catalog with shader-key tables cleared | 19.38 seconds |
| Selective implementation without profiler, populated shader-key catalog | 1.75 seconds |
| Materials Only under `cProfile` | 1.52 seconds |
| Simple Placeholders under `cProfile` | 1.46 seconds |

The copied-catalog case intentionally removed only the shader-key inventory;
source extraction and converted texture caches remained available. It
therefore measures first-use shader discovery rather than a completely cold
disc/cache setup. In the old profile, 632.25 seconds were inside shader
discovery, 35 complete databases were parsed, and DXBC route analysis expanded
to about 1.45 billion Python calls. Blender mesh construction took about 0.17
seconds, confirming that NumPy batching was already effective and not the T90
bottleneck.

An early version assembled, saved, reopened, and validated `MP_001` in about 5.5
seconds with a warm cache. It had no terrain layers, decals, stored normals, or
decoded object colors. For current times, see
[Repository and map caches](#repository-and-map-caches).
Cold cabinet extraction, payload materialization, and texture conversion add
source- and hardware-dependent time.

## DCC conversion performance boundary

Declaration-driven decoding does not require repeated seeks for every field of
every vertex or per-element DCC API calls. A bounded implementation should:

1. resolve each declaration field offset once;
2. validate the complete vertex/index buffer before decoding;
3. decode contiguous arrays in bounded batches;
4. cross the Blender RNA boundary with bulk transfers where possible.

The existing NumPy/RNA boundary follows these principles while retaining a
pure-Python path for exact comparison.

## Remaining candidates

Potential future work should be benchmarked before implementation:

- structured NumPy views for MeshData position and UV decoding;
- vectorized TerrainHeightfield sampling and face generation;
- lower overhead when repeatedly opening the same staged PC archive;
- explicit progress reporting for large conversions.

Blender datablock creation remains on Blender's supported thread. The current
background worker stops at source scanning, archive extraction, FbRB metadata
parsing, and SQLite updates; it does not create or mutate Blender datablocks.
