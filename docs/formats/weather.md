# Weather, sun, and sky

How PC maps store their light and sky, and what the importer makes of it. The
resource chain and the start-state rule come from
[openbc2/bc2-exporter](https://github.com/openbc2/bc2-exporter); everything
marked **verified** was checked here on PC retail data. Xbox 360 and BF1943
weather is **unknown** and is not read.

The reader is [`weather.py`](../../bc2_frostbite_importer/core/weather.py).
All resources below are [binary DBX](terrain-and-dbx.md#binary-dbx). Numbers
are big-endian 32-bit words, and three-component vectors carry a fourth filler
word, `0xCDCDCDCD`, that must be ignored.

## Resource chain

```text
Levels/<LEVEL>.dbx
  Weather.WeatherSystemEntityData      placed directly or behind a blueprint
    WeatherSystem -> Weather.WeatherSystemData
      Setup -> Weather.WeatherSystemSetup
        Clouds -> Weather.StaticCloudLayerData     panorama textures
      States[] -> Weather.WeatherSystemState
        Sky, Sun, Clouds, OutdoorLight, Fog, PostProcess, LensFlare
    Settings -> Weather.WeatherSystemSettings
```

All 33 maps resolve this chain. Some setups name static parts that no archive
contains; those parts are optional.

## Which state a map starts in

Levels hold `GameSharedResources.WeatherStateEntityData` instances. `State` and
`DefaultState` are indices into `States`. The importer uses the first rule that
applies:

1. the one `State` shared by all entities with `StartTransitionOnSpawn`;
2. if several different states start on spawn, the `DefaultState` all entities
   agree on;
3. otherwise `ActiveState` from the settings.

The rule is **heuristic**. Rule 1 covers 23 of the 33 maps, including every
multiplayer map except `MP_008` and the two `MP_012` variants, which have no
state entities and use rule 3. `SP_005`, `SP_005_B`, `SP_007`, and `SP_008_B`
need rule 2 and are reported as `weather_state_ambiguous`. `SP_006`, `SP_008`,
and `SP_02` fall to rule 3, which gives a generic default state. In campaign
maps, scripts change the weather during play, so the imported state is only a
starting point.

## Sun direction

`DynamicSunData` stores `Theta` and `Phi` in degrees. The light travels along,
in Frostbite axes with Y up:

```text
(sin(Phi) * cos(Theta), cos(Phi), sin(Phi) * sin(Theta))
```

The sun is therefore `Phi - 90` degrees above the horizon, at azimuth
`Theta + 180` measured as `atan2(z, x)`. The files do not state this. It is
**verified** against the sky art: on 10 PC weather systems with a visible sun
in the panorama, the painted sun is within 14 degrees of this azimuth, and
within 6 degrees on half of them. The mirrored alternatives scatter over the
whole circle. The compiled sky shader uses the vector the same way. No in-game
shadow comparison was possible.

The stored `Direction` field is `(0, -1, 0)` in the inspected files and is
not used.

## Light

Lit PC shaders compute, **verified** from their bytecode:

```text
albedo * (saturate(dot(N, L)) * key * shadow
          + lerp(bottom, top, 0.5 + 0.5 * dot(N, up)))
```

`key`, `top`, and `bottom` are the `DynamicOutdoorLightData` colors multiplied
by their intensities. That product, and the plain up vector, are
**heuristic**: the game sets both on the CPU, and `HemisphereLightAngleFactor`
probably tilts the vector.

Blender reproduces the formula for diffuse surfaces. The sun lamp has strength
`pi * key`, because Blender divides diffuse light by pi and the game does not.
A World that is `top` above the horizon and `bottom` below gives exactly the
`lerp` term. A render test checks both.

## Sky

The key `systems/weather/shaders/surface/environmentmain` holds the sky
programs, one variant for each set of cloud textures. The importer runs the
matching variant with the level's constants and rebuilds the result as World
nodes, as it does for
[terrain](../shaders-and-materials.md#pc-terrain-layer-and-decal-shaders).

The order of the pixel `constants` was worked out from their use in the
program. The assignment of names is **heuristic** where several scalars could
fit:

| Element | x | y | z | w |
|---:|---|---|---|---|
| 1 | - | - | depth offset | depth scale |
| 2 | `HorizontalGain` | `HaloAlphaGain` | `HaloAlphaPower` | `HaloGain` |
| 3 | `HaloBleedPower` | `HaloBackReflectionGain` | - | - |
| 4 | `HaloColor` | | | `HaloBleedGain` |
| 5 | light direction | | | `HazeFadeMax` |
| 6 | `HazeColor` | | | `HazeFadeMin` |
| 7 | `Mu` | | `Sigma` | |
| 8-10 | `HorizontalCoefficients` R, G, B: factors of y³, y², y, 1 | | | |
| 11 | sun on/off | - | `Size` | - |
| 12 | sun `Color` | | | sun `Gain` |
| 13 | `Rotation` in radians | - | - | - |
| 14 | `PanoramicUVMinX` | `MaxX` | `MinY` | `MaxY`, all times 2 pi |
| 15 | `TileFactor` | - | - | - |
| 16 | `AdditiveThreshhold` | - | - | - |
| 17 | `Trancparency` | - | - | - |

The panorama coordinate is `u = (atan2(z, x) + Rotation + pi) / (2 pi)`, and
`v` is the angle from straight up divided by `MaxY`. `Trancparency` (source
spelling) is a strength: `MP_002`, `MP_003`, and `MP_006` use 1.0 with
panoramas that are aligned to their sun.

`PcbmMultiplyAddAlpha` masks the panorama with an alpha texture;
`PcbmAdd` adds it. No other blend mode was seen.

## Fog

`DynamicFogData` has three `LinearPoint` pairs. They are read as a share of
`WorldViewDistance` and a fog amount, which is **heuristic**. The importer
draws no fog. It fits a line through the first and last point and stores it as
the World's Mist Pass range, for use in compositing.

## Not imported

- Volumetric and simple cloud planes, which are drawn in separate passes.
- Exposure, tone mapping, bloom, color correction, and lens flares. The game
  adapts its exposure to the scene, so imported maps look darker than in the
  game until the scene exposure is raised.
- Weather changes during play.

The World and lamp are a preview. They cannot be converted back into weather
resources: colors are multiplied by their intensities, and the shader
arithmetic is folded into constants.
