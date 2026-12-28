# SPDX-License-Identifier: GPL-3.0-or-later

"""Synthetic tests of the arithmetic in Xbox 360 shaders."""

from __future__ import annotations

import unittest

from bc2_frostbite_importer.core import xenos
from bc2_frostbite_importer.core.errors import CorruptDataError
from bc2_frostbite_importer.core.shaderdb import (
    ShaderSampler,
    ShaderVertexField,
    ShaderVertexLayout,
)
from bc2_frostbite_importer.core.shadergraph import (
    ExpressionGraph,
    address_modes,
    is_lit_object_program,
    object_surface,
    texture_mappings,
)
from test_core import _xenos_alu, _xenos_fetch, _xenos_shader

EXECUTE, EXECUTE_END, EXECUTE_CONSTANT, JUMP = 1, 2, 3, 11
ADD, MUL, MAX, MAD, DP3 = 0, 1, 2, 11, 16
SAME = (0, 1, 2, 3)
FIRST = (0, 0, 0, 0)
LAST = (3, 3, 3, 3)


def move(target, register, swizzle=SAME, kind="", mask=0xF, **options):
    source = register, swizzle, kind
    return _xenos_alu(MAX, source, source, vector=(target, mask), **options)


def export(register, swizzle=SAME, kind="", mask=0xF, target=0, **options):
    return move(target, register, swizzle, kind, mask, export=True, **options)


class RunShaderTests(unittest.TestCase):
    def run_shader(self, shader):
        self.graph = graph = ExpressionGraph()
        return xenos.run_shader(
            graph,
            shader,
            lambda semantic, component: graph.node(
                "input", semantic, component
            ),
            lambda name, element, component: graph.node(
                "constant", name, element, component
            ),
            lambda name, register, component, u, v: graph.node(
                "texture", name, register, component, u, v
            ),
        )

    def colors(self, *instructions, **tables):
        """Exported color of a pixel shader; r0 is the coordinate."""
        tables.setdefault("inputs", {0: 0})
        result = self.run_shader(
            _xenos_shader((EXECUTE_END, instructions), **tables)
        )
        return [
            repr(result[0, component])
            for component in range(4)
            if (0, component) in result
        ]

    def test_names_inputs_constants_and_samplers(self):
        colors = self.colors(
            _xenos_fetch(1, 4, source=0, source_swizzle=(1, 0, 0)),
            _xenos_alu(
                MUL, (1, SAME), (7, SAME, "c-"), vector=(0, 0x7), export=True
            ),
            samplers={4: "sampler_texture_Mud"},
            constants={6: ("tint", 2)},
        )
        self.assertEqual(
            colors[2:3],
            [
                "mul(texture('texture_Mud', 4, 2, input(0, 1), "
                "input(0, 0)), mul(constant('tint', 1, 2), -1))"
            ],
        )

    def test_reads_literals_with_sign_magnitude_and_limits(self):
        literals = {5: (-0.5, 2.0, 0.25, 4.0)}
        constant = 5, SAME, "c"
        for expected, options in (
            (["-0.5", "2", "0.25", "4"], {}),
            (["0", "1", "0.25", "1"], {"clamp": (True, False)}),
            (["0.5", "2", "0.25", "4"], {"absolute_constants": True}),
        ):
            with self.subTest(options=options):
                self.assertEqual(
                    self.colors(
                        _xenos_alu(
                            MAX, constant, constant, vector=(0, 0xF),
                            export=True, **options,
                        ),
                        literals=literals,
                    ),
                    expected,
                )

    def test_scalar_unit_combines_a_constant_and_a_register(self):
        # Subtract: constant.w - register.x; the sign counts for both.
        literals = {5: (0.0, 0.0, 0.0, 3.0), 6: (2.0, 2.0, 2.0, 2.0)}
        # The register number is packed: bit 0 is the operation's, bit 1
        # selects registers, and bits 2 to 5 are those of the swizzle.
        for kind, expected in (("c", "1"), ("c-", "-1")):
            with self.subTest(kind=kind):
                colors = self.colors(
                    move(0, 6, kind="c"),
                    _xenos_alu(
                        ADD, None, None, (5, SAME, kind),
                        scalar=(46, 1, 0xF),
                    ),
                    export(1),
                    literals=literals,
                )
                self.assertEqual(colors[0], expected)

    def test_both_units_read_before_either_writes(self):
        colors = self.colors(
            move(1, 5, kind="c"),
            # Swap: r1.x = r1.y in one unit, r1.y = r1.x in the other.
            _xenos_alu(
                MAX, (1, (1, 1, 1, 1)), (1, (1, 1, 1, 1)), (1, FIRST),
                vector=(1, 1), scalar=(5, 1, 2),
            ),
            export(1),
            literals={5: (1.0, 2.0, 3.0, 4.0)},
        )
        self.assertEqual(colors[:2], ["2", "1"])

    def test_predicates_and_jumps_become_choices(self):
        test = _xenos_alu(
            ADD, None, None, (0, FIRST), scalar=(29, 0, 0)
        )
        chosen = ["select(lt(0, input(0, 0)), 8, 4)"] * 4
        literals = {5: (4.0,) * 4, 6: (8.0,) * 4}
        predicated = self.colors(
            test,
            move(1, 5, kind="c"),
            move(1, 6, kind="c", predicated=True, predicate=True),
            export(1),
            literals=literals,
        )
        self.assertEqual(predicated, chosen)

        # Jump over the second write unless the predicate is set.
        on_false = 1 << 14
        result = self.run_shader(
            _xenos_shader(
                (EXECUTE, (test, move(1, 5, kind="c"))),
                (JUMP, on_false | 3),
                (EXECUTE, (move(1, 6, kind="c"),)),
                (EXECUTE_END, (export(1),)),
                literals=literals,
                inputs={0: 0},
            )
        )
        self.assertEqual(
            [repr(result[0, component]) for component in range(4)], chosen
        )

    def test_a_choice_holds_no_value_of_the_other_branch(self):
        test = _xenos_alu(
            ADD, None, None, (0, FIRST), scalar=(29, 0, 0)
        )
        literals = {5: (4.0,) * 4, 6: (8.0,) * 4, 7: (2.0,) * 4}

        def write(target, source, kind="", predicate=True):
            return move(
                target, source, kind=kind, predicated=True, predicate=predicate
            )

        is_set = "lt(0, input(0, 0))"
        for expected, instructions in (
            # The first of two writes in one branch is gone.
            (
                f"select({is_set}, 2, 4)",
                (move(1, 5, kind="c"), write(1, 6, "c"), write(1, 7, "c")),
            ),
            # Both branches work in r1, and each copies its own value.
            (
                f"select(eq({is_set}, 0), 8, 4)",
                (
                    write(2, 5, "c"), write(1, 2),
                    write(2, 6, "c", False), write(1, 2, predicate=False),
                ),
            ),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    self.colors(
                        test, *instructions, export(1), literals=literals
                    ),
                    [expected] * 4,
                )

    def test_rejects_a_branch_on_a_constant(self):
        shader = _xenos_shader(
            (EXECUTE_CONSTANT, (move(1, 0),)), (EXECUTE_END, (export(1),))
        )
        with self.assertRaisesRegex(CorruptDataError, "on a constant"):
            self.run_shader(shader)

    def test_sees_faces_from_the_front(self):
        # The sign of the pixel position tells front and back faces apart.
        self.assertEqual(
            self.colors(export(2, FIRST), position_register=2), ["1"] * 4
        )
        self.assertIn("unknown", self.colors(export(2, FIRST))[0])

    def test_reads_cube_maps_as_reflections_and_shadows_as_empty(self):
        for options, name, expected in (
            ({"dimension": 3}, "sampler_texture_Sky", "0"),
            ({"operation": 19}, "sampler_dynamicShadowmapTexture", "0"),
            ({}, "sampler_dynamicShadowmapTexture", "far()"),
        ):
            with self.subTest(name=name, options=options):
                self.assertEqual(
                    self.colors(
                        _xenos_fetch(1, 3, **options),
                        export(1),
                        samplers={3: name},
                    )[0],
                    expected,
                )

    def test_connects_vertex_fields_to_outputs(self):
        shader = _xenos_shader(
            (
                EXECUTE_END,
                (
                    _xenos_fetch(1, 0, operation=0),
                    export(1, target=2),
                    export(1, target=9),
                ),
            ),
            vertex=True,
            # The fetch at instruction 1 reads the field for coordinate 3.
            inputs={1: 3},
            outputs={2: 6},
        )
        result = self.run_shader(shader)
        self.assertEqual(
            {key: repr(value) for key, value in result.items()},
            {(6, component): f"input(3, {component})" for component in range(4)},
        )

    def test_rejects_broken_tables(self):
        shader = _xenos_shader(
            (EXECUTE_END, (export(0),)), constants={0: ("tint", 1)}
        )
        # The number of constants follows three words of the table.
        broken = bytearray(shader)
        broken[36 + 4 + 12 : 36 + 4 + 16] = b"\0\0\xff\xff"
        with self.assertRaisesRegex(CorruptDataError, "constant count"):
            xenos.parse_shader(bytes(broken))


class XboxObjectShaderTests(unittest.TestCase):
    """Battlefield 1943 materials, whose UV is texture coordinate 1."""

    LAYOUT = ShaderVertexLayout(
        b"",
        24,
        0,
        (
            ShaderVertexField(263, 0, 6, 0, (0, 1, 2)),
            ShaderVertexField(6, 20, 4, 1, (0, 1)),
        ),
    )
    VERTEX = _xenos_shader(
        (
            EXECUTE_END,
            (
                _xenos_fetch(1, 0, operation=0),
                _xenos_fetch(2, 0, operation=0),
                export(1, target=0),
                export(2, target=1),
            ),
        ),
        vertex=True,
        inputs={1: 0, 2: 1},
        outputs={0: 0, 1: 1},
    )

    def pixel(self, *instructions, **tables):
        return _xenos_shader(
            (EXECUTE_END, instructions),
            inputs={0: 1, 1: 0},
            samplers={3: "sampler_texture_Leaf"},
            constants={0: ("outdoorLightTopColor", 1)},
            **tables,
        )

    def test_recovers_color_and_opacity(self):
        # Color * light * 0.5, and the alpha of the texture.
        pixel = self.pixel(
            _xenos_fetch(2, 3),
            _xenos_alu(MUL, (2, SAME), (0, SAME, "c"), vector=(3, 0x7)),
            _xenos_alu(MUL, (3, SAME), (5, SAME, "c"), vector=(3, 0x7)),
            move(3, 2, mask=0x8),
            export(3),
            literals={5: (0.5,) * 4},
        )
        self.assertTrue(is_lit_object_program(self.VERTEX, pixel))
        surface = object_surface(
            self.VERTEX, pixel, self.LAYOUT, transparent=False
        )
        uv = "mesh_uv(20, 0), mesh_uv(20, 1)"
        self.assertEqual(
            repr(surface.color[1]), f"mul(texture(3, 1, {uv}), 0.5)"
        )
        self.assertEqual(repr(surface.alpha), f"texture(3, 3, {uv})")
        self.assertEqual(
            texture_mappings(self.VERTEX, pixel, self.LAYOUT),
            ((3, 20, (1.0, 1.0), (0.0, 0.0)),),
        )
        # Textures and samplers share their registers on Xbox 360.
        self.assertEqual(
            address_modes(pixel, (ShaderSampler(3, ("CLAMP", "WRAP")),)),
            {3: ("CLAMP", "WRAP")},
        )

    def test_ignores_the_color_of_pixels_that_are_cut_out(self):
        # The program skips the last step where the opacity is zero.
        pixel = self.pixel(
            _xenos_fetch(2, 3),
            _xenos_alu(ADD, None, None, (2, SAME), scalar=(29, 0, 0)),
            _xenos_alu(
                MUL, (2, SAME), (0, SAME, "c"), vector=(3, 0x7),
                predicated=True, predicate=True,
            ),
            move(3, 2, mask=0x8),
            export(3),
        )
        surface = object_surface(
            self.VERTEX, pixel, self.LAYOUT, transparent=False
        )
        self.assertEqual(surface.problem, "")
        self.assertEqual(
            repr(surface.color[0]),
            "texture(3, 0, mesh_uv(20, 0), mesh_uv(20, 1))",
        )


if __name__ == "__main__":
    unittest.main()
