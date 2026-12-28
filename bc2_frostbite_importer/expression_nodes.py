# SPDX-License-Identifier: GPL-3.0-or-later

"""Build Blender shader nodes from ``core.shadergraph`` expressions."""

from __future__ import annotations

from .core.shadergraph import Expression, ShaderSurface


_SCALAR_OPERATIONS = {
    "add": "ADD",
    "mul": "MULTIPLY",
    "div": "DIVIDE",
    "min": "MINIMUM",
    "max": "MAXIMUM",
    "lt": "LESS_THAN",
    "eq": "COMPARE",
    "sqrt": "SQRT",
    "exp2": "POWER",
    "log2": "LOGARITHM",
    "frac": "FRACT",
    "floor": "FLOOR",
    "sin": "SINE",
    "cos": "COSINE",
}
_VECTOR_OPERATIONS = {
    "add": "ADD",
    "mul": "MULTIPLY",
    "div": "DIVIDE",
    "min": "MINIMUM",
    "max": "MAXIMUM",
    "frac": "FRACTION",
    "floor": "FLOOR",
    "sin": "SINE",
    "cos": "COSINE",
}
_ROW_NODES = 24


# How image nodes treat coordinates outside 0..1.
_EXTENSIONS = {
    "WRAP": "REPEAT",
    "MIRROR": "MIRROR",
    "CLAMP": "EXTEND",
    "BORDER": "CLIP",
}


def image_extension(address: tuple[str, str]) -> str:
    """Extension for the address modes of U and V.

    An image node has one mode for both, so different modes give a repeat.
    """
    return _EXTENSIONS[address[0]] if len(set(address)) == 1 else "REPEAT"


def vertex_value_attribute(offset: int) -> str:
    """Name the mesh attribute that holds the vertex field at this byte."""
    return f"BC2 Vertex Value {offset}"


class ExpressionNodes:
    """Turns the expressions of one surface into nodes of one material.

    Matching red, green, and blue expressions share vector nodes, which keeps
    the graphs small enough to read and to compile quickly.
    """

    def __init__(
        self,
        node_tree,
        surface: ShaderSurface,
        *,
        images: dict[int, object],
        mask_image: tuple | None = None,
        axis_conversion: bool,
        unit_scale: float,
        uv_flipped: bool = False,
        uv_map: str = "UVMap",
        mesh_uv_maps: dict[int, str] | None = None,
        address_modes: dict[int, tuple[str, str]] | None = None,
        vertex_attribute: str = "",
        world_space: bool = False,
    ):
        """``mesh_uv_maps`` names the UV map of each vertex byte offset, and
        ``address_modes`` the modes of U and V of each texture register.

        ``world_space`` is for objects that are not placed at the origin.
        """
        self.nodes = node_tree.nodes
        self.links = node_tree.links
        self.surface = surface
        self.graph = surface.graph
        self.images = images
        self.mask_image = mask_image
        self.axis_conversion = axis_conversion
        self.unit_scale = unit_scale
        self.uv_flipped = uv_flipped
        self.uv_map = uv_map
        self.mesh_uv_maps = mesh_uv_maps or {}
        self.address_modes = address_modes or {}
        self.vertex_attribute = vertex_attribute
        self.world_space = world_space
        self._scalars: dict[Expression, object] = {}
        self._vectors: dict[tuple, object] = {}
        self._shared: dict[object, object] = {}
        self._count = 0

    def color_socket(self):
        return self._placed(lambda: self.vector(self.surface.color))

    def alpha_socket(self):
        return self._placed(lambda: self.scalar(self.surface.alpha))

    def normal_socket(self, uv_map: str):
        """The normal of the surface, bent by its normal map.

        ``uv_map`` is the UV map that the vertex tangents belong to.
        """
        return self._placed(lambda: self._normal_map(uv_map))

    def _normal_map(self, uv_map: str):
        graph = self.graph
        half = graph.constant(0.5)
        along_u, along_v, outward = self.surface.normal
        if self.uv_flipped:
            along_v = graph.negate(along_v)
        node = self._node("ShaderNodeNormalMap")
        node.space = "TANGENT"
        node.uv_map = uv_map
        self.connect(
            self.vector(
                tuple(
                    graph.add(graph.mul(component, half), half)
                    for component in (along_u, along_v, outward)
                )
            ),
            node.inputs["Color"],
        )
        return node.outputs["Normal"]

    def _placed(self, build):
        """Build nodes, then arrange them in a grid.

        Blender updates the whole tree after every single change, so all
        locations are set in one call.
        """
        first = len(self.nodes)
        result = build()
        locations = [0.0] * (2 * len(self.nodes))
        self.nodes.foreach_get("location", locations)
        for index in range(first, len(self.nodes)):
            locations[2 * index : 2 * index + 2] = (
                -300 - 190 * (self._count % _ROW_NODES),
                -600 - 220 * (self._count // _ROW_NODES),
            )
            self._count += 1
        self.nodes.foreach_set("location", locations)
        return result

    def connect(self, value, socket):
        """Link a socket, or store a constant as the input's own value."""
        if hasattr(value, "is_output"):
            self.links.new(value, socket)
            return
        default = socket.default_value
        if hasattr(default, "__len__"):
            if not isinstance(value, tuple):
                value = (value,) * 3
            value = (*value, 1.0)[: len(default)]
            default = tuple(default)
        # Setting a value updates the whole tree, even if nothing changes.
        if value != default:
            socket.default_value = value

    def _node(self, kind: str):
        node = self.nodes.new(kind)
        node.hide = True
        return node

    def _math(self, operation: str, *values):
        node = self._node("ShaderNodeMath")
        node.operation = operation
        for value, socket in zip(values, node.inputs):
            self.connect(value, socket)
        return node.outputs[0]

    def _vector_math(self, operation: str, *values):
        node = self._node("ShaderNodeVectorMath")
        node.operation = operation
        for value, socket in zip(values, node.inputs):
            self.connect(value, socket)
        return node.outputs["Vector"]

    def _mix(self, data_type: str, condition, a, b):
        node = self._node("ShaderNodeMix")
        node.data_type = data_type
        first = {"FLOAT": 2, "VECTOR": 4}[data_type]
        self.connect(condition, node.inputs[0])
        self.connect(b, node.inputs[first])
        self.connect(a, node.inputs[first + 1])
        return node.outputs[first // 2 - 1]

    def _components(self, key, create):
        """Separate a shared vector source once and return its X, Y, Z."""
        outputs = self._shared.get(key)
        if outputs is None:
            node = self._node("ShaderNodeSeparateXYZ")
            self.links.new(create(), node.inputs[0])
            outputs = self._shared[key] = tuple(node.outputs)
        return outputs

    def _source_axis(self, components, axis: int):
        """Read a Frostbite axis from a Blender-space vector."""
        if not self.axis_conversion:
            return components[axis], 1.0
        return (
            (components[0], 1.0),
            (components[2], 1.0),
            (components[1], -1.0),
        )[axis]

    def _coordinates(self):
        node = self._shared.get("coordinates")
        if node is None:
            node = self._node("ShaderNodeTexCoord")
            self._shared["coordinates"] = node
        return node

    def _geometry(self):
        node = self._shared.get("geometry")
        if node is None:
            node = self._node("ShaderNodeNewGeometry")
            self._shared["geometry"] = node
        return node

    def _position(self):
        if self.world_space:
            return self._geometry().outputs["Position"]
        return self._coordinates().outputs["Object"]

    def _uv(self, key, uv_map: str, component: int):
        def uv_output():
            node = self._node("ShaderNodeUVMap")
            node.uv_map = uv_map
            return node.outputs["UV"]

        value = self._components(key, uv_output)[component]
        if component == 1 and self.uv_flipped:
            return self._math("SUBTRACT", 1.0, value)
        return value

    def _attribute(self, name: str, component: int):
        node = self._shared.get(("attribute", name))
        if node is None:
            node = self._node("ShaderNodeAttribute")
            node.attribute_name = name
            self._shared["attribute", name] = node
        if component == 3:
            return node.outputs["Alpha"]
        return self._components(
            ("attribute color", name), lambda: node.outputs["Color"]
        )[component]

    def _camera(self):
        geometry = self._node("ShaderNodeNewGeometry")
        distance = self._node("ShaderNodeCameraData").outputs["View Distance"]
        offset = self._node("ShaderNodeVectorMath")
        offset.operation = "SCALE"
        self.links.new(geometry.outputs["Incoming"], offset.inputs[0])
        self.links.new(distance, offset.inputs["Scale"])
        return self._vector_math(
            "ADD", self._position(), offset.outputs["Vector"]
        )

    def _leaf(self, expression: Expression):
        op, args = expression.op, expression.args
        if op == "position":
            value, sign = self._source_axis(
                self._components("position", self._position),
                args[0],
            )
            scale = sign / self.unit_scale
            return value if scale == 1.0 else self._math(
                "MULTIPLY", value, scale
            )
        if op == "direction":
            # In a World, generated coordinates are the view direction.
            value, sign = self._source_axis(
                self._components(
                    "direction",
                    lambda: self._coordinates().outputs["Generated"],
                ),
                args[0],
            )
            return value if sign == 1.0 else self._math(
                "MULTIPLY", value, sign
            )
        if op == "camera":
            value, sign = self._source_axis(
                self._components("camera", self._camera), args[0]
            )
            return self._math("MULTIPLY", value, sign / self.unit_scale)
        if op == "normal":
            value, sign = self._source_axis(
                self._components(
                    "world normal",
                    lambda: self._geometry().outputs["Normal"],
                ),
                args[0],
            )
            return value if sign == 1.0 else self._math(
                "MULTIPLY", value, sign
            )
        if op == "slope":
            normal = self._components(
                "normal", lambda: self._coordinates().outputs["Normal"]
            )
            run, sign = self._source_axis(normal, args[0])
            rise, _ = self._source_axis(normal, 1)
            return self._math(
                "DIVIDE",
                self._math("MULTIPLY", run, -sign),
                self._math("MAXIMUM", rise, 0.01),
            )
        if op == "uv":
            return self._uv("uv", self.uv_map, args[0])
        if op == "mesh_uv":
            return self._uv(
                ("mesh uv", args[0]), self.mesh_uv_maps[args[0]], args[1]
            )
        if op == "mesh_value":
            return self._attribute(vertex_value_attribute(args[0]), args[2])
        if op == "vertex":
            return self._attribute(self.vertex_attribute, args[0])
        if op == "mask":
            node = self._mask_node()
            if node is None:
                return 0.0
            if args[0] == 3:
                return node.outputs["Alpha"]
            return self._components("mask color", lambda: node.outputs["Color"])[
                args[0]
            ]
        if op == "texture":
            node = self._texture_node(args[0], args[2], args[3])
            if node is None:
                # An unbound register; mid grey keeps products plausible.
                return 0.5
            if args[1] == 3:
                return node.outputs["Alpha"]
            return self._components(
                ("texture color", args[0], args[2], args[3]),
                lambda: node.outputs["Color"],
            )[args[1]]
        raise ValueError(f"Unknown shader expression: {op}")

    def _image_node(self, image, u: Expression, v: Expression):
        # Source rows run downward, Blender's V runs upward.
        graph = self.graph
        coordinate = self.vector((u, graph.subtract(graph.one, v), None))
        node = self._node("ShaderNodeTexImage")
        node.image = image
        self.connect(coordinate, node.inputs["Vector"])
        return node

    def _clamped(self, value: Expression, size: int) -> Expression:
        """Stop at the center of the first and last texel."""
        graph = self.graph
        edge = 0.5 / max(size, 1)
        return graph.minimum(
            graph.maximum(value, graph.constant(edge)),
            graph.constant(1.0 - edge),
        )

    def _texture_node(self, register: int, u: Expression, v: Expression):
        key = ("texture", register, u, v)
        if key not in self._shared:
            image = self.images.get(register)
            node = None
            if image is not None:
                address = self.address_modes.get(register, ("WRAP", "WRAP"))
                if address[0] != address[1]:
                    u, v = (
                        self._clamped(value, size) if mode == "CLAMP" else value
                        for value, mode, size in zip((u, v), address, image.size)
                    )
                node = self._image_node(image, u, v)
                node.extension = image_extension(address)
                node.label = f"t{register} {image.name}"
                node["bc2_shader_register"] = register
            self._shared[key] = node
        return self._shared[key]

    def _mask_node(self):
        if "mask" not in self._shared:
            node = None
            if self.mask_image is not None:
                image, masks = self.mask_image
                graph = self.graph
                coordinates = []
                for axis, start, size in (
                    (0, masks.min_x, masks.width),
                    (2, masks.min_z, masks.height),
                ):
                    # Stay half a pixel inside each cell: the next cell may
                    # use the same channel for another layer.
                    cell = graph.mul(
                        graph.add(
                            graph.node("position", axis),
                            graph.constant(-start),
                        ),
                        graph.constant(1.0 / masks.cell_size),
                    )
                    half = 0.5 / masks.cell_pixels
                    inside = graph.minimum(
                        graph.maximum(
                            graph.node("frac", cell), graph.constant(half)
                        ),
                        graph.constant(1.0 - half),
                    )
                    coordinates.append(
                        graph.mul(
                            graph.add(graph.node("floor", cell), inside),
                            graph.constant(masks.cell_pixels / size),
                        )
                    )
                node = self._image_node(image, *coordinates)
                node.name = "BC2 terrain layer masks"
                node.label = "Terrain layer masks"
                node.extension = "EXTEND"
            self._shared["mask"] = node
        return self._shared["mask"]

    def scalar(self, expression: Expression):
        if expression.value is not None:
            return expression.value
        known = self._scalars.get(expression)
        if known is None:
            known = self._scalars[expression] = self._build_scalar(expression)
        return known

    def _build_scalar(self, expression: Expression):
        op, args = expression.op, expression.args
        if op == "select":
            condition, a, b = args
            return self._mix(
                "FLOAT",
                self.scalar(condition),
                self.scalar(a),
                self.scalar(b),
            )
        operation = _SCALAR_OPERATIONS.get(op)
        if operation is None:
            return self._leaf(expression)
        if op == "add" and args[0].op == "mul":
            return self._math(
                "MULTIPLY_ADD",
                *(self.scalar(value) for value in args[0].args),
                self.scalar(args[1]),
            )
        values = [self.scalar(value) for value in args]
        if op == "exp2":
            values.insert(0, 2.0)
        elif op == "log2":
            # Blender returns 0 for log(0), which would turn 0 ** n into 1.
            values = [self._math("MAXIMUM", values[0], 2.0**-126), 2.0]
        elif op == "eq":
            values.append(0.0)
        return self._math(operation, *values)

    def vector(self, lanes: tuple):
        """Build three expressions; a lane of None may hold anything."""
        used = [lane for lane in lanes if lane is not None]
        if all(lane.value is not None for lane in used):
            return tuple(
                0.0 if lane is None else lane.value for lane in lanes
            )
        if all(lane is used[0] for lane in used):
            return self.scalar(used[0])
        known = self._vectors.get(lanes)
        if known is None:
            known = self._vectors[lanes] = self._build_vector(lanes, used)
        return known

    def _build_vector(self, lanes: tuple, used: list):
        op = used[0].op
        if all(lane.op == op for lane in used):
            if op == "texture" and None not in lanes:
                sources = {
                    (lane.args[0], lane.args[2], lane.args[3])
                    for lane in lanes
                }
                if len(sources) == 1 and [
                    lane.args[1] for lane in lanes
                ] == [0, 1, 2]:
                    node = self._texture_node(*sources.pop())
                    return 0.5 if node is None else node.outputs["Color"]
            if op == "select" and len({lane.args[0] for lane in used}) == 1:
                return self._mix(
                    "VECTOR",
                    self.scalar(used[0].args[0]),
                    self.vector(self._argument(lanes, 1)),
                    self.vector(self._argument(lanes, 2)),
                )
            if op == "add" and all(lane.args[0].op == "mul" for lane in used):
                products = self._argument(lanes, 0)
                return self._vector_math(
                    "MULTIPLY_ADD",
                    self.vector(self._argument(products, 0)),
                    self.vector(self._argument(products, 1)),
                    self.vector(self._argument(lanes, 1)),
                )
            operation = _VECTOR_OPERATIONS.get(op)
            if operation is not None:
                return self._vector_math(
                    operation,
                    *(
                        self.vector(self._argument(lanes, index))
                        for index in range(len(used[0].args))
                    ),
                )
        node = self._node("ShaderNodeCombineXYZ")
        for lane, socket in zip(lanes, node.inputs):
            if lane is not None:
                self.connect(self.scalar(lane), socket)
        return node.outputs[0]

    @staticmethod
    def _argument(lanes: tuple, index: int) -> tuple:
        return tuple(
            None if lane is None else lane.args[index] for lane in lanes
        )
