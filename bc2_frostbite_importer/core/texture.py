# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import struct
from dataclasses import dataclass

from .errors import CorruptDataError

try:
    import numpy as _np
except ImportError:
    _np = None


@dataclass(frozen=True)
class TextureAsset:
    width: int
    height: int
    mip_count: int
    format_code: int
    format_name: str
    dds: bytes
    # Blender cannot open RGBA16F DDS files, so those also carry an EXR copy
    # of the base level (all faces stacked vertically for a cube map).
    exr: bytes | None = None
    face_count: int = 1
    # Header flag: the samples are sRGB color rather than linear data. None
    # when the platform's header has not been checked.
    srgb: bool | None = None

    @property
    def image_data(self) -> bytes:
        return self.dds if self.exr is None else self.exr

    @property
    def image_extension(self) -> str:
        return ".dds" if self.exr is None else ".exr"


_FORMATS = {
    0: ("DXT1", b"DXT1", 4, 8),
    1: ("DXT3", b"DXT3", 4, 16),
    2: ("DXT5", b"DXT5", 4, 16),
    3: ("BC4", b"ATI1", 4, 8),
    5: ("RGB565", None, 1, 2),
    9: ("ARGB8888", None, 1, 4),
    10: ("L8", None, 1, 1),
    13: ("RGBA16F", None, 1, 8),
    18: ("DXT1", b"DXT1", 4, 8),
    19: ("DXT5", b"DXT5", 4, 16),
    20: ("DXT5", b"DXT5", 4, 16),
}

_RGB565_FORMAT = 5
_RGBA16F_FORMAT = 13
_D3DFMT_A16B16G16R16F = 113
_DDSCAPS2_CUBEMAP_ALL_FACES = 0xFE00

_NUMPY_MIN_BLOCKS = 1024
_NUMPY_MIN_SWAP_BYTES = 4096
_NUMPY_UNTILE_CHUNK_BLOCKS = 1 << 18


def _header_values(data: bytes, endian: str, wrapped: bool):
    if wrapped:
        format_offset, width_offset, height_offset = 72, 80, 84
        mip_offset, sizes_offset, header_size = 92, 96, 156
    else:
        format_offset, width_offset, height_offset = 8, 16, 20
        mip_offset, sizes_offset, header_size = 28, 32, 92
    if len(data) < header_size:
        raise CorruptDataError("Texture resource is shorter than its header")
    format_code = struct.unpack_from(endian + "I", data, format_offset)[0]
    width = struct.unpack_from(endian + "I", data, width_offset)[0]
    height = struct.unpack_from(endian + "I", data, height_offset)[0]
    mip_count = struct.unpack_from(endian + "I", data, mip_offset)[0]
    return format_code, width, height, mip_count, sizes_offset, header_size


def _detect_header(data: bytes, platform: str | None):
    wrapped = data[:3] == b"RES"
    preferred = ">" if platform in {"xbox360", "ps3"} else "<"
    candidates = []
    for endian in (preferred, ">" if preferred == "<" else "<"):
        try:
            values = _header_values(data, endian, wrapped)
        except CorruptDataError:
            continue
        format_code, width, height, mip_count, _, _ = values
        score = (
            int(format_code in _FORMATS)
            + int(0 < width <= 32768)
            + int(0 < height <= 32768)
            + int(0 < mip_count <= 32)
        )
        candidates.append((score, endian, values))
    if not candidates:
        raise CorruptDataError("Texture header is invalid")
    candidates.sort(key=lambda item: (item[0], item[1] == preferred), reverse=True)
    if candidates[0][0] < 4:
        raise CorruptDataError("Texture header contains unsupported dimensions or format")
    return wrapped, candidates[0][1], candidates[0][2]


def _xg_log2_pitch(pitch: int) -> int:
    return (pitch >> 2) + ((pitch >> 1) >> (pitch >> 2))


def _tiled_x(offset: int, width: int, pitch: int) -> int:
    aligned_width = (width + 31) & ~31
    log_bpp = _xg_log2_pitch(pitch)
    offset_b = offset << log_bpp
    offset_t = ((offset_b & ~4095) >> 3) + ((offset_b & 1792) >> 2) + (
        offset_b & 63
    )
    offset_m = offset_t >> (7 + log_bpp)
    macro_x = (offset_m % max(1, aligned_width >> 5)) << 2
    tile = (((offset_t >> (5 + log_bpp)) & 2) + (offset_b >> 6)) & 3
    macro = (macro_x + tile) << 3
    micro = (
        (((offset_t >> 1) & ~15) + (offset_t & 15))
        & ((pitch << 3) - 1)
    ) >> log_bpp
    return macro + micro


def _tiled_y(offset: int, width: int, pitch: int) -> int:
    aligned_width = (width + 31) & ~31
    log_bpp = _xg_log2_pitch(pitch)
    offset_b = offset << log_bpp
    offset_t = ((offset_b & ~4095) >> 3) + ((offset_b & 1792) >> 2) + (
        offset_b & 63
    )
    offset_m = offset_t >> (7 + log_bpp)
    macro_y = (offset_m // max(1, aligned_width >> 5)) << 2
    tile = ((offset_t >> (6 + log_bpp)) & 1) + ((offset_b & 2048) >> 10)
    macro = (macro_y + tile) << 3
    micro = (
        (
            (offset_t & (((pitch << 6) - 1) & ~31))
            + ((offset_t & 15) << 1)
        )
        >> (3 + log_bpp)
    ) & ~1
    return macro + micro + ((offset_t & 16) >> 4)


def _untile_python(
    data: bytes, width_blocks: int, height_blocks: int, pitch: int
) -> bytes:
    result = bytearray(width_blocks * height_blocks * pitch)
    source_blocks = len(data) // pitch
    for source_index in range(source_blocks):
        x = _tiled_x(source_index, width_blocks, pitch)
        y = _tiled_y(source_index, width_blocks, pitch)
        if x >= width_blocks or y >= height_blocks:
            continue
        source_offset = source_index * pitch
        target_offset = (y * width_blocks + x) * pitch
        result[target_offset : target_offset + pitch] = data[
            source_offset : source_offset + pitch
        ]
    return bytes(result)


def _untile_numpy(
    data: bytes, width_blocks: int, height_blocks: int, pitch: int
) -> bytes:
    source_blocks = len(data) // pitch
    source = _np.frombuffer(
        data, dtype=_np.uint8, count=source_blocks * pitch
    ).reshape(-1, pitch)
    result = bytearray(width_blocks * height_blocks * pitch)
    destination = _np.frombuffer(result, dtype=_np.uint8).reshape(-1, pitch)
    aligned_width = (width_blocks + 31) & ~31
    log_bpp = _xg_log2_pitch(pitch)
    clear_low_12 = _np.bitwise_not(_np.uint64(4095))
    clear_low_4 = _np.bitwise_not(_np.uint64(15))
    clear_low_1 = _np.bitwise_not(_np.uint64(1))
    x_mask = _np.uint64((pitch << 3) - 1)
    y_mask = _np.uint64(((pitch << 6) - 1) & ~31)

    for start in range(0, source_blocks, _NUMPY_UNTILE_CHUNK_BLOCKS):
        end = min(start + _NUMPY_UNTILE_CHUNK_BLOCKS, source_blocks)
        offsets = _np.arange(start, end, dtype=_np.uint64)
        offset_b = offsets << log_bpp
        offset_t = (
            ((offset_b & clear_low_12) >> 3)
            + ((offset_b & 1792) >> 2)
            + (offset_b & 63)
        )
        offset_m = offset_t >> (7 + log_bpp)

        macro_x = (
            offset_m % max(1, aligned_width >> 5)
        ) << 2
        tile_x = (
            ((offset_t >> (5 + log_bpp)) & 2) + (offset_b >> 6)
        ) & 3
        micro_x = (
            (((offset_t >> 1) & clear_low_4) + (offset_t & 15)) & x_mask
        ) >> log_bpp
        x = ((macro_x + tile_x) << 3) + micro_x

        macro_y = (
            offset_m // max(1, aligned_width >> 5)
        ) << 2
        tile_y = (
            (offset_t >> (6 + log_bpp)) & 1
        ) + ((offset_b & 2048) >> 10)
        micro_y = (
            (
                (offset_t & y_mask)
                + ((offset_t & 15) << 1)
            )
            >> (3 + log_bpp)
        ) & clear_low_1
        y = (
            ((macro_y + tile_y) << 3)
            + micro_y
            + ((offset_t & 16) >> 4)
        )

        valid = (x < width_blocks) & (y < height_blocks)
        target_indices = (
            y[valid] * width_blocks + x[valid]
        ).astype(_np.intp, copy=False)
        destination[target_indices] = source[start:end][valid]
    return bytes(result)


def _untile(
    data: bytes, width_blocks: int, height_blocks: int, pitch: int
) -> bytes:
    source_blocks = len(data) // pitch
    if _np is not None and source_blocks >= _NUMPY_MIN_BLOCKS:
        return _untile_numpy(data, width_blocks, height_blocks, pitch)
    return _untile_python(data, width_blocks, height_blocks, pitch)


def _swap_16_python(data: bytes) -> bytes:
    swapped = bytearray(data)
    even_length = len(swapped) & ~1
    for offset in range(0, even_length, 2):
        swapped[offset], swapped[offset + 1] = swapped[offset + 1], swapped[offset]
    return bytes(swapped)


def _swap_16_numpy(data: bytes) -> bytes:
    swapped = bytearray(data)
    even_length = len(swapped) & ~1
    pairs = _np.frombuffer(
        swapped, dtype=_np.uint8, count=even_length
    ).reshape(-1, 2)
    first = pairs[:, 0].copy()
    pairs[:, 0] = pairs[:, 1]
    pairs[:, 1] = first
    return bytes(swapped)


def _swap_16(data: bytes) -> bytes:
    if _np is not None and len(data) >= _NUMPY_MIN_SWAP_BYTES:
        return _swap_16_numpy(data)
    return _swap_16_python(data)


def _tiled_surface_size(
    width: int,
    height: int,
    block_size: int,
    pitch: int,
) -> int:
    blocks_wide = max(1, (width + block_size - 1) // block_size)
    blocks_high = max(1, (height + block_size - 1) // block_size)
    aligned_width = (blocks_wide + 31) & ~31
    aligned_height = (blocks_high + 31) & ~31
    return aligned_width * aligned_height * pitch


def _linearize_xbox(
    payload: bytes,
    width: int,
    height: int,
    mip_count: int,
    block_size: int,
    pitch: int,
    mip_sizes: list[int],
    swap: bool,
) -> bytes:
    """Untile all mip levels, and swap the bytes of 16-bit units if asked."""
    output = bytearray()
    position = 0
    for mip in range(mip_count):
        mip_width = max(1, width >> mip)
        mip_height = max(1, height >> mip)
        blocks_wide = max(1, (mip_width + block_size - 1) // block_size)
        blocks_high = max(1, (mip_height + block_size - 1) // block_size)
        logical_size = blocks_wide * blocks_high * pitch
        declared_size = mip_sizes[mip] if mip < len(mip_sizes) else logical_size
        if declared_size <= 0:
            declared_size = logical_size
        if position + declared_size > len(payload):
            if position + logical_size > len(payload):
                raise CorruptDataError("Texture mip payload is truncated")
            declared_size = logical_size
        tiled = payload[position : position + declared_size]
        position += declared_size
        linear = _untile(tiled, blocks_wide, blocks_high, pitch)
        if swap:
            linear = _swap_16(linear)
        output.extend(linear[:logical_size])
    return bytes(output)


def _dds_header(
    width: int,
    height: int,
    mip_count: int,
    fourcc: bytes | None,
    pitch: int,
    format_name: str,
    cube: bool = False,
) -> bytes:
    header = bytearray(128)
    header[:4] = b"DDS "
    struct.pack_into("<I", header, 4, 124)
    compressed = fourcc is not None
    flags = 0x1 | 0x2 | 0x4 | 0x1000
    flags |= 0x80000 if compressed else 0x8
    if mip_count > 1:
        flags |= 0x20000
    struct.pack_into("<I", header, 8, flags)
    struct.pack_into("<I", header, 12, height)
    struct.pack_into("<I", header, 16, width)
    linear_size = (
        max(1, (width + 3) // 4) * pitch if compressed else width * pitch
    )
    struct.pack_into("<I", header, 20, linear_size)
    struct.pack_into("<I", header, 28, mip_count)
    struct.pack_into("<I", header, 76, 32)
    if compressed:
        struct.pack_into("<I", header, 80, 0x4)
        header[84:88] = fourcc
    elif format_name == "RGBA16F":
        struct.pack_into("<I", header, 80, 0x4)
        struct.pack_into("<I", header, 84, _D3DFMT_A16B16G16R16F)
    elif format_name == "L8":
        struct.pack_into("<I", header, 80, 0x20000)
        struct.pack_into("<I", header, 88, 8)
        struct.pack_into("<I", header, 92, 0xFF)
    else:
        struct.pack_into("<I", header, 80, 0x41)
        struct.pack_into("<I", header, 88, 32)
        struct.pack_into("<IIII", header, 92, 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
    caps = 0x1000
    if mip_count > 1:
        caps |= 0x8 | 0x400000
    if cube:
        caps |= 0x8
        struct.pack_into("<I", header, 112, _DDSCAPS2_CUBEMAP_ALL_FACES)
    struct.pack_into("<I", header, 108, caps)
    return bytes(header)


def _rgba16f_exr(width: int, height: int, pixels: bytes) -> bytes:
    """Wrap top-down little-endian RGBA half floats in an uncompressed EXR."""
    row_size = width * 8
    if len(pixels) != row_size * height:
        raise CorruptDataError(
            f"RGBA16F surface has {len(pixels):,} bytes, expected "
            f"{row_size * height:,}"
        )

    def attribute(name: bytes, kind: bytes, value: bytes) -> bytes:
        return (
            name + b"\0" + kind + b"\0" + struct.pack("<I", len(value)) + value
        )

    window = struct.pack("<4i", 0, 0, width - 1, height - 1)
    channels = (
        b"".join(
            name + b"\0" + struct.pack("<iB3xii", 1, 0, 1, 1)
            for name in (b"A", b"B", b"G", b"R")
        )
        + b"\0"
    )
    header = (
        struct.pack("<II", 20000630, 2)
        + attribute(b"channels", b"chlist", channels)
        + attribute(b"compression", b"compression", b"\0")
        + attribute(b"dataWindow", b"box2i", window)
        + attribute(b"displayWindow", b"box2i", window)
        + attribute(b"lineOrder", b"lineOrder", b"\0")
        + attribute(b"pixelAspectRatio", b"float", struct.pack("<f", 1.0))
        + attribute(b"screenWindowCenter", b"v2f", struct.pack("<ff", 0, 0))
        + attribute(b"screenWindowWidth", b"float", struct.pack("<f", 1.0))
        + b"\0"
    )
    first_row = len(header) + height * 8
    output = bytearray(header)
    for y in range(height):
        output.extend(struct.pack("<Q", first_row + y * (8 + row_size)))
    for y in range(height):
        row = struct.unpack_from(f"<{width * 4}H", pixels, y * row_size)
        output.extend(struct.pack("<iI", y, row_size))
        # EXR stores each scanline as planar channels in name order: A, B, G, R.
        for channel in (3, 2, 1, 0):
            output.extend(struct.pack(f"<{width}H", *row[channel::4]))
    return bytes(output)


def _expand_565(pixels: bytes) -> bytes:
    """Turn little-endian 5:6:5 pixels into blue, green, red, alpha bytes."""
    output = bytearray()
    for value in struct.unpack(f"<{len(pixels) // 2}H", pixels):
        red, green, blue = value >> 11, value >> 5 & 63, value & 31
        output += bytes(
            (
                blue << 3 | blue >> 2,
                green << 2 | green >> 4,
                red << 3 | red >> 2,
                255,
            )
        )
    return bytes(output)


def create_luminance_dds(
    width: int,
    height: int,
    pixels: bytes,
) -> bytes:
    if width <= 0 or height <= 0:
        raise CorruptDataError("Luminance texture dimensions must be positive")
    expected_size = width * height
    if len(pixels) != expected_size:
        raise CorruptDataError(
            f"Luminance texture has {len(pixels):,} bytes, expected "
            f"{expected_size:,}"
        )
    return _dds_header(width, height, 1, None, 1, "L8") + pixels


def luminance_pixels(texture: TextureAsset) -> bytes:
    """The base level of an L8 or BC4 texture, one byte for each pixel."""
    width, height = texture.width, texture.height
    data = texture.dds[128:]
    if texture.format_name == "L8":
        return data[: width * height]
    if texture.format_name != "BC4":
        raise CorruptDataError(
            f"Texture format {texture.format_name} has more than one channel"
        )
    if _np is None:
        raise RuntimeError("Decoding a BC4 texture needs NumPy")
    across, down = (width + 3) // 4, (height + 3) // 4
    if len(data) < across * down * 8:
        raise CorruptDataError("BC4 texture is truncated")
    blocks = _np.frombuffer(data, "<u8", across * down)
    first, second = (
        (blocks >> _np.uint64(shift) & _np.uint64(255)).astype(_np.float32)
        for shift in (0, 8)
    )
    palette = _np.empty((len(blocks), 8), dtype=_np.float32)
    palette[:, 0], palette[:, 1] = first, second
    seven = first > second
    for index in range(1, 7):
        value = ((7 - index) * first + index * second) / 7
        # The other mode has four steps between its ends, then black and white.
        other = (
            ((5 - index) * first + index * second) / 5
            if index < 5
            else 255.0 * (index - 5)
        )
        palette[:, index + 1] = _np.where(seven, value, other)
    codes = (
        blocks[:, None] >> _np.arange(16, 64, 3, dtype=_np.uint64)
        & _np.uint64(7)
    ).astype(_np.intp)
    pixels = _np.rint(_np.take_along_axis(palette, codes, axis=1))
    return (
        pixels.astype(_np.uint8)
        .reshape(down, across, 4, 4)
        .swapaxes(1, 2)
        .reshape(down * 4, across * 4)[:height, :width]
        .tobytes()
    )


def create_rgba_dds(width: int, height: int, pixels: bytes) -> bytes:
    """Wrap uncompressed blue, green, red, alpha bytes in a DDS file."""
    if width <= 0 or height <= 0 or len(pixels) != width * height * 4:
        raise CorruptDataError("Color texture size does not match its pixels")
    return _dds_header(width, height, 1, None, 4, "ARGB8888") + pixels


def convert_texture(data: bytes, platform: str | None = None) -> TextureAsset:
    wrapped, endian, values = _detect_header(data, platform)
    format_code, width, height, mip_count, sizes_offset, header_size = values
    format_name, fourcc, block_size, pitch = _FORMATS[format_code]
    mip_sizes = []
    for mip in range(mip_count):
        offset = sizes_offset + mip * 4
        if offset + 4 > header_size:
            break
        mip_sizes.append(struct.unpack_from(endian + "I", data, offset)[0])
    payload = data[header_size:]
    is_xbox = platform == "xbox360" or (wrapped and endian == ">")
    is_ps3 = platform == "ps3" or (not is_xbox and endian == ">")
    is_half_float = format_code == _RGBA16F_FORMAT
    # Field 0x04 of a bare header is 1 for a cube map.
    declares_cube = (
        not wrapped and struct.unpack_from(endian + "I", data, 4)[0] == 1
    )
    if is_half_float and (is_ps3 or (is_xbox and not declares_cube)):
        raise CorruptDataError(
            "Texture format 13 (RGBA16F) is only verified for PC resources "
            "and Xbox 360 cube maps"
        )
    if format_code == _RGB565_FORMAT and not is_xbox:
        raise CorruptDataError(
            "Texture format 5 (RGB565) is only verified for Xbox 360 resources"
        )
    face_size = sum(mip_sizes)
    # Cube maps are verified on bare PC headers only: field 0x04 is 1 and six
    # complete mip chains follow in D3D face order.
    is_cube = (
        not is_xbox
        and not is_ps3
        and declares_cube
        and face_size > 0
        and len(payload) == face_size * 6
    )
    if is_xbox and is_half_float:
        # The base level of the six faces comes first, in D3D face order. The
        # smaller levels follow, and their placement is unknown.
        face_size = _tiled_surface_size(width, height, block_size, pitch)
        if len(payload) < face_size * 6:
            raise CorruptDataError("RGBA16F cube map payload is truncated")
        payload = b"".join(
            _swap_16(
                _linearize_xbox(
                    payload[face * face_size : (face + 1) * face_size],
                    width,
                    height,
                    1,
                    block_size,
                    pitch,
                    [face_size],
                    swap=False,
                )
            )
            for face in range(6)
        )
        is_cube = True
        mip_count = 1
        face_size = width * height * pitch
    elif is_xbox:
        if (
            mip_count > 1
            and mip_sizes
            and mip_sizes[0] > 0
            and not any(mip_sizes[1:])
        ):
            base_size = min(
                len(payload),
                _tiled_surface_size(
                    width, height, block_size, pitch
                ),
            )
            mip_count = 1
            mip_sizes = [base_size]
        payload = _linearize_xbox(
            payload,
            width,
            height,
            mip_count,
            block_size,
            pitch,
            mip_sizes,
            swap=fourcc is not None or format_code == _RGB565_FORMAT,
        )
    if format_code == _RGB565_FORMAT:
        payload = _expand_565(payload)
        pitch = 4
    header = _dds_header(
        width,
        height,
        mip_count,
        fourcc,
        pitch,
        format_name,
        cube=is_cube,
    )
    face_count = 6 if is_cube else 1
    exr = None
    if format_code == _RGBA16F_FORMAT:
        base_size = width * height * pitch
        exr = _rgba16f_exr(
            width,
            height * face_count,
            b"".join(
                payload[face * face_size : face * face_size + base_size]
                for face in range(face_count)
            ),
        )
    return TextureAsset(
        width=width,
        height=height,
        mip_count=mip_count,
        format_code=format_code,
        format_name=format_name,
        dds=header + payload,
        exr=exr,
        face_count=face_count,
        srgb=(
            None
            if is_ps3
            else bool(
                struct.unpack_from(endian + "I", data, 76 if wrapped else 12)[0]
                & 1
            )
        ),
    )
