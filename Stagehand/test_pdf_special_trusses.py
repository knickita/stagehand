"""Special trusses stay visible but never become straight lengths or dimensions."""

from contextlib import ExitStack
import itertools
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

try:
    import bpy
    from mathutils import Matrix, Vector
except ImportError:
    bpy = None


@unittest.skipIf(bpy is None, "Requires Blender")
class SpecialTrussTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import Stagehand
        cls.addon = Stagehand
        cls.registered = not hasattr(bpy.types.Object, 'stagehand')
        if cls.registered:
            Stagehand.register()
        cls.pdf = Stagehand.PdfDrawings
        cls.connections = Stagehand.Connections

    @classmethod
    def tearDownClass(cls):
        if cls.registered:
            cls.addon.unregister()

    def setUp(self):
        self.created = []
        self.left = self.object('Straight 2m', 2, x=0)
        self.curve = self.object('Curved member', 1, asset_id=86, x=2)
        self.right = self.object('Straight 3m', 3, x=3)
        self.objects = [self.left, self.curve, self.right]
        self.graph = {self.left: [self.curve], self.curve: [self.left, self.right], self.right: [self.curve]}
        self.link_type = self.pdf.StagehandLinkType.LITEC30

        def links(obj):
            return [(i, SimpleNamespace(type=self.link_type)) for i, other in enumerate(self.graph.get(obj, []))]

        def connected(obj, i):
            other = self.graph.get(obj, [])[i]
            return other, SimpleNamespace(type=self.link_type), self.graph[other].index(obj)

        def connected_links(obj):
            for i, other in enumerate(self.graph.get(obj, [])):
                yield i, other, self.graph[other].index(obj), SimpleNamespace(type=self.link_type)

        self.stack = ExitStack()
        self.stack.enter_context(patch.object(self.connections, 'iter_object_links', links))
        self.stack.enter_context(patch.object(self.connections, 'get_connected_link', connected))
        self.stack.enter_context(patch.object(self.connections, 'iter_connected_links', connected_links))

    def tearDown(self):
        self.stack.close()
        meshes = [obj.data for obj in self.created]
        bpy.data.batch_remove(ids=self.created)
        bpy.data.batch_remove(ids=[mesh for mesh in meshes if mesh.users == 0])

    def object(self, name, length, asset_id=0, x=0):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(list(itertools.product((-.145, .145), (-.145, .145), (0, length))), [], [])
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        obj.matrix_world = Matrix.Translation(Vector((x, 0, 0))) @ Matrix.Rotation(1.57079632679, 4, 'Y')
        obj.stagehand.is_stagehand_object = True
        obj.stagehand.uid = str(uuid.uuid4())
        obj.stagehand.asset_id = asset_id
        obj.stagehand.catalogueName = name
        for value in ('structure', 'truss'):
            obj.stagehand.tags.add().value = value
        self.created.append(obj)
        return obj

    def test_curved_catalogue_items_have_reusable_special_tag(self):
        for asset_id in (86, 87):
            self.assertIn('truss-special', self.addon.LoadCatalogue.CATALOGUE_BY_ID[asset_id]['tags'])

    def test_color_legend_groups_by_article_and_filters_each_page(self):
        duplicate = self.object('Another curve', 1, asset_id=86)
        other = self.object('Larger curve', 1, asset_id=87)
        cube = self.object('Cube', .29, asset_id=9)
        cube.stagehand.tags.add().value = 'structure-joint'
        objects = self.objects + [duplicate, other, cube]
        styles = self.pdf._truss_color_map(objects)
        self.assertEqual(styles, self.pdf._truss_color_map(reversed(objects)))
        self.assertEqual(styles[duplicate], styles[self.curve])
        self.assertNotIn(cube, styles)
        general = self.pdf._truss_legend(objects, styles)
        self.assertEqual(len({color for name, color in general}), 4)
        legend = self.pdf._truss_legend([self.curve, duplicate, cube], styles)
        self.assertEqual(legend, [styles[self.curve]])
        self.assertEqual(self.pdf._truss_legend([cube], styles), [])
        views = dict.fromkeys(('Front', 'Left', 'Top', 'Iso'), {'width': 1200, 'height': 850})
        stream, _ = self.pdf._page_content_stream(views, 'Test', [4, 5, 6, 7], legend)
        self.assertIn('Legenda americane', stream)
        self.assertEqual(stream.count(styles[self.curve][0]), 1)
        self.assertNotIn(styles[other][0], stream)

    def test_palette_does_not_repeat_after_initial_colors(self):
        objects = [self.object(f'Member {i}', 1) for i in range(25)]
        styles = self.pdf._truss_color_map(objects)
        self.assertEqual(len({color for name, color in styles.values()}), len(objects))

    def test_existing_instances_with_old_tags_are_recognized_from_catalogue(self):
        self.assertNotIn('truss-special', self.pdf._object_tags(self.curve))
        self.assertTrue(self.pdf._is_special_truss_object(self.curve))
        self.curve.stagehand.asset_id = 87
        self.assertTrue(self.pdf._is_special_truss_object(self.curve))

    def test_custom_special_tag_does_not_depend_on_catalogue_id(self):
        self.left.stagehand.tags.add().value = 'truss-special'
        self.assertTrue(self.pdf._is_special_truss_object(self.left))
        self.assertFalse(self.pdf._is_special_truss_object(self.right))

    def test_lengths_do_not_count_or_bridge_curves_for_both_link_types(self):
        for link_type in (self.pdf.StagehandLinkType.LITEC30, self.pdf.StagehandLinkType.LITEC40):
            self.link_type = link_type
            entries = self.pdf._collect_truss_length_entries(self.objects, link_type)
            self.assertEqual([(round(e['length'], 4), e['quantity']) for e in entries], [(2, 1), (3, 1)])

    def test_dimensions_on_both_modes_stop_at_the_special_member(self):
        for individual in (False, True):
            segments = self.pdf._build_structure_segments(self.objects, individual)
            candidates = self.pdf._build_dimension_candidates(segments, self.pdf._structure_rotation(self.objects))
            self.assertEqual(sorted(round(c['value'], 4) for c in candidates), [2, 3])
            self.assertTrue(all(self.curve not in c['segment'] for c in candidates))
            general = self.pdf._build_general_dimension_candidates(self.objects, individual)
            self.assertEqual(sorted(round(c['value'], 4) for c in general), [2, 3])

    def test_structure_containing_only_specials_has_no_straight_dimensions(self):
        for individual in (False, True):
            self.assertEqual(self.pdf._build_structure_segments([self.curve], individual), [])

    def test_regular_connected_trusses_still_form_one_run(self):
        self.graph = {self.left: [self.right], self.right: [self.left]}
        entries = self.pdf._collect_truss_length_entries([self.left, self.right], self.link_type)
        self.assertEqual([(round(e['length'], 4), e['quantity']) for e in entries], [(5, 1)])

    def test_specials_are_separate_material_entries_and_connections_still_count(self):
        second_curve = self.object('Second curve', 1, asset_id=87)
        details = self.pdf._collect_structure_details(self.objects + [second_curve])
        self.assertEqual(len(details['special_trusses']), 2)
        self.assertEqual([e['quantity'] for e in details['special_trusses']], [1, 1])
        self.assertEqual(details['fasteners']['ovetti_tratte'], 8)
        self.assertEqual(details['fasteners']['chiodi_coppiglie_tratte'], 16)
        self.assertEqual(sum(e['quantity'] for e in self.pdf._collect_bom_entries(self.objects + [second_curve])), 4)

    def test_details_title_and_special_section(self):
        streams = self.pdf._detail_page_streams(self.pdf._collect_structure_details(self.objects))
        text = '\n'.join(streams)
        self.assertIn('Dettagli Strutture', text)
        self.assertNotIn('Struttture', text)
        self.assertIn('Americane speciali', text)
        self.assertIn('litecQX30-curvadiametro200cm', text)
        self.assertNotIn('da 1 metri', text)


if __name__ == '__main__':
    unittest.main()
