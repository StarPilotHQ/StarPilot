#ifndef SAFETY_MODES_CHRYSLER_H
#define SAFETY_MODES_CHRYSLER_H


#include "opendbc/safety/declarations.h"
#include "opendbc/safety/modes/chrysler_common.h"
#include "opendbc/safety/modes/chrysler_platform.h"
#include "opendbc/safety/modes/chrysler_aol.h"

static bool chrysler_jeep_hold;
static bool chrysler_long_control;
static bool chrysler_pacifica_eco;
static bool chrysler_hold_armed;
static bool chrysler_hold_cancelled;
static uint8_t chrysler_hold_stock[8];
static bool chrysler_hold_drive;
static bool chrysler_hold_gear_seen;
static bool chrysler_hold_gear_initialized;
static uint8_t chrysler_hold_gear_counter;
static uint32_t chrysler_hold_gear_timestamp;
static uint32_t chrysler_hold_stock_timestamp;

// OEM forward collision warning latch (0x346 byte0 bit5), alpha long only.
static bool chrysler_oem_fcw;

// JEEP_GRAND_CHEROKEE_2019-only long envelopes, measured from stock WK2 ACC (see values.py).
// Param LONG_CONTROL=32 is set only for that fingerprint in interface.py — bit 16 is Pacifica Eco; do not reuse for
// other Chrysler models. Raw ACC_DECEL: phys = raw * 0.004885 - 16. Raw torque: phys = raw * 0.25 - 500.
// The remaining envelope constants live in chrysler_tx_hook, their only user.
static const unsigned int CHRYSLER_LONG_DECEL_MIN = 2558U;        // -3.50 m/s^2 (floor)
static uint32_t chrysler_long_hold_tx_time;
// One StarPilot DAS_3 per stock radar frame, inside the 3-16 ms gap after the stock frame.
static bool chrysler_long_tx_done;
static bool chrysler_hold_tx_done;
static bool chrysler_hold_stock_seen;
static const uint32_t CHRYSLER_LONG_GAP_MIN_US = 3000U;
// Reject a late frame before it meets the next 20 ms radar slot. The Dec 25-26 alpha-long
// echoes landed at 17-20 ms and bus 0 went error-passive; successful brake-hold echoes landed near 10 ms.
static const uint32_t CHRYSLER_LONG_GAP_MAX_US = 16000U;
// WK2 alpha long: the camera's LKAS_COMMAND/DAS_6 reach the EPS and cluster whenever openpilot
// is not sending its own (startup, CAN errors, a stalled host), so the factory lane keeping
// takes over instead of the EPS faulting on a missing steering command.
static bool chrysler_camera_handoff;
static bool chrysler_lkas_tx_seen;
static uint32_t chrysler_lkas_tx_time;

// StarPilot owns DAS_3 on a healthy bus. Stock takes DAS_3 back only for OEM collision handling,
// an ACC fault, or a degraded bus 0 (P1 latch). TX is one 0x1F4 per stock frame, in the inter-frame gap.
static const bool chrysler_das3_yield_always = false;

// Stock owns DAS_3 whenever OEM collision handling or a fault asks for it, and whenever bus 0 has degraded.
static bool chrysler_long_stock_owns(void) {
  const unsigned int stock_decel_req = (chrysler_hold_stock[4] >> 4) & 0x7U;
  const unsigned int stock_raw_decel = ((chrysler_hold_stock[2] & 0xFU) << 8) | chrysler_hold_stock[3];
  return chrysler_das3_yield_always || can_bus0_degraded || chrysler_oem_fcw || ((chrysler_hold_stock[6] & 1U) != 0U) ||
         ((chrysler_hold_stock[5] & 0xC0U) != 0U) || (stock_decel_req > 1U) ||
         ((stock_decel_req == 1U) && (stock_raw_decel < CHRYSLER_LONG_DECEL_MIN));
}

static bool chrysler_hold_ready(void) {
  const uint32_t now = microsecond_timer_get();
  bool healthy = !safety_rx_checks_invalid;
  for (int i = 0; i < current_safety_config.rx_checks_len; i++) {
    const RxStatus *status = &rx_status[i];
    healthy &= status->msg_seen && status->valid_checksum && status->valid_quality_flag &&
               (status->wrong_counters < MAX_WRONG_COUNTERS) && !status->lagging &&
               (safety_get_ts_elapsed(now, status->last_timestamp) <= 1000000U);
  }
  return chrysler_jeep_hold && healthy && chrysler_hold_gear_seen && chrysler_hold_drive &&
         safety_get_ts_elapsed(now, chrysler_hold_gear_timestamp) <= 100000U &&
         safety_get_ts_elapsed(now, chrysler_hold_stock_timestamp) <= 100000U && acc_main_on && !vehicle_moving && !gas_pressed && !brake_pressed &&
         ((chrysler_hold_stock[5] & 0xC0U) == 0U);
}

static uint8_t chrysler_get_counter(const CANPacket_t *msg) {
  return (uint8_t)(msg->data[6] >> 4);
}

static void chrysler_rx_hook(const CANPacket_t *msg) {
  chrysler_aol_rx(msg);
  // Measured EPS torque
  if (msg_matches(msg, CHRYSLER_ADDR(EPS_2), 0U)) {
    int torque_meas_new = ((msg->data[4] & 0x7U) << 8) + msg->data[5] - 1024U;
    update_sample(&torque_meas, torque_meas_new);
  }

  // enter controls on rising edge of ACC, exit controls on ACC off
  // WK2 DAS_3 comes from the radar on bus 0, including with alpha long; the camera never sends it.
  const unsigned int das_3_bus = (chrysler_platform == CHRYSLER_PACIFICA) ? 0U : 2U;
  if (msg_matches(msg, CHRYSLER_ADDR(DAS_3), das_3_bus)) {
    bool cruise_engaged = GET_BIT(msg, 21U);
    // OP long uses stalk buttons for engage; stock ACC_ACTIVE is not the owner.
    if (!chrysler_long_control) {
      pcm_cruise_check(cruise_engaged);
    }
    if (chrysler_jeep_hold || chrysler_long_control) {
      chrysler_hold_stock_timestamp = microsecond_timer_get();
      const unsigned int stock_counter = msg->data[6] >> 4;
      const unsigned int previous_counter = chrysler_hold_stock[6] >> 4;
      if ((chrysler_long_control || chrysler_jeep_hold) && (!chrysler_hold_stock_seen || (stock_counter != previous_counter))) {
        chrysler_long_tx_done = false;
        chrysler_hold_tx_done = false;
      }
      chrysler_hold_stock_seen = true;
      const bool previous_active = (chrysler_hold_stock[2] & 0x20U) != 0U;
      if (cruise_engaged && !previous_active) { chrysler_hold_cancelled = false; }
      acc_main_on = GET_BIT(msg, 20U);
      // openpilot disengages on cruiseState.available falling (wrongCarMode).
      if (chrysler_long_control && !acc_main_on) { controls_allowed = false; }
      for (int i = 0; i < 8; i++) { chrysler_hold_stock[i] = msg->data[i]; }
      const unsigned int raw_decel = ((msg->data[2] & 0xFU) << 8) | msg->data[3];
      if (chrysler_jeep_hold && chrysler_hold_ready() && !chrysler_hold_cancelled && cruise_engaged && (raw_decel < 3173U)) {
        chrysler_hold_armed = true;
      }
    }
  }

  // TODO: use the same message for both
  // update vehicle moving
  if ((chrysler_platform != CHRYSLER_PACIFICA) && msg_matches(msg, CHRYSLER_ADDR(ESP_8), 0U)) {
    vehicle_moving = ((msg->data[4] << 8) + msg->data[5]) != 0U;
  }
  if ((chrysler_platform == CHRYSLER_PACIFICA) && msg_matches(msg, 514U, 0U)) {
    int speed_l = (msg->data[0] << 4) + (msg->data[1] >> 4);
    int speed_r = (msg->data[2] << 4) + (msg->data[3] >> 4);
    vehicle_moving = (speed_l | speed_r) != 0;
  }

  // exit controls on rising edge of gas press
  if (msg_matches(msg, CHRYSLER_ADDR(ECM_5), 0U)) {
    gas_pressed = msg->data[0U] != 0U;
  }

  // exit controls on rising edge of brake press
  if (msg_matches(msg, CHRYSLER_ADDR(ESP_1), 0U)) {
    brake_pressed = ((msg->data[0U] & 0xFU) >> 2U) == 1U;
  }
  if (chrysler_jeep_hold && !chrysler_hold_ready()) { chrysler_hold_armed = false; }
}

static void chrysler_long_button_rx(const CANPacket_t *msg) {
  const unsigned int CHRYSLER_DAS_ALERTS = 0x346U;
  // Software cruise engage/cancel for OP long (SET+/SET-/RESUME/CANCEL).
  if (chrysler_long_control && msg_matches(msg, CHRYSLER_CRUISE_BUTTONS, 0U) &&
      (GET_LEN(msg) == 3U) && (chrysler_get_checksum(msg) == chrysler_compute_checksum(msg))) {
    const bool cancel = GET_BIT(msg, 0U);
    if (cancel) {
      controls_allowed = false;
    }
    // Engage only with stock ACC main on (DAS_3 ACC_AVAILABLE), as openpilot's cruiseState.available.
    if (!cancel && acc_main_on && (GET_BIT(msg, 2U) || GET_BIT(msg, 3U) || GET_BIT(msg, 4U))) {
      controls_allowed = true;
    }
  }
  // OEM FCW latch: 1 Hz plus on change, so a missing frame keeps the last state (fail closed when set).
  if (chrysler_long_control && msg_matches(msg, CHRYSLER_DAS_ALERTS, 0U) && (GET_LEN(msg) == 2U)) {
    chrysler_oem_fcw = GET_BIT(msg, 5U);
  }
}

static void chrysler_hold_cancel_rx(const CANPacket_t *msg) {
  if (chrysler_jeep_hold && msg_matches(msg, 746U, 0U)) {
    // GEAR_CHECKSUM has no checksum algorithm in the Chrysler DBC. Require
    // its known size and advancing counter without inventing a CRC contract.
    const uint8_t counter = (uint8_t)(msg->data[3] >> 4);
    const bool valid = (GET_LEN(msg) == 5U) &&
                       (!chrysler_hold_gear_initialized || (counter == ((chrysler_hold_gear_counter + 1U) & 0xFU)));
    chrysler_hold_gear_initialized = true;
    chrysler_hold_gear_counter = counter;
    chrysler_hold_gear_seen = valid;
    chrysler_hold_drive = valid && ((msg->data[0] & 7U) == 4U);
    if (valid) { chrysler_hold_gear_timestamp = microsecond_timer_get(); }
    if (!chrysler_hold_ready()) { chrysler_hold_armed = false; }
  }
  if (chrysler_jeep_hold && msg_matches(msg, CHRYSLER_CRUISE_BUTTONS, 0U)) {
    if ((GET_LEN(msg) != 3U) || (chrysler_get_checksum(msg) != chrysler_compute_checksum(msg)) || GET_BIT(msg, 0U)) {
      chrysler_hold_armed = false;
      chrysler_hold_cancelled = true;
    }
  }
}

static bool chrysler_tx_hook(const CANPacket_t *msg) {
  const TorqueSteeringLimits CHRYSLER_STEERING_LIMITS = {
    .max_torque = 261,
    .max_rt_delta = 112,
    .max_rate_up = 3,
    .max_rate_down = 3,
    .max_torque_error = 80,
    .type = TorqueMotorLimited,
  };

  const TorqueSteeringLimits CHRYSLER_RAM_DT_STEERING_LIMITS = {
    .max_torque = 350,
    .max_rt_delta = 112,
    .max_rate_up = 6,
    .max_rate_down = 6,
    .max_torque_error = 80,
    .type = TorqueMotorLimited,
  };

  const TorqueSteeringLimits CHRYSLER_RAM_HD_STEERING_LIMITS = {
    .max_torque = 361,
    .max_rt_delta = 182,
    .max_rate_up = 14,
    .max_rate_down = 14,
    .max_torque_error = 80,
    .type = TorqueMotorLimited,
  };

  bool tx = true;

  // STEERING
  if (msg->addr == CHRYSLER_ADDR(LKAS_COMMAND)) {
    int start_byte = (chrysler_platform == CHRYSLER_PACIFICA) ? 0 : 1;
    int desired_torque = ((msg->data[start_byte] & 0x7U) << 8) | msg->data[start_byte + 1];
    desired_torque -= 1024;

    const TorqueSteeringLimits limits = (chrysler_platform == CHRYSLER_PACIFICA) ? CHRYSLER_STEERING_LIMITS :
                                        (chrysler_platform == CHRYSLER_RAM_DT) ? CHRYSLER_RAM_DT_STEERING_LIMITS : CHRYSLER_RAM_HD_STEERING_LIMITS;

    bool steer_req = (chrysler_platform == CHRYSLER_PACIFICA) ? GET_BIT(msg, 4U) : (msg->data[3] & 0x7U) == 2U;
    if (steer_torque_cmd_checks(desired_torque, steer_req, limits)) {
      tx = false;
    }
  }

  // FORCE CANCEL: only the cancel button press is allowed (plus ACC_Accel/ACC_Decel when Pacifica Eco is active)
  if (msg->addr == CHRYSLER_ADDR(CRUISE_BUTTONS)) {
    const bool is_cancel = msg->data[0] == 1U;
    const bool is_accel = msg->data[0] == 0x04U;
    const bool is_decel = msg->data[0] == 0x08U;
    const bool is_resume = msg->data[0] == 0x10U;
    if (is_cancel && chrysler_jeep_hold) {
      chrysler_hold_armed = false;
      chrysler_hold_cancelled = true;
    }
    const bool hold_resume = chrysler_hold_armed && chrysler_hold_ready() && ((chrysler_hold_stock[2] & 0x20U) == 0U) &&
                             (chrysler_get_checksum(msg) == chrysler_compute_checksum(msg));
    const bool allowed = is_cancel || (is_resume && (controls_allowed || hold_resume)) ||
                         ((is_accel || is_decel) && chrysler_pacifica_eco && controls_allowed &&
                          cruise_engaged_prev && !gas_pressed && !brake_pressed &&
                          (chrysler_get_checksum(msg) == chrysler_compute_checksum(msg)));
    if (!allowed) {
      tx = false;
    }
  }

  if (msg->addr == CHRYSLER_DAS_3) {
    const unsigned int raw_decel = ((msg->data[2] & 0xFU) << 8) | msg->data[3];
    const unsigned int stock_counter = chrysler_hold_stock[6] >> 4;
    const unsigned int counter = msg->data[6] >> 4;
    const bool counter_ok_hold = (counter == ((stock_counter + 2U) & 0xFU)) || (counter == ((stock_counter + 3U) & 0xFU));
    const bool counter_ok = chrysler_long_control ? (counter == ((stock_counter + 2U) & 0xFU)) : counter_ok_hold;
    const bool crc_ok = chrysler_get_checksum(msg) == chrysler_compute_checksum(msg);
    if (chrysler_long_control) {
      const unsigned int CHRYSLER_LONG_BRAKE_DECEL_MAX = 3378U;  // +0.50 m/s^2, stock braking reached +0.45
      const unsigned int CHRYSLER_LONG_DECEL_IDLE = 4094U;       // stock value while not requesting braking
      const unsigned int CHRYSLER_LONG_TORQUE_MIN = 1792U;       // -52 Nm
      const unsigned int CHRYSLER_LONG_TORQUE_ZERO = 2000U;      // 0 Nm
      const unsigned int CHRYSLER_LONG_TORQUE_MAX = 4280U;       // +570 Nm, OEM 250 hp MultiJet peak
      // -2.0 m/s^2 standstill hold: raw = (phys + 16) / 0.004885. ±1 count covers packer rounding.
      const unsigned int CHRYSLER_LONG_STANDSTILL_RAW = 2866U;
      // Cooperative OP long, mirroring the two stock WK2 request modes:
      //   braking:     ACC_DECEL_REQ=1, ACC_DECEL in envelope, no positive torque, torque-max bit clear
      //   not braking: ACC_DECEL_REQ=0, ACC_DECEL at the stock idle value, torque in envelope
      const unsigned int raw_torque = ((msg->data[0] & 0x1FU) << 8) | msg->data[1];
      const unsigned int decel_req = (msg->data[4] >> 4) & 0x7U;
      const bool torque_max_bit = GET_BIT(msg, 7U);
      const bool braking_ok = (decel_req == 1U) && !torque_max_bit &&
                              (raw_decel >= CHRYSLER_LONG_DECEL_MIN) && (raw_decel <= CHRYSLER_LONG_BRAKE_DECEL_MAX) &&
                              (raw_torque >= CHRYSLER_LONG_TORQUE_MIN) && (raw_torque <= CHRYSLER_LONG_TORQUE_ZERO);
      const bool torque_ok = (decel_req == 0U) && (raw_decel == CHRYSLER_LONG_DECEL_IDLE) &&
                             (raw_torque >= CHRYSLER_LONG_TORQUE_MIN) && (raw_torque <= CHRYSLER_LONG_TORQUE_MAX);

      // Yield DAS_3 to stock during OEM collision handling, faults, or braking beyond our envelope
      // (with or without stock ACC_ACTIVE, since AEB need not set it).
      const bool stock_owns = chrysler_long_stock_owns();

      const uint32_t now = microsecond_timer_get();
      const uint32_t stock_age = safety_get_ts_elapsed(now, chrysler_hold_stock_timestamp);
      const bool stock_fresh = stock_age <= 100000U;
      const bool in_gap = (stock_age >= CHRYSLER_LONG_GAP_MIN_US) && (stock_age <= CHRYSLER_LONG_GAP_MAX_US);
      // Disengaged standstill hold: only the -2.0 m/s^2 ACC_STANDSTILL frame, so a
      // released factory stop can be bridged without opening the whole envelope.
      const bool standstill_hold = !controls_allowed && !vehicle_moving && !gas_pressed && !brake_pressed &&
                                   braking_ok && GET_BIT(msg, 5U) &&
                                   ((raw_decel + 1U) >= CHRYSLER_LONG_STANDSTILL_RAW) &&
                                   (raw_decel <= (CHRYSLER_LONG_STANDSTILL_RAW + 1U));
      // While moving, an active stock braking request is a floor: a torque frame or lighter
      // braking while the stock ACC brakes makes the ACC module fault.
      const unsigned int stock_decel_req = (chrysler_hold_stock[4] >> 4) & 0x7U;
      const unsigned int stock_raw_decel = ((chrysler_hold_stock[2] & 0xFU) << 8) | chrysler_hold_stock[3];
      const bool stock_braking = vehicle_moving && ((chrysler_hold_stock[2] & 0x20U) != 0U) && (stock_decel_req == 1U);
      const bool stock_floor_ok = !stock_braking || (braking_ok && (raw_decel <= (stock_raw_decel + 1U)));
      tx = (controls_allowed || standstill_hold) && stock_fresh && in_gap && !chrysler_long_tx_done &&
           counter_ok && crc_ok && !stock_owns &&
           (braking_ok || torque_ok) && stock_floor_ok &&
           ((msg->data[5] & 0xC0U) == 0U) && ((msg->data[6] & 1U) == 0U);
      if (tx) {
        chrysler_long_tx_done = true;
      }
      if (tx && standstill_hold) {
        chrysler_long_hold_tx_time = now;
      }
    } else {
      const uint32_t hold_now = microsecond_timer_get();
      const uint32_t hold_age = safety_get_ts_elapsed(hold_now, chrysler_hold_stock_timestamp);
      const bool hold_gap = (hold_age >= CHRYSLER_LONG_GAP_MIN_US) && (hold_age <= CHRYSLER_LONG_GAP_MAX_US);
      tx &= chrysler_hold_armed && chrysler_hold_ready() && ((chrysler_hold_stock[2] & 0x20U) == 0U) &&
            hold_gap && !chrysler_hold_tx_done &&
            (raw_decel >= 2661U) && (raw_decel <= 3173U) && counter_ok &&
            (msg->data[0] == (chrysler_hold_stock[0] & 0x1FU)) && (msg->data[1] == chrysler_hold_stock[1]) &&
            ((msg->data[2] & 0xF0U) == ((chrysler_hold_stock[2] & 0x80U) | 0x30U)) &&
            (msg->data[4] == 0x12U) && (msg->data[5] == (chrysler_hold_stock[5] & 0xC0U)) &&
            ((msg->data[6] & 0xFU) == (chrysler_hold_stock[6] & 1U)) && crc_ok;
      if (tx) {
        chrysler_hold_tx_done = true;
      }
    }
  }

  if (tx && (msg->addr == CHRYSLER_ADDR(LKAS_COMMAND))) {
    chrysler_lkas_tx_seen = true;
    chrysler_lkas_tx_time = microsecond_timer_get();
  }
  return tx;
}

static safety_config chrysler_init(uint16_t param) {
  const uint32_t CHRYSLER_PARAM_RAM_DT = 1U;  // set for Ram DT platform
  const uint32_t CHRYSLER_PARAM_LONG_CONTROL = 32U;
  const uint32_t CHRYSLER_PARAM_PACIFICA_HYBRID_ECO = 16U;
  chrysler_jeep_hold = param == 4U;
  chrysler_pacifica_eco = false;
#ifdef ALLOW_DEBUG
  // Alpha long for JEEP_GRAND_CHEROKEE_2019 only (interface is the sole setter of bit 32).
  chrysler_long_control = GET_FLAG(param, CHRYSLER_PARAM_LONG_CONTROL);
#else
  chrysler_long_control = false;
  SAFETY_UNUSED(CHRYSLER_PARAM_LONG_CONTROL);
#endif
  chrysler_oem_fcw = false;
  chrysler_hold_armed = false;
  chrysler_hold_cancelled = false;
  chrysler_hold_drive = false;
  chrysler_hold_gear_seen = false;
  chrysler_hold_gear_initialized = false;
  chrysler_hold_gear_counter = 0U;
  chrysler_hold_gear_timestamp = 0U;
  chrysler_hold_stock_timestamp = 0U;
  chrysler_long_hold_tx_time = 0U;
  chrysler_long_tx_done = true;
  chrysler_hold_tx_done = true;
  chrysler_hold_stock_seen = false;
  chrysler_lkas_tx_seen = false;
  chrysler_lkas_tx_time = 0U;
  for (int i = 0; i < 8; i++) { chrysler_hold_stock[i] = 0U; }

  static const RxCheck chrysler_ram_dt_rx_checks[] = {
    {.msg = {{CHRYSLER_RAM_DT_EPS_2, 0, 8, 100U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_DT_ESP_1, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_DT_ESP_8, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_DT_ECM_5, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_DT_DAS_3, 2, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
  };

  static const RxCheck chrysler_rx_checks[] = {
    {.msg = {{CHRYSLER_EPS_2, 0, 8, 100U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_ESP_1, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{514, 0, 8, 100U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_ECM_5, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_DAS_3, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
  };

  static const CanMsg CHRYSLER_TX_MSGS[] = {
    {CHRYSLER_CRUISE_BUTTONS, 0, 3, .check_relay = false},
    {CHRYSLER_LKAS_COMMAND, 0, 6, .check_relay = true},
    {CHRYSLER_DAS_6, 0, 8, .check_relay = true},
  };

  static const CanMsg CHRYSLER_JEEP_HOLD_TX_MSGS[] = {
    {CHRYSLER_CRUISE_BUTTONS, 0, 3, .check_relay = false},
    {CHRYSLER_LKAS_COMMAND, 0, 6, .check_relay = true},
    {CHRYSLER_DAS_6, 0, 8, .check_relay = true},
    {CHRYSLER_DAS_3, 0, 8, .check_relay = false},
  };

  static const CanMsg CHRYSLER_RAM_DT_TX_MSGS[] = {
    {CHRYSLER_RAM_DT_CRUISE_BUTTONS, 2, 3, .check_relay = false},
    {CHRYSLER_RAM_DT_LKAS_COMMAND, 0, 8, .check_relay = true},
    {CHRYSLER_RAM_DT_DAS_6, 0, 8, .check_relay = true},
  };

#ifdef ALLOW_DEBUG
  // WK2 alpha long. Camera LKAS_COMMAND/DAS_6 blocking is dynamic, see chrysler_fwd_hook.
  static const CanMsg CHRYSLER_WK2_LONG_TX_MSGS[] = {
    {CHRYSLER_CRUISE_BUTTONS, 0, 3, .check_relay = false},
    {CHRYSLER_LKAS_COMMAND, 0, 6, .check_relay = true, .disable_static_blocking = true},
    {CHRYSLER_DAS_6, 0, 8, .check_relay = true, .disable_static_blocking = true},
    {CHRYSLER_DAS_3, 0, 8, .check_relay = false},
  };

  static const RxCheck chrysler_ram_hd_rx_checks[] = {
    {.msg = {{CHRYSLER_RAM_HD_EPS_2, 0, 8, 100U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_HD_ESP_1, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_HD_ESP_8, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_HD_ECM_5, 0, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{CHRYSLER_RAM_HD_DAS_3, 2, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
  };

  static const CanMsg CHRYSLER_RAM_HD_TX_MSGS[] = {
    {CHRYSLER_RAM_HD_CRUISE_BUTTONS, 2, 3, .check_relay = false},
    {CHRYSLER_RAM_HD_LKAS_COMMAND, 0, 8, .check_relay = true},
    {CHRYSLER_RAM_HD_DAS_6, 0, 8, .check_relay = true},
  };

  const uint32_t CHRYSLER_PARAM_RAM_HD = 2U;  // set for Ram HD platform
  bool enable_ram_hd = GET_FLAG(param, CHRYSLER_PARAM_RAM_HD);
#endif

  safety_config ret;

  bool enable_ram_dt = GET_FLAG(param, CHRYSLER_PARAM_RAM_DT);

  if (enable_ram_dt) {
    chrysler_platform = CHRYSLER_RAM_DT;
    ret = BUILD_SAFETY_CFG(chrysler_ram_dt_rx_checks, CHRYSLER_RAM_DT_TX_MSGS);
#ifdef ALLOW_DEBUG
  } else if (enable_ram_hd) {
    chrysler_platform = CHRYSLER_RAM_HD;
    ret = BUILD_SAFETY_CFG(chrysler_ram_hd_rx_checks, CHRYSLER_RAM_HD_TX_MSGS);
#endif
  } else {
    chrysler_platform = CHRYSLER_PACIFICA;
    chrysler_pacifica_eco = (param == CHRYSLER_PARAM_PACIFICA_HYBRID_ECO) ||
                           (param == (CHRYSLER_PARAM_PACIFICA_HYBRID_ECO | 8U));
    ret = BUILD_SAFETY_CFG(chrysler_rx_checks, CHRYSLER_TX_MSGS);
    if (chrysler_jeep_hold) { SET_TX_MSGS(CHRYSLER_JEEP_HOLD_TX_MSGS, ret); }
  }
#ifdef ALLOW_DEBUG
  // Long control is Pacifica-platform (WK2) only, whatever the param says.
  chrysler_long_control = chrysler_long_control && (chrysler_platform == CHRYSLER_PACIFICA);
  if (chrysler_long_control) { SET_TX_MSGS(CHRYSLER_WK2_LONG_TX_MSGS, ret); }
  chrysler_camera_handoff = chrysler_long_control;
#else
  chrysler_camera_handoff = false;
#endif
  chrysler_aol_configure(param);
  // The allocated Hybrid guard never falls back to ordinary or Ram output.
  if (((param & 8U) != 0U) && !chrysler_aol_enabled) {
    ret.tx_msgs = NULL;
    ret.tx_msgs_len = 0;
  }
  return ret;
}

static void chrysler_optional_rx(const CANPacket_t *msg) {
  chrysler_aol_optional_rx(msg);
  chrysler_hold_cancel_rx(msg);
  chrysler_long_button_rx(msg);
}

static bool chrysler_fwd_hook(int bus_num, int addr) {
  const uint32_t CHRYSLER_CAMERA_HANDOFF_US = 100000U;  // 5 of openpilot's 50 Hz LKAS frames
  bool block;
  if (chrysler_camera_handoff && (bus_num == 2) &&
      ((addr == (int)CHRYSLER_LKAS_COMMAND) || (addr == (int)CHRYSLER_DAS_6))) {
    // Block the camera's steering command and LKAS HUD only while openpilot's own LKAS_COMMAND
    // is reaching the bus; otherwise hand them back to the factory camera.
    // Clear an expired latch so the elapsed time cannot wrap back into the window.
    chrysler_lkas_tx_seen = chrysler_lkas_tx_seen &&
                            (safety_get_ts_elapsed(microsecond_timer_get(), chrysler_lkas_tx_time) <= CHRYSLER_CAMERA_HANDOFF_US);
    block = chrysler_lkas_tx_seen;
  } else if (chrysler_long_control && (bus_num == 2) && (addr == (int)CHRYSLER_DAS_3) && !chrysler_long_stock_owns()) {
    // Drop the camera DAS_3 only while openpilot is the longitudinal owner.
    // Stock ACC stays on the bus when disengaged, and stock FCW/AEB/faults are
    // forwarded even while engaged. A disengaged standstill hold blocks the
    // camera for the few frames we are transmitting that hold.
    block = controls_allowed ||
            ((chrysler_long_hold_tx_time != 0U) &&
             (safety_get_ts_elapsed(microsecond_timer_get(), chrysler_long_hold_tx_time) <= 50000U));
  } else {
    block = false;
  }
  return block;
}

const safety_hooks chrysler_hooks = {
  .init = chrysler_init,
  .rx = chrysler_rx_hook,
  .optional_rx = chrysler_optional_rx,
  .tx = chrysler_tx_hook,
  .fwd = chrysler_fwd_hook,
  .get_counter = chrysler_get_counter,
  .get_checksum = chrysler_get_checksum,
  .compute_checksum = chrysler_compute_checksum,
};

#endif  // SAFETY_MODES_CHRYSLER_H
