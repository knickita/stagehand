import importlib.util
from pathlib import Path
import unittest


_spec = importlib.util.spec_from_file_location(
    "phase_patch", Path(__file__).with_name("PowerManagement") / "phase_patch.py"
)
phase_patch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(phase_patch)


class PowerPhasePatchTests(unittest.TestCase):
    def test_uneven_lines_balance_on_a_six_outlet_panel(self):
        watts = dict(enumerate((2800, 2600, 2400, 2200, 2000, 1800)))
        phases = [1, 1, 2, 2, 3, 3]
        candidates = {
            line_id: [
                phase_patch.OutletCandidate(line_id, outlet, (line_id,), abs(line_id - outlet), 0)
                for outlet in range(6)
            ]
            for line_id in watts
        }
        initial = {line_id: candidates[line_id][line_id] for line_id in watts}
        patch = phase_patch.balance_panel(initial, candidates, phases, watts)

        self.assertEqual(len({candidate.outlet_index for candidate in patch.values()}), len(initial))
        loads = [0, 0, 0]
        for line_id, candidate in patch.items():
            loads[phases[candidate.outlet_index] - 1] += watts[line_id]
        self.assertEqual(loads, [4600, 4600, 4600])

    def test_same_loads_remain_reachable_after_repatch(self):
        phases = [1, 1, 2, 3]
        watts = {0: 1000, 1: 1000}
        initial = {
            0: phase_patch.OutletCandidate(0, 0, (10,), 1, 0),
            1: phase_patch.OutletCandidate(1, 1, (20,), 1, 0),
        }
        candidates = {
            0: [initial[0], phase_patch.OutletCandidate(0, 2, (11,), 1, 0)],
            1: [initial[1], phase_patch.OutletCandidate(1, 3, (20,), 2, 0)],
        }
        patch = phase_patch.balance_panel(initial, candidates, phases, watts)

        self.assertEqual(patch[0], initial[0])
        self.assertEqual(patch[1].outlet_index, 3)

    def test_prefers_the_first_outlet_when_phase_balance_is_equal(self):
        first = phase_patch.OutletCandidate(0, 0, (10,), 8, 0)
        initial = {0: phase_patch.OutletCandidate(0, 1, (10,), 1, 0)}
        candidates = {0: [initial[0], first]}

        self.assertEqual(phase_patch.balance_panel(initial, candidates, [1, 2], {0: 1000}), {0: first})

    def test_repacks_a_balanced_panel_onto_the_first_ports_of_each_phase(self):
        watts = dict(enumerate((2000, 2000, 2000)))
        phases = [1, 2, 3, 1, 2, 3]
        candidates = {
            line_id: [
                phase_patch.OutletCandidate(line_id, outlet, (line_id,), abs(line_id + 3 - outlet), 0)
                for outlet in range(6)
            ]
            for line_id in watts
        }
        initial = {line_id: candidates[line_id][line_id + 3] for line_id in watts}
        patch = phase_patch.balance_panel(initial, candidates, phases, watts)

        used = {candidate.outlet_index for candidate in patch.values()}
        self.assertEqual(used, {0, 1, 2})

    def test_panels_with_one_line_each_use_different_phases_on_a_shared_feeder(self):
        watts = dict(enumerate((2000, 2000, 2000)))
        phases = [1, 2, 3] * 3
        initial = {}
        candidates = {}
        feeders = {}
        for line_id in watts:
            panel = f"panel-{line_id}"
            options = [
                phase_patch.OutletCandidate(line_id, line_id * 3 + phase, (line_id,), phase, 0)
                for phase in range(3)
            ]
            candidates[panel] = {line_id: options}
            initial[panel] = {line_id: options[0]}
            feeders[panel] = "shared feeder"

        patch = phase_patch.balance_panels(initial, candidates, phases, watts, feeders)

        self.assertEqual({phases[candidate.outlet_index] for candidate in patch.values()}, {1, 2, 3})


if __name__ == "__main__":
    unittest.main()
