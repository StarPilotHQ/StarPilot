#pragma once

static volatile bool parked_heartbeat = false;
static volatile uint8_t park_ticks = 0U;

// The host supplies decoded Park. Independently require healthy native RX,
// a stationary braked vehicle and no authority for a full second at 8 Hz.
static bool confirmed_park_shutdown(void) {
  static uint32_t previous_invalid = 0U;
  bool healthy = parked_heartbeat && (previous_invalid == safety_rx_invalid) &&
                 !vehicle_moving && brake_pressed && !gas_pressed && !controls_allowed &&
                 (aol_host_axis_mask == 0U) && !relay_malfunction && !safety_rx_checks_invalid && aol_rx_healthy();
  previous_invalid = safety_rx_invalid;
#ifdef PAIRED_SAFETY
  healthy = healthy && !redundancy_fault;
#endif
  if (!healthy) {
    park_ticks = 0U;
  } else if (park_ticks < 9U) {
    park_ticks++;
  } else {
  }
  return park_ticks == 9U;
}
