# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import math
import unittest

from bc2_frostbite_importer.core.dbx import DbxDocument, DbxElement
from bc2_frostbite_importer.core.errors import CorruptDataError
from bc2_frostbite_importer.core.shadergraph import sky_surface
from bc2_frostbite_importer.core.weather import read_weather, sun_direction
from test_core import (
    _dxbc_immediate,
    _xenos_alu,
    _xenos_fetch,
    _xenos_shader,
)
from test_visual_terrain import (
    ADD,
    LT,
    MOV,
    MUL,
    RET,
    buffer,
    op,
    output,
    program,
    rdef,
    sample,
    source,
    temp,
)

# The word 0xCDCDCDCD, which fills the unused lane of three-component values.
FILLER = "-431602080.0"


def field(name, value=None, *, ref=None):
    attributes = (("name", name),) + ((("ref", ref),) if ref else ())
    return DbxElement("field", attributes, value)


def vector(name, *values):
    return DbxElement(
        "complex", (("name", name),), "/".join(map(str, values))
    )


def group(name, *children):
    return DbxElement("complex", (("name", name),), None, children)


def instance(kind, *children, guid="0"):
    return DbxElement(
        "instance", (("guid", guid), ("type", kind)), None, children
    )


def document(*instances):
    return DbxDocument(DbxElement("partition", (), None, instances))


def state_entity(state, default, on_spawn, guid):
    return instance(
        "GameSharedResources.WeatherStateEntityData",
        field("State", str(state)),
        field("DefaultState", str(default)),
        field("StartTransitionOnSpawn", "true" if on_spawn else "false"),
        guid=guid,
    )


def weather_parts(**replaced):
    parts = {
        "w/system/1": instance(
            "Weather.WeatherSystemData",
            field("Setup", ref="w/setup/1"),
            DbxElement(
                "array",
                (("name", "States"),),
                None,
                tuple(
                    DbxElement("item", (("ref", f"w/states/{name}/1"),))
                    for name in ("default", "day", "win")
                ),
            ),
        ),
        "w/settings/1": instance(
            "Weather.WeatherSystemSettings",
            field("ActiveState", "0"),
            field("PanoramicCloudBlendMode", "PcbmMultiplyAddAlpha"),
        ),
        "w/setup/1": instance(
            "Weather.WeatherSystemSetup", field("Clouds", ref="w/static/1")
        ),
        "w/static/1": instance(
            "Weather.StaticCloudLayerData",
            group(
                "PanoramicCloudLayer",
                field("PanoramicTexture", ref="terrains/t/sky/9"),
                field("PanoramicAlphaTexture", ref="terrains/t/sky_m/9"),
            ),
        ),
        "w/sky/1": instance(
            "Weather.DynamicSkyData",
            vector("HorizontalCoefficientsR", 1, 2, 3, "0.5"),
            field("HorizontalGain", "0.25"),
            vector("HaloColor", "0.5", "0.25", "1.0", FILLER),
            field("HaloBleedGain", "2.0"),
        ),
        "w/sun/1": instance(
            "Weather.DynamicSunData",
            field("Theta", "90.0"),
            field("Phi", "120.0"),
            field("Size", "0.5"),
        ),
        "w/light/1": instance(
            "Weather.DynamicOutdoorLightData",
            vector("KeyColor", "1.0", "0.5", "0.25", FILLER),
            field("KeyColorIntensity", "3.0"),
            vector("TopColor", "0.5", "0.5", "1.0", FILLER),
            field("TopColorIntensity", "0.5"),
        ),
        "w/clouds/1": instance(
            "Weather.DynamicCloudLayerData",
            group(
                "PanoramicCloudLayer",
                field("PanoramicUVMaxX", "1.0"),
                field("PanoramicUVMaxY", "0.25"),
                field("Rotation", "180.0"),
                field("Trancparency", "0.75"),
            ),
        ),
        "w/fog/1": instance(
            "Weather.DynamicFogData",
            vector("LinearPoint1", "0.25", "0.5"),
        ),
    }
    for name in ("default", "day", "win"):
        parts[f"w/states/{name}/1"] = instance(
            "Weather.WeatherSystemState",
            field("Sky", ref="w/sky/1"),
            field("Sun", ref="w/sun/1"),
            field("OutdoorLight", ref="w/light/1"),
            field("Clouds", ref="w/clouds/1"),
            field("Fog", ref="w/fog/1"),
            field("WorldViewDistance", "2000.0"),
        )
    parts.update(replaced)
    return parts


ENTITY = instance(
    "Weather.WeatherSystemEntityData",
    field("WeatherSystem", ref="w/system/1"),
    field("Settings", ref="w/settings/1"),
)


def read(*entities, parts=None):
    return read_weather(
        document(*entities), ENTITY, (parts or weather_parts()).get
    )


class WeatherTests(unittest.TestCase):
    def test_sun_direction_is_the_way_the_light_travels(self):
        # Phi 90 is the horizon and 180 is a sun straight overhead.
        for angles, expected in (
            ((0, 90), (1, 0, 0)),
            ((90, 90), (0, 0, 1)),
            ((37, 180), (0, -1, 0)),
            ((0, 120), (math.sqrt(0.75), -0.5, 0)),
        ):
            for actual, value in zip(sun_direction(*angles), expected):
                self.assertAlmostEqual(actual, value)

    def test_chooses_the_state_shown_at_spawn(self):
        single = read(
            state_entity(2, 0, False, "1"), state_entity(1, 0, True, "2")
        )
        self.assertEqual((single.state, single.choice),
                         ("w/states/day", "spawn"))
        several = read(
            state_entity(2, 1, True, "1"), state_entity(0, 1, True, "2")
        )
        self.assertEqual((several.state, several.choice),
                         ("w/states/day", "default"))
        self.assertEqual(
            several.spawn_states, ("w/states/default", "w/states/win")
        )
        none = read(state_entity(2, 1, False, "1"))
        self.assertEqual((none.state, none.choice),
                         ("w/states/default", "active"))
        with self.assertRaisesRegex(CorruptDataError, "outside its 3"):
            read(state_entity(7, 0, True, "1"))

    def test_reads_light_sky_and_fog(self):
        weather = read()
        self.assertEqual(weather.key_color, (3.0, 1.5, 0.75))
        self.assertEqual(weather.top_color, (0.25, 0.25, 0.5))
        self.assertEqual(weather.bottom_color, (0.0, 0.0, 0.0))
        self.assertEqual(weather.panorama_path, "terrains/t/sky.res")
        self.assertEqual(weather.panorama_alpha_path, "terrains/t/sky_m.res")
        self.assertEqual(weather.fog_points[0], (0.25, 0.5))
        self.assertEqual(weather.view_distance, 2000.0)
        constants = weather.sky_constants
        # Nothing stands in front of the sky, for PC and Xbox programs.
        far, near = constants[0][:2]
        x, y, z, w = constants[1]
        self.assertGreaterEqual(z + w, 1.0)
        self.assertGreaterEqual((w / -z / (x + y) - near) / (far - near), 1.0)
        self.assertEqual(constants[2], (0.25, 0.0, 0.0, 0.0))
        self.assertEqual(constants[4], (0.5, 0.25, 1.0, 2.0))
        # Small whole-number words are tiny floats, as in every float field.
        self.assertAlmostEqual(constants[8][0], 0.0)
        self.assertEqual(constants[8][3], 0.5)
        self.assertEqual(constants[11], (1.0, 0.0, 0.5, 0.0))
        self.assertAlmostEqual(constants[13][0], math.pi)
        self.assertEqual(
            constants[14], (0.0, 2 * math.pi, 0.0, 0.5 * math.pi)
        )
        self.assertEqual(constants[17][0], 0.75)

    def test_missing_parts_and_other_blend_modes(self):
        parts = weather_parts(
            **{
                "w/settings/1": instance(
                    "Weather.WeatherSystemSettings",
                    field("PanoramicCloudBlendMode", "PcbmAdd"),
                )
            }
        )
        del parts["w/setup/1"], parts["w/sun/1"], parts["w/fog/1"]
        weather = read(parts=parts)
        self.assertIsNone(weather.panorama_path)
        self.assertIsNone(weather.panorama_alpha_path)
        self.assertIsNone(weather.sun_direction)
        self.assertIsNone(weather.sky_constants)
        self.assertEqual(weather.fog_points, ())
        del parts["w/system/1"]
        with self.assertRaisesRegex(CorruptDataError, "system is missing"):
            read(parts=parts)


class SkyShaderTests(unittest.TestCase):
    CONSTANTS = {1: (0.0, 0.0, 1.0, 0.0), 2: (0.5, 0.0, 0.0, 0.0)}

    @staticmethod
    def shader(textures, *extra):
        return program(
            [
                # An empty depth buffer keeps the sky.
                sample(temp(0, 0x1), source(0), 0),
                op(MUL, temp(0, 0x1), temp(0), buffer(3)),
                op(LT, temp(0, 0x1), temp(0), _dxbc_immediate(1.0)),
                op(MUL, temp(1, 0x7), source(1), buffer(2, (0,) * 4)),
                *extra,
                op(MOV, output(0, 0x7), temp(1)),
                op(RET),
            ],
            inputs=((0, 1),),
            resources=rdef(
                {"texture_DepthBuffer": 0, **textures},
                {"constants": (0, 3), "cameraPos": (3, 1)},
            ),
        )

    def test_picks_the_variant_and_folds_level_constants(self):
        plain = self.shader({})
        panorama = self.shader(
            {"texture_g_panoramicTexture": 4},
            sample(temp(2, 0xF), source(1), 4),
            op(ADD, temp(1, 0x7), temp(1), temp(2)),
        )
        shaders = (panorama, plain)
        surface = sky_surface(shaders, self.CONSTANTS, set())
        self.assertEqual(
            [repr(channel) for channel in surface.color],
            [f"mul(direction({axis}), 0.5)" for axis in range(3)],
        )
        surface = sky_surface(shaders, self.CONSTANTS, {0})
        self.assertEqual(
            repr(surface.color[2]),
            "add(mul(direction(2), 0.5), "
            "texture(0, 2, direction(0), direction(1)))",
        )
        with self.assertRaisesRegex(CorruptDataError, "No sky shader"):
            sky_surface(shaders, self.CONSTANTS, {0, 1})
        with self.assertRaisesRegex(CorruptDataError, "unknown value"):
            sky_surface(shaders, {}, set())

    def test_reads_the_xbox_program_without_volume_clouds(self):
        multiply, execute_end = 1, 2
        same, first = (0, 1, 2, 3), (0, 0, 0, 0)

        def shader(*textures):
            return _xenos_shader(
                (
                    execute_end,
                    (
                        _xenos_fetch(1, 0),
                        _xenos_alu(
                            multiply,
                            (0, same, ""),
                            (1, first, ""),
                            vector=(0, 0x7),
                        ),
                        _xenos_alu(
                            multiply,
                            (0, same, ""),
                            (6, first, "c"),
                            vector=(0, 0x7),
                        ),
                        _xenos_alu(
                            multiply,
                            (0, same, ""),
                            (2, first, "c"),
                            vector=(0, 0x7),
                            export=True,
                        ),
                    ),
                ),
                inputs={0: 0},
                samplers=dict(enumerate(textures)),
                constants={2: ("colorScale", 1), 4: ("constants", 3)},
            )

        plain = shader("sampler_DepthBuffer")
        clouds = shader("sampler_DepthBuffer", "sampler_g_volTexture")
        surface = sky_surface((clouds, plain), self.CONSTANTS, set())
        self.assertEqual(
            [repr(channel) for channel in surface.color],
            [f"mul(direction({axis}), 0.5)" for axis in range(3)],
        )
        for shaders, textures in (((clouds,), set()), ((plain,), {0})):
            with self.assertRaisesRegex(CorruptDataError, "No sky shader"):
                sky_surface(shaders, self.CONSTANTS, textures)


if __name__ == "__main__":
    unittest.main()
