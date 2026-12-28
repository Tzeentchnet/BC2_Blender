# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import math
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from .errors import CorruptDataError


# Usage codes of the vertex fields that tell layouts of one size apart.
_USAGE_BONE_INDICES = 2
_USAGE_NORMAL = 4


@dataclass(frozen=True)
class MeshSubset:
    name: str
    positions: tuple[tuple[float, float, float], ...]
    faces: tuple[tuple[int, int, int], ...]
    uvs: tuple[tuple[float, float], ...]
    influences: tuple[tuple[tuple[int, float], ...], ...]
    vertex_stride: int
    secondary_uvs: tuple[tuple[float, float], ...] = ()
    uv_offsets: tuple[int, ...] = ()
    additional_uvs: tuple[
        tuple[tuple[float, float], ...], ...
    ] = ()
    palette: tuple[int, ...] = ()
    part_indices: tuple[int, ...] = ()
    part_index_offset: int | None = None
    uv_source: str = "unknown"
    # Empty when the layout has no recognized normal. A zero vector marks a
    # single vertex whose stored normal is unusable.
    normals: tuple[tuple[float, float, float], ...] = ()
    normal_offset: int | None = None
    # The stored vertices, ``vertex_stride`` bytes each. They hold fields that
    # only a shader gives a meaning to, see ``subset_vertex_values``.
    vertex_data: bytes = field(default=b"", repr=False, compare=False)


@dataclass(frozen=True)
class MeshAsset:
    mesh_type: int
    endian: str
    subsets: tuple[MeshSubset, ...]


@dataclass(frozen=True)
class CompositePart:
    name: str
    bounds: tuple[float, float, float, float, float, float] | None
    transform: tuple[float, ...] | None
    source_offset: int


@dataclass(frozen=True)
class _SubsetHeader:
    name: str
    primitive_count: int
    vertex_count: int
    index_offset: int
    vertex_offset: int
    stride: int
    primitive_type: int
    bones_per_vertex: int
    palette: tuple[int, ...]


def _detect_endian(data: bytes, platform: str | None) -> str:
    if platform == "pc":
        return "<"
    if platform in {"xbox360", "ps3"}:
        return ">"
    candidates = []
    for endian in ("<", ">"):
        mesh_type, _, subset_count = struct.unpack_from(endian + "IHB", data, 0)
        score = int(mesh_type <= 16) + int(0 < subset_count <= 128)
        candidates.append((score, endian))
    candidates.sort(reverse=True)
    if candidates[0][0] < 2 or candidates[0][0] == candidates[1][0]:
        raise CorruptDataError("Unable to determine MeshData byte order")
    return candidates[0][1]


def _parse_headers(data: bytes, endian: str):
    if len(data) < 32:
        raise CorruptDataError("MeshData is too short")
    mesh_type, _, subset_count = struct.unpack_from(endian + "IHB", data, 0)
    if not 0 < subset_count <= 128:
        raise CorruptDataError(f"Invalid MeshData subset count: {subset_count}")
    position = 7
    headers: list[_SubsetHeader] = []
    for _ in range(subset_count):
        name_end = data.find(b"\0", position, min(len(data), position + 256))
        if name_end < 0:
            raise CorruptDataError("Unterminated MeshData subset name")
        name = data[position:name_end].decode("latin-1").replace("|", "_")
        position = name_end + 1
        if position + 22 > len(data):
            raise CorruptDataError(f"Truncated MeshData subset header: {name}")
        values = struct.unpack_from(endian + "IIIIBBBBH", data, position)
        position += 22
        (
            primitive_count,
            vertex_count,
            index_offset,
            vertex_offset,
            stride,
            primitive_type,
            bones_per_vertex,
            palette_count,
            palette_count_2,
        ) = values
        if palette_count != palette_count_2:
            raise CorruptDataError(f"MeshData palette counts disagree for {name}")
        if stride < 6 or stride > 128:
            raise CorruptDataError(f"Invalid vertex stride {stride} for {name}")
        if primitive_type not in {3, 5}:
            raise CorruptDataError(
                f"Unsupported primitive type {primitive_type} for {name}"
            )
        palette_size = palette_count * 2
        if position + palette_size > len(data):
            raise CorruptDataError(f"Truncated MeshData bone palette: {name}")
        palette = (
            struct.unpack_from(endian + f"{palette_count}H", data, position)
            if palette_count
            else ()
        )
        position += palette_size
        headers.append(
            _SubsetHeader(
                name=name,
                primitive_count=primitive_count,
                vertex_count=vertex_count,
                index_offset=index_offset,
                vertex_offset=vertex_offset,
                stride=stride,
                primitive_type=primitive_type,
                bones_per_vertex=bones_per_vertex,
                palette=tuple(palette),
            )
        )
    return mesh_type, headers, position


def _find_payload(
    data: bytes,
    endian: str,
    search_start: int,
) -> tuple[int, int, int, int]:
    search_end = min(len(data) - 12, max(search_start + 8192, 1 << 20))
    search_end = min(search_end, len(data) - 12)
    for offset in range(search_start, search_end + 1):
        vertex_size, index_size, index_format = struct.unpack_from(
            endian + "III", data, offset
        )
        if (
            index_format in {0, 1}
            and vertex_size > 0
            and index_size > 0
            and offset + 12 + vertex_size + index_size == len(data)
        ):
            index_width = 4 if index_format == 1 else 2
            if index_size % index_width:
                raise CorruptDataError(
                    "MeshData index buffer is not aligned to its element width"
                )
            return offset + 12, vertex_size, index_size, index_width
    raise CorruptDataError("MeshData geometry payload could not be located")


def _position_score(values: list[tuple[float, float, float]]) -> float:
    if not values or any(not math.isfinite(value) for row in values for value in row):
        return -math.inf
    spans = [
        max(row[axis] for row in values) - min(row[axis] for row in values)
        for axis in range(3)
    ]
    maximum = max(abs(value) for row in values for value in row)
    if maximum > 1_000_000:
        return -math.inf
    varying = sum(span > 1e-5 for span in spans)
    unique = sum(
        len({round(row[axis], 7) for row in values}) > 2 for axis in range(3)
    )
    score = varying * 10.0 + unique * 4.0
    if 1e-4 < maximum < 100_000:
        score += 3.0
    if max(spans) < 1e-7:
        score -= 20.0
    if maximum > 4_096:
        score -= 80.0
    elif maximum > 1_024:
        score -= 30.0
    elif maximum > 256:
        score -= 5.0
    positive_spans = sorted(span for span in spans if span > 1e-7)
    if (
        len(positive_spans) >= 2
        and positive_spans[-1] > positive_spans[-2] * 10_000
    ):
        score -= 40.0
    return score


def _position_format(
    data: bytes,
    regions: list[tuple[int, int, int]],
    endian: str,
    requested: str,
) -> str:
    if requested in {"HALF", "FLOAT"}:
        return requested
    formats = [("HALF", "eee", 6)]
    if all(stride >= 12 for _, _, stride in regions):
        formats.append(("FLOAT", "fff", 12))
    scored = []
    for name, fmt, width in formats:
        values = []
        for start, count, stride in regions:
            sample_count = min(count, 128)
            if sample_count == count:
                sample_indices = range(count)
            elif sample_count <= 1:
                sample_indices = (0,)
            else:
                sample_indices = (
                    round(index * (count - 1) / (sample_count - 1))
                    for index in range(sample_count)
                )
            values.extend(
                struct.unpack_from(
                    endian + fmt,
                    data,
                    start + index * stride,
                )
                for index in sample_indices
                if start + index * stride + width <= len(data)
            )
        scored.append((_position_score(values), name))
    scored.sort(reverse=True)
    if not scored or not math.isfinite(scored[0][0]):
        raise CorruptDataError("MeshData vertex positions are not finite")
    return scored[0][1]


def _unpack_vertices(
    data: bytes,
    start: int,
    count: int,
    stride: int,
    fmt: str,
) -> list[tuple]:
    """Read one field of ``count`` vertices; ``start`` is its first byte."""
    if count <= 0:
        return []
    size = struct.calcsize(fmt)
    if start + (count - 1) * stride + size > len(data):
        raise struct.error("Vertex field exceeds the data")
    # The bytes after the last field may be missing. They are never read.
    block = data[start : start + count * stride].ljust(count * stride, b"\0")
    return list(struct.iter_unpack(f"{fmt}{stride - size}x", block))


def _decode_half_pair(
    data: bytes, offset: int, endian: str
) -> tuple[float, float] | None:
    try:
        u, v = struct.unpack_from(endian + "ee", data, offset)
    except (struct.error, OverflowError):
        return None
    if not math.isfinite(u) or not math.isfinite(v):
        return None
    return float(u), float(v)


def _uv_non_degenerate_ratio(
    data: bytes,
    start: int,
    stride: int,
    offset: int,
    endian: str,
    faces: tuple[tuple[int, int, int], ...],
) -> float | None:
    if not faces:
        return None
    step = max(1, len(faces) // 256)
    sampled = faces[::step][:256]
    non_degenerate = 0
    for face in sampled:
        values = tuple(
            _decode_half_pair(
                data,
                start + vertex * stride + offset,
                endian,
            )
            for vertex in face
        )
        if any(
            value is None
            or abs(value[0]) > 64
            or abs(value[1]) > 64
            for value in values
        ):
            return 0.0
        left = (
            values[1][0] - values[0][0],
            values[1][1] - values[0][1],
        )
        right = (
            values[2][0] - values[0][0],
            values[2][1] - values[0][1],
        )
        if abs(left[0] * right[1] - left[1] * right[0]) > 1e-10:
            non_degenerate += 1
    return non_degenerate / len(sampled)


def _is_unit_half_vector(
    data: bytes,
    start: int,
    count: int,
    stride: int,
    offset: int,
    endian: str,
) -> bool:
    """Whether at least 90% of sampled half3 values have unit length."""
    if offset + 6 > stride:
        return False
    step = max(1, count // 256)
    vectors = _unpack_vertices(
        data,
        start + offset,
        len(range(0, count, step)),
        stride * step,
        endian + "3e",
    )
    unit = sum(abs(math.hypot(*vector) - 1.0) < 0.03 for vector in vectors)
    return unit >= 0.9 * len(vectors)


def _tangent_frame_offset(
    data: bytes,
    start: int,
    count: int,
    stride: int,
    first_offset: int,
    endian: str,
    *,
    detached_tangent: bool = False,
) -> int | None:
    """Offset of the half4 normal that begins a normal/tangent pair.

    Fields sit in 8-byte steps after the position and skin bytes, and the
    tangent follows the normal directly. Layouts with two skin blocks move it
    to a later step, which ``detached_tangent`` allows.
    """
    units = [
        offset
        for offset in range(first_offset, stride - 5, 8)
        if _is_unit_half_vector(data, start, count, stride, offset, endian)
    ]
    step = max(1, count // 256)
    samples = len(range(0, count, step))
    vectors = {
        offset: _unpack_vertices(
            data, start + offset, samples, stride * step, endian + "3e"
        )
        for offset in units
    }
    for normal in units:
        for tangent in units:
            if tangent <= normal or (
                tangent != normal + 8 and not detached_tangent
            ):
                continue
            orthogonal = sum(
                abs(a * x + b * y + c * z) < 0.1
                for (a, b, c), (x, y, z) in zip(
                    vectors[normal], vectors[tangent]
                )
            )
            if orthogonal * 2 > samples:
                return normal
    return None


def _unpack_packed_vectors(
    data: bytes, start: int, count: int, stride: int, endian: str
) -> list[tuple[float, float, float]]:
    """Read signed X, Y, and Z of 11, 11, and 10 bits, lowest bits first."""
    return [
        (
            ((value & 0x7FF) - ((value & 0x400) << 1)) / 1023.0,
            ((value >> 11 & 0x7FF) - ((value >> 11 & 0x400) << 1)) / 1023.0,
            ((value >> 22) - ((value >> 22 & 0x200) << 1)) / 511.0,
        )
        for (value,) in _unpack_vertices(
            data, start, count, stride, endian + "I"
        )
    ]


def _packed_normal_offset(
    data: bytes, start: int, count: int, stride: int, endian: str
) -> int | None:
    """Offset of the packed normal of an Xbox 360 vertex, or None.

    It is the first of two neighboring fields with unit vectors at a right
    angle. The second one is the binormal or the tangent.
    """
    if count < 8:
        return None
    step = max(1, count // 256)
    samples = len(range(0, count, step))
    previous = None
    for offset in range(8, stride - 3, 4):
        vectors = _unpack_packed_vectors(
            data, start + offset, samples, stride * step, endian
        )
        if any(abs(math.hypot(*vector) - 1.0) > 0.03 for vector in vectors):
            previous = None
            continue
        if previous is not None and 10 * sum(
            abs(a * x + b * y + c * z) < 0.1
            for (a, b, c), (x, y, z) in zip(previous, vectors)
        ) > 9 * samples:
            return offset - 4
        previous = vectors
    return None


def _uv_block_offset(normal_offset: int) -> int:
    """First byte after the normal, the tangent and a stored binormal.

    Frames that start 4 bytes past an 8-byte boundary store a binormal too.
    """
    return normal_offset + (24 if normal_offset % 8 == 4 else 16)


def _first_frame_offset(
    header: _SubsetHeader,
    mesh_type: int,
    encoding: str,
) -> int:
    offset = 12 if encoding == "FLOAT" else 8
    if mesh_type == 1 and header.palette and header.bones_per_vertex > 0:
        offset += 2 * _influence_field_width(
            mesh_type, header.bones_per_vertex
        )
    return offset


def _position_format_from_frames(
    data: bytes,
    regions: list[tuple[int, _SubsetHeader]],
    mesh_type: int,
    endian: str,
) -> str | None:
    """Position encoding implied by where the tangent frames start.

    Half positions put the frame at a multiple of 8 and float positions 4
    bytes off it, so subsets that fit only one encoding settle the question.
    """
    votes = set()
    for start, header in regions:
        matches = [
            encoding
            for encoding in ("HALF", "FLOAT")
            if _tangent_frame_offset(
                data,
                start,
                header.vertex_count,
                header.stride,
                _first_frame_offset(header, mesh_type, encoding),
                endian,
                detached_tangent=header.bones_per_vertex > 4,
            )
            is not None
        ]
        if len(matches) == 1:
            votes.add(matches[0])
    return votes.pop() if len(votes) == 1 else None


def _decode_normals(
    data: bytes,
    start: int,
    count: int,
    stride: int,
    offset: int,
    endian: str,
    packed: bool = False,
) -> tuple[tuple[float, float, float], ...]:
    normals = []
    for x, y, z in (
        _unpack_packed_vectors(data, start + offset, count, stride, endian)
        if packed
        else _unpack_vertices(
            data, start + offset, count, stride, endian + "3e"
        )
    ):
        length = math.hypot(x, y, z)
        normals.append(
            (x / length, y / length, z / length)
            if math.isfinite(length) and length > 0.5
            else (0.0, 0.0, 0.0)
        )
    return tuple(normals)


def _detect_uv_offset(
    data: bytes,
    start: int,
    count: int,
    stride: int,
    endian: str,
    faces: tuple[tuple[int, int, int], ...] = (),
    first_offset: int = 16,
    skip_vectors: bool = False,
) -> int | None:
    preferred_by_stride = {
        20: 16,
        24: 16,
        28: 20,
        32: 24,
        36: 24,
        40: 24,
        44: 24,
        48: 24,
        52: 24,
        64: 24,
        68: 24,
        72: 24,
        76: 24,
    }
    sample_count = min(count, 64)
    best: tuple[float, int] | None = None
    step = 4 if faces else 2
    vector_bytes = set()
    if skip_vectors:
        # Skinned layouts with two skin blocks put half4 normals and tangents
        # next to the UVs, and curved surfaces give those UV-like area too.
        for offset in range(first_offset, stride - 7, 4):
            if offset not in vector_bytes and _is_unit_half_vector(
                data, start, count, stride, offset, endian
            ):
                vector_bytes.update((offset, offset + 4))
    for offset in range(first_offset, stride - 3, step):
        if offset in vector_bytes:
            continue
        values = []
        for index in range(sample_count):
            value = _decode_half_pair(
                data, start + index * stride + offset, endian
            )
            if value is None or abs(value[0]) > 64 or abs(value[1]) > 64:
                values = []
                break
            values.append(value)
        if not values:
            continue
        u_span = max(value[0] for value in values) - min(value[0] for value in values)
        v_span = max(value[1] for value in values) - min(value[1] for value in values)
        if u_span + v_span < 1e-5:
            continue
        non_degenerate_ratio = _uv_non_degenerate_ratio(
            data,
            start,
            stride,
            offset,
            endian,
            faces,
        )
        if (
            non_degenerate_ratio is not None
            and non_degenerate_ratio < 0.25
        ):
            continue
        score = 0.0
        if u_span > 1e-4 and v_span > 1e-4:
            score += 8.0
        score += sum(
            -2.0 <= u <= 3.0 and -2.0 <= v <= 3.0 for u, v in values
        ) / len(values) * 4.0
        if preferred_by_stride.get(stride) == offset:
            score += 12.0
        if offset % 4 == 0:
            score += 1.0
        if non_degenerate_ratio is not None:
            score += non_degenerate_ratio * 16.0
        candidate = (score, -offset)
        if best is None or candidate > (best[0], -best[1]):
            best = (score, offset)
    return best[1] if best else None


def _decode_uv_channel(
    data: bytes,
    start: int,
    count: int,
    stride: int,
    offset: int,
    endian: str,
    *,
    require_variation: bool = True,
    max_magnitude: float | None = 64.0,
) -> tuple[tuple[float, float], ...] | None:
    try:
        values = _unpack_vertices(
            data, start + offset, count, stride, endian + "2e"
        )
    except struct.error:
        return None
    if not values:
        return None
    us, vs = zip(*values)
    if not all(map(math.isfinite, us)) or not all(map(math.isfinite, vs)):
        return None
    bounds = min(us), max(us), min(vs), max(vs)
    if max_magnitude is not None and max(map(abs, bounds)) > max_magnitude:
        return None
    if (
        require_variation
        and bounds[1] - bounds[0] + (bounds[3] - bounds[2]) < 1e-5
    ):
        return None
    return tuple(values)


def _subset_faces(
    header: _SubsetHeader,
    indices: tuple[int, ...],
    index_base: int,
) -> tuple[tuple[int, int, int], ...]:
    faces = []
    for face in range(header.primitive_count):
        if header.primitive_type == 3:
            offset = header.index_offset + face * 3
            triangle = (
                int(indices[offset]) - index_base,
                int(indices[offset + 1]) - index_base,
                int(indices[offset + 2]) - index_base,
            )
        else:
            offset = header.index_offset + face
            first = int(indices[offset]) - index_base
            second = int(indices[offset + 1]) - index_base
            third = int(indices[offset + 2]) - index_base
            triangle = (
                (first, second, third)
                if face % 2 == 0
                else (second, first, third)
            )
        if min(triangle) < 0 or max(triangle) >= header.vertex_count:
            raise CorruptDataError(
                f"MeshData index exceeds vertex count in {header.name}"
            )
        if len(set(triangle)) == 3:
            faces.append(triangle)
    return tuple(faces)


def _has_uv_area(
    values: tuple[tuple[float, float], ...],
    faces: tuple[tuple[int, int, int], ...],
) -> bool:
    """Whether at least 5% of sampled triangles cover some UV area."""
    sampled = faces[:: max(1, len(faces) // 256)][:256]
    covered = 0
    for a, b, c in sampled:
        (u, v), (u1, v1), (u2, v2) = values[a], values[b], values[c]
        covered += abs((u1 - u) * (v2 - v) - (v1 - v) * (u2 - u)) > 1e-10
    return covered > 0 and covered >= 0.05 * len(sampled)


def _pc_uv_block_channels(
    data: bytes,
    start: int,
    count: int,
    stride: int,
    first_offset: int,
    part_index_offset: int | None,
    faces: tuple[tuple[int, int, int], ...],
    mesh_type: int,
    vehicle: bool,
) -> tuple[tuple[int, tuple[tuple[float, float], ...]], ...]:
    """Read the UV fields that follow the tangent frame, main UV first.

    The game stores up to four in a row and leaves unused ones flat. Shaders
    use the positions in a fixed way: with four fields, the second is the
    object UV and the fourth the detail UV. With fewer, the first is the main
    UV. Tree meshes texture with the first field only, and other data can
    follow it.
    """
    is_tree = mesh_type == 4
    field_limit = 2 if is_tree else 4
    channels = []
    covered = []
    for offset in range(first_offset, stride - 3, 4):
        if offset == part_index_offset:
            continue
        values = _decode_uv_channel(
            data,
            start,
            count,
            stride,
            offset,
            "<",
            require_variation=False,
            max_magnitude=64.0 if is_tree and channels else None,
        )
        if values is None:
            break
        channels.append((offset, values))
        covered.append(_has_uv_area(values, faces))
        if len(channels) == field_limit:
            break
    while (
        channels
        and part_index_offset is not None
        and channels[-1][0] > part_index_offset
        and not any(u or v for u, v in channels[-1][1])
    ):
        # Zero bytes after the part selector are padding.
        channels.pop()
    order = range(len(channels))
    if len(channels) == 4 and covered[3]:
        if mesh_type != 1:
            order = (1, 3, 2, 0)
        elif vehicle and stride == 48:
            order = (2, 3, 0, 1)
    if channels and not covered[order[0]]:
        # Never lead with a flat field while another one maps the surface.
        order = sorted(order, key=lambda index: not covered[index])
    return tuple(channels[index] for index in order)


def _pc_skinned_uv_offsets(
    mesh_type: int,
    stride: int,
    palette: tuple[int, ...],
    retain_vehicle_candidates: bool = False,
) -> tuple[int, ...]:
    if mesh_type == 1 and palette:
        if stride == 48:
            return (
                (40, 44, 32, 36)
                if retain_vehicle_candidates
                else (40, 44)
            )
        if stride == 64:
            return 40, 44, 48
    return ()


def _pc_stride_48_uv_offsets(
    mesh_type: int,
    stride: int,
    part_index_offset: int | None,
    retain_vehicle_candidates: bool = False,
) -> tuple[int, ...]:
    if stride != 48:
        return ()
    if mesh_type == 2:
        if part_index_offset == 32:
            return 24, 28, 36, 40
        if part_index_offset == 36:
            return 24, 28, 32, 40
        if part_index_offset is None:
            return 28, 36, 32, 24
        return ()
    # The common static declaration exposes object and repeating UVs through
    # the .zw halves at byte 28 and 36. Some vehicle shader layouts declare a
    # fifth coordinate at byte 40.
    return (
        (28, 36, 32, 24, 40)
        if retain_vehicle_candidates and mesh_type == 0
        else (28, 36, 32, 24)
    )


def _uv_triangle_coverage(
    values: tuple[tuple[float, float], ...],
    header: _SubsetHeader,
    indices: tuple[int, ...],
    index_base: int,
) -> tuple[int, int]:
    nondegenerate = 0
    corners = iter(
        indices[
            header.index_offset : header.index_offset
            + header.primitive_count * 3
        ]
    )
    for a, b, c in zip(corners, corners, corners):
        first = values[a - index_base]
        second = values[b - index_base]
        third = values[c - index_base]
        area = abs(
            (second[0] - first[0]) * (third[1] - first[1])
            - (second[1] - first[1]) * (third[0] - first[0])
        ) * 0.5
        if area >= 1e-10:
            nondegenerate += 1
    return nondegenerate, header.primitive_count


def _pc_composite_uv_offsets(
    data: bytes,
    vertex_start: int,
    headers: tuple[_SubsetHeader, ...],
    layouts: dict[_SubsetHeader, int],
    indices: tuple[int, ...],
    part_index_offset: int | None,
) -> tuple[int, ...]:
    if not headers:
        return ()
    stride = headers[0].stride
    candidates: dict[int, tuple[float, float]] = {}
    for offset in range(24, stride - 3, 4):
        if offset == part_index_offset:
            continue
        total_triangles = 0
        nondegenerate_triangles = 0
        typical_values = 0
        value_count = 0
        for header in headers:
            index_base = layouts[header]
            subset_start = (
                vertex_start
                + header.vertex_offset
                + index_base * header.stride
            )
            values = _decode_uv_channel(
                data,
                subset_start,
                header.vertex_count,
                header.stride,
                offset,
                "<",
                require_variation=False,
            )
            if values is None:
                break
            nondegenerate, triangle_count = _uv_triangle_coverage(
                values,
                header,
                indices,
                index_base,
            )
            nondegenerate_triangles += nondegenerate
            total_triangles += triangle_count
            typical_values += sum(
                -0.05 <= u <= 1.05 and -0.05 <= v <= 1.05
                for u, v in values
            )
            value_count += len(values)
        else:
            if (
                total_triangles
                and value_count
                and nondegenerate_triangles
            ):
                coverage = nondegenerate_triangles / total_triangles
                typical_fraction = typical_values / value_count
                candidates[offset] = (
                    coverage * 6.0 + typical_fraction * 4.0,
                    coverage,
                )
    if not candidates:
        return ()

    primary = max(
        candidates,
        key=lambda offset: (candidates[offset][0], -offset),
    )
    ordered = [primary]
    for direction in (-4, 4):
        offset = primary + direction
        while 24 <= offset + 3 < stride:
            if offset == part_index_offset:
                offset += direction
                continue
            if offset not in candidates:
                break
            ordered.append(offset)
            offset += direction

    primary_score = candidates[primary][0]
    for offset in sorted(
        candidates,
        key=lambda value: (-candidates[value][0], value),
    ):
        if offset in ordered:
            continue
        if candidates[offset][0] < primary_score * 0.8:
            continue
        ordered.append(offset)
    return tuple(ordered[:6])


def _influence_field_width(mesh_type: int, bones_per_vertex: int) -> int:
    """Byte width of one skin field; >4 influences store two 4-byte blocks."""
    return 8 if mesh_type == 1 and bones_per_vertex > 4 else 4


def _read_influences(
    data: bytes,
    vertex_offset: int,
    vertex_count: int,
    stride: int,
    bones_per_vertex: int,
    palette: tuple[int, ...],
    mesh_type: int,
    position_encoding: str,
) -> tuple[tuple[tuple[int, float], ...], ...]:
    if not palette:
        return tuple(() for _ in range(vertex_count))
    index_offset = 12 if position_encoding == "FLOAT" else 8
    # Both index blocks precede both weight blocks.
    field_width = _influence_field_width(mesh_type, bones_per_vertex)
    weight_offset = index_offset + field_width
    if (
        mesh_type != 1
        or bones_per_vertex <= 0
        or stride < weight_offset + field_width
    ):
        return tuple(((palette[0], 1.0),) for _ in range(vertex_count))
    result = []
    for index in range(vertex_count):
        start = vertex_offset + index * stride
        indices = data[
            start + index_offset : start + index_offset + field_width
        ]
        weights = data[
            start + weight_offset : start + weight_offset + field_width
        ]
        if bones_per_vertex <= 1:
            palette_index = indices[0]
            if palette_index >= len(palette):
                raise CorruptDataError(
                    f"MeshData palette index {palette_index} exceeds "
                    f"{len(palette)} entries at vertex {index}"
                )
            bone = palette[palette_index]
            result.append(((bone, 1.0),))
            continue
        total = sum(weights)
        influences = []
        if total:
            for palette_index, weight in zip(indices, weights):
                if not weight:
                    continue
                if palette_index >= len(palette):
                    raise CorruptDataError(
                        f"MeshData palette index {palette_index} exceeds "
                        f"{len(palette)} entries at vertex {index}"
                    )
                bone = palette[palette_index]
                influences.append((bone, weight / total))
        if not influences:
            influences.append((palette[0], 1.0))
        result.append(tuple(influences))
    return tuple(result)


def _subset_index_base(
    header: _SubsetHeader,
    indices: tuple[int, ...],
) -> int:
    index_count = (
        header.primitive_count * 3
        if header.primitive_type == 3
        else header.primitive_count + 2
    )
    index_end = header.index_offset + index_count
    if index_end > len(indices):
        raise CorruptDataError(
            f"MeshData subset points outside the index buffer: {header.name}"
        )
    subset_indices = indices[header.index_offset:index_end]
    if not subset_indices:
        return 0
    maximum = max(subset_indices)
    if maximum < header.vertex_count:
        return 0
    base = min(subset_indices)
    if maximum - base >= header.vertex_count:
        raise CorruptDataError(
            f"MeshData index range exceeds vertex count in {header.name}"
        )
    return base


def _read_composite_part_indices(
    data: bytes,
    vertex_offset: int,
    vertex_count: int,
    stride: int,
    palette: tuple[int, ...],
) -> tuple[tuple[int, ...], int | None]:
    if not palette:
        return (), None
    if len(palette) == 1:
        return (palette[0],) * vertex_count, None

    palette_values = set(palette)
    sequences: dict[tuple[int, ...], list[int]] = {}
    for field_offset in range(0, stride - 3, 4):
        values = []
        for vertex in range(vertex_count):
            start = vertex_offset + vertex * stride + field_offset
            field = data[start:start + 4]
            if (
                len(field) != 4
                or not (field[0] == field[1] == field[2] == field[3])
                or field[0] not in palette_values
            ):
                break
            values.append(field[0])
        else:
            sequences.setdefault(tuple(values), []).append(field_offset)

    if not sequences:
        return (), None
    scored = []
    for values, offsets in sequences.items():
        unique = set(values)
        scored.append(
            (
                (len(unique), int(unique == palette_values)),
                values,
                offsets,
            )
        )
    best_score = max(item[0] for item in scored)
    winners = [item for item in scored if item[0] == best_score]
    if len(winners) != 1:
        return (), None
    _, values, offsets = winners[0]
    return values, min(offsets)


def fitting_layouts(subset: MeshSubset, layouts: Iterable, endian: str) -> list:
    """The vertex layouts that agree with the stored fields of a subset.

    ``layouts`` are ``ShaderVertexLayout`` records. A shader often has several
    of them for one vertex size: levels of detail with fewer UV maps or bones
    keep the size, but move the fields. The positions of the normal and of
    the part index tell them apart, and then which UV fields hold UVs.
    """

    def best(layouts, score):
        scores = [score(layout) for layout in layouts]
        return [
            layout
            for layout, value in zip(layouts, scores)
            if value == max(scores)
        ]

    def readable_uvs(layout) -> int:
        found = [
            _decode_uv_channel(
                subset.vertex_data,
                0,
                len(subset.positions),
                subset.vertex_stride,
                offset,
                endian,
                max_magnitude=1024.0,
            )
            is not None
            for offset in layout.uv_offsets
        ]
        return found.count(True) - found.count(False)

    layouts = [
        layout
        for layout in dict.fromkeys(layouts)
        if layout.stride == subset.vertex_stride
    ]
    for usage, offset in (
        (_USAGE_NORMAL, subset.normal_offset),
        (_USAGE_BONE_INDICES, subset.part_index_offset),
    ):
        if offset is not None:
            layouts = best(
                layouts, lambda layout: layout.usage_offset(usage) == offset
            )
    if len({layout.uv_offsets for layout in layouts}) > 1:
        layouts = best(layouts, readable_uvs)
    return layouts


def with_declared_uvs(
    subset: MeshSubset,
    layouts: Iterable,
    endian: str,
) -> MeshSubset:
    """Add the UV fields that the vertex layouts of its shaders name.

    Fields that the parser found by itself come first and keep their order,
    because the first one is the main UV map.
    """
    added = []
    for offset in sorted(
        {
            offset
            for layout in fitting_layouts(subset, layouts, endian)
            for offset in layout.uv_offsets
        }
    ):
        if (
            offset in subset.uv_offsets
            or offset == subset.part_index_offset
            or offset < 0
            or offset + 4 > subset.vertex_stride
        ):
            continue
        channel = _decode_uv_channel(
            subset.vertex_data,
            0,
            len(subset.positions),
            subset.vertex_stride,
            offset,
            endian,
            require_variation=False,
            # Buildings use coordinates of more than 200 repeats.
            max_magnitude=None,
        )
        if channel is not None:
            added.append((offset, channel))
    if not added:
        return subset
    found = (subset.uvs, subset.secondary_uvs, *subset.additional_uvs)
    channels = [
        *found[: len(subset.uv_offsets)],
        *(channel for _, channel in added),
    ]
    return replace(
        subset,
        uvs=channels[0],
        secondary_uvs=channels[1] if len(channels) > 1 else (),
        additional_uvs=tuple(channels[2:]),
        uv_offsets=(*subset.uv_offsets, *(offset for offset, _ in added)),
        uv_source=(
            "shader_layout_candidates"
            if subset.uv_source == "none"
            else subset.uv_source + "+shader_layout_candidates"
        ),
    )


def parse_meshdata(
    data: bytes,
    platform: str | None = None,
    include_z_only: bool = False,
    position_format: str = "AUTO",
    retain_pc_vehicle_uv_candidates: bool = False,
    shader_layouts: Iterable = (),
) -> MeshAsset:
    """Read a mesh.

    ``shader_layouts`` are the ``ShaderVertexLayout`` records of all shaders
    that draw it, to add UV maps that the mesh alone does not reveal.
    """
    endian = _detect_endian(data, platform)
    mesh_type, headers, metadata_end = _parse_headers(data, endian)
    vertex_start, vertex_size, index_size, index_width = _find_payload(
        data, endian, metadata_end
    )
    index_start = vertex_start + vertex_size
    total_indices = index_size // index_width
    index_code = "I" if index_width == 4 else "H"
    indices = struct.unpack_from(
        endian + f"{total_indices}{index_code}",
        data,
        index_start,
    )
    active_headers = [
        header
        for header in headers
        if include_z_only or "zonly" not in header.name.casefold()
    ]
    layouts = {
        header: _subset_index_base(header, indices)
        for header in active_headers
    }
    composite_part_data = {}
    composite_layout_offsets: dict[int, set[int]] = {}
    if mesh_type == 2:
        for header in active_headers:
            index_base = layouts[header]
            vertex_bytes_end = (
                header.vertex_offset
                + (index_base + header.vertex_count) * header.stride
            )
            if vertex_bytes_end > vertex_size:
                raise CorruptDataError(
                    "MeshData subset points outside geometry buffers: "
                    f"{header.name}"
                )
            subset_vertex_start = (
                vertex_start
                + header.vertex_offset
                + index_base * header.stride
            )
            part_data = _read_composite_part_indices(
                data,
                subset_vertex_start,
                header.vertex_count,
                header.stride,
                header.palette,
            )
            composite_part_data[header] = part_data
            if part_data[1] is not None:
                composite_layout_offsets.setdefault(
                    header.stride,
                    set(),
                ).add(part_data[1])
    declaration_part_offsets = {}
    composite_declaration_headers: dict[
        tuple[int, int | None],
        list[_SubsetHeader],
    ] = {}
    for header in active_headers:
        _, part_index_offset = composite_part_data.get(
            header,
            ((), None),
        )
        declaration_part_offset = part_index_offset
        if declaration_part_offset is None:
            related_offsets = composite_layout_offsets.get(
                header.stride,
                set(),
            )
            if len(related_offsets) == 1:
                declaration_part_offset = next(iter(related_offsets))
        declaration_part_offsets[header] = declaration_part_offset
        if mesh_type == 2 and endian == "<":
            composite_declaration_headers.setdefault(
                (header.stride, declaration_part_offset),
                [],
            ).append(header)
    composite_uv_offsets = {}
    for key, related_headers in composite_declaration_headers.items():
        stride, declaration_part_offset = key
        if _pc_stride_48_uv_offsets(
            mesh_type,
            stride,
            declaration_part_offset,
            retain_pc_vehicle_uv_candidates,
        ):
            continue
        composite_uv_offsets[key] = _pc_composite_uv_offsets(
            data,
            vertex_start,
            tuple(related_headers),
            layouts,
            indices,
            declaration_part_offset,
        )
    position_formats = {}
    for stride in {header.stride for header in active_headers}:
        # Only PC tangent frames are verified; see docs/formats/meshes.md.
        frame_format = (
            _position_format_from_frames(
                data,
                [
                    (
                        vertex_start
                        + header.vertex_offset
                        + layouts[header] * header.stride,
                        header,
                    )
                    for header in active_headers
                    if header.stride == stride
                    and header.vertex_offset
                    + (layouts[header] + header.vertex_count) * stride
                    <= vertex_size
                ],
                mesh_type,
                endian,
            )
            if endian == "<" and position_format == "AUTO"
            else None
        )
        position_formats[stride] = frame_format or _position_format(
            data,
            [
                (
                    vertex_start
                    + header.vertex_offset
                    + layouts[header] * header.stride,
                    header.vertex_count,
                    header.stride,
                )
                for header in active_headers
                if header.stride == stride
            ],
            endian,
            position_format,
        )
    subsets: list[MeshSubset] = []
    for header in active_headers:
        index_base = layouts[header]
        vertex_bytes_end = (
            header.vertex_offset
            + (index_base + header.vertex_count) * header.stride
        )
        index_count = (
            header.primitive_count * 3
            if header.primitive_type == 3
            else header.primitive_count + 2
        )
        index_end = header.index_offset + index_count
        if vertex_bytes_end > vertex_size or index_end > total_indices:
            raise CorruptDataError(
                f"MeshData subset points outside geometry buffers: {header.name}"
            )
        subset_vertex_start = (
            vertex_start
            + header.vertex_offset
            + index_base * header.stride
        )
        encoding = position_formats[header.stride]
        positions = tuple(
            _unpack_vertices(
                data,
                subset_vertex_start,
                header.vertex_count,
                header.stride,
                endian + ("3f" if encoding == "FLOAT" else "3e"),
            )
        )
        faces = _subset_faces(header, indices, index_base)
        part_indices, part_index_offset = composite_part_data.get(
            header,
            ((), None),
        )
        declaration_part_offset = declaration_part_offsets.get(header)
        explicit_uv_offsets = ()
        decoded_channels = ()
        uv_source = "none"
        # The declared skinned offsets only hold for one 4-byte skin block.
        # With two, bytes 16-23 are weights, so UVs are searched after them.
        extended_skin = (
            mesh_type == 1
            and bool(header.palette)
            and header.bones_per_vertex > 4
        )
        require_uv_topology = endian == ">" or extended_skin
        normal_offset = (
            _tangent_frame_offset(
                data,
                subset_vertex_start,
                header.vertex_count,
                header.stride,
                _first_frame_offset(header, mesh_type, encoding),
                endian,
                detached_tangent=extended_skin,
            )
            if endian == "<"
            else None
        )
        if normal_offset is not None and normal_offset > 8:
            # Skin bytes, float positions or extra fields moved the tangent
            # frame, so the offsets known for the common layouts do not hold.
            block_channels = _pc_uv_block_channels(
                data,
                subset_vertex_start,
                header.vertex_count,
                header.stride,
                _uv_block_offset(normal_offset),
                declaration_part_offset,
                faces,
                mesh_type,
                retain_pc_vehicle_uv_candidates,
            )
            if block_channels:
                explicit_uv_offsets, decoded_channels = zip(*block_channels)
                uv_source = "pc_tangent_frame"
        if (
            not explicit_uv_offsets
            and endian == "<"
            and not extended_skin
        ):
            explicit_uv_offsets = _pc_skinned_uv_offsets(
                mesh_type,
                header.stride,
                header.palette,
                retain_pc_vehicle_uv_candidates,
            )
            if explicit_uv_offsets:
                uv_source = (
                    "pc_vehicle_shader_route_candidates"
                    if retain_pc_vehicle_uv_candidates
                    and mesh_type == 1
                    and header.stride == 48
                    else "verified_pc_skinned_declaration"
                )
        if not explicit_uv_offsets and endian == "<":
            explicit_uv_offsets = _pc_stride_48_uv_offsets(
                mesh_type,
                header.stride,
                declaration_part_offset,
                retain_pc_vehicle_uv_candidates,
            )
            if explicit_uv_offsets:
                uv_source = (
                    "pc_vehicle_shader_route_candidates"
                    if retain_pc_vehicle_uv_candidates
                    and mesh_type == 0
                    else "verified_pc_stride_48_declaration"
                )
        if (
            not explicit_uv_offsets
            and endian == "<"
            and mesh_type == 2
        ):
            explicit_uv_offsets = composite_uv_offsets.get(
                (header.stride, declaration_part_offset),
                (),
            )
            if explicit_uv_offsets:
                uv_source = "topology_fallback"
        if explicit_uv_offsets and not decoded_channels:
            decoded_channels = tuple(
                _decode_uv_channel(
                    data,
                    subset_vertex_start,
                    header.vertex_count,
                    header.stride,
                    offset,
                    endian,
                    require_variation=False,
                    max_magnitude=(
                        None
                        if (
                            mesh_type == 2
                            and declaration_part_offset in {32, 36}
                        )
                        else 64.0
                    ),
                )
                for offset in explicit_uv_offsets
            )
            if any(channel is None for channel in decoded_channels):
                if uv_source == "pc_vehicle_shader_route_candidates":
                    valid = tuple(
                        (offset, channel)
                        for offset, channel in zip(
                            explicit_uv_offsets,
                            decoded_channels,
                        )
                        if channel is not None
                    )
                    explicit_uv_offsets = tuple(
                        offset for offset, _ in valid
                    )
                    decoded_channels = tuple(
                        channel for _, channel in valid
                    )
                elif explicit_uv_offsets == (28, 36, 32, 24):
                    explicit_uv_offsets = ()
                    decoded_channels = ()
                    uv_source = "none"
                else:
                    raise CorruptDataError(
                        "PC declared UV channels are invalid for "
                        f"{header.name}"
                    )
        if explicit_uv_offsets:
            uvs = decoded_channels[0]
            secondary_uvs = (
                decoded_channels[1]
                if len(decoded_channels) > 1
                else ()
            )
            additional_uvs = decoded_channels[2:]
            uv_offsets = explicit_uv_offsets
        if not explicit_uv_offsets:
            uv_offset = _detect_uv_offset(
                data,
                subset_vertex_start,
                header.vertex_count,
                header.stride,
                endian,
                faces if require_uv_topology else (),
                first_offset=(
                    _uv_block_offset(normal_offset)
                    if normal_offset is not None
                    else (12 if encoding == "FLOAT" else 8) + 16
                    if extended_skin
                    else 16
                ),
                skip_vectors=extended_skin and normal_offset is None,
            )
        if not explicit_uv_offsets and uv_offset is None:
            uvs = tuple((0.0, 0.0) for _ in range(header.vertex_count))
            secondary_uvs = ()
            additional_uvs = ()
            uv_offsets = ()
            uv_source = "none"
        elif not explicit_uv_offsets:
            decoded_uvs = _decode_uv_channel(
                data,
                subset_vertex_start,
                header.vertex_count,
                header.stride,
                uv_offset,
                endian,
            )
            uvs = decoded_uvs or tuple(
                (0.0, 0.0) for _ in range(header.vertex_count)
            )
            secondary_offset = uv_offset + 4
            secondary_uvs = (
                _decode_uv_channel(
                    data,
                    subset_vertex_start,
                    header.vertex_count,
                    header.stride,
                    secondary_offset,
                    endian,
                )
                if secondary_offset + 4 <= header.stride
                else None
            ) or ()
            if (
                require_uv_topology
                and secondary_uvs
                and (
                    _uv_non_degenerate_ratio(
                        data,
                        subset_vertex_start,
                        header.stride,
                        secondary_offset,
                        endian,
                        faces,
                    )
                    or 0.0
                )
                < 0.25
            ):
                secondary_uvs = ()
            additional_uvs = ()
            uv_offsets = (
                (uv_offset, secondary_offset)
                if secondary_uvs
                else (uv_offset,)
            )
            uv_source = "stride_heuristic"
        influences = _read_influences(
            data,
            subset_vertex_start,
            header.vertex_count,
            header.stride,
            header.bones_per_vertex,
            header.palette,
            mesh_type,
            encoding,
        )
        packed_normals = endian == ">"
        if packed_normals:
            normal_offset = _packed_normal_offset(
                data,
                subset_vertex_start,
                header.vertex_count,
                header.stride,
                endian,
            )
        subset = MeshSubset(
            name=header.name,
            positions=positions,
            faces=faces,
            uvs=uvs,
            influences=influences,
            vertex_stride=header.stride,
            secondary_uvs=secondary_uvs,
            uv_offsets=uv_offsets,
            additional_uvs=additional_uvs,
            palette=header.palette,
            part_indices=part_indices,
            part_index_offset=part_index_offset,
            uv_source=uv_source,
            normals=(
                _decode_normals(
                    data,
                    subset_vertex_start,
                    header.vertex_count,
                    header.stride,
                    normal_offset,
                    endian,
                    packed=packed_normals,
                )
                if normal_offset is not None
                else ()
            ),
            normal_offset=normal_offset,
            vertex_data=data[
                subset_vertex_start : subset_vertex_start
                + header.vertex_count * header.stride
            ],
        )
        subsets.append(with_declared_uvs(subset, shader_layouts, endian))
    if not subsets:
        raise CorruptDataError("MeshData contains no importable visual subsets")
    return MeshAsset(mesh_type=mesh_type, endian=endian, subsets=tuple(subsets))


# Vertex field codes of four floats and of four halves without a usage.
_VALUE_FORMATS = {4: "4f", 8: "4e"}


def subset_vertex_values(
    subset: MeshSubset, offset: int, code: int, endian: str
) -> list[float]:
    """Read one four-value vertex field, as four numbers for each vertex.

    ``code`` is the field code of a shader vertex layout. Values that are not
    finite become zero.
    """
    record = _VALUE_FORMATS.get(code)
    if record is None:
        raise CorruptDataError(f"Vertex field code {code} has no four values")
    rest = subset.vertex_stride - offset - struct.calcsize("<" + record)
    if offset < 0 or rest < 0:
        raise CorruptDataError(
            f"Vertex field at byte {offset} exceeds the stride of "
            f"{subset.name}"
        )
    if len(subset.vertex_data) != subset.vertex_stride * len(
        subset.positions
    ):
        raise CorruptDataError(f"{subset.name} has no stored vertices")
    return [
        value if math.isfinite(value) else 0.0
        for values in struct.iter_unpack(
            f"{endian}{offset}x{record}{rest}x", subset.vertex_data
        )
        for value in values
    ]


def _subset_with_faces(
    subset: MeshSubset,
    faces: list[tuple[int, int, int]],
) -> MeshSubset:
    """Copy a subset with only these faces and the vertices they use."""
    source_indices = []
    remap = {}
    remapped_faces = []
    for face in faces:
        remapped = []
        for source_index in face:
            target_index = remap.get(source_index)
            if target_index is None:
                target_index = len(source_indices)
                remap[source_index] = target_index
                source_indices.append(source_index)
            remapped.append(target_index)
        remapped_faces.append(tuple(remapped))

    def project(values):
        return (
            tuple(values[index] for index in source_indices)
            if values
            else ()
        )

    return replace(
        subset,
        positions=project(subset.positions),
        faces=tuple(remapped_faces),
        uvs=project(subset.uvs),
        influences=project(subset.influences),
        secondary_uvs=project(subset.secondary_uvs),
        additional_uvs=tuple(
            project(channel) for channel in subset.additional_uvs
        ),
        part_indices=project(subset.part_indices),
        normals=project(subset.normals),
        vertex_data=(
            b"".join(
                subset.vertex_data[
                    index * subset.vertex_stride : (index + 1)
                    * subset.vertex_stride
                ]
                for index in source_indices
            )
            if subset.vertex_data
            else b""
        ),
    )


def remove_mesh_parts(
    asset: MeshAsset,
    part_indices: Iterable[int],
) -> MeshAsset:
    """Drop faces owned by the given parts, keeping every subset in place.

    Subset order and count stay unchanged so surface assignments still line
    up, even when a subset loses all of its faces. A face whose vertices do
    not all belong to removed parts is kept.
    """
    removed = frozenset(part_indices)
    subsets = []
    for subset in asset.subsets:
        if subset.part_indices and removed:
            faces = [
                face
                for face in subset.faces
                if not all(
                    subset.part_indices[index] in removed for index in face
                )
            ]
            if len(faces) != len(subset.faces):
                subset = _subset_with_faces(subset, faces)
        subsets.append(subset)
    return replace(asset, subsets=tuple(subsets))


def split_mesh_subset_by_parts(
    subset: MeshSubset,
) -> tuple[tuple[int, MeshSubset], ...]:
    if not subset.part_indices:
        return ()
    if len(subset.part_indices) != len(subset.positions):
        raise CorruptDataError(
            f"Composite part count does not match vertices in {subset.name}"
        )

    grouped_faces: dict[int, list[tuple[int, int, int]]] = {}
    for face in subset.faces:
        part_values = {subset.part_indices[index] for index in face}
        if len(part_values) != 1:
            raise CorruptDataError(
                f"Composite triangle crosses part boundaries in {subset.name}"
            )
        part_index = next(iter(part_values))
        grouped_faces.setdefault(part_index, []).append(face)

    return tuple(
        (part_index, _subset_with_faces(subset, faces))
        for part_index, faces in grouped_faces.items()
    )


def _composite_part_payload(
    data: bytes,
    offset: int,
    endian: str,
) -> tuple[
    tuple[float, float, float, float, float, float],
    tuple[float, ...],
] | None:
    if offset + 72 > len(data):
        return None
    values = struct.unpack_from(endian + "18f", data, offset)
    if not all(math.isfinite(value) for value in values):
        return None
    bounds = values[:6]
    if any(bounds[axis] > bounds[axis + 3] for axis in range(3)):
        return None
    transform = values[6:]
    for row in range(3):
        length = math.sqrt(
            sum(transform[row * 3 + column] ** 2 for column in range(3))
        )
        if not 0.01 <= length <= 100.0:
            return None
    if any(abs(value) > 1_000_000 for value in values):
        return None
    return bounds, transform


def _first_composite_part_list(data: bytes) -> tuple[CompositePart, ...]:
    """Read the first PC part list by its layout, whatever its name prefixes.

    A list is a `uint32` count, then per part a `uint32`, a NUL-terminated
    name, and the 18-float payload. A match needs every counted record.
    """
    for start in range(0, len(data) - 3):
        count = struct.unpack_from("<I", data, start)[0]
        if not 1 <= count <= 1024:
            continue
        parts = []
        position = start + 4
        while len(parts) < count:
            name_start = position + 4
            name_end = data.find(b"\0", name_start, name_start + 256)
            if name_end <= name_start:
                break
            raw = data[name_start:name_end]
            if not all(32 <= value < 127 for value in raw):
                break
            payload = _composite_part_payload(data, name_end + 1, "<")
            if payload is None:
                break
            parts.append(
                CompositePart(
                    name=raw.decode("ascii").rsplit("|", 1)[-1],
                    bounds=payload[0],
                    transform=payload[1],
                    source_offset=name_start,
                )
            )
            position = name_end + 1 + 72
        if len(parts) == count:
            return tuple(parts)
    return ()


def parse_composite_lod_parts(
    data: bytes,
    lod_index: int = 0,
    platform: str | None = None,
) -> tuple[CompositePart, ...]:
    if platform == "pc" and lod_index == 0:
        listed = _first_composite_part_list(data)
        if listed:
            return listed
    marker = f"lod{lod_index}|".encode("ascii")
    lower = data.lower()
    parts = []
    position = 0
    if platform in {"xbox360", "ps3"}:
        endians = (">",)
    elif platform == "pc":
        endians = ("<",)
    else:
        endians = ("<", ">")
    while True:
        position = lower.find(marker, position)
        if position < 0:
            break
        value_start = position + len(marker)
        value_end = data.find(
            b"\0",
            value_start,
            min(len(data), value_start + 256),
        )
        if value_end > value_start:
            raw = data[value_start:value_end]
            if all(32 <= value < 127 for value in raw):
                payload = next(
                    (
                        decoded
                        for endian in endians
                        if (
                            decoded := _composite_part_payload(
                                data,
                                value_end + 1,
                                endian,
                            )
                        )
                        is not None
                    ),
                    None,
                )
                parts.append(
                    CompositePart(
                        name=raw.decode("ascii"),
                        bounds=payload[0] if payload else None,
                        transform=payload[1] if payload else None,
                        source_offset=position,
                    )
                )
        position = value_start
    return tuple(parts)


def parse_composite_lod_part_names(
    data: bytes,
    lod_index: int = 0,
) -> tuple[str, ...]:
    return tuple(
        part.name
        for part in parse_composite_lod_parts(data, lod_index)
    )


def parse_watermesh(data: bytes, platform: str | None = None) -> MeshAsset:
    endian = ">" if platform in {"xbox360", "ps3"} else "<"
    if len(data) < 4:
        raise CorruptDataError("WaterMesh is too short")
    body_count = struct.unpack_from(endian + "I", data, 0)[0]
    if body_count > (len(data) - 4) // 8:
        raise CorruptDataError(
            f"WaterMesh body count is invalid: {body_count}"
        )

    position = 4
    positions = []
    faces = []
    for body_index in range(body_count):
        if position + 4 > len(data):
            raise CorruptDataError(
                f"WaterMesh body {body_index} has no vertex count"
            )
        vertex_count = struct.unpack_from(endian + "I", data, position)[0]
        vertex_start = position + 4
        vertex_end = vertex_start + vertex_count * 12
        if vertex_end + 4 > len(data):
            raise CorruptDataError(
                f"WaterMesh body {body_index} vertex buffer is invalid"
            )
        body_positions = tuple(
            tuple(
                float(value)
                for value in struct.unpack_from(
                    endian + "3f",
                    data,
                    vertex_start + index * 12,
                )
            )
            for index in range(vertex_count)
        )

        index_count = struct.unpack_from(endian + "I", data, vertex_end)[0]
        index_start = vertex_end + 4
        index_end = index_start + index_count * 4
        if index_count % 3 or index_end > len(data):
            raise CorruptDataError(
                f"WaterMesh body {body_index} index buffer is invalid"
            )
        indices = struct.unpack_from(
            endian + f"{index_count}I",
            data,
            index_start,
        )
        if indices and max(indices) >= vertex_count:
            raise CorruptDataError(
                f"WaterMesh body {body_index} index exceeds the vertex count"
            )

        vertex_base = len(positions)
        positions.extend(body_positions)
        faces.extend(
            (
                vertex_base + int(indices[index]),
                vertex_base + int(indices[index + 1]),
                vertex_base + int(indices[index + 2]),
            )
            for index in range(0, index_count, 3)
        )
        position = index_end

    if position != len(data):
        raise CorruptDataError(
            f"WaterMesh has {len(data) - position} trailing byte(s)"
        )

    positions_tuple = tuple(positions)
    subset = MeshSubset(
        name="Water",
        positions=positions_tuple,
        faces=tuple(faces),
        uvs=tuple((0.0, 0.0) for _ in positions_tuple),
        influences=tuple(() for _ in positions_tuple),
        vertex_stride=12,
    )
    return MeshAsset(mesh_type=3, endian=endian, subsets=(subset,))
