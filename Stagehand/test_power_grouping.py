import importlib.util
from decimal import Decimal
from pathlib import Path
import unittest


_spec = importlib.util.spec_from_file_location(
    "solver", Path(__file__).with_name("PowerManagement") / "solver.py"
)
solver = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(solver)


class PowerGroupingTests(unittest.TestCase):
    def groups(self, loads, paths, attachments=(), limit=3600, dispersion=None):
        dispersion = dispersion or {}
        graph = solver.PowerSolver(max_power_for_line=limit)
        graph.steiner_paths.update(paths)
        for node, (watts, model) in loads.items():
            neighbors = {str(b) for a, b in attachments if a == node}
            neighbors.update(str(a) for a, b in attachments if b == node)
            graph.power_inputs[node] = solver.PowerInputNode(
                (node, 0, 0), watts, object_uid=str(node), model=model,
                mechanical_neighbors=frozenset(neighbors),
                earth_dispersion_ma=dispersion.get(node, 0),
            )
            graph.power_node_consumptions[node] = watts

        graph._subdivide_power_lines()
        groups = list(graph.power_lines_path.values())
        self.assertCountEqual([node for group in groups for node in group], loads.keys())
        for line, group in graph.power_lines_path.items():
            watts = sum(loads[node][0] for node in group)
            self.assertLessEqual(watts, limit)
            self.assertEqual(graph.power_lines_consumption[line], watts)
            total_ma = sum(Decimal(str(dispersion.get(node, 0))) for node in group)
            self.assertLessEqual(total_ma, 30)
            self.assertEqual(graph.power_lines_dispersion_ma[line], total_ma)
        return groups

    def test_attached_led_panels_split_on_leakage_even_below_watt_limit(self):
        loads = {node: (150, 20) for node in range(1, 18)}
        groups = self.groups(
            loads, {0: set(loads)}, [(i, i + 1) for i in range(1, 17)],
            dispersion=dict.fromkeys(loads, 1.8),
        )
        self.assertCountEqual([len(group) for group in groups], [16, 1])

    def test_exact_limit_allows_other_loads_with_no_dispersion(self):
        loads = {node: (100, 1) for node in range(1, 12)}
        dispersion = dict.fromkeys(range(1, 10), 3.2)
        dispersion[10] = 1.2
        self.assertEqual(self.groups(loads, {0: set(loads)}, dispersion=dispersion), [set(loads)])

    def test_mixed_models_cannot_exceed_limit_even_with_zero_watts(self):
        loads = {1: (0, 1), 2: (100, 2)}
        groups = self.groups(loads, {0: set(loads)}, dispersion={1: 15, 2: 15.01})
        self.assertCountEqual(groups, [{1}, {2}])

    def test_single_load_above_limit_stops_generation(self):
        with self.assertRaisesRegex(solver.PowerSolverError, "Panel.*30 mA"):
            solver.PowerInputNode((0, 0, 0), label="Panel", earth_dispersion_ma=30.1)

    def test_connected_cabinets_meet_before_lighting_can_claim_them(self):
        loads = {node: (900, 1) for node in range(1, 5)}
        loads.update({node: (450, 11) for node in range(5, 8)})
        paths = {0: {4, 10}, 10: {2, 3, 11}, 11: {1, 12}, 12: {5, 6, 7}}
        groups = self.groups(loads, paths, [(1, 2), (2, 3), (3, 4)])
        self.assertCountEqual(groups, [{1, 2, 3, 4}, {5, 6, 7}])

    def test_direct_attachment_precedes_model(self):
        loads = {1: (1800, 1), 2: (1800, 1), 3: (1800, 2)}
        groups = self.groups(loads, {0: {3, 10}, 10: {1, 2}}, [(2, 3)])
        self.assertCountEqual(groups, [{2, 3}, {1}])

    def test_same_model_precedes_a_closer_mixed_pair_on_equal_outlet_count(self):
        loads = {1: (1800, 1), 2: (1800, 1), 3: (1800, 2), 4: (1800, 2)}
        paths = {0: {10, 11}, 10: {1, 3}, 11: {2, 4}}
        self.assertCountEqual(self.groups(loads, paths), [{1, 2}, {3, 4}])

    def test_mixing_models_can_save_an_outlet(self):
        loads = {1: (1000, 1), 2: (1000, 1), 3: (2000, 2), 4: (2000, 2)}
        groups = self.groups(loads, {0: {1, 2, 3, 4}}, limit=3000)
        self.assertEqual(len(groups), 2)
        for group in groups:
            self.assertEqual({loads[node][1] for node in group}, {1, 2})


if __name__ == "__main__":
    unittest.main()
