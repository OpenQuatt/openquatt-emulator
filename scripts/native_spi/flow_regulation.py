"""Measure the stock Duo firmware's PI controller against the calibrated plant."""
from math import isfinite
from statistics import median, mean

from .dynamics import Dynamics, near, value
from .lowflow import command_value

SAMPLE_MS = 12000
MAX_GAP_MS = 25000
HOLD_MS = 60000
TOLERANCE = 25.0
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


def stable_sample(sample, target, mode):
    fw = sample["firmware"]
    h = sample["hydraulics"]
    pwm = h["pump_ipwm"]
    return (
        h["hydraulic_profile"] == "duo-v1.5-reference"
        and near(h["hydraulic_factor"], 1.0)
        and not h["blocked"] and h["pump_running"] == [True, True]
        and len(pwm) == 2 and pwm[0] == pwm[1] and type(pwm[0]) is int and 50 <= pwm[0] <= 850
        and (mode != "Manual PWM" or pwm == [500, 500])
        and fw["heat"] is True and fw["ott_valid"] is True and fw["lowflow_fault"] is False
        and sample["control_mode"] == mode
        and (mode != "Flow Setpoint" or near(sample["setpoint"], target))
        and any(type(f) in (int, float) and f > 3 for f in fw["frequency_hz"])
        and near(h["target_flow_lph"], target, 35)
        and near(h["flow_lph"], target, TOLERANCE)
        and all(near(v, target, TOLERANCE) and near(v, h["flow_lph"], 30)
                for v in [fw["flow_lph"], *fw["odu_flow_lph"]])
        and 0 <= sample["guest_ms"] - sample["observed_from_ms"] <= MAX_GAP_MS
    )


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
        self.result.update(version=1, phases={}, measurements=[],
                           acceptance={"flow_tolerance_lph": TOLERANCE, "stable_ms": HOLD_MS,
                                       "max_sample_gap_ms": MAX_GAP_MS, "stable_spread_lph": 30})

    def enter(self, index):
        self.index = index
        name, target, mode = PHASES[index]
        self.hold = []
        self.result["stage"] = name
        self.result["phases"][name] = {"start_ms": self.fleet.now_ms, "target_lph": target, "mode": mode}
        if index:
            self.settings_pending = [("select", "Flow Control Mode", mode)]
            if mode == "Flow Setpoint":
                self.settings_pending.append(("number", "Flow Setpoint", target))

    def observe(self, get):
        stage = self.result["stage"]
        if stage == "complete":
            return
        if stage == "configure":
            if self.configure(get):
                self.result["gains"] = {name: value(get, "number", name) for name in ("Flow PI Kp", "Flow PI Ki")}
                self.result["stage"] = "standby"
            return
        if self.settings_pending and not self.configure(get):
            return
        if self.last_sample_ms is not None and self.fleet.now_ms - self.last_sample_ms < SAMPLE_MS:
            return
        sample = self.sample(get)
        sample["control_mode"] = value(get, "select", "Flow Control Mode")
        sample["setpoint"] = read_flow_setpoint(get)
        with self.fleet.lock:
            sample["hydraulics"] = self.fleet.hydraulics()
            sample["guest_ms"] = self.fleet.now_ms
        self.last_sample_ms = sample["guest_ms"]
        self.result["current"] = sample
        self.result["measurements"].append({"stage": stage, **sample})
        fw = sample["firmware"]
        if stage == "standby":
            if (fw["ott_valid"] is True and fw["heat"] is False and fw["otb_link"] is True
                    and self.no_flow(sample) and all(near(f, 0) for f in fw["frequency_hz"])):
                self.result["checkpoints"]["standby"] = sample
                self.enter(0)
                self.set_heat(True)
            return
        name, target, mode = PHASES[self.index]
        if not stable_sample(sample, target, mode):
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
        if self.index + 1 == len(PHASES):
            self.result["stage"] = "complete"
        else:
            self.enter(self.index + 1)

    def finalize(self, report):
        phases = self.result["phases"]
        checks = {}
        for name, target, mode in PHASES:
            checks[name] = bool(stable_window(phases.get(name, {}).get("hold", []), target, mode))
        if all(checks.values()):
            pwm = [phases[name]["median_ipwm"] for name, _, _ in PHASES[:3]]
            checks["inverse_pwm_response"] = pwm[0] > pwm[1] > pwm[2]
        else:
            checks["inverse_pwm_response"] = False
        for name in ("setpoint_600", "takeover_800"):
            phase = phases.get(name, {})
            start = phase.get("start_ms")
            ok, writes = (False, {}) if start is None else takeover_commands(
                report.get("writes", []), start, min(start + 90000, phase.get("end_ms", start + 90000)))
            checks[name + "_initial_pwm"] = bool(ok)
            phase["initial_pwm_writes"] = writes
        fixture = report.get("hydraulic_fixture", {})
        checks["calibrated_fixture"] = (fixture.get("profile") == "duo-v1.5-reference"
                                        and fixture.get("factor") == 1.0
                                        and fixture.get("odu_profiles") == ["V1.5", "V1.5"])
        self.result["checks"] = checks
