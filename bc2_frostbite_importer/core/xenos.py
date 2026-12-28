# SPDX-License-Identifier: GPL-3.0-or-later

"""Read compiled Xbox 360 shaders.

A shader is a container with a constant table, literal constants, and Xenos
microcode. All values are big-endian. An instruction is three 32-bit words;
control flow packs two 48-bit instructions into the same space.

``run_shader`` follows the arithmetic of a program for ``shadergraph``, and
``alpha_sources`` only the data flow behind the coverage of a pixel shader.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple

from .errors import CorruptDataError


_PIXEL_SHADER_MAGIC = 0x102A1100
_VERTEX_SHADER_MAGIC = 0x102A1101
_USAGE_TEXTURE_COORDINATE = 5
_CONSTANT_CLASS_FLOAT, _CONSTANT_CLASS_SAMPLER = 2, 3
# Bit of the program control word.
_GENERATE_POSITION = 0x40000
_NOTHING: frozenset[tuple[int, int]] = frozenset()

_FLOW_NOP = 0
_FLOW_EXECUTE = 1
_FLOW_EXECUTE_END = 2
# Executions that depend on a constant, and on the predicate.
_FLOW_CONSTANT_CONDITION = {3, 4}
_FLOW_PREDICATE_CONDITION = {5, 6, 13, 14}
_FLOW_EXECUTIONS = {
    _FLOW_EXECUTE,
    _FLOW_EXECUTE_END,
    *_FLOW_CONSTANT_CONDITION,
    *_FLOW_PREDICATE_CONDITION,
}
_FLOW_JUMP = 11
# Allocations and the end of vertex fetching have no effect on values.
_FLOW_IGNORED = {_FLOW_NOP, 12, 15}
_FLOW_ENDS = {_FLOW_EXECUTE_END, 4, 6, 14}

_FETCH_VERTEX, _FETCH_TEXTURE, _FETCH_WEIGHTS = 0, 1, 19
# These set the level of detail of a later fetch and write no register.
_FETCH_SETTINGS = {24, 25, 26}
_DIMENSION_CUBE = 3

# Vector operations by the operand components that one result needs. Others
# work on each component by itself.
_VECTOR_DP4, _VECTOR_DP3, _VECTOR_DP2ADD = 15, 16, 17
_VECTOR_DOT_WIDTHS = {_VECTOR_DP4: 4, _VECTOR_DP3: 3, _VECTOR_DP2ADD: 2}
_VECTOR_MAX4, _VECTOR_MOVE_ADDRESS = 19, 29
# Cube coordinates, the largest component, predicates, kills, and distance.
_VECTOR_ALL_COMPONENTS = range(18, 30)
_VECTOR_KILLS = range(24, 28)
_VECTOR_THREE_OPERANDS = {11, 12, 13, 14, _VECTOR_DP2ADD}
_VECTOR_ONE_OPERAND = {8, 9, 10}

# Scalar operations that also read the previous scalar result.
_SCALAR_USES_PREVIOUS = {1, 3, 4, 26, 32}
_SCALAR_PREDICATES = {27: "eq", 28: "ne", 29: "gt", 30: "ge"}
_SCALAR_KILLS = range(35, 40)
# One constant and one register, whose number is packed into other fields.
_SCALAR_CONSTANT_AND_REGISTER = range(42, 48)
_SCALAR_RETAIN_PREVIOUS = 50


class _Fetch(NamedTuple):
    address: int
    operation: int
    slot: int
    source: int
    source_swizzle: tuple[int, int, int]
    target: int
    # Per target component: 0 to 3 a source component, 4 zero, 5 one, 7 keep.
    target_swizzle: tuple[int, int, int, int]
    dimension: int
    # The predicate value that lets this instruction run, if any.
    predicate: bool | None


class _Operand(NamedTuple):
    is_register: bool
    # All eight bits; registers use the lower six.
    number: int
    swizzle: int
    negative: bool
    absolute: bool

    def component(self, component: int) -> int:
        return (self.swizzle >> 2 * component) + component & 3


class _Alu(NamedTuple):
    operation: int
    operands: tuple[_Operand, _Operand, _Operand]
    vector_target: int
    vector_mask: int
    vector_clamp: bool
    scalar_operation: int
    scalar_target: int
    scalar_mask: int
    scalar_clamp: bool
    exports: bool
    # Exported components that neither unit writes are zero.
    export_zeros: bool
    predicate: bool | None

    @property
    def vector_operands(self) -> tuple[_Operand, ...]:
        if self.operation in _VECTOR_THREE_OPERANDS:
            return self.operands
        return self.operands[: 1 if self.operation in _VECTOR_ONE_OPERAND else 2]

    @property
    def scalar_register(self) -> _Operand:
        """The register of an operation on one constant and one register."""
        source = self.operands[2]
        return source._replace(
            is_register=True,
            number=(
                self.scalar_operation & 1
                | source.is_register << 1
                | source.swizzle & 0x3C
            ),
            swizzle=source.swizzle & 3,
        )


class _Flow(NamedTuple):
    """One control-flow step: either a jump or instructions to run."""

    index: int
    jump_target: int | None
    # The predicate value that this step needs, if any.
    predicate: bool | None
    # The step depends on a constant of the running game.
    on_constant: bool
    instructions: tuple[_Fetch | _Alu, ...]

    @property
    def is_conditional(self) -> bool:
        return self.on_constant or self.predicate is not None


@dataclass(frozen=True)
class XenosShader:
    is_vertex: bool
    flow: tuple[_Flow, ...]
    # Register to (variable name, element); elements are whole registers.
    constants: dict[int, tuple[str, int]]
    literals: dict[int, tuple[float, float, float, float]]
    samplers: dict[int, str]
    # Texture-coordinate semantics: of vertex fetches by their instruction
    # address, of pixel inputs by register, and of vertex outputs by export.
    inputs: dict[int, int]
    outputs: dict[int, int]
    # Pixel shaders: the register that receives the pixel position. The sign
    # of its first component is negative on back faces.
    position_register: int | None = None


def is_xenos(shader: bytes) -> bool:
    return shader[:4] in (b"\x10\x2a\x11\x00", b"\x10\x2a\x11\x01")


def _word(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _microcode(shader: bytes, magic: int) -> tuple[int, ...]:
    """Return the instruction words of a compiled shader."""
    if len(shader) < 36:
        raise CorruptDataError("Xenos shader is too short")
    actual, physical_offset, physical_size = struct.unpack_from(">3I", shader)
    if actual != magic:
        kind = "vertex" if magic == _VERTEX_SHADER_MAGIC else "pixel"
        raise CorruptDataError(
            f"Unsupported Xenos {kind} shader header: 0x{actual:08X}"
        )
    header = _word(shader, 24)
    if header + 8 > len(shader):
        raise CorruptDataError("Xenos shader header is out of range")
    code_offset, code_size = struct.unpack_from(">2I", shader, header)
    start = physical_offset + code_offset
    if (
        code_size % 12
        or code_offset + code_size > physical_size
        or start + code_size > len(shader)
    ):
        raise CorruptDataError("Xenos shader code is out of range")
    return struct.unpack_from(f">{code_size // 4}I", shader, start)


def _decode_fetch(address: int, words: tuple[int, ...]) -> _Fetch:
    first, second, third = words
    return _Fetch(
        address=address,
        operation=first & 0x1F,
        slot=first >> 20 & 0x1F,
        source=first >> 5 & 0x3F,
        source_swizzle=tuple(first >> 26 + 2 * i & 3 for i in range(3)),
        target=first >> 12 & 0x3F,
        target_swizzle=tuple(second >> 3 * i & 7 for i in range(4)),
        dimension=third >> 14 & 3,
        predicate=bool(third >> 31) if second >> 31 else None,
    )


def _decode_alu(words: tuple[int, ...]) -> _Alu:
    first, second, third = words
    absolute_constants = bool(first >> 7 & 1)
    operands = []
    for index, shift in enumerate((16, 8, 0)):
        number = third >> shift & 0xFF
        is_register = bool(third >> 31 - index & 1)
        operands.append(
            _Operand(
                is_register=is_register,
                number=number,
                swizzle=second >> shift & 0xFF,
                negative=bool(second >> 26 - index & 1),
                absolute=(
                    bool(number & 0x80) if is_register else absolute_constants
                ),
            )
        )
    scalar_operation = first >> 26
    if scalar_operation in _SCALAR_CONSTANT_AND_REGISTER:
        # Sign and absolute value count for the constant and the register.
        operands[2] = operands[2]._replace(absolute=absolute_constants)
    exports = bool(first >> 15 & 1)
    return _Alu(
        operation=third >> 24 & 0x1F,
        operands=tuple(operands),
        vector_target=first & 0x3F,
        vector_mask=first >> 16 & 0xF,
        vector_clamp=bool(first >> 24 & 1),
        scalar_operation=scalar_operation,
        scalar_target=first >> 8 & 0x3F,
        scalar_mask=first >> 20 & 0xF,
        scalar_clamp=bool(first >> 25 & 1),
        exports=exports,
        export_zeros=exports and bool(first >> 14 & 1),
        predicate=bool(second >> 27 & 1) if second >> 28 & 1 else None,
    )


def _program(words: tuple[int, ...]) -> tuple[_Flow, ...]:
    """Decode the control flow and the instructions that it runs."""
    count = len(words) // 3
    # Control flow comes first and ends where the first execution starts.
    flow_end = count
    # What a jump can skip does not end the program for certain.
    jump_target = 0
    index = 0
    steps = []
    while index < flow_end * 2:
        first, middle, last = words[index // 2 * 3 : index // 2 * 3 + 3]
        for flow in (
            first | (middle & 0xFFFF) << 32,
            middle >> 16 | last << 16,
        ):
            skippable = index < jump_target
            index += 1
            opcode = flow >> 44
            condition = bool(flow >> 42 & 1)
            if opcode in _FLOW_IGNORED:
                continue
            if opcode == _FLOW_JUMP and flow & 0x1FFF >= index:
                jump_target = max(jump_target, flow & 0x1FFF)
                always = bool(flow >> 13 & 1)
                on_predicate = not always and bool(flow >> 14 & 1)
                steps.append(
                    _Flow(
                        index - 1,
                        flow & 0x1FFF,
                        condition if on_predicate else None,
                        not always and not on_predicate,
                        (),
                    )
                )
                continue
            if opcode not in _FLOW_EXECUTIONS:
                raise CorruptDataError(
                    f"Unsupported Xenos control flow: {opcode}"
                )
            address = flow & 0xFFF
            length = flow >> 12 & 0x7
            if address + length > count:
                raise CorruptDataError("Xenos instructions are out of range")
            if length:
                flow_end = min(flow_end, address)
            instructions = []
            for position in range(address, address + length):
                item = words[position * 3 : position * 3 + 3]
                is_fetch = flow >> 16 + 2 * (position - address) & 1
                instructions.append(
                    _decode_fetch(position, item)
                    if is_fetch
                    else _decode_alu(item)
                )
            steps.append(
                _Flow(
                    index - 1,
                    None,
                    condition if opcode in _FLOW_PREDICATE_CONDITION else None,
                    opcode in _FLOW_CONSTANT_CONDITION,
                    tuple(instructions),
                )
            )
            if opcode in _FLOW_ENDS and not skippable:
                return tuple(steps)
    raise CorruptDataError("Xenos shader has no end")


def _text(data: bytes, offset: int) -> str:
    end = data.find(b"\0", offset)
    if offset >= len(data) or end < 0:
        raise CorruptDataError("Xenos constant name is invalid")
    return data[offset:end].decode("latin-1")


def _constant_table(
    shader: bytes,
) -> tuple[dict[int, tuple[str, int]], dict[int, str]]:
    """Name the float registers and the texture slots."""
    constants: dict[int, tuple[str, int]] = {}
    samplers: dict[int, str] = {}
    table = _word(shader, 16)
    if not table:
        return constants, samplers
    # The size of the table comes first; its offsets count from after it.
    base = table + 4
    count, information = struct.unpack_from(">2I", shader, base + 12)
    if count > 1024:
        raise CorruptDataError("Unsafe Xenos constant count")
    for index in range(count):
        name_offset, register_set, register, register_count = (
            struct.unpack_from(
                ">I3H", shader, base + information + 20 * index
            )
        )
        name = _text(shader, base + name_offset)
        if register_set == _CONSTANT_CLASS_SAMPLER:
            samplers[register] = name
        elif register_set == _CONSTANT_CLASS_FLOAT:
            if register + register_count > 256:
                raise CorruptDataError("Xenos constant is out of range")
            for element in range(register_count):
                constants[register + element] = name, element
    return constants, samplers


def _literals(
    shader: bytes, is_vertex: bool
) -> dict[int, tuple[float, float, float, float]]:
    """Read the numbers that the compiler stored as float registers."""
    literals = {}
    table = _word(shader, 20)
    if not table:
        return literals
    physical_offset = _word(shader, 4)
    position = table + 20
    while _word(shader, position):
        register, count, offset = struct.unpack_from(
            ">2HI", shader, position
        )
        # Pixel shader registers follow those of the vertex shader.
        register -= 0 if is_vertex else 256
        if register < 0 or register + (count + 3) // 4 > 256:
            raise CorruptDataError("Xenos literal is out of range")
        for index in range((count + 3) // 4):
            literals[register + index] = struct.unpack_from(
                ">4f", shader, physical_offset + offset + 16 * index
            )
        position += 8
    return literals


# The variants of a material are checked and followed one after another.
@lru_cache(maxsize=256)
def parse_shader(shader: bytes) -> XenosShader:
    is_vertex = shader[:4] == b"\x10\x2a\x11\x01"
    words = _microcode(
        shader, _VERTEX_SHADER_MAGIC if is_vertex else _PIXEL_SHADER_MAGIC
    )
    try:
        constants, samplers = _constant_table(shader)
        literals = _literals(shader, is_vertex)
        header = _word(shader, 24)
        position_register = None
        if not is_vertex and _word(shader, header + 8) & _GENERATE_POSITION:
            position_register = _word(shader, header + 12) >> 8 & 0xFF
        interpolators = _word(shader, header + 20) >> 5 & 0x1F
        position = header + 32
        inputs = {}
        if is_vertex:
            skipped, elements = struct.unpack_from(">2I", shader, header + 24)
            if skipped > 64 or elements > 64:
                raise CorruptDataError("Unsafe Xenos vertex element count")
            position = header + 36 + 4 * skipped
            for _ in range(elements):
                element = _word(shader, position)
                if element >> 12 & 0xF == _USAGE_TEXTURE_COORDINATE:
                    inputs[element & 0xFFF] = element >> 16 & 0xF
                position += 4
        links = {}
        for _ in range(interpolators):
            link = _word(shader, position)
            if link >> 4 & 0xF == _USAGE_TEXTURE_COORDINATE:
                links[link >> 8 & 0xF] = link & 0xF
            position += 4
    except struct.error as exc:
        raise CorruptDataError("Xenos shader tables are truncated") from exc
    return XenosShader(
        is_vertex=is_vertex,
        flow=_program(words),
        constants=constants,
        literals=literals,
        samplers=samplers,
        inputs=inputs if is_vertex else links,
        outputs=links if is_vertex else {},
        position_register=position_register,
    )


def constant_names(shader: bytes) -> frozenset[str]:
    return frozenset(
        name for name, _ in parse_shader(shader).constants.values()
    )


def sampler_names(shader: bytes) -> frozenset[str]:
    return frozenset(parse_shader(shader).samplers.values())


def run_shader(
    graph,
    shader: bytes,
    input_value: Callable,
    constant_value: Callable,
    sample_value: Callable,
) -> dict:
    """Follow a program and return its output values.

    ``graph`` is a ``shadergraph.ExpressionGraph`` and the other arguments are
    those of the DXBC interpreter there. Keys of the result are (texture
    coordinate semantic, component) for a vertex shader and (render target,
    component) for a pixel shader. Textures are named without ``sampler_``.

    Cube maps are reflections and read as ``graph.reflect()``.
    Shadow maps read as empty, and faces are seen from the front.
    Killed pixels keep their color, because opacity is handled apart. A
    constant read through a vertex index reports its fixed part.
    """
    parsed = parse_shader(shader)
    registers: dict[tuple[int, int], object] = {}
    exports: dict[tuple[int, int], object] = {}
    predicate = graph.zero
    previous = graph.zero
    # The console fills these before the program starts.
    given_registers = {0 if parsed.is_vertex else parsed.position_register}
    if not parsed.is_vertex:
        for register, semantic in parsed.inputs.items():
            for component in range(4):
                registers[register, component] = (
                    lambda s=semantic, c=component: input_value(s, c)
                )
        if parsed.position_register is not None:
            registers[parsed.position_register, 0] = graph.one

    # Conditions that hold, and those that do not, where the program is now.
    known: tuple[set, set] = set(), set()

    def facts(condition) -> tuple[set, set]:
        true, false = set(), set()
        pending = [] if condition is None else [(condition, True)]
        while pending:
            item, holds = pending.pop()
            (true if holds else false).add(item)
            (false if holds else true).add(invert(item))
            if item.op == "eq" and item.args[1] is graph.zero:
                pending.append((item.args[0], not holds))
            elif holds and item.op == "select" and item.args[2] is graph.zero:
                pending.extend((part, True) for part in item.args[:2])
        return true, false

    def resolve(value, true: set, false: set):
        """Leave out what a branch that is not taken here would give."""
        while value.op == "select" and value.args[0] in true | false:
            value = value.args[1 if value.args[0] in true else 2]
        return value

    def stored_value(register: int, component: int):
        """What a register holds, whatever condition applies here."""
        value = registers.get((register, component))
        if value is None:
            # The vertex index, the pixel position, or a value that only an
            # earlier branch wrote.
            return graph.node("unknown", "register", register, component)
        if callable(value):
            value = registers[register, component] = value()
        return value

    def register_value(register: int, component: int):
        return resolve(stored_value(register, component), *known)

    def read(operand: _Operand, component: int):
        component = operand.component(component)
        if operand.is_register:
            value = register_value(operand.number & 0x3F, component)
        elif operand.number in parsed.literals:
            value = graph.constant(parsed.literals[operand.number][component])
        elif operand.number in parsed.constants:
            value = constant_value(
                *parsed.constants[operand.number], component
            )
        else:
            value = graph.node(
                "unknown", "constant", operand.number, component
            )
        if operand.absolute:
            value = (
                graph.constant(abs(value.value))
                if value.value is not None
                else graph.maximum(value, graph.negate(value))
            )
        return graph.negate(value) if operand.negative else value

    def invert(condition):
        return graph.equal(condition, graph.zero)

    def is_greater(value):
        return graph.less(graph.zero, value)

    def is_at_least(value):
        return invert(graph.less(value, graph.zero))

    def truncate(value):
        if value.value is not None:
            return graph.constant(math.trunc(value.value))
        floor = graph.fold("floor", math.floor, value)
        return graph.select(
            graph.less(value, graph.zero),
            graph.negate(
                graph.fold("floor", math.floor, graph.negate(value))
            ),
            floor,
        )

    def fraction(value):
        return graph.fold("frac", lambda x: x - math.floor(x), value)

    def vector(instruction: _Alu, component: int):
        operation = instruction.operation
        operands = instruction.vector_operands
        if operation in _VECTOR_DOT_WIDTHS:
            total = (
                read(operands[2], 0)
                if operation == _VECTOR_DP2ADD
                else graph.zero
            )
            for lane in range(_VECTOR_DOT_WIDTHS[operation]):
                total = graph.add(
                    total,
                    graph.mul(read(operands[0], lane), read(operands[1], lane)),
                )
            return total
        if operation == _VECTOR_MAX4:
            total = read(operands[0], 0)
            for lane in range(1, 4):
                total = graph.maximum(total, read(operands[0], lane))
            return total
        if operation in _VECTOR_ALL_COMPONENTS and (
            operation != _VECTOR_MOVE_ADDRESS
        ):
            return graph.node("unknown", "vector operation", operation)
        a, b, c = (
            *(read(operand, component) for operand in operands),
            None,
            None,
        )[:3]
        if operation == 0:
            return graph.add(a, b)
        if operation == 1:
            return graph.mul(a, b)
        if operation in (2, _VECTOR_MOVE_ADDRESS):
            return graph.maximum(a, b)
        if operation == 3:
            return graph.minimum(a, b)
        if operation == 4:
            return graph.equal(a, b)
        if operation == 5:
            return graph.less(b, a)
        if operation == 6:
            return invert(graph.less(a, b))
        if operation == 7:
            return invert(graph.equal(a, b))
        if operation == 8:
            return fraction(a)
        if operation == 9:
            return truncate(a)
        if operation == 10:
            return graph.fold("floor", math.floor, a)
        if operation == 11:
            return graph.add(graph.mul(a, b), c)
        if operation == 12:
            return graph.select(graph.equal(a, graph.zero), b, c)
        if operation == 13:
            return graph.select(graph.less(a, graph.zero), c, b)
        if operation == 14:
            return graph.select(is_greater(a), b, c)
        raise CorruptDataError(f"Unsupported Xenos vector operation {operation}")

    def scalar(instruction: _Alu):
        operation = instruction.scalar_operation
        last = resolve(previous, *known)
        if operation == _SCALAR_RETAIN_PREVIOUS:
            return last
        source = instruction.operands[2]
        if operation in _SCALAR_CONSTANT_AND_REGISTER:
            a = read(source._replace(is_register=False), 3)
            b = read(instruction.scalar_register, 0)
            operation = {42: 2, 43: 2, 44: 0, 45: 0, 46: 25, 47: 25}[operation]
        else:
            a = read(source, 3)
            b = read(source, 0) if operation in (0, 2, 5, 6, 25) else None
        if operation == 0:
            return graph.add(a, b)
        if operation == 1:
            return graph.add(a, last)
        if operation == 2:
            return graph.mul(a, b)
        if operation in (3, 4):
            # The second form only guards powers of zero, like log2 does.
            return graph.mul(a, last)
        if operation in (5, 23, 24):
            return graph.maximum(a, a if b is None else b)
        if operation == 6:
            return graph.minimum(a, b)
        if operation == 7:
            return graph.equal(a, graph.zero)
        if operation == 8:
            return is_greater(a)
        if operation == 9:
            return is_at_least(a)
        if operation == 10:
            return invert(graph.equal(a, graph.zero))
        if operation == 11:
            return fraction(a)
        if operation == 12:
            return truncate(a)
        if operation == 13:
            return graph.fold("floor", math.floor, a)
        if operation == 14:
            return graph.exponential(a)
        if operation in (15, 16):
            return graph.logarithm(a)
        if operation in (17, 18, 19):
            return graph.divide(graph.one, a)
        if operation in (20, 21, 22):
            return graph.divide(graph.one, graph.square_root(a))
        if operation == 25:
            return graph.subtract(a, b)
        if operation == 26:
            return graph.subtract(a, last)
        if operation in _SCALAR_PREDICATES:
            return invert(tested(_SCALAR_PREDICATES[operation], a))
        if operation in _SCALAR_KILLS:
            return graph.zero
        if operation == 40:
            return graph.square_root(a)
        if operation in (48, 49):
            name, function = (
                ("sin", math.sin) if operation == 48 else ("cos", math.cos)
            )
            return graph.fold(name, function, a)
        raise CorruptDataError(f"Unsupported Xenos scalar operation {operation}")

    def tested(kind: str, value):
        return {
            "eq": lambda: graph.equal(value, graph.zero),
            "ne": lambda: invert(graph.equal(value, graph.zero)),
            "gt": lambda: is_greater(value),
            "ge": lambda: is_at_least(value),
        }[kind]()

    def fetch(instruction: _Fetch) -> dict:
        def source(component: int):
            if instruction.operation == _FETCH_VERTEX:
                semantic = parsed.inputs.get(instruction.address)
                if semantic is None:
                    return graph.node("unknown", "vertex fetch", component)
                return input_value(semantic, component)
            sampler = parsed.samplers.get(instruction.slot, "")
            if sampler.endswith("ShadowmapTexture"):
                if instruction.operation == _FETCH_TEXTURE:
                    return graph.node("far")
                if instruction.operation == _FETCH_WEIGHTS:
                    return graph.zero
            if instruction.operation != _FETCH_TEXTURE:
                return graph.node(
                    "unknown", "texture query", instruction.operation
                )
            if instruction.dimension == _DIMENSION_CUBE:
                return graph.reflect()
            u, v = (
                register_value(instruction.source, lane)
                for lane in instruction.source_swizzle[:2]
            )
            return sample_value(
                sampler.removeprefix("sampler_"),
                instruction.slot,
                component,
                u,
                v,
            )

        constants = {4: graph.zero, 5: graph.one}
        return {
            (instruction.target, component): (
                constants[lane] if lane in constants else source(lane)
            )
            for component, lane in enumerate(instruction.target_swizzle)
            if lane < 6
        }

    def both(first, second):
        """Combine two conditions; None is always true."""
        if first is None or second is None:
            return second if first is None else first
        true, false = facts(first)
        second = resolve(second, true, false)
        if second in true:
            return first
        if second in false:
            return graph.zero
        return graph.select(first, second, graph.zero)

    def store(target: dict, condition, key, value):
        if condition is None:
            target[key] = value
            return
        if target is registers:
            if key not in registers and key[0] not in given_registers:
                # Nothing uses what is in a register before the first write.
                registers[key] = value
                return
            old = stored_value(*key)
        else:
            old = target.get(key, graph.zero)
        # The other half of an if and else, or a second write in the same.
        old = resolve(old, *facts(invert(condition)))
        target[key] = graph.select(condition, value, old)

    # Conditions of the jumps whose target is still ahead.
    skipped: list[tuple[int, object]] = []
    for step in parsed.flow:
        if step.on_constant:
            raise CorruptDataError("Xenos shader branches on a constant")
        skipped = [item for item in skipped if item[0] > step.index]
        guard = None
        for _, condition in skipped:
            guard = both(guard, condition)

        def needs(value: bool | None, guard=guard):
            if value is None:
                return guard
            return both(guard, predicate if value else invert(predicate))

        if step.jump_target is not None:
            # Values change only where the jump is not taken.
            stays = (
                graph.zero
                if step.predicate is None
                else invert(predicate) if step.predicate else predicate
            )
            if guard is not None:
                stays = both(guard, stays)
            skipped.append((step.jump_target, stays))
            continue
        for instruction in step.instructions:
            condition = needs(instruction.predicate)
            if step.predicate is not None:
                condition = both(needs(step.predicate), condition)
            known = facts(condition)
            if isinstance(instruction, _Fetch):
                if instruction.operation not in _FETCH_SETTINGS:
                    for key, value in fetch(instruction).items():
                        store(registers, condition, key, value)
                continue
            values = {
                component: vector(instruction, component)
                for component in range(4)
                if instruction.vector_mask >> component & 1
            }
            if instruction.vector_clamp:
                values = {
                    component: graph.saturate(value)
                    for component, value in values.items()
                }
            result = scalar(instruction)
            if (
                instruction.scalar_clamp
                and instruction.scalar_operation != _SCALAR_RETAIN_PREVIOUS
            ):
                result = graph.saturate(result)
            test = _SCALAR_PREDICATES.get(instruction.scalar_operation)
            passed = (
                None
                if test is None
                else tested(test, read(instruction.operands[2], 3))
            )
            scalar_components = [
                component
                for component in range(4)
                if instruction.scalar_mask >> component & 1
            ]
            if instruction.exports:
                target = instruction.vector_target
                for component in range(4):
                    if component in values:
                        value = (
                            graph.one
                            if component in scalar_components
                            else values[component]
                        )
                    elif component in scalar_components:
                        value = result
                    elif instruction.export_zeros:
                        value = graph.zero
                    else:
                        continue
                    store(exports, condition, (target, component), value)
            else:
                for component, value in values.items():
                    store(
                        registers,
                        condition,
                        (instruction.vector_target, component),
                        value,
                    )
                for component in scalar_components:
                    store(
                        registers,
                        condition,
                        (instruction.scalar_target, component),
                        result,
                    )
            if condition is not None:
                result = graph.select(condition, result, previous)
                if passed is not None:
                    passed = graph.select(condition, passed, predicate)
            previous = result
            if passed is not None:
                predicate = passed
    if not parsed.is_vertex:
        return exports
    return {
        (parsed.outputs[register], component): value
        for (register, component), value in exports.items()
        if register in parsed.outputs
    }


def alpha_sources(pixel_shader: bytes) -> tuple[tuple[int, int], ...]:
    """Texture channels that decide a pixel shader's coverage.

    Returns sorted ``(texture slot, component)`` pairs, like the function of
    the same name for DXBC. The console compares the alpha of the first output
    with the reference of the render state, so that alpha counts together with
    all kill conditions. Texture coordinates do not count as sources. A value
    written under a condition adds to the earlier one, so the result can
    include extra channels but does not lose one.
    """
    registers: dict[tuple[int, int], frozenset[tuple[int, int]]] = {}
    output_alpha = killed = previous = _NOTHING

    def read(operand: _Operand, component: int):
        if not operand.is_register:
            return _NOTHING
        return registers.get(
            (operand.number & 0x3F, operand.component(component)), _NOTHING
        )

    def vector(instruction: _Alu, component: int):
        operation = instruction.operation
        if operation in _VECTOR_ALL_COMPONENTS:
            components = range(4)
        else:
            components = range(_VECTOR_DOT_WIDTHS.get(operation, 0))
        return _NOTHING.union(
            *(
                read(operand, source)
                for operand in instruction.vector_operands
                for source in components or (component,)
            )
        )

    jump_target = 0
    for step in _program(_microcode(pixel_shader, _PIXEL_SHADER_MAGIC)):
        # What a jump can skip counts as conditional up to the target.
        flow_is_conditional = (
            step.index < jump_target or step.is_conditional
        )
        jump_target = max(jump_target, step.jump_target or 0)
        for instruction in step.instructions:
            conditional = (
                flow_is_conditional or instruction.predicate is not None
            )
            written = {}
            if isinstance(instruction, _Fetch):
                is_texture = instruction.operation == _FETCH_TEXTURE
                for component, source in enumerate(instruction.target_swizzle):
                    if source < 6:
                        written[instruction.target, component] = (
                            frozenset({(instruction.slot, source)})
                            if is_texture and source < 4
                            else _NOTHING
                        )
            else:
                operation = instruction.scalar_operation
                if operation == _SCALAR_RETAIN_PREVIOUS:
                    scalar = previous
                elif operation in _SCALAR_CONSTANT_AND_REGISTER:
                    scalar = read(instruction.scalar_register, 0)
                else:
                    source = instruction.operands[2]
                    scalar = read(source, 3) | read(source, 0)
                if operation in _SCALAR_USES_PREVIOUS:
                    scalar |= previous
                if instruction.operation in _VECTOR_KILLS:
                    killed |= vector(instruction, 0)
                if operation in _SCALAR_KILLS:
                    killed |= scalar

                vector_mask = instruction.vector_mask
                scalar_mask = instruction.scalar_mask
                if instruction.exports:
                    # Both units write one output. A component that both masks
                    # name is the constant 1.
                    if instruction.vector_target == 0 and (
                        (vector_mask | scalar_mask) & 8
                    ):
                        if vector_mask & scalar_mask & 8:
                            result = _NOTHING
                        elif vector_mask & 8:
                            result = vector(instruction, 3)
                        else:
                            result = scalar
                        output_alpha = (
                            output_alpha | result if conditional else result
                        )
                else:
                    for component in range(4):
                        if vector_mask >> component & 1:
                            written[instruction.vector_target, component] = (
                                vector(instruction, component)
                            )
                        if scalar_mask >> component & 1:
                            written[instruction.scalar_target, component] = (
                                scalar
                            )
                previous = previous | scalar if conditional else scalar

            for key, sources in written.items():
                registers[key] = (
                    sources | registers.get(key, _NOTHING)
                    if conditional
                    else sources
                )
    return tuple(sorted(output_alpha | killed))
