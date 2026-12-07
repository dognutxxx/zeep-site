import unittest

from rest_monitor import DEMO_QUIET_MS, RestMonitor


class RestMonitorTests(unittest.TestCase):
    def test_demo_quiet_window_and_motion_edge(self):
        monitor = RestMonitor()
        monitor.start(100)
        monitor.observe_motion(True, 1000)
        monitor.observe_motion(True, 1100)
        self.assertEqual(len([e for e in monitor.events if e["kind"] == "motion"]), 1)
        monitor.observe_motion(False, 1200)
        self.assertFalse(monitor.quiet_observed(1000 + DEMO_QUIET_MS - 1))
        self.assertTrue(monitor.quiet_observed(1200 + DEMO_QUIET_MS))

    def test_profile_locks_while_active_and_summary_has_facts(self):
        monitor = RestMonitor()
        monitor.set_profile("standard")
        monitor.start(0)
        with self.assertRaises(ValueError):
            monitor.set_profile("demo")
        for second in range(12):
            monitor.observe_environment(25 + second / 10, 60, second * 2000)
        summary = monitor.end(30_000)
        self.assertEqual(summary["profile"], "standard")
        self.assertEqual(summary["motion_events"], 0)
        self.assertEqual(summary["temperature_c"]["min"], 25.0)

    def test_error_and_environment_deviation_never_change_quiet_window(self):
        monitor = RestMonitor()
        monitor.start(0)
        for tick in range(10):
            monitor.observe_environment(25, 60, tick * 2000)
        monitor.observe_environment(28, 75, 22_000)
        monitor.sensor_error("dht11", "timeout", 23_000)
        self.assertEqual(monitor.quiet_elapsed_ms(24_000), 24_000)
        self.assertEqual(monitor.deviations, 1)
        self.assertEqual(monitor.sensor_health, 1)


if __name__ == "__main__":
    unittest.main()
