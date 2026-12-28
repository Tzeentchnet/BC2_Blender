# SPDX-License-Identifier: GPL-3.0-or-later

"""Turn compiled PC shaders into the expressions behind them.

How terrain layers, terrain decals, object textures, and the sky blend exists
only in the PC DXBC programs. Except for the sky, lighting, shadows, and
runtime masks are replaced with neutral constants, and reflections and
highlights are taken out, so what is left is the unlit surface color.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

from . import dxbc
from .errors import CorruptDataError

_AND = 1
_DISCARD = 13
_EQ = 24
_GE = 29
_IEQ = 32
_IMUL = 38
_LD = 45
_LT = 49
_NE = 57
_RET = 62
_SINCOS = 77
_GATHER4_C = 126
_GATHER4_PO_C = 128
_SWAPC = 142
_TEXTURE_OPCODES = {
    dxbc._OPCODE_SAMPLE,
    dxbc._OPCODE_SAMPLE_L,
    dxbc._OPCODE_SAMPLE_B,
    dxbc._OPCODE_SAMPLE_D,
    _LD,
}
_SHADOW_OPCODES = {
    dxbc._OPCODE_SAMPLE_C,
    dxbc._OPCODE_SAMPLE_C_LZ,
    _GATHER4_C,
    _GATHER4_PO_C,
}
# Resource dimensions of cube maps and cube map arrays.
_CUBE_DIMENSIONS = (9, 10)
_OPERAND_CONSTANT_BUFFER = 8
_OPERAND_NULL = 13


class Expression:
    """One operation. Equal expressions of one graph are the same object.

    Operations on expressions are add, mul, div, min, max, lt, eq, select,
    sqrt, exp2, log2, frac, floor, sin, and cos; lt and eq give 1.0 or 0.0.
    ``const`` holds a number. Other names are leaves, see ``ShaderSurface``.
    """

    __slots__ = ("op", "args")

    def __init__(self, op: str, args: tuple):
        self.op = op
        self.args = args

    @property
    def value(self) -> float | None:
        return self.args[0] if self.op == "const" else None

    def __repr__(self) -> str:
        if self.op == "const":
            return f"{self.args[0]:g}"
        return f"{self.op}({', '.join(map(repr, self.args))})"


class ExpressionGraph:
    """Builds shared expressions and folds constants."""

    def __init__(self):
        self._known: dict[tuple, Expression] = {}
        self.zero = self.constant(0.0)
        self.one = self.constant(1.0)

    def node(self, op: str, *args) -> Expression:
        key = (op, args)
        known = self._known.get(key)
        if known is None:
            known = self._known[key] = Expression(op, args)
        return known

    def constant(self, value: float) -> Expression:
        if not math.isfinite(value):
            raise CorruptDataError("Shader expression is not finite")
        return self.node("const", float(value) + 0.0)

    def fold(self, op: str, function: Callable[..., float], *args) -> Expression:
        values = [argument.value for argument in args]
        if None not in values:
            return self.constant(function(*values))
        return self.node(op, *args)

    def add(self, a: Expression, b: Expression) -> Expression:
        if a.value is not None:
            a, b = b, a
        if a.value is not None:
            return self.constant(a.value + b.value)
        if b.value == 0.0:
            return a
        if (
            b.value is not None
            and a.op == "add"
            and a.args[1].value is not None
        ):
            return self.add(
                a.args[0], self.constant(a.args[1].value + b.value)
            )
        if b.value is None:
            if a is self.negate(b):
                return self.zero
            # (x + y) - x, in either order.
            for total, other in ((a, b), (b, a)):
                if total.op == "add" and total.args[0] is self.negate(other):
                    return total.args[1]
        return self.node("add", a, b)

    def mul(self, a: Expression, b: Expression) -> Expression:
        if a.value is not None:
            a, b = b, a
        if a.value is not None:
            return self.constant(a.value * b.value)
        if b.value == 0.0:
            return self.zero
        if b.value == 1.0:
            return a
        if (
            b.value is not None
            and a.op == "mul"
            and a.args[1].value is not None
        ):
            return self.mul(
                a.args[0], self.constant(a.args[1].value * b.value)
            )
        return self.node("mul", a, b)

    def negate(self, a: Expression) -> Expression:
        return self.mul(a, self.constant(-1.0))

    def subtract(self, a: Expression, b: Expression) -> Expression:
        return self.add(a, self.negate(b))

    def divide(self, a: Expression, b: Expression) -> Expression:
        if b.value:
            return self.mul(a, self.constant(1.0 / b.value))
        if a is self.zero:
            return a
        if a is b:
            return self.one
        return self.node("div", a, b)

    def minimum(self, a: Expression, b: Expression) -> Expression:
        return self.fold("min", min, a, b)

    def maximum(self, a: Expression, b: Expression) -> Expression:
        return self.fold("max", max, a, b)

    def saturate(self, a: Expression) -> Expression:
        if self.is_condition(a):
            return a
        return self.minimum(self.maximum(a, self.zero), self.one)

    def less(self, a: Expression, b: Expression) -> Expression:
        return self.fold("lt", lambda x, y: float(x < y), a, b)

    def equal(self, a: Expression, b: Expression) -> Expression:
        return self.fold("eq", lambda x, y: float(x == y), a, b)

    def select(
        self, condition: Expression, a: Expression, b: Expression
    ) -> Expression:
        if condition.value is not None:
            return a if condition.value else b
        if a is b:
            return a
        return self.node("select", condition, a, b)

    def square_root(self, a: Expression) -> Expression:
        return self.fold("sqrt", lambda x: math.sqrt(max(x, 0.0)), a)

    def is_condition(self, a: Expression) -> bool:
        if a.op == "select":
            return all(self.is_condition(branch) for branch in a.args[1:])
        return a.op in ("lt", "eq") or a in (self.zero, self.one)

    def bitwise_and(self, a: Expression, b: Expression) -> Expression:
        # Comparisons give all-ones masks, so AND keeps or clears a value.
        if self.zero in (a, b):
            return self.zero
        if self.is_condition(a):
            return self.select(a, b, self.zero)
        if self.is_condition(b):
            return self.select(b, a, self.zero)
        raise CorruptDataError("Unsupported shader bit operation")

    def without_factor(
        self, a: Expression, factor: Expression
    ) -> Expression | None:
        """Divide a product by one of its factors, or return None."""
        if a is factor:
            return self.one
        if a is self.zero:
            return a
        if a.op == "mul":
            for index in (0, 1):
                rest = self.without_factor(a.args[index], factor)
                if rest is not None:
                    return self.mul(rest, a.args[1 - index])
        return None


# The variants of a material are checked and followed one after another.
@lru_cache(maxsize=64)
def _variables(data: bytes) -> dict[tuple[int, int], tuple[str, int, int]]:
    """Map (buffer register, element * 4 + component) to its RDEF variable."""
    chunk = dxbc._chunks(data).get(b"RDEF")
    if chunk is None or len(chunk) < 28:
        raise CorruptDataError("DXBC shader has no resource definitions")
    buffer_count, buffer_offset, binding_count, binding_offset, version = (
        struct.unpack_from("<5I", chunk)
    )
    if buffer_count > 64 or binding_count > 1024:
        raise CorruptDataError("Unsafe DXBC resource definition count")
    variable_size = 40 if version & 0xFFFF >= 0x500 else 24

    def text(offset: int) -> str:
        end = chunk.find(b"\0", offset)
        if offset >= len(chunk) or end < 0:
            raise CorruptDataError("DXBC resource definition name is invalid")
        return chunk[offset:end].decode("latin-1")

    try:
        registers = {}
        for index in range(binding_count):
            name, kind, _, _, _, register, _, _ = struct.unpack_from(
                "<8I", chunk, binding_offset + index * 32
            )
            if kind == 0:
                registers[text(name)] = register
        result = {}
        for index in range(buffer_count):
            name, count, offset = struct.unpack_from(
                "<3I", chunk, buffer_offset + index * 24
            )
            register = registers.get(text(name))
            if register is None:
                continue
            if count > 4096:
                raise CorruptDataError("Unsafe DXBC constant count")
            for position in range(count):
                variable, start, size = struct.unpack_from(
                    "<3I", chunk, offset + position * variable_size
                )
                if size > 65_536:
                    raise CorruptDataError("Unsafe DXBC constant size")
                label = text(variable)
                for word in range(size // 4):
                    result[register, start // 4 + word] = (
                        label,
                        word // 4,
                        word % 4,
                    )
        return result
    except struct.error as exc:
        raise CorruptDataError("DXBC resource definitions are truncated") from exc


def _run(
    graph: ExpressionGraph,
    data: bytes,
    input_value: Callable[[int, int], Expression],
    constant_value: Callable[[str, int, int], Expression],
    sample_value: Callable[
        [str, int, int, Expression, Expression], Expression
    ],
) -> dict[tuple[int, int], Expression]:
    """Follow a program and return (output register, component) values.

    ``input_value(semantic index, component)`` supplies interpolators or
    vertex fields, ``constant_value(name, element, component)`` shader
    constants, and ``sample_value(name, register, component, u, v)`` texture
    reads. Shadow lookups count as fully lit, and faces as seen from the
    front. A constant read through a vertex index reports its fixed part.
    Cube maps are reflections, which count as lighting, so they read as black.
    Discarded pixels keep their color, because opacity is handled apart.
    """
    variables = _variables(data)
    resources = dxbc.shader_resources(data)
    names = {binding.index: binding.name for binding in resources}
    cube_maps = {
        binding.index
        for binding in resources
        if binding.dimension in _CUBE_DIMENSIONS
    }
    semantics = {
        parameter.register: parameter.semantic_index
        for parameter in dxbc._signature(data, b"ISGN")
        if parameter.semantic.casefold() == "texcoord"
    }
    front_face = {
        parameter.register
        for parameter in dxbc._signature(data, b"ISGN")
        if parameter.semantic.casefold() == "sv_isfrontface"
    }
    state: dict[tuple[int, int, int], Expression] = {}
    branches = []

    def read(operand, component: int) -> Expression:
        component = operand.component(component)
        kind = operand.operand_type
        if kind == dxbc._OPERAND_IMMEDIATE32:
            value = operand.values[component if len(operand.values) > 1 else 0]
            result = graph.constant(value)
        elif kind == dxbc._OPERAND_INPUT:
            semantic = semantics.get(operand.register)
            if semantic is not None:
                result = input_value(semantic, component)
            elif operand.register in front_face:
                result = graph.one
            else:
                # The pixel position has no texture-coordinate semantic.
                result = graph.node(
                    "unknown", "input", operand.register, component
                )
        elif kind == _OPERAND_CONSTANT_BUFFER:
            if len(operand.indices) != 2 or None in operand.indices:
                raise CorruptDataError("Shader indexes a constant dynamically")
            buffer, element = operand.indices
            variable = variables.get((buffer, element * 4 + component))
            if variable is None:
                raise CorruptDataError("Shader reads an undeclared constant")
            result = constant_value(*variable)
        elif kind == dxbc._OPERAND_TEMP:
            result = state.get((kind, operand.register, component), graph.zero)
        else:
            raise CorruptDataError(f"Unsupported shader operand type {kind}")
        modifier = operand.modifier
        if modifier is None or modifier > 3:
            raise CorruptDataError("Unsupported shader operand modifier")
        if modifier & 2:
            result = (
                graph.constant(abs(result.value))
                if result.value is not None
                else graph.maximum(result, graph.negate(result))
            )
        if modifier & 1:
            result = graph.negate(result)
        return result

    def dot(first, second, width: int) -> Expression:
        total = graph.zero
        for component in range(width):
            total = graph.add(
                total,
                graph.mul(read(first, component), read(second, component)),
            )
        return total

    unary = {
        dxbc._OPCODE_MOV: lambda a: a,
        dxbc._OPCODE_ITOF: lambda a: a,
        # Register contents stay numeric, so truncation is the whole effect.
        dxbc._OPCODE_FTOI: lambda a: graph.fold("floor", math.floor, a),
        dxbc._OPCODE_FTOU: lambda a: graph.fold("floor", math.floor, a),
        dxbc._OPCODE_ROUND_NI: lambda a: graph.fold("floor", math.floor, a),
        dxbc._OPCODE_FRC: lambda a: graph.fold(
            "frac", lambda x: x - math.floor(x), a
        ),
        dxbc._OPCODE_SQRT: graph.square_root,
        dxbc._OPCODE_RSQ: lambda a: graph.divide(
            graph.one, graph.square_root(a)
        ),
        dxbc._OPCODE_EXP: lambda a: graph.fold(
            "exp2", lambda x: 2.0 ** min(x, 127.0), a
        ),
        # log2(0) is minus infinity; -126 keeps later powers at zero.
        dxbc._OPCODE_LOG: lambda a: graph.fold(
            "log2", lambda x: math.log2(x) if x > 0.0 else -126.0, a
        ),
    }
    binary = {
        dxbc._OPCODE_ADD: graph.add,
        dxbc._OPCODE_MUL: graph.mul,
        dxbc._OPCODE_DIV: graph.divide,
        dxbc._OPCODE_MIN: graph.minimum,
        dxbc._OPCODE_MAX: graph.maximum,
        _LT: graph.less,
        _GE: lambda a, b: graph.subtract(graph.one, graph.less(a, b)),
        _EQ: graph.equal,
        _NE: lambda a, b: graph.subtract(graph.one, graph.equal(a, b)),
    }

    def write(operand, values: dict[int, Expression], clamp: bool):
        for component, value in values.items():
            state[operand.operand_type, operand.register, component] = (
                graph.saturate(value) if clamp else value
            )

    for instruction in dxbc._instructions(data, all_operands=True):
        opcode, operands = instruction.opcode, instruction.operands
        if opcode in dxbc._DECLARATION_OPCODES or opcode in (_DISCARD, 53):
            continue
        if opcode == _RET:
            if branches:
                raise CorruptDataError("Shader returns inside a branch")
            break
        if opcode == dxbc._OPCODE_IF:
            condition = read(operands[0], 0)
            branches.append([condition, dict(state), None])
            continue
        if opcode == dxbc._OPCODE_ELSE:
            branch = branches[-1]
            branch[2] = dict(state)
            state.clear()
            state.update(branch[1])
            continue
        if opcode == dxbc._OPCODE_ENDIF:
            condition, before, taken = branches.pop()
            other = dict(state) if taken is not None else before
            taken = taken if taken is not None else dict(state)
            state.clear()
            for key in taken.keys() | other.keys():
                state[key] = graph.select(
                    condition,
                    taken.get(key, graph.zero),
                    other.get(key, graph.zero),
                )
            continue
        if not operands:
            raise CorruptDataError(f"Unsupported shader opcode {opcode}")
        if opcode == _IMUL:
            # Skinning only: the result picks a bone. It is never a color.
            for target in operands[:2]:
                if target.operand_type != _OPERAND_NULL:
                    write(
                        target,
                        {
                            c: graph.node("unknown", "integer")
                            for c in dxbc._destination_components(target)
                        },
                        False,
                    )
            continue
        if opcode == _SWAPC:
            values = [
                {
                    c: graph.select(
                        read(operands[2], c), read(a, c), read(b, c)
                    )
                    for c in dxbc._destination_components(target)
                }
                for target, a, b in (
                    (operands[0], operands[4], operands[3]),
                    (operands[1], operands[3], operands[4]),
                )
            ]
            for target, swapped in zip(operands, values):
                write(target, swapped, instruction.saturate)
            continue
        target = operands[0]
        components = dxbc._destination_components(target)
        sources = operands[1:]
        if opcode in unary:
            values = {
                c: unary[opcode](read(sources[0], c)) for c in components
            }
        elif opcode in binary:
            values = {
                c: binary[opcode](read(sources[0], c), read(sources[1], c))
                for c in components
            }
        elif opcode == dxbc._OPCODE_MAD:
            values = {
                c: graph.add(
                    graph.mul(read(sources[0], c), read(sources[1], c)),
                    read(sources[2], c),
                )
                for c in components
            }
        elif opcode == dxbc._OPCODE_MOVC:
            values = {
                c: graph.select(*(read(source, c) for source in sources))
                for c in components
            }
        elif opcode == _AND:
            values = {
                c: graph.bitwise_and(read(sources[0], c), read(sources[1], c))
                for c in components
            }
        elif opcode == _IEQ:
            # Integers are not tracked, but "condition == 0" is a plain NOT.
            values = {}
            for c in components:
                pair = read(sources[0], c), read(sources[1], c)
                if graph.zero not in pair or not all(
                    map(graph.is_condition, pair)
                ):
                    raise CorruptDataError("Unsupported integer comparison")
                values[c] = graph.equal(*pair)
        elif opcode in dxbc._DOT_WIDTHS:
            value = dot(sources[0], sources[1], dxbc._DOT_WIDTHS[opcode])
            values = dict.fromkeys(components, value)
        elif opcode == _SINCOS:
            angle = operands[2]
            for index, (name, function) in enumerate(
                (("sin", math.sin), ("cos", math.cos))
            ):
                if operands[index].operand_type == dxbc._OPERAND_TEMP:
                    write(
                        operands[index],
                        {
                            c: graph.fold(name, function, read(angle, c))
                            for c in dxbc._destination_components(
                                operands[index]
                            )
                        },
                        instruction.saturate,
                    )
            continue
        elif opcode in _SHADOW_OPCODES:
            values = dict.fromkeys(components, graph.one)
        elif opcode in _TEXTURE_OPCODES:
            coordinate, resource = sources[:2]
            if resource.register in cube_maps:
                write(target, dict.fromkeys(components, graph.zero), False)
                continue
            u, v = read(coordinate, 0), read(coordinate, 1)
            values = {
                c: sample_value(
                    names.get(resource.register, ""),
                    resource.register,
                    resource.component(c),
                    u,
                    v,
                )
                for c in components
            }
        else:
            raise CorruptDataError(f"Unsupported shader opcode {opcode}")
        write(target, values, instruction.saturate)
    return {
        (register, component): value
        for (kind, register, component), value in state.items()
        if kind == dxbc._OPERAND_OUTPUT
    }


def _reachable(roots) -> set[Expression]:
    seen: set[Expression] = set()
    pending = list(roots)
    while pending:
        expression = pending.pop()
        if expression not in seen:
            seen.add(expression)
            pending.extend(
                argument
                for argument in expression.args
                if isinstance(argument, Expression)
            )
    return seen


@dataclass(frozen=True)
class ShaderSurface:
    """Color and opacity of one terrain, decal, object, or sky shader.

    Leaves, all in Frostbite axes and world units:

    ``texture(register, component, u, v)`` is a bound texture.
    ``mask(layer)`` is the coverage of one masked layer.
    ``position(axis)`` and ``camera(axis)`` are world positions.
    ``normal(axis)`` is the world normal of an object.
    ``slope(axis)`` is the height gradient along X (0) or Z (2).
    ``uv(component)`` is the decal texture coordinate.
    ``mesh_uv(offset, component)`` is the object texture coordinate stored at
    that byte of the vertex.
    ``mesh_value(offset, code, component)`` is a four-value field stored at
    that byte of an object vertex; the code is that of ``ShaderVertexField``.
    ``vertex(component)`` is the decal vertex value; component 3 is opacity.
    ``direction(axis)`` is the view direction of a sky.
    """

    color: tuple[Expression, Expression, Expression]
    alpha: Expression
    graph: ExpressionGraph

    def expressions(self) -> set[Expression]:
        """Every expression the color and opacity are made of."""
        return _reachable((*self.color, self.alpha))


_WHITE = {"outdoorLightTopColor", "outdoorLightBottomColor"}
_BLACK = {
    "outdoorLightKeyColor",
    "outdoorLightKeySpecularColorAndHemisphereVisibility",
    "pointLightColor0",
    "time",
}


@lru_cache(maxsize=1024)
def is_lit_program(pixel_shader: bytes) -> bool:
    """True for the main pass; other passes write something else."""
    return any(
        name == "outdoorLightTopColor"
        for name, _, _ in _variables(pixel_shader).values()
    )


def is_lit_object_program(vertex_shader: bytes, pixel_shader: bytes) -> bool:
    """Like ``is_lit_program``, but simple objects are lit per vertex."""
    return is_lit_program(pixel_shader) or is_lit_program(vertex_shader)


def _without_highlights(
    graph: ExpressionGraph, channels
) -> list[Expression]:
    """Take out everything that depends on the direction of the sun.

    A highlight is a power of the angle between the sun and the reflected
    view, times a mask, and is added to the color. Light falling on a surface
    needs no care here: the light colors are neutral constants already.

    Sums keep the terms without the sun, and products with it vanish. Setting
    the direction itself to zero is not enough, because the half vector
    between sun and viewer would then still point to the viewer.
    """
    depends: dict[Expression, bool] = {}
    known: dict[Expression, Expression] = {}
    rebuild = {
        "add": graph.add,
        "mul": graph.mul,
        "min": graph.minimum,
        "max": graph.maximum,
    }

    def lit(expression: Expression) -> bool:
        result = depends.get(expression)
        if result is None:
            result = depends[expression] = expression.op == "light" or any(
                lit(argument)
                for argument in expression.args
                if isinstance(argument, Expression)
            )
        return result

    def strip(expression: Expression) -> Expression:
        if not lit(expression):
            return expression
        result = known.get(expression)
        if result is None:
            result = known[expression] = strip_lit(expression)
        return result

    def strip_lit(expression: Expression) -> Expression:
        if expression.op in rebuild:
            return rebuild[expression.op](*map(strip, expression.args))
        if expression.op == "select":
            condition, *branches = expression.args
            a, b = map(strip, branches)
            if a is not b and lit(condition):
                return graph.node("unknown", "sun direction")
            return graph.select(condition, a, b)
        return graph.zero

    return [strip(channel) for channel in channels]


def _reject_unknown(channels):
    unknown = [
        repr(expression)
        for expression in _reachable(channels)
        if expression.op in ("unknown", "mask_uv")
    ]
    if unknown:
        # Sets have no fixed order; always report the same value.
        raise CorruptDataError(
            f"Shader color depends on an unknown value: {min(unknown)}"
        )


def _surface(
    vertex_shader: bytes,
    pixel_shader: bytes,
    vertex_input,
    vertex_constant,
    graph: ExpressionGraph,
) -> ShaderSurface:
    position = [graph.node("position", axis) for axis in range(3)]

    def pixel_constant(element: int, component: int) -> Expression:
        # Element 0 maps world X/Z to the heightfield. A later element holds
        # the height scale, or the sample step and slope scale. Identity
        # values keep every coordinate in world units.
        if component < 2:
            return graph.one
        if element == 0:
            return graph.zero
        return graph.node("unknown", "constants", element, component)

    def step(value: Expression, axis: int) -> float:
        if value is position[axis]:
            return 0.0
        if value.op != "add" or value.args[0] is not position[axis]:
            raise CorruptDataError("Terrain height coordinate is unknown")
        if value.args[1].value is None:
            raise CorruptDataError("Terrain height step is unknown")
        return value.args[1].value

    def height(u: Expression, v: Expression) -> Expression:
        # Offset samples are only subtracted from each other, so the common
        # height can be left out and the rest written as a slope.
        steps = step(u, 0), step(v, 2)
        if steps == (0.0, 0.0):
            return position[1]
        return graph.add(
            graph.mul(graph.node("slope", 0), graph.constant(steps[0])),
            graph.mul(graph.node("slope", 2), graph.constant(steps[1])),
        )

    outputs = _run(
        graph,
        vertex_shader,
        vertex_input,
        vertex_constant,
        lambda name, register, component, u, v: height(u, v),
    )
    registers = {
        parameter.semantic_index: parameter.register
        for parameter in dxbc._signature(vertex_shader, b"OSGN")
        if parameter.semantic.casefold() == "texcoord"
    }

    def interpolated(semantic: int, component: int) -> Expression:
        value = outputs.get((registers.get(semantic, -1), component))
        if value is None:
            raise CorruptDataError("Pixel input has no vertex output")
        return value

    masks = {}

    def constant_value(name: str, element: int, component: int):
        if name in _WHITE:
            return graph.one
        if name in _BLACK:
            return graph.zero
        if name == "cameraPos":
            return graph.node("camera", component)
        if name == "outdoorLightDir":
            return graph.node("light", component)
        if name == "constants":
            return pixel_constant(element, component)
        return graph.node("unknown", name, element, component)

    def sample_value(name, register, component, u, v):
        if "dynamicMask" in name:
            # Written by the running game for craters and tracks.
            return graph.zero
        if name == "texture_heightmap":
            return height(u, v)
        if name == "texture_maskTileMap":
            if (
                u.op != "mask_uv"
                or v.op != "mask_uv"
                or u.args[0] != v.args[0]
                or (u.args[1], v.args[1]) != (0, 1)
            ):
                raise CorruptDataError("Terrain mask coordinate is unknown")
            return graph.node("mask", u.args[0])
        return graph.node("texture", register, component, u, v)

    result = _run(
        graph, pixel_shader, interpolated, constant_value, sample_value
    )
    channels = _without_highlights(
        graph,
        [result.get((0, component), graph.zero) for component in range(4)],
    )
    _reject_unknown(channels)
    return ShaderSurface(tuple(channels[:3]), channels[3], graph)


def terrain_surface(
    vertex_shader: bytes, pixel_shader: bytes
) -> ShaderSurface:
    """Color of one terrain layer combination.

    The vertex program turns integer grid coordinates into a world position
    and a heightfield coordinate, and passes four mask coordinates through.
    With identity constants, both coordinates are the world X/Z position.
    """
    graph = ExpressionGraph()
    position = [graph.node("position", axis) for axis in range(3)]

    def vertex_input(semantic: int, component: int) -> Expression:
        if semantic == 0:
            return position[0 if component == 0 else 2]
        return graph.node(
            "mask_uv", (semantic - 1) * 2 + component // 2, component % 2
        )

    def vertex_constant(name: str, element: int, component: int):
        if name == "constants" and element < 3:
            return (
                graph.one
                if element == 0 or element == 2 and component < 2
                else graph.zero
            )
        return graph.zero

    return _surface(
        vertex_shader,
        pixel_shader,
        vertex_input,
        vertex_constant,
        graph,
    )


def decal_surface(
    vertex_shader: bytes,
    pixel_shader: bytes,
    field_offsets: dict[int, int],
) -> ShaderSurface:
    """Color of one terrain decal, with the stored alpha multiply removed.

    ``field_offsets`` maps vertex semantic indices to byte offsets in the
    28-byte decal vertex.
    """
    graph = ExpressionGraph()
    leaves = {0: "position", 12: "uv", 20: "vertex"}

    def vertex_input(semantic: int, component: int) -> Expression:
        leaf = leaves.get(field_offsets.get(semantic, -1))
        if leaf is None:
            raise CorruptDataError("Terrain decal reads an unknown field")
        return graph.node(leaf, component)

    surface = _surface(
        vertex_shader,
        pixel_shader,
        vertex_input,
        lambda name, element, component: graph.zero,
        graph,
    )
    color = tuple(
        graph.without_factor(channel, surface.alpha)
        for channel in surface.color
    )
    if None in color:
        color = tuple(
            graph.divide(channel, surface.alpha) for channel in surface.color
        )
    return ShaderSurface(color, surface.alpha, graph)


# Usages of vertex fields: the second byte of the field code.
_USAGE_POSITION = 1
_USAGE_BONE_WEIGHTS = 3
_USAGE_NORMAL = 4
_USAGE_TANGENT = 5
_USAGE_BINORMAL = 6
_USAGE_BINORMAL_SIGN = 7
_ENVIRONMENT_MAP = "texture_outdoorLightReflectionEnvmap"
# Field codes without a usage that hold four float or half values: vertex
# colors, layer weights, and the like, as the shader happens to use them.
VERTEX_VALUE_CODES = (4, 8)
# Two unrelated (normal, tangent, binormal) sets to look at an object along.
_OBJECT_FRAMES = (
    ((0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, -1.0)),
    ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)),
)


# Materials that differ only in their textures share programs.
@lru_cache(maxsize=256)
def object_surface(
    vertex_shader: bytes, pixel_shader: bytes, layout, *, transparent: bool
) -> ShaderSurface:
    """Color of one object material, seen straight on and without lighting.

    ``layout`` is the vertex layout of the program. Reflections and highlights
    count as lighting. The normal still darkens grazing views in most shaders,
    so the program is first followed with a fixed normal. If another normal
    gives another color, the shader really uses it, for example to put snow
    on top of a rock, and the normal becomes part of the expression. It is the
    normal of the mesh: without a tangent, normal maps do not bend it.

    ``transparent`` shaders store color times opacity. The opacity is divided
    out again. It is not returned: ``alpha`` is always one.
    """
    graph = ExpressionGraph()

    def channels(*frame):
        return _object_channels(
            graph, vertex_shader, pixel_shader, layout, *frame
        )

    first, second = (
        channels(*([graph.constant(value) for value in axis] for axis in frame))
        for frame in _OBJECT_FRAMES
    )
    if first[:3] != second[:3]:
        first = channels(
            [graph.node("normal", axis) for axis in range(3)],
            [graph.zero] * 3,
            [graph.zero] * 3,
        )
    color, alpha = first[:3], first[3]
    if transparent:
        divided = tuple(
            graph.without_factor(channel, alpha) for channel in color
        )
        if None not in divided:
            color = divided
    _reject_unknown(color)
    if not any(item.op == "texture" for item in _reachable(color)):
        raise CorruptDataError("Shader color uses no texture")
    return ShaderSurface(color, graph.one, graph)


def _object_channels(
    graph: ExpressionGraph,
    vertex_shader: bytes,
    pixel_shader: bytes,
    layout,
    normal: list[Expression],
    tangent: list[Expression],
    binormal: list[Expression],
) -> tuple[Expression, ...]:
    fields = {
        (field.semantic_index, component): (field, lane)
        for field in layout.fields
        for lane, component in enumerate(field.semantic_components)
    }
    position = [graph.node("position", axis) for axis in range(3)]
    vectors = {
        _USAGE_POSITION: [*position, graph.one],
        _USAGE_BONE_WEIGHTS: [graph.one, *[graph.zero] * 3],
        _USAGE_NORMAL: [*normal, graph.one],
        _USAGE_TANGENT: [*tangent, graph.one],
        _USAGE_BINORMAL: [*binormal, graph.one],
        _USAGE_BINORMAL_SIGN: [graph.one],
    }

    def vertex_input(semantic: int, component: int) -> Expression:
        field, lane = fields.get((semantic, component), (None, 0))
        if field is not None:
            if field.is_uv:
                return graph.node("mesh_uv", field.offset, lane)
            if field.code in VERTEX_VALUE_CODES and field.stream == 0:
                return graph.node(
                    "mesh_value", field.offset, field.code, lane
                )
            if field.code >> 8 in vectors:
                return vectors[field.code >> 8][lane]
        return graph.node("unknown", "field", semantic, component)

    def constant_value(name: str, element: int, component: int):
        if name in _WHITE:
            return graph.one
        if name in _BLACK:
            return graph.zero
        if name == "cameraPos" and component < 3:
            return graph.add(position[component], normal[component])
        if name == "outdoorLightDir":
            return graph.node("light", component)
        return graph.node("unknown", name, element, component)

    def vertex_constant(name: str, element: int, component: int):
        # With identity matrices, object space is world space.
        if name == "worldMatrix":
            return graph.constant(float(element == component))
        if name == "boneVectors":
            # Despite the names, these are the matrices: three rows a bone.
            return graph.constant(float(element % 3 == component))
        if name == "boneMatrices":
            # Positive for parts that are shown.
            return graph.one
        if name in ("worldViewProjMatrix", "viewProjMatrix") and element == 3:
            # The view depth. It only fades transparent objects.
            return graph.zero
        if name == "transparentStartAndEndAndClamp":
            return graph.constant((0.0, 1.0, 1.0, 0.0)[component])
        return constant_value(name, element, component)

    def vertex_sample(name, register, component, u, v):
        return graph.node("unknown", "vertex texture", register, component)

    outputs = _run(
        graph, vertex_shader, vertex_input, vertex_constant, vertex_sample
    )
    registers = {
        parameter.semantic_index: parameter.register
        for parameter in dxbc._signature(vertex_shader, b"OSGN")
        if parameter.semantic.casefold() == "texcoord"
    }

    def interpolated(semantic: int, component: int) -> Expression:
        value = outputs.get((registers.get(semantic, -1), component))
        if value is None:
            raise CorruptDataError("Pixel input has no vertex output")
        return value

    def pixel_sample(name, register, component, u, v):
        if name == _ENVIRONMENT_MAP:
            return graph.zero
        return graph.node("texture", register, component, u, v)

    result = _run(
        graph, pixel_shader, interpolated, constant_value, pixel_sample
    )
    return tuple(
        _without_highlights(
            graph,
            [result.get((0, component), graph.zero) for component in range(4)],
        )
    )


SKY_PANORAMA, SKY_PANORAMA_ALPHA = 0, 1
_SKY_TEXTURES = {
    "texture_g_panoramicTexture": SKY_PANORAMA,
    "texture_g_panoramicAlpha": SKY_PANORAMA_ALPHA,
}


def sky_surface(
    pixel_shaders,
    constants: dict[int, tuple[float, float, float, float]],
    textures: set[int],
) -> ShaderSurface:
    """Color of the sky for each view direction, with nothing in front of it.

    The sky shader is compiled once for each set of cloud textures.
    ``textures`` holds the ``SKY_*`` registers to draw and picks the variant.
    """
    graph = ExpressionGraph()
    for pixel_shader in pixel_shaders:
        found = {
            _SKY_TEXTURES[binding.name]
            for binding in dxbc.shader_resources(pixel_shader)
            if binding.name in _SKY_TEXTURES
        }
        if found == textures and any(
            name == "constants"
            for name, _, _ in _variables(pixel_shader).values()
        ):
            break
    else:
        raise CorruptDataError("No sky shader draws this set of textures")

    def constant_value(name: str, element: int, component: int):
        if name == "constants" and element in constants:
            return graph.constant(constants[element][component])
        if name == "cameraPos":
            return graph.zero
        return graph.node("unknown", name, element, component)

    def sample_value(name, register, component, u, v):
        if name in _SKY_TEXTURES:
            return graph.node("texture", _SKY_TEXTURES[name], component, u, v)
        # The depth buffer: with ``constants[1]`` it counts as empty.
        return graph.one

    # Both inputs run from the camera to the sky dome.
    result = _run(
        graph,
        pixel_shader,
        lambda semantic, component: graph.node("direction", component),
        constant_value,
        sample_value,
    )
    channels = [
        result.get((0, component), graph.zero) for component in range(3)
    ]
    _reject_unknown(channels)
    return ShaderSurface(tuple(channels), graph.one, graph)
