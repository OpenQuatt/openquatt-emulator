#include "native/odu_bridge.h"
#include "native/quatt_hydraulic_model.h"
#include <cassert>
#include <cmath>

namespace h = esphome::quatt_odu_simulator::hydraulics;

static bool near(float actual, float expected, float tolerance = 0.02f) {
  return std::fabs(actual - expected) <= tolerance;
}

static void curve_and_response() {
  const h::PumpCommand off{false, 300}, stop{true, 1000}, p300{true, 300}, p400{true, 400};
  assert(near(h::target_flow(p300, p300, 1, false), 945));
  assert(near(h::target_flow(p400, p400, 1, false), 800));
  assert(near(h::target_flow({true, 198}, {true, 198}, 1, false), 1092.9f));
  assert(near(h::target_flow({true, 543}, {true, 543}, 1, false), 592.65f));
  assert(near(h::target_flow(p300, off, 1, false), 945 / std::sqrt(2.0f)));
  assert(near(h::target_flow(p300, p400, 1, false), std::sqrt((945.f * 945.f + 800.f * 800.f) / 2)));
  assert(near(h::target_flow(p300, p300, 0.5f, false), 472.5f));
  assert(h::target_flow(p300, p300, 1, true) == 0);
  assert(h::target_flow(stop, off, 1, false) == 0);
  h::Sample small{}, large{};
  for (int i = 0; i < 10; ++i) small = h::advance(small, 800, 0.1f);
  assert(near(small.flow_lph, 0));
  for (int i = 0; i < 50; ++i) small = h::advance(small, 800, 0.1f);
  large = h::advance(large, 800, 6);
  assert(near(small.flow_lph, large.flow_lph));
  assert(near(large.flow_lph, 800 * (1 - std::exp(-1.0f))));
  auto decay = h::advance(large, 0, 5);
  assert(near(decay.flow_lph, large.flow_lph * std::exp(-1.0f)));
  assert(decay.start_elapsed_s == 0);
  assert(h::advance(decay, 0, 100).flow_lph == 0);
}

static uint16_t read(void* handle, uint16_t reg) {
  uint16_t raw = 0;
  assert(oq_odu_read(handle, reg, &raw));
  return raw;
}

static void native_series() {
  void* first = oq_odu_create(2, 0);
  void* second = oq_odu_create(2, 0);
  assert(first && second);
  for (auto handle : {first, second}) {
    assert(oq_odu_set_environment(handle, 8, 28, 800, 0, 0, 0));
    assert(oq_odu_write(handle, 2010, 4096, 0));
    assert(oq_odu_write(handle, 2015, 300, 0));
  }
  assert(near(oq_odu_hydraulic_target(first, second, 1, 0), 945));
  uint32_t now = 0;
  auto advance = [&](uint32_t duration, int blocked) {
    for (uint32_t end = now + duration; now < end;) {
      now += 100;
      assert(oq_odu_advance_hydraulics(first, second, now, 1, blocked));
      assert(read(first, 2138) == read(second, 2138));
    }
  };
  advance(1000, 0);
  assert(read(first, 2138) == 0);
  advance(34000, 0);
  assert(near(read(first, 2138) * 0.618f, 945, 2));
  assert(read(first, 2115) & 0x2000U);
  assert(oq_odu_write(second, 2015, 1000, now));
  assert(near(oq_odu_hydraulic_target(first, second, 1, 0), 945 / std::sqrt(2.0f)));
  advance(35000, 0);
  assert(near(read(first, 2138) * 0.618f, 945 / std::sqrt(2.0f), 2));
  advance(50000, 1);
  assert(read(first, 2138) == 0);
  assert(!(read(first, 2115) & 0x2000U));
  advance(35000, 0);
  assert(near(read(first, 2138) * 0.618f, 945 / std::sqrt(2.0f), 2));
  assert(oq_odu_write(first, 2010, 0, now));
  advance(50000, 0);
  assert(read(first, 2138) == 0);
  oq_odu_destroy(first);
  oq_odu_destroy(second);
}

int main() {
  curve_and_response();
  native_series();
}
