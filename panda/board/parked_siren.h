#pragma once

// Heartbeat index is advisory only. Never change the engagement bit or permissions.
static volatile bool idle_shutdown = false;
static volatile bool idle_lateral = false;
static volatile bool braked_steering = false;
static volatile bool powered_handoff = false;
static volatile bool axes_withdrawn = false;
static volatile uint8_t idle_ticks = 0U;
static volatile bool parked_heartbeat = false;
static volatile uint8_t park_ticks = 0U;

// pandad can request NO_OUTPUT before the next timer IRQ. Snapshot the
// already qualified idle state before the mode switch resets CAN state.
static bool idle_at_power_loss(uint32_t ticks) {
  return (idle_ticks == 3U) && (ticks <= 2U) && idle_lateral && !safety.vehicle_moving &&
         safety.brake_pressed && !safety.gas_pressed && !safety.controls_allowed && (safety.aol_host_axis_mask <= 1U) && !safety.relay_malfunction;
}

// A live steering request needs positive evidence of shutdown. The
// NO_OUTPUT command must arrive with ignition off and supply still healthy.
static bool braked_shutdown_ready(uint32_t ticks) {
  return braked_steering && (idle_ticks == 3U) && (ticks <= 1U) &&
         !safety.vehicle_moving && safety.brake_pressed && !safety.gas_pressed && !safety.controls_allowed &&
         (safety.aol_host_axis_mask == 1U) && !safety.relay_malfunction && !safety.safety_rx_checks_invalid && aol_rx_healthy();
}

// The host supplies decoded Park. Independently require healthy native RX,
// a stationary braked vehicle and no authority for a full second at 8 Hz.
static bool confirmed_park_shutdown(void) {
  static uint32_t previous_invalid = 0U;
  bool healthy = parked_heartbeat && (previous_invalid == safety_rx_invalid) &&
                 !safety.vehicle_moving && safety.brake_pressed && !safety.gas_pressed && !safety.controls_allowed &&
                 (safety.aol_host_axis_mask == 0U) && !safety.relay_malfunction && !safety.safety_rx_checks_invalid && aol_rx_healthy();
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
