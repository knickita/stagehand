"""Run with blender --factory-startup --background --python-exit-code 1 --python this_file.py."""
import json
import sys
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from Stagehand import AddStagehandObject as objects, AudioManagement as editor, AudioVisualization as audio, Connections


def setup():
    objects.register()
    audio.register()
    editor.register()
    items = json.loads((ROOT / "Catalogue.json").read_text(encoding="utf-8"))["items"]
    assets = {item["uniqueId"]: item for item in items}
    speakers = []
    for asset_id in (1, 1, 68, 68):
        asset = assets[asset_id]
        obj = bpy.data.objects.new(asset["name"], None)
        bpy.context.scene.collection.objects.link(obj)
        objects.apply_stagehand_catalogue_data(obj, asset)
        speakers.append(obj)
    return speakers


def check_sidebar_edits(tree, a, b, c):
    context = bpy.context
    area = next(area for area in context.screen.areas if area.type == 'VIEW_3D')
    previous_type = area.ui_type
    # Deliberately select a different pair in the viewport.
    a.select_set(True)
    c.select_set(True)
    context.view_layer.objects.active = c
    area.ui_type = editor.TREE_TYPE
    try:
        with context.temp_override(area=area):
            area.spaces.active.node_tree = tree
        nodes = {node.stagehand_object: node for node in tree.nodes}
        nodes[a].select = nodes[b].select = True
        tree.nodes.active = nodes[a]
        sidebar = next(r for r in area.regions if r.type == 'UI')
        canvas = next(r for r in area.regions if r.type == 'WINDOW')
        with context.temp_override(area=area, region=sidebar):
            a.stagehand.audioDelayMeters = 1.5
            assert b.stagehand.audioDelayMeters == 1.5 and c.stagehand.audioDelayMeters == 0
            a.stagehand.audioMuted = True
            assert b.stagehand.audioMuted and not c.stagehand.audioMuted
            a.stagehand.audioMuted = False
            a.stagehand.audioSourceOffset = (1, 2, 3)
            assert tuple(b.stagehand.audioSourceOffset) == (1, 2, 3)
            b.stagehand.audioLowpass = 180
            a.stagehand.audioHighpass = 250
            assert a.stagehand.audioHighpass == 250 and b.stagehand.audioHighpass == 180
            # Blender may keep an unselected node active after box selection.
            tree.nodes.active = nodes[c]
            assert not nodes[c].select
            a.stagehand.audioDelayMeters = 2
            assert b.stagehand.audioDelayMeters == 2 and c.stagehand.audioDelayMeters == 0
        with context.temp_override(area=area, region=canvas):
            b.stagehand.audioMuted = True
            assert not a.stagehand.audioMuted
            assert bpy.ops.stagehand.mute_selected_speakers() == {'FINISHED'}
            assert a.stagehand.audioMuted and b.stagehand.audioMuted and not c.stagehand.audioMuted
            assert bpy.ops.stagehand.mute_selected_speakers() == {'FINISHED'}
            assert not any(obj.stagehand.audioMuted for obj in (a, b, c))
            tree.nodes.active = nodes[a]
            a.stagehand.audioSolo = True
            assert not b.stagehand.audioSolo and not c.stagehand.audioSolo
            a.stagehand.audioSolo = False
    finally:
        area.ui_type = previous_type
        a.select_set(False)
        c.select_set(False)
        context.view_layer.objects.active = None


def check_organization(tree, a, b, c, d):
    a.location = (-3, 0, 5)
    b.parent = a
    b.location = (0, 0.3, -0.26)
    b[Connections.AUDIO_ARRAY_PARENT_UID_KEY] = a.stagehand.uid
    c.location = (3, -2, 0)
    d.location = (-3, 4, 0)
    bpy.context.view_layer.update()
    before = [obj.matrix_world.copy() for obj in (a, b, c, d)]
    editor._organize_nodes(tree)
    nodes = {node.stagehand_object: node for node in tree.nodes}
    assert nodes[a].location.x == nodes[b].location.x == nodes[d].location.x
    assert nodes[a].location.y > nodes[b].location.y > nodes[d].location.y
    assert nodes[c].location.x >= nodes[a].location.x + nodes[a].width
    assert nodes[c].location.y == nodes[d].location.y
    assert before == [obj.matrix_world for obj in (a, b, c, d)]
    positions = [tuple(n.location) for n in tree.nodes]
    c.location.y += 15
    bpy.context.view_layer.update()
    editor._organize_nodes(tree)
    assert positions == [tuple(n.location) for n in tree.nodes]


def check():
    a, b, c, d = setup()
    context = bpy.context
    scene = context.scene
    tree, changed = editor._sync_scene_graph(scene)
    assert changed and len(tree.nodes) == 4
    assert {node.stagehand_object for node in tree.nodes} == {a, b, c, d}
    assert len({tuple(node.location) for node in tree.nodes}) == 4
    check_sidebar_edits(tree, a, b, c)
    check_organization(tree, a, b, c, d)
    node = next(n for n in tree.nodes if n.stagehand_object == a)
    node.location = (123, 456)
    a.name = "Front"
    a.stagehand.audioMuted = True
    b.stagehand.audioSolo = True
    c.stagehand.audioSolo = True
    editor._sync_scene_graph(scene)
    assert node.label == "Front" and tuple(node.location) == (123, 456)
    assert node.color[0] > node.color[1] and node.use_custom_color
    assert not editor._sync_scene_graph(scene)[1]
    assert set(audio._visible_audio_sources(context)) == {b, c}
    assert audio.audio_source_counts(context) == (2, 4)
    assert audio._source_uniform_data(context)[0] == 2
    b.stagehand.audioMuted = True
    assert audio._visible_audio_sources(context) == [c]
    c.stagehand.audioMuted = True
    assert audio._source_uniform_data(context)[0] == 0
    b.stagehand.audioSolo = c.stagehand.audioSolo = False
    assert audio._visible_audio_sources(context) == [d]
    b.stagehand.audioMuted = False
    assert set(audio._visible_audio_sources(context)) == {b, d}
    scene.collection.objects.unlink(d)
    b.stagehand.tags.clear()
    editor._sync_scene_graph(scene)
    assert {n.stagehand_object for n in tree.nodes} == {a, c}
    scene.collection.objects.link(d)
    editor._sync_scene_graph(scene)
    assert len(tree.nodes) == 3 and tuple(node.location) == (123, 456)
    assert audio.audio_source_counts(context) == (1, 3)
    editor.unregister()
    audio.unregister()
    objects.unregister()
    print("Audio Management graph and source filtering OK")


if __name__ == "__main__":
    check()
