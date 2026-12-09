"""Run with Blender --background --factory-startup --python test_stage_engine.py."""

from pathlib import Path
from math import pi
from math import exp
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

try:
    import bpy
    import numpy as np
    from mathutils import Matrix, Vector
except ImportError:
    bpy = None


@unittest.skipIf(bpy is None, 'Requires Blender')
class StageEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import Stagehand

        cls.addon = Stagehand
        cls.engine = Stagehand.StageEngine
        cls.addon.register()
        cls.render_path = Path(__file__).resolve().parent / ('stage_engine_' + uuid4().hex + '.exr')

    @classmethod
    def tearDownClass(cls):
        cls.addon.unregister()
        cls.render_path.unlink(missing_ok=True)

    def setUp(self):
        for obj in tuple(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        self.scene = bpy.context.scene
        self.scene.render.engine = self.engine.ENGINE_ID
        self.scene.stage_engine.ambient_color = (1, 1, 1)
        self.scene.stage_engine.ambient_intensity = 0
        self.scene.stage_engine.fog_density = 0
        self.scene.stage_engine.volume_samples = 64
        self.scene.stage_engine.volume_resolution = 50
        settings = self.scene.render
        settings.resolution_x = settings.resolution_y = 64
        settings.resolution_percentage = 100
        settings.pixel_aspect_x = settings.pixel_aspect_y = 1
        settings.film_transparent = False
        settings.use_border = False
        settings.image_settings.file_format = 'OPEN_EXR'
        settings.image_settings.color_depth = '32'
        settings.filepath = str(self.render_path)
        self.scene.use_nodes = False
        bpy.ops.object.camera_add(location=(0, 0, 5))
        self.scene.camera = bpy.context.object
        self.scene.camera.data.type = 'ORTHO'
        self.scene.camera.data.ortho_scale = 4
        bpy.ops.object.light_add(type='SUN')
        self.sun = bpy.context.object
        self.sun.data.energy = pi
        bpy.ops.mesh.primitive_plane_add(size=2)
        self.mesh = bpy.context.object

    def render_pixels(self):
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(self.scene.render.filepath, check_existing=False)
        try:
            pixels = np.empty(len(image.pixels), dtype=np.float32)
            image.pixels.foreach_get(pixels)
            return pixels.reshape(image.size[1], image.size[0], 4)
        finally:
            bpy.data.images.remove(image)

    def test_white_surfaces_ignore_original_materials_and_world(self):
        baseline = self.render_pixels()
        np.testing.assert_allclose(baseline[32, 32], (1, 1, 1, 1), atol=1e-5)
        np.testing.assert_allclose(baseline[0, 0], self.engine.BACKGROUND)

        material = bpy.data.materials.new('Stage test red emissive')
        material.use_nodes = True
        nodes = material.node_tree.nodes
        nodes.clear()
        emission = nodes.new('ShaderNodeEmission')
        emission.inputs['Color'].default_value = (1, 0, 0, 1)
        emission.inputs['Strength'].default_value = 100
        output = nodes.new('ShaderNodeOutputMaterial')
        material.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
        material.diffuse_color = (1, 0, 0, 0.1)
        self.mesh.data.materials.append(material)
        self.scene.world.use_nodes = True
        background = self.scene.world.node_tree.nodes.get('Background')
        background.inputs['Color'].default_value = (0, 0, 1, 1)
        background.inputs['Strength'].default_value = 100
        counts = tuple(len(getattr(bpy.data, name)) for name in ('meshes', 'materials', 'objects'))

        np.testing.assert_array_equal(self.render_pixels(), baseline)
        self.assertEqual(self.mesh.data.materials[0], material)
        np.testing.assert_allclose(material.diffuse_color, (1, 0, 0, 0.1))
        self.assertEqual(counts, tuple(len(getattr(bpy.data, name)) for name in ('meshes', 'materials', 'objects')))

    def test_light_color_energy_and_addition_preserve_alpha(self):
        self.sun.data.color = (0.25, 0.5, 1)
        pixels = self.render_pixels()
        np.testing.assert_allclose(pixels[32, 32], (0.25, 0.5, 1, 1), atol=1e-5)
        self.sun.data.energy *= 2
        np.testing.assert_allclose(self.render_pixels()[32, 32], (0.5, 1, 2, 1), atol=1e-5)
        bpy.ops.object.light_add(type='SUN')
        bpy.context.object.data.energy = pi
        bpy.context.object.data.color = (1, 0, 0)
        np.testing.assert_allclose(self.render_pixels()[32, 32], (1.5, 1, 2, 1), atol=1e-5)

    def test_no_lights_and_hidden_lights_leave_surfaces_dark(self):
        self.sun.hide_render = True
        np.testing.assert_array_equal(self.render_pixels()[32, 32], (0, 0, 0, 1))
        self.sun.hide_render = False
        self.sun.data.energy = 0
        np.testing.assert_array_equal(self.render_pixels()[32, 32], (0, 0, 0, 1))

    def test_sun_casts_shadows_and_respects_shadow_toggle(self):
        self.sun.rotation_euler.y = -pi / 4
        baseline = self.render_pixels()
        bpy.ops.mesh.primitive_cube_add(size=0.3, location=(0, 0, 0.75))
        blocker = bpy.context.object
        shadow = self.render_pixels()
        self.assertLess(float(shadow[32, 44, :3].max()), 0.05)
        self.assertGreater(float(shadow[32, 20, :3].min()), 0.6)
        self.sun.data.use_shadow = False
        np.testing.assert_allclose(self.render_pixels()[32, 44], baseline[32, 44], atol=1e-5)
        self.sun.data.use_shadow = True
        blocker.hide_render = True
        np.testing.assert_allclose(self.render_pixels(), baseline, atol=1e-5)

    def test_point_light_falloff_and_shadows(self):
        self.sun.hide_render = True
        bpy.ops.object.light_add(type='POINT', location=(-1, 0, 2))
        light = bpy.context.object
        light.data.energy = 100
        light.data.color = (1, 0.1, 0.2)
        baseline = self.render_pixels()
        self.assertGreater(float(baseline[32, 24, 0]), float(baseline[32, 44, 0]))
        np.testing.assert_allclose(baseline[32, 32, 1:3] / baseline[32, 32, 0], (0.1, 0.2), atol=1e-5)
        bpy.ops.mesh.primitive_cube_add(size=0.25, location=(0, 0, 0.6))
        shadow = self.render_pixels()
        self.assertLess(float(shadow[32, 39, 0]), float(baseline[32, 39, 0]) * 0.1)
        light.data.use_shadow = False
        np.testing.assert_allclose(self.render_pixels()[32, 39], baseline[32, 39], atol=1e-5)

    def test_spot_cone_and_area_direction(self):
        self.sun.hide_render = True
        bpy.ops.object.light_add(type='SPOT', location=(0, 0, 2))
        spot = bpy.context.object
        spot.data.energy = 100
        spot.data.color = (0, 1, 0)
        spot.data.spot_size = pi / 6
        spot.data.spot_blend = 0
        pixels = self.render_pixels()
        self.assertGreater(float(pixels[32, 32, 1]), 0.5)
        np.testing.assert_array_equal(pixels[32, 46, :3], (0, 0, 0))
        spot.rotation_euler.y = pi
        np.testing.assert_array_equal(self.render_pixels()[32, 32, :3], (0, 0, 0))
        spot.hide_render = True
        bpy.ops.object.light_add(type='AREA', location=(0, 0, 2))
        area = bpy.context.object
        area.data.energy = 100
        area.data.color = (0, 0, 1)
        self.assertGreater(float(self.render_pixels()[32, 32, 2]), 0.5)
        area.rotation_euler.y = pi
        np.testing.assert_array_equal(self.render_pixels()[32, 32, :3], (0, 0, 0))

    def test_spot_and_area_lights_cast_shadows(self):
        self.sun.hide_render = True
        for kind in ('SPOT', 'AREA'):
            with self.subTest(kind=kind):
                bpy.ops.object.light_add(type=kind, location=(-1, 0, 2))
                light = bpy.context.object
                light.data.energy = 100
                if kind == 'SPOT':
                    light.data.spot_size = pi / 2
                baseline = self.render_pixels()
                bpy.ops.mesh.primitive_cube_add(size=0.25, location=(0, 0, 0.6))
                blocker = bpy.context.object
                shadow = self.render_pixels()
                self.assertGreater(float(baseline[32, 39, 0]), 0.1)
                self.assertLess(float(shadow[32, 39, 0]), float(baseline[32, 39, 0]) * 0.1)
                bpy.data.objects.remove(blocker, do_unlink=True)
                bpy.data.objects.remove(light, do_unlink=True)

    def test_point_shadow_cube_faces(self):
        self.sun.hide_render = True
        camera = self.scene.camera
        for direction in ((1, 0, 0), (-1, 0, 0), (0, 1, 0),
                          (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            with self.subTest(direction=direction):
                # Rotate receiver, camera and light together: the image must be invariant.
                rotation = Vector((0, 0, -1)).rotation_difference(Vector(direction)).to_matrix().to_4x4()
                self.mesh.matrix_world = rotation
                camera.matrix_world = rotation @ Matrix.Translation((0, 0, 5))
                bpy.ops.object.light_add(type='POINT')
                light = bpy.context.object
                light.location = rotation @ Vector((-1, 0, 2))
                light.data.energy = 100
                baseline = self.render_pixels()
                bpy.ops.mesh.primitive_cube_add(size=0.25)
                blocker = bpy.context.object
                blocker.matrix_world = rotation @ Matrix.Translation((0, 0, 0.6))
                shadow = self.render_pixels()
                self.assertGreater(float(baseline[32, 39, 0]), 0.1)
                self.assertLess(float(shadow[32, 39, 0]), float(baseline[32, 39, 0]) * 0.1)
                bpy.data.objects.remove(blocker, do_unlink=True)
                bpy.data.objects.remove(light, do_unlink=True)

    def test_render_visibility_and_transparent_background(self):
        self.scene.render.film_transparent = True
        visible = self.render_pixels()
        np.testing.assert_array_equal(visible[0, 0], (0, 0, 0, 0))
        np.testing.assert_array_equal(visible[32, 32], (1, 1, 1, 1))
        self.mesh.hide_render = True
        np.testing.assert_array_equal(self.render_pixels(), np.zeros_like(visible))

    def test_modifiers_and_transforms_are_evaluated(self):
        self.mesh.scale = (0.25, 0.25, 1)
        self.mesh.location.x = -1
        modifier = self.mesh.modifiers.new('Stage test array', 'ARRAY')
        modifier.count = 2
        modifier.use_relative_offset = False
        modifier.use_constant_offset = True
        modifier.constant_offset_displace = (8, 0, 0)
        pixels = self.render_pixels()
        np.testing.assert_array_equal(pixels[32, 16], (1, 1, 1, 1))
        np.testing.assert_array_equal(pixels[32, 48], (1, 1, 1, 1))
        np.testing.assert_allclose(pixels[32, 32], self.engine.BACKGROUND)

    def test_collection_instances_are_rendered(self):
        source = bpy.data.collections.new('Stage test source')
        source.objects.link(self.mesh)
        for collection in tuple(self.mesh.users_collection):
            if collection != source:
                collection.objects.unlink(self.mesh)
        self.mesh.scale = (0.25, 0.25, 1)
        for x in (-1, 1):
            instance = bpy.data.objects.new('Stage test instance', None)
            instance.instance_type = 'COLLECTION'
            instance.instance_collection = source
            instance.location.x = x
            self.scene.collection.objects.link(instance)
        pixels = self.render_pixels()
        np.testing.assert_array_equal(pixels[32, 16], (1, 1, 1, 1))
        np.testing.assert_array_equal(pixels[32, 48], (1, 1, 1, 1))
        np.testing.assert_allclose(pixels[32, 32], self.engine.BACKGROUND)

    def test_perspective_camera_and_resolution_scale(self):
        self.scene.camera.data.type = 'PERSP'
        self.scene.render.resolution_percentage = 50
        pixels = self.render_pixels()
        self.assertEqual(pixels.shape, (32, 32, 4))
        np.testing.assert_allclose(pixels[16, 16], (1, 1, 1, 1), atol=1e-5)
        np.testing.assert_allclose(pixels[0, 0], self.engine.BACKGROUND)

    def test_registration_cleanup(self):
        panels = tuple(self.engine._compatible_panels)
        self.assertTrue(panels)
        light_context = SimpleNamespace(engine=self.engine.ENGINE_ID, light=self.sun.data)
        self.assertTrue(self.engine.STAGEHAND_PT_stage_light.poll(light_context))
        self.scene.render.engine = 'BLENDER_WORKBENCH'
        self.engine.unregister()
        self.assertTrue(all(self.engine.ENGINE_ID not in p.COMPAT_ENGINES for p in panels))
        self.engine.register()
        self.scene.render.engine = self.engine.ENGINE_ID

    def test_viewport_updates_follow_geometry_transforms_and_visibility(self):
        context = SimpleNamespace(scene=self.scene, view_layer=bpy.context.view_layer, space_data=None)
        state = SimpleNamespace(_geometry=None, _batches={})

        def update():
            bpy.context.view_layer.update()
            self.engine.STAGEHAND_RENDER_engine.view_update(
                state, context, bpy.context.evaluated_depsgraph_get()
            )

        update()
        meshes, instances = state._geometry
        self.assertEqual(len(instances), 1)
        self.assertEqual(len(meshes[instances[0][0]][1]), 2)
        self.mesh.location.x = 2
        self.mesh.data.vertices[0].co.z = 1
        self.mesh.data.update()
        update()
        meshes, instances = state._geometry
        self.assertEqual(instances[0][1].translation.x, 2)
        self.assertEqual(meshes[instances[0][0]][0][0][2], 1)
        self.mesh.hide_set(True)
        update()
        self.assertEqual(state._geometry, ({}, []))
        self.assertEqual(len(state._lights), 1)
        self.sun.data.color = (1, 0, 0)
        self.sun.location.x = 2
        update()
        np.testing.assert_array_equal(state._lights[0]['color'], (1, 0, 0))
        self.assertEqual(state._lights[0]['matrix'].translation.x, 2)
        self.sun.hide_set(True)
        update()
        self.assertEqual(state._lights, [])
        self.scene.stage_engine.ambient_color = (1, 0.5, 0.25)
        self.scene.stage_engine.ambient_intensity = 0.4
        self.scene.stage_engine.fog_density = 0.03
        self.scene.stage_engine.volume_samples = 96
        self.scene.stage_engine.volume_resolution = 75
        update()
        np.testing.assert_allclose(state._ambient, (0.4, 0.2, 0.1))
        self.assertAlmostEqual(state._fog, 0.03)
        self.assertEqual(state._volume_samples, 96)
        self.assertEqual(state._volume_resolution, 75)

    def test_ambient_color_and_intensity_without_lights(self):
        self.sun.hide_render = True
        settings = self.scene.stage_engine
        settings.ambient_color = (0.2, 0.4, 0.8)
        settings.ambient_intensity = 0.5
        pixels = self.render_pixels()
        np.testing.assert_allclose(pixels[32, 32], (0.1, 0.2, 0.4, 1), atol=1e-5)
        np.testing.assert_allclose(pixels[0, 0], self.engine.BACKGROUND)

    def test_fog_attenuation_and_zero_density_restore_the_original_image(self):
        self.sun.data.volume_factor = 0
        baseline = self.render_pixels()
        self.scene.stage_engine.fog_density = 0.1
        fog = self.render_pixels()
        distance = 5 - self.scene.camera.data.clip_start
        np.testing.assert_allclose(fog[32, 32, :3], (exp(-0.1 * distance),) * 3, atol=1e-4)
        self.assertEqual(float(fog[32, 32, 3]), 1)
        self.scene.stage_engine.fog_density = 0
        np.testing.assert_array_equal(self.render_pixels(), baseline)

    def _volume_spot(self):
        self.sun.hide_render = True
        bpy.data.objects.remove(self.mesh, do_unlink=True)
        bpy.ops.object.light_add(type='SPOT', location=(-1, 0, 2))
        light = bpy.context.object
        light.rotation_euler.y = -pi / 2
        light.data.energy = 500
        light.data.color = (0, 1, 0)
        light.data.spot_size = pi / 9
        light.data.spot_blend = 0.1
        light.data.diffuse_factor = 0
        return light

    def test_colored_volume_beams_without_meshes_and_density_control(self):
        light = self._volume_spot()
        self.scene.stage_engine.fog_density = 0.01
        thin = self.render_pixels()
        self.scene.stage_engine.fog_density = 0.03
        fog = self.render_pixels()
        self.assertTrue(np.isfinite(fog).all())
        self.assertGreater(float(fog[32, 44, 1] - fog[32, 44, 0]), 0.001)
        self.assertGreater(float(fog[32, 44, 1] - fog[32, 44, 0]),
                           float(thin[32, 44, 1] - thin[32, 44, 0]))
        self.assertLess(float(fog[56, 44, 1] - fog[56, 44, 0]), 1e-5)
        light.data.volume_factor = 0
        no_beam = self.render_pixels()
        np.testing.assert_allclose(no_beam[..., 0], no_beam[..., 1], atol=1e-5)

    def test_volume_stops_at_foreground_meshes(self):
        self._volume_spot()
        self.scene.stage_engine.fog_density = 0.03
        baseline = self.render_pixels()
        bpy.ops.mesh.primitive_plane_add(size=4, location=(0, 0, 3.5))
        covered = self.render_pixels()
        self.assertLess(float(covered[32, 44, 1]), float(baseline[32, 44, 1]) * 0.1)

    def test_occluders_cast_shadows_through_the_volume(self):
        light = self._volume_spot()
        self.scene.stage_engine.fog_density = 0.03
        baseline = self.render_pixels()
        bpy.ops.mesh.primitive_cube_add(size=0.3, location=(-0.25, 0, 2))
        shadow = self.render_pixels()
        beam = float(baseline[32, 44, 1] - baseline[32, 44, 0])
        self.assertGreater(beam, 0.001)
        self.assertLess(float(shadow[32, 44, 1] - shadow[32, 44, 0]), beam * 0.2)
        light.data.use_shadow = False
        unshadowed = self.render_pixels()
        np.testing.assert_allclose(unshadowed[32, 44], baseline[32, 44], atol=1e-4)

    def test_volumetric_perspective_camera_and_dense_fog_are_finite(self):
        self._volume_spot()
        self.scene.camera.data.type = 'PERSP'
        self.scene.stage_engine.fog_density = 0.03
        fog = self.render_pixels()
        self.assertTrue(np.isfinite(fog).all())
        self.assertGreater(float(fog[..., 1].max()), float(fog[..., 0].max()) + 0.001)
        self.scene.stage_engine.fog_density = 1
        dense = self.render_pixels()
        self.assertTrue(np.isfinite(dense).all())
        self.assertTrue((dense >= 0).all())

    def test_ambient_fog_transparency_without_lights(self):
        self.sun.hide_render = True
        self.mesh.hide_render = True
        self.scene.render.film_transparent = True
        settings = self.scene.stage_engine
        settings.ambient_color = (1, 0, 0)
        settings.ambient_intensity = 0.5
        settings.fog_density = 0.02
        fog = self.render_pixels()
        opacity = 1 - exp(-0.02 * 100)
        np.testing.assert_allclose(fog[32, 32], (0.5 * opacity, 0, 0, opacity), atol=1e-5)

    def test_environment_settings_are_per_scene_and_panel_is_engine_specific(self):
        settings = self.scene.stage_engine
        settings.ambient_intensity = 0.3
        settings.fog_density = 0.04
        settings.volume_samples = 128
        settings.volume_resolution = 100
        other = bpy.data.scenes.new('Stage settings isolation')
        try:
            self.assertEqual(other.stage_engine.ambient_intensity, 0)
            self.assertEqual(other.stage_engine.fog_density, 0)
            self.assertEqual(other.stage_engine.volume_samples, 64)
            self.assertEqual(other.stage_engine.volume_resolution, 50)
            panel = self.engine.STAGEHAND_PT_render_environment
            self.assertTrue(panel.poll(SimpleNamespace(engine=self.engine.ENGINE_ID)))
            self.assertFalse(panel.poll(SimpleNamespace(engine='BLENDER_WORKBENCH')))
            self.assertEqual(panel.bl_context, 'render')
        finally:
            bpy.data.scenes.remove(other)

    def test_spot_uses_one_oriented_shadow_projection(self):
        self.sun.hide_render = True
        bpy.ops.object.light_add(type='SPOT', location=(1, -2, 3))
        spot = bpy.context.object
        spot.rotation_euler = (0.3, -0.5, 0.7)
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        cache = self.engine.GeometryCache()
        cache.update(graph)
        corners = cache.bounds
        for angle in (pi / 12, pi / 2, pi * 0.99):
            spot.data.spot_size = angle
            bpy.context.view_layer.update()
            graph = bpy.context.evaluated_depsgraph_get()
            light = next(light for light in self.engine.scene_lights(graph) if light['kind'] == 2)
            matrices = self.engine.shadow_matrices(light, corners)
            self.assertEqual(len(matrices), 1)
            point = spot.matrix_world @ Vector((0, 0, -1))
            clip = matrices[0] @ point.to_4d()
            np.testing.assert_allclose((clip.x / clip.w, clip.y / clip.w), (0, 0), atol=1e-5)
            self.assertTrue(-1 <= clip.z / clip.w <= 1)

    def test_light_changes_preserve_mesh_arrays_bounds_and_gpu_resources(self):
        state = SimpleNamespace(_geometry=None, _batches={})
        bpy.context.view_layer.update()
        self.engine._update_scene(state, bpy.context.evaluated_depsgraph_get())
        cache = state._geometry_cache
        key = next(iter(cache.meshes))
        mesh = cache.meshes[key]
        group, bounds = cache.groups[key], cache.bounds
        batch, buffers = object(), object()
        state._batches[key] = batch
        state._gpu_instances[key] = buffers
        for frame in range(3):
            self.sun.rotation_euler.y = frame * 0.1
            self.sun.data.energy = frame + 1
            self.sun.data.color = (frame / 3, 0.5, 1)
            bpy.context.view_layer.update()
            self.engine._update_scene(state, bpy.context.evaluated_depsgraph_get())
            self.assertIs(cache.meshes[key], mesh)
            self.assertIs(cache.groups[key], group)
            self.assertIs(cache.bounds, bounds)
            self.assertIs(state._batches[key], batch)
            self.assertIs(state._gpu_instances[key], buffers)
            self.assertFalse(cache.changed_meshes)

    def test_mesh_edits_invalidate_only_affected_geometry(self):
        bpy.ops.mesh.primitive_cube_add(size=0.25, location=(1, 0, 0))
        other = bpy.context.object
        cache = self.engine.GeometryCache()

        def update():
            bpy.context.view_layer.update()
            cache.update(bpy.context.evaluated_depsgraph_get())

        update()
        plane_key = next(key for key in cache.meshes if key[0] == self.mesh.data.as_pointer())
        cube_key = next(key for key in cache.meshes if key[0] == other.data.as_pointer())
        plane, cube = cache.meshes[plane_key], cache.meshes[cube_key]
        self.mesh.location.x = 0.5
        update()
        self.assertIs(cache.meshes[plane_key], plane)
        self.assertIs(cache.meshes[cube_key], cube)
        self.mesh.data.vertices[0].co.z = 0.75
        self.mesh.data.update()
        update()
        self.assertIsNot(cache.meshes[plane_key], plane)
        self.assertIs(cache.meshes[cube_key], cube)
        self.assertEqual(cache.changed_meshes, {plane_key})
        self.assertEqual(cache.meshes[plane_key][0][0][2], 0.75)
        bpy.data.objects.remove(other, do_unlink=True)
        update()
        self.assertNotIn(cube_key, cache.meshes)

    def test_gpu_instancing_matches_independent_meshes_across_buffer_chunks(self):
        self.mesh.scale = (0.04, 0.04, 1)
        self.mesh.location = (-1.6, -1.5, 0)
        objects = [self.mesh]
        for index in range(1, 257):
            obj = bpy.data.objects.new('Stage instanced plane', self.mesh.data)
            self.scene.collection.objects.link(obj)
            obj.scale = (0.04, -0.04 if index % 2 else 0.04, 1)
            obj.location = (-1.6 + (index % 17) * 0.2, -1.5 + (index // 17) * 0.2, 0)
            obj.rotation_euler.z = index * 0.03
            objects.append(obj)
        from gpu_extras import batch as batch_module
        original = batch_module.batch_for_shader
        calls = []

        class CountedBatch:
            def __init__(self, batch):
                self.batch = batch

            def draw_instanced(self, shader, *, instance_count):
                calls.append(instance_count)
                self.batch.draw_instanced(shader, instance_count=instance_count)

        def counted(*args, **kwargs):
            return CountedBatch(original(*args, **kwargs))

        with patch.object(batch_module, 'batch_for_shader', side_effect=counted):
            instanced = self.render_pixels()
        # Three chunks per pass: initial depth/ambient, Sun shadow, Sun lighting.
        self.assertEqual(calls, [128, 128, 1] * 3)
        for obj in objects[1:]:
            obj.data = obj.data.copy()
        independent = self.render_pixels()
        np.testing.assert_allclose(instanced, independent, atol=1e-5)

    def test_volume_screen_bounds_cull_empty_regions_without_changing_beams(self):
        light = self._volume_spot()
        self.scene.camera.data.type = 'PERSP'
        self.scene.stage_engine.fog_density = 0.03
        baseline = self.render_pixels()
        from Stagehand import StageVolume
        with patch.object(StageVolume.VolumePass, 'light_rect', return_value=(0, 0, 1, 1)):
            full_screen = self.render_pixels()
        np.testing.assert_allclose(baseline, full_screen, atol=1e-5)
        light.location.x = 1000
        light.rotation_euler.y = -pi / 2
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        data = next(light for light in self.engine.scene_lights(graph) if light['kind'] == 2)
        camera = self.scene.camera.evaluated_get(graph)
        projection = camera.calc_matrix_camera(graph, x=64, y=64)
        view = camera.matrix_world.normalized().inverted()
        rect = StageVolume.spot_screen_rect(data, projection @ view, [camera.location], (32, 32))
        self.assertIsNone(rect)

    def test_spot_surface_scissor_preserves_cone_edges_and_shadows(self):
        self.sun.hide_render = True
        self.mesh.scale = (4, 4, 1)
        self.mesh.rotation_euler.x = 0.12
        bpy.ops.object.light_add(type='SPOT', location=(0.2, 0, 2))
        light = bpy.context.object
        light.data.energy = 500
        light.data.spot_size = pi / 6
        light.data.spot_blend = 0.35
        bpy.ops.mesh.primitive_cube_add(size=0.2, location=(0.25, 0, 0.75))
        rectangles = []
        original = self.engine.spot_surface_rect

        def capture(*args):
            rectangle = original(*args)
            rectangles.append(rectangle)
            return rectangle

        for camera_type, fog in (('ORTHO', 0), ('PERSP', 0), ('PERSP', 0.03)):
            with self.subTest(camera=camera_type, fog=fog):
                self.scene.camera.data.type = camera_type
                self.scene.stage_engine.fog_density = fog
                with patch.object(self.engine, 'spot_surface_rect', side_effect=capture):
                    optimized = self.render_pixels()
                with patch.object(self.engine, 'spot_surface_rect', return_value=(0, 0, 64, 64)):
                    unrestricted = self.render_pixels()
                self.assertGreater(float(optimized[..., 0].max()), 0.1)
                np.testing.assert_allclose(optimized, unrestricted, atol=1e-5)
        self.assertTrue(any(rect and rect[2] * rect[3] < 64 * 64 * 0.75 for rect in rectangles))

    def test_spot_surface_scissor_handles_offscreen_and_near_camera_lights(self):
        self.sun.hide_render = True
        self.mesh.scale = (4, 4, 1)
        self.scene.camera.data.type = 'PERSP'
        bpy.ops.object.light_add(type='SPOT')
        light = bpy.context.object
        light.data.energy = 1000
        for location, target, angle, cutoff in (
                ((0, 0, 6), (0, 0, 0), pi / 6, 0),  # Camera inside cone.
                ((3, 0, 2), (0, 0, 0), pi / 8, 0),  # Emitter outside view.
                ((0, 0, 2), (0, 0, 3), pi / 4, 0),  # Cone points away.
                ((0, 0, 2), (0, 0, 0), pi * 0.99, 0),
                ((0, 0, 2), (0, 0, 0), pi / 3, 2.2)):
            with self.subTest(location=location, angle=angle, cutoff=cutoff):
                light.location = location
                light.rotation_euler = (Vector(target) - Vector(location)).to_track_quat('-Z', 'Y').to_euler()
                light.data.spot_size = angle
                light.data.use_custom_distance = cutoff > 0
                if cutoff:
                    light.data.cutoff_distance = cutoff
                optimized = self.render_pixels()
                with patch.object(self.engine, 'spot_surface_rect', return_value=(0, 0, 64, 64)):
                    unrestricted = self.render_pixels()
                np.testing.assert_allclose(optimized, unrestricted, atol=1e-5)

    def test_spot_surface_bounds_do_not_use_the_volumetric_distance(self):
        self.sun.hide_render = True
        self.mesh.location.z = -150
        self.mesh.scale = (4, 4, 1)
        bpy.ops.object.light_add(type='SPOT', location=(-4, 0, 2))
        light = bpy.context.object
        light.data.energy = 1000000
        light.data.spot_size = pi / 36
        optimized = self.render_pixels()
        with patch.object(self.engine, 'spot_surface_rect', return_value=(0, 0, 64, 64)):
            unrestricted = self.render_pixels()
        self.assertGreater(float(unrestricted[..., 0].max()), 0.01)
        np.testing.assert_allclose(optimized, unrestricted, atol=1e-5)

    def test_spot_scissors_do_not_leak_between_lights_or_offset_viewports(self):
        self.sun.hide_render = True
        self.mesh.scale = (4, 4, 1)
        self.scene.render.resolution_x = self.scene.render.resolution_y = 96
        for x, color in ((-0.8, (1, 0, 0)), (0.8, (0, 0, 1))):
            bpy.ops.object.light_add(type='SPOT', location=(x, 0, 2))
            bpy.context.object.data.energy = 500
            bpy.context.object.data.color = color
            bpy.context.object.data.spot_size = pi / 8
        render_type = self.engine.STAGEHAND_RENDER_engine
        original = render_type._draw_geometry
        captures = []

        def capture(engine, projection, background, view=None, perspective=True):
            import gpu

            for fog in (0, 0.03):
                engine._fog = fog
                for restrict in (True, False):
                    gpu.state.viewport_set(8, 12, 64, 64)
                    if restrict:
                        original(engine, projection, background, view, perspective)
                    else:
                        with patch.object(self.engine, 'spot_surface_rect', return_value=(0, 0, 64, 64)):
                            original(engine, projection, background, view, perspective)
                    buffer = gpu.state.active_framebuffer_get().read_color(8, 12, 64, 64, 4, 0, 'FLOAT')
                    buffer.dimensions = 64 * 64 * 4
                    captures.append(np.array(buffer).reshape(64, 64, 4))
            gpu.state.viewport_set(0, 0, 96, 96)

        with patch.object(render_type, '_draw_geometry', capture):
            self.render_pixels()
        for index in (0, 2):
            np.testing.assert_allclose(captures[index], captures[index + 1], atol=1e-5)
            self.assertGreater(float(captures[index][..., 0].max()), 0.1)
            self.assertGreater(float(captures[index][..., 2].max()), 0.1)

    def test_shadow_attachments_are_reused_and_only_resize_for_capacity_changes(self):
        import gpu

        state = SimpleNamespace(_shadow_atlas=None)
        ensure = self.engine.STAGEHAND_RENDER_engine._ensure_shadow_atlas
        with patch.object(gpu.types, 'GPUTexture', side_effect=lambda *a, **k: object()) as textures:
            with patch.object(gpu.types, 'GPUFrameBuffer', side_effect=lambda **k: object()) as framebuffers:
                small = ensure(state, 1, False)
                self.assertIs(ensure(state, 1, False), small)
                spot = ensure(state, self.engine.SHADOW_SIZE, False)
                self.assertIs(ensure(state, self.engine.SHADOW_SIZE, False), spot)
                self.assertEqual(spot.size, (512, 512))
                cube = ensure(state, self.engine.SHADOW_SIZE, True)
                self.assertIs(ensure(state, self.engine.SHADOW_SIZE, False), cube)
                self.assertIs(ensure(state, 1, False), cube)
                self.assertIs(ensure(state, self.engine.SHADOW_SIZE, True), cube)
                self.assertEqual(cube.size, (1536, 1024))
                self.assertEqual(textures.call_count, 6)
                self.assertEqual(framebuffers.call_count, 3)
                resized = ensure(state, self.engine.SHADOW_SIZE * 2, False)
                self.assertIsNot(resized, cube)
                self.assertTrue(resized.cube)
                self.assertEqual(resized.size, (3072, 2048))
                self.assertEqual(textures.call_count, 8)

    def test_reused_shadow_textures_update_when_the_light_moves(self):
        self.sun.rotation_euler.y = -pi / 4
        bpy.ops.mesh.primitive_cube_add(size=0.3, location=(0, 0, 0.75))
        render_type = self.engine.STAGEHAND_RENDER_engine
        original = render_type._draw_geometry
        captures, attachments = [], []

        def capture(engine, projection, background, view=None, perspective=True):
            import gpu

            for rotation in (-pi / 4, pi / 4):
                matrix = Matrix.Rotation(rotation, 4, 'Y')
                engine._lights = [dict(engine._lights[0], matrix=matrix,
                                       direction=matrix.to_3x3() @ Vector((0, 0, -1)))]
                original(engine, projection, background, view, perspective)
                atlas = engine._shadow_atlas
                attachments.append((id(atlas.color), id(atlas.depth), id(atlas.framebuffer)))
                buffer = gpu.state.active_framebuffer_get().read_color(0, 0, 64, 64, 4, 0, 'FLOAT')
                buffer.dimensions = 64 * 64 * 4
                captures.append(np.array(buffer, dtype=np.float32).reshape(64, 64, 4))

        with patch.object(render_type, '_draw_geometry', capture):
            self.render_pixels()
        self.assertEqual(len(captures), 2)
        self.assertEqual(attachments[0], attachments[1])
        self.assertLess(float(captures[0][32, 44, 0]), 0.05)
        self.assertGreater(float(captures[0][32, 20, 0]), 0.6)
        self.assertLess(float(captures[1][32, 20, 0]), 0.05)
        self.assertGreater(float(captures[1][32, 44, 0]), 0.6)

    def test_light_buffer_pool_updates_changed_values_without_reallocation(self):
        import gpu

        state = SimpleNamespace(_light_buffers=[])
        ensure = self.engine.STAGEHAND_RENDER_engine._ensure_light_buffer
        created = []

        def allocate(data):
            buffer = SimpleNamespace(update=MagicMock())
            created.append(buffer)
            return buffer

        values = np.ones(116, dtype=np.float32)
        with patch.object(gpu.types, 'GPUUniformBuf', side_effect=allocate):
            first = ensure(state, 0, values)
            self.assertIs(ensure(state, 0, values.copy()), first)
            first.update.assert_not_called()
            self.assertIs(ensure(state, 0, values * 2), first)
            self.assertEqual(first.update.call_count, 1)
            fourth = ensure(state, 3, values)
            self.assertIsNot(fourth, first)
            self.assertIsNone(state._light_buffers[1])
            self.assertIsNone(state._light_buffers[2])
            self.assertIs(ensure(state, 0, values), first)
            self.assertIs(ensure(state, 3, values), fourth)
            self.assertEqual(len(created), 2)
            self.assertEqual(first.update.call_count, 2)
            self.assertIsNot(ensure(state, 0, np.zeros(120, dtype=np.float32)), first)
            self.assertEqual(len(created), 3)

    def test_volume_textures_and_view_buffer_are_retained_until_resize(self):
        import gpu

        state = SimpleNamespace(_volume_pass=None, _ambient=(0, 0, 0), _fog=0.03,
                                _volume_samples=64, _volume_resolution=50,
                                _volume_shaders=(None, None, None))
        ensure = self.engine.STAGEHAND_RENDER_engine._ensure_volume_pass
        with patch.object(gpu.types, 'GPUTexture', side_effect=lambda *a, **k: MagicMock()) as textures, \
             patch.object(gpu.types, 'GPUFrameBuffer', side_effect=lambda **k: MagicMock()) as frames, \
             patch.object(gpu.types, 'GPUUniformBuf', side_effect=lambda data: MagicMock()) as buffers, \
             patch.object(gpu.state, 'active_framebuffer_get'), \
             patch.object(gpu.state, 'viewport_set'):
            identity = Matrix.Identity(4)
            initial = ensure(state, 64, 64, identity, identity, False)
            uniform = initial.uniforms
            same = ensure(state, 64, 64, identity, identity, False)
            self.assertIs(same, initial)
            self.assertIs(same.uniforms, uniform)
            uniform.update.assert_not_called()
            state._fog = 0.07
            updated = ensure(state, 64, 64, identity, Matrix.Translation((1, 0, 0)), True)
            self.assertIs(updated, initial)
            self.assertIs(updated.uniforms, uniform)
            self.assertEqual(uniform.update.call_count, 1)
            self.assertEqual(textures.call_count, 3)
            self.assertEqual(frames.call_count, 2)
            self.assertEqual(buffers.call_count, 1)
            resized = ensure(state, 96, 64, identity, identity, False)
            self.assertIsNot(resized, initial)
            self.assertEqual(resized.volume_size, (48, 32))
            self.assertEqual(textures.call_count, 6)
            self.assertEqual(frames.call_count, 4)
            self.assertEqual(buffers.call_count, 2)
            state._volume_samples = 128
            sampled = ensure(state, 96, 64, identity, identity, False)
            self.assertIs(sampled, resized)
            self.assertEqual(sampled._view_buffer.values[22], 128)
            self.assertEqual(textures.call_count, 6)
            state._volume_resolution = 25
            quarter = ensure(state, 96, 64, identity, identity, False)
            self.assertIsNot(quarter, resized)
            self.assertEqual(quarter.volume_size, (24, 16))
            self.assertEqual(textures.call_count, 9)
            self.assertEqual(frames.call_count, 6)

    def test_volume_sampling_controls_preserve_uniform_fog_brightness(self):
        self.mesh.hide_render = True
        self.scene.render.film_transparent = True
        self.sun.data.diffuse_factor = 0
        self.sun.data.color = (0.25, 0.5, 1)
        self.scene.stage_engine.fog_density = 0.03
        opacity = 1 - exp(-0.03 * 100)
        expected = (*tuple(np.array((0.25, 0.5, 1)) * 0.25 * opacity), opacity)
        for samples, resolution in ((1, 1), (32, 25), (64, 50), (256, 100)):
            with self.subTest(samples=samples, resolution=resolution):
                self.scene.stage_engine.volume_samples = samples
                self.scene.stage_engine.volume_resolution = resolution
                np.testing.assert_allclose(self.render_pixels()[32, 32], expected, atol=1e-5)

    def test_volume_sample_count_changes_nonuniform_light_integration(self):
        self._volume_spot()
        self.scene.stage_engine.fog_density = 0.03
        self.scene.stage_engine.volume_resolution = 100
        self.scene.stage_engine.volume_samples = 1
        coarse = self.render_pixels()
        self.scene.stage_engine.volume_samples = 256
        detailed = self.render_pixels()
        self.assertTrue(np.isfinite(detailed).all())
        self.assertGreater(float(np.abs(coarse[..., 1] - detailed[..., 1]).max()), 1e-5)
        self.assertGreater(float(detailed[32, 44, 1] - detailed[32, 44, 0]), 0.001)

    def test_volume_redraws_reuse_resources_without_stale_light_or_fog(self):
        self._volume_spot()
        self.scene.stage_engine.fog_density = 0.03
        render_type = self.engine.STAGEHAND_RENDER_engine
        original = render_type._draw_geometry
        captures, resources, light_buffers = [], [], []

        def redraw(engine, projection, background, view=None, perspective=True):
            import gpu

            light = engine._lights[0]
            frames = ((64, 0.03, (0, 1, 0)), (64, 0, (0, 1, 0)),
                      (64, 0.03, (1, 0, 0)), (64, 0.03, None),
                      (32, 0.03, (1, 0, 0)), (32, 0.03, (0, 1, 0)))
            for size, density, color in frames:
                engine._fog = density
                engine._lights = [] if color is None else [dict(light, color=np.array(color, dtype=np.float32))]
                gpu.state.viewport_set(0, 0, size, size)
                original(engine, projection, background, view, perspective)
                volume = engine._volume_pass
                resources.append(tuple(id(value) for value in (
                    volume, volume.color, volume.depth, volume.scattering,
                    volume.surface, volume.volume, volume.uniforms)))
                light_buffers.append(id(engine._light_buffers[0].buffer))
                buffer = gpu.state.active_framebuffer_get().read_color(0, 0, size, size, 4, 0, 'FLOAT')
                buffer.dimensions = size * size * 4
                captures.append(np.array(buffer, dtype=np.float32).reshape(size, size, 4))

        with patch.object(render_type, '_draw_geometry', redraw):
            self.render_pixels()
        self.assertEqual(len(captures), 6)
        self.assertTrue(all(resource == resources[0] for resource in resources[:4]))
        self.assertNotEqual(resources[4], resources[0])
        self.assertEqual(resources[4], resources[5])
        self.assertEqual(len(set(light_buffers)), 1)
        for index, color in ((0, 1), (2, 0), (4, 0), (5, 1)):
            image = captures[index]
            sample = image[image.shape[0] // 2, int(image.shape[1] * 0.7)]
            self.assertGreater(float(sample[color] - sample[2]), 0.001)
        for index in (1, 3):
            np.testing.assert_allclose(captures[index][..., 0], captures[index][..., 1], atol=1e-5)


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(StageEngineTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        sys.exit(1)
