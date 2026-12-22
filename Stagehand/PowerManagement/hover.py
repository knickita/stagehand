from typing import NamedTuple

import bpy
import gpu
from bpy.app.handlers import persistent
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from .. import AudioManagement
from ..RegistrationUtils import (
    safe_add_handler,
    safe_register_class,
    safe_remove_handler,
    safe_remove_keymaps,
    safe_unregister_class,
)
from . import editor


MANAGEMENT_NODES = {
    editor.TREE_TYPE: editor.NODE_TYPE,
    AudioManagement.TREE_TYPE: AudioManagement.NODE_TYPE,
}


BOX_CORNERS = (
    (-1, -1, -1), (-1, -1, 1), (-1, 1, 1), (-1, 1, -1),
    (1, -1, -1), (1, -1, 1), (1, 1, 1), (1, 1, -1),
)
BOX_EDGES = (
    (0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6),
    (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7),
)


class _Hover(NamedTuple):
    window_id: int
    scene_id: int
    tree_id: int
    target_id: int
    graph_revision: tuple | None
    objects: frozenset[tuple[str, int]]


_keymaps = []
_hover = None
_draw_handler = None


def _contains_mouse(rect, x, y):
    return rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height


def _output_under_mouse(node, left, top, x, y):
    if node.hide or not node.outputs:
        return None

    scale, unit = editor._node_widget_metrics()
    if x < left + (unit // 2) / scale:
        return None

    # Blender draws one label row per visible output after the node header.
    row_top = round(top * scale) - unit - unit // 4
    mouse_y = y * scale
    sockets = list(node.outputs)
    for index, socket in enumerate(sockets):
        if not socket.enabled or socket.hide:
            continue
        row_bottom = row_top - unit
        if row_bottom <= mouse_y <= row_top:
            return socket
        row_top = row_bottom
        if index + 1 < len(sockets) and (bpy.app.version < (5, 0, 0) or sockets[index + 1].enabled):
            row_top = int(row_top - unit * 0.1)
    return None


def _target_under_mouse(window, mouse_x, mouse_y):
    area = next((area for area in window.screen.areas if _contains_mouse(area, mouse_x, mouse_y)), None)
    if area is None or area.type != 'NODE_EDITOR':
        return None
    node_type = MANAGEMENT_NODES.get(area.spaces.active.tree_type)
    if node_type is None:
        return None

    region = None
    for candidate in area.regions:
        if candidate.width <= 1 or candidate.height <= 1 or not _contains_mouse(candidate, mouse_x, mouse_y):
            continue
        if candidate.type != 'WINDOW':
            return None
        region = candidate

    tree = area.spaces.active.edit_tree
    if region is None or tree is None:
        return None

    view_x, view_y = region.view2d.region_to_view(mouse_x - region.x, mouse_y - region.y)
    scale = bpy.context.preferences.system.ui_scale or 1.0
    view_x /= scale
    view_y /= scale

    active = tree.nodes.active
    hovered_node = None
    for node in reversed(list(tree.nodes)):
        if node.bl_idname != node_type:
            continue
        x, top = editor._canvas_position(node)
        if x <= view_x <= x + node.width and top - editor._node_height(node) <= view_y <= top + 5:
            if node == active:
                hovered_node = node
                break
            if hovered_node is None or (node.select and not hovered_node.select):
                hovered_node = node
    if hovered_node is None or node_type == AudioManagement.NODE_TYPE:
        return hovered_node
    x, top = editor._canvas_position(hovered_node)
    outlet = _output_under_mouse(hovered_node, x, top, view_x, view_y)
    return outlet if outlet is not None else hovered_node


def _objects_downstream(outlet):
    routes = editor._output_routes(outlet.id_data)
    visited = {outlet.node}
    pending = [outlet]
    objects = set()
    while pending:
        loads, _ = routes.get(pending.pop(), ((), {}))
        for socket in loads:
            node = socket.node
            if node in visited:
                continue
            visited.add(node)
            if node.stagehand_object is not None:
                objects.add(node.stagehand_object)
            pending.extend(node.outputs)
    return objects


def _redraw_viewports():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _set_hover(window, target):
    global _hover
    is_outlet = isinstance(target, bpy.types.NodeSocket)
    revision = editor._output_load_signatures.get(target.id_data.as_pointer()) if is_outlet else None
    origin = (window.as_pointer(), window.scene.as_pointer(), target.id_data.as_pointer(),
              target.as_pointer(), revision)
    if _hover is not None and _hover[:-1] == origin:
        return
    objects = _objects_downstream(target) if is_outlet else (target.stagehand_object,)
    targets = frozenset((obj.name, obj.as_pointer()) for obj in objects if obj is not None)
    _hover = _Hover(*origin, targets)
    _redraw_viewports()


def _box_vertices(obj):
    corners = tuple(tuple(corner) for corner in obj.bound_box)
    if all(corner == (-1.0, -1.0, -1.0) for corner in corners):
        center = obj.matrix_world.to_translation()
        return [center + Vector(corner) * 0.15 for corner in BOX_CORNERS]
    return [obj.matrix_world @ Vector(corner) for corner in corners]


def _draw_highlight():
    context = bpy.context
    if _hover is None or not _hover.objects or not context.space_data.overlay.show_overlays:
        return
    if context.scene.as_pointer() != _hover.scene_id:
        return

    view_layer = context.view_layer
    depsgraph = context.evaluated_depsgraph_get()
    vertices = []
    edges = []
    for name, object_id in _hover.objects:
        obj = view_layer.objects.get(name)
        if obj is None or obj.as_pointer() != object_id:
            continue
        if not obj.visible_get(view_layer=view_layer, viewport=context.space_data):
            continue
        offset = len(vertices)
        edges.extend((a + offset, b + offset) for a, b in BOX_EDGES)
        vertices.extend(_box_vertices(obj.evaluated_get(depsgraph)))
    if not vertices:
        return

    shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    batch = batch_for_shader(shader, 'LINES', {"pos": vertices}, indices=edges)
    old_depth = gpu.state.depth_test_get()
    old_blend = gpu.state.blend_get()
    try:
        gpu.state.depth_test_set('NONE')
        gpu.state.blend_set('ALPHA')
        shader.bind()
        shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
        shader.uniform_float("lineWidth", 4.5)
        shader.uniform_float("color", (0.12, 0.06, 0.01, 0.95))
        batch.draw(shader)
        shader.uniform_float("lineWidth", 2.5)
        shader.uniform_float("color", (1.0, 0.67, 0.12, 1.0))
        batch.draw(shader)
    finally:
        gpu.state.depth_test_set(old_depth)
        gpu.state.blend_set(old_blend)


class STAGEHAND_OT_track_power_hover(bpy.types.Operator):
    bl_idname = "stagehand.track_power_hover"
    bl_label = "Track Power and Audio Management Hover"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        window = context.window
        return window is not None and (
            _hover is not None or any(
                area.type == 'NODE_EDITOR' and area.spaces.active.tree_type in MANAGEMENT_NODES
                for area in window.screen.areas
            )
        )

    def invoke(self, context, event):
        window = context.window
        if event.type == 'MOUSEMOVE':
            target = _target_under_mouse(window, event.mouse_x, event.mouse_y)
            if target is None:
                _clear_hover()
            else:
                _set_hover(window, target)
        elif event.type == 'WINDOW_DEACTIVATE' and _hover is not None and _hover.window_id == window.as_pointer():
            _clear_hover()
        return {'PASS_THROUGH'}


def clear_closed_editor():
    if _hover is None:
        return
    for window in bpy.context.window_manager.windows:
        if window.as_pointer() != _hover.window_id or window.scene.as_pointer() != _hover.scene_id:
            continue
        for area in window.screen.areas:
            if area.type == 'NODE_EDITOR':
                tree = area.spaces.active.edit_tree
                if tree is not None and tree.as_pointer() == _hover.tree_id:
                    return
    _clear_hover()


@persistent
def _clear_hover(_file=None):
    global _hover
    if _hover is not None:
        _hover = None
        _redraw_viewports()


def register():
    global _draw_handler
    safe_register_class(STAGEHAND_OT_track_power_hover)
    safe_add_handler(bpy.app.handlers.load_pre, _clear_hover)
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is not None and not _keymaps:
        keymap = keyconfig.keymaps.new(name="Window", space_type='EMPTY')
        # A modal operator can consume clicks across the entire Blender window.
        for event_type in ('MOUSEMOVE', 'WINDOW_DEACTIVATE'):
            item = keymap.keymap_items.new(
                STAGEHAND_OT_track_power_hover.bl_idname, event_type, 'ANY', any=True
            )
            _keymaps.append((keymap, item))
    if _draw_handler is None:
        _draw_handler = bpy.types.SpaceView3D.draw_handler_add(_draw_highlight, (), 'WINDOW', 'POST_VIEW')


def unregister():
    global _draw_handler
    safe_remove_keymaps(_keymaps)
    safe_remove_handler(bpy.app.handlers.load_pre, _clear_hover)
    _clear_hover()
    if _draw_handler is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handler, 'WINDOW')
        _draw_handler = None
    safe_unregister_class(STAGEHAND_OT_track_power_hover)
