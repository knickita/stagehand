"""Stage Engine: white surfaces with direct coloured lighting and shadows."""

import bpy
import numpy as np
from mathutils import Matrix

from .RegistrationUtils import (
    safe_define_property, safe_register_class, safe_remove_property, safe_unregister_class,
)
from .StageLighting import (
    CachedUniformBuffer, LIGHT_BLOCK, LIGHT_FRAGMENT, SHADOW_SIZE, light_uniforms,
    scene_lights, shadow_matrices, spot_surface_rect,
)
from .StageVolume import VolumePass, create_shaders as create_volume_shaders
from .StageGeometry import (
    GeometryCache, INSTANCE_BLOCK, INSTANCE_VERTEX, instance_buffers,
    register_tracking, unregister_tracking,
)


ENGINE_ID = 'STAGE_ENGINE'
BACKGROUND = (0.0, 0.0, 0.0, 1.0)
_compatible_panels = []


def _environment_snapshot(scene):
    settings = scene.stage_engine
    ambient = tuple(value * settings.ambient_intensity for value in settings.ambient_color)
    return ambient, settings.fog_density


def _environment_updated(settings, context):
    settings.id_data.update_tag()
    if context is not None and context.window_manager is not None:
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()


class STAGEHAND_PG_engine_settings(bpy.types.PropertyGroup):
    ambient_color: bpy.props.FloatVectorProperty(
        name='Colore ambientale', subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(1.0, 1.0, 1.0), update=_environment_updated,
        description='Colore della luce ambientale sulle superfici e nella nebbia',
    )
    ambient_intensity: bpy.props.FloatProperty(
        name='Intensità ambientale', min=0.0, soft_max=2.0, default=0.0,
        update=_environment_updated,
        description='Intensità della luce ambientale uniforme',
    )
    fog_density: bpy.props.FloatProperty(
        name='Quantità di nebbia', min=0.0, max=10.0, soft_max=0.2,
        default=0.0, precision=3, step=1, update=_environment_updated,
        description='Densità della nebbia che rende visibili i fasci di luce; 0 disattiva la nebbia',
    )
    volume_samples: bpy.props.IntProperty(
        name='Campioni per raggio', min=1, max=1024, soft_max=256, default=64,
        update=_environment_updated,
        description='Campioni lungo ogni raggio per ogni luce: più campioni migliorano il dettaglio delle ombre volumetriche',
    )
    volume_resolution: bpy.props.IntProperty(
        name='Risoluzione raggi', subtype='PERCENTAGE', min=1, max=100, default=50,
        update=_environment_updated,
        description='Percentuale della larghezza e altezza del render usata per i raggi volumetrici: 50% genera un quarto dei raggi, 100% la risoluzione piena',
    )


class STAGEHAND_PT_render_environment(bpy.types.Panel):
    bl_label = 'Stage Engine'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'render'
    bl_order = 0

    @classmethod
    def poll(cls, context):
        return context.engine == ENGINE_ID

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        settings = context.scene.stage_engine
        layout.prop(settings, 'ambient_color')
        layout.prop(settings, 'ambient_intensity')
        layout.separator()
        layout.prop(settings, 'fog_density')
        layout.prop(settings, 'volume_samples')
        layout.prop(settings, 'volume_resolution')


def _scene_geometry(depsgraph, context=None):
    """Uncached snapshot, also useful to consumers outside a render instance."""
    return GeometryCache().update(depsgraph, context)


def _update_scene(engine, depsgraph, context=None):
    if getattr(engine, '_geometry_cache', None) is None:
        engine._geometry_cache = GeometryCache()
        engine._gpu_instances = {}
    cache = engine._geometry_cache
    engine._geometry = cache.update(depsgraph, context)
    for key in tuple(engine._batches):
        if key in cache.changed_meshes:
            del engine._batches[key]
    for key in tuple(engine._gpu_instances):
        if key not in cache.groups:
            del engine._gpu_instances[key]
    engine._lights = scene_lights(depsgraph, context)
    scene = context.scene if context is not None else depsgraph.scene_eval
    engine._ambient, engine._fog = _environment_snapshot(scene)
    engine._volume_samples = scene.stage_engine.volume_samples
    engine._volume_resolution = scene.stage_engine.volume_resolution


class _ShadowAtlas:
    """GPU attachments owned by one render-engine instance and its GPU context."""

    def __init__(self, tile_size, cube):
        import gpu

        self.tile_size = tile_size
        self.cube = cube
        self.size = (tile_size * 3, tile_size * 2) if cube else (tile_size, tile_size)
        self.color = gpu.types.GPUTexture(self.size, format='R32F')
        self.depth = gpu.types.GPUTexture(self.size, format='DEPTH_COMPONENT32F')
        self.framebuffer = gpu.types.GPUFrameBuffer(depth_slot=self.depth, color_slots=(self.color,))


class STAGEHAND_RENDER_engine(bpy.types.RenderEngine):
    bl_idname = ENGINE_ID
    bl_label = 'Stage Engine'
    bl_use_preview = False
    bl_use_gpu_context = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._geometry = ({}, [])
        self._batches = {}
        self._shader = None
        self._light_shader = None
        self._shadow_shader = None
        self._lights = []
        self._ambient = (0.0, 0.0, 0.0)
        self._fog = 0.0
        self._volume_samples = 64
        self._volume_resolution = 50
        self._volume_shaders = None
        self._geometry_cache = GeometryCache()
        self._gpu_instances = {}
        self._shadow_atlas = None
        self._volume_pass = None
        self._light_buffers = []

    def _ensure_volume_pass(self, width, height, projection, view, perspective):
        cached = self._volume_pass
        if cached is None or (cached.width, cached.height, cached.resolution) != (width, height, self._volume_resolution):
            cached = VolumePass(width, height, projection, view, perspective,
                                self._ambient, self._fog, self._volume_shaders,
                                samples=self._volume_samples, resolution=self._volume_resolution)
            self._volume_pass = cached
        else:
            cached.shaders = self._volume_shaders
            cached.begin(projection, view, perspective, self._ambient, self._fog,
                         samples=self._volume_samples)
        return cached

    def _ensure_light_buffer(self, index, values):
        # Separate slots keep each queued light draw's data independent. Retain
        # peak capacity when lights are disabled/removed, and reuse vacated slots.
        if index >= len(self._light_buffers):
            self._light_buffers.extend([None] * (index + 1 - len(self._light_buffers)))
        cached = self._light_buffers[index]
        if cached is None:
            cached = CachedUniformBuffer()
            buffer = cached.update(values)
            self._light_buffers[index] = cached
            return buffer
        return cached.update(values)

    def _ensure_shadow_atlas(self, tile_size, cube):
        cached = self._shadow_atlas
        if cached is not None:
            # Retain cube capacity when switching back to Spot/Sun or disabling
            # shadows, avoiding repeated allocations while lights are animated.
            if tile_size == 1 or tile_size == cached.tile_size:
                if not cube or cached.cube:
                    return cached
            if tile_size == 1:
                tile_size = cached.tile_size
            cube = cube or cached.cube
        # Publish only a complete allocation; a failed resize leaves the old one.
        atlas = _ShadowAtlas(tile_size, cube)
        self._shadow_atlas = atlas
        return atlas

    def _ensure_shader(self):
        import gpu

        if self._shader is None:
            info = gpu.types.GPUShaderCreateInfo()
            info.vertex_in(0, 'VEC3', 'position')
            info.push_constant('MAT4', 'viewProjection')
            info.push_constant('VEC3', 'ambientColor')
            info.typedef_source(INSTANCE_BLOCK)
            info.uniform_buf(1, 'StageInstances', 'instanceData')
            info.fragment_out(0, 'VEC4', 'color')
            info.vertex_source(INSTANCE_VERTEX + '''
void main() {
    gl_Position = viewProjection * (instanceMatrix() * vec4(position, 1.0));
}
''')
            info.fragment_source('void main() { color = vec4(ambientColor, 1.0); }')
            surface_shader = gpu.shader.create_from_info(info)
            info.fragment_source('void main() { color = vec4(gl_FragCoord.zzz, 1.0); }')
            shadow_shader = gpu.shader.create_from_info(info)

            interface = gpu.types.GPUStageInterfaceInfo('stage_light_surface')
            interface.smooth('VEC3', 'worldPosition')
            lighting = gpu.types.GPUShaderCreateInfo()
            lighting.vertex_in(0, 'VEC3', 'position')
            lighting.push_constant('MAT4', 'viewProjection')
            lighting.uniform_buf(1, 'StageInstances', 'instanceData')
            lighting.vertex_out(interface)
            lighting.fragment_out(0, 'VEC4', 'color')
            lighting.typedef_source(LIGHT_BLOCK + INSTANCE_BLOCK)
            lighting.uniform_buf(0, 'StageLight', 'lightData')
            lighting.sampler(0, 'FLOAT_2D', 'shadowAtlas')
            lighting.vertex_source(INSTANCE_VERTEX + '''
void main() {
    vec4 world = instanceMatrix() * vec4(position, 1.0);
    worldPosition = world.xyz;
    gl_Position = viewProjection * world;
}
''')
            lighting.fragment_source(LIGHT_FRAGMENT)
            self._light_shader = gpu.shader.create_from_info(lighting)
            self._shadow_shader = shadow_shader
            self._shader = surface_shader
        return self._shader

    def _draw_batches(self, shader, view_projection):
        from gpu_extras.batch import batch_for_shader

        meshes, _ = self._geometry
        shader.bind()
        shader.uniform_float('viewProjection', view_projection)
        for key, matrices in self._geometry_cache.groups.items():
            if key not in self._batches:
                vertices, triangles = meshes[key]
                self._batches[key] = batch_for_shader(
                    shader, 'TRIS', {'position': vertices}, indices=triangles
                )
            cached = self._gpu_instances.get(key)
            if cached is None or cached[0] is not matrices:
                cached = matrices, instance_buffers(matrices)
                self._gpu_instances[key] = cached
            for buffer, count in cached[1]:
                shader.uniform_block('instanceData', buffer)
                self._batches[key].draw_instanced(shader, instance_count=count)

    def _draw_geometry(self, view_projection, background, view=None, perspective=True):
        import gpu

        shader = self._ensure_shader()
        old_blend = gpu.state.blend_get()
        old_depth_test = gpu.state.depth_test_get()
        old_depth_mask = gpu.state.depth_mask_get()
        old_viewport = gpu.state.viewport_get()
        try:
            gpu.state.face_culling_set('NONE')
            if self._fog > 0.0:
                if self._volume_shaders is None:
                    self._volume_shaders = create_volume_shaders()
                volume = self._ensure_volume_pass(
                    old_viewport[2], old_viewport[3], view_projection,
                    view if view is not None else Matrix.Identity(4), perspective,
                )
                with volume.surface.bind():
                    gpu.state.viewport_set(0, 0, old_viewport[2], old_viewport[3])
                    self._draw_surfaces(shader, view_projection, background, volume)
                gpu.state.viewport_set(*old_viewport)
                volume.composite()
            else:
                self._draw_surfaces(shader, view_projection, background)
        finally:
            gpu.state.viewport_set(*old_viewport)
            gpu.state.depth_mask_set(old_depth_mask)
            gpu.state.depth_test_set(old_depth_test)
            gpu.state.blend_set(old_blend)

    def _draw_surfaces(self, shader, view_projection, background, volume=None):
        import gpu

        viewport = gpu.state.viewport_get()
        gpu.state.blend_set('NONE')
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(True)
        gpu.state.active_framebuffer_get().clear(color=background, depth=1.0)
        shader.bind()
        shader.uniform_float('ambientColor', self._ambient)
        self._draw_batches(shader, view_projection)
        corners = self._geometry_cache.bounds
        if not self._lights:
            return
        # Reuse the same attachments across lights and successive redraws.
        shadows_enabled = corners and any(light['shadow'] for light in self._lights)
        size = SHADOW_SIZE if shadows_enabled else 1
        cube = bool(shadows_enabled) and any(light['shadow'] and light['kind'] in (1, 3) for light in self._lights)
        atlas = self._ensure_shadow_atlas(size, cube)
        size, atlas_size = atlas.tile_size, atlas.size
        shadow_texture, shadow = atlas.color, atlas.framebuffer
        for index, light in enumerate(self._lights):
            volume_rect = volume.light_rect(light) if volume is not None else None
            surface_rect = None
            if light['energy'] > 0.0:
                surface_rect = (spot_surface_rect(light, corners, view_projection, viewport[2:])
                                if light['kind'] == 2 else (0, 0, *viewport[2:]))
            if surface_rect is None and volume_rect is None:
                continue
            if corners:
                matrices = shadow_matrices(light, corners, volume.eye if volume is not None else None)
            else:
                matrices = [Matrix.Identity(4)]
                light = dict(light, shadow=False)
            if light['shadow']:
                with shadow.bind():
                    gpu.state.blend_set('NONE')
                    gpu.state.depth_test_set('LESS_EQUAL')
                    gpu.state.depth_mask_set(True)
                    gpu.state.viewport_set(0, 0, *atlas_size)
                    gpu.state.active_framebuffer_get().clear(color=(1, 1, 1, 1), depth=1.0)
                    for face, matrix in enumerate(matrices):
                        gpu.state.viewport_set((face % 3) * size, (face // 3) * size, size, size)
                        self._draw_batches(self._shadow_shader, matrix)
            gpu.state.viewport_set(*viewport)
            gpu.state.blend_set('ADDITIVE_PREMULT')
            gpu.state.depth_test_set('EQUAL')
            gpu.state.depth_mask_set(False)
            lighting = self._light_shader
            lighting.bind()
            values = light_uniforms(light, matrices)
            buffer = self._ensure_light_buffer(index, values)
            lighting.uniform_block('lightData', buffer)
            lighting.uniform_sampler('shadowAtlas', shadow_texture)
            if surface_rect is not None:
                if light['kind'] == 2:
                    # Restrict only this light's surface pass. Shadow maps and
                    # volumetric attachments must never inherit this rectangle.
                    previous_scissor = gpu.state.scissor_get()
                    x, y, width, height = surface_rect
                    gpu.state.scissor_set(viewport[0] + x, viewport[1] + y, width, height)
                    gpu.state.scissor_test_set(True)
                    try:
                        self._draw_batches(lighting, view_projection)
                    finally:
                        gpu.state.scissor_test_set(False)
                        gpu.state.scissor_set(*previous_scissor)
                else:
                    self._draw_batches(lighting, view_projection)
            if volume_rect is not None:
                volume.draw_light(buffer, shadow_texture, volume_rect)

    def view_update(self, context, depsgraph):
        _update_scene(self, depsgraph, context)

    def view_draw(self, context, depsgraph):
        self._ambient, self._fog = _environment_snapshot(context.scene)
        self._volume_samples = context.scene.stage_engine.volume_samples
        self._volume_resolution = context.scene.stage_engine.volume_resolution
        self._draw_geometry(
            context.region_data.perspective_matrix, BACKGROUND,
            context.region_data.view_matrix, context.region_data.is_perspective,
        )

    def render(self, depsgraph):
        import gpu

        scene = depsgraph.scene_eval
        settings = scene.render
        scale = settings.resolution_percentage / 100.0
        width = max(1, int(settings.resolution_x * scale))
        height = max(1, int(settings.resolution_y * scale))
        camera = self.camera_override or scene.camera
        if camera is None:
            self.report({'ERROR'}, 'Stage Engine requires a camera')
            return
        if camera.data.type == 'PANO':
            self.report({'ERROR'}, 'Stage Engine supports perspective and orthographic cameras')
            return
        camera = camera.evaluated_get(depsgraph)
        projection = camera.calc_matrix_camera(
            depsgraph, x=width, y=height,
            scale_x=settings.pixel_aspect_x, scale_y=settings.pixel_aspect_y,
        )
        view = camera.matrix_world.normalized().inverted()
        background = (0.0, 0.0, 0.0, 0.0) if settings.film_transparent else BACKGROUND
        self.update_stats('Stage Engine', 'Preparing meshes')
        _update_scene(self, depsgraph)
        if self.test_break():
            return
        offscreen = gpu.types.GPUOffScreen(width, height, format='RGBA32F')
        old_viewport = gpu.state.viewport_get()
        try:
            with offscreen.bind():
                gpu.state.viewport_set(0, 0, width, height)
                self._draw_geometry(projection @ view, background, view, camera.data.type == 'PERSP')
                pixels = gpu.state.active_framebuffer_get().read_color(
                    0, 0, width, height, 4, 0, 'FLOAT'
                )
                pixels.dimensions = width * height * 4
                rect = np.array(pixels, dtype=np.float32).reshape(-1, 4)
            if self.test_break():
                return
            result = self.begin_result(0, 0, width, height)
            result.layers[0].passes['Combined'].rect = rect
            self.end_result(result)
            self.update_progress(1.0)
        finally:
            # Blender may destroy a final-render GPU context after this callback.
            # Release this job's cached resources while that context is current;
            # viewport instances retain theirs across successive redraws.
            self._volume_pass = None
            self._light_buffers.clear()
            offscreen.free()
            gpu.state.viewport_set(*old_viewport)


class STAGEHAND_PT_stage_light(bpy.types.Panel):
    bl_label = 'Stage Engine Light'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'data'

    @classmethod
    def poll(cls, context):
        return context.engine == ENGINE_ID and context.light is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        light = context.light
        layout.prop(light, 'type', expand=True)
        layout.prop(light, 'color')
        layout.prop(light, 'energy')
        if hasattr(light, 'exposure'):
            layout.prop(light, 'exposure')
        if hasattr(light, 'use_temperature'):
            layout.prop(light, 'use_temperature')
            if light.use_temperature:
                layout.prop(light, 'temperature')
        layout.prop(light, 'diffuse_factor', text='Diffuse')
        layout.prop(light, 'volume_factor', text='Volumetric')
        layout.prop(light, 'use_shadow', text='Shadows')
        if light.type == 'SPOT':
            layout.prop(light, 'spot_size', text='Cone Angle')
            layout.prop(light, 'spot_blend', text='Cone Blend')
        elif light.type == 'AREA' and hasattr(light, 'spread'):
            layout.prop(light, 'spread')
        if light.type != 'SUN':
            layout.prop(light, 'use_custom_distance')
            if light.use_custom_distance:
                layout.prop(light, 'cutoff_distance')
            if light.use_shadow:
                layout.prop(light, 'shadow_buffer_clip_start', text='Shadow Clip Start')


def register():
    safe_register_class(STAGEHAND_PG_engine_settings)
    safe_define_property(bpy.types.Scene, 'stage_engine', bpy.props.PointerProperty(type=STAGEHAND_PG_engine_settings))
    safe_register_class(STAGEHAND_RENDER_engine)
    safe_register_class(STAGEHAND_PT_render_environment)
    safe_register_class(STAGEHAND_PT_stage_light)
    register_tracking()
    # Keep Blender's output, camera and object visibility settings accessible.
    for panel in bpy.types.Panel.__subclasses__():
        engines = getattr(panel, 'COMPAT_ENGINES', None)
        if engines is None or 'BLENDER_RENDER' not in engines:
            continue
        if panel.__name__.startswith(('RENDER_PT_', 'RENDERLAYER_PT_', 'VIEWLAYER_PT_')):
            continue
        if panel.__name__ in {'DATA_PT_light', 'NODE_DATA_PT_light', 'DATA_PT_spot'}:
            continue
        if ENGINE_ID not in engines:
            engines.add(ENGINE_ID)
            _compatible_panels.append(panel)


def unregister():
    unregister_tracking()
    for panel in _compatible_panels:
        panel.COMPAT_ENGINES.discard(ENGINE_ID)
    _compatible_panels.clear()
    safe_unregister_class(STAGEHAND_PT_stage_light)
    safe_unregister_class(STAGEHAND_PT_render_environment)
    safe_unregister_class(STAGEHAND_RENDER_engine)
    safe_remove_property(bpy.types.Scene, 'stage_engine')
    safe_unregister_class(STAGEHAND_PG_engine_settings)
