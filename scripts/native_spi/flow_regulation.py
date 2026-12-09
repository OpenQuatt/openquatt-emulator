"""Measure the stock Duo firmware's PI controller against the calibrated plant."""
import json
from math import isfinite
from statistics import median, mean
from time import monotonic
from urllib.parse import urlencode

from .dynamics import Dynamics, entity, near, value
from .lowflow import command_value

SAMPLE_MS = 12000
MAX_GAP_MS = 25000
HOLD_MS = 60000
TOLERANCE = 25.0
OUTSIDE_C = 8.0
WEATHER_REFRESH_MS = 60000
WEATHER_ACK_LIMIT_MS = 120000
PHASE_TIMEOUT_S = {"configure": 180, "standby": 180, "setpoint_600": 540,
                   "setpoint_800": 540, "setpoint_1000": 540,
                   "manual_500": 180, "takeover_800": 540}
PHASES = (
    ("setpoint_600", 600, "Flow Setpoint"),
    ("setpoint_800", 800, "Flow Setpoint"),
    ("setpoint_1000", 1000, "Flow Setpoint"),
    ("manual_500", 655, "Manual PWM"),
    ("takeover_800", 800, "Flow Setpoint"),
)


def read_flow_setpoint(get):
    # ESPHome may serialize a number entity's value as text.
    raw = value(get, "number", "Flow Setpoint")
    if type(raw) not in (int, float, str):
        return None
    try:
        setpoint = float(raw)
    except (ValueError, OverflowError):
        return None
    return setpoint if isfinite(setpoint) else None


def sample_issues(sample, target, mode):
    fw = sample["firmware"]
    h = sample["hydraulics"]
    pwm = h["pump_ipwm"]
    checks = {
        "calibrated fixture": h["hydraulic_profile"] == "duo-v1.5-reference"
            and near(h["hydraulic_factor"], 1.0) and not h["blocked"],
        "both pumps running": h["pump_running"] == [True, True],
        "common PWM": len(pwm) == 2 and pwm[0] == pwm[1] and type(pwm[0]) is int and 50 <= pwm[0] <= 850,
        "manual PWM": mode != "Manual PWM" or pwm == [500, 500],
        "heat demand": fw["heat"] is True and fw["ott_valid"] is True,
        "no lowflow fault": fw["lowflow_fault"] is False,
        "configured mode": sample["control_mode"] == mode,
        "active flow mode": sample["flow_mode"] == ("MANUAL" if mode == "Manual PWM" else "AUTO"),
        "outside temperature": near(sample["outside_temperature_c"], OUTSIDE_C, 0.2),
        "setpoint readback": mode != "Flow Setpoint" or near(sample["setpoint"], target),
        "compressor running": any(type(f) in (int, float) and f > 3 for f in fw["frequency_hz"]),
        "hydraulic target": near(h["target_flow_lph"], target, 35),
        "physical flow": near(h["flow_lph"], target, TOLERANCE),
        "firmware feedback": all(near(v, target, TOLERANCE) and near(v, h["flow_lph"], 30)
                                 for v in [fw["flow_lph"], *fw["odu_flow_lph"]]),
        "sample freshness": 0 <= sample["guest_ms"] - sample["observed_from_ms"] <= MAX_GAP_MS,
    }
    return [name for name, ok in checks.items() if not ok]


def stable_sample(sample, target, mode):
    return not sample_issues(sample, target, mode)

def stable_window(rows, target, mode):
    return (
        len(rows) >= 5 and rows[-1]["guest_ms"] - rows[0]["guest_ms"] >= HOLD_MS
        and all(0 < b["guest_ms"] - a["guest_ms"] <= MAX_GAP_MS for a, b in zip(rows, rows[1:]))
        and all(stable_sample(row, target, mode) for row in rows)
        and max(row["firmware"]["flow_lph"] for row in rows)
            - min(row["firmware"]["flow_lph"] for row in rows) <= 30
    )


def takeover_commands(writes, start_ms, end_ms):
    accepted = {1: [], 2: []}
    for row in writes:
        if (row["unit"] not in accepted or row["exception"] or row["dropped"]
                or not start_ms <= row["at_ms"] <= end_ms):
            continue
        pwm = command_value(row, 2015)
        if pwm is not None and pwm != 1000:
            accepted[row["unit"]].append({"ms": row["at_ms"], "pwm": pwm})
    # 50 is full speed, not an acceptable initial takeover in this healthy fixture.
    ok = all(rows and 50 < rows[0]["pwm"] <= 850 for rows in accepted.values())
    return ok, accepted


class FlowRegulation(Dynamics):
    settings = tuple(row for row in Dynamics.settings if row[1] != "Flow Setpoint") + (
        ("number", "Flow Setpoint", 600),
        ("select", "Heating Control Mode", "Power House"),
        ("number", "Manual iPWM", 500),
    )

    def __init__(self, thermostat, fleet):
        super().__init__(thermostat, fleet)
        self.index = 0
        self.last_sample_ms = None
        self.hold = []
        self.last_weather_ms = None
        self.last_progress_ms = None
        self.last_issues = []
        self.stage_started_ms = self.fleet.now_ms
        self.stage_started_wall = monotonic()
        self.result.update(version=2, phases={}, measurements=[], weather_heartbeats=[],
                           acceptance={"flow_tolerance_lph": TOLERANCE, "stable_ms": HOLD_MS,
                                       "max_sample_gap_ms": MAX_GAP_MS, "stable_spread_lph": 30,
                                       "phase_timeout_s": dict(PHASE_TIMEOUT_S),
                                       "weather_refresh_ms": WEATHER_REFRESH_MS})

    def emit(self, event, **fields):
        print("FLOW_HIL " + json.dumps({"event": event, "stage": self.result["stage"],
                                       "guest_ms": self.fleet.now_ms, **fields}), flush=True)

    def start_stage(self, stage):
        self.result["stage"] = stage
        self.stage_started_ms = self.fleet.now_ms
        self.stage_started_wall = monotonic()
        self.last_progress_ms = None
        self.last_issues = []
        self.emit("phase_start", timeout_s=PHASE_TIMEOUT_S[stage])

    def fail(self, reason):
        stage = self.result["stage"]
        current = self.result.get("current", {})
        diagnostic = {
            "phase": stage, "reason": reason, "elapsed_guest_s": (self.fleet.now_ms - self.stage_started_ms) / 1000,
            "elapsed_wall_s": round(monotonic() - self.stage_started_wall, 1),
            "unmet": list(self.last_issues), "pending_settings": [row[1] for row in self.settings_pending],
            "current": current,
        }
        self.result["failure"] = diagnostic
        self.result["violation"] = f"{stage}: {reason}; unmet={self.last_issues}"
        self.emit("phase_failed", reason=reason, unmet=self.last_issues,
                  flow_lph=current.get("firmware", {}).get("flow_lph"),
                  cm=current.get("firmware", {}).get("mode"),
                  flow_mode=current.get("flow_mode"), outside_c=current.get("outside_temperature_c"),
                  pwm=current.get("hydraulics", {}).get("pump_ipwm"))
        raise RuntimeError(self.result["violation"])

    def check_deadline(self):
        stage = self.result["stage"]
        if stage == "complete":
            return
        limit = PHASE_TIMEOUT_S[stage]
        if (self.fleet.now_ms - self.stage_started_ms >= limit * 1000
                or monotonic() - self.stage_started_wall >= limit + 60):
            self.fail(f"phase deadline exceeded ({limit} guest seconds, wall limit {limit + 60} s)")

    def refresh_weather(self, get):
        now = self.fleet.now_ms
        if self.last_weather_ms is not None and now - self.last_weather_ms < WEATHER_REFRESH_MS:
            return True
        path = entity("number", "api_input_outside_temperature") + "/set?" + urlencode({"value": OUTSIDE_C})
        if get(path, timeout=2, method="POST") is not None:
            self.last_weather_ms = self.fleet.now_ms
            self.result["weather_heartbeats"].append(self.last_weather_ms)
            return True
        since = self.last_weather_ms if self.last_weather_ms is not None else self.stage_started_ms
        if now - since >= WEATHER_ACK_LIMIT_MS:
            self.fail("outside-temperature API heartbeat not acknowledged")
        return False

    def configure_phase(self, get):
        # Record the actual AUTO request, not the preceding manual-mode writes.
        path = entity("select", "Flow Control Mode") + "/set?" + urlencode({"option": "Flow Setpoint"})

        def tracked_get(url, *args, **kwargs):
            if self.result["stage"] == "takeover_800" and url == path and kwargs.get("method") == "POST":
                self.result["phases"]["takeover_800"].setdefault("mode_request_ms", self.fleet.now_ms)
            return get(url, *args, **kwargs)
        return self.configure(tracked_get)

    def enter(self, index):
        self.index = index
        name, target, mode = PHASES[index]
        self.hold = []
        self.start_stage(name)
        self.result["phases"][name] = {"start_ms": self.fleet.now_ms, "target_lph": target, "mode": mode}
        if index:
            self.settings_pending = []
            if mode == "Flow Setpoint":
                self.settings_pending.append(("number", "Flow Setpoint", target))
            self.settings_pending.append(("select", "Flow Control Mode", mode))

    def observe(self, get):
        stage = self.result["stage"]
        if stage == "complete":
            return
        self.check_deadline()
        if stage == "configure":
            if self.configure(get):
                self.result["gains"] = {name: value(get, "number", name) for name in ("Flow PI Kp", "Flow PI Ki")}
                self.start_stage("standby")
            return
        if not self.refresh_weather(get):
            return
        if self.settings_pending and not self.configure_phase(get):
            return
        if self.last_sample_ms is not None and self.fleet.now_ms - self.last_sample_ms < SAMPLE_MS:
            return
        sample = self.sample(get)
        sample["control_mode"] = value(get, "select", "Flow Control Mode")
        sample["setpoint"] = read_flow_setpoint(get)
        sample["flow_mode"] = value(get, "text_sensor", "Flow Mode")
        sample["outside_temperature_c"] = value(get, "sensor", "Outside Temperature (Selected)")
        with self.fleet.lock:
            sample["hydraulics"] = self.fleet.hydraulics()
            sample["guest_ms"] = self.fleet.now_ms
        self.last_sample_ms = sample["guest_ms"]
        self.result["current"] = sample
        self.result["measurements"].append({"stage": stage, **sample})
        fw = sample["firmware"]
        if stage == "standby":
            if (fw["ott_valid"] is True and fw["heat"] is False and fw["otb_link"] is True
                    and near(sample["outside_temperature_c"], OUTSIDE_C, 0.2)
                    and self.no_flow(sample) and all(near(f, 0) for f in fw["frequency_hz"])):
                self.result["checkpoints"]["standby"] = sample
                self.enter(0)
                self.set_heat(True)
            return
        name, target, mode = PHASES[self.index]
        self.last_issues = sample_issues(sample, target, mode)
        self.result["current_unmet"] = list(self.last_issues)
        if (fw["mode"] or "").startswith("CM98") or sample["flow_mode"] == "CM98":
            self.fail("unexpected frost circulation in nominal 8 C scenario")
        if fw["lowflow_fault"] is True:
            self.fail("unexpected latched lowflow fault in nominal hydraulic scenario")
        if self.last_progress_ms is None or sample["guest_ms"] - self.last_progress_ms >= 60000:
            self.last_progress_ms = sample["guest_ms"]
            self.emit("progress", target_lph=target, flow_lph=fw["flow_lph"],
                      pwm=sample["hydraulics"]["pump_ipwm"], cm=fw["mode"],
                      flow_mode=sample["flow_mode"], outside_c=sample["outside_temperature_c"], unmet=self.last_issues)
        if self.last_issues:
            self.hold = []
            return
        if self.hold and sample["guest_ms"] - self.hold[-1]["guest_ms"] > MAX_GAP_MS:
            self.hold = []
        self.hold.append(sample)
        # Keep the latest uninterrupted 60-second window rather than allowing
        # an earlier transient to poison every subsequent steady window.
        while len(self.hold) > 5 and self.hold[-1]["guest_ms"] - self.hold[1]["guest_ms"] >= HOLD_MS:
            self.hold.pop(0)
        if not stable_window(self.hold, target, mode):
            return
        flows = [row["firmware"]["flow_lph"] for row in self.hold]
        pwms = [row["hydraulics"]["pump_ipwm"][0] for row in self.hold]
        self.result["phases"][name].update(
            end_ms=sample["guest_ms"], stable_start_ms=self.hold[0]["guest_ms"],
            mean_flow_lph=mean(flows), min_flow_lph=min(flows), max_flow_lph=max(flows),
            median_ipwm=median(pwms), samples=len(flows), hold=list(self.hold))
        phase = self.result["phases"][name]
        self.emit("phase_passed", mean_flow_lph=round(phase["mean_flow_lph"], 1),
                  min_flow_lph=round(phase["min_flow_lph"], 1), max_flow_lph=round(phase["max_flow_lph"], 1),
                  median_ipwm=phase["median_ipwm"], elapsed_s=round((phase["end_ms"] - phase["start_ms"]) / 1000, 1))
        if self.index + 1 == len(PHASES):
            self.result["stage"] = "complete"
        else:
            self.enter(self.index + 1)

    def finalize(self, report):
        phases = self.result["phases"]
        checks = {}
        for name, target, mode in PHASES:
            checks[name] = bool(stable_window(phases.get(name, {}).get("hold", []), target, mode))
        if all(checks[name] for name, _, _ in PHASES[:3]):
            pwm = [phases[name]["median_ipwm"] for name, _, _ in PHASES[:3]]
            checks["inverse_pwm_response"] = pwm[0] > pwm[1] > pwm[2]
        else:
            checks["inverse_pwm_response"] = False
        for name in ("setpoint_600", "takeover_800"):
            phase = phases.get(name, {})
            start = phase.get("mode_request_ms" if name == "takeover_800" else "start_ms")
            ok, writes = (False, {}) if start is None else takeover_commands(
                report.get("writes", []), start, min(start + 90000, phase.get("end_ms", start + 90000)))
            checks[name + "_initial_pwm"] = bool(ok)
            phase["initial_pwm_writes"] = writes
        fixture = report.get("hydraulic_fixture", {})
        checks["calibrated_fixture"] = (fixture.get("profile") == "duo-v1.5-reference"
                                        and fixture.get("factor") == 1.0
                                        and fixture.get("odu_profiles") == ["V1.5", "V1.5"])
        self.result["checks"] = checks
