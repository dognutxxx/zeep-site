"""Guard the launcher seam: configured Influx must be enabled, not merely named."""
from pathlib import Path
import unittest


class StartSystemTests(unittest.TestCase):
    def test_launcher_enables_the_configured_influx_writer(self):
        script = Path(__file__).with_name("start_system.ps1").read_text(encoding="utf-8")
        arguments = script.split("$arguments = @(", 1)[1].split(")\n\n$bridge", 1)[0]
        self.assertIn('"--influx-url"', arguments)
        self.assertIn('"--influx-token"', arguments)
        self.assertIn('"--influx-enabled"', arguments)


if __name__ == "__main__":
    unittest.main()
