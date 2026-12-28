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
| `0x04` | `uint32` | `1` for a cube map, otherwise `0` |
| `0x08` | `uint32` | format code |
| `0x0C` | `uint32` | bit 0 is set for sRGB color |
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
| `0x4C` | `uint32` | bit 0 is set for sRGB color |
| `0x50` | `uint32` | width |
| `0x54` | `uint32` | height |
| `0x5C` | `uint32` | mip count |
| `0x60` | `uint32[]` | mip allocation sizes within the header |
| `0x9C` | bytes | payload |

PC data normally prefers little-endian fields. Xbox 360 and PS3 conventions
prefer big-endian fields. Header detection validates format, dimensions, and
mip count, but a known platform should always be supplied.

The sRGB bit is **verified** on about 480 PC textures and on the 819 textures that the
BF1943 maps use: color textures set it,
while masks, normal maps, and `OcRGB` textures do not. Other bits are
**unknown**, and the field is not read on PS3. PC terrain
materials and object materials with a
[decoded shader](../shaders-and-materials.md#object-shaders) use the
bit. The few other object materials choose a color space by texture role.

## Implemented format codes

| Codes | Output | Block dimensions | Bytes per block/pixel |
|---|---|---:|---:|
| `0`, `18` | DXT1 / BC1 | 4 x 4 | 8 |
| `1` | DXT3 / BC2 | 4 x 4 | 16 |
| `2`, `19`, `20` | DXT5 / BC3 | 4 x 4 | 16 |
| `3` | BC4, one channel (BF1943 evidence) | 4 x 4 | 8 |
| `5` | RGB565, written as 8-bit BGRA (Xbox 360 only) | 1 x 1 | 2 |
| `9` | ARGB8888 | 1 x 1 | 4 |
| `10` | L8 | 1 x 1 | 1 |
| `13` | RGBA16F (PC, and Xbox 360 cube maps) | 1 x 1 | 8 |

The DDS writer emits a standard 128-byte little-endian header. L8 uses an
8-bit luminance mask. ARGB8888 uses explicit channel masks.

Format code `13` is **verified** as little-endian RGBA half floats on PC. The
one indexed retail sample, `Textures/Sky/Sky_Beach_Generic_RGBA16f.res`, is a
128 x 128 cube map whose base mip is 131,072 bytes: 8 bytes per pixel, with
values above 1.0. Earlier versions mislabeled it as DXT5. The DDS uses legacy
FourCC value `113` (`D3DFMT_A16B16G16R16F`). Blender 5.2.2 rejects RGBA16F DDS
files with either legacy or `DX10` headers, so the importer loads a generated
uncompressed half-float EXR instead. The EXR keeps the exact base-level pixels
but **drops the lower mips**; the DDS keeps them.

**Verified (BF1943)** on the five different sky cube maps: code `13` stores tiled 8-byte texels of four
big-endian half floats. Field `0x04` is 1, and the base level of all six faces comes first,
in the face order of Direct3D. The smaller levels follow. Their placement is **unknown**, so
the import keeps **only the base level**. Code `13` is rejected on PS3 and for Xbox 360
textures that are not cube maps. Cube maps in other formats, such as one DXT5 sample in
BF1943, still import as their first face.

**Verified (BF1943)** on both textures that use it: code `5` is RGB565, stored as tiled
big-endian `uint16` with red in the high bits. Each holds three unrelated gray masks. Read
this way, neighboring pixels fit together in every channel; with other layouts or byte
orders they do not. The DDS holds 8 bits per channel, and both resources store one
allocation for the whole mip chain, of which **only the base level** is imported. This is
**not a lossless round trip**. Code `5` is rejected on other platforms.

PC cube maps are **verified** on all 21 indexed `ITexture` samples with field
`0x04` equal to `1`: the payload is exactly six complete mip chains. The DDS
sets the cube-map capability bits for all six faces, and the source order is
kept as D3D face order (+X, -X, +Y, -Y, +Z, -Z), which is assumed rather than
independently verified. Blender loads these files as a vertical strip six
faces high. Cube flags in `RES`-wrapped and big-endian resources are not
interpreted.

### Format code `3`

**Verified on BF1943:** code `3` is one-channel BC4. All 160 such textures are
masks, among them the 2048 x 1024 terrain mask atlases. BC4 and BC1 blocks have
the same size, so an earlier version read them as BC1 and got block-shaped
noise without an error.

The DDS uses FourCC `ATI1`. Blender 5.2.2 loads it as gray RGB with alpha 1. Its
pixels were within 0.71 of 255 levels of a separate BC4 decoder.

**Unknown on PC:** none of 546 randomly chosen PC textures, out of 4,021, uses
code `3`. The importer would read it as BC4 there too.

The mask atlases of the BF1943 maps are unpacked into terrain layer masks with a
separate BC4 decoder (`luminance_pixels` in
[`texture.py`](../../bc2_frostbite_importer/core/texture.py)); see
[Mask atlas](terrain-and-dbx.md#mask-atlas).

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

- sRGB versus non-color data (use the header bit above);
- alpha transparency;
- normal-map channels;
- channel packing;
- UV repetition;
- normal strength or blend method.

The validated MedKit detail normal is DXT5nm-style data with X in alpha and Y
in green. Its correct interpretation comes from the compiled shader, not from
the texture header. In the PC character shaders of `MP_001`, DXT5 normal maps
have X in alpha and DXT1 ones have X in red. See [Shaders and materials](../shaders-and-materials.md).

## Blender image loading

After storage conversion, the importer writes a DDS cache file atomically and
loads it as a native file-backed Blender Image. It deliberately avoids
expanding pixels into Python RGBA arrays. Reimporting the same cache path lets
Blender reuse the existing image datablock.

Images are not packed by default. Deleting the cache therefore requires
reimporting the source texture unless the user has packed the image into a
saved `.blend`.

The file name contains a hash of the converted data. Two archives can hold
different textures under one path, and each then gets its own file. A changed
converter also writes a new file instead of replacing one that a saved
`.blend` still uses.

Every source texture is loaded with **Channel Packed** alpha. Alpha often
holds gloss, a mask, or a normal component. With Blender's default setting,
color would be darkened wherever alpha is low.

## Validation boundary

Locating an already converted PNG or DDS by filename does not validate
Frostbite texture storage. Header fields, mip allocations, BC formats, Xbox
tiling, console block byte order, channel packing, and color space require
binary fixtures or decoded retail evidence.

The BF1943 package-wide pass converts all 1,510 XenonTexture
resources: 826 DXT1, 160 BC4, 419 DXT5, 48 ARGB8888, 46 L8, six RGBA16F, and five
RGB565. The sRGB bit is set on 758 of them.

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
