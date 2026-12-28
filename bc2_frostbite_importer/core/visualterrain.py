# SPDX-License-Identifier: GPL-3.0-or-later

"""``VisualTerrain`` resources: decal meshes, layer tiles, combinations.

The record layout was worked out by openbc2/bc2-exporter (GPL-3.0-or-later).
PC files are little-endian. Battlefield 1943 files have the same records in
big-endian order.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

from .errors import CorruptDataError

try:
    import numpy as _np
except ImportError:
    _np = None


DECAL_VERTEX_SIZE = 28
_MAX_COUNT = 1_000_000


@dataclass(frozen=True)
class TerrainDecalSection:
    """Triangles of one decal mesh that share a shader."""

    shader: str
    second_name: str
    undergrowth_shader: str
    first_index: int
    triangle_count: int
    bounds: tuple[float, ...]
    flag: int


@dataclass(frozen=True)
class TerrainDecalMesh:
    """Decal geometry over one terrain tile, in Frostbite world space."""

    sections: tuple[TerrainDecalSection, ...]
    positions: tuple[tuple[float, float, float], ...]
    uvs: tuple[tuple[float, float], ...]
    # Four halves per vertex. The last one is the opacity; the use of the
    # others is unknown.
    colors: tuple[tuple[float, float, float, float], ...]
    indices: tuple[int, ...]


@dataclass(frozen=True)
class TerrainUndergrowthItem:
    mesh: str
    second_name: str
    shader: str
    parameters: tuple[float, ...]
    tail: bytes


@dataclass(frozen=True)
class TerrainCombination:
    """One set of layers a terrain cell can use."""

    shader: str
    undergrowth_shader: str
    layer_count: int
    masked_layer_count: int
    undergrowth: tuple[tuple[TerrainUndergrowthItem, ...], ...]


@dataclass(frozen=True)
class TerrainLayerTile:
    """Per-cell layer data for one heightfield, row by row."""

    bounds: tuple[float, ...]
    slot_pitch: int
    slot_border: int
    slots_across: int
    slots_down: int
    grid: int
    # Four mask-atlas slots and four cells-per-slot values for each cell.
    slots: tuple[int, ...]
    cells_per_slot: bytes
    combinations: bytes
    heightfield: str
    mask_atlas: str


@dataclass(frozen=True)
class VisualTerrain:
    # One entry per tile, or None for a tile without decals. The coarse list
    # repeats the same sections with fewer triangles.
    decal_meshes: tuple[TerrainDecalMesh | None, ...]
    coarse_decal_meshes: tuple[TerrainDecalMesh | None, ...]
    combinations: tuple[TerrainCombination, ...]
    tiles: tuple[TerrainLayerTile, ...]


@dataclass(frozen=True)
class TerrainLayerMasks:
    """Mask-atlas slots laid out in world space for equally sized cells."""

    min_x: float
    min_z: float
    cell_size: float
    cell_pixels: int
    width: int
    height: int
    # Blue, green, red, alpha bytes; masked layers 0-3 are R, G, B, and A.
    # The first row is the lowest Z.
    pixels: bytes


class _Reader:
    def __init__(self, data: bytes, endian: str = "<"):
        self.data = data
        self.endian = endian
        self.position = 0

    def take(self, size: int, context: str) -> bytes:
        end = self.position + size
        if end > len(self.data):
            raise CorruptDataError(f"VisualTerrain ends inside {context}")
        raw = self.data[self.position:end]
        self.position = end
        return raw

    def unpack(self, layout: str, context: str) -> tuple:
        layout = self.endian + layout
        return struct.unpack(
            layout, self.take(struct.calcsize(layout), context)
        )

    def count(self, context: str) -> int:
        value = self.unpack("I", context)[0]
        if value > _MAX_COUNT:
            raise CorruptDataError(f"Unsafe VisualTerrain {context}: {value:,}")
        return value

    def text(self, context: str) -> str:
        end = self.data.find(b"\0", self.position)
        if end < 0:
            raise CorruptDataError(f"VisualTerrain {context} is not terminated")
        raw = self.data[self.position:end]
        self.position = end + 1
        return raw.decode("latin-1")

    def bounds(self, context: str) -> tuple[float, ...]:
        values = self.unpack("6f", context)
        if not all(math.isfinite(value) for value in values):
            raise CorruptDataError(f"VisualTerrain {context} are not finite")
        return values


def _decal_mesh(reader: _Reader) -> TerrainDecalMesh | None:
    sections = []
    for _ in range(reader.count("decal section count")):
        names = [reader.text("decal section name") for _ in range(3)]
        first_index, triangle_count = reader.unpack("II", "decal section")
        bounds = reader.bounds("decal section bounds")
        flag = reader.unpack("I", "decal section flag")[0]
        sections.append(
            TerrainDecalSection(
                *names, first_index, triangle_count, bounds, flag
            )
        )
    vertex_count = reader.count("decal vertex count")
    vertex_bytes, index_count = reader.unpack("II", "decal buffer sizes")
    if vertex_bytes != vertex_count * DECAL_VERTEX_SIZE:
        raise CorruptDataError(
            "VisualTerrain decal vertex buffer has an unexpected stride"
        )
    vertices = tuple(
        struct.iter_unpack(
            reader.endian + "5f4e", reader.take(vertex_bytes, "decal vertices")
        )
    )
    indices = reader.unpack(f"{index_count}I", "decal indices")
    if max(indices, default=-1) >= vertex_count:
        raise CorruptDataError("VisualTerrain decal index is out of range")
    if any(
        section.first_index + section.triangle_count * 3 > index_count
        for section in sections
    ):
        raise CorruptDataError("VisualTerrain decal section is out of range")
    if not sections and not vertices and not indices:
        return None
    return TerrainDecalMesh(
        sections=tuple(sections),
        positions=tuple(vertex[:3] for vertex in vertices),
        uvs=tuple(vertex[3:5] for vertex in vertices),
        colors=tuple(vertex[5:] for vertex in vertices),
        indices=indices,
    )


def _combination(reader: _Reader) -> TerrainCombination:
    shader = reader.text("combination shader")
    undergrowth_shader = reader.text("combination undergrowth shader")
    layers, masked = reader.unpack("II", "combination layer counts")
    groups = []
    for _ in range(reader.count("undergrowth group count")):
        items = []
        for _ in range(reader.count("undergrowth item count")):
            names = [reader.text("undergrowth item name") for _ in range(3)]
            parameters = reader.unpack("12f", "undergrowth item parameters")
            tail = reader.take(2, "undergrowth item tail")
            items.append(TerrainUndergrowthItem(*names, parameters, tail))
        groups.append(tuple(items))
    return TerrainCombination(
        shader, undergrowth_shader, layers, masked, tuple(groups)
    )


def _layer_tile(reader: _Reader, combination_count: int) -> TerrainLayerTile:
    bounds = reader.bounds("layer tile bounds")
    pitch, border, across, down, grid = reader.unpack("5I", "layer tile header")
    if not 1 <= grid <= 4096:
        raise CorruptDataError(f"Unsafe VisualTerrain layer grid: {grid}")
    cells = grid * grid
    slots = reader.unpack(f"{cells * 4}H", "layer tile slots")
    cells_per_slot = reader.take(cells * 4, "layer tile slot scales")
    if reader.unpack("I", "layer tile grid")[0] != grid:
        raise CorruptDataError("VisualTerrain layer grids differ in size")
    combinations = reader.take(cells, "layer tile combinations")
    if max(combinations) >= combination_count:
        raise CorruptDataError(
            "VisualTerrain layer tile uses an unknown combination"
        )
    if max(slots) >= across * down:
        raise CorruptDataError(
            "VisualTerrain layer tile uses a slot outside its mask atlas"
        )
    return TerrainLayerTile(
        bounds=bounds,
        slot_pitch=pitch,
        slot_border=border,
        slots_across=across,
        slots_down=down,
        grid=grid,
        slots=slots,
        cells_per_slot=cells_per_slot,
        combinations=combinations,
        heightfield=reader.text("layer tile heightfield"),
        mask_atlas=reader.text("layer tile mask atlas"),
    )


def parse_visual_terrain(
    data: bytes, platform: str | None = "pc"
) -> VisualTerrain:
    """Parse a ``VisualTerrain`` of the PC or Battlefield 1943 to its end."""
    if platform not in {None, "pc", "xbox360"}:
        raise CorruptDataError(
            f"VisualTerrain is not supported for platform {platform!r}"
        )
    reader = _Reader(data, ">" if platform == "xbox360" else "<")
    # A tile without decals stores four zero words in each list.
    tile_count = reader.count("tile count")
    decal_meshes = tuple(_decal_mesh(reader) for _ in range(tile_count))
    coarse_decal_meshes = tuple(_decal_mesh(reader) for _ in range(tile_count))
    combinations = tuple(
        _combination(reader) for _ in range(reader.count("combination count"))
    )
    tiles = tuple(
        _layer_tile(reader, len(combinations))
        for _ in range(reader.count("layer tile count"))
    )
    if len(tiles) != len(decal_meshes):
        raise CorruptDataError(
            f"VisualTerrain has {len(decal_meshes)} decal meshes for "
            f"{len(tiles)} tiles"
        )
    if reader.position != len(data):
        raise CorruptDataError(
            f"VisualTerrain has {len(data) - reader.position:,} trailing bytes"
        )
    return VisualTerrain(
        decal_meshes, coarse_decal_meshes, combinations, tiles
    )


def _tile_cell_size(tile: TerrainLayerTile) -> float:
    return (tile.bounds[3] - tile.bounds[0]) / tile.grid


def _slot_pixels(tile: TerrainLayerTile) -> int:
    return tile.slot_pitch - 2 * tile.slot_border


def build_layer_masks(
    terrain: VisualTerrain,
    atlas: bytes,
    atlas_width: int,
    atlas_height: int,
) -> dict[float, TerrainLayerMasks]:
    """Unpack the 8-bit mask atlas, one image for each terrain cell size.

    A slot covers ``cells_per_slot`` cells in each direction, aligned to
    multiples of that count. The image keeps the density of the finest slot in
    use, so no mask detail is lost. Tiles without masked layers are left out.
    """
    if _np is None:
        raise RuntimeError("Terrain layer masks need NumPy")
    if len(atlas) < atlas_width * atlas_height:
        raise CorruptDataError("Terrain mask atlas is truncated")
    source = _np.frombuffer(
        atlas, dtype=_np.uint8, count=atlas_width * atlas_height
    ).reshape(atlas_height, atlas_width)
    masked_counts = _np.asarray(
        [item.masked_layer_count for item in terrain.combinations],
        dtype=_np.intp,
    )
    groups: dict[float, list] = {}
    for tile in terrain.tiles:
        combinations = _np.frombuffer(tile.combinations, dtype=_np.uint8)
        counts = masked_counts[combinations]
        if not counts.any():
            continue
        if (
            tile.slots_across * tile.slot_pitch > atlas_width
            or tile.slots_down * tile.slot_pitch > atlas_height
            or _slot_pixels(tile) < 1
        ):
            raise CorruptDataError("Terrain mask slots exceed their atlas")
        groups.setdefault(_tile_cell_size(tile), []).append((tile, counts))

    result = {}
    for cell_size, members in groups.items():
        prepared = []
        cell_pixels = 1
        for tile, counts in members:
            slots = _np.asarray(tile.slots, dtype=_np.intp).reshape(-1, 4)
            scales = (
                _np.frombuffer(tile.cells_per_slot, dtype=_np.uint8)
                .reshape(-1, 4)
                .astype(_np.intp)
            )
            for layer in range(min(4, int(counts.max()))):
                cells = _np.nonzero(counts > layer)[0]
                scale = scales[cells, layer]
                if not scale.all():
                    raise CorruptDataError(
                        "VisualTerrain masked layer has no slot scale"
                    )
                cell_pixels = max(
                    cell_pixels, -(-_slot_pixels(tile) // int(scale.min()))
                )
                prepared.append(
                    (tile, layer, cells, slots[cells, layer], scale)
                )
        min_x = min(tile.bounds[0] for tile, _ in members)
        min_z = min(tile.bounds[2] for tile, _ in members)
        across = round(
            (max(tile.bounds[3] for tile, _ in members) - min_x) / cell_size
        )
        down = round(
            (max(tile.bounds[5] for tile, _ in members) - min_z) / cell_size
        )
        width, height = across * cell_pixels, down * cell_pixels
        if max(width, height) > 16_384:
            raise CorruptDataError("Unsafe terrain layer mask size")
        image = _np.zeros((height, width, 4), dtype=_np.uint8)
        inside = (_np.arange(cell_pixels) + 0.5) / cell_pixels
        for tile, layer, cells, slot, scale in prepared:
            slot_row, slot_column = _np.divmod(slot, tile.slots_across)
            row, column = _np.divmod(cells, tile.grid)
            pixels = _slot_pixels(tile)

            def taps(cell, atlas_slot):
                # Texel positions inside the atlas; the slot border supplies
                # the neighbors that linear filtering needs at an edge.
                position = (
                    ((cell % scale)[:, None] + inside) * pixels / scale[:, None]
                    + (atlas_slot * tile.slot_pitch + tile.slot_border)[
                        :, None
                    ]
                    - 0.5
                )
                first = _np.floor(position)
                return (
                    first.astype(_np.intp).clip(0),
                    (position - first).astype(_np.float32),
                )

            y, y_part = taps(row, slot_row)
            x, x_part = taps(column, slot_column)
            y1 = _np.minimum(y + 1, atlas_height - 1)[:, :, None]
            x1 = _np.minimum(x + 1, atlas_width - 1)[:, None, :]
            y, x = y[:, :, None], x[:, None, :]
            y_part, x_part = y_part[:, :, None], x_part[:, None, :]
            top = source[y, x] * (1 - x_part) + source[y, x1] * x_part
            bottom = source[y1, x] * (1 - x_part) + source[y1, x1] * x_part
            values = _np.rint(top * (1 - y_part) + bottom * y_part)
            row = row + round((tile.bounds[2] - min_z) / cell_size)
            column = column + round((tile.bounds[0] - min_x) / cell_size)
            targets = image.reshape(
                down, cell_pixels, across, cell_pixels, 4
            )
            targets[row, :, column, :, (2, 1, 0, 3)[layer]] = values.astype(
                _np.uint8
            )
        result[cell_size] = TerrainLayerMasks(
            min_x=min_x,
            min_z=min_z,
            cell_size=cell_size,
            cell_pixels=cell_pixels,
            width=width,
            height=height,
            pixels=image.tobytes(),
        )
    return result


def combination_indices(tile: TerrainLayerTile, x, z):
    """Combination of the cell at each world position, clamped to the tile."""
    if _np is None:
        raise RuntimeError("Terrain cell lookup needs NumPy")
    size = _tile_cell_size(tile)
    column = _np.floor((_np.asarray(x) - tile.bounds[0]) / size)
    row = _np.floor((_np.asarray(z) - tile.bounds[2]) / size)
    cells = (
        row.clip(0, tile.grid - 1) * tile.grid
        + column.clip(0, tile.grid - 1)
    ).astype(_np.intp)
    return _np.frombuffer(tile.combinations, dtype=_np.uint8)[cells]
