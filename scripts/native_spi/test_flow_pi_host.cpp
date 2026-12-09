// Fast host-level regression using the selected production PI implementation.
// No ESPHome runtime, Modbus polling or real-time waits: those belong to HIL.
#include "oq_flow_control_logic.h"
#include "native/quatt_hydraulic_model.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <stdexcept>

namespace h = esphome::quatt_odu_simulator::hydraulics;
namespace pi = oq_flow_control;

struct Loop {
  pi::State state{};
  h::Sample plant{};
  int pwm = pi::compute_start_pwm(false, 0, 0, false, 0);

  void step_plant() {
    const auto command = h::PumpCommand{true, static_cast<uint16_t>(pwm)};
    plant = h::advance(plant, h::target_flow(command, command, 1.0f, false), 10.0f);
  }

  int settle(float target) {
    unsigned stable = 0;
    float low = 0.0f, high = 0.0f;
    for (unsigned tick = 0; tick < 54; ++tick) {
      const auto output = pi::update_pi(state, {plant.flow_lph, target, pwm, 0.03f, 0.0008f, 10.0f});
      if (output.failsafe) throw std::runtime_error("PI unexpectedly entered failsafe");
      pwm = output.pwm;
      step_plant();
      if (std::fabs(plant.flow_lph - target) <= 25.0f) {
        if (!stable) low = high = plant.flow_lph;
        low = std::min(low, plant.flow_lph);
        high = std::max(high, plant.flow_lph);
        if (high - low > 30.0f) {
          stable = 0;
          continue;
        }
        if (++stable >= 7) {
          std::printf("Host PI %.0f L/h: %.1f L/h, iPWM %d, %u simulated seconds\n",
                      target, plant.flow_lph, pwm, (tick + 1) * 10);
          return pwm;
        }
      } else {
        stable = 0;
      }
    }
    throw std::runtime_error("PI did not meet the 60 s stability window within 540 simulated seconds");
  }
};

int main() {
  Loop loop;
  if (loop.pwm <= 50 || loop.pwm > 850) throw std::runtime_error("unexpected full-speed startup");
  loop.state.startup_hold = 2;
  const int p600 = loop.settle(600.0f);
  const int p800 = loop.settle(800.0f);
  const int p1000 = loop.settle(1000.0f);
  if (!(p600 > p800 && p800 > p1000)) throw std::runtime_error("inverse PWM response");
  loop.pwm = 500;
  for (int tick = 0; tick < 10; ++tick) loop.step_plant();
  if (std::fabs(loop.plant.flow_lph - 655.0f) > 1.0f) throw std::runtime_error("manual plant flow");
  loop.state = {};
  loop.state.startup_hold = 2;
  loop.pwm = pi::compute_start_pwm(false, 0, p1000, false, 0);
  if (loop.pwm <= 50 || loop.pwm > 850) throw std::runtime_error("unexpected full-speed takeover");
  loop.settle(800.0f);
}
