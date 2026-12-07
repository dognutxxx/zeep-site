"""Snapshot integrity and recovery checks shared by CPython and MicroPython."""

import os
import tempfile
import unittest

from latent_engine import Int8AssociativeLatentEngine, ModellessLatentEngine
from latent_snapshot import freeze, inspect, thaw


class LatentSnapshotTests(unittest.TestCase):
    def _engine(self):
        engine = ModellessLatentEngine(4)
        engine.observe(28.0, 55.0)
        engine.observe(29.2, 56.0)
        return engine

    def test_roundtrip_preserves_state_and_retrieval(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "latent")
            source = self._engine()
            frozen = freeze(source, path)
            restored = ModellessLatentEngine(4)
            result = thaw(restored, path)
            self.assertEqual(result["generation"], frozen["generation"])
            self.assertEqual(restored.state, source.state)
            self.assertEqual(restored.previous_temperature, source.previous_temperature)
            self.assertEqual(restored.observe(30.4, 56.0)["label"],
                             source.observe(30.4, 56.0)["label"])

    def test_corrupt_newest_slot_falls_back_to_previous_valid_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "latent")
            first = self._engine()
            one = freeze(first, path)
            second = self._engine()
            second.observe(37.0, 82.0)
            two = freeze(second, path)
            with open(path + "." + str(two["slot"]), "r+b") as target:
                target.seek(0)
                target.write(b"!")
            restored = ModellessLatentEngine(4)
            recovered = thaw(restored, path)
            self.assertEqual(recovered["generation"], one["generation"])
            self.assertEqual(len(inspect(path, 4)), 1)

    def test_wrong_dimension_is_not_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "latent")
            freeze(self._engine(), path)
            self.assertIsNone(thaw(ModellessLatentEngine(8), path))

    def test_int8_roundtrip_preserves_trajectory_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "latent")
            source = Int8AssociativeLatentEngine(state_alpha=0.5,
                                                  trajectory_gate=True)
            source.observe(27.0, 55.0)
            source.observe(28.2, 55.0)
            freeze(source, path)
            restored = Int8AssociativeLatentEngine(state_alpha=0.5,
                                                    trajectory_gate=True)
            thaw(restored, path)
            self.assertEqual(restored.previous_delta_temperature,
                             source.previous_delta_temperature)
            self.assertEqual(restored.observe(29.4, 55.0)["acceleration_temperature"],
                             source.observe(29.4, 55.0)["acceleration_temperature"])


if __name__ == "__main__":
    unittest.main()
