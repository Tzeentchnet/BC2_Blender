# SPDX-License-Identifier: GPL-3.0-or-later

"""The weather state a level starts in: sun, ambient light, sky, and fog.

The chain of weather resources and the start-state rule were worked out by
openbc2/bc2-exporter (GPL-3.0-or-later).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from .dbx import DbxDocument, DbxElement, float32_from_text
from .errors import CorruptDataError


WEATHER_ENTITY_TYPE = "Weather.WeatherSystemEntityData"
_STATE_ENTITY_TYPE = "GameSharedResources.WeatherStateEntityData"
_ALPHA_BLEND = "PcbmMultiplyAddAlpha"


@dataclass(frozen=True)
class LevelWeather:
    """Colors are linear. Directions are Frostbite axes (Y up)."""

    state: str
    # Why this state was used: "spawn", "default", or "active".
    choice: str
    # Distinct states that all start on spawn; more than one is ambiguous.
    spawn_states: tuple[str, ...]
    # The way the light travels, so it points down for a sun in the sky.
    sun_direction: tuple[float, float, float] | None
    key_color: tuple[float, float, float]
    top_color: tuple[float, float, float]
    bottom_color: tuple[float, float, float]
    # ``constants[element]`` of the sky pixel shader.
    sky_constants: dict[int, tuple[float, float, float, float]] | None
    panorama_path: str | None
    panorama_alpha_path: str | None
    # Three (share of the view distance, fog amount) pairs.
    fog_points: tuple[tuple[float, float], ...]
    view_distance: float


def sun_direction(theta: float, phi: float) -> tuple[float, float, float]:
    """Light direction for ``DynamicSunData`` angles in degrees."""
    theta, phi = math.radians(theta), math.radians(phi)
    return (
        math.sin(phi) * math.cos(theta),
        math.cos(phi),
        math.sin(phi) * math.sin(theta),
    )


def _text(element: DbxElement | None, name: str) -> str | None:
    field = element.child("field", name) if element is not None else None
    return field.value if field is not None else None


def _reference(element: DbxElement | None, name: str) -> str | None:
    field = element.child("field", name) if element is not None else None
    reference = field.attribute("ref") if field is not None else None
    return (
        reference if reference and reference.casefold() != "null" else None
    )


def _parse_numbers(text: str, name: str) -> tuple[float, ...]:
    try:
        values = tuple(float32_from_text(value) for value in text.split("/"))
    except ValueError as exc:
        raise CorruptDataError(f"Invalid weather value {name}") from exc
    if not all(math.isfinite(value) for value in values):
        raise CorruptDataError(f"Weather value {name} is not finite")
    return values


def _number(element: DbxElement | None, name: str, default=0.0) -> float:
    text = _text(element, name)
    return default if not text else _parse_numbers(text, name)[0]


def _vector(element: DbxElement | None, name: str, size: int):
    # The unused fourth lane of a three-component value holds filler.
    field = element.child("complex", name) if element is not None else None
    if field is None or not field.value:
        return (0.0,) * size
    values = _parse_numbers(field.value, name)
    if len(values) < size:
        raise CorruptDataError(f"Weather value {name} is too short")
    return values[:size]


def _scaled(element, color: str, intensity: str):
    scale = _number(element, intensity)
    return tuple(value * scale for value in _vector(element, color, 3))


def _choose_state(
    level_document: DbxDocument, settings: DbxElement | None
) -> tuple[int, str, tuple[int, ...]]:
    entities = [
        instance
        for instance in level_document.instances
        if instance.attribute("type") == _STATE_ENTITY_TYPE
    ]
    try:
        spawn = {
            int(_text(entity, "State") or 0)
            for entity in entities
            if _text(entity, "StartTransitionOnSpawn") == "true"
        }
        defaults = {
            int(_text(entity, "DefaultState") or 0) for entity in entities
        }
        active = int(_text(settings, "ActiveState") or 0)
    except ValueError as exc:
        raise CorruptDataError("Weather state index is not a number") from exc
    ordered = tuple(sorted(spawn))
    if len(spawn) == 1:
        return ordered[0], "spawn", ordered
    if len(defaults) == 1 and spawn:
        return defaults.pop(), "default", ordered
    return active, "active", ordered


def _sky_constants(sky, sun, panorama, direction):
    """Lay the sky state out like the constants of the sky pixel shader."""
    number = lambda name: _number(sky, name)
    angles = [
        2.0 * math.pi * _number(panorama, "PanoramicUV" + name, default)
        for name, default in (
            ("MinX", 0.0), ("MaxX", 1.0), ("MinY", 0.0), ("MaxY", 1.0)
        )
    ]
    if angles[0] == angles[1] or angles[2] == angles[3]:
        raise CorruptDataError("Sky panorama covers no area")
    return {
        # These two only compare the sky with the screen depth. For the empty
        # depth 1.0, PC programs test z + w >= 1 of element 1, and the Xbox
        # program tests w / -z / (x + y) between y and x of element 0.
        0: (1.0, 0.0, 0.0, 0.0),
        1: (1.0, 0.0, -1.0, 2.0),
        2: (
            number("HorizontalGain"),
            number("HaloAlphaGain"),
            number("HaloAlphaPower"),
            number("HaloGain"),
        ),
        3: (
            number("HaloBleedPower"),
            number("HaloBackReflectionGain"),
            0.0,
            0.0,
        ),
        4: (*_vector(sky, "HaloColor", 3), number("HaloBleedGain")),
        5: (*direction, number("HazeFadeMax")),
        6: (*_vector(sky, "HazeColor", 3), number("HazeFadeMin")),
        7: (*_vector(sky, "Mu", 2), *_vector(sky, "Sigma", 2)),
        8: _vector(sky, "HorizontalCoefficientsR", 4),
        9: _vector(sky, "HorizontalCoefficientsG", 4),
        10: _vector(sky, "HorizontalCoefficientsB", 4),
        11: (1.0, 0.0, _number(sun, "Size"), 0.0),
        12: (*_vector(sun, "Color", 3), _number(sun, "Gain")),
        13: (math.radians(_number(panorama, "Rotation")), 0.0, 0.0, 0.0),
        14: tuple(angles),
        15: (_number(panorama, "TileFactor", 1.0), 0.0, 0.0, 0.0),
        16: (_number(panorama, "AdditiveThreshhold"), 0.0, 0.0, 0.0),
        # The source spelling. 1.0 shows the panorama at full strength.
        17: (_number(panorama, "Trancparency", 1.0), 0.0, 0.0, 0.0),
    }


def _texture_path(reference: str | None) -> str | None:
    return reference.rsplit("/", 1)[0] + ".res" if reference else None


def read_weather(
    level_document: DbxDocument,
    entity: DbxElement,
    load: Callable[[str | None], DbxElement | None],
) -> LevelWeather:
    """Follow a ``WeatherSystemEntityData`` to the state shown at spawn.

    ``load`` returns the instance behind a reference, or None when the
    reference is empty or its resource is not shipped.
    """
    system = load(_reference(entity, "WeatherSystem"))
    if system is None:
        raise CorruptDataError("Weather system is missing")
    settings = load(_reference(entity, "Settings"))
    array = system.child("array", "States")
    states = [
        item.attribute("ref") or ""
        for item in (array.children_named("item") if array is not None else ())
    ]
    index, choice, spawn = _choose_state(level_document, settings)
    if not 0 <= index < len(states):
        raise CorruptDataError(
            f"Weather state {index} is outside its {len(states)} states"
        )
    state = load(states[index])
    if state is None:
        raise CorruptDataError(f"Weather state {index} is missing")

    def block(name: str) -> DbxElement | None:
        return load(_reference(state, name))

    sky, sun, light = block("Sky"), block("Sun"), block("OutdoorLight")
    clouds, fog = block("Clouds"), block("Fog")
    panorama = (
        clouds.child("complex", "PanoramicCloudLayer")
        if clouds is not None
        else None
    )
    setup = load(_reference(system, "Setup"))
    static_clouds = load(_reference(setup, "Clouds"))
    layer = (
        static_clouds.child("complex", "PanoramicCloudLayer")
        if static_clouds is not None
        else None
    )
    direction = (
        sun_direction(_number(sun, "Theta"), _number(sun, "Phi"))
        if sun is not None
        else None
    )
    alpha_blend = _text(settings, "PanoramicCloudBlendMode") == _ALPHA_BLEND
    return LevelWeather(
        state=states[index].rsplit("/", 1)[0],
        choice=choice,
        spawn_states=tuple(
            states[item].rsplit("/", 1)[0]
            for item in spawn
            if 0 <= item < len(states)
        ),
        sun_direction=direction,
        key_color=_scaled(light, "KeyColor", "KeyColorIntensity"),
        top_color=_scaled(light, "TopColor", "TopColorIntensity"),
        bottom_color=_scaled(light, "BottomColor", "BottomColorIntensity"),
        sky_constants=(
            _sky_constants(sky, sun, panorama, direction)
            if sky is not None and direction is not None
            else None
        ),
        panorama_path=(
            _texture_path(_reference(layer, "PanoramicTexture"))
            if panorama is not None
            else None
        ),
        panorama_alpha_path=(
            _texture_path(_reference(layer, "PanoramicAlphaTexture"))
            if panorama is not None and alpha_blend
            else None
        ),
        fog_points=tuple(
            _vector(fog, f"LinearPoint{point}", 2) for point in (1, 2, 3)
        )
        if fog is not None
        else (),
        view_distance=_number(state, "WorldViewDistance"),
    )
