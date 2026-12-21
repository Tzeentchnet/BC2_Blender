# Texture formats

The importer converts supported Frostbite texture resources to DDS, plus an
OpenEXR copy for RGBA16F, which Blender cannot read from DDS. Storage
decoding and material interpretation are separate: the resource header tells
the importer how to obtain pixels or blocks, while a shader determines color
space, channel meaning, UV transforms, and blending.

## Header variants

Two layouts are implemented.

### Bare 92-byte header

| Offset | Type | Meaning |
|---:|---|---|
| `0x04` | `uint32` | `1` for a cube map, otherwise `0` (PC) |
| `0x08` | `uint32` | format code |
| `0x0C` | `uint32` | bit 0 is set for sRGB color (PC) |
| `0x10` | `uint32` | width |
| `0x14` | `uint32` | height |
| `0x1C` | `uint32` | mip count |
| `0x20` | `uint32[]` | mip allocation sizes within the header |
| `0x5C` | bytes | payload |

### `RES`-wrapped 156-byte header

The wrapped form begins with `RES`.

| Offset | Type | Meaning |
|---:|---|---|
| `0x48` | `uint32` | format code |
| `0x4C` | `uint32` | bit 0 is set for sRGB color (PC) |
| `0x50` | `uint32` | width |
| `0x54` | `uint32` | height |
| `0x5C` | `uint32` | mip count |
| `0x60` | `uint32[]` | mip allocation sizes within the header |
| `0x9C` | bytes | payload |

PC data normally prefers little-endian fields. Xbox 360 and PS3 conventions
prefer big-endian fields. Header detection validates format, dimensions, and
mip count, but a known platform should always be supplied.

The sRGB bit is **verified** on about 480 PC textures: color textures set it,
while masks, normal maps, and `OcRGB` textures do not. Other bits are
**unknown**, and the field is not read on consoles. PC terrain
materials and object materials with a
[decoded shader color](../shaders-and-materials.md#pc-object-shader-colors) use the
bit. Other object materials still choose a color space by texture role.

## Implemented format codes

| Codes | Output | Block dimensions | Bytes per block/pixel |
|---|---|---:|---:|
| `0`, `3`, `18` | DXT1 / BC1 | 4 x 4 | 8 |
| `1` | DXT3 / BC2 | 4 x 4 | 16 |
| `2`, `19`, `20` | DXT5 / BC3 | 4 x 4 | 16 |
| `9` | ARGB8888 | 1 x 1 | 4 |
| `10` | L8 | 1 x 1 | 1 |
| `13` | RGBA16F (PC only) | 1 x 1 | 8 |

The DDS writer emits a standard 128-byte little-endian header. L8 uses an
8-bit luminance mask. ARGB8888 uses explicit channel masks.

Format code `13` is **verified** as little-endian RGBA half floats on PC. The
one indexed retail sample, `Textures/Sky/Sky_Beach_Generic_RGBA16f.res`, is a
128 x 128 cube map whose base mip is 131,072 bytes: 8 bytes per pixel, with
values above 1.0. Earlier versions mislabeled it as DXT5. The DDS uses legacy
FourCC value `113` (`D3DFMT_A16B16G16R16F`). Blender 5.2.2 rejects RGBA16F DDS
files with either legacy or `DX10` headers, so the importer loads a generated
uncompressed half-float EXR instead. The EXR keeps the exact base-level pixels
but **drops the lower mips**; the DDS keeps them. Code `13` on Xbox 360 is
unknown and is rejected explicitly.

PC cube maps are **verified** on all 21 indexed `ITexture` samples with field
`0x04` equal to `1`: the payload is exactly six complete mip chains. The DDS
sets the cube-map capability bits for all six faces, and the source order is
kept as D3D face order (+X, -X, +Y, -Y, +Z, -Z), which is assumed rather than
independently verified. Blender loads these files as a vertical strip six
faces high. Cube flags in `RES`-wrapped and big-endian resources are not
interpreted.

Format code `3` is an **implemented BC1 storage alias**. In the verified
BF1943 package, all 160 code-3 resources have the same logical block size,
Xbox allocation padding, and mip geometry as code `0`; this includes the
2048 x 1024 terrain mask atlases. Decoding the BC1 blocks does not establish
the atlas's terrain-layer semantics. PC atlases are L8 and are decoded; see
[Mask atlas](terrain-and-dbx.md#mask-atlas).

Format code `5` remains **unknown**. Five BF1943 resources use 512 x 512,
ten-mip allocations consistent with two bytes per pixel, but the channel
layout and DDS masks are not verified. They are rejected rather than labeled
as RGB565, RGBA4444, or another 16-bit format based only on allocation size or
filename.

## Xbox 360 tiled surfaces

Xbox payloads are not row-major. The implementation uses the Xenos tiled
address calculation to map each source block/pixel to linear `(x, y)`.
Allocation dimensions are aligned to 32 blocks in each direction.

For compressed formats:

1. Work in 4 x 4 BC blocks.
2. Untile using the block byte size as pitch.
3. Swap every 16-bit pair after untile.
4. Append only the logical block rectangle to the DDS.

For uncompressed formats, work in pixels and do not apply the compressed block
swap.

When NumPy is available, untile calculations run in bounded vectorized chunks
and compressed block swaps use array operations. Small resources and
environments without NumPy use the equivalent pure-Python implementation. See
[Import performance](../import-performance.md).

See [`texture.py`](../../bc2_frostbite_importer/core/texture.py).

## Mip allocation behavior

The normal case has one declared allocation size per mip. Dimensions halve at
each level but never fall below one.

Some tested Xbox resources instead declare many mips while only
`mip_sizes[0]` is nonzero. That first value describes a shared padded
allocation rather than a standalone logical base mip. Examples included:

- 512 x 512 DXT1 with 10 declared mips
- 256 x 256 DXT5 with grouped allocation

The current importer safely decodes the padded base tiled surface and emits a
one-mip DDS, allowing Blender to generate display mips. It does not claim to
recover the lower stored mips from that allocation.

This distinction matters to an exporter: do not rewrite such a resource as
ordinary consecutive mips without proving the console allocation layout.

### Verified PC MP_001 mip chains

The textures reported as low-resolution or black in PC MP_001 each have one
catalog copy, and their payload equals the complete declared mip chain in
largest-to-smallest order. Representative source headers are:

| Texture | Base size | Format | Mips |
|---|---:|---|---:|
| `Harbour_OcRGB` | 512 x 512 | DXT1 | 10 |
| `Dt_ConcreteReinforced` | 256 x 256 | DXT1 | 9 |
| `Truck_c` | 1024 x 1024 | DXT1 | 11 |
| `PileBricks_t02v01_OcRGB` | 128 x 128 | DXT1 | 8 |
| `Dt_LargeBrick_001` | 256 x 256 | DXT1 | 9 |

Blender loads those full base dimensions. The small concrete and brick maps
are authored repeating detail textures, not accidentally selected lower mips.
Their blurry/black imported appearance came from sampling non-UV halves of the
stride-48 declaration instead of the high-range byte-36 repeating coordinate.

## Material semantics

Do not infer any of the following from `DXT5` alone:

- sRGB versus non-color data (on PC, use the header bit above);
- alpha transparency;
- normal-map channels;
- channel packing;
- UV repetition;
- normal strength or blend method.

The validated MedKit detail normal is DXT5nm-style data with X in alpha and Y
in green. Its correct interpretation comes from the compiled shader, not from
the texture header. See [Shaders and materials](../shaders-and-materials.md).

## Blender image loading

After storage conversion, the importer writes a DDS cache file atomically and
loads it as a native file-backed Blender Image. It deliberately avoids
expanding pixels into Python RGBA arrays. Reimporting the same cache path lets
Blender reuse the existing image datablock.

Images are not packed by default. Deleting the cache therefore requires
reimporting the source texture unless the user has packed the image into a
saved `.blend`.

## Validation boundary

Locating an already converted PNG or DDS by filename does not validate
Frostbite texture storage. Header fields, mip allocations, BC formats, Xbox
tiling, console block byte order, channel packing, and color space require
binary fixtures or decoded retail evidence.

The BF1943 package-wide bounded pass converted 1,505 of 1,510 XenonTexture
resources: 986 DXT1, 425 DXT5, 48 ARGB8888, and 46 L8. The five explicit
format-code-5 exceptions are the only failures in that sample.

## Writer requirements

PC texture writing needs a validated header template, correct mip sizes, and
the encoded DDS-equivalent payload without a DDS header.

Xbox writing additionally requires:

- inverse 16-bit block byte order for compressed data;
- inverse Xenos tiling;
- correct padded surface allocation;
- preservation of grouped-mip conventions;
- platform-endian headers.

Keep original header bytes and allocation metadata in an export sidecar until
every unknown field is understood. A converted DDS alone does not contain
enough information for a lossless XenonTexture round trip.
