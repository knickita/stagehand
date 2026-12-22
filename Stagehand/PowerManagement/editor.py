from collections import defaultdict, deque
from math import sqrt

import bpy

from .. import Connections, ProjectDatabase
from ..LinkTypes import (
    POWER_INPUT_LINK_TYPES,
    POWER_LINK_TYPES,
    THREEPHASE_POWER_LINK_TYPES,
    link_type_label,
)
from ..RegistrationUtils import (
    safe_append_menu,
    safe_define_property,
    safe_register_class,
    safe_remove_menu,
    safe_remove_property,
    safe_unregister_class,
)
from .routing import outlet_load, visible_route_edges
from .scene import MAX_POWER_FOR_LINE, POWER_LINE_LIMIT_PROPERTY, is_power_supply, outlet_phase


TREE_TYPE = "StagehandPowerNodeTree"
NODE_TYPE = "StagehandPowerEquipmentNode"
SCENE_TREE_PROPERTY = "stagehand_power_graph"
BRANCH_KEY = "stagehand_power_split"
POWERED_COLOR = (0.125, 0.375, 0.1875)
UNPOWERED_COLOR = (0.5, 0.125, 0.125)
NODE_COLUMN_GAP = 52
NODE_ROW_GAP = 16
CABLE_LANE_HEIGHT = 32
PHASE_VOLTAGE = 230.0

_scene_selections = {}
_output_load_signatures = {}
_collapse_draw_handler = None


def _scene_tree(scene):
    tree = getattr(scene, SCENE_TREE_PROPERTY, None)
    if tree is not None and tree.bl_idname == TREE_TYPE:
        return tree
    return None


def _scene_equipment(scene):
    equipment = {}
    for obj in scene.objects:
        ports = []
        if Connections.is_stagehand_object(obj):
            ports = [
                (index, link)
                for index, link in enumerate(obj.stagehand.links)
                if link.type in POWER_LINK_TYPES
            ]
        if obj.stagehand.watt > 0 or ports:
            equipment[obj] = ports
    return equipment


def _scene_cables(equipment):
    inputs = []
    outputs = {}
    for obj, ports in equipment.items():
        for index, link in ports:
            if link.type in POWER_INPUT_LINK_TYPES:
                inputs.append((obj, index, link.uid))
            elif link.uid:
                outputs[link.uid] = (obj, index)

    manual = ProjectDatabase.get_connections()
    generated = ProjectDatabase.get_generated_powerlines()
    topology = ProjectDatabase.get_power_line_topology()
    cables = []
    generated_loads = defaultdict(dict)
    for obj, index, uid in inputs:
        # A manually wired input takes precedence over an earlier solver assignment.
        candidates = sorted(manual.get(uid, ()))
        candidates.append(generated.get(uid))
        for candidate in candidates:
            output = outputs.get(candidate)
            if output is not None and output[0] != obj:
                if candidate == generated.get(uid):
                    generated_loads[candidate][uid] = (obj, index)
                else:
                    cables.append((output, (obj, index)))
                break

    for output_uid, loads in generated_loads.items():
        outlet = outputs[output_uid]
        routed_edges = visible_route_edges(topology.get(output_uid, ()), loads)
        used_loads = set()
        for parent, target in routed_edges:
            origin = outlet if parent is None else (f"{output_uid}:{parent}", 0)
            if target in loads:
                used_loads.add(target)
                destination = loads[target]
            else:
                destination = (f"{output_uid}:{target}", 0)
            cables.append((origin, destination))
        cables.extend((outlet, port) for uid, port in loads.items() if uid not in used_loads)
    return cables


def _output_routes(tree):
    downstream = defaultdict(list)
    for link in tree.links:
        if link.is_valid and not link.is_muted:
            downstream[link.from_socket].append(link.to_socket)

    routes = {}
    for outlet in downstream:
        if outlet.node.bl_idname != NODE_TYPE:
            continue
        pending = list(reversed(downstream[outlet]))
        loads = {}
        junctions = {}
        while pending:
            socket = pending.pop()
            node = socket.node
            if node.bl_idname == NODE_TYPE:
                loads[socket] = None
            elif node.bl_idname == "NodeReroute" and node not in junctions:
                # Put the local taps before the continuation of the trunk, regardless
                # of the order Blender stores links on a reroute.
                drops = sorted(
                    downstream.get(node.outputs[0], ()),
                    key=lambda target: target.node.bl_idname == "NodeReroute",
                )
                junctions[node] = drops
                pending.extend(reversed(drops))
        routes[outlet] = (tuple(loads), junctions)
    return routes


def _format_amps(watts):
    amps = watts / PHASE_VOLTAGE
    if 0 < amps < 0.01:
        return "<0.01"
    return f"{amps:.2f}" if 0 < amps < 1 else f"{amps:.1f}"


def _update_output_loads(tree, nodes):
    watts = {node: node.power_watts for node in nodes}
    outputs_by_node = {node: [] for node in nodes}
    phases = {}
    three_phase = set()
    connector_labels = {}
    for node in nodes:
        obj = node.stagehand_object
        for socket in node.outputs:
            port_number = socket.identifier.removeprefix("port_")
            if not port_number.isdecimal() or int(port_number) >= len(obj.stagehand.links):
                continue
            index = int(port_number)
            link = obj.stagehand.links[index]
            outputs_by_node[node].append(socket)
            phases[socket] = outlet_phase(obj, index, link)
            if link.type in THREEPHASE_POWER_LINK_TYPES:
                three_phase.add(socket)
            connector_labels[socket] = link_type_label(link.type).removeprefix("Power Out ")

    signature = (
        tuple((node.as_pointer(), power) for node, power in watts.items()),
        tuple((socket.as_pointer(), phase) for socket, phase in phases.items()),
        tuple((link.from_socket.as_pointer(), link.to_socket.as_pointer(), link.is_valid, link.is_muted)
              for link in tree.links),
    )
    tree_id = tree.as_pointer()
    if _output_load_signatures.get(tree_id) == signature:
        return False

    destinations = {
        outlet: tuple(socket.node for socket in loads)
        for outlet, (loads, _) in _output_routes(tree).items()
    }
    for node, sockets in outputs_by_node.items():
        unassigned = {}
        for number, socket in enumerate(sockets, start=1):
            totals = outlet_load(socket, destinations, outputs_by_node, watts, phases, three_phase)
            if socket in three_phase:
                values = [
                    ("?" if not power else f"{_format_amps(power)}+?")
                    if totals[0] else _format_amps(power)
                    for power in totals[1:]
                ]
                socket.name = f"{number} · L1 {values[0]}  L2 {values[1]}  L3 {values[2]} ≈A"
                if totals[0]:
                    unassigned[socket.identifier] = totals[0]
            else:
                phase_label = f"L{phases[socket]} " if phases[socket] else ""
                socket.name = (
                    f"{number} · {connector_labels[socket]}  {phase_label}"
                    f"≈{_format_amps(totals[0])} A"
                )
        if unassigned or "unassigned_phase_watts" in node:
            node["unassigned_phase_watts"] = unassigned
    _output_load_signatures[tree_id] = signature
    return True


def _canvas_position(node):
    x, y = node.location
    y += getattr(node, "collapse_offset", 0.0)
    parent = node.parent
    while parent is not None:
        x += parent.location.x
        y += parent.location.y
        parent = parent.parent
    return x, y


def _set_canvas_position(node, x, y):
    parent_x, parent_y = _canvas_position(node.parent) if node.parent else (0, 0)
    node.location = (x - parent_x, y - parent_y - getattr(node, "collapse_offset", 0.0))


def _node_widget_metrics():
    system = bpy.context.preferences.system
    scale = system.ui_scale or 1.0
    widget_unit = int(18 * scale + 0.5) + int(2 * (system.pixel_size or 1))
    return scale, widget_unit


def _collapsed_geometry(node):
    sockets_per_side = max(
        sum(socket.enabled and not socket.hide for socket in sockets)
        for sockets in (node.inputs, node.outputs)
    )
    scale, widget_unit = _node_widget_metrics()
    # Blender 5 uses rectangular collapsed nodes. Older versions use a pill.
    if bpy.app.version >= (5, 0, 0):
        half_height = widget_unit * (max(sockets_per_side, 2) / 4 + 0.2)
    else:
        half_height = widget_unit * 0.75 + 5 * max(sockets_per_side - 4, 0)
    # Leave ordinary collapsed nodes with Blender's default alignment.
    top_offset = (half_height - widget_unit / 2) / scale if sockets_per_side > 4 else 0.0
    return top_offset, 2 * half_height / scale


def _anchor_collapsed_node(node):
    offset = _collapsed_geometry(node)[0] if node.hide else 0.0
    correction = node.collapse_offset - offset
    if abs(correction) > 0.001:
        node.location.y += correction
        node.collapse_offset = offset


def _anchor_collapsed_nodes():
    space = bpy.context.space_data
    if not _is_power_editor(space):
        return
    tree = space.edit_tree
    if tree is None or tree.library is not None:
        return
    for node in tree.nodes:
        if node.bl_idname == NODE_TYPE:
            _anchor_collapsed_node(node)


def _node_height(node):
    if node.hide:
        return _collapsed_geometry(node)[1]
    width, height = node.dimensions
    if width > 0 and height > 0:
        return height * node.width / width
    if node.bl_idname != NODE_TYPE:
        return 96  # Audio node before its first draw.
    warning_height = 18 if node.missing_supply else 0
    return 72 + 20 * (len(node.inputs) + len(node.outputs)) + warning_height


def _power_branches(tree, nodes):
    equipment = set(nodes)
    routes = _output_routes(tree)
    downstream = defaultdict(list)
    incoming = set()
    for node in nodes:
        for outlet in node.outputs:
            loads, junctions = routes.get(outlet, ((), {}))
            for socket in loads:
                if socket.node in equipment:
                    # Taps on a shared cable stay in one horizontal row.
                    row = outlet if junctions else socket
                    downstream[node].append((socket.node, row))
                    incoming.add(socket.node)

    connected = incoming | downstream.keys()
    ordered = sorted(nodes, key=lambda node: (node.label.casefold(), node.name))
    isolated = [node for node in ordered if node not in connected]
    roots = [node for node in ordered if node in connected and node not in incoming]
    roots.sort(key=lambda node: not (node.stagehand_object and is_power_supply(node.stagehand_object)))

    # Visit each node once, including shared loads and components with a cycle.
    branches = {}
    forest = []
    for root in roots + [node for node in ordered if node in incoming]:
        if root in branches:
            continue
        forest.append(root)
        pending = [(root, None, None)]
        while pending:
            node, parent, row = pending.pop()
            if node in branches:
                continue
            branches[node] = defaultdict(list)
            if parent is not None:
                branches[parent][row].append(node)
            for child, child_row in reversed(downstream.get(node, ())):
                pending.append((child, node, child_row))
    return forest, branches, isolated


def _arrange_nodes(tree, nodes, x, top):
    forest, branches, isolated = _power_branches(tree, nodes)
    offsets = {}
    widths = {}
    heights = {}
    lanes = {}
    # Measure descendants first so the next outlet starts below the entire branch.
    for node in reversed(branches):
        widths[node] = node.width
        lanes[node] = 0
        depth = 0
        for row in branches[node].values():
            lane = max(lanes[child] for child in row)
            if len(row) > 1:
                lane = CABLE_LANE_HEIGHT
            if depth:
                depth += NODE_ROW_GAP + lane
            else:
                lanes[node] = lane
            right = node.width
            for child in row:
                right += NODE_COLUMN_GAP
                offsets[child] = (right, -depth)
                right += widths[child]
            widths[node] = max(widths[node], right)
            depth += max(heights[child] for child in row)
        heights[node] = max(_node_height(node), depth)

    for index, root in enumerate(forest):
        if index:
            top -= lanes[root]
        pending = [(root, x, top)]
        while pending:
            node, left, y = pending.pop()
            _set_canvas_position(node, left, y)
            for row in reversed(branches[node].values()):
                for child in reversed(row):
                    dx, dy = offsets[child]
                    pending.append((child, left + dx, y + dy))
        top -= heights[root] + NODE_ROW_GAP

    if isolated:
        # A grid keeps uncabled equipment compact even before any lines are generated.
        column_count = max(1, round(sqrt(len(isolated) / 2)))
        for index in range(column_count):
            column = isolated[index::column_count]
            y = top
            for node in column:
                _set_canvas_position(node, x, y)
                y -= _node_height(node) + NODE_ROW_GAP
            x += max(node.width for node in column) + NODE_COLUMN_GAP


def _place_junctions(tree, movable):
    if not movable:
        return
    for loads, junctions in _output_routes(tree).values():
        if not loads or not junctions.keys() & movable:
            continue
        for node, drops in reversed(junctions.items()):
            if node not in movable:
                continue
            taps = []
            continuations = []
            for socket in drops:
                target = socket.node
                x, y = _canvas_position(target)
                if target in junctions:
                    continuations.append((x, y))
                else:
                    taps.append((x, y))
            if taps:
                # Align the split with the fixture's input on the left edge.
                x, y = min(taps)
                _set_canvas_position(node, x, y + CABLE_LANE_HEIGHT / 2)
            elif continuations:
                x, y = min(continuations)
                _set_canvas_position(node, x - NODE_COLUMN_GAP / 2, y)


def _update_power_status(tree, nodes):
    downstream = defaultdict(list)
    for link in tree.links:
        if link.is_valid and not link.is_muted:
            downstream[link.from_node].append(link.to_node)

    powered = {
        node for node in nodes
        if node.stagehand_object is not None and node.outputs and is_power_supply(node.stagehand_object)
    }
    queue = deque(powered)
    while queue:
        for destination in downstream[queue.popleft()]:
            if destination not in powered:
                powered.add(destination)
                queue.append(destination)

    changed = False
    for node in nodes:
        missing_supply = node not in powered
        color = UNPOWERED_COLOR if missing_supply else POWERED_COLOR
        if node.use_custom_color and tuple(node.color) == color and node.missing_supply == missing_supply:
            continue
        node.use_custom_color = True
        node.color = color
        node.missing_supply = missing_supply
        changed = True
    return changed


def _update_tree(tree, equipment, cables, *, arrange_all=False):
    existing = {}
    for node in list(tree.nodes):
        if node.bl_idname != NODE_TYPE:
            continue
        obj = node.stagehand_object
        if obj in equipment and obj not in existing:
            existing[obj] = node
        else:
            tree.nodes.remove(node)
            _scene_selections.pop(tree.as_pointer(), None)

    new_nodes = []
    input_sockets = {}
    output_sockets = {}
    for obj, ports in equipment.items():
        node = existing.get(obj)
        if node is None:
            node = tree.nodes.new(NODE_TYPE)
            node.stagehand_object = obj
            node.width = 220
            node.select = False
            new_nodes.append(node)
        else:
            node.inputs.clear()
            node.outputs.clear()
        node.label = obj.name
        node.power_watts = obj.stagehand.watt

        for index, link in ports:
            is_input = link.type in POWER_INPUT_LINK_TYPES
            collection = node.inputs if is_input else node.outputs
            socket_type = (
                "NodeSocketBool" if link.type in THREEPHASE_POWER_LINK_TYPES else "NodeSocketFloat"
            )
            label = link_type_label(link.type).removeprefix("Power In ").removeprefix("Power Out ")
            socket = collection.new(socket_type, label, identifier=f"port_{index}")
            socket.hide_value = True
            sockets = input_sockets if is_input else output_sockets
            sockets[obj, index] = socket

    branch_keys = {
        endpoint[0]
        for cable in cables
        for endpoint in cable
        if isinstance(endpoint[0], str)
    }
    branches = {}
    for node in list(tree.nodes):
        key = node.get(BRANCH_KEY)
        if key in branch_keys and key not in branches:
            branches[key] = node
        elif key:
            tree.nodes.remove(node)
    movable_branches = set(branches.values()) if arrange_all else set()
    for key in sorted(branch_keys):
        node = branches.get(key)
        if node is None:
            node = tree.nodes.new("NodeReroute")
            node[BRANCH_KEY] = key
            node.select = False
            movable_branches.add(node)
        input_sockets[key, 0] = node.inputs[0]
        output_sockets[key, 0] = node.outputs[0]

    for link in list(tree.links):
        if link.from_node.get(BRANCH_KEY) or link.to_node.get(BRANCH_KEY):
            tree.links.remove(link)

    for output, input_port in cables:
        tree.links.new(output_sockets[output], input_sockets[input_port])

    equipment_nodes = [*existing.values(), *new_nodes]
    _update_power_status(tree, equipment_nodes)
    _output_load_signatures.pop(tree.as_pointer(), None)
    _update_output_loads(tree, equipment_nodes)
    if new_nodes:
        _scene_selections.pop(tree.as_pointer(), None)
    if arrange_all:
        positions = [_canvas_position(node) for node in existing.values()]
        left = min((x for x, _ in positions), default=0)
        top = max((y for _, y in positions), default=0)
        _arrange_nodes(tree, equipment_nodes, left, top)
    elif new_nodes:
        bounds = [(_canvas_position(node), _node_height(node)) for node in existing.values()]
        left = min((position[0] for position, _ in bounds), default=0)
        top = min((position[1] - height - NODE_ROW_GAP for position, height in bounds), default=0)
        _arrange_nodes(tree, new_nodes, left, top)
    _place_junctions(tree, movable_branches)


def _is_power_editor(space):
    return space is not None and space.type == 'NODE_EDITOR' and space.tree_type == TREE_TYPE


def _sync_graph_selection(tree, view_layer):
    selected = frozenset(obj.as_pointer() for obj in view_layer.objects.selected)
    active = view_layer.objects.active
    active_id = active.as_pointer() if active is not None else 0
    selection = (view_layer.as_pointer(), selected, active_id)
    tree_id = tree.as_pointer()
    if _scene_selections.get(tree_id) == selection:
        return False

    active_node = None
    changed = False
    for node in tree.nodes:
        if node.bl_idname != NODE_TYPE:
            continue
        obj = node.stagehand_object
        object_id = obj.as_pointer() if obj is not None else 0
        should_select = object_id in selected
        if node.select != should_select:
            node.select = should_select
            changed = True
        if should_select and object_id == active_id:
            active_node = node

    if tree.nodes.active != active_node:
        tree.nodes.active = active_node
        changed = True
    _scene_selections[tree_id] = selection
    return changed


def _editable_scene_tree(scene, tree):
    if tree is None:
        tree = bpy.data.node_groups.new(f"{scene.name} Power Management", TREE_TYPE)
        setattr(scene, SCENE_TREE_PROPERTY, tree)
    elif tree.library is not None or any(
        other != scene and _scene_tree(other) == tree for other in bpy.data.scenes
    ):
        tree = tree.copy()
        tree.name = f"{scene.name} Power Management"
        setattr(scene, SCENE_TREE_PROPERTY, tree)
    return tree


def _update_scene_graph(scene, tree, equipment, *, arrange_all=False):
    tree = _editable_scene_tree(scene, tree)
    _update_tree(tree, equipment, _scene_cables(equipment), arrange_all=arrange_all)
    tree["total_watts"] = sum(obj.stagehand.watt for obj in equipment)
    return tree


def _show_tree(context, tree):
    space = context.space_data
    if space.node_tree != tree:
        space.pin = False
        space.node_tree = tree
    context.area.tag_redraw()


def refresh_power_graph(context, *, arrange_all=False):
    scene = context.scene
    if scene is None or scene.library is not None:
        return
    tree = _scene_tree(scene)
    space = context.space_data
    in_power_editor = _is_power_editor(space)
    if tree is None and not in_power_editor and not arrange_all:
        return

    tree = _update_scene_graph(scene, tree, _scene_equipment(scene), arrange_all=arrange_all)
    _sync_graph_selection(tree, context.view_layer)
    if in_power_editor:
        _show_tree(context, tree)


def _sync_scene_graph(scene):
    tree = _scene_tree(scene)
    if scene.library is not None:
        return tree, False

    equipment = _scene_equipment(scene)
    if tree is None or tree.library is not None:
        return _update_scene_graph(scene, tree, equipment), True

    nodes = [node for node in tree.nodes if node.bl_idname == NODE_TYPE]
    if len(nodes) != len(equipment) or {node.stagehand_object for node in nodes} != equipment.keys():
        return _update_scene_graph(scene, tree, equipment), True

    changed = _update_power_status(tree, nodes)
    for node in nodes:
        obj = node.stagehand_object
        watts = obj.stagehand.watt
        if node.label != obj.name:
            node.label = obj.name
            changed = True
        if node.power_watts != watts:
            node.power_watts = watts
            changed = True
    changed = _update_output_loads(tree, nodes) or changed

    if changed:
        tree["total_watts"] = sum(obj.stagehand.watt for obj in equipment)
    return tree, changed


def _sync_open_editors():
    from . import hover

    windows = bpy.context.window_manager.windows
    view_layers = {window.scene: window.view_layer for window in windows}
    active_window = bpy.context.window
    if active_window is not None:
        view_layers[active_window.scene] = active_window.view_layer

    graphs = {}
    for window in windows:
        for area in window.screen.areas:
            space = area.spaces.active
            if not _is_power_editor(space):
                continue
            scene = window.scene
            if scene not in graphs:
                tree, changed = _sync_scene_graph(scene)
                if tree is not None and tree.library is None:
                    changed = _sync_graph_selection(tree, view_layers[scene]) or changed
                graphs[scene] = tree, changed
            tree, changed = graphs[scene]
            if tree != space.node_tree:
                with bpy.context.temp_override(window=window, area=area):
                    space.pin = False
                    space.node_tree = tree
                changed = True
            if changed:
                area.tag_redraw()

    visible_trees = {tree.as_pointer() for tree, _ in graphs.values() if tree is not None}
    for tree_id in _scene_selections.keys() - visible_trees:
        del _scene_selections[tree_id]
    for tree_id in _output_load_signatures.keys() - visible_trees:
        del _output_load_signatures[tree_id]
    hover.clear_closed_editor()
    return 0.5 if graphs else None


class StagehandPowerNodeTree(bpy.types.NodeTree):
    bl_idname = TREE_TYPE
    bl_label = "Power Management"
    bl_icon = 'LIGHT'

    @classmethod
    def get_from_context(cls, context):
        # Blender calls this while drawing. Defer graph changes to the main-loop timer.
        if not bpy.app.timers.is_registered(_sync_open_editors):
            bpy.app.timers.register(_sync_open_editors, first_interval=0.0)
        scene = context.scene
        tree = _scene_tree(scene)
        return tree, tree, scene


class StagehandPowerEquipmentNode(bpy.types.Node):
    bl_idname = NODE_TYPE
    bl_label = "Power Equipment"

    stagehand_object: bpy.props.PointerProperty(type=bpy.types.Object)
    power_watts: bpy.props.FloatProperty()
    missing_supply: bpy.props.BoolProperty()
    collapse_offset: bpy.props.FloatProperty(options={'HIDDEN'})

    @classmethod
    def poll(cls, tree):
        return tree.bl_idname == TREE_TYPE

    def draw_buttons(self, context, layout):
        row = layout.row(align=True)
        row.label(text=f"{self.power_watts:g} W")
        if self.stagehand_object is not None:
            operator = row.operator("stagehand.select_power_equipment", text="", icon='RESTRICT_SELECT_OFF')
            operator.object_name = self.stagehand_object.name
        if self.missing_supply:
            layout.label(text="No upstream supply", icon='UNLINKED')

    def draw_buttons_ext(self, context, layout):
        self.draw_buttons(context, layout)
        if not self.outputs:
            return
        layout.label(text="Corrente stimata · 230 V · FP 1")
        unassigned = self.get("unassigned_phase_watts", {})
        for socket in self.outputs:
            layout.label(text=socket.name)
            watts = unassigned.get(socket.identifier, 0.0)
            if watts:
                layout.label(text=f"{watts:g} W senza fase assegnata", icon='INFO')


class STAGEHAND_OT_refresh_power_graph(bpy.types.Operator):
    bl_idname = "stagehand.refresh_power_graph"
    bl_label = "Refresh Graph"
    bl_description = "Read equipment and saved power connections from the active scene"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        scene = context.scene
        return _is_power_editor(context.space_data) and scene is not None and scene.library is None

    def execute(self, context):
        refresh_power_graph(context)
        return {'FINISHED'}


class STAGEHAND_OT_set_power_nodes_collapsed(bpy.types.Operator):
    bl_idname = "stagehand.set_power_nodes_collapsed"
    bl_label = "Collapse or Expand Power Nodes"
    bl_description = "Collapse or expand all equipment in the power graph"
    bl_options = {'UNDO'}

    collapsed: bpy.props.BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        scene = context.scene
        if not _is_power_editor(context.space_data) or scene is None or scene.library is not None:
            return False
        tree = _scene_tree(scene)
        return tree is not None and any(node.bl_idname == NODE_TYPE for node in tree.nodes)

    def execute(self, context):
        scene = context.scene
        tree = _editable_scene_tree(scene, _scene_tree(scene))
        for node in tree.nodes:
            if node.bl_idname == NODE_TYPE:
                node.hide = self.collapsed
                _anchor_collapsed_node(node)
        _show_tree(context, tree)
        return {'FINISHED'}


class STAGEHAND_OT_select_power_equipment(bpy.types.Operator):
    bl_idname = "stagehand.select_power_equipment"
    bl_label = "Select in 3D View"
    bl_description = "Select this equipment in the active view layer"
    bl_options = {'UNDO'}

    object_name: bpy.props.StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _is_power_editor(context.space_data) and context.mode == 'OBJECT'

    def execute(self, context):
        view_layer = context.view_layer
        obj = view_layer.objects.get(self.object_name)
        if obj is None or obj.hide_select or not obj.visible_get(view_layer=view_layer):
            self.report({'WARNING'}, "Equipment is unavailable in the active view layer")
            return {'CANCELLED'}

        obj.select_set(True, view_layer=view_layer)
        if not obj.select_get(view_layer=view_layer):
            self.report({'WARNING'}, "Equipment cannot be selected in the active view layer")
            return {'CANCELLED'}

        for selected in context.selected_objects:
            if selected != obj:
                selected.select_set(False, view_layer=view_layer)
        view_layer.objects.active = obj
        return {'FINISHED'}


def _draw_header(header, context):
    if not _is_power_editor(context.space_data):
        return
    generation = header.layout.row(align=True)
    generation.operator("stagehand.generate_power_lines", icon='LINKED')
    generation.prop(context.scene, POWER_LINE_LIMIT_PROPERTY)
    row = header.layout.row(align=True)
    row.operator("stagehand.set_power_nodes_collapsed", text="Collapse All", icon='TRIA_RIGHT').collapsed = True
    row.operator("stagehand.set_power_nodes_collapsed", text="Expand All", icon='TRIA_DOWN').collapsed = False
    tree = context.space_data.node_tree
    if tree is None or "total_watts" not in tree:
        return
    if tree.nodes:
        row.label(text=f"{tree['total_watts']:g} W total")
    else:
        row.label(text="No electrical equipment in this scene")


classes = (
    StagehandPowerNodeTree,
    StagehandPowerEquipmentNode,
    STAGEHAND_OT_refresh_power_graph,
    STAGEHAND_OT_set_power_nodes_collapsed,
    STAGEHAND_OT_select_power_equipment,
)


def register():
    global _collapse_draw_handler
    try:
        for cls in classes:
            safe_register_class(cls)
        safe_define_property(
            bpy.types.Scene,
            SCENE_TREE_PROPERTY,
            bpy.props.PointerProperty(type=bpy.types.NodeTree),
        )
        safe_define_property(
            bpy.types.Scene,
            POWER_LINE_LIMIT_PROPERTY,
            bpy.props.IntProperty(
                name="Line Limit (W)",
                description="Maximum combined load in watts when grouping equipment on a single-phase power line",
                default=MAX_POWER_FOR_LINE,
                min=1,
                options=set(),
            ),
        )
        safe_append_menu(bpy.types.NODE_HT_header, _draw_header)
        if _collapse_draw_handler is None:
            # Align the collapsed bounds before Blender draws the node and its sockets.
            _collapse_draw_handler = bpy.types.SpaceNodeEditor.draw_handler_add(
                _anchor_collapsed_nodes, (), 'WINDOW', 'PRE_VIEW'
            )
    except Exception:
        unregister()
        raise


def unregister():
    global _collapse_draw_handler
    if _collapse_draw_handler is not None:
        bpy.types.SpaceNodeEditor.draw_handler_remove(_collapse_draw_handler, 'WINDOW')
        _collapse_draw_handler = None
    if bpy.app.timers.is_registered(_sync_open_editors):
        bpy.app.timers.unregister(_sync_open_editors)
    _scene_selections.clear()
    _output_load_signatures.clear()
    safe_remove_menu(bpy.types.NODE_HT_header, _draw_header)
    safe_remove_property(bpy.types.Scene, POWER_LINE_LIMIT_PROPERTY)
    safe_remove_property(bpy.types.Scene, SCENE_TREE_PROPERTY)
    for cls in reversed(classes):
        safe_unregister_class(cls)
