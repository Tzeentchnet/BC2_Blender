# SPDX-License-Identifier: GPL-3.0-or-later

"""Turn compiled PC and Xbox 360 shaders into the expressions behind them.

How terrain layers, terrain decals, object textures, and the sky blend exists
only in the compiled programs: DXBC on PC, and Xenos microcode, which is read
in ``xenos``, on Xbox 360. Except for the sky, lighting, shadows, and
runtime masks are replaced with neutral constants, and reflections and
highlights are taken out, so what is left is the unlit surface color.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Callable

from . import dxbc, xenos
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
        # What cube maps read as. Reflections count as lighting: black.
        self.reflection = self.zero
        self.has_reflection = False

    def reflect(self) -> Expression:
        """Read an image of the surroundings, such as a cube map."""
        self.has_reflection = True
        return self.reflection

    def node(self, op: str, *args) -> Expression:
        key = (op, args)
        known = self._known.get(key)
        if known is None:
            known = self._known[key] = Expression(op, args)
        return known

    def expressions(self, op: str) -> list[Expression]:
        """Every expression with this operation, used by the result or not."""
        return [known for known in self._known.values() if known.op == op]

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
        return a if a is b else self.fold("min", min, a, b)

    def maximum(self, a: Expression, b: Expression) -> Expression:
        return a if a is b else self.fold("max", max, a, b)

    def exponential(self, a: Expression) -> Expression:
        return self.fold("exp2", lambda x: 2.0 ** min(x, 127.0), a)

    def logarithm(self, a: Expression) -> Expression:
        # log2(0) is minus infinity; -126 keeps later powers at zero.
        return self.fold(
            "log2", lambda x: math.log2(x) if x > 0.0 else -126.0, a
        )

    def saturate(self, a: Expression) -> Expression:
        if self.is_condition(a):
            return a
        return self.minimum(self.maximum(a, self.zero), self.one)

    def less(self, a: Expression, b: Expression) -> Expression:
        if "far" in (a.op, b.op):
            # The depth in an empty shadow map, behind everything else.
            return self.constant(float(a.op != "far"))
        if a is self.zero and b.op == "mul" and b.args[1].value == -1.0:
            # Compilers write 0 as 0 < -|x|, where x can be anything.
            magnitude = b.args[0]
            if magnitude.op == "max" and (
                magnitude.args[1] is self.negate(magnitude.args[0])
            ):
                return self.zero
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


def _run(graph: ExpressionGraph, data: bytes, *values):
    """Follow a program of either platform; see ``_run_dxbc``."""
    if xenos.is_xenos(data):
        return xenos.run_shader(graph, data, *values)
    return _run_dxbc(graph, data, *values)


def _interpolated(
    graph: ExpressionGraph, vertex_shader: bytes, *values
) -> Callable[[int, int], Expression]:
    """Follow a vertex program and return the inputs of its pixel program."""
    outputs = _run(graph, vertex_shader, *values)
    if not xenos.is_xenos(vertex_shader):
        registers = {
            parameter.register: parameter.semantic_index
            for parameter in dxbc._signature(vertex_shader, b"OSGN")
            if parameter.semantic.casefold() == "texcoord"
        }
        outputs = {
            (registers[register], component): value
            for (register, component), value in outputs.items()
            if register in registers
        }

    def value(semantic: int, component: int) -> Expression:
        result = outputs.get((semantic, component))
        if result is None:
            raise CorruptDataError("Pixel input has no vertex output")
        return result

    return value


def _run_dxbc(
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
    Cube maps are reflections and read as ``graph.reflect()``.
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
        dxbc._OPCODE_EXP: graph.exponential,
        dxbc._OPCODE_LOG: graph.logarithm,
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
                write(
                    target, dict.fromkeys(components, graph.reflect()), False
                )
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

    color: tuple[Expression, Expression, Expression] | None
    alpha: Expression | None
    graph: ExpressionGraph
    # Parts of an object that cannot be followed are None, and ``problem``
    # says why there is no color. The rest is only set for objects.
    problem: str = ""
    # Components along rising U, along rising V, and out of the surface. Empty
    # if no normal map bends the light.
    normal: tuple[Expression, ...] | None = None
    # The color is that of a reflection; the surface has no other.
    metallic: bool = False
    # The shader adds neither highlights nor reflections to the color.
    matte: bool = False

    def expressions(self, *parts: str) -> set[Expression]:
        """Every expression that these parts are made of.

        Parts are "color", "alpha", and "normal"; without names, all of them.
        """
        roots = []
        for name in parts or ("color", "alpha", "normal"):
            part = getattr(self, name)
            if part is not None:
                roots.extend(part if isinstance(part, tuple) else (part,))
        return _reachable(roots)


# ``colorScale`` is the exposure of the Xbox 360 frame buffer.
_WHITE = {"outdoorLightTopColor", "outdoorLightBottomColor", "colorScale"}
_BLACK = {
    "outdoorLightKeyColor",
    "outdoorLightKeySpecularColorAndHemisphereVisibility",
    "pointLightColor0",
    "time",
}
# What the running game stores in the named constants of terrain and decal
# shaders. Identity values keep every coordinate in world units.
_TERRAIN_CONSTANTS = {
    # Scale and offset from the heightfield texture to world X/Z.
    "heightmapScaleAndOffsetXZ": (1.0, 1.0, 0.0, 0.0),
    "heightmapWorldScaleY": (1.0, 0.0, 0.0, 0.0),
    # The distance between height samples, and the factor that turns a height
    # difference into a slope.
    "heightmapPixelSizeAndAspect": (1.0, 1.0, 0.0, 0.0),
}


@lru_cache(maxsize=1024)
def is_lit_program(pixel_shader: bytes) -> bool:
    """True for the main pass; other passes write something else."""
    if xenos.is_xenos(pixel_shader):
        return "outdoorLightTopColor" in xenos.constant_names(pixel_shader)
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


def _is_matte(graph: ExpressionGraph) -> bool:
    """True if a followed program has no highlight and no reflection.

    Diffuse light only multiplies and adds the direction of the sun. For a
    highlight, a program also divides by the length of the sum of sun and view
    direction, or raises their angle to a power. Such a program counts as
    glossy even if its highlight is black here.
    """
    return not graph.has_reflection and not any(
        item.op == "light"
        for operation in ("sqrt", "div", "exp2", "log2")
        for item in _reachable(graph.expressions(operation))
    )


def _without_cut_pixels(
    graph: ExpressionGraph, channel: Expression, alpha: Expression
) -> Expression:
    """Leave out the color of pixels that have no opacity.

    Xbox 360 shaders skip the last steps for pixels that the alpha test
    removes, and export whatever is in the register at that point.
    """
    known = {alpha: 0.0}

    def value(expression: Expression) -> float | None:
        if expression not in known:
            values = [
                argument.args[0] if argument.op == "const" else value(argument)
                for argument in expression.args
                if isinstance(argument, Expression)
            ]
            result = None
            if expression.op in ("lt", "eq", "select") and None not in values:
                if expression.op == "select":
                    result = values[1] if values[0] else values[2]
                else:
                    a, b = values
                    result = float(a < b if expression.op == "lt" else a == b)
            known[expression] = result
        return known[expression]

    if channel.op == "select" and value(channel.args[0]) == 0.0:
        return channel.args[1]
    return channel


def _unknown(channels) -> str:
    """The first unknown value that these expressions depend on, or ""."""
    # Sets have no fixed order; always report the same value.
    return min(
        (
            repr(expression)
            for expression in _reachable(channels)
            if expression.op in ("unknown", "mask_uv", "far")
        ),
        default="",
    )


def _reject_unknown(channels):
    unknown = _unknown(channels)
    if unknown:
        raise CorruptDataError(
            f"Shader color depends on an unknown value: {unknown}"
        )


def _surface(
    vertex_shader: bytes,
    pixel_shader: bytes,
    vertex_input,
    vertex_constant,
    graph: ExpressionGraph,
    pixel_constants,
) -> ShaderSurface:
    position = [graph.node("position", axis) for axis in range(3)]
    # The order of the constants differs from shader to shader.
    names = {constant.element: constant.name for constant in pixel_constants}

    def pixel_constant(element: int, component: int) -> Expression:
        name = names.get(element, "constants")
        values = _TERRAIN_CONSTANTS.get(name)
        if values is None:
            return graph.node("unknown", name, element, component)
        return graph.constant(values[component])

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

    interpolated = _interpolated(
        graph,
        vertex_shader,
        vertex_input,
        vertex_constant,
        lambda name, register, component, u, v: height(u, v),
    )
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
        # Only the names on PC start with "texture_".
        name = name.removeprefix("texture_")
        if name.startswith("dynamicMask"):
            # Written by the running game for craters and tracks.
            return graph.zero
        if name == "heightmap":
            return height(u, v)
        if name == "maskTileMap":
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
    return ShaderSurface(
        tuple(channels[:3]), channels[3], graph, matte=_is_matte(graph)
    )


def terrain_surface(
    vertex_shader: bytes, pixel_shader: bytes, pixel_constants
) -> ShaderSurface:
    """Color of one terrain layer combination.

    ``pixel_constants`` are the ``ShaderConstant`` records of the program.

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
        pixel_constants,
    )


def decal_surface(
    vertex_shader: bytes,
    pixel_shader: bytes,
    field_offsets: dict[int, int],
    pixel_constants=(),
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
        pixel_constants,
    )
    color = tuple(
        graph.without_factor(channel, surface.alpha)
        for channel in surface.color
    )
    if None in color:
        color = tuple(
            graph.divide(channel, surface.alpha) for channel in surface.color
        )
    return replace(surface, color=color)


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
# Named constants that place an object on the terrain or read the screen. Their
# defaults are zero and mean nothing.
_PLACEMENT_CONSTANTS = ("cellScaleAndOffset", "dynamicMask", "g_", "heightmap")
# Two unrelated (normal, tangent, binormal) sets to look at an object along.
# Meshes store the binormal, or the sign of tangent x normal.
_OBJECT_FRAMES = (
    ((0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)),
)


# Materials that differ only in their textures share programs.
@lru_cache(maxsize=256)
def object_surface(
    vertex_shader: bytes,
    pixel_shader: bytes,
    layout,
    *,
    transparent: bool,
    vertex_constants=(),
    pixel_constants=(),
) -> ShaderSurface:
    """Color, opacity, and normal map of one object material, without lighting.

    ``layout`` is the vertex layout of the program, and the constants are the
    ``ShaderConstant`` records of its two parameter groups. Values that only
    the running game knows, such as damage and dirt, keep their default, which
    is an intact and clean object. Reflections and highlights count as
    lighting. The normal still darkens grazing views in most shaders,
    so the color is that of a surface seen straight on, and the program is
    first followed with a fixed normal. If another normal
    gives another color, the shader really uses it, for example to put snow
    on top of a rock, and the normal becomes part of the expression. It is the
    normal of the mesh: without a tangent, normal maps do not bend it.

    ``transparent`` shaders store color times opacity. The opacity is divided
    out again. Glass is more opaque at flat angles, so the opacity depends on
    the camera if the shader reads its position.
    """
    graph = ExpressionGraph()

    def channels(*frame, camera=None):
        return _object_channels(
            graph,
            vertex_shader,
            pixel_shader,
            layout,
            vertex_constants,
            pixel_constants,
            *frame,
            camera=camera,
        )

    frames = [
        [[graph.constant(value) for value in axis] for axis in frame]
        for frame in _OBJECT_FRAMES
    ]
    mesh_normal = (
        [graph.node("normal", axis) for axis in range(3)],
        [graph.zero] * 3,
        [graph.zero] * 3,
    )
    first = channels(*frames[0])
    normal = _tangent_normal(graph)
    if first[:3] != channels(*frames[1])[:3]:
        first = channels(*mesh_normal)
    alpha = first[3]
    color = tuple(
        _without_cut_pixels(graph, channel, alpha) for channel in first[:3]
    )
    opacity = None if _unknown([alpha]) else alpha
    metallic = False
    if transparent:
        if alpha.value:
            scale = graph.constant(1.0 / alpha.value)
            color = tuple(graph.mul(channel, scale) for channel in color)
        else:
            divided = tuple(
                graph.without_factor(channel, alpha) for channel in color
            )
            if None not in divided:
                color = divided
        seen = channels(
            *mesh_normal,
            camera=[graph.node("camera", axis) for axis in range(3)],
        )[3]
        if not _unknown([seen]) and any(
            item.op == "camera" for item in _reachable([seen])
        ):
            opacity = seen
    elif all(channel is graph.zero for channel in color):
        # A mirror: show what it does to the light that it reflects. Without
        # a reflection the surface is black, with highlights at most.
        graph.reflection = graph.one
        color = channels(*frames[0])[:3]
        metallic = any(channel is not graph.zero for channel in color)
    problem = ""
    unknown = _unknown(color)
    if unknown:
        problem = f"Shader color depends on an unknown value: {unknown}"
    return ShaderSurface(
        color=None if problem else color,
        alpha=opacity,
        graph=graph,
        problem=problem,
        normal=normal,
        metallic=metallic and not problem,
        matte=_is_matte(graph),
    )


def _tangent_normal(
    graph: ExpressionGraph,
) -> tuple[Expression, ...] | None:
    """The normal map of a program that was followed in the first frame.

    Empty if the program uses none for its light, and None if it does so in a
    way that cannot be followed.

    Every lit program multiplies its normal by the direction of the sun. The
    factors of the three components are the normal, whatever it is made of.
    In the first frame the X axis is the tangent, Y the vertex normal, and Z
    the binormal. Stored tangents point against rising U, and binormals
    against rising V, which starts at the top of a texture.
    """
    factors: dict[Expression, dict[int, Expression] | None] = {}

    def factors_of(expression: Expression) -> dict[int, Expression] | None:
        """Factors by axis, {} without the sun, None for anything else."""
        if expression in factors:
            return factors[expression]
        inner = [
            factors_of(argument)
            for argument in expression.args
            if isinstance(argument, Expression)
        ]
        result: dict[int, Expression] | None = None
        if expression.op == "light":
            result = {expression.args[0]: graph.one}
        elif all(item == {} for item in inner):
            result = {}
        elif None in inner:
            pass
        elif expression.op == "add" and all(inner):
            result = {
                axis: graph.add(
                    inner[0].get(axis, graph.zero),
                    inner[1].get(axis, graph.zero),
                )
                for axis in inner[0].keys() | inner[1].keys()
            }
        elif expression.op == "mul" and {} in inner:
            sun = inner.index({}) ^ 1
            result = {
                axis: graph.mul(factor, expression.args[1 - sun])
                for axis, factor in inner[sun].items()
            }
        factors[expression] = result
        return result

    sums = [item for item in graph.expressions("add") if factors_of(item)]
    parts = {argument for item in sums for argument in item.args}
    found = {
        tuple(factors[item].get(axis, graph.zero) for axis in range(3))
        for item in sums
        if item not in parts
    }
    if not found:
        return ()
    if len(found) != 1:
        return None
    tangent, normal, binormal = found.pop()
    result = [graph.negate(tangent), graph.negate(binormal), normal]
    # Blender normalizes the normal anyway.
    lengths = [
        {item for item in part.args if _is_length(item)}
        if part.op == "mul"
        else set()
        for part in (tangent, binormal, normal)
    ]
    common = set.intersection(*lengths)
    if common:
        length = common.pop()
        result = [graph.without_factor(item, length) for item in result]
    if _unknown(result):
        return None
    if not any(item.op == "texture" for item in _reachable(result)):
        return ()
    return tuple(result)


def _is_length(expression) -> bool:
    """One divided by the length of a vector."""
    return (
        expression.op == "div"
        and expression.args[0].value == 1.0
        and expression.args[1].op == "sqrt"
    )


def _scaled_uv(
    expression: Expression,
) -> tuple[int, int, float, float] | None:
    """Read ``uv * scale + offset`` as (vertex byte, axis, scale, offset)."""
    if expression.op == "mesh_uv":
        return *expression.args, 1.0, 0.0
    if expression.op in ("add", "mul"):
        inner = _scaled_uv(expression.args[0])
        value = expression.args[1].value
        if inner is not None and value is not None:
            position, axis, scale, offset = inner
            if expression.op == "add":
                return position, axis, scale, offset + value
            return position, axis, scale * value, offset * value
    return None


def texture_mappings(vertex_shader: bytes, pixel_shader: bytes, layout):
    """Where an object shader reads each texture.

    Returns sorted (register, vertex byte of the UV, scale, offset) tuples,
    also for normal maps, which leave no trace in the color. Textures that
    are placed in another way are left out.
    """
    graph = ExpressionGraph()
    _object_channels(
        graph,
        vertex_shader,
        pixel_shader,
        layout,
        (),
        (),
        *(
            [graph.constant(value) for value in axis]
            for axis in _OBJECT_FRAMES[0]
        ),
    )
    mappings = set()
    for expression in graph.expressions("texture"):
        register, _, *coordinate = expression.args
        u, v = map(_scaled_uv, coordinate)
        if u is not None and v is not None and (*u[:2], v[1]) == (v[0], 0, 1):
            mappings.add((register, u[0], (u[2], v[2]), (u[3], v[3])))
    return tuple(sorted(mappings))


@lru_cache(maxsize=1024)
def _sampler_registers(pixel_shader: bytes) -> tuple[tuple[int, int], ...]:
    """Pairs of texture and sampler registers that a PC shader combines."""
    return tuple(
        dict.fromkeys(
            (instruction.operands[2].register, instruction.operands[3].register)
            for instruction in dxbc._instructions(
                pixel_shader, all_operands=True
            )
            if instruction.opcode in _TEXTURE_OPCODES - {_LD}
        )
    )


def address_modes(pixel_shader: bytes, samplers) -> dict[int, tuple[str, str]]:
    """Address modes of U and V by texture register.

    ``samplers`` are the ``ShaderSampler`` records of the program. A texture
    that is read in several ways is left out.
    """
    modes = {sampler.register: sampler.address for sampler in samplers}
    if not modes or xenos.is_xenos(pixel_shader):
        return modes
    found: dict[int, set] = {}
    for texture, sampler in _sampler_registers(pixel_shader):
        if sampler in modes:
            found.setdefault(texture, set()).add(modes[sampler])
    return {
        texture: next(iter(values))
        for texture, values in found.items()
        if len(values) == 1
    }


def _object_channels(
    graph: ExpressionGraph,
    vertex_shader: bytes,
    pixel_shader: bytes,
    layout,
    vertex_constants,
    pixel_constants,
    normal: list[Expression],
    tangent: list[Expression],
    binormal: list[Expression],
    camera: list[Expression] | None = None,
) -> tuple[Expression, ...]:
    fields = {
        (field.semantic_index, component): (field, lane)
        for field in layout.fields
        for lane, component in enumerate(field.semantic_components)
    }
    position = [graph.node("position", axis) for axis in range(3)]
    vectors = {
        _USAGE_POSITION: [*position, graph.one],
        # Four bytes that the shader divides by 255: one bone moves it all.
        _USAGE_BONE_WEIGHTS: [graph.constant(255.0), *[graph.zero] * 3],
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
        elif component == 3 and (semantic, 2) in fields:
            # What the hardware reads from a field with three values.
            return graph.one
        return graph.node("unknown", "field", semantic, component)

    def constant_value(
        name: str, element: int, component: int, named=pixel_constants
    ):
        if name in _WHITE:
            return graph.one
        if name in _BLACK:
            return graph.zero
        if name == "cameraPos" and component < 3:
            if camera is not None:
                return camera[component]
            # Straight in front of the surface.
            return graph.add(position[component], normal[component])
        if name == "outdoorLightDir":
            return graph.node("light", component)
        if name == "constants":
            for constant in named:
                if constant.element != element:
                    continue
                if constant.name == "sunDir":
                    return graph.node("light", component)
                if constant.name == "fadeFactor":
                    # One is an object that is not fading out.
                    return graph.one
                if constant.name.startswith(_PLACEMENT_CONSTANTS):
                    return graph.node("unknown", constant.name, component)
                return graph.constant(constant.default[component])
        return graph.node("unknown", name, element, component)

    is_xenos = xenos.is_xenos(vertex_shader)

    def vertex_constant(name: str, element: int, component: int):
        # With identity matrices, object space is world space.
        if name == "worldMatrix":
            return graph.constant(float(element == component))
        if name == "boneVectors":
            # Despite the names, these are the matrices: three rows a bone.
            return graph.constant(float(element % 3 == component))
        if name == "boneMatrices":
            if is_xenos:
                # Three registers a bone, one for each axis of the result.
                return graph.constant(float(element % 3 == component))
            # Positive for parts that are shown.
            return graph.one
        if name in ("worldViewProjMatrix", "viewProjMatrix") and element == 3:
            # The view depth. It only fades transparent objects.
            return graph.zero
        if name == "transparentStartAndEndAndClamp":
            return graph.constant((0.0, 1.0, 1.0, 0.0)[component])
        return constant_value(name, element, component, vertex_constants)

    def vertex_sample(name, register, component, u, v):
        return graph.node("unknown", "vertex texture", register, component)

    interpolated = _interpolated(
        graph, vertex_shader, vertex_input, vertex_constant, vertex_sample
    )

    def pixel_sample(name, register, component, u, v):
        if name == _ENVIRONMENT_MAP:
            return graph.reflect()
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


def _sky_program_uses(pixel_shader: bytes) -> tuple[set[int] | None, bool]:
    """Panorama textures of a sky program, and whether it reads the level's
    constants. The textures are None if it also draws volume clouds."""
    if xenos.is_xenos(pixel_shader):
        # Only seen without a panorama, so the names of one are unknown.
        plain = xenos.sampler_names(pixel_shader) <= {"sampler_DepthBuffer"}
        return (
            set() if plain else None,
            "constants" in xenos.constant_names(pixel_shader),
        )
    return (
        {
            _SKY_TEXTURES[binding.name]
            for binding in dxbc.shader_resources(pixel_shader)
            if binding.name in _SKY_TEXTURES
        },
        any(
            name == "constants"
            for name, _, _ in _variables(pixel_shader).values()
        ),
    )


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
        if _sky_program_uses(pixel_shader) == (textures, True):
            break
    else:
        raise CorruptDataError("No sky shader draws this set of textures")

    def constant_value(name: str, element: int, component: int):
        if name == "constants" and element in constants:
            return graph.constant(constants[element][component])
        if name == "cameraPos":
            return graph.zero
        if name == "colorScale":
            return graph.one
        if name == "xenonTilingScaleAndOffsetNormalized":
            # Only moves the place where the depth buffer is read.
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
