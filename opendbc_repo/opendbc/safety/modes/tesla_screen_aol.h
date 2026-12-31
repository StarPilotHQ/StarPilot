#pragma once

static bool tesla_screen_enabled = false;
static bool tesla_screen_tap_enabled = false;
static bool tesla_screen_brake_disengage = false;
static bool tesla_screen_longitudinal = false;
static bool tesla_screen_initialized = false;
static bool tesla_screen_pressed = false;
static bool tesla_screen_main = false;
static bool tesla_screen_braked_main = false;
static uint32_t tesla_screen_brake_release_ts = 0U;
static bool tesla_screen_cruise = false;
static bool tesla_screen_drive = false;
static bool tesla_screen_occupant_ready = false;
static bool tesla_screen_belt_latched = false;
static bool tesla_screen_eps_ready = false;
static bool tesla_screen_session = false;
static bool tesla_screen_autopark = false;
static bool tesla_screen_acc_fault = false;
static int tesla_screen_override = 0;

static void tesla_screen_clear(void) {
  tesla_screen_override = -1;
  tesla_screen_braked_main = false;
  tesla_screen_brake_release_ts = 0U;
  tesla_screen_initialized = false;
  tesla_screen_pressed = false;
}

static void tesla_screen_reset(void) {
  tesla_screen_clear();
  tesla_screen_override = 0;
  tesla_screen_main = false;
  tesla_screen_cruise = false;
  tesla_screen_drive = false;
  tesla_screen_occupant_ready = false;
  tesla_screen_belt_latched = false;
  tesla_screen_eps_ready = false;
  tesla_screen_session = false;
  tesla_screen_autopark = false;
  tesla_screen_acc_fault = false;
}

static uint8_t tesla_screen_request(void) {
  uint8_t request = 0U;
  const bool expired = safety_get_ts_elapsed(microsecond_timer_get(), safety.aol_host_request_ts) > AOL_HOST_REQUEST_TIMEOUT_US;
  if (!aol_rx_healthy() || safety.relay_malfunction || expired) {
    tesla_screen_clear();
  } else if (tesla_screen_session && !safety.heartbeat_engaged) {
    tesla_screen_clear();
    // Clear the ended arm once. Subsequent healthy idle samples must establish
    // a new neutral/press edge; an OFF heartbeat cannot erase it every cycle.
    tesla_screen_session = false;
  } else if (safety.heartbeat_engaged) {
    tesla_screen_session = true;
    request = safety.aol_host_axis_mask;
  } else {
  }
  return request;
}

static bool tesla_screen_physical_ready(void) {
  return tesla_screen_drive && tesla_screen_occupant_ready && tesla_screen_eps_ready &&
    !safety.steering_disengage && !tesla_screen_autopark && !tesla_screen_acc_fault;
}

static uint8_t tesla_screen_permission(void) {
  const uint8_t request = tesla_screen_request();
  uint8_t permission = 0U;
  if (tesla_screen_physical_ready()) {
    const bool lateral = (tesla_screen_override == 1) || ((tesla_screen_override == 0) && (tesla_screen_main || (tesla_screen_braked_main && safety.brake_pressed)));
    if (lateral && !(tesla_screen_brake_disengage && safety.brake_pressed)) {
      permission = request & 1U;
    }
    if (tesla_screen_longitudinal && tesla_screen_belt_latched && safety.controls_allowed) {
      permission |= request & 2U;
    }
  }
  return permission;
}

static void tesla_screen_optional_rx(const CANPacket_t *msg) {
  if (tesla_screen_tap_enabled && msg_matches(msg, 0x3DFU, 1U, 8U)) {
    const bool pressed = msg->data[3] == 3U;
    if (tesla_screen_initialized && pressed && !tesla_screen_pressed && aol_rx_healthy() &&
        tesla_screen_physical_ready() && !(tesla_screen_brake_disengage && safety.brake_pressed)) {
      const bool lateral = (tesla_screen_override == 1) || ((tesla_screen_override == 0) && (tesla_screen_main || (tesla_screen_braked_main && safety.brake_pressed)));
      tesla_screen_override = lateral ? -1 : 1;
    }
    tesla_screen_initialized = true;
    tesla_screen_pressed = pressed;
  }
}

static void tesla_screen_rx(const CANPacket_t *msg, bool autopark) {
  if (tesla_screen_enabled) {
    tesla_screen_autopark = autopark;
    if (msg_matches(msg, 0x118U, 0U, 8U)) {
      const unsigned int gear = (msg->data[2] >> 5U) & 7U;
      tesla_screen_drive = gear == 4U;
      // Known Reverse/Neutral inhibit output without creating a new arm.
      if (!tesla_screen_drive && (gear != 2U) && (gear != 3U)) { tesla_screen_clear(); }
    }
    if (msg_matches(msg, 0x311U, 0U, 7U)) {
      tesla_screen_belt_latched = GET_BIT(msg, 13U);
      tesla_screen_occupant_ready = !GET_BIT(msg, 28U);
      if (!tesla_screen_occupant_ready) { tesla_screen_clear(); }
    }
    if (msg_matches(msg, 0x370U, 0U, 8U)) {
      const unsigned int status = msg->data[6] >> 5U;
      tesla_screen_eps_ready = (status == 1U) || (status == 2U);
      // Isolated EAC_INHIBITED withdraws steering until a fresh ready sample.
      // Permanent faults and a physical steering disengage still clear intent.
      if ((status > 2U) || safety.steering_disengage) { tesla_screen_clear(); }
    }
    if (msg_matches(msg, 0x145U, 0U, 8U) && tesla_screen_braked_main && safety.brake_pressed_prev && !safety.brake_pressed) {
      tesla_screen_brake_release_ts = microsecond_timer_get();
    }
    if (msg_matches(msg, 0x286U, 0U, 8U)) {
      const unsigned int state = (msg->data[1] >> 4U) & 7U;
      tesla_screen_acc_fault = state == 5U;
      const bool cruise = ((state == 2U) || (state == 3U) || (state == 4U) || (state == 6U) || (state == 7U)) && !tesla_screen_autopark;
      const bool main_available = ((state == 1U) || cruise) && !tesla_screen_autopark;
      if (cruise && !tesla_screen_cruise) {
        tesla_screen_override = 0;
      }
      // Hold the existing brake-related selection briefly after release. OFF without brake grants no steering.
      const bool had_main = tesla_screen_main || tesla_screen_braked_main;
      const bool expired_release = !safety.brake_pressed &&
        (safety_get_ts_elapsed(microsecond_timer_get(), tesla_screen_brake_release_ts) > 500000U);
      const bool lost_brake = tesla_screen_braked_main && (expired_release || ((tesla_screen_request() & 1U) == 0U));
      const bool brake_continuity = safety.brake_pressed || (tesla_screen_braked_main && !lost_brake);
      tesla_screen_braked_main = (state == 0U) && brake_continuity && !tesla_screen_brake_disengage &&
        (tesla_screen_override == 0) && had_main && (tesla_screen_braked_main || tesla_screen_physical_ready()) &&
        ((tesla_screen_request() & 1U) != 0U);
      // Stock availability cannot revoke an explicit screen selection.
      if (had_main && ((!main_available && !tesla_screen_braked_main) || (lost_brake && !cruise)) &&
          (tesla_screen_override != 1)) {
        tesla_screen_override = -1;
      }
      if (tesla_screen_acc_fault) { tesla_screen_clear(); }
      tesla_screen_main = main_available;
      tesla_screen_cruise = cruise;
    }
    if ((msg_matches(msg, 0x286U, 0U, 8U) && tesla_screen_autopark) || (tesla_screen_brake_disengage && safety.brake_pressed)) {
      tesla_screen_clear();
    }
  }
}

static bool tesla_screen_param_valid(uint16_t param) {
  const uint16_t screen_param = (uint16_t)(param & ~256U);
  bool valid = (screen_param == 512U) || (screen_param == 1536U) ||
               (screen_param == 2048U) || (screen_param == 3072U);
#ifdef ALLOW_DEBUG
  valid = valid || (screen_param == 513U) || (screen_param == 1537U) ||
          (screen_param == 2049U) || (screen_param == 3073U);
#endif
  return valid;
}

static void tesla_screen_configure(uint16_t param) {
  const uint16_t screen_param = (uint16_t)(param & ~256U);
  tesla_screen_reset();
  tesla_screen_enabled = tesla_screen_param_valid(screen_param);
  tesla_screen_enabled = tesla_screen_enabled && ((unsigned int)safety.alternative_experience == 32U);
  tesla_screen_tap_enabled = tesla_screen_enabled && GET_FLAG(screen_param, 512U);
  tesla_screen_brake_disengage = tesla_screen_enabled && GET_FLAG(screen_param, 1024U);
  tesla_screen_longitudinal = tesla_screen_enabled && GET_FLAG(screen_param, 1U);
  if (tesla_screen_enabled) {
    static const AolSafetyPolicy policy = {
      .reset = tesla_screen_reset,
      .request_mask = tesla_screen_request,
      .permission_mask = tesla_screen_permission,
      .rx_invalid = tesla_screen_clear,
    };
    aol_policy = &policy;
  }
}
