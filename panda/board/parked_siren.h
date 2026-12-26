#ifndef BOARD_PARKED_SIREN_H
#define BOARD_PARKED_SIREN_H

// H7 warning history only. The Kona EV stock-ACC CCNC profile checks
// accelerator/gear, TCS and wheel speeds on bus 0 before this observer.
// Three positive bits and a sticky veto, shared by CAN RX and the 8 Hz tick.
#define PARK_GEAR 1U
#define PARK_BRAKE 2U
#define PARK_STILL 4U
#define PARK_VETO 8U
static volatile uint8_t park_samples = 0U;
static uint8_t park_ticks = 0U;

static bool parked_siren_profile(void) {
  return (current_safety_mode == SAFETY_HYUNDAI_CANFD) && (current_safety_param == 0x0C09U);
}

static void observe_park_rx(const CANPacket_t *msg, bool valid) {
  if (parked_siren_profile()) {
    if (!valid) {
      park_samples |= PARK_VETO;
    } else if (msg_matches(msg, 0x35U, 0U, 32U)) {
      park_samples |= (((msg->data[24] & 7U) == 0U) && !gas_pressed) ? PARK_GEAR : PARK_VETO;
    } else if (msg_matches(msg, 0x175U, 0U, 24U)) {
      park_samples |= brake_pressed ? PARK_BRAKE : PARK_VETO;
    } else if (msg_matches(msg, 0xA0U, 0U, 24U)) {
      const uint32_t wheels = GET_BYTES_LE(msg, 8, 4) | GET_BYTES_LE(msg, 12, 4);
      park_samples |= ((wheels & 0x3FFF3FFFU) == 0U) ? PARK_STILL : PARK_VETO;
    } else {
    }
  }
}

// Require all three sources in every interval. A contradictory sample
// invalidates the entire interval, even if the next frame looks parked.
static bool confirmed_park_shutdown(bool healthy_host) {
#ifdef PAIRED_SAFETY
  healthy_host = healthy_host && !redundancy_fault;
#endif
  if ((park_samples == (PARK_GEAR | PARK_BRAKE | PARK_STILL)) && healthy_host &&
      !vehicle_moving && brake_pressed && !gas_pressed && !controls_allowed &&
      (aol_policy != NULL) && (aol_host_axis_mask == 0U) &&
      !relay_malfunction && !safety_rx_checks_invalid && aol_rx_healthy()) {
    if (park_ticks < 9U) {
      park_ticks++;
    }
  } else {
    park_ticks = 0U;
  }
  park_samples = 0U;
  return park_ticks == 9U;  // At least one full second at 8 Hz.
}

#endif  // BOARD_PARKED_SIREN_H
