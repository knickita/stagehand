"""Incremental evaluated geometry and instance transforms for Stage Engine."""

import numpy as np
from mathutils import Vector


_geometry_versions = {}
_revision = 0


def _geometry_updates(depsgraph):
    meshes, objects = set(), set()
    for update in depsgraph.updates:
        if not update.is_updated_geometry:
            continue
        data = update.id.original
        if data.id_type == 'MESH':
            meshes.add(data.as_pointer())
        elif data.id_type == 'OBJECT' and data.type == 'MESH':
            objects.add(data.as_pointer())
            if not data.modifiers:
                meshes.add(data.data.as_pointer())
    return meshes, objects


def _record_geometry_updates(scene, depsgraph):
    # Changes may be consumed before a redraw. Keep revisions, not evaluated IDs.
    global _revision
    meshes, objects = _geometry_updates(depsgraph)
    if meshes or objects:
        _revision += 1
        for pointer in meshes:
            _geometry_versions[('MESH', pointer)] = _revision
        for pointer in objects:
            _geometry_versions[('OBJECT', pointer)] = _revision


def register_tracking():
    import bpy

    handlers = bpy.app.handlers.depsgraph_update_post
    for handler in tuple(handlers):
        if getattr(handler, '_stage_engine_geometry_tracker', False):
            handlers.remove(handler)
    bpy.app.handlers.persistent(_record_geometry_updates)
    _record_geometry_updates._stage_engine_geometry_tracker = True
    handlers.append(_record_geometry_updates)


def unregister_tracking():
    import bpy

    for handler in tuple(bpy.app.handlers.depsgraph_update_post):
        if getattr(handler, '_stage_engine_geometry_tracker', False):
            bpy.app.handlers.depsgraph_update_post.remove(handler)
    _geometry_versions.clear()


def _mesh_key(obj):
    original = obj.original
    source = getattr(original, 'data', None)
    # Modifiers can produce different geometry for objects sharing a datablock.
    # Keep these separate; unmodified linked meshes and collection instances share.
    return (source.as_pointer() if source is not None else obj.data.as_pointer(),
            original.as_pointer() if original.modifiers else 0)


class GeometryCache:
    def __init__(self):
        self.meshes = {}
        self.instances = []
        self.groups = {}
        self.bounds = []
        self.changed_meshes = set()
        self._local_bounds = {}
        self._graph = None
        self._seen_versions = {}

    def update(self, depsgraph, context=None):
        graph = (depsgraph.as_pointer(), depsgraph.mode)
        reset = graph != self._graph
        dirty_meshes, dirty_objects = _geometry_updates(depsgraph)

        meshes, instances, groups = {}, [], {}
        changed = set()
        versions = {}
        for instance in depsgraph.object_instances:
            obj = instance.object
            if obj.type != 'MESH' or not instance.show_self:
                continue
            if context is not None and not instance.is_instance:
                if not obj.original.visible_get(view_layer=context.view_layer,
                                                viewport=context.space_data):
                    continue
            key = _mesh_key(obj)
            if key not in meshes:
                version = (_geometry_versions.get(('MESH', key[0]), 0),
                           _geometry_versions.get(('OBJECT', key[1]), 0))
                versions[key] = version
                dirty = (reset or version != self._seen_versions.get(key)
                         or key[0] in dirty_meshes or obj.original.as_pointer() in dirty_objects)
                if key not in self.meshes or dirty:
                    mesh = obj.data
                    mesh.calc_loop_triangles()
                    vertices = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
                    triangles = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
                    mesh.vertices.foreach_get('co', vertices)
                    mesh.loop_triangles.foreach_get('vertices', triangles)
                    meshes[key] = vertices.reshape(-1, 3), triangles.reshape(-1, 3)
                    changed.add(key)
                else:
                    meshes[key] = self.meshes[key]
            if not len(meshes[key][1]):
                continue
            matrix = instance.matrix_world.copy()
            instances.append((key, matrix))
            groups.setdefault(key, []).append(matrix)

        packed = {}
        for key, matrices in groups.items():
            values = np.asarray(matrices, dtype=np.float32)
            previous = self.groups.get(key)
            packed[key] = previous if previous is not None and np.array_equal(previous, values) else values
        transforms_changed = (packed.keys() != self.groups.keys()
                              or any(values is not self.groups[key] for key, values in packed.items()))
        if changed or transforms_changed:
            local = {}
            corners = []
            for key, matrices in groups.items():
                if key in changed or key not in self._local_bounds:
                    vertices = meshes[key][0]
                    minimum, maximum = vertices.min(axis=0), vertices.max(axis=0)
                    local[key] = [Vector((x, y, z))
                                  for x in (minimum[0], maximum[0])
                                  for y in (minimum[1], maximum[1])
                                  for z in (minimum[2], maximum[2])]
                else:
                    local[key] = self._local_bounds[key]
                corners.extend(matrix @ corner for matrix in matrices for corner in local[key])
            self.bounds = corners
            self._local_bounds = local
        self.changed_meshes = changed | (self.meshes.keys() - meshes.keys())
        self.meshes, self.instances, self.groups = meshes, instances, packed
        self._graph = graph
        self._seen_versions = versions
        return meshes, instances


INSTANCE_CHUNK = 128
INSTANCE_BLOCK = '''
struct StageInstances { mat4 modelMatrix[128]; };
'''
INSTANCE_VERTEX = '''
invariant gl_Position;
mat4 instanceMatrix() {
    return instanceData.modelMatrix[gl_InstanceID];
}
'''


def instance_buffers(matrices):
    """128 matrices use 8 KiB, within the minimum GPU uniform-block capacity."""
    import gpu

    result = []
    for offset in range(0, len(matrices), INSTANCE_CHUNK):
        chunk = matrices[offset:offset + INSTANCE_CHUNK]
        values = np.zeros((INSTANCE_CHUNK, 4, 4), dtype=np.float32)
        values[:len(chunk)] = chunk.transpose(0, 2, 1)
        buffer = gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', values.size, values.ravel()))
        result.append((buffer, len(chunk)))
    return result
