#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>

namespace esphome::quatt_odu_simulator::hydraulics {

// Duo v1.5 reference installation: fitted against 562 selected-flow samples,
// both pumps equal iPWM 198..543. Outside that range, and for unequal or
// single-pump operation, this is a synthetic approximation, not pump data.
struct PumpCommand {
  bool enabled;
  uint16_t ipwm;
};

inline float reference_flow(PumpCommand pump) {
  if (!pump.enabled || pump.ipwm >= 1000U) return 0.0f;
  return std::clamp(1380.0f - 1.45f * pump.ipwm, 0.0f, 1400.0f);
}

inline float target_flow(PumpCommand first, PumpCommand second, float factor, bool blocked,
                         float external_flow = 0.0f) {
  if (blocked || !std::isfinite(factor) || factor < 0.0f || factor > 1.5f) return 0.0f;
  const float a = reference_flow(first), b = reference_flow(second);
  return std::max(external_flow, factor * std::sqrt((a * a + b * b) * 0.5f));
}

struct Sample {
  float flow_lph{0.0f};
  float start_elapsed_s{0.0f};
};

// Exact first-order response for a constant target over dt; the assumed
// one-second startup delay and five-second time constant are not measured.
inline Sample advance(Sample state, float target, float dt_s) {
  if (!std::isfinite(dt_s) || dt_s <= 0.0f) return state;
  if (!std::isfinite(target) || target < 0.0f) target = 0.0f;
  float response_s = dt_s;
  if (target > 0.0f) {
    response_s = std::max(0.0f, dt_s - std::max(0.0f, 1.0f - state.start_elapsed_s));
    state.start_elapsed_s = std::min(1.0f, state.start_elapsed_s + dt_s);
  } else {
    state.start_elapsed_s = 0.0f;
  }
  state.flow_lph += (target - state.flow_lph) * -std::expm1(-response_s / 5.0f);
  if (target == 0.0f && state.flow_lph < 0.05f) state.flow_lph = 0.0f;
  return state;
}

// Feed actual circuit flow into the existing portable ODU model before its
// thermal update. Temporarily make the legacy local filter a pass-through:
// the circuit, not each ODU, owns hydraulic dynamics. Restore fixture flags
// and settings so switching back to legacy mode does not change its behavior.
template<typename Model>
inline void update_model(Model& model, float dt_s, Sample sample) {
  auto& state = model.mutable_state();
  auto& settings = model.mutable_settings();
  const float offset = settings.flow_offset_lph, gain = settings.flow_gain_lph_per_ipwm;
  const float maximum = settings.flow_max_lph;
  const bool external = state.force_flow_without_relay, blocked = state.force_no_flow;
  state.force_flow_without_relay = true;
  state.force_no_flow = false;
  settings.flow_offset_lph = sample.flow_lph;
  settings.flow_gain_lph_per_ipwm = 0.0f;
  settings.flow_max_lph = std::max(maximum, sample.flow_lph);
  state.flow_lph = sample.flow_lph;
  state.pump_timer_s = std::max(settings.flow_start_delay_s, sample.start_elapsed_s);
  state.flow_switch = state.force_flow_switch_on || (!state.force_flow_switch_off && sample.flow_lph >= 250.0f);
  model.update(dt_s);
  state.pump_timer_s = sample.start_elapsed_s;
  state.force_flow_without_relay = external;
  state.force_no_flow = blocked;
  settings.flow_offset_lph = offset;
  settings.flow_gain_lph_per_ipwm = gain;
  settings.flow_max_lph = maximum;
}

}  // namespace esphome::quatt_odu_simulator::hydraulics
