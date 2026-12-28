# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import dataclasses
import errno
import gzip
import io
import os
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

from bc2_frostbite_importer.core import terrain as terrain_module
from bc2_frostbite_importer.core import texture
from bc2_frostbite_importer.core import xenos
from bc2_frostbite_importer.core.assembly import (
    animation_tree_base_set_references,
    animation_tree_clip_references,
    animation_tree_replacement_references,
    character_animation_links,
    modular_assembly,
    vehicle_entity_path_for_mesh_set,
    vehicle_part_state,
)
from bc2_frostbite_importer.core.catalog import (
    SCHEMA_VERSION,
    AssetCatalog,
    delete_catalog,
)
from bc2_frostbite_importer.core.dbx import (
    DbxDocument,
    DbxElement,
    _number32,
    dbx_to_xml,
    float32_from_text,
    parse_dbx,
)
from bc2_frostbite_importer.core.errors import (
    CorruptDataError,
    ExtractionError,
    UnsupportedFormatError,
    UnsupportedSourceError,
)
from bc2_frostbite_importer.core.fbrb import (
    FbrbEntry,
    copy_entry,
    read_fbrb,
)
from bc2_frostbite_importer.core.granny import (
    GrannyCurve,
    parse_granny_animation,
    parse_granny_model,
)
from bc2_frostbite_importer.core.installed import (
    folder_fingerprint,
    parse_bundle_manifest,
)
from bc2_frostbite_importer.core.level import (
    FrostbiteTransform,
    LevelResolver,
    MeshDefinition,
    SurfaceShader,
    _unique_virtual_paths,
    discover_levels,
    discover_pc_levels,
    index_level_archives,
    level_archive_paths,
    pc_level_archive_paths,
    repository_level_archive_paths,
    select_destruction_parts,
    with_database_surfaces,
    xbox360_level_archive_paths,
)
from bc2_frostbite_importer.core.mesh import (
    MeshAsset,
    MeshSubset,
    _decode_uv_channel,
    _position_format,
    _unpack_vertices,
    fitting_layouts,
    parse_composite_lod_part_names,
    parse_composite_lod_parts,
    parse_meshdata,
    parse_watermesh,
    remove_mesh_parts,
    split_mesh_subset_by_parts,
    subset_vertex_values,
    with_declared_uvs,
)
from bc2_frostbite_importer.core.records import ArchiveDescriptor
from bc2_frostbite_importer.core.repository import AssetRepository
from bc2_frostbite_importer.core.dxbc import (
    DxbcCoordinateRoute,
    alpha_sources,
    rdef_texture_bindings,
    texture_coordinate_routes,
)
from bc2_frostbite_importer.core.shaderdb import (
    ShaderConstant,
    ShaderRoutes,
    ShaderSampler,
    ShaderVariant,
    ShaderVertexField,
    ShaderVertexLayout,
    _parameter_group,
    _rdef_texture_parameters,
    _vertex_layout,
    parse_shader_database,
)
from bc2_frostbite_importer.core.source import PcIsoSource
from bc2_frostbite_importer.core.stfs import (
    StfsPackage,
    _data_block_offset,
)
from bc2_frostbite_importer.core.terrain import (
    parse_heightfield,
    parse_material_map,
)
from bc2_frostbite_importer.core.texture import (
    _tiled_x,
    _tiled_y,
    convert_texture,
    create_luminance_dds,
)


def make_meshdata(endian: str = ">") -> bytes:
    metadata = bytearray(struct.pack(endian + "IHB", 1, 0, 1))
    metadata.extend(b"triangle\0")
    metadata.extend(struct.pack(endian + "IIIIBBBBH", 1, 3, 0, 0, 12, 3, 0, 0, 0))
    metadata.extend(b"\0" * 4)
    vertices = bytearray()
    for position in ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)):
        vertices.extend(struct.pack(endian + "eee", *position))
        vertices.extend(b"\0" * 6)
    indices = struct.pack(endian + "3H", 0, 1, 2)
    metadata.extend(struct.pack(endian + "III", len(vertices), len(indices), 0))
    return bytes(metadata + vertices + indices)


def make_watermesh(endian: str, bodies) -> bytes:
    data = bytearray(struct.pack(endian + "I", len(bodies)))
    for positions, faces in bodies:
        data.extend(struct.pack(endian + "I", len(positions)))
        for position in positions:
            data.extend(struct.pack(endian + "3f", *position))
        indices = tuple(index for face in faces for index in face)
        data.extend(struct.pack(endian + "I", len(indices)))
        data.extend(struct.pack(endian + f"{len(indices)}I", *indices))
    return bytes(data)


def make_composite_meshdata() -> bytes:
    endian = "<"
    metadata = bytearray(struct.pack(endian + "IHB", 2, 0, 2))
    metadata.extend(b"body\0")
    metadata.extend(
        struct.pack(
            endian + "IIIIBBBBH",
            2,
            6,
            0,
            0,
            32,
            3,
            0,
            2,
            2,
        )
    )
    metadata.extend(struct.pack(endian + "2H", 0, 1))
    metadata.extend(b"door\0")
    metadata.extend(
        struct.pack(
            endian + "IIIIBBBBH",
            1,
            3,
            6,
            0,
            32,
            3,
            0,
            1,
            1,
        )
    )
    metadata.extend(struct.pack(endian + "H", 2))

    vertices = bytearray()
    positions = (
        (0.0, 0.0, 0.0),
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (3.0, 0.0, 0.0),
        (2.0, 1.0, 0.0),
        (4.0, 0.0, 0.0),
        (5.0, 0.0, 0.0),
        (4.0, 1.0, 0.0),
    )
    uvs = ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)) * 3
    part_indices = (0, 0, 0, 1, 1, 1, 2, 2, 2)
    for position, uv, part_index in zip(positions, uvs, part_indices):
        vertex = bytearray(32)
        struct.pack_into(endian + "fff", vertex, 0, *position)
        struct.pack_into(endian + "ee", vertex, 24, *uv)
        vertex[28:32] = bytes((part_index,)) * 4
        vertices.extend(vertex)
    indices = struct.pack(endian + "9H", *range(9))
    metadata.extend(
        struct.pack(endian + "III", len(vertices), len(indices), 0)
    )
    return bytes(metadata + vertices + indices)


def make_granny_container(
    section_data: list[bytes],
    section_relocations: list[list[tuple[int, int, int]]],
    *,
    endian: str = "<",
) -> bytes:
    section_count = 8
    if (
        len(section_data) != section_count
        or len(section_relocations) != section_count
    ):
        raise ValueError("Synthetic Granny fixture requires eight sections")
    descriptor_start = 32 + 72
    data_start = descriptor_start + section_count * 44
    granny = bytearray(data_start)
    magic = bytes.fromhex(
        (
            "29de6cc0baa4532b25f5b7a5f666e2"
            "eec80100000000000000000000000000"
        )
        if endian == "<"
        else (
            "b595110e4bb5a56a502828eb04b37825"
            "000001c8000000000000000000000000"
        )
    )
    granny[:32] = magic
    data_offsets = []
    for payload in section_data:
        data_offsets.append(len(granny))
        granny.extend(payload)
    relocation_offsets = []
    for relocations in section_relocations:
        relocation_offsets.append(len(granny))
        for relocation in relocations:
            granny.extend(struct.pack(endian + "3I", *relocation))
    file_size = len(granny)
    struct.pack_into(
        endian + "18I",
        granny,
        32,
        7,
        file_size,
        0,
        72,
        section_count,
        6,
        0,
        0,
        0,
        0x80000028,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    for index, payload in enumerate(section_data):
        size = len(payload)
        struct.pack_into(
            endian + "11I",
            granny,
            descriptor_start + index * 44,
            0,
            data_offsets[index],
            size,
            size,
            4,
            size,
            size,
            relocation_offsets[index],
            len(section_relocations[index]),
            file_size,
            0,
        )
    return bytes(granny)


def granny_wrapper(
    strings: list[str],
    granny: bytes,
    *,
    animation: bool,
    additive_bone_indices: tuple[int, ...] | None = None,
    wrapper_records: tuple[tuple[int | float, ...], ...] = (),
    endian: str = "<",
) -> bytes:
    """Wrap a Granny file; an additive bone list makes a DeltaAnimation."""
    if animation:
        header = bytearray(struct.pack(endian + "I", 10))
        if additive_bone_indices is not None:
            count = len(additive_bone_indices)
            header.extend(
                struct.pack(
                    f"{endian}{count + 1}I", count, *additive_bone_indices
                )
            )
        header.extend(struct.pack(endian + "I", len(wrapper_records)))
        for bone_index, component_count, *values in wrapper_records:
            if len(values) != int(component_count) * 2:
                raise ValueError("Synthetic wrapper bounds are incomplete")
            header.extend(
                struct.pack(
                    endian + "II" + "f" * len(values),
                    int(bone_index),
                    int(component_count),
                    *values,
                )
            )
        header.extend(struct.pack(endian + "I", len(strings)))
    else:
        header = bytearray(struct.pack(endian + "II", 10, len(strings)))
    result = bytearray(header)
    for value in strings:
        encoded = value.encode("latin-1")
        result.extend(struct.pack(endian + "H", len(encoded)))
        result.extend(encoded)
    result.extend(b"\0" * 4)
    result.extend(granny)
    return bytes(result)


def make_granny_model(*, endian: str = "<") -> bytes:
    strings = ["<file>", "root", "child"]
    record_start = 184 if endian == "<" else 180
    count_offset = 172 if endian == "<" else 168
    pointer_offset = 176 if endian == "<" else 172
    section = bytearray(record_start + 2 * 152)
    struct.pack_into(endian + "I", section, count_offset, 2)
    records = (
        (1, -1, (0.0, 0.0, 0.0)),
        (2, 0, (1.0, 0.0, 0.0)),
    )
    identity_3 = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    identity_4 = (
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
    )
    for index, (name_index, parent, translation) in enumerate(records):
        offset = record_start + index * 152
        struct.pack_into(endian + "IiI", section, offset, name_index, parent, 0)
        struct.pack_into(endian + "3f", section, offset + 12, *translation)
        struct.pack_into(
            endian + "4f",
            section,
            offset + 24,
            0.0,
            0.0,
            0.0,
            1.0,
        )
        struct.pack_into(endian + "9f", section, offset + 40, *identity_3)
        struct.pack_into(endian + "16f", section, offset + 76, *identity_4)
    sections = [bytes(section)] + [b""] * 7
    relocations = [[(pointer_offset, 0, record_start)]] + [
        [] for _ in range(7)
    ]
    return granny_wrapper(
        strings,
        make_granny_container(sections, relocations, endian=endian),
        animation=False,
        endian=endian,
    )


def make_granny_animation(
    additive_bone_indices: tuple[int, ...] | None = None,
    *,
    endian: str = "<",
    wrapper_records: tuple[tuple[int | float, ...], ...] = (),
) -> bytes:
    strings = [
        "<file>",
        "root",
        "group",
        "CurveDataHeader_D4Constant32f",
        "CurveDataHeader_D3Constant32f",
        "CurveDataHeader_DaIdentity",
    ]
    section = bytearray(548)
    struct.pack_into(endian + "I", section, 76, 1)
    struct.pack_into(endian + "I", section, 204, 2)
    struct.pack_into(endian + "I", section, 216, 1)
    struct.pack_into(endian + "II", section, 340, 1, 0)
    struct.pack_into(
        endian + "BBH4f",
        section,
        400,
        5,
        0,
        0,
        0.0,
        0.0,
        0.0,
        1.0,
    )
    struct.pack_into(
        endian + "BBH3f",
        section,
        424,
        4,
        0,
        0,
        1.0,
        2.0,
        3.0,
    )
    struct.pack_into(
        endian + "IfffI",
        section,
        504,
        0,
        1.0,
        1.0 / 30.0,
        1.0,
        1,
    )
    type_section = bytearray(160)
    struct.pack_into(endian + "II", type_section, 0, 1, 3)
    struct.pack_into(endian + "II", type_section, 64, 1, 4)
    struct.pack_into(endian + "II", type_section, 128, 1, 5)
    sections = [bytes(section)] + [b""] * 5 + [bytes(type_section), b""]
    relocations = [
        [
            (80, 0, 500),
            (500, 0, 504),
            (524, 0, 528),
            (528, 0, 204),
            (220, 0, 340),
            (348, 6, 0),
            (352, 0, 400),
            (356, 6, 64),
            (360, 0, 424),
            (364, 6, 128),
        ]
    ] + [[] for _ in range(7)]
    return granny_wrapper(
        strings,
        make_granny_container(sections, relocations, endian=endian),
        animation=True,
        additive_bone_indices=additive_bone_indices,
        wrapper_records=wrapper_records,
        endian=endian,
    )


def make_cubic_granny_animation() -> bytes:
    strings = [
        "<file>",
        "root",
        "group",
        "CurveDataHeader_D4Constant32f",
        "CurveDataHeader_D3I1K32fC32f",
        "CurveDataHeader_DaIdentity",
    ]
    section = bytearray(760)
    struct.pack_into("<I", section, 76, 1)
    struct.pack_into("<I", section, 204, 2)
    struct.pack_into("<I", section, 216, 1)
    struct.pack_into("<II", section, 340, 1, 0)
    struct.pack_into(
        "<BBH4f",
        section,
        400,
        5,
        0,
        0,
        0.0,
        0.0,
        0.0,
        1.0,
    )
    knots = tuple(float(index) for index in range(7))
    controls = tuple(float(value) for value in range(0, 70, 10))
    struct.pack_into("<BBH", section, 424, 2, 3, 0)
    struct.pack_into("<3f", section, 428, 1.0, 0.0, 0.0)
    struct.pack_into("<3f", section, 440, 0.0, 0.0, 0.0)
    struct.pack_into("<I", section, 452, len(knots) + len(controls))
    struct.pack_into("<14f", section, 480, *(knots + controls))
    struct.pack_into(
        "<IfffI",
        section,
        704,
        0,
        6.0,
        1.0,
        1.0,
        1,
    )
    type_section = bytearray(160)
    struct.pack_into("<II", type_section, 0, 1, 3)
    struct.pack_into("<II", type_section, 64, 1, 4)
    struct.pack_into("<II", type_section, 128, 1, 5)
    sections = [bytes(section)] + [b""] * 5 + [bytes(type_section), b""]
    relocations = [
        [
            (80, 0, 700),
            (700, 0, 704),
            (724, 0, 728),
            (728, 0, 204),
            (220, 0, 340),
            (348, 6, 0),
            (352, 0, 400),
            (356, 6, 64),
            (360, 0, 424),
            (364, 6, 128),
            (456, 0, 480),
        ]
    ] + [[] for _ in range(7)]
    return granny_wrapper(
        strings,
        make_granny_container(sections, relocations),
        animation=True,
    )


def make_sampled_granny_animation() -> bytes:
    endian = ">"
    strings = [
        "<file>",
        "root",
        "group",
        "CurveDataHeader_DaKeyframes32f",
    ]
    section = bytearray(760)
    struct.pack_into(endian + "I", section, 76, 1)
    struct.pack_into(endian + "I", section, 204, 2)
    struct.pack_into(endian + "I", section, 216, 1)
    struct.pack_into(endian + "II", section, 340, 1, 0)
    curves = (
        (
            400,
            4,
            480,
            (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 0.0),
        ),
        (412, 3, 512, (0.0, 0.0, 0.0, 2.0, 4.0, 6.0)),
        (
            424,
            9,
            536,
            (
                1.0,
                0.0,
                0.0,
                0.0,
                1.0,
                0.0,
                0.0,
                0.0,
                1.0,
                2.0,
                0.0,
                0.0,
                0.0,
                2.0,
                0.0,
                0.0,
                0.0,
                2.0,
            ),
        ),
    )
    for curve_offset, dimension, controls_offset, controls in curves:
        struct.pack_into(
            endian + "II",
            section,
            curve_offset,
            dimension,
            len(controls),
        )
        struct.pack_into(
            endian + "f" * len(controls),
            section,
            controls_offset,
            *controls,
        )
    struct.pack_into(
        endian + "IfffI",
        section,
        704,
        0,
        1.0,
        1.0,
        1.0,
        1,
    )
    type_section = bytearray(160)
    for offset in (0, 64, 128):
        struct.pack_into(endian + "II", type_section, offset, 1, 3)
    sections = [bytes(section)] + [b""] * 5 + [bytes(type_section), b""]
    relocations = [
        [
            (80, 0, 700),
            (700, 0, 704),
            (724, 0, 728),
            (728, 0, 204),
            (220, 0, 340),
            (348, 6, 0),
            (352, 0, 400),
            (356, 6, 64),
            (360, 0, 412),
            (364, 6, 128),
            (368, 0, 424),
            (408, 0, 480),
            (420, 0, 512),
            (432, 0, 536),
        ]
    ] + [[] for _ in range(7)]
    return granny_wrapper(
        strings,
        make_granny_container(sections, relocations, endian=endian),
        animation=True,
        endian=endian,
    )


def make_fbrb(
    path: str,
    asset_type: str,
    payload: bytes,
    *,
    compress_payload: bool = False,
) -> bytes:
    return make_fbrb_entries(
        ((path, asset_type, payload),),
        compress_payload=compress_payload,
    )


def make_fbrb_entries(
    entries: tuple[tuple[str, str, bytes], ...],
    *,
    compress_payload: bool = False,
) -> bytes:
    strings = bytearray()
    records = bytearray()
    payload = bytearray()
    for path, asset_type, data in entries:
        path_offset = len(strings)
        strings.extend(path.encode() + b"\0")
        type_offset = len(strings)
        strings.extend(asset_type.encode() + b"\0")
        records.extend(
            struct.pack(
                ">6I",
                path_offset,
                0x10000,
                len(payload),
                len(data),
                len(data),
                type_offset,
            )
        )
        payload.extend(data)
    metadata = bytearray(struct.pack(">II", 2, len(strings)))
    metadata.extend(strings)
    metadata.extend(struct.pack(">I", len(entries)))
    metadata.extend(records)
    metadata.extend(b"\1" if compress_payload else b"\0")
    metadata.extend(struct.pack(">I", len(payload)))
    compressed = gzip.compress(bytes(metadata), mtime=0)
    stored_payload = (
        gzip.compress(bytes(payload), mtime=0)
        if compress_payload
        else bytes(payload)
    )
    return (
        b"FbRB"
        + struct.pack(">I", len(compressed))
        + compressed
        + stored_payload
    )


def make_xdvdfs_image(path: Path, archive: bytes):
    sector_size = 2048
    descriptor_offset = 0x10000
    root_sector = 40
    file_sector = 50
    image_size = file_sector * sector_size + len(archive)
    image = bytearray(image_size)
    descriptor = bytearray(sector_size)
    magic = b"MICROSOFT*XBOX*MEDIA"
    descriptor[: len(magic)] = magic
    struct.pack_into("<II", descriptor, 20, root_sector, sector_size)
    descriptor[-len(magic) :] = magic
    image[descriptor_offset : descriptor_offset + sector_size] = descriptor
    name = b"test.fbrb"
    root = bytearray(sector_size)
    struct.pack_into("<HHII", root, 0, 0, 0, file_sector, len(archive))
    root[12] = 0x80
    root[13] = len(name)
    root[14 : 14 + len(name)] = name
    root_offset = root_sector * sector_size
    image[root_offset : root_offset + sector_size] = root
    file_offset = file_sector * sector_size
    image[file_offset : file_offset + len(archive)] = archive
    path.write_bytes(image)


def stfs_physical_block(block: int) -> int:
    """Walk the package and count the hash tables stored before a block."""
    tables = 0
    for index in range(block + 1):
        if index % 0xAA == 0:
            tables += 1
        if index == 0xAA or (index and index % 0x70E4 == 0):
            tables += 1
        if index == 0x70E4:
            tables += 1
    return block + tables


def make_stfs_package(
    path: Path,
    archive: bytes,
    *,
    consecutive: bool = True,
):
    block_size = 0x1000
    data_offset = 0xB000
    archive_start_block = 0xA9
    archive_block_count = (len(archive) + block_size - 1) // block_size
    total_allocated_blocks = archive_start_block + archive_block_count

    def block_offset(block: int) -> int:
        return data_offset + stfs_physical_block(block) * block_size

    image_size = block_offset(total_allocated_blocks - 1) + block_size
    image = bytearray(image_size)
    image[:4] = b"LIVE"
    struct.pack_into(">I", image, 0x340, 0xAD0E)
    struct.pack_into(">I", image, 0x344, 0x000D0000)
    struct.pack_into(">I", image, 0x348, 2)
    struct.pack_into(">Q", image, 0x34C, image_size - data_offset)
    struct.pack_into(">I", image, 0x360, 0x5841097E)
    descriptor = memoryview(image)[0x379 : 0x379 + 0x24]
    descriptor[0] = 0x24
    descriptor[2] = 1
    struct.pack_into("<H", descriptor, 3, 1)
    descriptor[5:8] = (0).to_bytes(3, "little")
    struct.pack_into(">I", descriptor, 0x1C, total_allocated_blocks)
    struct.pack_into(">I", image, 0x3A9, 0)

    def file_record(
        name: str,
        *,
        flags: int,
        block_count: int,
        start_block: int,
        parent: int,
        size: int,
    ) -> bytes:
        encoded = name.encode("ascii")
        record = bytearray(0x40)
        record[: len(encoded)] = encoded
        record[0x28] = len(encoded) | flags
        record[0x29:0x2C] = block_count.to_bytes(3, "little")
        record[0x2C:0x2F] = block_count.to_bytes(3, "little")
        record[0x2F:0x32] = start_block.to_bytes(3, "little")
        struct.pack_into(">H", record, 0x32, parent)
        struct.pack_into(">I", record, 0x34, size)
        return bytes(record)

    table = bytearray(block_size)
    table[0x00:0x40] = file_record(
        "dist",
        flags=0x80,
        block_count=0,
        start_block=0,
        parent=0xFFFF,
        size=0,
    )
    table[0x40:0x80] = file_record(
        "xenon",
        flags=0x80,
        block_count=0,
        start_block=0,
        parent=0,
        size=0,
    )
    table[0x80:0xC0] = file_record(
        "test.fbrb",
        flags=0x40 if consecutive else 0,
        block_count=archive_block_count,
        start_block=archive_start_block,
        parent=1,
        size=len(archive),
    )
    table_offset = block_offset(0)
    image[table_offset : table_offset + block_size] = table
    for index in range(archive_block_count):
        source_start = index * block_size
        chunk = archive[source_start : source_start + block_size]
        destination = block_offset(archive_start_block + index)
        image[destination : destination + len(chunk)] = chunk
    path.write_bytes(image)


def make_heightfield(header_endian: str, sample_endian: str) -> bytes:
    resolution = 4
    data = bytearray(49 + resolution * resolution * 2)
    struct.pack_into(
        header_endian + "6f6IB",
        data,
        0,
        -2.0,
        0.0,
        -2.0,
        2.0,
        10.0,
        2.0,
        resolution,
        0,
        0,
        resolution * 256,
        0,
        1,
        0,
    )
    for index in range(resolution * resolution):
        struct.pack_into(
            sample_endian + "H",
            data,
            49 + index * 2,
            index * 100,
        )
    return bytes(data)


def make_terrain_material_map(endian: str) -> bytes:
    side = 512
    tile_count = 2
    data = bytearray(struct.pack(endian + "IH", side, tile_count))
    for tile_index in range(tile_count):
        packed_value = 0x10 if tile_index == 0 else 0x01
        body = bytes((packed_value, packed_value, 255)) * 256
        data.extend(struct.pack(endian + "I", len(body)))
        data.extend(body)
        data.extend(struct.pack(endian + "256H", *([3] * 256)))
    names = b"defaultmaterial\0Grass\0"
    data.extend(struct.pack(endian + "I", len(names)))
    data.extend(names)
    return bytes(data)


def make_shader_database(
    render_flags: int = 0,
    alpha_reference: int = 0,
) -> bytes:
    parameter_reference = b"P" * 16
    material_reference = b"M" * 16
    layout_reference = b"L" * 16
    texture_name = b"Textures/Test/Color"
    group_size = 4 + 20 + 6 + 2 + 4 + 136

    data = bytearray(b"SHDR\0")
    data.extend(struct.pack("<i", 1))
    data.extend(struct.pack("<i", group_size))
    data.extend(b"\0" * 20)
    data.extend(bytes((0, 0, 0, 1, 0, 0)))
    data.extend(b"\0" * 2)
    data.extend(struct.pack("<i", 3))
    data.extend(texture_name + b"\0" * (136 - len(texture_name)))
    data.extend(struct.pack("<ii", 0, 0))
    data.extend(struct.pack("<ii", 0, 0))
    data.extend(b"\0" * 12)
    data.extend(struct.pack("<i", 1))
    data.extend(parameter_reference)
    data.extend(
        struct.pack("<2I6i", render_flags, alpha_reference, 0, 0, 0, 0, 0, 0)
    )
    data.extend(struct.pack("<i", 1))
    data.extend(parameter_reference * 2 + layout_reference)
    data.extend(b"\0" * 10)
    data.extend(struct.pack("<i", 0))
    data.extend(b"\0" * 2)
    data.extend(struct.pack("<i", 1))
    layout = bytearray(89)
    layout[:16] = layout_reference
    struct.pack_into("<H", layout, 16, 259)
    layout[80] = 1
    struct.pack_into("<I", layout, 81, 0xFFFFFF00)
    layout[85] = 12
    data.extend(layout)
    data.extend(struct.pack("<i", 1))
    data.extend(b"Objects/Test/Mesh/Shaders/Surface\0")
    data.extend(material_reference)
    data.extend(struct.pack("<ii", 0, 0))
    data.extend(struct.pack("<i", 1))
    data.extend(material_reference)
    data.extend(struct.pack("<i", 1))
    data.extend(struct.pack("<h", 0))
    return bytes(data)


def make_vertex_layout(stride: int, codes, *extra_streams):
    """Decode a PC geometry record built from field codes per stream.

    Each extra stream is ``(stride, codes)``.
    """
    sizes = {1: 4, 2: 8, 3: 12, 4: 16, 5: 2, 6: 4, 7: 6, 8: 8, 12: 4, 15: 4}
    raw = bytearray(b"L" * 16 + bytes(73))
    raw[81:85] = b"\xff" * 4
    count = 0
    for stream, (width, fields) in enumerate(((stride, codes), *extra_streams)):
        raw[81 + stream] = stream
        raw[85 + stream] = width
        offset = 0
        for code in fields:
            element = (code & 0xFF, code >> 8, offset, stream)
            raw[16 + count * 4 : 20 + count * 4] = bytes(element)
            offset += sizes.get(code & 0xFF, 4)
            count += 1
    raw[80] = count
    return _vertex_layout(bytes(raw))


def make_layout(stride: int, *, uvs=(), normal=None, part_index=None):
    """A vertex layout that names where a mesh stores these fields."""
    fields = [(6, offset) for offset in uvs]
    if normal is not None:
        fields.append((4 << 8 | 8, normal))
    if part_index is not None:
        fields.append((2 << 8 | 12, part_index))
    return ShaderVertexLayout(
        b"",
        stride,
        0,
        tuple(
            ShaderVertexField(code, offset, 4, index, (0, 1))
            for index, (code, offset) in enumerate(fields)
        ),
    )


def _xenos_fetch(
    register: int,
    slot: int,
    swizzle: tuple[int, int, int, int] = (0, 1, 2, 3),
    *,
    predicated: bool = False,
    operation: int = 1,
    source: int = 0,
    source_swizzle: tuple[int, int, int] = (0, 1, 2),
    dimension: int = 1,
) -> tuple[bool, tuple[int, int, int]]:
    """Texture fetch; swizzle 4 and 5 are constants, 7 keeps the old value.

    Operation 0 is a vertex fetch, and dimension 3 a cube map.
    """
    packed = sum(value << 3 * i for i, value in enumerate(swizzle))
    coordinate = sum(
        value << 26 + 2 * i for i, value in enumerate(source_swizzle)
    )
    return True, (
        operation | source << 5 | register << 12 | slot << 20 | coordinate,
        packed | predicated << 31,
        dimension << 14,
    )


def _xenos_alu(
    operation: int = 0,
    *sources: tuple | None,
    vector: tuple[int, int] = (0, 0),
    scalar: tuple[int, int, int] = (50, 0, 0),
    export: bool = False,
    predicated: bool = False,
    predicate: bool = False,
    clamp: tuple[bool, bool] = (False, False),
    absolute_constants: bool = False,
) -> tuple[bool, tuple[int, int, int]]:
    """Vector and scalar operation on registers.

    A source is (register, swizzle) with "c" for a constant and "-" for a
    negative value as optional third item; ``None`` is constant 0.
    ``vector`` is (register, mask), ``scalar`` is (operation, register, mask).
    The scalar unit reads the third source. ``clamp`` is for both units.
    """
    swizzles = numbers = selected = 0
    for index, source in enumerate(sources):
        if source is None:
            continue
        register, components, *kind = source
        kind = kind[0] if kind else ""
        for i, component in enumerate(components):
            swizzles |= (component - i & 3) << 2 * i + 16 - 8 * index
        swizzles |= ("-" in kind) << 26 - index
        numbers |= register << 16 - 8 * index
        selected |= ("c" not in kind) << 31 - index
    return False, (
        vector[0]
        | absolute_constants << 7
        | scalar[1] << 8
        | export << 15
        | vector[1] << 16
        | scalar[2] << 20
        | clamp[0] << 24
        | clamp[1] << 25
        | scalar[0] << 26,
        swizzles | predicated << 28 | predicate << 27,
        numbers | operation << 24 | selected,
    )


def _xenos_shader(
    *flow,
    vertex: bool = False,
    constants: dict | None = None,
    samplers: dict | None = None,
    literals: dict | None = None,
    inputs: dict | None = None,
    outputs: dict | None = None,
    position_register: int | None = None,
) -> bytes:
    """Compile (control-flow opcode, instructions or jump target) pairs.

    ``constants`` maps registers to (name, element count), ``samplers`` slots
    to names, and ``literals`` registers to four numbers. ``inputs`` maps
    pixel registers, or the addresses of vertex fetches, to their texture
    coordinates, and ``outputs`` vertex exports. ``position_register``
    receives the position of a pixel.
    """
    start = (len(flow) + 1) // 2
    encoded = []
    body = []
    for opcode, value in flow:
        word = opcode << 44
        if isinstance(value, int):
            word |= value
        else:
            word |= start + len(body) | len(value) << 12
            for position, (is_fetch, words) in enumerate(value):
                word |= is_fetch << 16 + 2 * position
                body.append(words)
        encoded.append(word)
    encoded.extend([0] * (len(encoded) % 2))
    code = b"".join(
        struct.pack(
            ">3I",
            first & 0xFFFFFFFF,
            first >> 32 | (second & 0xFFFF) << 16,
            second >> 16,
        )
        for first, second in zip(encoded[::2], encoded[1::2])
    ) + b"".join(struct.pack(">3I", *words) for words in body)
    literals = literals or {}
    inputs = inputs or {}
    links = (outputs or {}) if vertex else inputs
    header = struct.pack(
        ">6I",
        16 * max(len(literals), 1),
        len(code),
        0x40000 if position_register is not None else 0,
        (position_register or 0) << 8,
        0,
        len(links) << 5,
    )
    if vertex:
        header += struct.pack(">3I", 0, len(inputs), 0) + b"".join(
            struct.pack(">I", semantic << 16 | 5 << 12 | address)
            for address, semantic in inputs.items()
        )
    else:
        header += bytes(8)
    header += b"".join(
        struct.pack(">I", register << 8 | 5 << 4 | semantic)
        for register, semantic in links.items()
    )

    # Offsets in the constant table count from after its size.
    entries = [
        (name, 2, register, count)
        for register, (name, count) in (constants or {}).items()
    ] + [(name, 3, slot, 1) for slot, name in (samplers or {}).items()]
    names = b""
    records = b""
    for name, kind, register, count in entries:
        records += struct.pack(
            ">I4H2I",
            28 + 20 * len(entries) + len(names),
            kind,
            register,
            count,
            0,
            0,
            0,
        )
        names += name.encode("ascii") + b"\0"
    table = struct.pack(">3I2I2I", 28, 0, 0, len(entries), 28, 0, 0)
    table += records + names
    table = struct.pack(">I", len(table)) + table
    table += bytes(-len(table) % 4)

    literal_table = bytes(20) + b"".join(
        struct.pack(
            ">2HI", register + (0 if vertex else 256), 4, 16 * index
        )
        for index, register in enumerate(literals)
    ) + bytes(8)

    # The code follows the literal constants in the physical part.
    physical = (
        b"".join(struct.pack(">4f", *item) for item in literals.values())
        or bytes(16)
    ) + code
    parts = table + literal_table + header
    return (
        struct.pack(
            ">9I",
            0x102A1101 if vertex else 0x102A1100,
            36 + len(parts),
            len(physical),
            0,
            36,
            36 + len(table),
            36 + len(table) + len(literal_table),
            0,
            0,
        )
        + parts
        + physical
    )


def make_xbox_shader_database(
    *,
    vertex_shader_index: int = 0,
    key_count: int = 1,
    trailing: bytes = b"",
    render_flags: int = 0,
    alpha_reference: int = 0,
    pixel_shader: bytes = b"PIXL",
) -> bytes:
    entry_reference = b"E" * 16
    layout_reference = b"L" * 16
    program_reference = b"P" * 16
    vertex_reference = b"V" * 16
    pixel_reference = b"X" * 16
    material_key = "Objects/Test/Mesh/Shaders/Surface"
    texture_name = b"Textures/Test/XboxColor"

    data = bytearray(struct.pack(">IBI", 117, 0, 2))
    data.extend(struct.pack(">I", 32))
    data.extend(b"\0" * 20)
    data.extend(bytes(8))

    group_size = 32 + 140
    data.extend(struct.pack(">I", group_size))
    data.extend(b"\0" * 20)
    data.extend(bytes((0, 0, 0, 1, 0, 0)))
    data.extend(b"\0" * 2)
    data.extend(struct.pack("<I", 0x104))
    data.extend(texture_name + b"\0" * (136 - len(texture_name)))

    data.extend(struct.pack(">IHH", 1, 0, 0))
    data.extend(struct.pack(">II", 1, 0))

    data.extend(struct.pack(">I", 1))
    data.extend(vertex_reference)
    data.extend(struct.pack(">I", 4))
    data.extend(b"VERT")
    data.extend(struct.pack(">3I", 0, 0, 0))
    data.extend(struct.pack(">I", 1))
    data.extend(b"\0" * 28)

    data.extend(struct.pack(">I", 1))
    data.extend(pixel_reference)
    data.extend(struct.pack(">I", len(pixel_shader)))
    data.extend(pixel_shader)
    data.extend(struct.pack(">3I", 1, 0, 0))

    data.extend(struct.pack(">I", 1))
    data.extend(program_reference)
    data.extend(
        struct.pack(
            ">8I",
            render_flags,
            alpha_reference,
            0,
            0,
            vertex_shader_index,
            0,
            0,
            1,
        )
    )

    data.extend(struct.pack(">I", key_count))
    for _ in range(key_count):
        data.extend(entry_reference)
        data.extend(bytes(16))
        data.extend(layout_reference)
        data.extend(bytes(44))

    data.extend(struct.pack(">I", 1))
    layout = bytearray(89)
    layout[:16] = layout_reference
    struct.pack_into("<I", layout, 16, 0x103)
    layout[20:24] = bytes((6, 0, 24, 0))
    layout[24:28] = bytes((6, 0, 28, 0))
    layout[28:32] = bytes((6, 0, 32, 0))
    layout[80] = 4
    layout[85] = 36
    data.extend(layout)

    data.extend(struct.pack(">I", 1))
    data.extend(material_key.encode("ascii") + b"\0")
    data.extend(entry_reference)
    data.extend(struct.pack(">I", 0))
    data.extend(struct.pack(">I", 1))
    data.extend(b"Objects/Test/Mesh_lod0/Surface/Standard\0")
    data.extend(layout_reference)
    data.extend(struct.pack(">I", 1))
    data.extend(entry_reference)
    data.extend(struct.pack(">IH", 1, 0))
    data.extend(trailing)
    return bytes(data)


def _dxbc_operand(
    operand_type: int,
    register: int,
    *,
    mask: int | None = None,
    swizzle: tuple[int, int, int, int] | None = None,
    modifier: int = 0,
) -> tuple[int, ...]:
    token = 2 | (operand_type << 12) | (1 << 20)
    if mask is not None:
        token |= mask << 4
    else:
        token |= 1 << 2
        for component, source in enumerate(swizzle or (0, 1, 2, 3)):
            token |= source << (4 + component * 2)
    if modifier:
        return token | 0x80000000, modifier << 6 | 1, register
    return token, register


def _dxbc_immediate(*values: float) -> tuple[int, ...]:
    padded = (*values, *(0.0 for _ in range(4 - len(values))))
    return (
        2 | (4 << 12),
        *(
            struct.unpack("<I", struct.pack("<f", value))[0]
            for value in padded
        ),
    )


def _dxbc_instruction(opcode: int, *operands: tuple[int, ...]):
    length = 1 + sum(len(operand) for operand in operands)
    return (opcode | (length << 24), *(value for operand in operands for value in operand))


def _dxbc_signature(
    semantic: str,
    semantic_index: int,
    register: int,
) -> bytes:
    name = semantic.encode("ascii") + b"\0"
    chunk = bytearray(8 + 24 + len(name))
    struct.pack_into("<II", chunk, 0, 1, 8)
    struct.pack_into(
        "<5I",
        chunk,
        8,
        32,
        semantic_index,
        0,
        3,
        register,
    )
    chunk[28] = 0xF
    chunk[29] = 0xF
    chunk[32:] = name
    return bytes(chunk)


def _dxbc_container(chunks: tuple[tuple[bytes, bytes], ...]) -> bytes:
    table_size = 32 + len(chunks) * 4
    offsets = []
    body = bytearray()
    for name, chunk in chunks:
        offsets.append(table_size + len(body))
        body.extend(name)
        body.extend(struct.pack("<I", len(chunk)))
        body.extend(chunk)
    total_size = table_size + len(body)
    return (
        b"DXBC"
        + b"\0" * 16
        + struct.pack("<III", 1, total_size, len(chunks))
        + struct.pack(f"<{len(offsets)}I", *offsets)
        + body
    )


def _dxbc_program(
    instructions: tuple[int, ...],
    signature: bytes | None = None,
) -> bytes:
    tokens = (0x00010050, 2 + len(instructions), *instructions)
    shader = struct.pack(f"<{len(tokens)}I", *tokens)
    chunks = ((b"SHEX", shader),)
    if signature is not None:
        chunks = ((b"ISGN", signature), *chunks)
    return _dxbc_container(chunks)


def element(
    tag: str,
    *children: DbxElement,
    value: str | None = None,
    **attributes: str,
) -> DbxElement:
    return DbxElement(
        tag=tag,
        attributes=tuple(attributes.items()),
        value=value,
        children=tuple(children),
    )


def make_dbx(root: DbxElement) -> bytes:
    """Encode a tree. Numeric arrays and booleans are written as text."""
    # Element name 0 closes an element, so no real name can have that index.
    strings = {"": 0}
    body = bytearray()

    def add_string(value: str):
        index = strings.setdefault(value, len(strings))
        while index >= 0x80:
            body.append(index & 0x7F | 0x80)
            index >>= 7
        body.append(index)

    def add(item: DbxElement):
        add_string(item.tag)
        container = item.value is None
        body.append((0xA0 if container else 0x20) | len(item.attributes))
        for name, value in item.attributes:
            add_string(name)
            add_string(value)
        if not container:
            add_string(item.value)
            return
        body.append(0)
        for child in item.children:
            add(child)
        body.append(0)

    add(root)
    table = bytearray()
    offsets = bytearray()
    for value in strings:
        offsets.extend(struct.pack(">I", len(table)))
        table.extend(value.encode() + b"\0")
    return (
        b"{binary}"
        + struct.pack(
            ">IIII", 0, 0, len(offsets) + len(table), len(strings)
        )
        + bytes(offsets + table + body)
    )


class MeshTests(unittest.TestCase):
    def test_parses_big_and_little_endian_geometry(self):
        for endian, platform in ((">", "xbox360"), ("<", "pc")):
            with self.subTest(platform=platform):
                mesh = parse_meshdata(make_meshdata(endian), platform)
                subset = mesh.subsets[0]
                self.assertEqual(len(subset.positions), 3)
                self.assertEqual(subset.faces, ((0, 1, 2),))
                self.assertEqual(subset.positions[1], (1.0, 0.0, 0.0))

    @staticmethod
    def _framed_mesh(
        endian,
        *,
        mesh_type=0,
        encoding="e",
        skin=b"",
        padding=0,
        tangent=True,
        scale=1.0,
        palette=(),
        bones=0,
        binormal=False,
        uv_scales=(1.0, 1.0),
    ):
        """One quad facing +Y with a half4 normal and tangent.

        Each UV field maps the quad at its own scale; scale 0 is a flat field.
        A bytes value is stored as it is, for example as a part selector.
        """
        width = 8 if encoding == "e" else 12
        stride = (
            width
            + len(skin)
            + padding
            + (24 if binormal else 16)
            + 4 * len(uv_scales)
        )
        raw = bytearray(struct.pack(endian + "IHB", mesh_type, 0, 1))
        raw.extend(b"quad\0")
        raw.extend(
            struct.pack(
                endian + "IIIIBBBBH",
                2, 4, 0, 0, stride, 3, bones, len(palette), len(palette),
            )
        )
        raw.extend(struct.pack(endian + f"{len(palette)}H", *palette))
        vertices = bytearray()
        for x, z in ((0, 0), (0, 1), (1, 1), (1, 0)):
            position = struct.pack(
                endian + "3" + encoding, x * scale, 0.0, z * scale
            )
            vertices.extend(position.ljust(width, b"\0"))
            vertices.extend(skin + b"\0" * padding)
            vertices.extend(struct.pack(endian + "4e", 0.0, 1.0, 0.0, 1.0))
            vertices.extend(
                struct.pack(endian + "4e", 1.0 if tangent else 3.0, 0, 0, 1)
            )
            if binormal:
                vertices.extend(struct.pack(endian + "4e", 0, 0, 1, 1))
            for uv_scale in uv_scales:
                if isinstance(uv_scale, bytes):
                    vertices.extend(uv_scale)
                    continue
                vertices.extend(
                    struct.pack(endian + "2e", x * uv_scale, z * uv_scale)
                )
        raw.extend(struct.pack(endian + "III", len(vertices), 12, 0))
        raw.extend(vertices)
        raw.extend(struct.pack(endian + "6H", 0, 1, 2, 0, 2, 3))
        return bytes(raw)

    def test_decodes_pc_normals_after_position_and_skin(self):
        skin = bytes((0, 0, 0, 0, 255, 0, 0, 0))
        cases = (
            ({}, 8),
            ({"padding": 8}, 16),
            ({"encoding": "f"}, 12),
            (
                {
                    "mesh_type": 1,
                    "skin": skin,
                    "palette": (0,),
                    "bones": 1,
                    "padding": 8,
                },
                24,
            ),
        )
        for options, offset in cases:
            with self.subTest(options=options):
                subset = parse_meshdata(
                    self._framed_mesh("<", **options), "pc"
                ).subsets[0]
                self.assertEqual(subset.normal_offset, offset)
                self.assertEqual(subset.normals, ((0.0, 1.0, 0.0),) * 4)
                a, b, c = (subset.positions[i] for i in subset.faces[0])
                facing = (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (
                    c[2] - a[2]
                )
                self.assertGreater(facing, 0.0)

    def test_pc_uvs_follow_a_moved_tangent_frame(self):
        nan = float("nan")
        skinned = {
            "mesh_type": 1,
            "skin": bytes((0, 0, 0, 0, 255, 0, 0, 0)),
            "palette": (0,),
            "bones": 1,
        }
        character = {**skinned, "padding": 8}
        part = {"mesh_type": 2, "padding": 8, "palette": (5, 6)}
        selector = bytes((5,) * 4)
        cases = (
            # Fewer than four used fields: the first is the main UV.
            ("one used", {"padding": 8}, (1, 0, 0, 0), (32, 36, 40, 44)),
            ("two used", {"padding": 8}, (1, 2, 0, 0), (32, 36, 40, 44)),
            # Four: object UV, detail UV, decal UV, then the first field.
            ("four used", {"padding": 8}, (1, 2, 3, 4), (36, 44, 40, 32)),
            ("flat first", {"padding": 8}, (0, 2, 0, 0), (36, 32, 40, 44)),
            (
                "binormal",
                {"encoding": "f", "binormal": True},
                (1, 2, 3, 4),
                (40, 48, 44, 36),
            ),
            ("skinned", skinned, (1, 2, 3, 4), (32, 36, 40, 44)),
            # Real soldier meshes use coordinates of up to 100.
            ("character", character, (100, 2, 3, 4), (40, 44, 48, 52)),
            # Zero bytes after the part selector are padding.
            ("parts", part, (1, 2, selector, 0), (32, 36)),
            ("part between", part, (1, selector, 2, 0), (32, 40)),
            # Bytes after a tree's UV can hold anything.
            (
                "tree",
                {"mesh_type": 4, "padding": 8},
                (1, nan, 5, 6),
                (32,),
            ),
        )
        for name, options, scales, offsets in cases:
            with self.subTest(name=name):
                subset = parse_meshdata(
                    self._framed_mesh("<", uv_scales=scales, **options), "pc"
                ).subsets[0]
                self.assertEqual(subset.uv_offsets, offsets)
                self.assertEqual(subset.uv_source, "pc_tangent_frame")
                first = subset.normal_offset + (
                    24 if options.get("binormal") else 16
                )
                channels = (
                    subset.uvs,
                    subset.secondary_uvs,
                    *subset.additional_uvs,
                )
                for offset, channel in zip(offsets, channels):
                    scale = scales[(offset - first) // 4]
                    self.assertEqual(channel[2], (scale, scale))

        vehicle = parse_meshdata(
            self._framed_mesh("<", uv_scales=(1, 2, 3, 4), **skinned),
            "pc",
            retain_pc_vehicle_uv_candidates=True,
        ).subsets[0]
        self.assertEqual(vehicle.uv_offsets, (40, 44, 32, 36))

    def test_normals_need_a_verified_tangent_frame(self):
        no_tangent = parse_meshdata(
            self._framed_mesh("<", tangent=False), "pc"
        ).subsets[0]
        self.assertEqual((no_tangent.normals, no_tangent.normal_offset), ((), None))
        xbox = parse_meshdata(self._framed_mesh(">"), "xbox360").subsets[0]
        self.assertEqual((xbox.normals, xbox.normal_offset), ((), None))

    def test_tangent_frame_settles_position_encoding(self):
        # Large half positions score worse than their float32 misreading.
        raw = self._framed_mesh("<", scale=8000.0)
        subset = parse_meshdata(raw, "pc").subsets[0]
        self.assertEqual(subset.positions[2], (8000.0, 0.0, 8000.0))
        self.assertEqual(subset.normal_offset, 8)
        self.assertNotEqual(
            parse_meshdata(raw, "pc", position_format="FLOAT")
            .subsets[0]
            .positions,
            subset.positions,
        )

    def test_unpacks_one_field_of_every_vertex(self):
        for endian in "<>":
            data = b"??" + b"".join(
                struct.pack(endian + "H2eH", 7, i, -i, 9) for i in range(3)
            )
            expected = [(0.0, 0.0), (1.0, -1.0), (2.0, -2.0)]
            # The last vertex may end right after the field, but not inside.
            for end in (len(data), len(data) - 2):
                self.assertEqual(
                    _unpack_vertices(data[:end], 4, 3, 8, endian + "2e"),
                    expected,
                )
            with self.assertRaises(struct.error):
                _unpack_vertices(data[:-3], 4, 3, 8, endian + "2e")
            self.assertEqual(_unpack_vertices(data, 4, 0, 8, endian + "2e"), [])

    def test_uv_channel_rejects_values_that_are_not_coordinates(self):
        def decode(*values, **options):
            data = b"".join(struct.pack("<2e", *value) for value in values)
            return _decode_uv_channel(
                data, 0, len(values), 4, 0, "<", **options
            )

        good = ((0.0, 0.5), (-64.0, 64.0))
        self.assertEqual(decode(*good), good)
        nan, inf = float("nan"), float("inf")
        for bad in ((nan, 0.0), (0.0, nan), (0.0, -inf), (0.0, -65.0)):
            self.assertIsNone(decode(*good, bad))
        self.assertIsNone(decode(*good, (inf, 0.0), max_magnitude=None))
        self.assertIsNotNone(decode(*good, (99.0, 0.0), max_magnitude=None))
        self.assertIsNone(decode((1.0, 1.0), (1.0, 1.0)))

    def test_splitting_keeps_normals_with_their_vertices(self):
        subset = parse_meshdata(self._framed_mesh("<"), "pc").subsets[0]
        normals = tuple((float(i), 0.0, 0.0) for i in range(4))
        split = dict(
            split_mesh_subset_by_parts(
                dataclasses.replace(
                    subset,
                    faces=((0, 2, 3),),
                    normals=normals,
                    part_indices=(5, 5, 5, 5),
                )
            )
        )[5]
        self.assertEqual(split.normals, (normals[0], normals[2], normals[3]))

    def test_reads_vertex_values_and_keeps_them_when_splitting(self):
        subset = parse_meshdata(self._framed_mesh("<"), "pc").subsets[0]
        stride = 28
        for endian in "<>":
            vertices = b"".join(
                struct.pack(
                    f"{endian}4x4e4f", i, 0.25, float("nan"), 1, i, 2, 3, 4
                )
                for i in range(4)
            )
            source = dataclasses.replace(
                subset,
                faces=((0, 2, 3),),
                part_indices=(5, 5, 5, 5),
                vertex_stride=stride,
                vertex_data=vertices,
            )
            split = dict(split_mesh_subset_by_parts(source))[5]
            for mesh, rows in ((source, (0, 1, 2, 3)), (split, (0, 2, 3))):
                self.assertEqual(
                    subset_vertex_values(mesh, 4, 8, endian),
                    [value for i in rows for value in (i, 0.25, 0, 1)],
                )
                self.assertEqual(
                    subset_vertex_values(mesh, 12, 4, endian),
                    [value for i in rows for value in (i, 2, 3, 4)],
                )
        for offset, code, message in (
            (16, 4, "exceeds the stride"),
            (4, 6, "has no four values"),
        ):
            with self.assertRaisesRegex(CorruptDataError, message):
                subset_vertex_values(source, offset, code, "<")
        self.assertEqual(
            len(subset.vertex_data),
            subset.vertex_stride * len(subset.positions),
        )

    def test_parses_uint32_index_buffer(self):
        metadata = bytearray(struct.pack(">IHB", 0, 0, 1))
        metadata.extend(b"edge\0")
        metadata.extend(
            struct.pack(
                ">IIIIBBBBH",
                1,
                3,
                0,
                0,
                12,
                3,
                0,
                0,
                0,
            )
        )
        vertices = b"".join(
            struct.pack(">fff", *position)
            for position in (
                (0.0, 0.0, 0.0),
                (1.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
            )
        )
        indices = struct.pack(">3I", 0, 1, 2)
        metadata.extend(
            struct.pack(">III", len(vertices), len(indices), 1)
        )
        subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "xbox360",
            position_format="FLOAT",
        ).subsets[0]
        self.assertEqual(subset.faces, ((0, 1, 2),))

    def test_xbox_uv_detection_rejects_degenerate_preferred_field(self):
        endian = ">"
        metadata = bytearray(struct.pack(endian + "IHB", 0, 0, 1))
        metadata.extend(b"visual\0")
        metadata.extend(
            struct.pack(
                endian + "IIIIBBBBH",
                1,
                3,
                0,
                0,
                32,
                3,
                0,
                0,
                0,
            )
        )
        vertices = bytearray()
        for position, uv, degenerate in zip(
            (
                (0.0, 0.0, 0.0),
                (1.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
            ),
            ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
            ((0.0, 0.0), (0.001, 0.001), (0.0005, 0.0005)),
        ):
            vertex = bytearray(32)
            struct.pack_into(endian + "fff", vertex, 0, *position)
            struct.pack_into(endian + "ee", vertex, 16, *uv)
            struct.pack_into(endian + "ee", vertex, 24, *degenerate)
            vertices.extend(vertex)
        indices = struct.pack(endian + "3H", 0, 1, 2)
        metadata.extend(
            struct.pack(endian + "III", len(vertices), len(indices), 0)
        )

        subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "xbox360",
            position_format="FLOAT",
        ).subsets[0]

        self.assertEqual(subset.uv_offsets, (16,))
        self.assertEqual(
            subset.uvs,
            ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
        )

    def test_parses_triangle_strip_and_omits_degenerates(self):
        metadata = bytearray(struct.pack(">IHB", 0, 0, 1))
        metadata.extend(b"strip\0")
        metadata.extend(
            struct.pack(
                ">IIIIBBBBH",
                3,
                4,
                0,
                0,
                12,
                5,
                0,
                0,
                0,
            )
        )
        vertices = b"".join(
            struct.pack(">fff", *position)
            for position in (
                (0.0, 0.0, 0.0),
                (1.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
                (1.0, 1.0, 0.0),
            )
        )
        indices = struct.pack(">5H", 0, 1, 2, 2, 3)
        metadata.extend(
            struct.pack(">III", len(vertices), len(indices), 0)
        )
        subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "xbox360",
            position_format="FLOAT",
        ).subsets[0]
        self.assertEqual(subset.faces, ((0, 1, 2),))

    def test_watermesh_uses_platform_endian_uint32_indices(self):
        positions = (
            (0.0, 2.0, 0.0),
            (1.0, 2.0, 0.0),
            (1.0, 2.0, 1.0),
            (0.0, 2.0, 1.0),
        )
        faces = ((2, 3, 0), (0, 1, 2))
        for endian, platform in ((">", "xbox360"), ("<", "pc")):
            with self.subTest(platform=platform):
                mesh = parse_watermesh(
                    make_watermesh(endian, ((positions, faces),)),
                    platform,
                )
                subset = mesh.subsets[0]
                self.assertEqual(subset.positions, positions)
                self.assertEqual(subset.faces, faces)

    def test_watermesh_combines_bodies_and_consumes_exact_payload(self):
        triangle = (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 0.0, 1.0),
        )
        data = make_watermesh(
            "<",
            (
                (triangle, ((0, 1, 2),)),
                (triangle, ((0, 2, 1),)),
                ((), ()),
            ),
        )
        subset = parse_watermesh(data, "pc").subsets[0]
        self.assertEqual(len(subset.positions), 6)
        self.assertEqual(subset.faces, ((0, 1, 2), (3, 5, 4)))
        with self.assertRaisesRegex(CorruptDataError, "trailing byte"):
            parse_watermesh(data + b"\0", "pc")

    def test_composite_shared_indices_and_part_splitting(self):
        mesh = parse_meshdata(
            make_composite_meshdata(),
            "pc",
            position_format="FLOAT",
        )
        body, door = mesh.subsets
        self.assertEqual(body.part_indices, (0, 0, 0, 1, 1, 1))
        self.assertEqual(body.part_index_offset, 28)
        self.assertEqual(body.faces, ((0, 1, 2), (3, 4, 5)))
        self.assertEqual(door.positions[0], (4.0, 0.0, 0.0))
        self.assertEqual(door.faces, ((0, 1, 2),))
        self.assertEqual(door.part_indices, (2, 2, 2))

        parts = split_mesh_subset_by_parts(body)
        self.assertEqual(tuple(index for index, _ in parts), (0, 1))
        for index, subset in parts:
            self.assertEqual(subset.faces, ((0, 1, 2),))
            self.assertEqual(len(subset.positions), 3)
            self.assertEqual(subset.part_indices, (index, index, index))
            self.assertEqual(len(subset.uvs), 3)

    def test_composite_lod_part_names_preserve_source_order(self):
        data = (
            b"header\0lod1|LowPart\0"
            b"lod0|Fuselage\0noise\0lod0|LeftDoor\0"
        )
        self.assertEqual(
            parse_composite_lod_part_names(data),
            ("Fuselage", "LeftDoor"),
        )

    def test_composite_lod_part_payload_is_little_endian(self):
        payload = (
            (-1.0, -2.0, -3.0, 4.0, 5.0, 6.0)
            + (1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 1.0, 0.0)
            + (7.0, 8.0, 9.0)
        )
        data = b"header\0lod0|DoorLeft\0" + struct.pack(
            "<18f",
            *payload,
        )
        parts = parse_composite_lod_parts(data, platform="pc")
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].name, "DoorLeft")
        self.assertEqual(parts[0].bounds, payload[:6])
        self.assertEqual(parts[0].transform, payload[6:])

    def test_pc_composite_part_list_is_read_without_name_prefixes(self):
        identity = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)

        def part(name, size, matrix=identity):
            return (
                struct.pack("<I", 0x1234ABCD)
                + name
                + b"\0"
                + struct.pack("<18f", 0.0, 0.0, 0.0, size, size, size, *matrix)
            )

        first = (
            part(b"export|Dam", 1.0)
            + part(b"DamDestroyed", 2.0)
            + part(b"x|lod1|ruin", 3.0)
        )
        second = part(b"lod0|Other", 4.0)
        data = (
            b"Objects/Shaders/Base\0"
            + struct.pack("<I", 3)
            + first
            + b"\xff" * 24
            + struct.pack("<I", 1)
            + second
        )
        parts = parse_composite_lod_parts(data, platform="pc")
        self.assertEqual(
            [(item.name, item.bounds[3]) for item in parts],
            [("Dam", 1.0), ("DamDestroyed", 2.0), ("ruin", 3.0)],
        )
        # The layout is known on PC only.
        self.assertEqual(
            [
                item.name
                for item in parse_composite_lod_parts(data, platform="xbox360")
            ],
            ["Other"],
        )
        # A list with a broken record is not accepted in part.
        broken = struct.pack("<I", 2) + part(b"A", 1.0) + part(
            b"B", 1.0, (0.0,) * 12
        )
        self.assertEqual(parse_composite_lod_parts(broken, platform="pc"), ())

    def test_composite_lod_part_payload_is_big_endian(self):
        payload = (
            (-6.0, -5.0, -4.0, 3.0, 2.0, 1.0)
            + (0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
            + (-9.0, -8.0, -7.0)
        )
        data = b"header\0lod0|RotorTail\0" + struct.pack(
            ">18f",
            *payload,
        )
        parts = parse_composite_lod_parts(
            data,
            platform="xbox360",
        )
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].name, "RotorTail")
        self.assertEqual(parts[0].bounds, payload[:6])
        self.assertEqual(parts[0].transform, payload[6:])

    def test_one_influence_vertices_use_their_palette_indices(self):
        metadata = bytearray(struct.pack("<IHB", 1, 0, 1))
        metadata.extend(b"rigid\0")
        metadata.extend(
            struct.pack(
                "<IIIIBBBBH",
                1,
                3,
                0,
                0,
                16,
                3,
                1,
                2,
                2,
            )
        )
        metadata.extend(struct.pack("<2H", 4, 9))
        vertices = bytearray()
        for index, position in enumerate(
            ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        ):
            vertex = bytearray(16)
            struct.pack_into("<eee", vertex, 0, *position)
            vertex[8] = index % 2
            vertex[12] = 255
            vertices.extend(vertex)
        indices = struct.pack("<3H", 0, 1, 2)
        metadata.extend(struct.pack("<III", len(vertices), len(indices), 0))
        subset = parse_meshdata(
            bytes(metadata + vertices + indices), "pc"
        ).subsets[0]
        self.assertEqual(
            subset.influences,
            (((4, 1.0),), ((9, 1.0),), ((4, 1.0),)),
        )

    def test_full_float_vertices_shift_skin_fields_after_positions(self):
        metadata = bytearray(struct.pack(">IHB", 1, 0, 1))
        metadata.extend(b"rigid\0")
        metadata.extend(
            struct.pack(
                ">IIIIBBBBH",
                1,
                3,
                0,
                0,
                20,
                3,
                1,
                3,
                3,
            )
        )
        metadata.extend(struct.pack(">3H", 42, 9, 89))
        vertices = bytearray()
        for index, position in enumerate(
            ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        ):
            vertex = bytearray(20)
            struct.pack_into(">fff", vertex, 0, *position)
            vertex[12:16] = bytes((index,)) * 4
            vertex[16] = 255
            vertices.extend(vertex)
        indices = struct.pack(">3H", 0, 1, 2)
        metadata.extend(struct.pack(">III", len(vertices), len(indices), 0))
        subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "xbox360",
            position_format="FLOAT",
        ).subsets[0]
        self.assertEqual(
            subset.influences,
            (((42, 1.0),), ((9, 1.0),), ((89, 1.0),)),
        )

    def test_eight_influences_use_two_index_then_two_weight_blocks(self):
        stride = 64
        metadata = bytearray(struct.pack("<IHB", 1, 0, 1))
        metadata.extend(b"mask\0")
        metadata.extend(
            struct.pack("<IIIIBBBBH", 1, 3, 0, 0, stride, 3, 8, 6, 6)
        )
        metadata.extend(struct.pack("<6H", 10, 11, 12, 13, 14, 15))
        vertices = bytearray()
        for position, uv in (
            ((0.0, 0.0, 0.0), (0.0, 0.0)),
            ((1.0, 0.0, 0.0), (1.0, 0.0)),
            ((0.0, 1.0, 0.0), (0.0, 1.0)),
        ):
            vertex = bytearray(stride)
            struct.pack_into("<eee", vertex, 0, *position)
            vertex[8:16] = bytes((1, 0, 0, 0, 5, 0, 0, 0))
            vertex[16:24] = bytes((192, 0, 0, 0, 64, 0, 0, 0))
            struct.pack_into("<4e", vertex, 24, 0.0, 0.0, 1.0, 1.0)
            struct.pack_into("<ee", vertex, 32, *uv)
            vertices.extend(vertex)
        indices = struct.pack("<3H", 0, 1, 2)
        metadata.extend(struct.pack("<III", len(vertices), len(indices), 0))
        subset = parse_meshdata(
            bytes(metadata + vertices + indices), "pc"
        ).subsets[0]
        self.assertEqual(
            subset.influences, (((11, 0.75), (15, 0.25)),) * 3
        )
        # Neither the weights at 16-23 nor the normal at 24 may become UVs.
        self.assertEqual(subset.uv_offsets[0], 32)
        self.assertEqual(subset.uvs, ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)))

    def test_remove_mesh_parts_compacts_and_keeps_subset_order(self):
        def subset(name, parts):
            count = len(parts) * 3
            return MeshSubset(
                name=name,
                positions=tuple((float(i), 0.0, 0.0) for i in range(count)),
                faces=tuple(
                    (i * 3, i * 3 + 1, i * 3 + 2) for i in range(len(parts))
                ),
                uvs=tuple((float(i), 0.0) for i in range(count)),
                influences=tuple(() for _ in range(count)),
                vertex_stride=48,
                part_indices=tuple(p for p in parts for _ in range(3)),
            )

        asset = MeshAsset(
            mesh_type=2,
            endian="<",
            subsets=(subset("Wall", (0, 1, 2)), subset("Debris", (1,))),
        )
        result = remove_mesh_parts(asset, (1,))
        self.assertEqual(
            [item.name for item in result.subsets], ["Wall", "Debris"]
        )
        wall, debris = result.subsets
        self.assertEqual(wall.faces, ((0, 1, 2), (3, 4, 5)))
        self.assertEqual(wall.part_indices, (0, 0, 0, 2, 2, 2))
        self.assertEqual(
            [value[0] for value in wall.uvs], [0.0, 1.0, 2.0, 6.0, 7.0, 8.0]
        )
        self.assertEqual((debris.faces, debris.positions), ((), ()))
        self.assertEqual(remove_mesh_parts(asset, ()), asset)

    def test_composite_palette_does_not_select_skinned_layout(self):
        for stride in (48, 64):
            with self.subTest(stride=stride):
                metadata = bytearray(struct.pack("<IHB", 2, 0, 1))
                metadata.extend(b"composite\0")
                metadata.extend(
                    struct.pack(
                        "<IIIIBBBBH",
                        1,
                        3,
                        0,
                        0,
                        stride,
                        3,
                        1,
                        2,
                        2,
                    )
                )
                metadata.extend(struct.pack("<2H", 4, 9))
                vertices = bytearray()
                values = (
                    ((0.0, 0.0, 0.0), (0.0, 0.0), (0.1, 0.2)),
                    ((1.0, 0.0, 0.0), (1.0, 0.0), (0.9, 0.2)),
                    ((0.0, 1.0, 0.0), (0.0, 1.0), (0.1, 0.8)),
                )
                for position, primary_uv, secondary_uv in values:
                    vertex = bytearray(stride)
                    struct.pack_into("<eee", vertex, 0, *position)
                    vertex[8] = 57
                    primary_offset = 28 if stride == 48 else 24
                    secondary_offset = 36 if stride == 48 else 28
                    struct.pack_into(
                        "<ee", vertex, primary_offset, *primary_uv
                    )
                    struct.pack_into(
                        "<ee", vertex, secondary_offset, *secondary_uv
                    )
                    vertices.extend(vertex)
                indices = struct.pack("<3H", 0, 1, 2)
                metadata.extend(
                    struct.pack("<III", len(vertices), len(indices), 0)
                )
                raw = bytes(metadata + vertices + indices)
                subset = parse_meshdata(raw, "pc").subsets[0]
                self.assertEqual(
                    subset.uv_offsets,
                    (28, 36, 32, 24) if stride == 48 else (24, 28),
                )
                self.assertEqual(
                    subset.influences,
                    (((4, 1.0),), ((4, 1.0),), ((4, 1.0),)),
                )

    def test_pc_composite_stride_48_uses_declared_uv_channels(self):
        metadata = bytearray(struct.pack("<IHB", 2, 0, 1))
        metadata.extend(b"composite\0")
        metadata.extend(
            struct.pack(
                "<IIIIBBBBH",
                2,
                6,
                0,
                0,
                48,
                3,
                0,
                2,
                2,
            )
        )
        metadata.extend(struct.pack("<2H", 31, 32))
        positions = (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (2.0, 0.0, 0.0),
            (3.0, 0.0, 0.0),
            (2.0, 1.0, 0.0),
        )
        vertices = bytearray()
        for index, position in enumerate(positions):
            vertex = bytearray(48)
            struct.pack_into("<eee", vertex, 0, *position)
            struct.pack_into(
                "<ee",
                vertex,
                24,
                index / 10.0,
                index / 20.0,
            )
            struct.pack_into(
                "<ee",
                vertex,
                28,
                index / 6.0,
                1.0 - index / 6.0,
            )
            struct.pack_into(
                "<ee",
                vertex,
                32,
                0.25 + index / 20.0,
                0.5,
            )
            part_index = 31 if index < 3 else 32
            vertex[36:40] = bytes((part_index,)) * 4
            struct.pack_into(
                "<ee",
                vertex,
                40,
                0.75,
                index / 10.0,
            )
            vertices.extend(vertex)
        indices = struct.pack("<6H", *range(6))
        metadata.extend(
            struct.pack("<III", len(vertices), len(indices), 0)
        )

        subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "pc",
            position_format="HALF",
        ).subsets[0]

        self.assertEqual(subset.part_index_offset, 36)
        self.assertEqual(subset.part_indices, (31, 31, 31, 32, 32, 32))
        self.assertEqual(subset.uv_offsets, (24, 28, 32, 40))
        self.assertAlmostEqual(subset.uvs[5][0], 0.5, places=3)
        self.assertAlmostEqual(
            subset.secondary_uvs[1][0],
            1.0 / 6.0,
            places=3,
        )
        self.assertAlmostEqual(
            subset.additional_uvs[0][4][0],
            0.45,
            places=3,
        )
        self.assertAlmostEqual(
            subset.additional_uvs[1][5][1],
            0.5,
            places=3,
        )
        split = dict(split_mesh_subset_by_parts(subset))
        self.assertEqual(split[31].uv_offsets, (24, 28, 32, 40))
        self.assertEqual(len(split[31].additional_uvs), 2)

    def test_pc_composite_stride_48_offset_32_layout_propagates(self):
        metadata = bytearray(struct.pack("<IHB", 2, 0, 2))
        definitions = (
            ("multi_part", 0, 0, (31, 32)),
            ("single_part", 3, 3 * 48, (12,)),
        )
        for name, index_offset, vertex_offset, palette in definitions:
            metadata.extend(name.encode("ascii") + b"\0")
            metadata.extend(
                struct.pack(
                    "<IIIIBBBBH",
                    1,
                    3,
                    index_offset,
                    vertex_offset,
                    48,
                    3,
                    0,
                    len(palette),
                    len(palette),
                )
            )
            metadata.extend(
                struct.pack(f"<{len(palette)}H", *palette)
            )

        vertices = bytearray()
        positions = (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
        )
        for subset_index, (_name, _indices, _vertices, palette) in enumerate(
            definitions
        ):
            for index, position in enumerate(positions):
                vertex = bytearray(48)
                struct.pack_into("<eee", vertex, 0, *position)
                struct.pack_into(
                    "<ee",
                    vertex,
                    24,
                    (
                        index * 75.0
                        if subset_index == 0
                        else index / 2.0
                    ),
                    subset_index / 2.0,
                )
                struct.pack_into(
                    "<ee",
                    vertex,
                    28,
                    index / 3.0,
                    1.0 - index / 3.0,
                )
                part_index = (
                    palette[index % len(palette)]
                    if len(palette) > 1
                    else palette[0]
                )
                vertex[32:36] = bytes((part_index,)) * 4
                struct.pack_into(
                    "<ee",
                    vertex,
                    36,
                    0.25 + index / 4.0,
                    0.5,
                )
                struct.pack_into(
                    "<ee",
                    vertex,
                    40,
                    0.75,
                    index / 4.0,
                )
                vertices.extend(vertex)
        indices = struct.pack("<6H", 0, 1, 2, 0, 1, 2)
        metadata.extend(
            struct.pack("<III", len(vertices), len(indices), 0)
        )

        multi_part, single_part = parse_meshdata(
            bytes(metadata + vertices + indices),
            "pc",
            position_format="HALF",
        ).subsets

        self.assertEqual(multi_part.part_index_offset, 32)
        self.assertEqual(multi_part.part_indices, (31, 32, 31))
        self.assertEqual(multi_part.uv_offsets, (24, 28, 36, 40))
        self.assertEqual(multi_part.uvs[2][0], 150.0)
        self.assertEqual(single_part.part_index_offset, None)
        self.assertEqual(single_part.part_indices, (12, 12, 12))
        self.assertEqual(single_part.uv_offsets, (24, 28, 36, 40))
        self.assertAlmostEqual(single_part.uvs[2][0], 1.0, places=3)
        self.assertAlmostEqual(
            single_part.additional_uvs[1][2][1],
            0.5,
            places=3,
        )

    def test_pc_composite_stride_64_ranks_uvs_by_topology(self):
        metadata = bytearray(struct.pack("<IHB", 2, 0, 2))
        definitions = (
            ("multi_part", 2, 6, 0, 0, (2, 3)),
            ("single_part", 1, 3, 6, 6 * 64, (7,)),
        )
        for (
            name,
            primitive_count,
            vertex_count,
            index_offset,
            vertex_offset,
            palette,
        ) in definitions:
            metadata.extend(name.encode("ascii") + b"\0")
            metadata.extend(
                struct.pack(
                    "<IIIIBBBBH",
                    primitive_count,
                    vertex_count,
                    index_offset,
                    vertex_offset,
                    64,
                    3,
                    0,
                    len(palette),
                    len(palette),
                )
            )
            metadata.extend(
                struct.pack(f"<{len(palette)}H", *palette)
            )

        positions = (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (2.0, 0.0, 0.0),
            (3.0, 0.0, 0.0),
            (2.0, 1.0, 0.0),
        )
        primary_uvs = (
            (0.0, 0.0),
            (1.0, 0.0),
            (0.0, 1.0),
            (0.0, 0.0),
            (1.0, 0.0),
            (0.0, 1.0),
        )
        secondary_uvs = (
            (0.1, 0.2),
            (0.9, 0.2),
            (0.1, 0.8),
            (0.1, 0.2),
            (0.9, 0.2),
            (0.1, 0.8),
        )
        vertices = bytearray()
        for subset_index, definition in enumerate(definitions):
            palette = definition[-1]
            subset_positions = positions if subset_index == 0 else positions[:3]
            for index, position in enumerate(subset_positions):
                vertex = bytearray(64)
                struct.pack_into("<eee", vertex, 0, *position)
                struct.pack_into("<ee", vertex, 24, index / 3.0, 0.0)
                struct.pack_into("<ee", vertex, 28, index / 4.0, 0.0)
                struct.pack_into("<ee", vertex, 32, index / 5.0, 0.0)
                struct.pack_into(
                    "<ee",
                    vertex,
                    36,
                    *primary_uvs[index],
                )
                struct.pack_into(
                    "<ee",
                    vertex,
                    40,
                    *secondary_uvs[index],
                )
                part_index = (
                    palette[0 if index < 3 else 1]
                    if len(palette) > 1
                    else palette[0]
                )
                vertex[48:52] = bytes((part_index,)) * 4
                vertices.extend(vertex)

        indices = struct.pack(
            "<9H",
            0,
            1,
            2,
            3,
            4,
            5,
            0,
            1,
            2,
        )
        metadata.extend(
            struct.pack("<III", len(vertices), len(indices), 0)
        )
        mesh = parse_meshdata(
            bytes(metadata + vertices + indices),
            "pc",
            position_format="HALF",
        )
        multi_part, single_part = mesh.subsets

        self.assertEqual(multi_part.part_index_offset, 48)
        self.assertEqual(multi_part.uv_offsets, (36, 40))
        self.assertEqual(single_part.part_index_offset, None)
        self.assertEqual(single_part.uv_offsets, (36, 40))
        self.assertAlmostEqual(multi_part.uvs[2][1], 1.0, places=3)
        self.assertAlmostEqual(
            single_part.secondary_uvs[1][0],
            0.9,
            places=3,
        )
        split = dict(split_mesh_subset_by_parts(multi_part))
        self.assertEqual(split[2].uv_offsets, (36, 40))

    def test_stride_48_uses_declared_uv_channels(self):
        metadata = bytearray(struct.pack("<IHB", 0, 0, 1))
        metadata.extend(b"surface\0")
        metadata.extend(
            struct.pack(
                "<IIIIBBBBH",
                1,
                3,
                0,
                0,
                48,
                3,
                0,
                0,
                0,
            )
        )
        metadata.extend(b"\0" * 4)
        vertices = bytearray()
        values = (
            ((0.0, 0.0, 0.0), (0.2, 0.3), (0.0, 0.0), (0.1, 0.2)),
            ((1.0, 0.0, 0.0), (0.8, 0.3), (1.0, 0.0), (0.9, 0.2)),
            ((0.0, 1.0, 0.0), (0.2, 0.9), (0.0, 1.0), (0.1, 0.8)),
        )
        for index, (
            position,
            packed_vector,
            primary_uv,
            secondary_uv,
        ) in enumerate(values):
            vertex = bytearray(48)
            struct.pack_into("<eee", vertex, 0, *position)
            struct.pack_into("<ee", vertex, 8, *packed_vector)
            struct.pack_into("<ee", vertex, 24, 0.25, index / 10.0)
            struct.pack_into("<ee", vertex, 28, *primary_uv)
            struct.pack_into("<ee", vertex, 32, 0.75, index / 20.0)
            struct.pack_into("<ee", vertex, 36, *secondary_uv)
            struct.pack_into("<ee", vertex, 40, index / 4.0, 0.5)
            struct.pack_into("<ee", vertex, 44, index / 5.0, 0.75)
            vertices.extend(vertex)
        indices = struct.pack("<3H", 0, 1, 2)
        metadata.extend(
            struct.pack("<III", len(vertices), len(indices), 0)
        )
        parsed = parse_meshdata(
            bytes(metadata + vertices + indices),
            "pc",
        )
        subset = parsed.subsets[0]
        self.assertEqual(subset.uv_offsets, (28, 36, 32, 24))
        self.assertEqual(subset.uvs[1], (1.0, 0.0))
        self.assertAlmostEqual(subset.secondary_uvs[2][1], 0.8, places=3)
        self.assertAlmostEqual(
            subset.additional_uvs[0][2][1], 0.1, places=3
        )
        self.assertAlmostEqual(
            subset.additional_uvs[1][1][1], 0.1, places=3
        )
        vehicle_subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "pc",
            retain_pc_vehicle_uv_candidates=True,
        ).subsets[0]
        self.assertEqual(
            vehicle_subset.uv_offsets,
            (28, 36, 32, 24, 40),
        )
        self.assertEqual(
            vehicle_subset.uv_source,
            "pc_vehicle_shader_route_candidates",
        )
        shader_subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "pc",
            shader_layouts=[make_layout(48, uvs=(32, 36, 40, 44))],
        ).subsets[0]
        self.assertEqual(
            shader_subset.uv_offsets,
            (28, 36, 32, 24, 40, 44),
        )
        self.assertEqual(
            shader_subset.uv_source,
            "verified_pc_stride_48_declaration"
            "+shader_layout_candidates",
        )
        self.assertAlmostEqual(
            shader_subset.additional_uvs[-1][2][0],
            0.4,
            places=3,
        )

    def test_big_endian_mesh_retains_shader_declared_uv_channels(self):
        metadata = bytearray(struct.pack(">IHB", 0, 0, 1))
        metadata.extend(b"carrier\0")
        metadata.extend(
            struct.pack(
                ">IIIIBBBBH",
                1,
                3,
                0,
                0,
                36,
                3,
                0,
                0,
                0,
            )
        )
        metadata.extend(b"\0" * 4)
        vertices = bytearray()
        values = (
            ((0.0, 0.0, 0.0), (0.0, 0.0), (0.1, 0.2), (0.2, 0.3)),
            ((1.0, 0.0, 0.0), (1.0, 0.0), (0.8, 0.2), (0.7, 0.3)),
            ((0.0, 1.0, 0.0), (0.0, 1.0), (0.1, 0.9), (0.2, 0.8)),
        )
        for position, primary_uv, palette_uv, ao_uv in values:
            vertex = bytearray(36)
            struct.pack_into(">fff", vertex, 0, *position)
            struct.pack_into(">ee", vertex, 24, *primary_uv)
            struct.pack_into(">ee", vertex, 28, *palette_uv)
            struct.pack_into(">ee", vertex, 32, *ao_uv)
            vertices.extend(vertex)
        indices = struct.pack(">3H", 0, 1, 2)
        metadata.extend(
            struct.pack(">III", len(vertices), len(indices), 0)
        )
        subset = parse_meshdata(
            bytes(metadata + vertices + indices),
            "xbox360",
            shader_layouts=[make_layout(36, uvs=(24, 28, 32))],
        ).subsets[0]
        self.assertEqual(subset.uv_offsets, (24, 28, 32))
        self.assertEqual(
            subset.uv_source,
            "stride_heuristic+shader_layout_candidates",
        )
        self.assertAlmostEqual(
            subset.additional_uvs[0][2][1],
            0.8,
            places=3,
        )

    @staticmethod
    def _packed_vector(x, y, z):
        """Signed 11, 11, and 10 bits, lowest bits first."""
        return (
            round(x * 1023) & 0x7FF
            | (round(y * 1023) & 0x7FF) << 11
            | (round(z * 511) & 0x3FF) << 22
        )

    def test_decodes_packed_normals_of_big_endian_meshes(self):
        normal, tangent = (0.0, -0.6, 0.8), (-1.0, 0.0, 0.0)
        mesh = bytearray(struct.pack(">IHB", 0, 0, 1) + b"grid\0")
        mesh.extend(struct.pack(">IIIIBBBBH", 8, 9, 0, 0, 24, 3, 0, 0, 0))
        mesh.extend(b"\0" * 4)
        vertices = b"".join(
            struct.pack(
                ">3f2I2e",
                x,
                y * 0.8,
                y * 0.6,
                self._packed_vector(*normal),
                self._packed_vector(*tangent),
                x / 2,
                y / 2,
            )
            for y in range(3)
            for x in range(3)
        )
        indices = [
            corner
            for y in range(2)
            for x in range(2)
            for a in (y * 3 + x,)
            for corner in (a, a + 1, a + 3, a + 1, a + 4, a + 3)
        ]
        mesh.extend(struct.pack(">III", len(vertices), 2 * len(indices), 0))
        mesh.extend(vertices + struct.pack(f">{len(indices)}H", *indices))
        subset = parse_meshdata(bytes(mesh), "xbox360").subsets[0]
        self.assertEqual(subset.normal_offset, 12)
        for found in subset.normals:
            for value, expected in zip(found, normal):
                self.assertAlmostEqual(value, expected, places=2)

    @staticmethod
    def _subset(stride, uv_fields, **options):
        """A subset whose vertices only hold the UVs of these fields."""
        count = 4
        raw = bytearray(b"\xff" * stride * count)
        for offset, scale in uv_fields.items():
            for index, (u, v) in enumerate(((0, 0), (0, 1), (1, 1), (1, 0))):
                struct.pack_into(
                    ">2e", raw, index * stride + offset, u * scale, v * scale
                )
        return MeshSubset(
            name="subset",
            positions=((0.0, 0.0, 0.0),) * count,
            faces=((0, 1, 2),),
            uvs=(),
            influences=(),
            vertex_stride=stride,
            vertex_data=bytes(raw),
            **options,
        )

    def test_chooses_the_vertex_layout_by_its_fields(self):
        # Levels of detail of one character: the same size, moved fields.
        near = make_layout(36, uvs=(24,), normal=16, part_index=8)
        far = make_layout(36, uvs=(32,), normal=24, part_index=12)
        other_size = make_layout(40, uvs=(24,), normal=16, part_index=8)
        layouts = near, far, other_size, near
        for expected, options in (
            ([near], {"normal_offset": 16}),
            ([far], {"normal_offset": 24}),
            ([far], {"part_index_offset": 12}),
            # Only one of the two names a field that holds UVs.
            ([far], {}),
        ):
            with self.subTest(options=options):
                subset = self._subset(36, {32: 1.0}, **options)
                self.assertEqual(
                    fitting_layouts(subset, layouts, ">"), expected
                )
        self.assertEqual(
            fitting_layouts(self._subset(44, {}), layouts, ">"), []
        )

    def test_keeps_declared_uvs_that_repeat_more_than_64_times(self):
        subset = with_declared_uvs(
            self._subset(20, {12: 1.0, 16: 230.0}),
            [make_layout(20, uvs=(12, 16))],
            ">",
        )
        self.assertEqual(subset.uv_offsets, (12, 16))
        self.assertEqual(subset.secondary_uvs[2], (230.0, 230.0))

    def test_pc_skinned_stride_64_uses_declared_uv_channels(self):
        metadata = bytearray(struct.pack("<IHB", 1, 0, 1))
        metadata.extend(b"character\0")
        metadata.extend(
            struct.pack(
                "<IIIIBBBBH",
                1,
                3,
                0,
                0,
                64,
                3,
                4,
                1,
                1,
            )
        )
        metadata.extend(struct.pack("<H", 7))
        vertices = bytearray()
        channels = (
            (
                (0.1, 0.2),
                (0.3, 0.4),
                (0.5, 0.6),
                (0.7, 0.8),
            ),
            (
                (0.9, 0.2),
                (0.4, 0.5),
                (0.6, 0.7),
                (0.7, 0.8),
            ),
            (
                (0.1, 0.9),
                (0.5, 0.6),
                (0.7, 0.8),
                (0.7, 0.8),
            ),
        )
        positions = (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
        )
        for position, vertex_channels in zip(positions, channels):
            vertex = bytearray(64)
            struct.pack_into("<eee", vertex, 0, *position)
            vertex[12] = 255
            struct.pack_into("<ee", vertex, 16, *vertex_channels[1])
            struct.pack_into("<eeee", vertex, 24, 0.8, -0.5, 0.3, 1.0)
            struct.pack_into(
                "<eeee",
                vertex,
                40,
                *vertex_channels[0],
                *vertex_channels[2],
            )
            struct.pack_into("<ee", vertex, 48, *vertex_channels[3])
            vertices.extend(vertex)
        indices = struct.pack("<3H", 0, 1, 2)
        metadata.extend(
            struct.pack("<III", len(vertices), len(indices), 0)
        )
        raw = bytes(metadata + vertices + indices)
        subset = parse_meshdata(raw, "pc").subsets[0]
        # Byte 16 is not a UV in any declared layout, even if it looks like one.
        self.assertEqual(subset.uv_offsets, (40, 44, 48))
        self.assertAlmostEqual(subset.uvs[1][0], 0.9, places=3)
        self.assertAlmostEqual(
            subset.secondary_uvs[0][0], 0.5, places=3
        )
        self.assertEqual(len(subset.additional_uvs), 1)
        self.assertAlmostEqual(
            subset.additional_uvs[0][2][1], 0.8, places=3
        )

    def test_pc_skinned_stride_48_uses_declared_uv_channels(self):
        metadata = bytearray(struct.pack("<IHB", 1, 0, 1))
        metadata.extend(b"bird\0")
        metadata.extend(
            struct.pack(
                "<IIIIBBBBH",
                1,
                3,
                0,
                0,
                48,
                3,
                4,
                1,
                1,
            )
        )
        metadata.extend(struct.pack("<H", 7))
        primary_uvs = ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))
        secondary_uvs = ((0.2, 0.3), (0.8, 0.3), (0.2, 0.9))
        positions = (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
        )
        vertices = bytearray()
        for position, primary_uv, secondary_uv in zip(
            positions,
            primary_uvs,
            secondary_uvs,
        ):
            vertex = bytearray(48)
            struct.pack_into("<eee", vertex, 0, *position)
            vertex[12] = 255
            struct.pack_into(
                "<eeee",
                vertex,
                24,
                -1.0,
                0.5,
                0.25,
                1.0,
            )
            struct.pack_into(
                "<eeee",
                vertex,
                32,
                0.75,
                -0.5,
                0.1,
                1.0,
            )
            struct.pack_into(
                "<eeee",
                vertex,
                40,
                *primary_uv,
                *secondary_uv,
            )
            vertices.extend(vertex)
        indices = struct.pack("<3H", 0, 1, 2)
        metadata.extend(
            struct.pack("<III", len(vertices), len(indices), 0)
        )

        raw = bytes(metadata + vertices + indices)
        subset = parse_meshdata(raw, "pc").subsets[0]

        self.assertEqual(subset.uv_offsets, (40, 44))
        self.assertEqual(subset.uvs, primary_uvs)
        for actual, expected in zip(
            subset.secondary_uvs,
            secondary_uvs,
        ):
            self.assertAlmostEqual(actual[0], expected[0], places=3)
            self.assertAlmostEqual(actual[1], expected[1], places=3)
        self.assertEqual(subset.additional_uvs, ())
        vehicle_subset = parse_meshdata(
            raw,
            "pc",
            retain_pc_vehicle_uv_candidates=True,
        ).subsets[0]
        self.assertEqual(
            vehicle_subset.uv_offsets,
            (40, 44, 32, 36),
        )
        self.assertEqual(
            vehicle_subset.uv_source,
            "pc_vehicle_shader_route_candidates",
        )

    def test_selects_one_position_format_for_related_subsets(self):
        half_data = bytearray()
        for position in (
            (-10.0, 5.94, 2.4),
            (0.0, 6.01, 2.85),
            (-5.0, 5.98, 2.6),
            (-10.0, -2.0, 0.0),
            (0.0, 6.0, 2.8),
            (-3.0, 1.0, 1.0),
        ):
            half_data.extend(struct.pack("<eee", *position) + b"\0" * 42)
        self.assertEqual(
            _position_format(
                bytes(half_data),
                [(0, 3, 48), (144, 3, 48)],
                "<",
                "AUTO",
            ),
            "HALF",
        )

        float_data = bytearray()
        for position in (
            (-35.0, -0.05, -6.8),
            (35.0, 1.65, 6.8),
            (0.0, 0.0, 0.0),
            (-35.0, -20.0, -7.4),
            (35.0, 0.8, 7.3),
            (0.0, -10.0, 0.0),
        ):
            float_data.extend(struct.pack("<fff", *position) + b"\0" * 52)
        self.assertEqual(
            _position_format(
                bytes(float_data),
                [(0, 3, 64), (192, 3, 64)],
                "<",
                "AUTO",
            ),
            "FLOAT",
        )


class GrannyTests(unittest.TestCase):
    def test_parses_pc_skeleton_hierarchy_and_transforms(self):
        skeleton = parse_granny_model(make_granny_model(), "pc")
        self.assertEqual([bone.name for bone in skeleton.bones], ["root", "child"])
        self.assertEqual(skeleton.bones[0].parent_index, -1)
        self.assertEqual(skeleton.bones[1].parent_index, 0)
        self.assertEqual(skeleton.bones[1].translation, (1.0, 0.0, 0.0))

    def test_parses_xbox360_skeleton_hierarchy_and_transforms(self):
        skeleton = parse_granny_model(
            make_granny_model(endian=">"),
            "xbox360",
        )

        self.assertEqual([bone.name for bone in skeleton.bones], ["root", "child"])
        self.assertEqual(skeleton.bones[0].parent_index, -1)
        self.assertEqual(skeleton.bones[1].parent_index, 0)
        self.assertEqual(skeleton.bones[1].translation, (1.0, 0.0, 0.0))

    def test_parses_constant_animation_curves(self):
        animation = parse_granny_animation(
            make_granny_animation(), "pc", "Synthetic"
        )
        self.assertEqual(animation.name, "Synthetic")
        self.assertAlmostEqual(animation.duration, 1.0)
        self.assertEqual(len(animation.tracks), 1)
        track = animation.tracks[0]
        self.assertEqual(track.name, "root")
        self.assertEqual(track.rotation_at(0.5), (0.0, 0.0, 0.0, 1.0))
        self.assertEqual(
            track.translation.evaluate(0.5), (1.0, 2.0, 3.0)
        )

    def test_parses_xbox360_constant_animation_curves(self):
        animation = parse_granny_animation(
            make_granny_animation(
                endian=">",
                wrapper_records=(
                    (1, 1, -1.0, 2.0),
                    (2, 2, -0.5, 0.0, 0.5, 1.0),
                    (
                        3,
                        6,
                        -6.0,
                        -5.0,
                        -4.0,
                        -3.0,
                        -2.0,
                        -1.0,
                        1.0,
                        2.0,
                        3.0,
                        4.0,
                        5.0,
                        6.0,
                    ),
                ),
            ),
            "xbox360",
            "SyntheticXbox",
        )

        self.assertEqual(animation.name, "SyntheticXbox")
        self.assertAlmostEqual(animation.duration, 1.0)
        self.assertEqual(len(animation.tracks), 1)
        track = animation.tracks[0]
        self.assertEqual(track.name, "root")
        self.assertEqual(track.rotation_at(0.5), (0.0, 0.0, 0.0, 1.0))
        self.assertEqual(
            track.translation.evaluate(0.5),
            (1.0, 2.0, 3.0),
        )
        self.assertEqual(len(animation.wrapper_records), 3)
        self.assertEqual(animation.wrapper_records[0].bone_index, 1)
        self.assertEqual(animation.wrapper_records[0].component_count, 1)
        self.assertEqual(animation.wrapper_records[0].ranges, ((-1.0, 2.0),))
        self.assertEqual(animation.wrapper_records[1].component_count, 2)
        self.assertEqual(
            animation.wrapper_records[1].ranges,
            ((-0.5, 0.5), (0.0, 1.0)),
        )
        self.assertEqual(animation.wrapper_records[2].component_count, 6)
        self.assertEqual(
            animation.wrapper_records[2].ranges,
            (
                (-6.0, 1.0),
                (-5.0, 2.0),
                (-4.0, 3.0),
                (-3.0, 4.0),
                (-2.0, 5.0),
                (-1.0, 6.0),
            ),
        )

    def test_parses_xbox360_sampled_float_animation_curves(self):
        animation = parse_granny_animation(
            make_sampled_granny_animation(),
            "xbox360",
            "SampledXbox",
        )

        track = animation.tracks[0]
        self.assertEqual(track.rotation.codec, "DaKeyframes32f")
        self.assertEqual(track.rotation.degree, 1)
        self.assertEqual(track.rotation.knots, (0.0, 1.0))
        rotation = track.rotation_at(0.5)
        self.assertEqual(rotation[:2], (0.0, 0.0))
        self.assertAlmostEqual(rotation[2], 2**-0.5)
        self.assertAlmostEqual(rotation[3], 2**-0.5)
        self.assertEqual(
            track.translation.evaluate(0.5),
            (1.0, 2.0, 3.0),
        )
        self.assertEqual(
            track.scale_shear.evaluate(0.5),
            (
                1.5,
                0.0,
                0.0,
                0.0,
                1.5,
                0.0,
                0.0,
                0.0,
                1.5,
            ),
        )

    def test_delta_animation_stores_additive_bones_before_records(self):
        records = ((0, 2, -1.0, 0.0, 1.0, 0.5),)
        for platform, endian in (("pc", "<"), ("xbox360", ">")):
            for bones in ((), (0,), (3, 1, 2)):
                for wrapper_records in ((), records):
                    with self.subTest(
                        platform=platform,
                        bones=bones,
                        records=len(wrapper_records),
                    ):
                        animation = parse_granny_animation(
                            make_granny_animation(
                                bones,
                                endian=endian,
                                wrapper_records=wrapper_records,
                            ),
                            platform,
                            "Additive",
                            "DeltaAnimation",
                        )
                        self.assertEqual(
                            animation.additive_bone_indices, bones
                        )
                        self.assertEqual(
                            [
                                (record.bone_index, record.ranges)
                                for record in animation.wrapper_records
                            ],
                            [(0, ((-1.0, 1.0), (0.0, 0.5)))]
                            if wrapper_records
                            else [],
                        )
                        self.assertEqual(
                            [track.name for track in animation.tracks],
                            ["root"],
                        )

    def test_pc_animation_reads_wrapper_records_not_additive_bones(self):
        # Two records once read as two additive bones and a bad marker.
        animation = parse_granny_animation(
            make_granny_animation(
                wrapper_records=((58, 1, 0.0, 1.0), (59, 1, -2.0, 0.0))
            ),
            "pc",
            "Reload",
        )
        self.assertEqual(animation.additive_bone_indices, ())
        self.assertEqual(
            [
                (record.bone_index, record.ranges)
                for record in animation.wrapper_records
            ],
            [(58, ((0.0, 1.0),)), (59, ((-2.0, 0.0),))],
        )

    def test_rejects_invalid_granny_wrapper_tables(self):
        cases = (
            ("component count", None, ((1, 17, *([0.0] * 34)),)),
            ("bone indices", None, ((1, 1, 0.0, 1.0), (1, 1, 0.0, 1.0))),
            ("bounds", None, ((1, 1, 1.0, 0.0),)),
            ("additive bone indices", (4, 4), ()),
        )
        for message, bones, records in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(CorruptDataError, message):
                    parse_granny_animation(
                        make_granny_animation(bones, wrapper_records=records),
                        "pc",
                        "Broken",
                        "GrannyAnimation" if bones is None
                        else "DeltaAnimation",
                    )
        with self.assertRaisesRegex(UnsupportedFormatError, "AimAnimation"):
            parse_granny_animation(
                make_granny_animation(), "pc", "Aim", "AimAnimation"
            )

    def test_parses_and_evaluates_cubic_animation_curve(self):
        animation = parse_granny_animation(
            make_cubic_granny_animation(), "pc", "Cubic"
        )
        curve = animation.tracks[0].translation
        self.assertEqual(curve.degree, 3)
        self.assertEqual(curve.evaluate(0.0), (0.0, 0.0, 0.0))
        self.assertEqual(curve.evaluate(6.0), (60.0, 0.0, 0.0))
        self.assertAlmostEqual(curve.evaluate(3.5)[0], 25.0)

    def test_quadratic_curve_clamps_boundary_control_windows(self):
        curve = GrannyCurve(
            "SyntheticQuadratic",
            2,
            (0.0, 1.0, 2.0, 3.0),
            ((0.0,), (10.0,), (20.0,), (100.0,)),
        )

        self.assertAlmostEqual(curve.evaluate(0.5)[0], 1.25)
        self.assertAlmostEqual(curve.evaluate(2.5)[0], 38.75)
        self.assertGreater(curve.evaluate(2.999)[0], 99.8)
        self.assertEqual(curve.evaluate(3.0), (100.0,))

    def test_rejects_truncated_granny_container(self):
        with self.assertRaises(CorruptDataError):
            parse_granny_model(make_granny_model()[:-1], "pc")


class TextureTests(unittest.TestCase):
    def test_xbox_format_three_is_bc4(self):
        header = bytearray(92)
        struct.pack_into(">I", header, 8, 3)
        struct.pack_into(">II", header, 16, 4, 4)
        struct.pack_into(">I", header, 28, 1)
        struct.pack_into(">I", header, 32, 8192)
        # One BC4 block, stored as big-endian 16-bit words.
        block = bytes((200, 10, 1, 2, 3, 4, 5, 6))
        stored = b"".join(block[i : i + 2][::-1] for i in range(0, 8, 2))
        converted = convert_texture(
            bytes(header) + stored.ljust(8192, b"\0"),
            "xbox360",
        )
        self.assertEqual(converted.format_name, "BC4")
        self.assertEqual(converted.dds[84:88], b"ATI1")
        self.assertEqual(converted.dds[128:], block)

    def test_pc_luminance_texture_to_dds(self):
        header = bytearray(92)
        struct.pack_into("<I", header, 8, 10)
        struct.pack_into("<II", header, 16, 2, 2)
        struct.pack_into("<I", header, 28, 1)
        struct.pack_into("<I", header, 32, 4)
        converted = convert_texture(bytes(header) + b"\x00\x40\x80\xff", "pc")
        self.assertEqual((converted.width, converted.height), (2, 2))
        self.assertEqual(converted.dds[:4], b"DDS ")
        self.assertEqual(converted.dds[128:], b"\x00\x40\x80\xff")

    def test_creates_luminance_dds_from_decoded_pixels(self):
        dds = create_luminance_dds(2, 2, b"\x00\x01\x02\x03")
        self.assertEqual(dds[:4], b"DDS ")
        self.assertEqual(dds[128:], b"\x00\x01\x02\x03")

    @staticmethod
    def _pc_texture(format_code, size, mip_sizes, payload, flag=0):
        header = bytearray(92)
        struct.pack_into("<I", header, 4, flag)
        struct.pack_into("<I", header, 8, format_code)
        struct.pack_into("<II", header, 16, size, size)
        struct.pack_into("<I", header, 28, len(mip_sizes))
        struct.pack_into(f"<{len(mip_sizes)}I", header, 32, *mip_sizes)
        return bytes(header) + payload

    def test_pc_format_13_is_rgba16f_with_exr_for_blender(self):
        pixels = [
            (0.25, 0.5, 2.0, 1.0),
            (1.0, 0.0, 0.0, 0.5),
            (0.0, 1.0, 0.0, 0.25),
            (8.0, 4.0, 2.0, 0.0),
        ]
        payload = b"".join(struct.pack("<4e", *pixel) for pixel in pixels)
        converted = convert_texture(
            self._pc_texture(13, 2, [32], payload), "pc"
        )
        self.assertEqual(converted.format_name, "RGBA16F")
        self.assertEqual(struct.unpack_from("<I", converted.dds, 84)[0], 113)
        self.assertEqual(converted.dds[128:], payload)
        self.assertEqual(converted.image_extension, ".exr")
        exr = converted.image_data
        self.assertEqual(struct.unpack_from("<I", exr)[0], 20000630)
        # Two rows: offset table, then y, byte count and planar A, B, G, R.
        table = len(exr) - 2 * (8 + 16) - 2 * 8
        for y, offset in enumerate(struct.unpack_from("<2Q", exr, table)):
            self.assertEqual(struct.unpack_from("<iI", exr, offset), (y, 16))
            planes = struct.unpack_from("<8e", exr, offset + 8)
            row = pixels[y * 2 : y * 2 + 2]
            self.assertEqual(
                planes,
                tuple(pixel[c] for c in (3, 2, 1, 0) for pixel in row),
            )

    def test_format_13_is_rejected_on_unverified_xbox(self):
        header = bytearray(92)
        struct.pack_into(">I", header, 8, 13)
        struct.pack_into(">II", header, 16, 4, 4)
        struct.pack_into(">I", header, 28, 1)
        with self.assertRaisesRegex(CorruptDataError, "only verified for PC"):
            convert_texture(bytes(header) + b"\0" * 128, "xbox360")

    def test_pc_cube_map_header_marks_all_faces(self):
        payload = bytes(range(48))
        cube = convert_texture(
            self._pc_texture(0, 4, [8], payload, flag=1), "pc"
        )
        self.assertEqual(cube.face_count, 6)
        self.assertEqual(struct.unpack_from("<I", cube.dds, 112)[0], 0xFE00)
        self.assertEqual(cube.dds[128:], payload)
        # Without six complete faces the resource stays an ordinary texture.
        flat = convert_texture(
            self._pc_texture(0, 4, [8], payload[:8], flag=1), "pc"
        )
        self.assertEqual(flat.face_count, 1)
        self.assertEqual(struct.unpack_from("<I", flat.dds, 112)[0], 0)

    def test_xbox_luminance_texture_is_untiled(self):
        width = height = 64
        linear = bytes(index & 0xFF for index in range(width * height))
        tiled = bytearray(len(linear))
        for source_index in range(len(tiled)):
            x = _tiled_x(source_index, width, 1)
            y = _tiled_y(source_index, width, 1)
            if x < width and y < height:
                tiled[source_index] = linear[y * width + x]
        header = bytearray(156)
        header[:17] = b"RES\x02XenonTexture\0"
        struct.pack_into(">I", header, 72, 10)
        struct.pack_into(">II", header, 80, width, height)
        struct.pack_into(">I", header, 92, 1)
        struct.pack_into(">I", header, 96, len(tiled))
        converted = convert_texture(bytes(header) + bytes(tiled), "xbox360")
        self.assertEqual(converted.dds[128:], linear)

    @staticmethod
    def _xbox_texture(format_code, size, pixels, texel, *, flags=0, cube=0):
        """A bare Xbox 360 texture with one level of tiled texels per face."""
        faces = []
        for start in range(0, len(pixels), size * size * texel):
            tiled = bytearray(size * size * texel)
            for index in range(size * size):
                x = _tiled_x(index, size, texel)
                y = _tiled_y(index, size, texel)
                source = start + (y * size + x) * texel
                tiled[index * texel : (index + 1) * texel] = pixels[
                    source : source + texel
                ]
            faces.append(bytes(tiled))
        payload = b"".join(faces)
        header = bytearray(92)
        struct.pack_into(">4I", header, 4, cube, format_code, flags, size)
        struct.pack_into(">I", header, 20, size)
        struct.pack_into(">I", header, 28, 1)
        struct.pack_into(">I", header, 32, len(payload))
        return bytes(header) + payload

    def test_xbox_texture_header_marks_colors(self):
        pixels = bytes(32 * 32)
        for flags, expected in ((3, True), (2, False)):
            bare = self._xbox_texture(10, 32, pixels, 1, flags=flags)
            self.assertIs(convert_texture(bare, "xbox360").srgb, expected)
            wrapped = bytearray(156)
            wrapped[:3] = b"RES"
            struct.pack_into(">2I", wrapped, 72, 10, flags)
            struct.pack_into(">2I", wrapped, 80, 32, 32)
            struct.pack_into(">2I", wrapped, 92, 1, len(pixels))
            converted = convert_texture(bytes(wrapped) + pixels, "xbox360")
            self.assertIs(converted.srgb, expected)

    def test_xbox_565_texture_becomes_bgra(self):
        # Red grows along X, green along Y, and blue is full in one corner.
        size = 64
        pixels = b"".join(
            struct.pack(">H", x // 2 << 11 | y << 5 | 31 * (x == y == 0))
            for y in range(size)
            for x in range(size)
        )
        data = self._xbox_texture(5, size, pixels, 2)
        converted = convert_texture(data, "xbox360")
        self.assertEqual(converted.format_name, "RGB565")
        texels = converted.dds[128:]
        self.assertEqual(len(texels), size * size * 4)
        for x, y, expected in (
            (0, 0, (255, 0, 0, 255)),
            (63, 0, (0, 0, 255, 255)),
            (0, 63, (0, 255, 0, 255)),
            (2, 8, (0, 8 << 2, 1 << 3, 255)),
        ):
            offset = (y * size + x) * 4
            self.assertEqual(tuple(texels[offset : offset + 4]), expected)
        with self.assertRaisesRegex(CorruptDataError, "only verified for Xbox"):
            convert_texture(
                struct.pack("<23I", 0, 0, 5, 0, 4, 4, 0, 1, *[32] * 15)
                + bytes(32),
                "pc",
            )

    def test_xbox_half_float_cube_map_has_six_faces(self):
        size = 32
        pixels = b"".join(
            struct.pack(">4e", face, x, y, 1.0)
            for face in range(6)
            for y in range(size)
            for x in range(size)
        )
        converted = convert_texture(
            self._xbox_texture(13, size, pixels, 8, cube=1), "xbox360"
        )
        self.assertEqual((converted.face_count, converted.mip_count), (6, 1))
        texels = converted.dds[128:]
        for face, x, y in ((0, 0, 0), (3, 31, 7), (5, 2, 30)):
            self.assertEqual(
                struct.unpack_from(
                    "<4e", texels, ((face * size + y) * size + x) * 8
                ),
                (face, x, y, 1.0),
            )
        with self.assertRaisesRegex(CorruptDataError, "Xbox 360 cube maps"):
            convert_texture(
                self._xbox_texture(13, size, pixels[: 8 * size * size], 8),
                "xbox360",
            )

    def test_xbox_grouped_mips_imports_base_level(self):
        width = height = 64
        linear = bytes(index & 0xFF for index in range(width * height))
        tiled = bytearray(len(linear))
        for source_index in range(len(tiled)):
            x = _tiled_x(source_index, width, 1)
            y = _tiled_y(source_index, width, 1)
            if x < width and y < height:
                tiled[source_index] = linear[y * width + x]
        allocation = bytes(tiled) + b"\xCC" * len(tiled)
        header = bytearray(92)
        struct.pack_into(">I", header, 8, 10)
        struct.pack_into(">II", header, 16, width, height)
        struct.pack_into(">I", header, 28, 7)
        struct.pack_into(">I", header, 32, len(allocation))
        converted = convert_texture(
            bytes(header) + allocation, "xbox360"
        )
        self.assertEqual(converted.mip_count, 1)
        self.assertEqual(converted.dds[128:], linear)

    @unittest.skipUnless(
        texture._np is not None, "NumPy is unavailable"
    )
    def test_numpy_texture_paths_match_python_fallback(self):
        width = height = 64
        for pitch in (1, 4, 8, 16):
            with self.subTest(pitch=pitch):
                tiled = bytes(
                    index & 0xFF
                    for index in range(width * height * pitch)
                )
                accelerated = texture._untile(
                    tiled, width, height, pitch
                )
                with mock.patch.object(texture, "_np", None):
                    fallback = texture._untile(
                        tiled, width, height, pitch
                    )
                self.assertEqual(accelerated, fallback)
        swapped = bytes(index & 0xFF for index in range(4096))
        accelerated_swap = texture._swap_16(swapped)
        with mock.patch.object(texture, "_np", None):
            fallback_swap = texture._swap_16(swapped)
        self.assertEqual(accelerated_swap, fallback_swap)

    @unittest.skipUnless(
        texture._np is not None, "NumPy is unavailable"
    )
    def test_chunked_numpy_untile_matches_python_fallback(self):
        width, height = 1024, 512
        tiled = bytes(index & 0xFF for index in range(width * height))
        accelerated = texture._untile(tiled, width, height, 1)
        with mock.patch.object(texture, "_np", None):
            fallback = texture._untile(tiled, width, height, 1)
        self.assertEqual(accelerated, fallback)


class TerrainTests(unittest.TestCase):
    def test_heightfield_downsamples_pc_and_xbox_headers(self):
        cases = (
            ("pc", "<", "<"),
            ("xbox360", ">", ">"),
        )
        for platform, header_endian, sample_endian in cases:
            with self.subTest(platform=platform):
                terrain = parse_heightfield(
                    make_heightfield(header_endian, sample_endian),
                    target_resolution=4,
                    platform=platform,
                )
                self.assertEqual(terrain.source_resolution, 4)
                self.assertEqual(terrain.header_endian, header_endian)
                self.assertEqual(terrain.sample_endian, sample_endian)
                self.assertEqual(len(terrain.positions), 16)
                self.assertEqual(len(terrain.faces), 18)
                self.assertEqual(tuple(terrain.faces[0]), (0, 4, 5))
                self.assertEqual(tuple(terrain.faces[1]), (0, 5, 1))

    def test_heightfield_uses_requested_even_sample_count(self):
        terrain = parse_heightfield(
            make_heightfield("<", "<"),
            target_resolution=3,
            platform="pc",
        )
        self.assertEqual(len(terrain.positions), 9)
        self.assertEqual(len(terrain.faces), 8)
        self.assertEqual(tuple(terrain.positions[-1][:2]), (2.0, 2.0))

    def test_pc_heightfield_reaches_the_neighbor_tile(self):
        cases = (
            ("pc", "<", [-2.0, -1.0, 0.0, 2.0]),
            ("xbox360", ">", [-2.0, -1.0, 0.0, 1.0]),
        )
        for platform, endian, expected in cases:
            for numpy in (terrain_module._np, None):
                with self.subTest(platform=platform, numpy=bool(numpy)):
                    with mock.patch.object(terrain_module, "_np", numpy):
                        positions = parse_heightfield(
                            make_heightfield(endian, endian),
                            target_resolution=4,
                            platform=platform,
                        ).positions
                    self.assertEqual(
                        [float(value[0]) for value in positions[:4]], expected
                    )
                    self.assertEqual(
                        [float(value[1]) for value in positions[::4]], expected
                    )

    def test_parses_terrain_material_map_byte_orders(self):
        for endian, platform in (("<", "pc"), (">", "xbox360")):
            with self.subTest(platform=platform):
                material_map = parse_material_map(
                    make_terrain_material_map(endian),
                    platform,
                )
                self.assertEqual(material_map.side, 512)
                self.assertEqual(
                    material_map.names,
                    ("defaultmaterial", "Grass"),
                )
                self.assertEqual(
                    material_map.indices[:4],
                    b"\x00\x01\x00\x01",
                )
                second_tile = 256 * material_map.side
                self.assertEqual(
                    material_map.indices[second_tile:second_tile + 4],
                    b"\x01\x00\x01\x00",
                )

    def test_rejects_corrupt_terrain_material_row_lengths(self):
        data = bytearray(make_terrain_material_map("<"))
        first_row_size = 6 + 4 + 768
        struct.pack_into("<H", data, first_row_size, 4)
        with self.assertRaises(CorruptDataError):
            parse_material_map(bytes(data), "pc")


class DbxTests(unittest.TestCase):
    def test_encoded_fixture_reads_back(self):
        document = parse_dbx(
            make_dbx(
                element(
                    "partition",
                    element(
                        "instance",
                        element("field", name="Name", value="Crate"),
                        *(
                            element("item", ref=f"Objects/{index}/GUID")
                            for index in range(200)
                        ),
                        guid="ROOT",
                    ),
                    primaryInstance="ROOT",
                )
            )
        )
        instance = document.primary_instance
        self.assertEqual(instance.child("field", "Name").value, "Crate")
        self.assertEqual(
            [item.attribute("ref") for item in instance.children_named("item")],
            [f"Objects/{index}/GUID" for index in range(200)],
        )

    def test_character_animation_links_separate_shared_tree(self):
        mesh = element(
            "complex",
            element(
                "field",
                name="Mesh",
                ref="Characters/Jap/Jap_Mesh/MESH-GUID",
            ),
        )
        entity = element(
            "instance",
            element("array", mesh, name="Meshes3p"),
            element("field", name="AnimTree3p", ref="TREE"),
            guid="ROOT",
            type="GameSharedResources.SoldierEntityData",
            id="JapaneseInfantry",
        )
        tree = element(
            "instance",
            element("field", name="FacialAnimations", ref="FACIAL"),
            element(
                "field",
                name="KitJointsAnimTree",
                ref="Characters/AnimTree/JapKit/KIT-GUID",
            ),
            element("field", name="ReviveAnimTree", ref="null"),
            element(
                "field",
                name="StaticPose",
                ref="Characters/Jap/Jap_SkeletonPose/POSE-GUID",
            ),
            element(
                "field",
                name="Shared",
                ref="Characters/AnimTree/Shared/SHARED-GUID",
            ),
            guid="TREE",
            type="GameSharedResources.SoldierAnimationTreeData",
        )
        facial = element(
            "instance",
            element(
                "field",
                name="AnimTree",
                ref="Characters/AnimTree/JapFacial/FACIAL-GUID",
            ),
            guid="FACIAL",
            type="GameSharedResources.IndexedAnimationData",
        )
        document = DbxDocument(
            element(
                "partition",
                entity,
                tree,
                facial,
                guid="PARTITION",
                primaryInstance="ROOT",
            )
        )

        links = character_animation_links(
            document,
            "characters/jap/jap_mesh.res",
        )

        self.assertIsNotNone(links)
        self.assertEqual(
            links.animation_references,
            ("Characters/Jap/Jap_SkeletonPose/POSE-GUID",),
        )
        self.assertEqual(
            links.animation_tree_references,
            (
                "Characters/AnimTree/JapKit/KIT-GUID",
                "Characters/AnimTree/JapFacial/FACIAL-GUID",
            ),
        )
        self.assertEqual(
            links.shared_animation_tree_references,
            ("Characters/AnimTree/Shared/SHARED-GUID",),
        )
        self.assertIsNone(
            character_animation_links(
                document,
                "Characters/Jap/Other_Mesh.res",
            )
        )
        assembly = modular_assembly(
            document,
            "Objects/Soldiers/JapaneseInfantry.dbx",
        )
        self.assertEqual(assembly.animation_links, links)

    def test_animation_tree_clips_use_explicit_lists(self):
        result = element(
            "instance",
            element(
                "array",
                element(
                    "item",
                    ref="Animations/Faces/DeadPose/DEAD-GUID",
                ),
                element(
                    "item",
                    ref="Characters/Jap/FacePose/FACE-GUID",
                ),
                name="AnimationList",
            ),
            element(
                "array",
                element(
                    "item",
                    ref="Animations/Faces/DeadPose/DEAD-GUID",
                ),
                name="ReplacmentAnimations",
            ),
            element(
                "field",
                name="Skeleton",
                ref="Characters/Skeletons/ske01/SKELETON-GUID",
            ),
            guid="RESULT",
            type="Animation.ResultAnimTreeData",
        )
        document = DbxDocument(
            element(
                "partition",
                result,
                guid="PARTITION",
                primaryInstance="RESULT",
            )
        )

        self.assertEqual(
            animation_tree_clip_references(document),
            (
                "Animations/Faces/DeadPose/DEAD-GUID",
                "Characters/Jap/FacePose/FACE-GUID",
            ),
        )
        self.assertEqual(
            animation_tree_replacement_references(document),
            ("Animations/Faces/DeadPose/DEAD-GUID",),
        )

    def test_shared_animation_tree_uses_explicit_base_set(self):
        shared = element(
            "instance",
            element(
                "array",
                element(
                    "item",
                    ref="Characters/AnimTree/SoldierAnimTree3pRif/RIF-GUID",
                ),
                element(
                    "item",
                    ref="Characters/AnimTree/SoldierAnimTree3pHg/HG-GUID",
                ),
                name="BaseSetAnimTrees",
            ),
            element(
                "field",
                name="DeathAnimTree",
                ref="Characters/AnimTree/DeathAnimTree3p/DEATH-GUID",
            ),
            guid="SHARED",
            type="GameSharedResources.SharedSoldierAnimationTreeData",
        )
        document = DbxDocument(
            element(
                "partition",
                shared,
                guid="PARTITION",
                primaryInstance="SHARED",
            )
        )

        self.assertEqual(
            animation_tree_base_set_references(document),
            (
                "Characters/AnimTree/SoldierAnimTree3pRif/RIF-GUID",
                "Characters/AnimTree/SoldierAnimTree3pHg/HG-GUID",
            ),
        )


    def test_character_modular_assembly_uses_meshes3p(self):
        body = element(
            "complex",
            element(
                "field",
                name="Mesh",
                ref="Characters/US_01_Body_Mesh/BODY-GUID",
            ),
            element(
                "field",
                name="MeshShaderSet",
                ref="Characters/US_01_Body_Shaders/SHADER-GUID",
            ),
            element("field", name="RandomGroup", value="-1"),
        )
        head = element(
            "complex",
            element(
                "field",
                name="Mesh",
                ref="Characters/US_01_Head_Mesh/HEAD-GUID",
            ),
            element("field", name="RandomGroup", value="0"),
        )
        instance = element(
            "instance",
            element("array", body, head, name="Meshes3p"),
            guid="ROOT",
            type="GameSharedResources.SoldierEntityData",
            id="US_Assault",
        )
        document = DbxDocument(
            element(
                "partition",
                instance,
                guid="PARTITION",
                primaryInstance="ROOT",
            )
        )

        assembly = modular_assembly(
            document,
            "Objects/Soldiers/US/Assault.dbx",
        )

        self.assertIsNotNone(assembly)
        self.assertEqual(assembly.kind, "CHARACTER")
        self.assertEqual(assembly.name, "US_Assault")
        self.assertEqual(
            tuple(component.role for component in assembly.components),
            ("BODY", "HEAD"),
        )
        self.assertEqual(assembly.components[0].random_group, -1)
        self.assertEqual(assembly.components[1].random_group, 0)
        self.assertEqual(
            assembly.components[0].mesh_set_path,
            "Characters/US_01_Body_Mesh.res",
        )
        self.assertEqual(
            assembly.components[0].shader_set_reference,
            "Characters/US_01_Body_Shaders/SHADER-GUID",
        )

    def test_vehicle_modular_assembly_uses_composite_mesh(self):
        instance = element(
            "instance",
            element(
                "field",
                name="Mesh",
                ref="Objects/Vehicles/Air/AH60/AH60_Mesh/MESH-GUID",
            ),
            guid="ROOT",
            type="GameSharedResources.VehicleEntityData",
            id="AH60",
        )
        document = DbxDocument(
            element(
                "partition",
                instance,
                guid="PARTITION",
                primaryInstance="ROOT",
            )
        )

        assembly = modular_assembly(
            document,
            "Objects/Vehicles/Air/AH60/AH60.dbx",
        )

        self.assertIsNotNone(assembly)
        self.assertEqual(assembly.kind, "VEHICLE")
        self.assertEqual(len(assembly.components), 1)
        self.assertEqual(assembly.components[0].role, "VEHICLE")
        self.assertEqual(
            assembly.components[0].mesh_set_path,
            "Objects/Vehicles/Air/AH60/AH60_Mesh.res",
        )

    def test_vehicle_entity_path_uses_same_name_mesh_convention(self):
        self.assertEqual(
            vehicle_entity_path_for_mesh_set(
                "Objects/Vehicles/Land/T90/T90_Mesh.res"
            ),
            "Objects/Vehicles/Land/T90/T90.dbx",
        )
        self.assertEqual(
            vehicle_entity_path_for_mesh_set(
                "objects/vehicles/air/zero_fighter/"
                "zero_fighter_mesh.RES"
            ),
            "objects/vehicles/air/zero_fighter/zero_fighter.dbx",
        )
        self.assertIsNone(
            vehicle_entity_path_for_mesh_set(
                "Characters/US/US_Scout_Mesh.res"
            )
        )
        self.assertIsNone(
            vehicle_entity_path_for_mesh_set(
                "Objects/Vehicles/Land/T90/"
                "T90_Mesh_lod0_data.res"
            )
        )

    def test_vehicle_modular_assembly_preserves_track_instances(self):
        entity = element(
            "instance",
            element(
                "field",
                name="Mesh",
                ref="Objects/Vehicles/Land/BMD3/BMD3_Mesh/MESH-GUID",
            ),
            element(
                "array",
                element("item", ref="CHASSIS"),
                name="Components",
            ),
            guid="ROOT",
            type="GameSharedResources.VehicleEntityData",
            id="Bmd3",
        )
        chassis = element(
            "instance",
            element(
                "array",
                element("item", ref="TRACK-RIGHT"),
                element("item", ref="TRACK-LEFT"),
                name="Components",
            ),
            guid="CHASSIS",
            type="GameSharedResources.VehicleComponentData",
        )

        def track(guid, name, x):
            return element(
                "instance",
                element("array", name="Components"),
                element("field", name="Name", value=name),
                element(
                    "complex",
                    name="Transform",
                    value=(
                        "1/0/0/0/0/1/0/0/0/0/1/0/"
                        f"{x}/0.25/-0.1/0"
                    ),
                ),
                element(
                    "field",
                    name="Mesh",
                    ref=(
                        "Objects/Vehicles/Land/BMD3/"
                        "BMD3Tracks_Mesh/TRACK-MESH-GUID"
                    ),
                ),
                element(
                    "field",
                    name="Skeleton",
                    ref=(
                        "Objects/Vehicles/Land/BMD3/"
                        "BMD3Tracks_Skeleton/SKELETON-GUID"
                    ),
                ),
                guid=guid,
                type="GameSharedResources.TrackComponentData",
            )

        document = DbxDocument(
            element(
                "partition",
                entity,
                chassis,
                track("TRACK-RIGHT", "Track Right", -1.5),
                track("TRACK-LEFT", "Track Left", 1.5),
                guid="PARTITION",
                primaryInstance="ROOT",
            )
        )

        assembly = modular_assembly(
            document,
            "Objects/Vehicles/Land/BMD3/BMD3.dbx",
        )

        self.assertIsNotNone(assembly)
        self.assertEqual(
            tuple(component.role for component in assembly.components),
            ("VEHICLE", "TRACK", "TRACK"),
        )
        right, left = assembly.components[1:]
        self.assertEqual((right.name, left.name), ("Track Right", "Track Left"))
        self.assertEqual(right.mesh_set_path, left.mesh_set_path)
        self.assertEqual(
            right.mesh_set_path,
            "Objects/Vehicles/Land/BMD3/BMD3Tracks_Mesh.res",
        )
        self.assertEqual(
            right.skeleton_reference,
            (
                "Objects/Vehicles/Land/BMD3/"
                "BMD3Tracks_Skeleton/SKELETON-GUID"
            ),
        )
        self.assertEqual(right.transform.translation, (-1.5, 0.25, -0.1))
        self.assertEqual(left.transform.translation, (1.5, 0.25, -0.1))
        self.assertEqual(right.source_guid, "TRACK-RIGHT")
        self.assertEqual(
            right.source_type,
            "GameSharedResources.TrackComponentData",
        )

    def test_vehicle_parts_use_health_and_model_states(self):
        entity = element(
            "instance",
            element(
                "field",
                name="Mesh",
                ref="Objects/Vehicles/Air/AH60/AH60_Mesh/MESH-GUID",
            ),
            element(
                "array",
                element("item", ref="COMPONENT"),
                name="Components",
            ),
            guid="ROOT",
            type="GameSharedResources.VehicleEntityData",
            id="AH60",
        )
        component = element(
            "instance",
            element(
                "array",
                element("item", ref="FUSELAGE"),
                element("item", ref="ROTOR"),
                element("item", ref="WRECK"),
                name="Components",
            ),
            guid="COMPONENT",
            type="GameSharedResources.VehicleComponentData",
        )
        fuselage = element(
            "instance",
            element(
                "array",
                element("item", ref="HEALTHY"),
                element("item", ref="DAMAGED"),
                name="HealthStates",
            ),
            guid="FUSELAGE",
            type="GameSharedResources.PartComponentData",
            id="Fuselage",
        )
        healthy = element(
            "instance",
            element("field", name="Health", value="100"),
            element("field", name="MeshName", value="MainFuselage"),
            guid="HEALTHY",
            type="GameSharedResources.VehicleHealthStateData",
        )
        damaged = element(
            "instance",
            element("field", name="Health", value="40"),
            element("field", name="MeshName", value="MainFuselageDamaged"),
            guid="DAMAGED",
            type="GameSharedResources.VehicleHealthStateData",
        )
        rotor = element(
            "instance",
            element(
                "complex",
                element("field", name="MeshName", value="Rotor"),
                name="LowRpmModel",
            ),
            element(
                "complex",
                element("field", name="MeshName", value="RotorBlurred"),
                name="HighRpmModel",
            ),
            guid="ROTOR",
            type="GameSharedResources.RotorComponentData",
            id="MainRotor",
        )
        wreck = element(
            "instance",
            element(
                "array",
                element("item", ref="WRECK-STATE"),
                name="HealthStates",
            ),
            guid="WRECK",
            type="GameSharedResources.PartComponentData",
            id="Nose",
        )
        wreck_state = element(
            "instance",
            element("field", name="Health", value="100"),
            element("field", name="MeshName", value="NoseWreck"),
            guid="WRECK-STATE",
            type="GameSharedResources.VehicleHealthStateData",
        )
        document = DbxDocument(
            element(
                "partition",
                entity,
                component,
                fuselage,
                healthy,
                damaged,
                rotor,
                wreck,
                wreck_state,
                guid="PARTITION",
                primaryInstance="ROOT",
            )
        )

        assembly = modular_assembly(
            document,
            "Objects/Vehicles/Air/AH60/AH60.dbx",
        )

        states = {part.name: part.state for part in assembly.parts}
        self.assertEqual(states["MainFuselage"], "DEFAULT")
        self.assertEqual(states["MainFuselageDamaged"], "DAMAGED")
        self.assertEqual(states["Rotor"], "DEFAULT")
        self.assertEqual(states["RotorBlurred"], "ALTERNATE")
        self.assertEqual(states["NoseWreck"], "DEFAULT")

    def test_vehicle_part_state_classifies_name_fallbacks(self):
        self.assertEqual(vehicle_part_state("MainFuselage"), "DEFAULT")
        self.assertEqual(vehicle_part_state("EngineDamaged"), "DAMAGED")
        self.assertEqual(vehicle_part_state("RotorBlurred"), "ALTERNATE")
        self.assertEqual(vehicle_part_state("WreckPartTail"), "DEFAULT")
        self.assertEqual(
            vehicle_part_state("WreckPartTail_Wreck"),
            "DESTROYED",
        )
        self.assertEqual(
            vehicle_part_state("MainFuselageDestroyed"),
            "DESTROYED",
        )

    def test_binary_dbx_to_typed_tree_and_xml(self):
        strings = (b"\0", b"partition\0", b"guid\0", b"ABC\0")
        offsets = []
        table = bytearray()
        for value in strings:
            offsets.append(len(table))
            table.extend(value)
        relocation_offset = len(offsets) * 4 + len(table)
        data = bytearray(b"{binary}")
        data.extend(struct.pack(">IIII", 0, 0, relocation_offset, len(offsets)))
        data.extend(struct.pack(">" + "I" * len(offsets), *offsets))
        data.extend(table)
        data.extend(b"\x01\xA1\x02\x03\x00\x00")
        document = parse_dbx(bytes(data))
        self.assertEqual(document.guid, "ABC")
        self.assertEqual(document.root.tag, "partition")
        self.assertEqual(document.root.attribute("guid"), "ABC")
        self.assertEqual(document.instances, ())
        xml = dbx_to_xml(bytes(data))
        self.assertIn('<partition guid="ABC">', xml)
        self.assertIn("</partition>", xml)


class ShaderDatabaseTests(unittest.TestCase):
    def test_parses_rdef_texture_parameter_names(self):
        data = bytearray(32 + 64)
        struct.pack_into("<4I", data, 0, 0, 0, 2, 32)
        normal_offset = len(data)
        data.extend(b"texture_NormalMap\0")
        color_offset = len(data)
        data.extend(b"texture_Texture\0")
        struct.pack_into(
            "<8I",
            data,
            32,
            normal_offset,
            2,
            0,
            0,
            0,
            2,
            1,
            0,
        )
        struct.pack_into(
            "<8I",
            data,
            64,
            color_offset,
            2,
            0,
            0,
            0,
            3,
            1,
            0,
        )
        self.assertEqual(
            _rdef_texture_parameters(bytes(data)),
            {
                2: ("texture_NormalMap",),
                3: ("texture_Texture",),
            },
        )
        self.assertEqual(
            tuple(
                (binding.index, binding.name, binding.dimension)
                for binding in rdef_texture_bindings(bytes(data))
            ),
            (
                (2, "texture_NormalMap", 0),
                (3, "texture_Texture", 0),
            ),
        )

    def test_reads_pc_render_state(self):
        cases = (
            # flags, reference, transparent, decal, cutoff, two-sided, blend
            (0x180, 127, False, False, None, False, 0),
            (0x1D0, 51, False, False, 0.2, True, 0),
            (0x581, 0, True, False, None, False, 1),
            (0x981, 0, True, False, None, False, 2),
            (0x583, 0, True, True, None, False, 1),
        )
        for flags, reference, *expected in cases:
            with self.subTest(flags=hex(flags)):
                material = parse_shader_database(
                    make_shader_database(flags, reference)
                ).materials[0]
                state = material.render_state()
                self.assertEqual(
                    [
                        state.transparent,
                        state.decal,
                        state.alpha_cutoff,
                        state.two_sided,
                        state.blend_mode,
                    ],
                    expected,
                )

    def test_unknown_or_disputed_render_state_is_not_used(self):
        material = parse_shader_database(
            make_shader_database(0x180 | 0x200)
        ).materials[0]
        self.assertEqual(material.variants[0].render_state.unknown_bits, 0x200)
        self.assertIsNone(material.render_state())

        variant = parse_shader_database(
            make_shader_database(0x180)
        ).materials[0].variants[0]
        cutout = dataclasses.replace(
            variant,
            render_state=dataclasses.replace(
                variant.render_state, flags=0x190
            ),
        )
        disputed = dataclasses.replace(material, variants=(variant, cutout))
        self.assertIsNone(disputed.render_state())
        self.assertIs(disputed.render_state(cutout), cutout.render_state)
        without_states = dataclasses.replace(
            material,
            variants=(dataclasses.replace(variant, render_state=None),),
        )
        self.assertIsNone(without_states.render_state())

    def test_reads_xbox_render_state_and_coverage(self):
        def material(flags, reference, pixel_shader):
            return parse_shader_database(
                make_xbox_shader_database(
                    render_flags=flags,
                    alpha_reference=reference,
                    pixel_shader=pixel_shader,
                ),
                platform="xbox360",
                asset_type="Dx9ShaderDatabase",
            ).materials[0]

        # Slot 4 is the texture of the material, slot 9 is not named by it.
        shader = _xenos_shader(
            (1, [_xenos_fetch(0, 4), _xenos_fetch(1, 9)]),
            (
                2,
                [
                    _xenos_alu(
                        1,
                        (0, (0, 1, 2, 3)),
                        (1, (0, 1, 2, 0)),
                        vector=(0, 0xF),
                        export=True,
                    )
                ],
            ),
        )
        leaves = material(0x1D0, 51, shader)
        state = leaves.render_state()
        self.assertEqual(state.alpha_cutoff, 0.2)
        self.assertTrue(state.two_sided)
        self.assertEqual(state.unknown_bits, 0)
        self.assertEqual(
            leaves.variants[0].alpha_sources, ((4, 3), (9, 0))
        )
        self.assertEqual(
            leaves.alpha_sources, (("Textures/Test/XboxColor", 3),)
        )

        # Opaque materials do not need their program, which is not traced.
        opaque = material(0x180, 127, b"PIXL")
        self.assertIsNone(opaque.render_state().alpha_cutoff)
        self.assertEqual(opaque.alpha_sources, ())
        self.assertIsNone(opaque.variants[0].coverage_error)

        unreadable = material(0x190, 127, b"PIXL")
        self.assertEqual(unreadable.render_state().alpha_reference, 127)
        self.assertEqual(unreadable.alpha_sources, ())
        self.assertIn("too short", unreadable.variants[0].coverage_error)

    def test_traces_xenos_coverage_to_texture_channels(self):
        same = (0, 1, 2, 3)
        execute, execute_end, jump, execute_if = 1, 2, 11, 5
        copy, multiply, dot, kill = 2, 1, 15, 24

        def output(register, swizzle=same, **options):
            source = (register, swizzle)
            return _xenos_alu(
                copy, source, source, vector=(0, 0xF), export=True, **options
            )

        def move(target, register, swizzle=same, **options):
            source = (register, swizzle)
            return _xenos_alu(
                copy, source, source, vector=(target, 0xF), **options
            )

        cases = {
            "texture alpha": (
                [(execute_end, [_xenos_fetch(0, 3), output(0)])],
                ((3, 3),),
            ),
            "red channel of a mask": (
                [
                    (execute, [_xenos_fetch(0, 3), _xenos_fetch(1, 5)]),
                    (
                        execute_end,
                        [move(0, 1, (0, 0, 0, 0)), output(0)],
                    ),
                ],
                ((5, 0),),
            ),
            "fetch swizzle": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            # Alpha becomes green; the rest stays.
                            _xenos_fetch(0, 6, (7, 7, 7, 1)),
                            output(0),
                        ],
                    )
                ],
                ((6, 1),),
            ),
            "constant from a fetch": (
                [
                    (
                        execute_end,
                        [_xenos_fetch(0, 3, (0, 1, 2, 5)), output(0)],
                    )
                ],
                (),
            ),
            "constant one from both masks": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            _xenos_alu(
                                copy,
                                (0, same),
                                (0, same),
                                (0, same),
                                vector=(0, 0xF),
                                scalar=(50, 0, 0x8),
                                export=True,
                            ),
                        ],
                    )
                ],
                (),
            ),
            "product with a constant": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            _xenos_alu(
                                multiply,
                                (0, same),
                                None,
                                vector=(0, 0xF),
                                export=True,
                            ),
                        ],
                    )
                ],
                ((3, 3),),
            ),
            "dot product reads all components": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            _xenos_alu(
                                dot,
                                (0, same),
                                None,
                                vector=(1, 0x8),
                            ),
                            output(1),
                        ],
                    )
                ],
                ((3, 0), (3, 1), (3, 2), (3, 3)),
            ),
            "scalar unit": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            # The scalar unit reads w and x of its source.
                            _xenos_alu(
                                0,
                                None,
                                None,
                                (0, (2, 2, 2, 2)),
                                scalar=(0, 1, 0x8),
                            ),
                            output(1),
                        ],
                    )
                ],
                ((3, 2),),
            ),
            "other output": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            _xenos_fetch(1, 4),
                            output(0),
                            _xenos_alu(
                                copy,
                                (1, same),
                                (1, same),
                                vector=(1, 0xF),
                                export=True,
                            ),
                        ],
                    )
                ],
                ((3, 3),),
            ),
            "kill": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            _xenos_fetch(1, 7, (1, 1, 1, 1)),
                            _xenos_alu(kill, (1, same), None),
                            output(0),
                        ],
                    )
                ],
                ((3, 3), (7, 1)),
            ),
            "overwritten": (
                [
                    (
                        execute_end,
                        [_xenos_fetch(0, 3), _xenos_fetch(0, 4), output(0)],
                    )
                ],
                ((4, 3),),
            ),
            "predicated fetch adds": (
                [
                    (
                        execute_end,
                        [
                            _xenos_fetch(0, 3),
                            _xenos_fetch(0, 4, predicated=True),
                            output(0),
                        ],
                    )
                ],
                ((3, 3), (4, 3)),
            ),
            "conditional execution adds": (
                [
                    (execute, [_xenos_fetch(0, 3)]),
                    (execute_if, [_xenos_fetch(0, 4)]),
                    (execute_end, [output(0)]),
                ],
                ((3, 3), (4, 3)),
            ),
            "jump over an execution adds": (
                [
                    (execute, [_xenos_fetch(0, 3)]),
                    (jump, 3),
                    (execute, [_xenos_fetch(0, 4)]),
                    (execute_end, [_xenos_fetch(1, 5), output(0)]),
                ],
                ((3, 3), (4, 3)),
            ),
            "after the jump target": (
                [
                    (jump, 2),
                    (execute, [_xenos_fetch(0, 3)]),
                    (execute_end, [_xenos_fetch(0, 4), output(0)]),
                ],
                ((4, 3),),
            ),
        }
        for name, (flow, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(
                    xenos.alpha_sources(_xenos_shader(*flow)), expected
                )

    def test_rejects_unreadable_xenos_shaders(self):
        body = [_xenos_fetch(0, 3)]
        valid = _xenos_shader((2, body))
        wrong_magic = b"\0" + valid[1:]
        far_header = bytearray(valid)
        struct.pack_into(">I", far_header, 24, len(valid) - 4)
        cases = {
            "too short": (valid[:35], "too short"),
            "vertex shader": (wrong_magic, "Unsupported Xenos pixel shader"),
            "header": (bytes(far_header), "header is out of range"),
            "truncated code": (valid[:-1], "code is out of range"),
            "backward jump": (
                _xenos_shader((1, body), (11, 0), (2, body)),
                "control flow: 11",
            ),
            "loop": (
                _xenos_shader((7, 0), (2, body)),
                "control flow: 7",
            ),
            "no end": (_xenos_shader((1, body)), "has no end"),
        }
        for name, (shader, message) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(CorruptDataError, message):
                    xenos.alpha_sources(shader)

    def test_traces_coverage_to_texture_channels(self):
        temp, output, resource, sampler = 0, 2, 7, 6

        def mask(kind, register, bits):
            return (0x00100002 | (bits << 4) | (kind << 12), register)

        def swizzle(kind, register, order=(0, 1, 2, 3)):
            packed = sum(value << (4 + i * 2) for i, value in enumerate(order))
            return (0x00100006 | packed | (kind << 12), register)

        def one(kind, register, component):
            return (0x0010000A | (component << 4) | (kind << 12), register)

        def sample(target, texture):
            return _dxbc_instruction(
                69,
                mask(temp, target, 0xF),
                swizzle(1, 0),
                swizzle(resource, texture),
                (0x00106000, 0),
            )

        half = (0x00004001, struct.unpack("<I", struct.pack("<f", -0.5))[0])
        color_alpha = (
            sample(0, 3)
            + _dxbc_instruction(
                0, mask(temp, 1, 0x1), one(temp, 0, 3), half
            )
            + _dxbc_instruction(
                49, mask(temp, 1, 0x1), one(temp, 1, 0), half
            )
            + _dxbc_instruction(13, one(temp, 1, 0))
            + sample(2, 5)
            + _dxbc_instruction(54, mask(output, 0, 0xF), swizzle(temp, 2))
        )
        # A discard decides coverage even though alpha reads another texture.
        self.assertEqual(alpha_sources(_dxbc_program(color_alpha)), ((3, 3),))
        blended = (
            sample(0, 4)
            + sample(1, 6)
            + _dxbc_instruction(
                56, mask(output, 0, 0x8), one(temp, 0, 1), one(temp, 1, 0)
            )
        )
        self.assertEqual(
            alpha_sources(_dxbc_program(blended)), ((4, 1), (6, 0))
        )

    def test_traces_routes_once_and_only_when_read(self):
        calls = []

        def trace():
            calls.append(1)
            return ("route",), "route problem"

        variant = ShaderVariant(
            0, 0, 0, 0, None, ShaderRoutes(trace), coverage_error="coverage"
        )
        self.assertEqual(calls, [])
        self.assertEqual(variant.texture_routes, ("route",))
        self.assertEqual(variant.route_error, "route problem")
        self.assertEqual(len(calls), 1)
        untraced = dataclasses.replace(variant, routes=None)
        self.assertEqual(untraced.texture_routes, ())
        self.assertEqual(untraced.route_error, "coverage")

    def test_parses_material_texture_bindings(self):
        database = parse_shader_database(make_shader_database())
        self.assertEqual(database.trailing_bytes, 0)
        self.assertEqual(len(database.materials), 1)
        material = database.material(
            "objects/test/mesh/shaders/surface"
        )
        self.assertIsNotNone(material)
        self.assertEqual(
            tuple(
                (texture.index, texture.path)
                for texture in material.textures
            ),
            (
                (3, "Textures/Test/Color"),
            ),
        )
        self.assertEqual(len(material.variants), 1)
        self.assertEqual(material.variants[0].layout.stride, 12)
        self.assertEqual(
            tuple(
                (field.code, field.offset)
                for field in material.variants[0].layout.fields
            ),
            ((259, 0),),
        )

    def test_reads_constants_and_samplers_of_a_parameter_group(self):
        def group(order, sampler):
            texture = struct.pack("<i", 0x104) + b"Textures/Mud".ljust(136, b"\0")
            constant = (
                b"DirtColor".ljust(32, b"\0")
                + bytes(4)
                + bytes((7, 3, 0, 0))
                + struct.pack(order + "4f", 0.25, 0.5, 0.75, 1.0)
            )
            # Two registers from 6, one of each kind, and one sampler.
            body = (
                bytes(20)
                + bytes((2, 6, 0, 1, 1, 1))
                + bytes((1, 0))
                + texture
                + constant
                + b"s" * 40
                + sampler
                + bytes(4)
            )
            return struct.pack(order + "I", 4 + len(body)) + body

        pc_sampler = struct.pack("<4I", 4, 0x15, 3, 1) + bytes(44)
        for order, sampler, expected in (
            ("<", pc_sampler, ("CLAMP", "WRAP")),
            (">", bytes((4, 1, 1, 1, 2, 1, 0, 0)), ("CLAMP", "MIRROR")),
        ):
            with self.subTest(order=order):
                raw = group(order, sampler)
                stream = io.BytesIO(raw + b"next")
                found = _parameter_group(stream, order, "Group")
                self.assertEqual(stream.read(), b"next")
                self.assertEqual(found.textures[0].path, "Textures/Mud")
                self.assertEqual(
                    found.constants,
                    (ShaderConstant("DirtColor", 1, 3, (0.25, 0.5, 0.75, 1.0)),),
                )
                self.assertEqual(
                    found.samplers, (ShaderSampler(4, expected),)
                )
                broken = raw.replace(sampler, b"\x09" * len(sampler))
                with self.assertRaisesRegex(CorruptDataError, "address mode"):
                    _parameter_group(io.BytesIO(broken), order, "Group")

    def test_parses_xbox_shader_material_bindings(self):
        database = parse_shader_database(
            make_xbox_shader_database(trailing=b"\xA5"),
            platform="xbox360",
            asset_type="Dx9ShaderDatabase",
        )
        self.assertEqual(database.trailing_bytes, 1)
        self.assertEqual(
            database.material_keys,
            ("Objects/Test/Mesh/Shaders/Surface",),
        )
        material = database.material(
            "objects/test/mesh/shaders/surface"
        )
        self.assertIsNotNone(material)
        self.assertEqual(len(material.variants), 1)
        self.assertEqual(material.variants[0].layout.stride, 36)
        self.assertEqual(
            material.variants[0].layout.uv_offsets,
            (24, 28, 32),
        )
        self.assertEqual(
            tuple(layout.uv_offsets for layout in database.layouts),
            ((24, 28, 32),),
        )
        self.assertEqual(
            tuple(
                (
                    texture.index,
                    texture.slot,
                    texture.path,
                    texture.parameters,
                    texture.dimension,
                )
                for texture in material.textures
            ),
            (
                (
                    0x104,
                    4,
                    "Textures/Test/XboxColor",
                    (),
                    None,
                ),
            ),
        )

    def test_rejects_unsafe_xbox_shader_count(self):
        data = bytearray(make_xbox_shader_database())
        struct.pack_into(">I", data, 5, 1_000_001)
        with self.assertRaisesRegex(
            CorruptDataError,
            "Unsafe Xbox shader parameter-group count",
        ):
            parse_shader_database(
                bytes(data),
                platform="xbox360",
                asset_type="Dx9ShaderDatabase",
            )

    def test_rejects_xbox_shader_program_index(self):
        with self.assertRaisesRegex(
            CorruptDataError,
            "Xbox vertex shader index is out of range",
        ):
            parse_shader_database(
                make_xbox_shader_database(vertex_shader_index=1),
                platform="xbox360",
                asset_type="Dx9ShaderDatabase",
            )

    def test_rejects_xbox_shader_program_key_count(self):
        with self.assertRaisesRegex(
            CorruptDataError,
            "programs but 0 program keys",
        ):
            parse_shader_database(
                make_xbox_shader_database(key_count=0),
                platform="xbox360",
                asset_type="Dx9ShaderDatabase",
            )

    def test_selective_shader_parse_skips_unrelated_variants(self):
        raw = make_shader_database()
        with mock.patch(
            "bc2_frostbite_importer.core.shaderdb.shader_resources",
            side_effect=AssertionError(
                "Unselected shader variants were resolved"
            ),
        ):
            database = parse_shader_database(
                raw,
                material_keys=("Objects/Other/Shaders/Missing",),
            )
        self.assertEqual(database.materials, ())
        self.assertEqual(
            database.material_keys,
            ("Objects/Test/Mesh/Shaders/Surface",),
        )

        selected = parse_shader_database(
            raw,
            material_keys=(),
            shader_partitions=("objects/test/mesh/shaders/surface",),
        )
        self.assertEqual(len(selected.materials), 1)
        self.assertEqual(len(selected.materials[0].variants), 1)

    def test_traces_texture_coordinates_to_physical_uv_offset(self):
        vertex_shader = _dxbc_program(
            _dxbc_instruction(
                54,
                _dxbc_operand(2, 6, mask=0x3),
                _dxbc_operand(1, 2, swizzle=(2, 3, 2, 3)),
            ),
            _dxbc_signature("TEXCOORD", 3, 2),
        )
        pixel_shader = _dxbc_program(
            (
                *_dxbc_instruction(
                    56,
                    _dxbc_operand(0, 0, mask=0x3),
                    _dxbc_operand(1, 6, swizzle=(0, 1, 0, 1)),
                    _dxbc_immediate(8.0, 8.0),
                ),
                *_dxbc_instruction(
                    69,
                    _dxbc_operand(0, 1, mask=0xF),
                    _dxbc_operand(0, 0, swizzle=(0, 1, 0, 1)),
                    _dxbc_operand(7, 3, mask=0),
                    _dxbc_operand(6, 0, mask=0),
                ),
            )
        )
        layout = make_vertex_layout(48, (263, 1797, 1032, 1288, 6, 6, 6, 524, 6, 6))
        self.assertEqual(
            texture_coordinate_routes(
                vertex_shader,
                pixel_shader,
                layout.uv_offset,
            ),
            (
                DxbcCoordinateRoute(
                    texture_index=3,
                    uv_offset=28,
                    source_semantic_index=3,
                    source_components=(2, 3),
                    scale=(8.0, 8.0),
                    offset=(0.0, 0.0),
                ),
            ),
        )

    def test_instanced_layout_keeps_mesh_uvs_in_first_stream(self):
        codes = (263, 1797, 1032, 1288, 6, 6)
        plain = make_vertex_layout(32, codes)
        instanced = make_vertex_layout(32, codes, (48, (2052, 2308, 2564)))
        self.assertEqual((plain.stream_count, instanced.stream_count), (1, 2))
        self.assertEqual(instanced.stride, 32)
        self.assertEqual(instanced.uv_offsets, (24, 28))
        self.assertEqual(instanced.fields[: len(plain.fields)], plain.fields)
        # The instance rows are later shader inputs and never mesh UVs.
        self.assertEqual(
            [
                (field.semantic_index, field.offset, field.stream)
                for field in instanced.fields[-3:]
            ],
            [(4, 0, 1), (5, 16, 1), (6, 32, 1)],
        )
        self.assertIsNone(instanced.uv_offset(4, 0))
        second_stream_uv = make_vertex_layout(8, (264,), (4, (6,)))
        self.assertEqual(second_stream_uv.uv_offsets, ())
        self.assertIsNone(second_stream_uv.uv_offset(1, 0))

    def test_rejects_invalid_vertex_layout_records(self):
        for stride, codes, message in (
            (32, (99,), "Unsupported shader vertex field"),
            (4, (263, 1797), "exceeding the declared stride"),
            (32, (), "invalid field count"),
        ):
            with self.subTest(codes=codes):
                with self.assertRaisesRegex(CorruptDataError, message):
                    make_vertex_layout(stride, codes)
        raw = bytearray(89)
        raw[16:20] = bytes((3, 1, 0, 1))
        raw[80] = 1
        raw[81:85] = b"\0\xff\xff\xff"
        raw[85] = 12
        with self.assertRaisesRegex(CorruptDataError, "undeclared stream"):
            _vertex_layout(bytes(raw))

    def test_preserves_uv_source_across_zeroed_shader_branch(self):
        vertex_shader = _dxbc_program(
            (
                *_dxbc_instruction(
                    31,
                    _dxbc_operand(1, 0, swizzle=(0, 0, 0, 0)),
                ),
                *_dxbc_instruction(
                    54,
                    _dxbc_operand(2, 6, mask=0x3),
                    _dxbc_operand(1, 2, swizzle=(2, 3, 2, 3)),
                ),
                *_dxbc_instruction(18),
                *_dxbc_instruction(
                    54,
                    _dxbc_operand(2, 6, mask=0x3),
                    _dxbc_immediate(0.0, 0.0),
                ),
                *_dxbc_instruction(21),
            ),
            _dxbc_signature("TEXCOORD", 3, 2),
        )
        pixel_shader = _dxbc_program(
            _dxbc_instruction(
                69,
                _dxbc_operand(0, 1, mask=0xF),
                _dxbc_operand(1, 6, swizzle=(0, 1, 0, 1)),
                _dxbc_operand(7, 3, mask=0),
                _dxbc_operand(6, 0, mask=0),
            )
        )
        layout = make_vertex_layout(52, (263, 1797, 1032, 1288, 6, 6, 6, 524, 6, 6))

        routes = texture_coordinate_routes(
            vertex_shader,
            pixel_shader,
            layout.uv_offset,
        )

        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0].texture_index, 3)
        self.assertEqual(routes[0].uv_offset, 28)
        self.assertEqual(routes[0].scale, (None, None))
        self.assertEqual(routes[0].offset, (None, None))

    def test_applies_shader_operand_modifier_to_uv_transform(self):
        vertex_shader = _dxbc_program(
            _dxbc_instruction(
                54,
                _dxbc_operand(2, 6, mask=0x3),
                _dxbc_operand(
                    1,
                    2,
                    swizzle=(2, 3, 2, 3),
                    modifier=1,
                ),
            ),
            _dxbc_signature("TEXCOORD", 3, 2),
        )
        pixel_shader = _dxbc_program(
            _dxbc_instruction(
                69,
                _dxbc_operand(0, 1, mask=0xF),
                _dxbc_operand(1, 6, swizzle=(0, 1, 0, 1)),
                _dxbc_operand(7, 3, mask=0),
                _dxbc_operand(6, 0, mask=0),
            )
        )
        layout = make_vertex_layout(52, (263, 1797, 1032, 1288, 6, 6, 6, 524, 6, 6))

        routes = texture_coordinate_routes(
            vertex_shader,
            pixel_shader,
            layout.uv_offset,
        )

        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0].scale, (-1.0, -1.0))
        self.assertEqual(routes[0].offset, (-0.0, -0.0))

    def test_preserves_uv_source_through_non_affine_operation(self):
        vertex_shader = _dxbc_program(
            _dxbc_instruction(
                54,
                _dxbc_operand(2, 6, mask=0x3),
                _dxbc_operand(1, 2, swizzle=(2, 3, 2, 3)),
            ),
            _dxbc_signature("TEXCOORD", 3, 2),
        )
        pixel_shader = _dxbc_program(
            (
                *_dxbc_instruction(
                    26,
                    _dxbc_operand(0, 0, mask=0x3),
                    _dxbc_operand(1, 6, swizzle=(0, 1, 0, 1)),
                ),
                *_dxbc_instruction(
                    69,
                    _dxbc_operand(0, 1, mask=0xF),
                    _dxbc_operand(0, 0, swizzle=(0, 1, 0, 1)),
                    _dxbc_operand(7, 3, mask=0),
                    _dxbc_operand(6, 0, mask=0),
                ),
            )
        )
        layout = make_vertex_layout(52, (263, 1797, 1032, 1288, 6, 6, 6, 524, 6, 6))

        routes = texture_coordinate_routes(
            vertex_shader,
            pixel_shader,
            layout.uv_offset,
        )

        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0].uv_offset, 28)
        self.assertEqual(routes[0].scale, (None, None))
        self.assertEqual(routes[0].offset, (None, None))

    def test_discards_stale_temp_provenance_after_unknown_opcode(self):
        vertex_shader = _dxbc_program(
            _dxbc_instruction(
                54,
                _dxbc_operand(2, 6, mask=0x3),
                _dxbc_operand(1, 2, swizzle=(2, 3, 2, 3)),
            ),
            _dxbc_signature("TEXCOORD", 3, 2),
        )
        pixel_shader = _dxbc_program(
            (
                *_dxbc_instruction(
                    54,
                    _dxbc_operand(0, 0, mask=0x3),
                    _dxbc_operand(1, 6, swizzle=(0, 1, 0, 1)),
                ),
                *_dxbc_instruction(
                    15,
                    _dxbc_operand(0, 1, mask=0x1),
                    _dxbc_operand(0, 2, swizzle=(0, 1, 0, 1)),
                    _dxbc_operand(0, 3, swizzle=(0, 1, 0, 1)),
                ),
                *_dxbc_instruction(
                    69,
                    _dxbc_operand(0, 1, mask=0xF),
                    _dxbc_operand(0, 0, swizzle=(0, 1, 0, 1)),
                    _dxbc_operand(7, 3, mask=0),
                    _dxbc_operand(6, 0, mask=0),
                ),
            )
        )
        layout = make_vertex_layout(52, (263, 1797, 1032, 1288, 6, 6, 6, 524, 6, 6))

        self.assertEqual(
            texture_coordinate_routes(
                vertex_shader,
                pixel_shader,
                layout.uv_offset,
            ),
            (),
        )


class LevelTests(unittest.TestCase):
    @staticmethod
    def _transform(x: float, y: float, z: float) -> tuple[float, ...]:
        values = [0.0] * 16
        values[0] = 1.0
        values[5] = 1.0
        values[10] = 1.0
        values[12] = x
        values[13] = y
        values[14] = z
        values[15] = 1.0
        return tuple(values)

    def test_transform_converts_translation_and_basis(self):
        transform = FrostbiteTransform(self._transform(2.0, 3.0, 4.0))
        self.assertEqual(transform.translation, (2.0, 3.0, 4.0))
        self.assertEqual(
            transform.blender_translation(unit_scale=2.0),
            (4.0, -8.0, 6.0),
        )
        self.assertEqual(
            transform.blender_matrix(),
            (
                (1.0, 0.0, 0.0, 2.0),
                (0.0, 1.0, 0.0, -4.0),
                (0.0, 0.0, 1.0, 3.0),
                (0.0, 0.0, 0.0, 1.0),
            ),
        )

    def test_sparse_shader_override_merges_with_default_set(self):
        def surface(name: str, reference: str) -> DbxElement:
            return element(
                "complex",
                element("field", value=name, name="Name"),
                element("field", name="Shader", ref=reference),
            )

        mesh = element(
            "instance",
            element("field", value="Objects/Test/Mesh", name="Name"),
            element(
                "array",
                element("item", ref="BASE"),
                element("item", ref="OVERRIDE"),
                name="ShaderSets",
            ),
            guid="MESH",
        )
        base = element(
            "instance",
            element(
                "array",
                surface("Wall", "Objects/Test/Shaders/Wall/GUID"),
                surface("Metal", "Objects/Test/Shaders/Metal/GUID"),
                name="SurfaceShaders",
            ),
            guid="BASE",
        )
        override = element(
            "instance",
            element(
                "array",
                surface(
                    "Metal",
                    "Objects/Test/Shaders/Cheap_Metal/GUID",
                ),
                name="SurfaceShaders",
            ),
            guid="OVERRIDE",
        )
        document = DbxDocument(
            element(
                "partition",
                mesh,
                base,
                override,
                guid="PARTITION",
            )
        )
        repository = SimpleNamespace(
            catalog=SimpleNamespace(
                find_mesh_data=lambda *_: {
                    "path": "Objects/Test/Mesh_lod0_data.res"
                }
            )
        )
        resolver = LevelResolver(repository, "TEST")
        with mock.patch.object(
            resolver,
            "_document",
            return_value=document,
        ):
            definition = resolver._mesh(
                "Objects/Test/Mesh/MESH",
                "OVERRIDE",
            )
        self.assertEqual(
            [surface.name for surface in definition.surfaces],
            ["Wall", "Metal"],
        )
        self.assertTrue(
            definition.surfaces[1].reference.endswith(
                "/Cheap_Metal/GUID"
            )
        )

    def _mesh_with_external_default(self, documents, override=None):
        """Resolve a mesh whose first shader set is in another document."""

        def surface(name: str, reference: str) -> DbxElement:
            return element(
                "complex",
                element("field", value=name, name="Name"),
                element("field", name="Shader", ref=reference),
            )

        def shader_set(guid: str, reference: str) -> DbxElement:
            return element(
                "instance",
                element(
                    "array", surface("Rock", reference), name="SurfaceShaders"
                ),
                guid=guid,
            )

        available = {
            "objects/test/mesh.dbx": DbxDocument(
                element(
                    "partition",
                    element(
                        "instance",
                        element(
                            "field", value="Objects/Test/Mesh", name="Name"
                        ),
                        element(
                            "array",
                            element("item", ref="objects/test/shared/SHARED"),
                            element("item", ref="LOCAL"),
                            name="ShaderSets",
                        ),
                        guid="MESH",
                    ),
                    shader_set("LOCAL", "objects/test/shaders/other/GUID"),
                )
            ),
            "objects/test/shared.dbx": DbxDocument(
                element(
                    "partition",
                    shader_set("SHARED", "objects/test/shaders/rock/GUID"),
                )
            ),
        }

        def read(path):
            if path not in documents:
                raise ExtractionError(f"{path} is not indexed")
            return available[path]

        repository = SimpleNamespace(
            catalog=SimpleNamespace(
                find_mesh_data=lambda *_: {
                    "path": "Objects/Test/Mesh_lod0_data.res"
                }
            )
        )
        resolver = LevelResolver(repository, "TEST")
        with mock.patch.object(resolver, "_document", side_effect=read):
            definition = resolver.resolve_mesh(
                "objects/test/mesh/MESH", override
            )
        return definition, [issue.code for issue in resolver.issues]

    def test_default_shader_set_in_another_document_is_followed(self):
        definition, issues = self._mesh_with_external_default(
            {"objects/test/mesh.dbx", "objects/test/shared.dbx"}
        )
        self.assertEqual(
            [surface.database_key for surface in definition.surfaces],
            ["Objects/Test/Mesh/objects/test/shaders/rock"],
        )
        self.assertEqual(
            definition.shader_set_reference, "objects/test/shared/SHARED"
        )
        self.assertEqual(issues, [])

    def test_unreadable_default_shader_set_keeps_mesh_and_override(self):
        documents = {"objects/test/mesh.dbx"}
        definition, issues = self._mesh_with_external_default(documents)
        self.assertEqual(definition.surfaces, ())
        self.assertEqual(
            issues, ["shader_set_unresolved", "missing_surface_shaders"]
        )

        definition, issues = self._mesh_with_external_default(
            documents, "LOCAL"
        )
        self.assertEqual(
            [surface.shader_partition for surface in definition.surfaces],
            ["objects/test/shaders/other"],
        )
        self.assertEqual(issues, ["shader_set_unresolved"])

    def test_only_a_mesh_without_surfaces_takes_them_from_the_database(self):
        definition = MeshDefinition(
            key="mesh",
            reference="objects/test/tank_mesh/GUID",
            name="Objects/Test/Tank_Mesh",
            mesh_data_path="Objects/Test/Tank_Mesh_lod0_data.res",
            shader_set_reference=None,
            surfaces=(),
        )
        keys = (
            "objects/test/tank_mesh/Objects/Shaders/Tank_metal",
            "Objects/Test/Tank_Mesh_02/Objects/Shaders/Tank_copper",
            "Objects/Other/Tank_Mesh/Objects/Shaders/Tank_copper",
        )
        named = with_database_surfaces(definition, keys)
        self.assertTrue(named.surfaces_from_database)
        self.assertEqual(
            named.surfaces,
            (
                SurfaceShader(
                    "Tank_metal", "", keys[0], "Objects/Shaders/Tank_metal"
                ),
            ),
        )
        self.assertIs(with_database_surfaces(named, keys[1:]), named)
        self.assertIs(
            with_database_surfaces(definition, keys[1:]), definition
        )

    def test_blueprint_reports_only_lower_health_parts(self):
        def state(guid, health, mesh_name):
            return element(
                "instance",
                element("field", value=str(health), name="Health"),
                element("field", value=mesh_name, name="MeshName"),
                guid=guid,
            )

        def references(name, *guids):
            return element(
                "array",
                *(element("item", ref=guid) for guid in guids),
                name=name,
            )

        document = DbxDocument(
            element(
                "partition",
                element(
                    "instance",
                    element("field", name="Object", ref="ENTITY"),
                    guid="BLUEPRINT",
                ),
                element(
                    "instance",
                    element("field", name="Mesh", ref="Objects/T/Mesh/M"),
                    references("Components", "ROOF", "RUIN", "SHARED"),
                    guid="ENTITY",
                    type="GameSharedResources.StaticModelEntityData",
                ),
                element(
                    "instance",
                    # Listed lowest first: order must not matter.
                    references("HealthStates", "R0", "R100"),
                    references("Components", "NESTED"),
                    guid="ROOF",
                ),
                element(
                    "instance", references("HealthStates", "ONLY"), guid="RUIN"
                ),
                element(
                    "instance",
                    references("HealthStates", "S1", "S0"),
                    guid="SHARED",
                ),
                element(
                    "instance",
                    references("HealthStates", "N1", "N0"),
                    guid="NESTED",
                ),
                state("R100", 100, "Roof"),
                state("R0", 0, "Roof_dest"),
                state("ONLY", 0, "ruin"),
                state("S1", 1, "Pillar"),
                state("S0", 0, "Roof"),
                state("N1", 1, ""),
                state("N0", 0, "Beam_dest"),
                guid="PARTITION",
            )
        )
        resolver = LevelResolver(SimpleNamespace(), "TEST")
        with mock.patch.object(
            resolver, "_document", return_value=document
        ):
            blueprint = resolver._blueprint("Objects/T/T/BLUEPRINT")
        self.assertEqual(
            blueprint.part_states,
            (
                ("", "beam_dest"),
                ("pillar", "roof"),
                ("roof", "roof_dest"),
                ("ruin",),
            ),
        )
        # "Roof" is intact elsewhere and "ruin" has no other state.
        self.assertEqual(
            select_destruction_parts(
                blueprint.part_states,
                "INTACT",
                ("Roof", "Roof_dest", "Pillar", "Beam_dest", "ruin"),
            ).hidden,
            ("beam_dest", "roof_dest"),
        )

    def test_destruction_states_select_one_mesh_per_component(self):
        names = ("Wall", "Wall_dmg", "Wall_gone", "Crate", "Dish", "Dish_dmg",
                 "ruin", "Unlisted")
        states = (
            ("crate", ""),
            ("dish", "dish_dmg", ""),
            ("ruin",),
            ("wall", "wall_dmg", "wall_gone"),
        )
        for state, hidden in (
            ("INTACT", ("dish_dmg", "wall_dmg", "wall_gone")),
            ("DAMAGED", ("dish", "wall", "wall_dmg")),
            ("DESTROYED", ("crate", "dish", "dish_dmg", "wall", "wall_dmg")),
        ):
            with self.subTest(state=state):
                selection = select_destruction_parts(states, state, names)
                self.assertEqual(selection.hidden, hidden)
                self.assertEqual(selection.unmatched, ())
        with self.assertRaises(ValueError):
            select_destruction_parts(states, "BROKEN", names)

    def test_unmatched_destruction_parts_never_hide_the_healthy_mesh(self):
        states = (("beam", "beam_dmg", ""), ("wall", "wall_dest"))
        names = ("Wall", "Beam")
        for state, hidden, unmatched in (
            ("INTACT", (), ("beam_dmg", "wall_dest")),
            ("DAMAGED", (), ("beam_dmg", "wall_dest")),
            # The beam's lowest state has no mesh, so nothing replaces it.
            ("DESTROYED", ("beam",), ("beam_dmg", "wall_dest")),
        ):
            with self.subTest(state=state):
                selection = select_destruction_parts(states, state, names)
                self.assertEqual(selection.hidden, hidden)
                self.assertEqual(selection.unmatched, unmatched)
        # A mesh without part names keeps everything.
        self.assertEqual(
            select_destruction_parts(states, "DESTROYED", ()).hidden, ()
        )

    def _group_documents(self, second_spawn: int = 9):
        mesh_reference = "Objects/Test/Mesh/GUID"
        group = element(
            "instance",
            element(
                "array",
                element("item", ref="MEMBER"),
                name="MemberDatas",
            ),
            guid="GROUP",
            type="GameSharedResources.StaticModelGroupEntityData",
        )
        member = element(
            "instance",
            element("field", name="MeshEntityType", ref="ENTITY"),
            element("field", value="Test member", name="Name"),
            element(
                "array",
                element(
                    "complex",
                    element("field", value="7", name="Enumeration"),
                ),
                element(
                    "complex",
                    element(
                        "field",
                        value=str(second_spawn),
                        name="Enumeration",
                    ),
                ),
                name="SpawnDatas",
            ),
            guid="MEMBER",
        )
        mesh_entity = element(
            "instance",
            element("field", name="Mesh", ref=mesh_reference),
            guid="ENTITY",
            type="GameSharedResources.StaticModelEntityData",
        )
        level = DbxDocument(
            element(
                "partition",
                group,
                member,
                mesh_entity,
                guid="LEVEL",
            )
        )
        transforms = self._transform(1.0, 2.0, 3.0) + self._transform(
            4.0, 5.0, 6.0
        )
        havok = element(
            "instance",
            element(
                "array",
                value="/".join(str(value) for value in transforms),
                name="Transforms",
            ),
            element("array", value="7/9", name="Enums"),
            element(
                "array",
                element("item", ref="Physics/Test/A"),
                element("item", ref="Physics/Test/B"),
                name="Assets",
            ),
            guid="HAVOK",
        )
        havok_document = DbxDocument(
            element(
                "partition",
                havok,
                guid="HAVOK_PARTITION",
                primaryInstance="HAVOK",
            )
        )
        return level, group, havok_document

    def test_group_placements_follow_spawn_and_havok_order(self):
        level, group, havok = self._group_documents()
        resolver = LevelResolver(SimpleNamespace(), "TEST")
        with (
            mock.patch.object(
                resolver,
                "_group_havok_document",
                return_value=havok,
            ),
            mock.patch.object(
                resolver,
                "_mesh",
                return_value=SimpleNamespace(key="mesh"),
            ),
        ):
            placements = resolver._group_placements(level, group)
        self.assertEqual(
            [placement.enumeration for placement in placements],
            [7, 9],
        )
        self.assertEqual(
            [placement.reference for placement in placements],
            ["Physics/Test/A", "Physics/Test/B"],
        )
        self.assertEqual(placements[1].transform.translation, (4.0, 5.0, 6.0))

    def test_tiny_transform_floats_are_not_read_as_integers(self):
        word = bytes.fromhex("00025000")
        text = _number32(word, "Transforms")
        self.assertEqual(text, "151552")
        self.assertEqual(
            float32_from_text(text), struct.unpack(">f", word)[0]
        )
        self.assertEqual(float32_from_text("1.5"), 1.5)
        self.assertEqual(float32_from_text("0"), 0.0)
        with self.assertRaises(ValueError):
            float32_from_text("4294967296")

        level, group, havok = self._group_documents()
        source = havok.primary_instance.child("array", "Transforms")
        values = source.value.split("/")
        values[1] = text
        instance = element(
            "instance",
            element("array", value="/".join(values), name="Transforms"),
            *(
                child
                for child in havok.primary_instance.children
                if child is not source
            ),
            guid="HAVOK",
        )
        havok = DbxDocument(
            element(
                "partition",
                instance,
                guid="HAVOK_PARTITION",
                primaryInstance="HAVOK",
            )
        )
        resolver = LevelResolver(SimpleNamespace(), "TEST")
        with (
            mock.patch.object(
                resolver, "_group_havok_document", return_value=havok
            ),
            mock.patch.object(
                resolver, "_mesh", return_value=SimpleNamespace(key="mesh")
            ),
        ):
            placements = resolver._group_placements(level, group)
        self.assertLess(abs(placements[0].transform.values[1]), 1e-37)
        # Enumerations are real integers and must not be reinterpreted.
        self.assertEqual([item.enumeration for item in placements], [7, 9])

    def test_grouped_mesh_uses_matching_sibling_blueprint_states(self):
        def references(name, *guids):
            return element(
                "array",
                *(element("item", ref=guid) for guid in guids),
                name=name,
            )

        def state(guid, health, mesh_name):
            return element(
                "instance",
                element("field", value=health, name="Health"),
                element("field", value=mesh_name, name="MeshName"),
                guid=guid,
            )

        def entity(guid):
            return element(
                "instance",
                element("field", name="Mesh", ref="Objects/T/Wall_Mesh/M"),
                references("Components", "PART"),
                guid=guid,
            )

        part = element(
            "instance", references("HealthStates", "HI", "LO"), guid="PART"
        )
        states = (state("HI", "100", "wall"), state("LO", "0", "wall_dest"))
        for entities, reference, expected in (
            (("A",), "objects/t/wall_mesh/m", (("wall", "wall_dest"),)),
            # Another mesh, or an ambiguous owner, must not be guessed.
            (("A",), "Objects/T/Wall_Mesh/OTHER", ()),
            (("A", "B"), "Objects/T/Wall_Mesh/M", ()),
            (("A",), "Objects/T/Wall/M", ()),
        ):
            with self.subTest(entities=entities, reference=reference):
                document = DbxDocument(
                    element(
                        "partition",
                        *(entity(guid) for guid in entities),
                        part,
                        *states,
                        guid="PARTITION",
                    )
                )
                resolver = LevelResolver(
                    SimpleNamespace(
                        catalog=SimpleNamespace(find_asset=lambda *_: {"id": 1})
                    ),
                    "TEST",
                )
                with mock.patch.object(
                    resolver, "_document", return_value=document
                ):
                    self.assertEqual(
                        resolver._grouped_mesh_part_states(reference),
                        expected,
                    )

    def test_group_enumeration_mismatch_is_rejected(self):
        level, group, havok = self._group_documents(second_spawn=8)
        resolver = LevelResolver(SimpleNamespace(), "TEST")
        with (
            mock.patch.object(
                resolver,
                "_group_havok_document",
                return_value=havok,
            ),
            mock.patch.object(
                resolver,
                "_mesh",
                return_value=SimpleNamespace(key="mesh"),
            ),
            self.assertRaisesRegex(
                CorruptDataError,
                "enumeration does not match",
            ),
        ):
            resolver._group_placements(level, group)

    def test_unreadable_group_member_keeps_the_others_in_place(self):
        level, group, havok = self._group_documents()
        resolver = LevelResolver(SimpleNamespace(), "TEST")
        with (
            mock.patch.object(
                resolver, "_group_havok_document", return_value=havok
            ),
            mock.patch.object(
                resolver,
                "_mesh",
                side_effect=[
                    ExtractionError("gone"), SimpleNamespace(key="mesh")
                ],
            ),
        ):
            (placement,) = resolver._group_placements(level, group)
        self.assertEqual(placement.enumeration, 9)
        self.assertEqual(placement.transform.translation, (4.0, 5.0, 6.0))
        self.assertEqual(
            [(issue.code, issue.message) for issue in resolver.issues],
            [("mesh_unresolved", "gone")],
        )

    def test_bad_references_only_leave_out_what_they_name(self):
        good = "/".join(map(str, self._transform(1.0, 2.0, 3.0)))

        def placed(guid, reference, transform=good):
            return element(
                "instance",
                element("complex", value=transform, name="Transform"),
                element("field", name="ReferencedObject", ref=reference),
                guid=guid,
                type="Entity.ReferenceObjectData",
            )

        guids = ("A", "B", "C", "D", "GROUP")
        level = DbxDocument(
            element(
                "partition",
                element(
                    "instance",
                    element(
                        "array",
                        *(element("item", ref=guid) for guid in guids),
                        name="Objects",
                    ),
                    guid="LEVEL",
                ),
                placed("A", "Objects/Gone"),
                placed("B", "Objects/NoMesh"),
                placed("C", "Objects/Good"),
                placed("D", "Objects/Good", "1/x"),
                element(
                    "instance",
                    guid="GROUP",
                    type="GameSharedResources.StaticModelGroupEntityData",
                ),
                guid="PARTITION",
                primaryInstance="LEVEL",
            )
        )

        def blueprint(reference):
            if reference == "Objects/Gone":
                raise ExtractionError("no blueprint")
            return SimpleNamespace(
                name=reference,
                entity_type="Static",
                mesh_reference=reference + "_Mesh",
                shader_set_reference=None,
                part_states=(),
            )

        def mesh(reference, *_):
            if reference == "Objects/NoMesh_Mesh":
                raise CorruptDataError("no mesh")
            return SimpleNamespace(key=reference)

        for kind in ("PC_ISO", "XBOX360_STFS"):
            with self.subTest(kind=kind):
                self._check_skipped_records(kind, level, blueprint, mesh)

    def _check_skipped_records(self, kind, level, blueprint, mesh):
        resolver = LevelResolver(
            SimpleNamespace(
                kind=kind,
                catalog=SimpleNamespace(find_asset=lambda *_: None),
            ),
            "TEST",
        )
        with (
            mock.patch.object(resolver, "_document", return_value=level),
            mock.patch.object(resolver, "_blueprint", blueprint),
            mock.patch.object(resolver, "_mesh", mesh),
            mock.patch.object(
                resolver, "_terrain", side_effect=CorruptDataError("terrain")
            ),
            mock.patch.object(
                resolver, "_weather", side_effect=ExtractionError("weather")
            ),
        ):
            scene = resolver.resolve()
        self.assertEqual(
            [placement.name for placement in scene.placements],
            ["Objects/Good"],
        )
        self.assertEqual(
            [issue.code for issue in scene.issues],
            [
                "reference_unresolved",
                "mesh_unresolved",
                "reference_unresolved",
                "placement_group_unsupported",
                "terrain_unresolved",
                "weather_unsupported",
                "missing_shader_database",
            ],
        )


class LevelDiscoveryTests(unittest.TestCase):
    def test_collapses_duplicate_virtual_paths_case_insensitively(self):
        self.assertEqual(
            _unique_virtual_paths(
                (
                    "Terrains/MP_001/MP_001.Heightfield-000.res",
                    "terrains/mp_001/mp_001.heightfield-000.RES",
                    "Terrains/MP_001/MP_001.Heightfield-001.res",
                )
            ),
            (
                "Terrains/MP_001/MP_001.Heightfield-000.res",
                "Terrains/MP_001/MP_001.Heightfield-001.res",
            ),
        )

    def test_discovers_only_complete_pc_level_archive_pairs(self):
        levels = discover_pc_levels(
            (
                "Dist/win32/levels/mp_002/terrain-00.fbrb",
                "Dist/win32/levels/mp_001/level-00.fbrb",
                "Dist/win32/levels/mp_common/level-00.fbrb",
                r"Dist\win32\levels\mp_002\level-00.fbrb",
                "Dist/win32/levels/mp_001/terrain-00.fbrb",
                "Dist/win32/objects/level-00.fbrb",
            )
        )

        self.assertEqual(levels, ("MP_001", "MP_002"))

    def test_shared_archives_with_terrain_are_not_levels(self):
        levels = discover_levels(
            f"Package/levels/{folder}/{name}-00.fbrb"
            for folder in ("mp2_common", "NAM_Common", "nam_mp_002")
            for name in ("level", "terrain")
        )

        self.assertEqual(levels, ("NAM_MP_002",))

    def test_discovers_complete_pc_and_bf1943_level_archive_pairs(self):
        levels = discover_levels(
            (
                "Dist/win32/levels/mp_001/level-00.fbrb",
                "Dist/win32/levels/mp_001/terrain-00.fbrb",
                "dist/xenon/levels/coral_sea/reduced-level-00.fbrb",
                "dist/xenon/levels/coral_sea/terrain-00.fbrb",
                "dist/xenon/levels/incomplete/reduced-level-00.fbrb",
                "dist/xenon/levels/levels-common-00.fbrb",
            )
        )

        self.assertEqual(levels, ("CORAL_SEA", "MP_001"))

    def test_builds_targeted_object_archive_paths_without_terrain(self):
        self.assertEqual(
            pc_level_archive_paths("MP_001", include_terrain=False),
            (
                "Dist/win32/levels/mp_001/level-00.fbrb",
                "Dist/win32/levels/mp_common/level-00.fbrb",
            ),
        )
        self.assertEqual(
            pc_level_archive_paths("SP_003_B"),
            (
                "Dist/win32/levels/sp_003_b/level-00.fbrb",
                "Dist/win32/levels/sp_003_b/terrain-00.fbrb",
                "Dist/win32/levels/sp_common/level-00.fbrb",
                "Dist/win32/levels/mp_common/level-00.fbrb",
            ),
        )

    def test_builds_bf1943_level_archive_paths(self):
        expected = (
            "Dist/xenon/levels/coral_sea/reduced-level-00.fbrb",
            "Dist/xenon/levels/coral_sea/terrain-00.fbrb",
            "Dist/xenon/levels/levels-common-00.fbrb",
        )
        self.assertEqual(
            xbox360_level_archive_paths("CORAL_SEA"),
            expected,
        )
        self.assertEqual(
            level_archive_paths("XBOX360_STFS", "CORAL_SEA"),
            expected,
        )

    def test_indexes_bf1943_level_archive_family(self):
        catalog = mock.Mock()
        catalog.archive_by_path.side_effect = (
            {"indexed": 0},
            {"indexed": 1},
            {"indexed": 0},
        )
        repository = SimpleNamespace(
            kind="XBOX360_STFS",
            catalog=catalog,
            index_archive_path=mock.Mock(),
            materialize_archive_payload=mock.Mock(),
        )
        progress = mock.Mock()

        paths = index_level_archives(repository, "CORAL_SEA", progress)

        self.assertEqual(paths, xbox360_level_archive_paths("CORAL_SEA"))
        self.assertEqual(
            repository.index_archive_path.call_args_list,
            [mock.call(paths[0]), mock.call(paths[2])],
        )
        self.assertEqual(
            repository.materialize_archive_payload.call_args_list,
            [mock.call(path) for path in paths],
        )
        self.assertEqual(
            progress.call_args_list,
            [
                mock.call(index, len(paths), path)
                for index, path in enumerate(paths, 1)
            ],
        )


def list_archive(catalog: AssetCatalog, archive: ArchiveDescriptor) -> int:
    """Add one archive to a catalog and return its number."""
    with catalog.connection:
        return catalog._insert_archive(archive)


class CatalogTests(unittest.TestCase):
    def test_a_catalog_of_another_schema_version_is_emptied(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "catalog.sqlite3"

            def filled(version):
                catalog = AssetCatalog(path)
                catalog.replace_archives(
                    "game",
                    "PC_FOLDER",
                    "fingerprint",
                    [ArchiveDescriptor("a.fbrb", 4096, "pc", {"path": "a"})],
                )
                with catalog.connection:
                    catalog.connection.execute(
                        "UPDATE meta SET value = ? "
                        "WHERE key = 'schema_version'",
                        (version,),
                    )
                catalog.close()

            for version, archives in ((SCHEMA_VERSION, 1), ("1", 0)):
                with self.subTest(version=version):
                    delete_catalog(path)
                    filled(version)
                    catalog = AssetCatalog(path)
                    try:
                        self.assertEqual(catalog.archive_count(), archives)
                        self.assertEqual(
                            catalog.meta("source_fingerprint"),
                            "fingerprint" if archives else None,
                        )
                        self.assertEqual(
                            catalog.meta("schema_version"), SCHEMA_VERSION
                        )
                    finally:
                        catalog.close()

            # Tables without a version are not ours to interpret either.
            delete_catalog(path)
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE archives (name TEXT)")
            connection.close()
            catalog = AssetCatalog(path)
            try:
                self.assertEqual(catalog.archive_count(), 0)
            finally:
                catalog.close()

    def test_windows_can_open_an_empty_cache_together(self):
        with tempfile.TemporaryDirectory() as temporary:
            for attempt in range(5):
                path = Path(temporary) / str(attempt) / "catalog.sqlite3"
                start = threading.Barrier(6)

                def open_and_list(window):
                    start.wait()
                    catalog = AssetCatalog(path)
                    try:
                        catalog.replace_archives(
                            "game",
                            "PC_FOLDER",
                            "fingerprint",
                            [
                                ArchiveDescriptor(
                                    f"{name}.fbrb", 4096, "pc", {"window": window}
                                )
                                for name in "abc"
                            ],
                        )
                        return [tuple(row) for row in catalog.archives()]
                    finally:
                        catalog.close()

                with ThreadPoolExecutor(6) as pool:
                    lists = list(pool.map(open_and_list, range(6)))
                # Everyone works with the list of the first window.
                self.assertEqual(len(lists[0]), 3)
                self.assertEqual(lists, [lists[0]] * 6)

    def test_a_damaged_catalog_is_reported_and_can_be_deleted(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "catalog.sqlite3"
            path.write_bytes(b"not a database" * 400)
            with self.assertRaisesRegex(CorruptDataError, "Rebuild Catalog"):
                AssetCatalog(path)
            delete_catalog(path)
            catalog = AssetCatalog(path)
            try:
                self.assertEqual(catalog.archive_count(), 0)
            finally:
                catalog.close()

    def test_lists_every_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = AssetCatalog(Path(temporary) / "catalog.sqlite3")
            try:
                with catalog.connection:
                    catalog.connection.executemany(
                        "INSERT INTO archives(path, size, platform, locator) "
                        "VALUES(?, 1, 'pc', '{}')",
                        ((f"Package/{index:04d}.fbrb",) for index in range(1035)),
                    )
                self.assertEqual(len(catalog.archives()), 1035)
                self.assertEqual(
                    [row["path"] for row in catalog.archives("1034")],
                    ["Package/1034.fbrb"],
                )
            finally:
                catalog.close()

    def test_finds_the_nearest_mesh_lod_in_any_case(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = AssetCatalog(Path(temporary) / "catalog.sqlite3")
            try:
                archive_id = list_archive(
                    catalog,
                    ArchiveDescriptor("a.fbrb", 4096, "pc", {"path": "a.fbrb"}),
                )
                names = (
                    ("Objects/Rock_Mesh_lod1_data.res", "MeshData"),
                    ("Objects/Rock_Mesh_LOD0_Data.res", "MeshData"),
                    ("Objects/Rock_Mesh_lod0_data.res.txt", "MeshData"),
                    ("Objects/Rock_Mesh2_lod0_data.res", "MeshData"),
                    ("Objects/Tree_Mesh_lod2_data.res", "MeshData"),
                    ("Objects/Fake_Mesh_lod0_data.res", "Texture"),
                )
                catalog.add_archive_assets(
                    archive_id,
                    [
                        FbrbEntry(name, kind, index * 16, 16, 16, 1)
                        for index, (name, kind) in enumerate(names)
                    ],
                    payload_offset=0,
                    payload_compressed=False,
                    payload_size=4096,
                )

                def find(name):
                    row = catalog.find_mesh_data("objects/" + name)
                    return row and row["path"]

                self.assertEqual(find("rock_mesh"), names[1][0])
                self.assertEqual(find("TREE_MESH"), names[4][0])
                self.assertIsNone(find("fake_mesh"))
                self.assertIsNone(find("rock"))
            finally:
                catalog.close()

    def test_discovers_xbox_shader_database_candidates_explicitly(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = AssetCatalog(Path(temporary) / "catalog.sqlite3")
            try:
                archive_id = list_archive(
                    catalog,
                    ArchiveDescriptor(
                        "Dist/xenon/levels/test/reduced-level-00.fbrb",
                        4096,
                        "xbox360",
                        {"path": "test.fbrb"},
                    ),
                )
                catalog.add_archive_assets(
                    archive_id,
                    (
                        FbrbEntry(
                            "Levels/Test/Shaders/Single.res",
                            "Dx9ShaderDatabase",
                            0,
                            16,
                            16,
                            1,
                        ),
                    ),
                    payload_offset=0,
                    payload_compressed=False,
                    payload_size=4096,
                )
                self.assertEqual(catalog.shader_database_assets(), [])
                candidates = catalog.shader_database_assets(
                    include_dx9=True,
                )
                self.assertEqual(len(candidates), 1)
                self.assertEqual(
                    candidates[0]["asset_type"],
                    "Dx9ShaderDatabase",
                )
            finally:
                catalog.close()

    def test_shader_material_sources_are_dropped_with_the_archive_list(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = AssetCatalog(Path(temporary) / "catalog.sqlite3")
            try:
                archive_ids = []
                for index, name in enumerate(("First", "Second")):
                    archive_id = list_archive(
                        catalog,
                        ArchiveDescriptor(
                            f"Dist/{name}.fbrb",
                            4096,
                            "pc",
                            {"path": f"Dist/{name}.fbrb"},
                        ),
                    )
                    archive_ids.append(archive_id)
                    catalog.add_archive_assets(
                        archive_id,
                        (
                            FbrbEntry(
                                (
                                    f"Levels/{name}/shaders/"
                                    "Dx11_Single.res"
                                ),
                                "ShaderDatabase",
                                index * 16,
                                16,
                                16,
                                1,
                            ),
                        ),
                        payload_offset=0,
                        payload_compressed=False,
                        payload_size=4096,
                    )
                databases = catalog.shader_database_assets()
                self.assertEqual(len(databases), 2)
                catalog.record_shader_database(
                    int(databases[0]["id"]),
                    ("Objects/Test/Shaders/Main",),
                )
                catalog.record_shader_database(
                    int(databases[1]["id"]),
                    (
                        "Objects/Test/Shaders/Main",
                        "Objects/Test/Shaders/Glass",
                    ),
                )
                sources = catalog.shader_database_sources(
                    (
                        "objects/test/shaders/main",
                        "objects/test/shaders/glass",
                    )
                )
                self.assertEqual(
                    [
                        (
                            row["archive_path"],
                            row["matching_materials"],
                        )
                        for row in sources
                    ],
                    [
                        ("Dist/Second.fbrb", 2),
                        ("Dist/First.fbrb", 1),
                    ],
                )
                self.assertEqual(
                    [
                        catalog.count_shader_materials(
                            int(databases[1]["id"]), text
                        )
                        for text in ("shaders", "GLASS", "snow")
                    ],
                    [2, 1, 0],
                )
                partition_sources = catalog.shader_database_sources(
                    (),
                    ("objects/test/shaders/glass",),
                )
                self.assertEqual(
                    [
                        row["archive_path"]
                        for row in partition_sources
                    ],
                    ["Dist/Second.fbrb"],
                )
                self.assertTrue(
                    catalog.shader_database_recorded(
                        int(databases[1]["id"])
                    )
                )
                self.assertEqual(
                    catalog.shader_database_material_keys(
                        int(databases[1]["id"])
                    ),
                    (
                        "objects/test/shaders/glass",
                        "objects/test/shaders/main",
                    ),
                )

                catalog.replace_archives("game", "PC_FOLDER", "changed game", [])
                self.assertEqual(
                    len(
                        catalog.shader_database_sources(
                            ("objects/test/shaders/main",)
                        )
                    ),
                    0,
                )
            finally:
                catalog.close()

    def test_content_groups_combine_with_type_and_word_filters(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = AssetCatalog(Path(temporary) / "catalog.sqlite3")
            try:
                archive_id = list_archive(
                    catalog,
                    ArchiveDescriptor(
                        "Dist/Test.fbrb",
                        4096,
                        "pc",
                        {"path": "Dist/Test.fbrb"},
                    ),
                )
                definitions = (
                    (
                        "Characters/Beach/3P/Jap_Infantry/"
                        "Jap_Infantry_Mesh.res",
                        "SkinnedMeshSet",
                    ),
                    (
                        "Objects/Soldiers/Beach/SP_JP/"
                        "SP_JP_Rifleman.dbx",
                        "<non-resource>",
                    ),
                    (
                        "Objects/Vehicles/Air/AH60/AH60_Mesh.res",
                        "CompositeMeshSet",
                    ),
                    (
                        "Objects/Weapons/Rifles/M16/M16_Mesh.res",
                        "RigidMeshSet",
                    ),
                    (
                        "Objects/Buildings/Barn/Barn_Mesh.res",
                        "CompositeMeshSet",
                    ),
                    (
                        "Objects/Street_Objects/Crate/Crate_Mesh.res",
                        "RigidMeshSet",
                    ),
                    (
                        "Vegetation/Trees/Pine/Pine_Mesh.res",
                        "TreeMeshSet",
                    ),
                    ("Levels/MP_001/Level.dbx", "<non-resource>"),
                    ("FX/Explosions/Dust.res", "ITexture"),
                    ("Menu/Movies/Intro.res", "BinkMemory"),
                    ("Sound/Ambience/Wind.res", "Wave"),
                    ("Systems/GameSettings.dbx", "<non-resource>"),
                )
                catalog.add_archive_assets(
                    archive_id,
                    tuple(
                        FbrbEntry(
                            path,
                            asset_type,
                            index * 16,
                            16,
                            16,
                            1,
                        )
                        for index, (path, asset_type) in enumerate(
                            definitions
                        )
                    ),
                    payload_offset=0,
                    payload_compressed=False,
                    payload_size=4096,
                )

                expected_groups = {
                    "CHARACTER": {definitions[0][0], definitions[1][0]},
                    "VEHICLE": {definitions[2][0]},
                    "WEAPON": {definitions[3][0]},
                    "BUILDING": {definitions[4][0]},
                    "PROP": {definitions[5][0]},
                    "VEGETATION": {definitions[6][0]},
                    "LEVEL": {definitions[7][0]},
                    "EFFECT": {definitions[8][0]},
                    "UI": {definitions[9][0]},
                    "AUDIO": {definitions[10][0]},
                    "OTHER": {definitions[11][0]},
                }
                grouped_paths = []
                for content_group, expected_paths in expected_groups.items():
                    rows = catalog.search_assets(
                        "ALL",
                        "",
                        100,
                        0,
                        content_group,
                    )
                    actual_paths = {row["path"] for row in rows}
                    self.assertEqual(actual_paths, expected_paths)
                    self.assertEqual(
                        catalog.asset_count(
                            "ALL",
                            "",
                            content_group,
                        ),
                        len(rows),
                    )
                    grouped_paths.extend(actual_paths)
                self.assertCountEqual(
                    grouped_paths,
                    [path for path, _asset_type in definitions],
                )
                self.assertEqual(
                    len(grouped_paths),
                    len(set(grouped_paths)),
                )

                character_meshes = catalog.search_assets(
                    "MESH",
                    "",
                    100,
                    0,
                    "CHARACTER",
                )
                self.assertEqual(
                    [row["path"] for row in character_meshes],
                    [definitions[0][0]],
                )
                self.assertEqual(
                    len(
                        catalog.search_assets(
                            "ALL",
                            "",
                            1,
                            0,
                            "CHARACTER",
                        )
                    ),
                    1,
                )
                self.assertEqual(
                    len(
                        catalog.search_assets(
                            "ALL",
                            "",
                            1,
                            1,
                            "CHARACTER",
                        )
                    ),
                    1,
                )
                self.assertEqual(
                    catalog.asset_count(
                        "LEVEL_DATA",
                        "Rifleman",
                        "CHARACTER",
                    ),
                    1,
                )
                self.assertEqual(
                    [
                        row["path"]
                        for row in catalog.search_assets(
                            "MESH",
                            "Mesh",
                            100,
                            0,
                            "PROP",
                        )
                    ],
                    [definitions[5][0]],
                )
                with self.assertRaises(ValueError):
                    catalog.asset_count(
                        "ALL",
                        "",
                        "NOT_A_CONTENT_GROUP",
                    )
            finally:
                catalog.close()

    def test_collapses_duplicate_paths_and_hides_lod_variants(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = AssetCatalog(Path(temporary) / "catalog.sqlite3")
            try:
                first_archive_id = list_archive(
                    catalog,
                    ArchiveDescriptor(
                        "Dist/First.fbrb",
                        4096,
                        "pc",
                        {"path": "Dist/First.fbrb"},
                    ),
                )
                second_archive_id = list_archive(
                    catalog,
                    ArchiveDescriptor(
                        "Dist/Second.fbrb",
                        4096,
                        "pc",
                        {"path": "Dist/Second.fbrb"},
                    ),
                )
                catalog.add_archive_assets(
                    first_archive_id,
                    (
                        FbrbEntry(
                            "Objects/Vehicles/Air/Mi28/Mi28_Mesh.res",
                            "CompositeMeshSet",
                            0,
                            16,
                            16,
                            1,
                        ),
                        FbrbEntry(
                            "Objects/Vehicles/Air/Mi28/"
                            "Mi28_Mesh_lod0_data.res",
                            "MeshData",
                            16,
                            16,
                            16,
                            1,
                        ),
                        FbrbEntry(
                            "Objects/Vehicles/Air/Mi28/"
                            "Mi28_Mesh_lod1_data.res",
                            "MeshData",
                            32,
                            16,
                            16,
                            1,
                        ),
                    ),
                    payload_offset=0,
                    payload_compressed=False,
                    payload_size=4096,
                )
                catalog.add_archive_assets(
                    second_archive_id,
                    (
                        FbrbEntry(
                            "objects/vehicles/air/mi28/MI28_MESH.RES",
                            "CompositeMeshSet",
                            0,
                            16,
                            16,
                            1,
                        ),
                        FbrbEntry(
                            "objects/vehicles/air/mi28/"
                            "MI28_MESH_LOD0_DATA.RES",
                            "MeshData",
                            16,
                            16,
                            16,
                            1,
                        ),
                    ),
                    payload_offset=0,
                    payload_compressed=False,
                    payload_size=4096,
                )

                def search(**options):
                    return catalog.search_assets(
                        "MESH",
                        "Mi28",
                        100,
                        0,
                        "VEHICLE",
                        **options,
                    )

                def count(**options):
                    return catalog.asset_count(
                        "MESH",
                        "Mi28",
                        "VEHICLE",
                        **options,
                    )

                self.assertEqual(len(search()), 5)
                self.assertEqual(count(), 5)

                collapsed = search(collapse_virtual_paths=True)
                self.assertEqual(len(collapsed), 3)
                self.assertEqual(
                    count(collapse_virtual_paths=True),
                    len(collapsed),
                )
                self.assertEqual(
                    collapsed[0]["archive_path"],
                    "Dist/First.fbrb",
                )

                without_lods = search(hide_lod_variants=True)
                self.assertEqual(len(without_lods), 2)
                self.assertEqual(
                    count(hide_lod_variants=True),
                    len(without_lods),
                )
                self.assertTrue(
                    all(row["asset_type"] != "MeshData" for row in without_lods)
                )

                visible = search(
                    collapse_virtual_paths=True,
                    hide_lod_variants=True,
                )
                self.assertEqual(
                    [row["path"] for row in visible],
                    ["Objects/Vehicles/Air/Mi28/Mi28_Mesh.res"],
                )
                self.assertEqual(
                    count(
                        collapse_virtual_paths=True,
                        hide_lod_variants=True,
                    ),
                    len(visible),
                )
            finally:
                catalog.close()


class RepositoryTests(unittest.TestCase):
    def test_shader_candidates_skip_scanned_nonmatches(self):
        databases = (
            {
                "id": 1,
                "archive_path": "Dist/Preferred.fbrb",
                "shader_scanned": 1,
            },
            {
                "id": 2,
                "archive_path": "Dist/Matching.fbrb",
                "shader_scanned": 1,
            },
            {
                "id": 3,
                "archive_path": "Dist/Unknown.fbrb",
                "shader_scanned": 0,
            },
        )
        repository = object.__new__(AssetRepository)
        repository.catalog = SimpleNamespace(
            shader_database_assets=lambda: databases,
            shader_database_sources=lambda keys, partitions: (
                {
                    **databases[1],
                    "matching_materials": 1,
                },
            ),
        )

        candidates = repository.shader_database_candidates(
            ("Objects/Test/Shaders/Main",),
            ("Dist/Preferred.fbrb",),
            shader_partitions=("objects/test/shaders/main",),
        )

        self.assertEqual(
            [candidate["id"] for candidate in candidates],
            [2, 3],
        )

    def test_shader_candidates_put_snow_maps_last(self):
        # Snow maps name many materials after snow, other maps only a few.
        snow_materials = {1: 142, 2: 5, 3: 394, 4: 0}
        folders = {1: "mp_012", 2: "sp_005", 3: "sp_02", 4: "mp_001"}
        mesh = "Objects/Vehicles/Tank/Tank_Mesh.res"

        def candidates(copies, kind="PC_FOLDER", read=(1, 2)):
            read = list(read)
            databases = tuple(
                {
                    "id": number,
                    "archive_path": f"Dist/levels/{name}/level-00.fbrb",
                    "shader_scanned": number in read,
                }
                for number, name in folders.items()
            )
            repository = object.__new__(AssetRepository)
            repository.source = SimpleNamespace(kind=kind)
            repository.read_shader_database = (
                lambda number, material_keys: read.append(number)
            )
            repository.catalog = SimpleNamespace(
                shader_database_assets=lambda **_: databases,
                shader_database_sources=lambda *_: databases[:2],
                shader_database_recorded=lambda number: number in read,
                count_shader_materials=lambda number, text: snow_materials[
                    number
                ],
                assets_by_path=lambda path: [
                    {"archive_path": f"Dist/Levels/{name}/ingame-00.fbrb"}
                    for name in copies
                ],
            )
            found = repository.shader_database_candidates(
                ("Objects/Vehicles/Tank/Shaders/Tracks",),
                ("Dist/levels/mp_012/level-00.fbrb",),
                mesh,
            )
            return found, read

        found, read = candidates(("mp_012", "mp_common"))
        self.assertEqual(next(found)["id"], 2)
        # Unread databases are left alone until the caller needs them.
        self.assertEqual(read, [1, 2])
        self.assertEqual([item["id"] for item in found], [4, 1, 3])
        self.assertEqual(read, [1, 2, 3, 4])

        # A mesh that only snow maps have needs no other map.
        found, read = candidates(("MP_012", "sp_02"))
        self.assertEqual(next(found)["id"], 1)
        self.assertEqual(read, [1, 2, 3])

        # Nothing is known about snow on Battlefield 1943.
        found, read = candidates(("mp_common",), kind="XBOX360_STFS")
        self.assertEqual([item["id"] for item in found], [1, 2, 3, 4])
        self.assertEqual(read, [1, 2])

    def test_indexes_all_pending_archives_and_records_failures(self):
        repository = object.__new__(AssetRepository)
        repository.catalog = SimpleNamespace(
            unindexed_archives=lambda: (
                {"id": 1, "path": "Dist/Good.fbrb"},
                {"id": 2, "path": "Dist/Bad.fbrb"},
            ),
            set_archive_error=mock.Mock(),
        )
        indexed = []

        def index_archive(archive_id):
            indexed.append(archive_id)
            if archive_id == 2:
                raise OSError("synthetic extraction failure")
            return 1

        repository.index_archive = index_archive
        progress = []
        failures = repository.index_all_archives(
            lambda current, total, path: progress.append(
                (current, total, path)
            )
        )

        self.assertEqual(indexed, [1, 2])
        self.assertEqual(
            failures,
            [("Dist/Bad.fbrb", "synthetic extraction failure")],
        )
        repository.catalog.set_archive_error.assert_called_once_with(
            2,
            "synthetic extraction failure",
        )
        self.assertEqual(
            progress,
            [
                (1, 2, "Dist/Good.fbrb"),
                (2, 2, "Dist/Bad.fbrb"),
            ],
        )

    def test_archive_indexing_cancels_between_archives(self):
        repository = object.__new__(AssetRepository)
        repository.catalog = SimpleNamespace(
            unindexed_archives=lambda: (
                {"id": 1, "path": "Dist/First.fbrb"},
                {"id": 2, "path": "Dist/Second.fbrb"},
            ),
            set_archive_error=mock.Mock(),
        )
        indexed = []
        cancelled = [False]

        def progress(current, total, path):
            cancelled[0] = True

        repository.index_archive = lambda archive_id: indexed.append(
            archive_id
        )
        failures = repository.index_all_archives(
            progress,
            lambda: cancelled[0],
        )

        self.assertEqual(failures, [])
        self.assertEqual(indexed, [1])

    def test_indexes_only_requested_archive_paths(self):
        repository = object.__new__(AssetRepository)
        repository.catalog = SimpleNamespace(
            archive_by_path=lambda path: {
                "id": 1 if path == "Dist/Level.fbrb" else 2
            },
            set_archive_error=mock.Mock(),
        )
        indexed = []

        def index_archive_path(path):
            indexed.append(path)
            if path == "Dist/Common.fbrb":
                raise OSError("synthetic targeted failure")

        repository.index_archive_path = index_archive_path
        progress = []
        failures = repository.index_archive_paths(
            ("Dist/Level.fbrb", "Dist/Common.fbrb"),
            lambda current, total, path: progress.append(
                (current, total, path)
            ),
        )

        self.assertEqual(
            indexed,
            ["Dist/Level.fbrb", "Dist/Common.fbrb"],
        )
        self.assertEqual(
            failures,
            [("Dist/Common.fbrb", "synthetic targeted failure")],
        )
        repository.catalog.set_archive_error.assert_called_once_with(
            2,
            "synthetic targeted failure",
        )
        self.assertEqual(
            progress,
            [
                (1, 2, "Dist/Level.fbrb"),
                (2, 2, "Dist/Common.fbrb"),
            ],
        )

    def test_xdvdfs_to_fbrb_to_mesh_end_to_end(self):
        meshdata = make_meshdata(">")
        archive = make_fbrb("Objects/Test/Test_Mesh_lod0_data.res", "MeshData", meshdata)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / "disc.iso"
            make_xdvdfs_image(image, archive)
            repository = AssetRepository(str(image), root / "cache")
            try:
                failures = repository.scan()
                self.assertEqual(failures, [])
                self.assertIsNone(
                    repository.materialize_archive_payload("test.fbrb")
                )
                rows = repository.catalog.search_assets("MESH", "Test", 10, 0)
                self.assertEqual(len(rows), 1)
                asset, raw = repository.read_asset(rows[0]["id"])
                parsed = parse_meshdata(raw, asset["platform"])
                self.assertEqual(parsed.subsets[0].faces, ((0, 1, 2),))
                exact = repository.catalog.find_asset(
                    "objects/test/test_mesh_lod0_data.res",
                    ("test.fbrb",),
                )
                self.assertIsNotNone(exact)
                self.assertIsNone(
                    repository.catalog.find_asset(
                        "Objects/Test/Test_Mesh_lod0_data"
                    )
                )
                mesh_row = repository.catalog.find_mesh_data(
                    "Objects/Test/Test_Mesh"
                )
                self.assertEqual(
                    mesh_row["path"],
                    "Objects/Test/Test_Mesh_lod0_data.res",
                )
                path_asset, path_raw = repository.read_asset_path(
                    "OBJECTS/TEST/TEST_MESH_LOD0_DATA.RES"
                )
                self.assertEqual(path_asset["id"], asset["id"])
                self.assertEqual(path_raw, raw)
            finally:
                repository.close()

    def test_stfs_to_fbrb_to_mesh_end_to_end(self):
        meshdata = make_meshdata(">")
        archive = (
            make_fbrb(
                "Objects/Test/Test_Mesh_lod0_data.res",
                "MeshData",
                meshdata,
            )
            + b"\xA5" * 5000
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package_path = root / "5841097E"
            make_stfs_package(package_path, archive)

            package = StfsPackage(package_path)
            entry = package.find("DIST/XENON/TEST.FBRB")
            self.assertIsNotNone(entry)
            with package.open_file(entry) as stream:
                self.assertEqual(stream.read(), archive)

            repository = AssetRepository(str(package_path), root / "cache")
            try:
                self.assertEqual(repository.kind, "XBOX360_STFS")
                self.assertEqual(repository.scan(), [])
                rows = repository.catalog.search_assets("MESH", "Test", 10, 0)
                self.assertEqual(len(rows), 1)
                asset, raw = repository.read_asset(rows[0]["id"])
                parsed = parse_meshdata(raw, asset["platform"])
                self.assertEqual(parsed.subsets[0].faces, ((0, 1, 2),))
                self.assertEqual(asset["archive_path"], "dist/xenon/test.fbrb")
            finally:
                repository.close()

    def _installed_game(self, root):
        """An installed game with one patched and one unpatched shared level."""
        def archive(path, name, payload):
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(make_fbrb(name, "MeshData", payload))

        mesh = make_meshdata("<")
        shared = "Objects/Test/Shared_Mesh_lod0_data.res"
        levels = "Dist/win32/levels"
        archive(f"{levels}/mp_001/level-00.fbrb", shared, mesh)
        archive(
            f"{levels}/mp_001/terrain-00.fbrb",
            "Objects/Test/Terrain_Mesh_lod0_data.res",
            mesh,
        )
        archive(f"{levels}/mp_common/level-00.fbrb", shared, mesh)
        archive("Package/levels/mp_001/level-00.fbrb", shared, mesh + b"patch")
        (root / "Dist/win32/package.mft").write_bytes(
            b"Signature 00\r\nAuthorative\r\n\r\n"
            b"BundleSource game:levels/mp_001/level-00.fbrb\r\n"
            b"BundleTarget package:levels/mp_001/level-00.fbrb\r\n"
            b"BundleTarget game:levels/mp_001/level-00.fbrb\r\n"
            b"BundleTarget package:levels/mp_common/level-00.fbrb\r\n"
            b"BundleTarget game:levels/mp_common/level-00.fbrb\r\n"
        )
        return shared, mesh

    def test_bundle_manifest_keeps_load_order(self):
        manifest = parse_bundle_manifest(
            "Signature 00\r\n\r\n"
            "BundleSource game:levels/MP_001/level-00.fbrb\r\n"
            "BundleTarget package:levels/mp_001/level-00.fbrb\r\n"
            "BundleTarget game:levels/mp_001/level-00.fbrb\r\n\r\n"
            "BundleSource package:other-00.fbrb\r\n"
            "BundleTarget game:ignored-00.fbrb\r\n"
        )
        self.assertEqual(
            manifest,
            {
                "levels/mp_001/level-00.fbrb": (
                    "Package/levels/mp_001/level-00.fbrb",
                    "Dist/win32/levels/mp_001/level-00.fbrb",
                )
            },
        )

    def test_installed_folder_prefers_patched_archives(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "game"
            cache = Path(temporary) / "cache"
            shared, mesh = self._installed_game(root)

            def snapshot():
                return {
                    path: (path.stat().st_size, path.stat().st_mtime_ns)
                    for path in root.rglob("*")
                }

            before = snapshot()
            repository = AssetRepository(str(root / "Dist"), cache)
            try:
                self.assertEqual(repository.kind, "PC_FOLDER")
                self.assertEqual(repository.image_path, str(root.resolve()))
                repository.scan()
                self.assertEqual(
                    discover_pc_levels(
                        row["path"] for row in repository.catalog.archives()
                    ),
                    ("MP_001",),
                )
                paths = repository_level_archive_paths(repository, "MP_001")
                self.assertEqual(
                    paths,
                    (
                        "Package/levels/mp_001/level-00.fbrb",
                        "Dist/win32/levels/mp_001/level-00.fbrb",
                        "Dist/win32/levels/mp_001/terrain-00.fbrb",
                        "Dist/win32/levels/mp_common/level-00.fbrb",
                    ),
                )
                # Index the base archives first; the patch must still win.
                for path in reversed(paths):
                    repository.index_archive_path(path)
                _, raw = repository.read_asset_path(shared)
                self.assertEqual(raw, mesh + b"patch")
                rows = repository.catalog.search_assets(
                    "MESH", "Shared", 10, 0, collapse_virtual_paths=True
                )
                self.assertEqual(
                    [row["archive_path"] for row in rows], [paths[0]]
                )
                self.assertEqual(
                    repository_level_archive_paths(repository, "MP_404")[0],
                    "Dist/win32/levels/mp_404/level-00.fbrb",
                )
            finally:
                repository.close()
            self.assertEqual(snapshot(), before)

    def test_installed_folder_rejects_unsafe_or_changed_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "game"
            shared, _ = self._installed_game(root)
            with self.assertRaisesRegex(UnsupportedSourceError, "inside"):
                AssetRepository(str(root), root / "cache")
            self.assertFalse((root / "cache").exists())
            (Path(temporary) / "other").mkdir()
            with self.assertRaisesRegex(UnsupportedSourceError, "Dist/win32"):
                AssetRepository(
                    str(Path(temporary) / "other"), Path(temporary) / "cache"
                )

            fingerprint = folder_fingerprint(root)
            repository = AssetRepository(str(root), Path(temporary) / "cache")
            try:
                repository.scan()
                path = "Dist/win32/levels/mp_common/level-00.fbrb"
                with open(root / path, "ab") as stream:
                    stream.write(b"\0")
                with self.assertRaisesRegex(ExtractionError, "changed"):
                    repository.index_archive_path(path)
            finally:
                repository.close()
            self.assertNotEqual(folder_fingerprint(root), fingerprint)

    def test_zipped_xdvdfs_to_fbrb_to_mesh_end_to_end_and_reuses_cache(self):
        meshdata = make_meshdata(">")
        archive = make_fbrb(
            "Objects/Test/Test_Mesh_lod0_data.res",
            "MeshData",
            meshdata,
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / "disc.iso"
            make_xdvdfs_image(image, archive)
            zip_path = root / "xbox-bc2.zip"
            with zipfile.ZipFile(
                zip_path,
                "w",
                compression=zipfile.ZIP_DEFLATED,
            ) as source_zip:
                source_zip.write(image, "nested/disc.iso")
            expected_source_size = image.stat().st_size
            image.unlink()

            progress = []
            repository = AssetRepository(
                str(zip_path),
                root / "cache",
                source_progress=lambda current, total, label: progress.append(
                    (current, total, label)
                ),
            )
            try:
                self.assertEqual(repository.kind, "XBOX360_ISO")
                self.assertEqual(
                    progress[0],
                    (0, expected_source_size, "nested/disc.iso"),
                )
                self.assertEqual(
                    progress[-1],
                    (
                        expected_source_size,
                        expected_source_size,
                        "nested/disc.iso",
                    ),
                )
                self.assertEqual(repository.scan(), [])
                cached_source = Path(repository.source.image_path)
                self.assertTrue(cached_source.is_file())
                self.assertEqual(
                    cached_source.parent,
                    repository.source_cache / "sources",
                )
                rows = repository.catalog.search_assets("MESH", "Test", 10, 0)
                self.assertEqual(len(rows), 1)
            finally:
                repository.close()

            with mock.patch(
                "bc2_frostbite_importer.core.zip_source.zipfile.ZipFile.open",
                side_effect=AssertionError(
                    "cached ZIP source member was unexpectedly extracted again"
                ),
            ):
                repository = AssetRepository(str(zip_path), root / "cache")
                try:
                    self.assertFalse(repository.needs_scan())
                    asset, raw = repository.read_asset_path(
                        "Objects/Test/Test_Mesh_lod0_data.res"
                    )
                    parsed = parse_meshdata(raw, asset["platform"])
                    self.assertEqual(parsed.subsets[0].faces, ((0, 1, 2),))
                finally:
                    repository.close()

    def test_zip_source_preparation_cancels_without_partial_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / "disc.iso"
            make_xdvdfs_image(image, b"FbRB")
            zip_path = root / "xbox-bc2.zip"
            with zipfile.ZipFile(
                zip_path,
                "w",
                compression=zipfile.ZIP_DEFLATED,
            ) as source_zip:
                source_zip.write(image, "disc.iso")
            with self.assertRaisesRegex(ExtractionError, "cancelled"):
                AssetRepository(
                    str(zip_path),
                    root / "cache",
                    cancelled=lambda: True,
                )
            self.assertEqual(
                list((root / "cache").rglob("bc2-zip-*.tmp")),
                [],
            )
            self.assertEqual(list((root / "cache").rglob("*.iso")), [])

    def test_zipped_extensionless_stfs_to_fbrb_to_mesh_end_to_end(self):
        meshdata = make_meshdata(">")
        archive = make_fbrb(
            "Objects/Test/Test_Mesh_lod0_data.res",
            "MeshData",
            meshdata,
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package_path = root / "5841097E"
            make_stfs_package(package_path, archive)
            zip_path = root / "bf1943.zip"
            with zipfile.ZipFile(
                zip_path,
                "w",
                compression=zipfile.ZIP_DEFLATED,
            ) as source_zip:
                source_zip.write(
                    package_path,
                    "content/945CD965D6B2B2584A9C06CE16F38A075A6D390558",
                )
            package_path.unlink()

            repository = AssetRepository(str(zip_path), root / "cache")
            try:
                self.assertEqual(repository.kind, "XBOX360_STFS")
                self.assertEqual(repository.scan(), [])
                asset, raw = repository.read_asset_path(
                    "Objects/Test/Test_Mesh_lod0_data.res"
                )
                parsed = parse_meshdata(raw, asset["platform"])
                self.assertEqual(parsed.subsets[0].faces, ((0, 1, 2),))
            finally:
                repository.close()

    def test_zip_rejects_multiple_source_members(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            zip_path = root / "ambiguous.zip"
            with zipfile.ZipFile(zip_path, "w") as source_zip:
                source_zip.writestr("disc-one.iso", b"first")
                source_zip.writestr("disc-two.iso", b"second")
            with self.assertRaisesRegex(
                UnsupportedSourceError,
                "exactly one identifiable source member",
            ):
                AssetRepository(str(zip_path), root / "cache")

    def test_stfs_counts_hash_tables_at_group_boundaries(self):
        # Block 0xAA is the first to follow a level-1 table, and block 0x70E4
        # the first to follow a level-2 table.
        for block, physical in (
            (0, 1),
            (0xA9, 0xAA),
            (0xAA, 0xAD),
            (0xAB, 0xAE),
            (0x70E3, 0x718E),
            (0x70E4, 0x7192),
            (0x70E5, 0x7193),
        ):
            with self.subTest(block=block):
                self.assertEqual(stfs_physical_block(block), physical)
                self.assertEqual(
                    _data_block_offset(0xB000, block),
                    0xB000 + physical * 0x1000,
                )

    def test_extracted_assets_do_not_share_files_between_archives(self):
        path = "Terrains/Test/Test.Visual.res"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "game"
            contents = {
                "Dist/win32/levels/mp_001/level-00.fbrb": b"first archive ",
                "Dist/win32/levels/mp_002/level-00.fbrb": b"second archive",
            }
            for archive, payload in contents.items():
                target = root / archive
                target.parent.mkdir(parents=True)
                target.write_bytes(make_fbrb(path, "VisualTerrain", payload))
            repository = AssetRepository(str(root), Path(temporary) / "cache")
            try:
                repository.scan()
                self.assertEqual(repository.index_all_archives(), [])
                files = {}
                for archive, payload in contents.items():
                    asset = repository.catalog.find_asset(path, (archive,))
                    self.assertEqual(asset["archive_path"], archive)
                    _, extracted = repository.extract_asset(int(asset["id"]))
                    files[archive] = extracted
                    self.assertEqual(extracted.read_bytes(), payload)
                self.assertEqual(len(set(files.values())), 2)
                for archive, extracted in files.items():
                    self.assertEqual(
                        extracted.read_bytes(), contents[archive]
                    )
                # A chosen destination is written even when a file of the
                # same size is already there.
                chosen = Path(temporary) / "chosen.res"
                chosen.write_bytes(b"x" * len(payload))
                repository.extract_asset(int(asset["id"]), chosen)
                self.assertEqual(chosen.read_bytes(), payload)
            finally:
                repository.close()

    def test_damaged_gzip_data_does_not_stop_other_archives(self):
        path = "Objects/Test/Test_Mesh_lod0_data.res"
        mesh = make_meshdata("<")

        def damage(archive, start):
            # An invalid deflate block type right after the gzip header.
            return archive[: start + 10] + b"\xff" * 8 + archive[start + 18 :]

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "game"
            good = make_fbrb(path, "MeshData", mesh, compress_payload=True)
            payload_start = 8 + struct.unpack_from(">I", good, 4)[0]
            archives = {
                "mp_001": damage(good, 8),
                "mp_002": damage(good, payload_start),
                "mp_003": good,
            }
            for name, data in archives.items():
                target = root / f"Dist/win32/levels/{name}/level-00.fbrb"
                target.parent.mkdir(parents=True)
                target.write_bytes(data)
            repository = AssetRepository(str(root), Path(temporary) / "cache")
            try:
                repository.scan()
                failures = repository.index_all_archives()
                self.assertEqual(len(failures), 1)
                self.assertIn("mp_001", failures[0][0])
                self.assertIn("gzip", failures[0][1])
                broken = "Dist/win32/levels/mp_002/level-00.fbrb"
                asset = repository.catalog.find_asset(path, (broken,))
                self.assertEqual(asset["archive_path"], broken)
                with self.assertRaisesRegex(CorruptDataError, "gzip"):
                    repository.read_asset(int(asset["id"]))
                with self.assertRaisesRegex(CorruptDataError, "gzip"):
                    repository.extract_asset(int(asset["id"]))
                with self.assertRaisesRegex(CorruptDataError, "gzip"):
                    repository.materialize_archive_payload(broken)
                self.assertEqual(
                    list(repository.source_cache.rglob("*.payload*")), []
                )
                asset = repository.catalog.find_asset(
                    path, ("Dist/win32/levels/mp_003/level-00.fbrb",)
                )
                self.assertEqual(
                    repository.read_asset(int(asset["id"]))[1], mesh
                )
            finally:
                repository.close()

    def test_payload_checksum_is_checked_when_an_archive_is_unpacked(self):
        path = "Objects/Test/Test_Mesh_lod0_data.res"
        mesh = make_meshdata("<")
        good = make_fbrb(path, "MeshData", mesh, compress_payload=True)
        # The stream ends with its CRC-32 and its uncompressed length.
        damaged = {
            "mp_001": good[:-8] + bytes([good[-8] ^ 1]) + good[-7:],
            "mp_002": good[:-4] + bytes([good[-4] ^ 1]) + good[-3:],
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "game"
            for name, data in {**damaged, "mp_003": good}.items():
                target = root / f"Dist/win32/levels/{name}/level-00.fbrb"
                target.parent.mkdir(parents=True)
                target.write_bytes(data)
            repository = AssetRepository(str(root), Path(temporary) / "cache")
            try:
                repository.scan()
                for name in damaged:
                    with self.subTest(name=name), self.assertRaisesRegex(
                        CorruptDataError, f"{name}.*gzip"
                    ):
                        repository.materialize_archive_payload(
                            f"Dist/win32/levels/{name}/level-00.fbrb"
                        )
                self.assertEqual(
                    list(repository.source_cache.rglob("*.payload*")), []
                )
                payload = repository.materialize_archive_payload(
                    "Dist/win32/levels/mp_003/level-00.fbrb"
                )
                self.assertEqual(payload.read_bytes(), mesh)
            finally:
                repository.close()

    def test_a_second_window_keeps_the_archive_list_and_asset_numbers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "game"
            path = "Dist/win32/levels/mp_001/level-00.fbrb"
            target = root / path
            target.parent.mkdir(parents=True)
            target.write_bytes(make_fbrb("a.res", "MeshData", b"data"))
            cache = Path(temporary) / "cache"
            first = AssetRepository(str(root), cache)
            second = AssetRepository(str(root), cache)
            try:
                # Both windows saw an empty catalog before either scanned.
                self.assertTrue(first.needs_scan() and second.needs_scan())
                first.scan()
                first.index_archive_path(path)
                asset = first.catalog.find_asset("a.res")
                second.scan()
                self.assertFalse(second.needs_scan())
                archive = second.catalog.archive_by_path(path)
                with mock.patch.object(
                    second.source, "open_archive", side_effect=AssertionError
                ):
                    self.assertEqual(second.index_archive(archive["id"]), 1)
                # The second window may also have read the archive already.
                second.catalog.add_archive_assets(archive["id"], [], 0, False, 0)
                self.assertEqual(
                    tuple(second.catalog.find_asset("a.res")), tuple(asset)
                )
            finally:
                first.close()
                second.close()

    def test_an_interrupted_or_damaged_scan_can_be_repeated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "game"
            for name in ("mp_001", "mp_002"):
                target = root / f"Dist/win32/levels/{name}/level-00.fbrb"
                target.parent.mkdir(parents=True)
                target.write_bytes(make_fbrb("a.res", "MeshData", b"data"))
            cache = Path(temporary) / "cache"
            repository = AssetRepository(str(root), cache)
            try:
                with mock.patch.object(
                    repository.catalog,
                    "_insert_archive",
                    side_effect=(1, OSError("synthetic interruption")),
                ), self.assertRaisesRegex(OSError, "interruption"):
                    repository.scan()
                self.assertTrue(repository.needs_scan())
                repository.scan()
                self.assertFalse(repository.needs_scan())
                self.assertEqual(repository.catalog.archive_count(), 2)
                self.assertEqual(repository.index_all_archives(), [])
                catalog_path = repository.catalog.path
            finally:
                repository.close()

            catalog_path.write_bytes(b"not a database" * 400)
            with self.assertRaisesRegex(CorruptDataError, "Rebuild Catalog"):
                AssetRepository(str(root), cache)
            repository = AssetRepository(
                str(root), cache, rebuild_catalog=True
            )
            try:
                self.assertTrue(repository.needs_scan())
                repository.scan()
                self.assertEqual(repository.catalog.archive_count(), 2)
                self.assertEqual(repository.catalog.asset_count(), 0)
            finally:
                repository.close()

    @unittest.skipUnless(os.name == "nt", "needs expand.exe and makecab.exe")
    def test_extracts_cabinets_below_any_cache_folder_name(self):
        contents = make_fbrb("a.res", "MeshData", b"data")
        with tempfile.TemporaryDirectory() as temporary:
            build = Path(temporary) / "build"
            build.mkdir()
            (build / "first.bin").write_bytes(contents)
            (build / "second.bin").write_bytes(b"other")
            (build / "cabinet.ddf").write_text(
                ".Set CabinetNameTemplate=data.cab\n"
                ".Set DiskDirectoryTemplate=.\n"
                "first.bin\nsecond.bin\n",
                "ascii",
            )
            subprocess.run(
                ["makecab", "/F", "cabinet.ddf"],
                cwd=build,
                check=True,
                capture_output=True,
            )
            # Outside every Windows code page at once.
            source = object.__new__(PcIsoSource)
            source.cache_directory = Path(temporary) / "Кэш \u65e5\u672c \xe9"
            cabinet = source.cache_directory / "cabinets" / "data.cab"
            cabinet.parent.mkdir(parents=True)
            shutil.copy(build / "data.cab", cabinet)
            locator = {
                "cabinet": "data.cab",
                "cabinet_size": cabinet.stat().st_size,
                "cab_entry": "first.bin",
                "archive_size": len(contents),
            }
            with mock.patch.object(
                source, "_materialize_cabinet", return_value=cabinet
            ):
                extracted = source._materialize_archive(locator)
                self.assertEqual(extracted.read_bytes(), contents)

                extracted.unlink()
                cabinet.write_bytes(cabinet.read_bytes()[:-20])
                with self.assertRaisesRegex(
                    ExtractionError,
                    "(?s)could not extract first.bin: .*data.cab",
                ):
                    source._materialize_archive(locator)
            self.assertEqual(
                list(source.cache_directory.glob("bc2-cab-*")), []
            )

    @unittest.skipUnless(os.name == "nt", "needs the OEM code page")
    def test_reports_the_console_text_of_a_failed_cabinet(self):
        source = object.__new__(PcIsoSource)
        with tempfile.TemporaryDirectory() as temporary:
            source.cache_directory = Path(temporary)
            expand = Path(temporary) / "System32" / "expand.exe"
            expand.parent.mkdir()
            expand.touch()
            failed = subprocess.CompletedProcess(
                [], 1, stdout=b"Can't open C:\\Jos\x82\\data.cab\r\n", stderr=b""
            )
            with mock.patch.dict(
                os.environ, {"SystemRoot": temporary}
            ), mock.patch.object(
                source,
                "_materialize_cabinet",
                return_value=Path(temporary) / "cabinets" / "data.cab",
            ), mock.patch(
                "bc2_frostbite_importer.core.source.subprocess.run",
                return_value=failed,
            ), self.assertRaisesRegex(
                ExtractionError, r"Can't open C:\\Jos.+\\data\.cab$"
            ):
                source._materialize_archive(
                    {
                        "cabinet": "data.cab",
                        "cabinet_size": 1,
                        "cab_entry": "first.bin",
                        "archive_size": 1,
                    }
                )

    def test_failed_payload_write_is_not_reported_as_damaged_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "test.fbrb"
            archive.write_bytes(
                make_fbrb("a.res", "MeshData", b"data", compress_payload=True)
            )
            target = mock.Mock()
            target.write.side_effect = OSError(28, "No space left on device")
            with open(archive, "rb") as stream:
                info = read_fbrb(stream)
                with self.assertRaisesRegex(OSError, "No space left"):
                    copy_entry(stream, info, info.entries[0], target)

    def test_stfs_rejects_fragmented_multiblock_file(self):
        archive = b"FbRB" + b"\0" * 5000
        with tempfile.TemporaryDirectory() as temporary:
            package_path = Path(temporary) / "fragmented"
            make_stfs_package(
                package_path,
                archive,
                consecutive=False,
            )
            package = StfsPackage(package_path)
            entry = package.find("dist/xenon/test.fbrb")
            self.assertIsNotNone(entry)
            with self.assertRaisesRegex(
                UnsupportedSourceError,
                "Fragmented STFS files",
            ):
                package.open_file(entry)

    def test_materialized_compressed_payload_supports_direct_reads(self):
        meshdata = make_meshdata(">")
        archive = make_fbrb(
            "Objects/Test/Test_Mesh_lod0_data.res",
            "MeshData",
            meshdata,
            compress_payload=True,
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / "disc.iso"
            make_xdvdfs_image(image, archive)
            repository = AssetRepository(str(image), root / "cache")
            try:
                self.assertEqual(repository.scan(), [])
                payload_path = repository.materialize_archive_payload(
                    "test.fbrb"
                )
                self.assertIsNotNone(payload_path)
                self.assertEqual(payload_path.read_bytes(), meshdata)
                with mock.patch(
                    "bc2_frostbite_importer.core.fbrb.gzip.GzipFile",
                    side_effect=AssertionError(
                        "cached read unexpectedly inflated the archive"
                    ),
                ):
                    asset, raw = repository.read_asset_path(
                        "Objects/Test/Test_Mesh_lod0_data.res"
                    )
                    extracted_asset, extracted = repository.extract_asset(
                        int(asset["id"]),
                        root / "extracted.meshdata",
                    )
                self.assertEqual(raw, meshdata)
                self.assertEqual(extracted_asset["id"], asset["id"])
                self.assertEqual(extracted.read_bytes(), meshdata)
            finally:
                repository.close()

    def _repeated_read_repository(self, root):
        game = root / "game"
        target = game / "Dist/win32/levels/mp_001/level-00.fbrb"
        target.parent.mkdir(parents=True)
        target.write_bytes(
            make_fbrb_entries(
                (
                    ("Objects/First.dbx", "<non-resource>", b"a" * 100),
                    ("Objects/Second.dbx", "<non-resource>", b"b" * 200),
                    ("Objects/Last.dbx", "<non-resource>", b"c" * 700),
                ),
                compress_payload=True,
            )
        )
        repository = AssetRepository(str(game), root / "cache")
        repository.scan()
        self.assertEqual(repository.index_all_archives(), [])
        return repository

    def test_repeated_reads_unpack_an_archive_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = self._repeated_read_repository(Path(temporary))
            payloads = repository.source_cache / "payloads"
            try:
                # Three early reads stream 100 + 300 + 300 of 1,000 bytes.
                for name, expected in (
                    ("First", b"a" * 100),
                    ("Second", b"b" * 200),
                    ("Second", b"b" * 200),
                ):
                    _, raw = repository.read_asset_path(f"Objects/{name}.dbx")
                    self.assertEqual(raw, expected)
                    self.assertFalse(payloads.exists())
                # One more would pass the cost of unpacking everything.
                asset, raw = repository.read_asset_path("Objects/Second.dbx")
                self.assertEqual(raw, b"b" * 200)
                (payload,) = payloads.iterdir()
                self.assertEqual(payload.stat().st_size, 1000)
                with mock.patch(
                    "bc2_frostbite_importer.core.fbrb.gzip.GzipFile",
                    side_effect=AssertionError("the archive was inflated"),
                ):
                    _, raw = repository.read_asset_path("Objects/Last.dbx")
                    _, path = repository.extract_asset(int(asset["id"]))
                self.assertEqual(raw, b"c" * 700)
                self.assertEqual(path.read_bytes(), b"b" * 200)
            finally:
                repository.close()

    def test_extracting_the_end_of_an_archive_unpacks_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = self._repeated_read_repository(Path(temporary))
            try:
                asset = repository.catalog.find_asset("Objects/Last.dbx")
                _, path = repository.extract_asset(int(asset["id"]))
                self.assertEqual(path.read_bytes(), b"c" * 700)
                (payload,) = (repository.source_cache / "payloads").iterdir()
                self.assertEqual(payload.stat().st_size, 1000)
            finally:
                repository.close()

    def test_an_asset_is_streamed_when_its_archive_cannot_be_unpacked(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = self._repeated_read_repository(Path(temporary))
            try:
                for error in (
                    OSError(errno.ENOSPC, "No space left on device"),
                    CorruptDataError("Invalid FbRB payload gzip stream"),
                ):
                    with (
                        self.subTest(error=error),
                        mock.patch.object(
                            repository,
                            "_materialize_payload",
                            side_effect=error,
                        ) as unpack,
                    ):
                        asset, raw = repository.read_asset_path(
                            "Objects/Last.dbx"
                        )
                        self.assertEqual(raw, b"c" * 700)
                        _, path = repository.extract_asset(
                            int(asset["id"]), Path(temporary) / "last.dbx"
                        )
                        self.assertEqual(path.read_bytes(), b"c" * 700)
                        self.assertEqual(unpack.call_count, 2)
                # A size limit is checked before anything is unpacked.
                with self.assertRaisesRegex(CorruptDataError, "too large"):
                    repository.read_asset_path("Objects/Last.dbx", max_size=10)
                self.assertFalse(
                    (repository.source_cache / "payloads").exists()
                )
            finally:
                repository.close()


if __name__ == "__main__":
    unittest.main()
