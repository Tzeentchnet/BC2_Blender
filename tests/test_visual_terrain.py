# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import struct
import unittest
from dataclasses import replace

from bc2_frostbite_importer.core.errors import CorruptDataError
from bc2_frostbite_importer.core.shaderdb import (
    ShaderConstant,
    ShaderSampler,
    ShaderVertexField,
    ShaderVertexLayout,
)
from bc2_frostbite_importer.core.shadergraph import (
    ExpressionGraph,
    address_modes,
    decal_surface,
    is_lit_object_program,
    is_lit_program,
    object_surface,
    terrain_surface,
    texture_mappings,
)
from bc2_frostbite_importer.core.texture import (
    TextureAsset,
    convert_texture,
    create_rgba_dds,
    luminance_pixels,
)
from bc2_frostbite_importer.core.visualterrain import (
    build_layer_masks,
    combination_indices,
    parse_visual_terrain,
)
from test_core import _dxbc_container, _dxbc_immediate, _dxbc_operand

try:
    import numpy as np
except ImportError:
    np = None

SLOT = 4
PITCH = SLOT + 2


def text(value: str) -> bytes:
    return value.encode("latin-1") + b"\0"


def make_decal_mesh(
    shader: str, *, index: int = 2, endian: str = "<"
) -> bytes:
    vertices = b"".join(
        struct.pack(endian + "5f4e", x, 5.0, z, u, v, 0.0, 0.0, 0.0, opacity)
        for x, z, u, v, opacity in (
            (0, 0, 0, 0, 1), (4, 0, 1, 0, 1), (4, 8, 1, 2, 0.5)
        )
    )
    return (
        struct.pack(endian + "I", 1)
        + text(shader) + text("second") + text("")
        + struct.pack(endian + "II6fI", 0, 1, 0, 5, 0, 4, 5, 8, 3)
        + struct.pack(endian + "III", 3, len(vertices), 3)
        + vertices
        + struct.pack(endian + "3I", 0, 1, index)
    )


def make_layer_tile(
    bounds, *, slots, scales, combinations, grid=2, name="hf0", endian="<"
) -> bytes:
    cells = grid * grid
    return (
        struct.pack(endian + "6f", *bounds)
        + struct.pack(endian + "5I", PITCH, 1, 2, 1, grid)
        + struct.pack(f"{endian}{cells * 4}H", *slots)
        + bytes(scales)
        + struct.pack(endian + "I", grid)
        + bytes(combinations)
        + text(name)
        + text("Terrains/Test/Test.MaskTileAtlas")
    )


def make_visual_terrain(*, endian: str = "<", **decal_options) -> bytes:
    """Two tiles: one with a decal and masked layers, one with neither."""
    empty = bytes(16)
    decal = make_decal_mesh(
        "Terrains/Test/Shaders/Road", endian=endian, **decal_options
    )
    undergrowth = (
        text("mesh") + text("b") + text("c")
        + struct.pack(endian + "12f", *range(12)) + b"\1\2"
    )
    combinations = (
        struct.pack(endian + "I", 2)
        + text("Terrains/Test/base") + text("")
        + struct.pack(endian + "III", 1, 0, 0)
        + text("Terrains/Test/base_rock") + text("grass")
        + struct.pack(endian + "III", 2, 1, 1)
        + struct.pack(endian + "I", 1) + undergrowth
    )
    # Slot 1 covers all four cells of the first tile; the last cell has no
    # masked layer and its slot must be ignored.
    first = make_layer_tile(
        (0, 0, 0, 16, 100, 16),
        slots=(1, 0, 0, 0) * 4,
        scales=(2, 0, 0, 0) * 4,
        combinations=(1, 1, 1, 0),
        endian=endian,
    )
    second = make_layer_tile(
        (16, 0, 0, 32, 100, 16),
        slots=(0,) * 16,
        scales=(0,) * 16,
        combinations=(0,) * 4,
        name="hf1",
        endian=endian,
    )
    return (
        struct.pack(endian + "I", 2)
        + (decal + empty) * 2
        + combinations
        + struct.pack(endian + "I", 2) + first + second
    )


class VisualTerrainTests(unittest.TestCase):
    def test_parses_decals_combinations_and_tiles(self):
        terrain = parse_visual_terrain(make_visual_terrain())
        mesh, empty = terrain.decal_meshes
        self.assertIsNone(empty)
        self.assertEqual(terrain.coarse_decal_meshes[0], mesh)
        self.assertEqual(mesh.sections[0].shader, "Terrains/Test/Shaders/Road")
        self.assertEqual(mesh.sections[0].flag, 3)
        self.assertEqual(mesh.positions[2], (4.0, 5.0, 8.0))
        self.assertEqual(mesh.uvs[2], (1.0, 2.0))
        self.assertEqual([color[3] for color in mesh.colors], [1, 1, 0.5])
        combination = terrain.combinations[1]
        self.assertEqual(combination.masked_layer_count, 1)
        item = combination.undergrowth[0][0]
        self.assertEqual((item.mesh, item.tail), ("mesh", b"\1\2"))
        self.assertEqual(terrain.tiles[1].heightfield, "hf1")

    def test_reads_the_same_records_in_console_byte_order(self):
        console = make_visual_terrain(endian=">")
        self.assertEqual(
            parse_visual_terrain(console, "xbox360"),
            parse_visual_terrain(make_visual_terrain(), "pc"),
        )
        for platform in ("pc", "ps3"):
            with self.subTest(platform=platform):
                with self.assertRaises(CorruptDataError):
                    parse_visual_terrain(console, platform)

    def test_rejects_damaged_records(self):
        data = make_visual_terrain()
        for broken in (data[:-1], data + b"\0", make_visual_terrain(index=3)):
            with self.subTest(size=len(broken)):
                with self.assertRaises(CorruptDataError):
                    parse_visual_terrain(broken)

    @unittest.skipIf(np is None, "NumPy is not installed")
    def test_unpacks_mask_slots_into_world_order(self):
        terrain = parse_visual_terrain(make_visual_terrain())
        atlas = np.full((PITCH, PITCH * 2), 255, dtype=np.uint8)
        slot = np.arange(SLOT * SLOT, dtype=np.uint8).reshape(SLOT, SLOT)
        atlas[1:-1, PITCH + 1 : -1] = slot
        masks = build_layer_masks(
            terrain, atlas.tobytes(), PITCH * 2, PITCH
        )
        # The tile without masks adds nothing. A slot shared by 2 x 2 cells
        # leaves two pixels for each cell.
        self.assertEqual(list(masks), [8.0])
        result = masks[8.0]
        self.assertEqual(
            (result.min_x, result.min_z, result.cell_pixels), (0, 0, 2)
        )
        self.assertEqual((result.width, result.height), (4, 4))
        pixels = np.frombuffer(result.pixels, np.uint8).reshape(4, 4, 4)
        expected = slot.copy()
        expected[2:, 2:] = 0
        np.testing.assert_array_equal(pixels[:, :, 2], expected)
        self.assertFalse(pixels[:, :, (0, 1, 3)].any())

        combinations = combination_indices(
            terrain.tiles[0], [1, 15, 1, 15, 99], [1, 1, 15, 15, 99]
        )
        self.assertEqual(combinations.tolist(), [1, 1, 1, 0, 0])

    @staticmethod
    def texture(format_name, width, height, payload):
        return TextureAsset(
            width, height, 1, 0, format_name, bytes(128) + payload
        )

    @unittest.skipIf(np is None, "NumPy is not installed")
    def test_decodes_one_channel_mask_atlases(self):
        # Eight steps from 210 down to 0 in the first block; the second has
        # six from 0 up to 250, and then black and white.
        def block(first, second, codes):
            bits = sum(code << 3 * index for index, code in enumerate(codes))
            return bytes((first, second)) + bits.to_bytes(6, "little")

        codes = (0, 2, 3, 4, 5, 6, 7, 1) * 2
        payload = block(210, 0, codes) + block(0, 250, codes)
        pixels = luminance_pixels(self.texture("BC4", 8, 4, payload))
        self.assertEqual(
            [list(pixels[start : start + 4]) for start in (0, 8, 4, 12)],
            [
                [210, 180, 150, 120], [90, 60, 30, 0],
                [0, 50, 100, 150], [200, 0, 255, 250],
            ],
        )
        self.assertEqual(
            luminance_pixels(self.texture("L8", 2, 1, b"\1\2\3")), b"\1\2"
        )
        for format_name, broken in (("BC4", payload[:-1]), ("DXT1", payload)):
            with self.subTest(format=format_name):
                with self.assertRaises(CorruptDataError):
                    luminance_pixels(self.texture(format_name, 8, 4, broken))

    @unittest.skipIf(np is None, "NumPy is not installed")
    def test_filters_mask_slots_across_their_border(self):
        terrain = parse_visual_terrain(make_visual_terrain())
        tile = terrain.tiles[0]
        # One cell with a full slot sets the density; the others upsample.
        object.__setattr__(
            tile, "cells_per_slot", bytes((1, 0, 0, 0) + (2, 0, 0, 0) * 3)
        )
        atlas = np.zeros((PITCH, PITCH * 2), dtype=np.uint8)
        atlas[:, PITCH:] = np.arange(PITCH, dtype=np.uint8) * 40
        masks = build_layer_masks(
            terrain, atlas.tobytes(), PITCH * 2, PITCH
        )[8.0]
        pixels = np.frombuffer(masks.pixels, np.uint8).reshape(8, 8, 4)
        self.assertEqual(pixels[0, :4, 2].tolist(), [40, 80, 120, 160])
        self.assertEqual(pixels[0, 4:, 2].tolist(), [110, 130, 150, 170])


def rdef(textures: dict[str, int], constants: dict[str, tuple[int, int]]):
    """Resource definitions with named textures and one constant buffer.

    Textures whose name ends in "Cube" are cube maps.
    """
    names = bytearray()
    bindings = [(name, 2, register) for name, register in textures.items()]
    if constants:
        bindings.append(("$Globals", 0, 0))
    base = 28 + len(bindings) * 32 + 24 + len(constants) * 40

    def name_offset(value: str) -> int:
        offset = base + len(names)
        names.extend(text(value))
        return offset

    body = bytearray()
    for name, kind, register in bindings:
        dimension = 9 if name.endswith("Cube") else 4
        body.extend(
            struct.pack(
                "<8I", name_offset(name), kind, 5, dimension, 0, register, 1, 0
            )
        )
    buffer_offset = 28 + len(body)
    body.extend(
        struct.pack(
            "<6I",
            name_offset("$Globals"),
            len(constants),
            buffer_offset + 24,
            0,
            0,
            0,
        )
    )
    for name, (element, count) in constants.items():
        body.extend(
            struct.pack(
                "<10I", name_offset(name), element * 16, count * 16, *(0,) * 7
            )
        )
    header = struct.pack(
        "<7I",
        int(bool(constants)),
        buffer_offset,
        len(bindings),
        28,
        0x500,
        0,
        0,
    )
    return header + bytes(body) + bytes(names)


def signature(*registers: tuple[int, int]) -> bytes:
    """TEXCOORD parameters as (semantic index, register) pairs."""
    name_offset = 8 + 24 * len(registers)
    return (
        struct.pack("<II", len(registers), 8)
        + b"".join(
            struct.pack("<5IBBH", name_offset, index, 0, 3, register, 15, 15, 0)
            for index, register in registers
        )
        + text("TEXCOORD")
    )


def program(instructions, *, inputs, outputs=(), resources=None) -> bytes:
    code = [
        opcode
        | (0x2000 if saturate else 0)
        | (1 + sum(map(len, operands))) << 24
        if part == 0
        else token
        for opcode, saturate, operands in instructions
        for part, token in enumerate(
            (0, *(token for operand in operands for token in operand))
        )
    ]
    shader = struct.pack(
        f"<{len(code) + 2}I", 0x00010050, len(code) + 2, *code
    )
    return _dxbc_container(
        (
            (b"RDEF", resources or rdef({}, {})),
            (b"ISGN", signature(*inputs)),
            (b"OSGN", signature(*outputs)),
            (b"SHEX", shader),
        )
    )


ADD, AND, DP3, ELSE, ENDIF, IF = 0, 1, 16, 18, 21, 31
ITOF, LT, MAD, MOV, MUL, RET, SAMPLE = 43, 49, 50, 54, 56, 62, 69
EXP, LOG, MAX, RSQ = 25, 47, 52, 68
IF_NONZERO = IF | 1 << 18
IEQ, SWAPC = 32, 142
DISCARD_NONZERO = 13 | 1 << 18


def op(opcode, *operands, saturate=False):
    return opcode, saturate, operands


def temp(register, mask=None, swizzle=None, modifier=0):
    return _dxbc_operand(
        0, register, mask=mask, swizzle=swizzle, modifier=modifier
    )


def source(register, swizzle=(0, 1, 2, 3), modifier=0):
    return _dxbc_operand(1, register, swizzle=swizzle, modifier=modifier)


def output(register, mask):
    return _dxbc_operand(2, register, mask=mask)


def buffer(element, swizzle=(0, 1, 2, 3)):
    token = 2 | 1 << 2 | 8 << 12 | 2 << 20
    for component, value in enumerate(swizzle):
        token |= value << (4 + component * 2)
    return token, 0, element


def sample(target, coordinate, register, swizzle=(0, 1, 2, 3)):
    return op(
        SAMPLE,
        target,
        coordinate,
        _dxbc_operand(7, register, swizzle=swizzle),
        _dxbc_operand(6, 0, mask=0),
    )


class TerrainShaderTests(unittest.TestCase):
    LIGHT = {
        "outdoorLightTopColor": (0, 1),
        "outdoorLightKeyColor": (1, 1),
        "constants": (2, 2),
    }

    def test_recovers_decal_color_and_opacity(self):
        vertex = program(
            [
                op(MOV, output(1, 0xF), source(2)),
                op(MOV, output(2, 0x3), source(1)),
                op(MOV, output(3, 0x7), source(0)),
                op(RET),
            ],
            inputs=((0, 0), (1, 1), (2, 2)),
            outputs=((0, 1), (1, 2), (2, 3)),
        )
        pixel = program(
            [
                # Road texture at UV * (2, 0.25), detail at world X/Z * 0.5.
                op(MUL, temp(0, 0x3), source(2), _dxbc_immediate(2.0, 0.25)),
                sample(temp(1, 0xF), temp(0), 4, (2, 1, 0, 3)),
                op(MUL, temp(0, 0x3), source(3, (0, 2, 2, 2)),
                   _dxbc_immediate(0.5, 0.5)),
                sample(temp(2, 0xF), temp(0), 1),
                op(MUL, temp(1, 0x7), temp(1), temp(2, swizzle=(0,) * 4)),
                # Top light is white and the key light is off.
                op(MUL, temp(3, 0x7), temp(1), buffer(1)),
                op(MAD, temp(1, 0x7), temp(1), buffer(0), temp(3)),
                # Runtime masks are neutral.
                sample(temp(4, 0x1), temp(0), 5),
                op(ADD, temp(4, 0x1), temp(4, modifier=1),
                   _dxbc_immediate(1.0)),
                op(MUL, temp(4, 0x1), temp(4), source(1, (3,) * 4),
                   saturate=True),
                op(MUL, output(0, 0x7), temp(1), temp(4, swizzle=(0,) * 4)),
                op(MOV, output(0, 0x8), temp(4, swizzle=(0,) * 4)),
                op(RET),
            ],
            inputs=((0, 1), (1, 2), (2, 3)),
            resources=rdef(
                {
                    "texture_Detail": 1,
                    "texture_Road": 4,
                    "texture_dynamicMaskTileMap": 5,
                },
                self.LIGHT,
            ),
        )
        self.assertTrue(is_lit_program(pixel))
        surface = decal_surface(vertex, pixel, {0: 0, 1: 12, 2: 20})
        self.assertEqual(repr(surface.alpha), "min(max(vertex(3), 0), 1)")
        detail = "texture(1, 0, mul(position(0), 0.5), mul(position(2), 0.5))"
        self.assertEqual(
            [repr(channel) for channel in surface.color],
            [
                f"mul(texture(4, {channel}, mul(uv(0), 2), "
                f"mul(uv(1), 0.25)), {detail})"
                for channel in (2, 1, 0)
            ],
        )
        with self.assertRaisesRegex(CorruptDataError, "unknown field"):
            decal_surface(vertex, pixel, {0: 0, 1: 12, 2: 24})

    def test_recovers_terrain_layers_masks_and_slope(self):
        vertex = program(
            [
                op(ITOF, temp(0, 0x5), source(0, (0, 0, 1, 1))),
                op(MAD, output(2, 0x3), temp(0, swizzle=(0, 2, 2, 2)),
                   buffer(4), buffer(4, (2, 3, 3, 3))),
                op(MOV, output(1, 0xF), source(1)),
                op(RET),
            ],
            inputs=((0, 0), (1, 1)),
            outputs=((0, 1), (1, 2)),
            resources=rdef({}, {"constants": (2, 3)}),
        )
        pixel = program(
            [
                # Height left minus height right, times the slope scale.
                op(MAD, temp(0, 0x3), buffer(3, (0,) * 4),
                   _dxbc_immediate(-1.0, 0.0), source(2)),
                sample(temp(2, 0x1), temp(0), 0),
                op(MAD, temp(0, 0x3), buffer(3, (0,) * 4),
                   _dxbc_immediate(1.0, 0.0), source(2)),
                sample(temp(3, 0x1), temp(0), 0),
                op(ADD, temp(2, 0x1), temp(2), temp(3, modifier=1)),
                op(MUL, temp(2, 0x1), temp(2), buffer(3, (1, 1, 1, 1))),
                # Second mask slot chooses between two flat layers.
                sample(temp(4, 0x1), source(1, (2, 3, 3, 3)), 1),
                op(LT, temp(4, 0x2), _dxbc_immediate(0.25, 0.25),
                   temp(4, swizzle=(0,) * 4)),
                op(IF_NONZERO, temp(4, swizzle=(1,) * 4)),
                op(MOV, temp(6, 0x1), temp(2)),
                op(ELSE),
                op(MOV, temp(6, 0x1), _dxbc_immediate(0.75)),
                op(ENDIF),
                op(AND, temp(6, 0x2), temp(4), _dxbc_immediate(1, 1)),
                op(MUL, output(0, 0x7), temp(6, swizzle=(0, 1, 0, 0)),
                   buffer(0)),
                op(MOV, output(0, 0x8), _dxbc_immediate(1, 1, 1, 1)),
                op(RET),
            ],
            inputs=((0, 1), (1, 2)),
            resources=rdef(
                {"texture_heightmap": 0, "texture_maskTileMap": 1}, self.LIGHT
            ),
        )
        spacing = ShaderConstant(
            "heightmapPixelSizeAndAspect", 1, 2, (1.0, 1.0, 0.0, 0.0)
        )
        surface = terrain_surface(vertex, pixel, (spacing,))
        self.assertEqual(repr(surface.alpha), "1")
        self.assertEqual(
            repr(surface.color[0]),
            "select(lt(0.25, mask(1)), "
            "add(mul(slope(0), -1), mul(slope(0), -1)), 0.75)",
        )
        self.assertEqual(
            repr(surface.color[1]), "select(lt(0.25, mask(1)), 1, 0)"
        )
        self.assertIs(surface.color[0], surface.color[2])
        # The order of the constants differs, so their names must match.
        for constants in (
            (),
            (replace(spacing, element=0),),
            (replace(spacing, name="somethingElse"),),
        ):
            with self.subTest(constants=constants):
                with self.assertRaises(CorruptDataError):
                    terrain_surface(vertex, pixel, constants)

    def test_reads_the_zero_that_compilers_write(self):
        graph = ExpressionGraph()
        value = graph.node("input", 0, 0)
        magnitude = graph.maximum(value, graph.negate(value))
        self.assertIs(
            graph.less(graph.zero, graph.negate(magnitude)), graph.zero
        )
        for other in (magnitude, graph.negate(value)):
            self.assertEqual(graph.less(graph.zero, other).op, "lt")


class ObjectShaderTests(unittest.TestCase):
    LAYOUT = ShaderVertexLayout(
        b"",
        32,
        0,
        (
            ShaderVertexField(263, 0, 6, 0, (0, 1, 2)),
            ShaderVertexField(1032, 8, 8, 1, (0, 1, 2, 3)),
            ShaderVertexField(6, 24, 4, 2, (0, 1)),
            ShaderVertexField(6, 28, 4, 2, (2, 3)),
            ShaderVertexField(1, 32, 4, 3, (0,)),
            ShaderVertexField(8, 36, 8, 4, (0, 1, 2, 3)),
            ShaderVertexField(4, 44, 16, 5, (0, 1, 2, 3)),
        ),
    )
    VERTEX = program(
        [
            *(op(MOV, output(index + 1, 0xF), source(index))
              for index in range(6)),
            op(RET),
        ],
        inputs=tuple((index, index) for index in range(6)),
        outputs=tuple((index, index + 1) for index in range(6)),
    )

    def pixel(self, *instructions):
        return program(
            [*instructions, op(RET)],
            inputs=tuple((index, index + 1) for index in range(6)),
            resources=rdef(
                {"texture_A": 1, "texture_B": 2, "texture_Cube": 3},
                {
                    "outdoorLightTopColor": (0, 1),
                    "cameraPos": (1, 1),
                    "outdoorLightDir": (2, 1),
                },
            ),
        )

    def color(self, pixel, transparent=False):
        surface = object_surface(
            self.VERTEX, pixel, self.LAYOUT, transparent=transparent
        )
        return [repr(channel) for channel in surface.color]

    def test_recovers_masked_layers_without_view_or_opacity(self):
        pixel = self.pixel(
            # A at the second UV pair, B projected from above.
            sample(temp(1, 0xF), source(3, (2, 3, 3, 3)), 1),
            op(MUL, temp(0, 0x3), source(1, (0, 2, 2, 2)),
               _dxbc_immediate(0.5, 0.5)),
            sample(temp(2, 0xF), temp(0), 2),
            op(MUL, temp(3, 0x7), temp(1, swizzle=(2,) * 4), temp(2)),
            op(MUL, temp(3, 0x7), temp(3), buffer(0)),
            # The usual alpha test: discard when not (0.5 < alpha).
            op(LT, temp(4, 0x1), _dxbc_immediate(0.5),
               temp(1, swizzle=(3,) * 4)),
            op(IEQ, temp(4, 0x1), temp(4), _dxbc_immediate(0.0)),
            op(DISCARD_NONZERO, temp(4, swizzle=(0,) * 4)),
            # Darken by the angle between view and normal.
            op(ADD, temp(5, 0x7), source(1, modifier=1), buffer(1)),
            op(DP3, temp(5, 0x1), temp(5), source(2)),
            op(MUL, temp(3, 0x7), temp(3), temp(5, swizzle=(0,) * 4)),
            op(MUL, output(0, 0x7), temp(3), temp(1, swizzle=(3,) * 4)),
            op(MOV, output(0, 0x8), temp(1)),
        )
        self.assertTrue(is_lit_object_program(self.VERTEX, pixel))
        self.assertFalse(is_lit_object_program(self.VERTEX, self.VERTEX))
        mask = "texture(1, 2, mesh_uv(28, 0), mesh_uv(28, 1))"
        alpha = "texture(1, 3, mesh_uv(28, 0), mesh_uv(28, 1))"
        layers = [
            f"mul({mask}, texture(2, {channel}, mul(position(0), 0.5), "
            "mul(position(2), 0.5)))"
            for channel in range(3)
        ]
        self.assertEqual(
            self.color(pixel), [f"mul({layer}, {alpha})" for layer in layers]
        )
        self.assertEqual(self.color(pixel, transparent=True), layers)

    def test_keeps_a_normal_that_chooses_the_layer(self):
        pixel = self.pixel(
            sample(temp(1, 0x7), source(3), 1),
            sample(temp(2, 0x7), source(3), 2),
            op(LT, temp(3, 0x1), _dxbc_immediate(0.5), source(2, (1,) * 4)),
            op(SWAPC, temp(4, 0x7), temp(5, 0x7), temp(3, swizzle=(0,) * 4),
               temp(1), temp(2)),
            op(MOV, output(0, 0x7), temp(4)),
        )
        uv = "mesh_uv(24, 0), mesh_uv(24, 1)"
        self.assertEqual(
            self.color(pixel)[0],
            "select(lt(0.5, normal(1)), "
            f"texture(2, 0, {uv}), texture(1, 0, {uv}))",
        )

    def test_reads_vertex_values(self):
        pixel = self.pixel(
            sample(temp(1, 0xF), source(3), 1),
            op(MUL, temp(1, 0x7), temp(1), source(5, (0, 1, 3, 3))),
            op(MUL, output(0, 0x7), temp(1), source(6, (3,) * 4)),
        )
        self.assertEqual(
            self.color(pixel),
            [
                f"mul(mul(texture(1, {channel}, mesh_uv(24, 0), "
                f"mesh_uv(24, 1)), mesh_value(36, 8, {lane})), "
                "mesh_value(44, 4, 3))"
                for channel, lane in ((0, 0), (1, 1), (2, 3))
            ],
        )

    def test_leaves_out_highlights_and_reflections(self):
        def highlight(direction):
            # max(dot(normal, direction), 0) ** 8, only on the lit side.
            return (
                op(DP3, temp(3, 0x1), source(2), direction),
                op(MAX, temp(3, 0x1), temp(3), _dxbc_immediate(0.0)),
                op(LOG, temp(3, 0x1), temp(3)),
                op(MUL, temp(3, 0x1), temp(3), _dxbc_immediate(8.0)),
                op(EXP, temp(3, 0x1), temp(3)),
                op(DP3, temp(4, 0x1), source(2), buffer(2)),
                op(LT, temp(4, 0x1), _dxbc_immediate(0.0), temp(4)),
                op(AND, temp(3, 0x1), temp(4), temp(3)),
            )

        add = (
            sample(temp(5, 0xF), source(3), 1),
            op(MAD, output(0, 0x7), temp(3, swizzle=(0,) * 4),
               temp(5, swizzle=(3,) * 4), temp(5)),
        )
        half_vector = (
            op(ADD, temp(2, 0x7), source(1, modifier=1), buffer(1)),
            op(ADD, temp(2, 0x7), temp(2), buffer(2)),
            op(DP3, temp(2, 0x8), temp(2), temp(2)),
            op(RSQ, temp(2, 0x8), temp(2, swizzle=(3,) * 4)),
            op(MUL, temp(2, 0x7), temp(2), temp(2, swizzle=(3,) * 4)),
        )
        reflection = (
            sample(temp(3, 0x7), source(2), 3),
            sample(temp(5, 0xF), source(3), 1),
            op(MAD, output(0, 0x7), temp(3), temp(5, swizzle=(3,) * 4),
               temp(5)),
        )
        plain = [
            f"texture(1, {channel}, mesh_uv(24, 0), mesh_uv(24, 1))"
            for channel in range(3)
        ]
        for name, instructions in (
            ("sun", (*highlight(buffer(2)), *add)),
            ("half vector", (*half_vector, *highlight(temp(2)), *add)),
            ("cube map", reflection),
        ):
            with self.subTest(name=name):
                surface = object_surface(
                    self.VERTEX, self.pixel(*instructions), self.LAYOUT,
                    transparent=False,
                )
                self.assertEqual(list(map(repr, surface.color)), plain)
                self.assertFalse(surface.matte)

    def test_diffuse_light_alone_leaves_a_surface_matte(self):
        pixel = self.pixel(
            sample(temp(1, 0x7), source(3), 1),
            op(DP3, temp(2, 0x1), source(2), buffer(2), saturate=True),
            op(MUL, temp(2, 0x7), temp(2, swizzle=(0,) * 4), buffer(1)),
            op(ADD, temp(2, 0x7), temp(2), buffer(0)),
            op(MUL, output(0, 0x7), temp(1), temp(2)),
        )
        surface = object_surface(
            self.VERTEX, pixel, self.LAYOUT, transparent=False
        )
        self.assertTrue(surface.matte)

    def test_rejects_a_layer_chosen_by_the_sun(self):
        pixel = self.pixel(
            sample(temp(1, 0x7), source(3), 1),
            sample(temp(2, 0x7), source(3), 2),
            op(LT, temp(3, 0x1), _dxbc_immediate(0.5), buffer(2)),
            op(SWAPC, output(0, 0x7), temp(5, 0x7),
               temp(3, swizzle=(0,) * 4), temp(1), temp(2)),
        )
        surface = object_surface(
            self.VERTEX, pixel, self.LAYOUT, transparent=False
        )
        self.assertIsNone(surface.color)
        self.assertIn("sun direction", surface.problem)

    def test_places_shown_parts_with_identity_bones(self):
        vertex = program(
            [
                op(LT, temp(0, 0x1), _dxbc_immediate(0.0), buffer(3)),
                op(IF_NONZERO, temp(0, swizzle=(0,) * 4)),
                *(op(DP3, output(1, 1 << row), source(0), buffer(row))
                  for row in range(3)),
                *(op(MOV, output(index + 1, 0xF), source(index))
                  for index in range(1, 6)),
                op(ENDIF),
                op(RET),
            ],
            inputs=tuple((index, index) for index in range(6)),
            outputs=tuple((index, index + 1) for index in range(6)),
            resources=rdef({}, {"boneVectors": (0, 3), "boneMatrices": (3, 1)}),
        )
        surface = object_surface(
            vertex,
            self.pixel(
                sample(output(0, 0x7), source(1, (0, 2, 2, 2)), 1)
            ),
            self.LAYOUT,
            transparent=False,
        )
        self.assertEqual(
            repr(surface.color[0]), "texture(1, 0, position(0), position(2))"
        )

    def test_reports_unread_fields_but_not_black_surfaces(self):
        def surface(value):
            return object_surface(
                self.VERTEX,
                self.pixel(op(MOV, output(0, 0x7), value)),
                self.LAYOUT,
                transparent=False,
            )

        unknown = surface(source(4))
        self.assertIsNone(unknown.color)
        self.assertIn("unknown value", unknown.problem)
        black = surface(_dxbc_immediate(0, 0, 0, 0))
        self.assertEqual([item.value for item in black.color], [0, 0, 0])
        self.assertEqual((black.problem, black.metallic), ("", False))

    def test_keeps_the_defaults_of_values_that_the_game_writes(self):
        def color(name, default=(0.25, 0.5, 0.75, 1.0)):
            pixel = program(
                [
                    sample(temp(1, 0x7), source(3), 1),
                    op(MUL, output(0, 0x7), temp(1), buffer(1)),
                    op(RET),
                ],
                inputs=tuple((index, index + 1) for index in range(6)),
                resources=rdef({"texture_A": 1}, {"constants": (0, 2)}),
            )
            return object_surface(
                self.VERTEX,
                pixel,
                self.LAYOUT,
                transparent=False,
                pixel_constants=(ShaderConstant(name, 1, 4, default),),
            )

        uv = "mesh_uv(24, 0), mesh_uv(24, 1)"
        texels = [f"texture(1, {channel}, {uv})" for channel in range(3)]
        self.assertEqual(
            [repr(item) for item in color("DirtColor").color],
            [f"mul({texels[0]}, 0.25)", f"mul({texels[1]}, 0.5)",
             f"mul({texels[2]}, 0.75)"],
        )
        # An object that does not fade out, whatever the default is.
        self.assertEqual(
            [repr(item) for item in color("fadeFactor", (0.0,) * 4).color],
            texels,
        )
        # Places the object on a terrain; the default means nothing.
        self.assertIn(
            "cellScaleAndOffset", color("cellScaleAndOffset").problem
        )

    def test_reads_metal_from_a_colored_reflection(self):
        surface = object_surface(
            self.VERTEX,
            self.pixel(
                sample(temp(1, 0x7), source(2), 3),
                op(MUL, output(0, 0x7), temp(1),
                   _dxbc_immediate(0.75, 0.5, 0.25)),
            ),
            self.LAYOUT,
            transparent=False,
        )
        self.assertTrue(surface.metallic)
        self.assertEqual(
            [item.value for item in surface.color], [0.75, 0.5, 0.25]
        )

    def test_reads_opacity_from_constants_and_the_viewing_angle(self):
        texel = sample(temp(1, 0x7), source(3), 1)
        half = object_surface(
            self.VERTEX,
            self.pixel(
                texel,
                op(MUL, output(0, 0x7), temp(1),
                   _dxbc_immediate(0.5, 0.5, 0.5)),
                op(MOV, output(0, 0x8), _dxbc_immediate(0, 0, 0, 0.5)),
            ),
            self.LAYOUT,
            transparent=True,
        )
        self.assertEqual(half.alpha.value, 0.5)
        self.assertEqual(
            repr(half.color[0]), "texture(1, 0, mesh_uv(24, 0), mesh_uv(24, 1))"
        )
        glass = object_surface(
            self.VERTEX,
            self.pixel(
                texel,
                op(ADD, temp(2, 0x7), source(1, modifier=1), buffer(1)),
                op(DP3, temp(2, 0x8), temp(2), source(2)),
                op(MUL, output(0, 0x7), temp(1), temp(2, swizzle=(3,) * 4)),
                op(MOV, output(0, 0x8), temp(2)),
            ),
            self.LAYOUT,
            transparent=True,
        )
        leaves = {item.op for item in glass.expressions("alpha")}
        self.assertLessEqual({"camera", "normal"}, leaves)
        self.assertNotIn(
            "camera", {item.op for item in glass.expressions("color")}
        )

    def test_reads_the_normal_map_from_the_sunlight(self):
        layouts = {
            # The binormal itself, or the sign of tangent x normal.
            "binormal": ShaderVertexField(6 << 8 | 8, 36, 8, 4, (0, 1, 2, 3)),
            "sign": ShaderVertexField(7 << 8 | 1, 36, 4, 4, (0,)),
        }
        cross = (
            op(MUL, temp(6, 0x7), source(4, (1, 2, 0, 3)),
               source(2, (2, 0, 1, 3))),
            op(MUL, temp(7, 0x7), source(4, (2, 0, 1, 3)),
               source(2, (1, 2, 0, 3))),
            op(ADD, temp(6, 0x7), temp(6), temp(7, modifier=1)),
            op(MUL, temp(6, 0x7), temp(6), source(5, (0,) * 4)),
        )
        for name, binormal in layouts.items():
            layout = ShaderVertexLayout(
                b"",
                32,
                0,
                (
                    ShaderVertexField(263, 0, 6, 0, (0, 1, 2)),
                    ShaderVertexField(1032, 8, 8, 1, (0, 1, 2, 3)),
                    ShaderVertexField(6, 24, 4, 2, (0, 1)),
                    ShaderVertexField(5 << 8 | 8, 28, 8, 3, (0, 1, 2, 3)),
                    binormal,
                ),
            )
            pixel = program(
                [
                    *(cross if name == "sign"
                      else [op(MOV, temp(6, 0x7), source(5))]),
                    sample(temp(1, 0x3), source(3), 2),
                    op(MAD, temp(1, 0x3), temp(1), _dxbc_immediate(2, 2),
                       _dxbc_immediate(-1, -1)),
                    op(MUL, temp(2, 0x7), temp(1, swizzle=(0,) * 4),
                       source(4)),
                    op(MAD, temp(2, 0x7), temp(1, swizzle=(1,) * 4), temp(6),
                       temp(2)),
                    op(ADD, temp(2, 0x7), temp(2), source(2)),
                    op(DP3, temp(3, 0x1), temp(2), buffer(0)),
                    op(MAX, temp(3, 0x1), temp(3), _dxbc_immediate(0.0)),
                    sample(temp(4, 0x7), source(3), 1),
                    op(MAD, temp(5, 0x7), temp(3, swizzle=(0,) * 4),
                       buffer(1), buffer(2)),
                    op(MUL, output(0, 0x7), temp(4), temp(5)),
                    op(RET),
                ],
                inputs=tuple((index, index + 1) for index in range(6)),
                resources=rdef(
                    {"texture_A": 1, "texture_B": 2},
                    {
                        "outdoorLightDir": (0, 1),
                        "outdoorLightKeyColor": (1, 1),
                        "outdoorLightTopColor": (2, 1),
                    },
                ),
            )
            with self.subTest(name=name):
                surface = object_surface(
                    self.VERTEX, pixel, layout, transparent=False
                )
                uv = "mesh_uv(24, 0), mesh_uv(24, 1)"
                self.assertEqual(
                    repr(surface.color[0]), f"texture(1, 0, {uv})"
                )
                # Tangent and binormal point against rising U and V.
                along_u, along_v, outward = surface.normal
                self.assertEqual(outward.value, 1.0)
                for part, channel in ((along_u, 0), (along_v, 1)):
                    texel = f"texture(2, {channel}, {uv})"
                    self.assertEqual(
                        [self.evaluate(part, {texel: value})
                         for value in (0.0, 0.5, 1.0)],
                        [1.0, 0.0, -1.0],
                    )

    def test_tells_a_flat_surface_from_an_unknown_normal(self):
        # The second texture chooses the color and bends no light.
        surface = object_surface(
            self.VERTEX,
            self.pixel(
                sample(temp(1, 0x7), source(3), 1),
                sample(temp(2, 0x7), source(3), 2),
                op(MUL, temp(1, 0x7), temp(1), temp(2, swizzle=(0,) * 4)),
                op(MUL, output(0, 0x7), temp(1), buffer(0)),
            ),
            self.LAYOUT,
            transparent=False,
        )
        self.assertEqual(surface.normal, ())

    def evaluate(self, expression, texels):
        """Value of an expression that only adds and multiplies."""
        if expression.value is not None:
            return expression.value
        if repr(expression) in texels:
            return texels[repr(expression)]
        a, b = (self.evaluate(item, texels) for item in expression.args)
        return {"add": a + b, "mul": a * b}[expression.op]

    def test_one_bone_moves_a_vertex_with_its_full_weight(self):
        weights = ShaderVertexLayout(
            b"",
            32,
            0,
            (
                ShaderVertexField(263, 0, 6, 0, (0, 1, 2)),
                ShaderVertexField(3 << 8 | 12, 12, 4, 1, (0, 1, 2, 3)),
            ),
        )
        vertex = program(
            [
                op(MUL, temp(0, 0xF), source(1),
                   _dxbc_immediate(*[1 / 255] * 4)),
                op(MUL, temp(1, 0x7), source(0), temp(0, swizzle=(0,) * 4)),
                op(MAD, output(1, 0x7), source(0), temp(0, swizzle=(1,) * 4),
                   temp(1)),
                op(RET),
            ],
            inputs=((0, 0), (1, 1)),
            outputs=((0, 1),),
        )
        surface = object_surface(
            vertex,
            self.pixel(sample(output(0, 0x7), source(1, (0, 2, 2, 2)), 1)),
            weights,
            transparent=False,
        )
        for axis, coordinate in zip((0, 2), surface.color[0].args[2:]):
            position, scale = coordinate.args
            self.assertEqual(repr(position), f"position({axis})")
            self.assertAlmostEqual(scale.value, 1.0, places=6)

    def test_finds_texture_placement_and_address_modes(self):
        pixel = self.pixel(
            op(MUL, temp(0, 0x3), source(3), _dxbc_immediate(2.0, 0.25)),
            op(ADD, temp(0, 0x3), temp(0), _dxbc_immediate(0.0, 0.5)),
            sample(temp(1, 0x7), temp(0), 1),
            # B reads one component twice and is no plain mapping.
            sample(temp(2, 0x7), source(3, (0, 0, 0, 0)), 2),
            op(MUL, output(0, 0x7), temp(1), temp(2)),
        )
        self.assertEqual(
            texture_mappings(self.VERTEX, pixel, self.LAYOUT),
            ((1, 24, (2.0, 0.25), (0.0, 0.5)),),
        )
        clamped = ShaderSampler(0, ("CLAMP", "WRAP"))
        self.assertEqual(
            address_modes(pixel, (clamped,)),
            {1: ("CLAMP", "WRAP"), 2: ("CLAMP", "WRAP")},
        )
        self.assertEqual(address_modes(pixel, ()), {})
        self.assertEqual(
            address_modes(pixel, (ShaderSampler(3, ("CLAMP", "WRAP")),)), {}
        )


class TextureFlagTests(unittest.TestCase):
    def test_reads_srgb_flag_and_wraps_raw_pixels(self):
        for flags, expected in ((3, True), (2, False)):
            header = bytearray(92)
            struct.pack_into("<IIIIII", header, 0, 3, 0, 9, flags, 1, 1)
            struct.pack_into("<II", header, 28, 1, 4)
            converted = convert_texture(bytes(header) + b"\1\2\3\4", "pc")
            self.assertIs(converted.srgb, expected)
        self.assertEqual(create_rgba_dds(1, 1, b"\1\2\3\4")[128:], b"\1\2\3\4")
        with self.assertRaises(CorruptDataError):
            create_rgba_dds(2, 1, b"\1\2\3\4")


if __name__ == "__main__":
    unittest.main()
