import importlib.util
from pathlib import Path
import unittest


_spec = importlib.util.spec_from_file_location(
    "routing", Path(__file__).with_name("PowerManagement") / "routing.py"
)
routing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(routing)


class PowerRelayTests(unittest.TestCase):
    def setUp(self):
        self.positions = [(0, 0), (1, 0), (1, 2), (2, 2), (3, 2)]
        self.routes = {(0, 1), (1, 2), (1, 3), (1, 4)}

    def test_relay_removes_only_the_replaced_branch(self):
        relay = routing.RelayCandidate(source=2, target=3, outlet_uid="out-2", length=1)
        trunk, relays = routing.optimize_relays(0, self.routes, (2, 3, 4), [relay], self.positions)

        self.assertEqual(relays, {3: relay})
        self.assertEqual(trunk, {(0, 1), (1, 2), (1, 4)})

    def test_rejects_cycles_and_reusing_an_outlet(self):
        relay = routing.RelayCandidate(source=2, target=3, outlet_uid="out-2", length=0.1)
        reused_outlet = routing.RelayCandidate(source=2, target=4, outlet_uid="out-2", length=1)
        loop = routing.RelayCandidate(source=3, target=2, outlet_uid="out-3", length=1)
        trunk, relays = routing.optimize_relays(
            0, self.routes, (2, 3, 4), [relay, reused_outlet, loop], self.positions
        )

        self.assertEqual(relays, {3: relay})
        self.assertIn((1, 2), trunk)
        self.assertIn((1, 4), trunk)

    def test_keeps_the_existing_branch_when_the_relay_is_longer(self):
        longer = routing.RelayCandidate(source=2, target=3, outlet_uid="out-2", length=3)
        trunk, relays = routing.optimize_relays(0, self.routes, (2, 3, 4), [longer], self.positions)

        self.assertFalse(relays)
        self.assertEqual(trunk, self.routes)


if __name__ == "__main__":
    unittest.main()
