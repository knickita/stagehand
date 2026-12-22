"""Scene-owned speaker nodes for the Stagehand audio editor."""

import bpy
from mathutils import Vector

from . import AddStagehandObject, AudioVisualization, Connections
from .RegistrationUtils import (
    safe_append_menu, safe_define_property, safe_register_class,
    safe_remove_menu, safe_remove_property, safe_unregister_class,
)


TREE_TYPE = "StagehandAudioNodeTree"
NODE_TYPE = "StagehandAudioSourceNode"
MUTE_COLOR = (0.75, 0.035, 0.035)
SOLO_COLOR = (0.95, 0.65, 0.015)


def _is_audio_editor(space):
    return space.type == 'NODE_EDITOR' and space.tree_type == TREE_TYPE


def _scene_tree(scene):
    tree = scene.stagehand_audio_graph
    return tree if tree and tree.bl_idname == TREE_TYPE else None


def _selected_speakers(tree):
    if tree is None or tree.bl_idname != TREE_TYPE:
        return []
    return [
        node.stagehand_object for node in tree.nodes
        if node.select and node.bl_idname == NODE_TYPE
        and AudioVisualization._has_audio_source_tag(node.stagehand_object)
    ]


def _sidebar_speaker(active, selected):
    # Box selection can leave Blender's active node outside the selection.
    obj = getattr(active, "stagehand_object", None)
    return selected[0] if selected and obj not in selected else obj


def sidebar_audio_sources(context, owner):
    """Keep edits on the canvas and in popovers local to a single speaker."""
    if getattr(context.region, "type", None) != 'UI':
        return []
    tree = context.space_data.edit_tree
    selected = _selected_speakers(tree)
    return selected if selected and owner == _sidebar_speaker(tree.nodes.active, selected) else []


class STAGEHAND_OT_mute_selected_speakers(bpy.types.Operator):
    bl_idname = "stagehand.mute_selected_speakers"
    bl_label = "Muted"
    bl_description = "Mute all selected speakers, or unmute them if all are muted"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and _is_audio_editor(context.space_data)

    def execute(self, context):
        selected = _selected_speakers(context.space_data.edit_tree)
        if not selected:
            return {'CANCELLED'}
        muted = not all(obj.stagehand.audioMuted for obj in selected)
        AddStagehandObject.apply_audio_value(context, selected, "audioMuted", muted)
        return {'FINISHED'}


def _sync_scene_graph(scene):
    tree = _scene_tree(scene)
    if scene.library:
        return tree, False
    if tree is None:
        tree = bpy.data.node_groups.new(f"{scene.name} Audio Management", TREE_TYPE)
        scene.stagehand_audio_graph = tree
    elif tree.library or any(
        other != scene and _scene_tree(other) == tree for other in bpy.data.scenes
    ):
        tree = tree.copy()
        tree.name = f"{scene.name} Audio Management"
        scene.stagehand_audio_graph = tree

    sources = set(AudioVisualization.scene_audio_sources(scene))
    nodes = {}
    changed = False
    for node in list(tree.nodes):
        if node.bl_idname != NODE_TYPE:
            continue
        obj = node.stagehand_object
        if obj not in sources or obj in nodes:
            tree.nodes.remove(node)
            changed = True
        else:
            nodes[obj] = node

    # Keep manual positions. Fill free slots in a grid around the initial view.
    occupied = {(round(node.location.x / 254), round(node.location.y / 132))
                for node in nodes.values()}
    slot = 0
    for obj in sorted(sources - nodes.keys(), key=lambda o: o.name_full):
        while True:
            col, row = slot % 4 - 2, 1 - slot // 4
            slot += 1
            if (col, row) not in occupied:
                break
        node = tree.nodes.new(NODE_TYPE)
        node.stagehand_object = obj
        node.width = 230
        node.location = (col * 254, row * 132)
        node.select = False
        nodes[obj] = node
        changed = True

    for obj, node in nodes.items():
        if node.label != obj.name:
            node.label = obj.name
            changed = True
        state = obj.stagehand
        color = MUTE_COLOR if state.audioMuted else SOLO_COLOR if state.audioSolo else None
        if node.use_custom_color != bool(color):
            node.use_custom_color = bool(color)
            changed = True
        if color and any(abs(a - b) > 1e-6 for a, b in zip(node.color, color)):
            node.color = color
            changed = True
    return tree, changed


def _sync_open_editors():
    from .PowerManagement import hover

    graphs = {}
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            space = area.spaces.active
            if not _is_audio_editor(space):
                continue
            scene = window.scene
            if scene not in graphs:
                graphs[scene] = _sync_scene_graph(scene)
            tree, changed = graphs[scene]
            if space.node_tree != tree:
                with bpy.context.temp_override(window=window, area=area):
                    space.pin = False
                    space.node_tree = tree
                changed = True
            if changed:
                area.tag_redraw()
    hover.clear_closed_editor()
    return 0.5 if graphs else None


def _organize_nodes(tree):
    speakers = {n.stagehand_object: n for n in tree.nodes
                if n.bl_idname == NODE_TYPE and n.stagehand_object}
    if not speakers:
        return

    # An inclined line array stays in one column, anchored at the top cabinet.
    groups = {}
    for obj, node in speakers.items():
        root = obj
        depth = 0
        while root.parent in speakers and root.get(Connections.AUDIO_ARRAY_PARENT_UID_KEY):
            root = root.parent
            depth += 1
        groups.setdefault(root, []).append((depth, node))

    columns = {}
    for root, members in groups.items():
        pos = root.matrix_world.translation
        # Blender front view looks along +Y, so only world X and Z matter.
        x = round(pos.x, 2)
        columns.setdefault(x, []).append((pos.z, root.name_full, members))

    # Compress long gaps and leave enough room for wide nodes and close stacks.
    placements = []
    left = 0.0
    previous_x = min(columns)
    previous_width = 0.0
    for x, stacks in sorted(columns.items()):
        left += max(previous_width + 32, min((x - previous_x) * 160, 560))
        bottom = float("inf")
        width = 0.0
        for z, _, members in sorted(stacks, key=lambda group: (-group[0], group[1])):
            top = min(z * 160, bottom - 30)
            for _, node in sorted(members, key=lambda item: (item[0], item[1].label)):
                w, h = node.dimensions
                height = h * node.width / w if w and h and not node.hide else 96
                width = max(width, node.width)
                placements.append((node, left, top, height))
                bottom = top - height
                top = bottom - 12
        previous_width, previous_x = width, x

    center_x = (placements[0][1] + left + previous_width) / 2
    center_y = (max(y for _, _, y, _ in placements)
                + min(y - h for _, _, y, h in placements)) / 2
    for node, x, y, _ in placements:
        position = Vector((x - center_x, y - center_y))
        if node.parent:
            position -= node.parent.location_absolute
        node.location = position


class STAGEHAND_OT_organize_audio_nodes(bpy.types.Operator):
    bl_idname = "stagehand.organize_audio_nodes"
    bl_label = "Organize Nodes"
    bl_description = "Arrange speakers in the front view of the stage, keeping each array together"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return (context.space_data is not None and _is_audio_editor(context.space_data)
                and context.scene.library is None)

    def execute(self, context):
        tree, _ = _sync_scene_graph(context.scene)
        _organize_nodes(tree)
        window, area = context.window, context.area
        area.tag_redraw()

        # Blender refreshes node bounds on draw. Framing immediately uses stale bounds.
        def frame_after_draw():
            if window not in bpy.context.window_manager.windows[:] or area not in window.screen.areas[:]:
                return
            space = area.spaces.active
            if not _is_audio_editor(space) or space.node_tree != tree:
                return
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region:
                with bpy.context.temp_override(window=window, area=area, region=region):
                    bpy.ops.node.view_all()

        if tree.nodes:
            bpy.app.timers.register(frame_after_draw, first_interval=0.1)
        return {'FINISHED'}


class StagehandAudioNodeTree(bpy.types.NodeTree):
    bl_idname = TREE_TYPE
    bl_label = "Audio Management"
    bl_icon = 'SPEAKER'

    @classmethod
    def get_from_context(cls, context):
        # Node edits must happen outside Blender's draw callbacks.
        if not bpy.app.timers.is_registered(_sync_open_editors):
            bpy.app.timers.register(_sync_open_editors, first_interval=0.0)
        tree = _scene_tree(context.scene)
        return tree, tree, context.scene


class StagehandAudioSourceNode(bpy.types.Node):
    bl_idname = NODE_TYPE
    bl_label = "Audio Source"
    bl_icon = 'SPEAKER'

    stagehand_object: bpy.props.PointerProperty(type=bpy.types.Object)

    @classmethod
    def poll(cls, tree):
        return tree.bl_idname == TREE_TYPE

    def draw_buttons(self, context, layout):
        obj = self.stagehand_object
        if obj is None:
            return
        state = obj.stagehand
        row = layout.row(align=True)
        row.scale_y = 1.25
        # Flat active buttons expose the red/yellow node background.
        row.prop(state, "audioMuted", text="Mute", toggle=True,
                 icon='STRIP_COLOR_01' if state.audioMuted else 'MUTE_IPO_OFF',
                 emboss=not state.audioMuted)
        row.prop(state, "audioSolo", text="Solo", toggle=True,
                 icon='STRIP_COLOR_03' if state.audioSolo else 'SOLO_OFF',
                 emboss=not state.audioSolo or state.audioMuted)
        row.context_pointer_set("audio_source", obj)
        row.popover(panel="STAGEHAND_PT_audio_source", text="", icon='PREFERENCES')
        row = layout.row(align=True)
        row.prop(state, "audioAttenuation", text="dB")
        row.prop(state, "audioDelayMeters", text="Delay")

    def draw_buttons_ext(self, context, layout):
        selected = _selected_speakers(self.id_data)
        obj = _sidebar_speaker(self, selected)
        if obj is None:
            return
        state = obj.stagehand
        if len(selected) > 1:
            layout.label(text=f"Editing {len(selected)} selected sources", icon='INFO')
            muted = sum(source.stagehand.audioMuted for source in selected)
            icon = 'CHECKBOX_HLT' if muted == len(selected) else 'CHECKBOX_DEHLT'
            text = f"Muted ({muted}/{len(selected)})" if 0 < muted < len(selected) else "Muted"
            layout.operator("stagehand.mute_selected_speakers", text=text, icon=icon, emboss=False)
        else:
            layout.prop(state, "audioMuted")
        layout.prop(state, "audioSolo")
        AddStagehandObject.draw_audio_parameters(layout, state)


class STAGEHAND_PT_audio_source(bpy.types.Panel):
    bl_label = "Audio Source"
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'HEADER'
    bl_ui_units_x = 16

    def draw(self, context):
        obj = getattr(context, "audio_source", None)
        if obj:
            self.layout.label(text=obj.name, icon='SPEAKER')
            AddStagehandObject.draw_audio_parameters(self.layout, obj.stagehand)


def _draw_map_settings(layout, scene, *, compact=False):
    layout.prop(scene, "stagehand_audio_gradient_step", text="Step (dB)" if compact else "Color Step (dB)")
    layout.prop(scene, "stagehand_audio_smooth_gradient", text="Smooth" if compact else "Smooth Gradient", toggle=True)
    layout.prop(scene, "stagehand_audio_overlay_opacity", text="Opacity")
    layout.prop(scene, "stagehand_audio_sound_speed", text="Speed (m/s)" if compact else "Sound Speed (m/s)")


class STAGEHAND_PT_audio_map(bpy.types.Panel):
    bl_label = "Sound Pressure"
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'HEADER'
    bl_ui_units_x = 15

    def draw(self, context):
        layout = self.layout.column(align=True)
        scene = context.scene
        layout.prop(scene, "stagehand_audio_bandwidth")
        layout.prop(scene, "stagehand_audio_frequency", text="Frequency (Hz)")
        if scene.stagehand_audio_bandwidth == 'THIRD_OCTAVE':
            lower, upper = AudioVisualization.third_octave_limits(scene.stagehand_audio_frequency)
            layout.label(text=f"Band: {lower:.1f} - {upper:.1f} Hz")
        layout.prop(scene, "stagehand_audio_max_spl", text="Maximum SPL (dB)")
        _draw_map_settings(layout, scene)


def _draw_header(header, context):
    space = context.space_data
    if not _is_audio_editor(space):
        return
    scene = context.scene
    row = header.layout.row(align=True)
    row.operator("stagehand.organize_audio_nodes", icon='NODETREE')
    row.operator("stagehand.toggle_audio_visualization", text="SPL Map",
                 icon='SOUND', depress=scene.stagehand_audio_visualization_enabled)
    third = scene.stagehand_audio_bandwidth == 'THIRD_OCTAVE'
    width = context.area.width / context.preferences.system.ui_scale - 130
    wide = width >= (1790 if third else 1660)
    if not wide:
        row.popover(panel="STAGEHAND_PT_audio_map", text="", icon='PREFERENCES')
    if width >= 980:
        row.prop(scene, "stagehand_audio_bandwidth", text="")
    row.prop(scene, "stagehand_audio_frequency", text="Center Hz" if third else "Hz")
    if width >= 1150:
        row.prop(scene, "stagehand_audio_max_spl", text="Max SPL (dB)")
    if wide:
        _draw_map_settings(row, scene, compact=True)
    if third and width >= 1350:
        lower, upper = AudioVisualization.third_octave_limits(scene.stagehand_audio_frequency)
        row.label(text=f"{lower:.1f} - {upper:.1f} Hz")
    if space.node_tree:
        sources = [n.stagehand_object for n in space.node_tree.nodes
                   if n.bl_idname == NODE_TYPE and n.stagehand_object]
        active = AudioVisualization.active_audio_sources(sources)
        row.label(text=f"Active {len(active)} / {len(sources)}" if sources else "No audio sources")


classes = (
    StagehandAudioNodeTree, StagehandAudioSourceNode,
    STAGEHAND_OT_mute_selected_speakers,
    STAGEHAND_PT_audio_source, STAGEHAND_PT_audio_map, STAGEHAND_OT_organize_audio_nodes,
)


def register():
    try:
        for cls in classes:
            safe_register_class(cls)
        safe_define_property(bpy.types.Scene, "stagehand_audio_graph",
                             bpy.props.PointerProperty(type=bpy.types.NodeTree))
        safe_append_menu(bpy.types.NODE_HT_header, _draw_header)
    except Exception:
        unregister()
        raise


def unregister():
    if bpy.app.timers.is_registered(_sync_open_editors):
        bpy.app.timers.unregister(_sync_open_editors)
    safe_remove_menu(bpy.types.NODE_HT_header, _draw_header)
    safe_remove_property(bpy.types.Scene, "stagehand_audio_graph")
    for cls in reversed(classes):
        safe_unregister_class(cls)
