import json
import unittest
from unittest.mock import Mock

from .flow_regulation import (FlowRegulation, PHASE_TIMEOUT_S, WEATHER_REFRESH_MS,
                              read_flow_setpoint, sample_issues, stable_sample, stable_window, takeover_commands)


def sample(ms, flow=800, pwm=400):
    return {"guest_ms": ms, "observed_from_ms": ms - 1000, "control_mode": "Flow Setpoint", "setpoint": 800,
            "flow_mode": "AUTO", "outside_temperature_c": 8,
            "firmware": {"heat": True, "ott_valid": True, "lowflow_fault": False, "frequency_hz": [23, 0],
                         "flow_lph": flow, "odu_flow_lph": [flow, flow]},
            "hydraulics": {"hydraulic_profile": "duo-v1.5-reference", "hydraulic_factor": 1.0,
                           "blocked": False, "pump_running": [True, True], "pump_ipwm": [pwm, pwm],
                           "target_flow_lph": 800, "flow_lph": flow}}


class FlowRegulationTests(unittest.TestCase):
    def test_reads_numeric_setpoint_values_from_esp_home(self):
        def read(raw):
            def get(path, *, timeout):
                self.assertEqual(path, "/number/Flow%20Setpoint")
                return json.dumps({"value": raw})
            return read_flow_setpoint(get)

        for raw in (800, 800.0, "800", "800.0"):
            with self.subTest(raw=raw):
                rows = [dict(sample(i * 12000), setpoint=read(raw)) for i in range(6)]
                self.assertTrue(stable_window(rows, 800, "Flow Setpoint"))

        for raw in (True, False, None, "", "bad", "800 L/h", "nan", "inf", "-inf"):
            with self.subTest(raw=raw):
                self.assertIsNone(read(raw))
        self.assertIsNone(read_flow_setpoint(lambda *args, **kwargs: None))

        row = dict(sample(12000), setpoint=read("799"))
        self.assertFalse(stable_sample(row, 800, "Flow Setpoint"))
        row["setpoint"] = read("800")
        row["firmware"]["flow_lph"] = "800"
        self.assertFalse(stable_sample(row, 800, "Flow Setpoint"))

    def test_requires_full_stable_window(self):
        rows = [sample(i * 12000) for i in range(6)]
        self.assertTrue(stable_window(rows, 800, "Flow Setpoint"))
        self.assertFalse(stable_window(rows[:-1], 800, "Flow Setpoint"))
        rows[3]["firmware"]["odu_flow_lph"][1] = 100
        self.assertFalse(stable_window(rows, 800, "Flow Setpoint"))

    def test_rejects_fixed_fixture_and_false_feedback(self):
        row = sample(12000)
        row["hydraulics"]["hydraulic_profile"] = "fixed"
        self.assertFalse(stable_sample(row, 800, "Flow Setpoint"))
        row = sample(12000, flow=850)
        self.assertFalse(stable_sample(row, 800, "Flow Setpoint"))
        row = sample(12000)
        row["hydraulics"]["pump_running"][1] = False
        self.assertFalse(stable_sample(row, 800, "Flow Setpoint"))

    def test_rejects_frost_and_reports_reason(self):
        row = sample(12000)
        row["flow_mode"] = "CM98"
        row["outside_temperature_c"] = None
        self.assertEqual(sample_issues(row, 800, "Flow Setpoint"),
                         ["active flow mode", "outside temperature"])

    def test_weather_reposts_identical_temperature_on_guest_clock(self):
        fleet = Mock(now_ms=0)
        scenario = FlowRegulation(None, fleet)
        get = Mock(return_value=b"")
        self.assertTrue(scenario.refresh_weather(get))
        get.assert_called_once_with("/number/api_input_outside_temperature/set?value=8.0",
                                    timeout=2, method="POST")
        fleet.now_ms = WEATHER_REFRESH_MS - 1
        self.assertTrue(scenario.refresh_weather(get))
        self.assertEqual(get.call_count, 1)
        fleet.now_ms += 1
        self.assertTrue(scenario.refresh_weather(get))
        self.assertEqual(get.call_count, 2)
        self.assertEqual(scenario.result["weather_heartbeats"], [0, WEATHER_REFRESH_MS])

    def test_deadline_reports_failed_phase_and_pending_settings(self):
        fleet = Mock(now_ms=0)
        scenario = FlowRegulation(None, fleet)
        scenario.start_stage("setpoint_800")
        scenario.last_issues = ["physical flow"]
        fleet.now_ms = PHASE_TIMEOUT_S["setpoint_800"] * 1000
        with self.assertRaisesRegex(RuntimeError, "setpoint_800: phase deadline exceeded"):
            scenario.check_deadline()
        self.assertEqual(scenario.result["failure"]["unmet"], ["physical flow"])
        self.assertEqual(scenario.result["failure"]["phase"], "setpoint_800")

    def test_setpoint_direction_is_independent_of_takeover(self):
        scenario = FlowRegulation(None, Mock(now_ms=0))
        for name, target, pwm in (("setpoint_600", 600, 538), ("setpoint_800", 800, 400),
                                  ("setpoint_1000", 1000, 262)):
            rows = [sample(i * 12000, flow=target, pwm=pwm) for i in range(6)]
            for row in rows:
                row["setpoint"] = target
                row["hydraulics"]["target_flow_lph"] = target
            scenario.result["phases"][name] = {"hold": rows, "median_ipwm": pwm, "start_ms": 0}
        scenario.finalize({})
        self.assertTrue(scenario.result["checks"]["inverse_pwm_response"])
        self.assertFalse(scenario.result["checks"]["takeover_800"])

    def test_takeover_checks_both_accepted_wire_commands(self):
        def write(unit, pwm, at_ms=5000, dropped=False):
            return {"unit": unit, "register": 2015, "values": [pwm], "at_ms": at_ms,
                    "exception": False, "dropped": dropped}
        rows = [write(1, 1000), write(1, 440), write(2, 440)]
        self.assertTrue(takeover_commands(rows, 0, 90000)[0])
        self.assertFalse(takeover_commands(rows[:-1], 0, 90000)[0])
        self.assertFalse(takeover_commands([write(1, 50), *rows], 0, 90000)[0])
        self.assertFalse(takeover_commands([write(1, 440), write(2, 440, dropped=True)], 0, 90000)[0])
