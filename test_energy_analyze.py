"""Host-only correctness checks for external-meter integration."""

import os
import tempfile
import unittest

from energy_analyze import analyze


class EnergyAnalyzeTests(unittest.TestCase):
    def _write(self, directory, name, rows):
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8") as output:
            output.write("elapsed_s,voltage_v,current_a\n")
            for row in rows:
                output.write(",".join(str(item) for item in row) + "\n")
        return path

    def test_trapezoidal_energy_and_idle_normalisation(self):
        with tempfile.TemporaryDirectory() as directory:
            workload = self._write(directory, "work.csv", [(0, 5, 0.2), (10, 5, 0.2)])
            idle = self._write(directory, "idle.csv", [(0, 5, 0.1), (10, 5, 0.1)])
            result = analyze(workload, idle, 100)
            self.assertAlmostEqual(result["workload_energy_j"], 10.0)
            self.assertAlmostEqual(result["idle_energy_j_scaled"], 5.0)
            self.assertAlmostEqual(result["incremental_joules_per_inference"], .05)

    def test_duration_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            workload = self._write(directory, "work.csv", [(0, 5, .2), (10, 5, .2)])
            idle = self._write(directory, "idle.csv", [(0, 5, .1), (8, 5, .1)])
            with self.assertRaises(ValueError):
                analyze(workload, idle, 10)


if __name__ == "__main__":
    unittest.main()
