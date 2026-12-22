"""Individual truss dimensions, view propagation, and export preferences."""

import ast
import itertools
import math
from pathlib import Path
from types import SimpleNamespace
import unittest

import test_pdf_general_dimensions as general_tests

Matrix, Vector = general_tests.Matrix, general_tests.Vector


@unittest.skipIf(Matrix is None, "Requires Blender's mathutils")
class IndividualTrussTests(unittest.TestCase):
    def setUp(self):
        self.fixture = general_tests.GeneralDimensionTests()
        self.fixture.setUp()
        self.ns = self.fixture.ns
        path = Path(__file__).with_name('PdfDrawings.py')
        tree = ast.parse(path.read_text(encoding='utf-8'))
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_build_structure_segments']
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), self.ns)
        self.ns.update({
            '_structure_kind': lambda obj: 'truss',
            '_structure_rotation': lambda objects: Matrix.Identity(3),
            '_has_tag': lambda obj, tag: False,
            '_is_truss_object': lambda obj: True,
            '_is_layher_object': lambda obj: False,
            '_is_truss_joint_object': lambda obj: obj.joint,
            '_connected_truss_neighbors': lambda obj, visible: obj.neighbors,
            '_connected_structure_groups': lambda objects: [objects] if objects else [],
        })
        self.first = self.truss('2m', 0, 2)
        self.second = self.truss('3m', 2, 3)
        self.left = self.truss('Left cube', -.29, .29, joint=True)
        self.right = self.truss('Right cube', 5, .29, joint=True)
        self.objects = [self.left, self.first, self.second, self.right]
        for a, b in zip(self.objects, self.objects[1:]):
            a.neighbors.append(b)
            b.neighbors.append(a)

    def truss(self, name, x, length, joint=False):
        return SimpleNamespace(
            name_full=name, joint=joint, neighbors=[], is_structure=True,
            matrix_world=Matrix.Translation(Vector((x, 0, 0))) @ Matrix.Rotation(math.pi/2, 4, 'Y'),
            bound_box=list(itertools.product((-.145, .145), (-.145, .145), (0, length))),
        )

    def candidates(self, enabled=False, objects=None):
        segments = self.ns['_build_structure_segments'](
            self.objects if objects is None else objects, individual_truss_dimensions=enabled)
        return self.ns['_build_dimension_candidates'](segments, Matrix.Identity(3))

    def test_default_still_measures_connected_5m_run(self):
        candidates = self.candidates()
        runs = [c for c in candidates if not c['is_joint']]
        self.assertEqual(len(runs), 1)
        self.assertAlmostEqual(runs[0]['value'], 5, places=4)

    def test_enabled_measures_2m_and_3m_without_changing_cubes(self):
        candidates = self.candidates(True)
        self.assertEqual(sorted(round(c['value'], 4) for c in candidates if c['is_individual_truss']), [2, 3])
        self.assertEqual(sum(c['is_joint'] for c in candidates), 2)
        self.assertFalse(any(c['is_joint'] and c['is_individual_truss'] for c in candidates))

    def test_run_without_end_cubes_is_split_too(self):
        self.first.neighbors = [self.second]
        self.second.neighbors = [self.first]
        candidates = self.candidates(True, [self.first, self.second])
        self.assertEqual(sorted(round(c['value'], 4) for c in candidates), [2, 3])

    def test_general_and_individual_candidates_match_in_each_view(self):
        general = self.ns['_build_general_dimension_candidates'](self.objects, individual_truss_dimensions=True)
        individual = self.candidates(True)
        for view in ('Front', 'Top', 'Iso'):
            a = self.fixture.project(general, view)
            b = self.fixture.project(individual, view)
            self.assertEqual(sorted(round(c['value'], 4) for c in a), sorted(round(c['value'], 4) for c in b))
            self.assertEqual(sorted(round(c['value'], 4) for c in a if c['candidate']['is_individual_truss']), [2, 3])

    def test_equal_modules_are_not_deduplicated_in_iso(self):
        self.second.bound_box = list(itertools.product((-.145, .145), (-.145, .145), (0, 2)))
        candidates = self.candidates(True)
        for view in ('Front', 'Top', 'Iso'):
            axes = self.fixture.project(candidates, view)
            self.assertEqual(sum(a['candidate']['is_individual_truss'] for a in axes), 2)

    def test_parallel_modules_with_same_stations_are_quoted_once_per_view(self):
        first = self.truss('front 2m', 0, 2)
        back = self.truss('back 2m', 0, 2)
        back.matrix_world.translation.y = 5
        candidates = self.candidates(True, [first, back])
        for view in ('Front', 'Top', 'Iso', 'Front'):
            self.assertEqual(len(self.fixture.project(candidates, view)), 1)

    def test_parallel_composed_runs_are_quoted_once_per_view(self):
        back_first = self.truss('back 2m', 0, 2)
        back_second = self.truss('back 3m', 2, 3)
        for obj in (back_first, back_second):
            obj.matrix_world.translation.y = 5
        candidates = self.ns['_build_dimension_candidates'](
            [[self.first, self.second], [back_first, back_second]], Matrix.Identity(3))
        for view in ('Front', 'Top', 'Iso', 'Front'):
            axes = self.fixture.project(candidates, view)
            self.assertEqual(len(axes), 1)
            self.assertAlmostEqual(axes[0]['value'], 5, places=4)

    def test_vertical_modules_are_not_quoted_from_above(self):
        self.first.matrix_world = Matrix.Identity(4)
        for individual in (False, True):
            candidates = self.candidates(individual, [self.first])
            self.assertEqual(self.fixture.project(candidates, 'Top'), [])
            for view in ('Front', 'Left', 'Iso'):
                self.assertEqual(len(self.fixture.project(candidates, view)), 1)

    def test_individual_modules_at_different_stations_are_not_merged(self):
        self.second.bound_box = self.first.bound_box
        self.second.matrix_world.translation.x = 5
        candidates = self.candidates(True, [self.first, self.second])
        for view in ('Front', 'Top', 'Iso'):
            self.assertEqual(len(self.fixture.project(candidates, view)), 2)

    def test_same_span_on_different_structures_is_preserved(self):
        back = self.truss('other structure 2m', 0, 2)
        back.matrix_world.translation.y = 5
        candidates = [dict(c, structure_index=i)
                      for i, c in enumerate(self.candidates(True, [self.first, back]))]
        for view in ('Front', 'Top', 'Iso'):
            self.assertEqual(len(self.fixture.project(candidates, view)), 2)

    def test_projected_joint_duplicates_are_removed_but_visible_axes_stay(self):
        back = self.truss('back cube', -.29, .29, joint=True)
        back.matrix_world.translation.y = 5
        candidates = self.ns['_build_dimension_candidates']([
            self.ns['_StructureSegment']([obj], quote_axis='X') for obj in (self.left, back)
        ], Matrix.Identity(3))
        self.assertEqual(len(self.fixture.project(candidates, 'Front')), 1)
        self.assertEqual(len(self.fixture.project(candidates, 'Iso')), 2)

    def test_local_z_is_used_even_if_cross_section_is_longer(self):
        self.first.bound_box = list(itertools.product((-4, 4), (-.145, .145), (0, 2)))
        candidate = next(c for c in self.candidates(True) if c['segment'] == (self.first,))
        self.assertAlmostEqual(candidate['value'], 2)

    def test_inclined_scaled_module_keeps_actual_length(self):
        self.first.matrix_world = (Matrix.Rotation(.4, 4, 'Z') @ self.first.matrix_world
                                   @ Matrix.Diagonal(Vector((1, 1, 1.5, 1))))
        candidate = next(c for c in self.candidates(True) if c['segment'] == (self.first,))
        self.assertAlmostEqual(candidate['value'], 3, places=4)
        for view in ('Front', 'Top', 'Iso'):
            axes = self.fixture.project([candidate], view)
            self.assertEqual(len(axes), 1)
            self.assertAlmostEqual(axes[0]['value'], 3, places=4)

    def test_option_does_not_change_layher_or_tagged_stage_segments(self):
        expected = [object()]
        self.ns['_structure_kind'] = lambda obj: 'layher'
        self.ns['_build_layher_segments'] = lambda objects: expected
        self.assertIs(self.ns['_build_structure_segments'](self.objects, True), expected)
        self.ns['_structure_kind'] = lambda obj: None
        self.ns['_build_tagged_axis_segments'] = lambda objects: expected
        self.assertIs(self.ns['_build_structure_segments'](self.objects, True), expected)

    def test_chain_contains_members_and_cubes_but_not_perpendicular_branch(self):
        upright = self.truss('upright', 0, 3)
        upright.matrix_world = Matrix.Identity(4)
        upright.neighbors = [self.left]
        self.left.neighbors.append(upright)
        candidates = self.candidates(True, self.objects + [upright])
        horizontal = [c for c in candidates if c['axis'] == 'X']
        vertical = [c for c in candidates if c['axis'] == 'Z']
        self.assertEqual(len({c['dimension_chain'] for c in horizontal}), 1)
        self.assertEqual(len({c['dimension_chain'] for c in vertical}), 1)
        self.assertNotEqual(horizontal[0]['dimension_chain'], vertical[0]['dimension_chain'])

    def test_deduplication_unifies_equivalent_chains_and_keeps_both_anchor_sides(self):
        back_first = self.truss('back 2m', 0, 2)
        back_second = self.truss('back 3m', 2, 3)
        for obj in (back_first, back_second):
            obj.matrix_world.translation.y = 5
        back_first.neighbors, back_second.neighbors = [back_second], [back_first]
        axes = self.fixture.project(self.candidates(True, self.objects + [back_first, back_second]), 'Top')
        members = [a for a in axes if a['candidate']['is_individual_truss']]
        self.assertEqual(len(members), 2)
        self.assertEqual(len({a['dimension_chain'] for a in members}), 1)
        self.assertTrue(all(len(a['edge_options']) == 8 for a in members))


class TrussExportSettingsTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).with_name('PdfDrawings.py')
        tree = ast.parse(path.read_text(encoding='utf-8'))
        names = {'PDF_EXPORT_SETTINGS_KEY', 'PDF_EXPORT_DEFAULTS'}
        nodes = [n for n in tree.body if (
            isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)
        ) or (isinstance(n, ast.FunctionDef) and n.name in {'_restore_pdf_export_settings', '_save_pdf_export_settings'})]
        self.ns = {}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), self.ns)

    def test_old_projects_default_to_composed_dimensions(self):
        operator = SimpleNamespace()
        self.ns['_restore_pdf_export_settings'](operator, {})
        self.assertFalse(operator.individual_truss_dimensions)
        self.assertEqual(operator.dimension_mode, 'NUMERIC')

    def test_color_mode_preserves_hidden_numeric_preferences(self):
        scene = {}
        operator = SimpleNamespace(**self.ns['PDF_EXPORT_DEFAULTS'])
        operator.dimension_mode = 'COLORS'
        operator.include_general_dimensions = True
        operator.include_dimensioned_views = False
        operator.individual_truss_dimensions = True
        self.ns['_save_pdf_export_settings'](operator, scene)
        restored = SimpleNamespace()
        self.ns['_restore_pdf_export_settings'](restored, scene)
        self.assertEqual(restored, operator)

    def test_option_is_saved_and_restored_with_other_export_settings(self):
        scene = {}
        original = SimpleNamespace(**self.ns['PDF_EXPORT_DEFAULTS'])
        original.individual_truss_dimensions = True
        self.ns['_save_pdf_export_settings'](original, scene)
        restored = SimpleNamespace()
        self.ns['_restore_pdf_export_settings'](restored, scene)
        self.assertTrue(restored.individual_truss_dimensions)


if __name__ == '__main__':
    unittest.main()
