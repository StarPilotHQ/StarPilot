#ifndef SAFETY_MODES_SUBARU_H
#define SAFETY_MODES_SUBARU_H

#include "opendbc/safety/declarations.h"
#include "opendbc/safety/modes/subaru_stock_aol.h"
#include "opendbc/safety/modes/subaru_software_cruise.h"
#include "opendbc/safety/modes/subaru_sng.h"
#include "opendbc/safety/modes/subaru_stop_start.h"
#include "opendbc/safety/modes/subaru_avh.h"
#include "opendbc/safety/modes/subaru_jacobw.h"
#ifdef ALLOW_DEBUG
#include "opendbc/safety/modes/subaru_alpha_limits.h"
#endif

#define SUBARU_STEERING_LIMITS_GENERATOR(steer_max, rate_up, rate_down)               \
  {                                                                                   \
    .max_torque = (steer_max),                                                        \
    .max_rt_delta = 940,                                                              \
    .max_rate_up = (rate_up),                                                         \
    .max_rate_down = (rate_down),                                                     \
    .driver_torque_multiplier = 50,                                                   \
    .driver_torque_allowance = 60,                                                    \
    .type = TorqueDriverLimited,                                                      \
    /* the EPS will temporary fault if the steering rate is too high, so we cut the   \
       the steering torque every 7 frames for 1 frame if the steering rate is high */ \
    .min_valid_request_frames = 7,                                                    \
    .max_invalid_request_frames = 1,                                                  \
    .min_valid_request_rt_interval = 144000,  /* 10% tolerance */                     \
    .has_steer_req_tolerance = true,                                                  \
  }

#define MSG_SUBARU_Brake_Status          0x13cU
#define MSG_SUBARU_CruiseControl         0x240U
#define MSG_SUBARU_Throttle              0x40U
#define MSG_SUBARU_Steering_Torque       0x119U
#define MSG_SUBARU_Steering_2            0x11aU
#define MSG_SUBARU_Wheel_Speeds          0x13aU

#define MSG_SUBARU_ES_LKAS               0x122U
#define MSG_SUBARU_ES_LKAS_ANGLE         0x124U
#define MSG_SUBARU_Dashlights            0x390U
#define MSG_SUBARU_ES_Distance           0x221U
#define MSG_SUBARU_ES_Status             0x222U
#define MSG_SUBARU_ES_DashStatus         0x321U
#define MSG_SUBARU_ES_LKAS_State         0x322U
#define MSG_SUBARU_ES_Infotainment       0x323U
#define MSG_SUBARU_ES_LKAS_Alert         0x3C4U

#define SUBARU_MAIN_BUS 0U
#define SUBARU_ALT_BUS  1U
#define SUBARU_CAM_BUS  2U

#define SUBARU_BASE_TX_MSGS(alt_bus, lkas_msg) \
  {lkas_msg,                     SUBARU_MAIN_BUS, 8, .check_relay = true},  \
  {MSG_SUBARU_ES_DashStatus,     SUBARU_MAIN_BUS, 8, .check_relay = true},  \
  {MSG_SUBARU_ES_LKAS_State,     SUBARU_MAIN_BUS, 8, .check_relay = true},  \
  {MSG_SUBARU_ES_Infotainment,   SUBARU_MAIN_BUS, 8, .check_relay = true},  \

#define SUBARU_COMMON_TX_MSGS(alt_bus) \
  {MSG_SUBARU_ES_Distance, alt_bus, 8, .check_relay = false}, \

#define SUBARU_GEN2_ANGLE_TX_MSGS(angle_bus) \
  {MSG_SUBARU_ES_LKAS_ANGLE, angle_bus, 8, .check_relay = true}, \
  {MSG_SUBARU_ES_DashStatus, SUBARU_MAIN_BUS, 8, .check_relay = true}, \
  {MSG_SUBARU_ES_LKAS_State, SUBARU_MAIN_BUS, 8, .check_relay = true}, \
  {MSG_SUBARU_ES_Infotainment, SUBARU_MAIN_BUS, 8, .check_relay = true}, \
  {MSG_SUBARU_Dashlights, SUBARU_CAM_BUS, 8, .check_relay = true}, \
  SUBARU_COMMON_TX_MSGS(SUBARU_ALT_BUS)

#define SUBARU_COMMON_RX_CHECKS(alt_bus)                                                                                                         \
  {.msg = {{MSG_SUBARU_Throttle,        SUBARU_MAIN_BUS, 8, 100U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{MSG_SUBARU_Steering_Torque, SUBARU_MAIN_BUS, 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \
  {.msg = {{MSG_SUBARU_Wheel_Speeds,    alt_bus,         8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \
  {.msg = {{MSG_SUBARU_Brake_Status,    alt_bus,         8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \
  {.msg = {{MSG_SUBARU_CruiseControl,   alt_bus,         8, 20U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \

#define SUBARU_GEN2_ANGLE_RX_CHECKS()                                                                                                           \
  {.msg = {{MSG_SUBARU_Throttle,        SUBARU_MAIN_BUS, 8, 100U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{MSG_SUBARU_Steering_Torque, SUBARU_MAIN_BUS, 8, 50U,  .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{MSG_SUBARU_Steering_2,      SUBARU_MAIN_BUS, 8, 50U,  .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{MSG_SUBARU_Wheel_Speeds,    SUBARU_ALT_BUS,  8, 50U,  .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{MSG_SUBARU_Brake_Status,    SUBARU_ALT_BUS,  8, 50U,  .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{MSG_SUBARU_ES_Status,       SUBARU_ALT_BUS,  8, 20U,  .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{MSG_SUBARU_ES_DashStatus,   SUBARU_CAM_BUS,  8, 10U,  .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \

static bool subaru_forester_angle = false;
static bool subaru_d_platform = false;
static bool subaru_lkas_angle = false;
static bool subaru_fixed_angle_limits = false;
static bool subaru_angle_main_bus = false;
static bool subaru_angle_invalid = false;

static uint32_t subaru_get_checksum(const CANPacket_t *msg) {
  return (uint8_t)msg->data[0];
}

static uint8_t subaru_get_counter(const CANPacket_t *msg) {
  return (uint8_t)(msg->data[1] & 0xFU);
}

static uint32_t subaru_compute_checksum(const CANPacket_t *msg) {
  int len = GET_LEN(msg);
  uint8_t checksum = (uint8_t)(msg->addr) + (uint8_t)((unsigned int)(msg->addr) >> 8U);
  for (int i = 1; i < len; i++) {
    checksum += (uint8_t)msg->data[i];
  }
  return checksum;
}

static void subaru_rx_hook(const CANPacket_t *msg) {
  const unsigned int alt_main_bus = safety_setup.subaru_gen2 ? SUBARU_ALT_BUS : SUBARU_MAIN_BUS;

  if (msg_matches(msg, MSG_SUBARU_Steering_Torque, SUBARU_MAIN_BUS)) {
    subaru_software_fault = GET_BIT(msg, 12U) || GET_BIT(msg, 29U);
    int torque_driver_new;
    torque_driver_new = ((GET_BYTES_LE(msg, 0, 4) >> 16) & 0x7FFU);
    torque_driver_new = -1 * to_signed(torque_driver_new, 11);
    update_sample(&safety.torque_driver, torque_driver_new);
    if (subaru_aol_enabled) {
      subaru_aol_permanent = GET_BIT(msg, 12U);
      subaru_aol_temporary = GET_BIT(msg, 29U);
      if (subaru_aol_permanent) {
        subaru_aol_clear();
      }
    }
  }

  if (subaru_lkas_angle && (msg->addr == MSG_SUBARU_Steering_2) && (msg->bus == SUBARU_MAIN_BUS)) {
    int angle_meas_new = GET_BYTES_LE(msg, 3, 3) & 0x1FFFFU;
    angle_meas_new = -1 * to_signed(angle_meas_new, 17);
    update_sample(&safety.angle_meas, angle_meas_new);
  }

  if (subaru_lkas_angle && (msg->addr == MSG_SUBARU_ES_Status) && (msg->bus == (subaru_forester_angle ? SUBARU_CAM_BUS : SUBARU_ALT_BUS))) {
    pcm_cruise_check(GET_BIT(msg, 29U));
    subaru_aol_grant(GET_BIT(msg, 29U));
  }
  if (subaru_lkas_angle && (msg->addr == MSG_SUBARU_ES_DashStatus) && (msg->bus == SUBARU_CAM_BUS)) {
    safety.acc_main_on = GET_BIT(msg, 49U);
    subaru_aol_observe_main(safety.acc_main_on);
  }

  if (subaru_aol_main_arm && msg_matches(msg, MSG_SUBARU_ES_Distance, subaru_lkas_angle ? SUBARU_ALT_BUS : SUBARU_CAM_BUS)) {
    subaru_aol_acc_fault = GET_BIT(msg, 15U);
    if (subaru_aol_acc_fault) {
      subaru_aol_clear();
    }
  }

  // enter controls on rising edge of ACC, exit controls on ACC off
  if (!subaru_lkas_angle && msg_matches(msg, MSG_SUBARU_CruiseControl, alt_main_bus)) {
    bool cruise_engaged = (msg->data[5] >> 1) & 1U;
    pcm_cruise_check(cruise_engaged);
    subaru_software_main = GET_BIT(msg, 40U);
    if (subaru_aol_enabled) {
      subaru_aol_grant(cruise_engaged);
      subaru_aol_observe_main(GET_BIT(msg, 40U));
    }
  }

  // update vehicle moving with any non-zero wheel speed
  if (msg_matches(msg, MSG_SUBARU_Wheel_Speeds, alt_main_bus)) {
    uint32_t fr = (GET_BYTES_LE(msg, 1, 3) >> 4) & 0x1FFFU;
    uint32_t rr = (GET_BYTES_LE(msg, 3, 3) >> 1) & 0x1FFFU;
    uint32_t rl = (GET_BYTES_LE(msg, 4, 3) >> 6) & 0x1FFFU;
    uint32_t fl = (GET_BYTES_LE(msg, 6, 2) >> 3) & 0x1FFFU;

    safety.vehicle_moving = (fr | rr | rl | fl) != 0U;

    UPDATE_VEHICLE_SPEED((fr + rr + rl + fl) / 4.0 * 0.057 * KPH_TO_MS);
  }

  if (msg_matches(msg, MSG_SUBARU_Brake_Status, alt_main_bus)) {
    safety.brake_pressed = (msg->data[7] >> 6) & 1U;
  }

  if (msg_matches(msg, MSG_SUBARU_Throttle, subaru_d_platform ? SUBARU_ALT_BUS : SUBARU_MAIN_BUS)) {
    safety.gas_pressed = msg->data[4] != 0U;
  }
  subaru_sng_rx(msg);
  subaru_stop_start_rx(msg);
  subaru_avh_rx(msg);
}

static bool subaru_early_global_torque = false;
static bool subaru_alpha_long = false;
#define MSG_SUBARU_ES_Brake 0x220U
#define SUBARU_EARLY_TORQUE_WORD 8192U
#define SUBARU_ALPHA_LONG_WORD (SUBARU_EARLY_TORQUE_WORD | 2U)

#ifdef ALLOW_DEBUG
#define SUBARU_ALPHA_SPEED_FRESHNESS_US 60000U

// Use the existing Gen1 wheel-speed RX check and sample owned by this mode.
static bool subaru_long_current_limits(struct SubaruLongCommandLimits *limits) {
  static const struct SubaruLongSpeedBand bands[] = {
    {UINT16_MAX, {808U, 3400U, 600U, 3600U}},
  };
  bool accepted = false;
  if (subaru_early_global_torque && (vehicle_speed.min >= 0) && (vehicle_speed.max <= (int)UINT16_MAX)) {
    bool checked = false;
    for (int i = 0; !checked && (i < current_safety_config.rx_checks_len); ++i) {
      const RxStatus *status = &safety.rx_status[i];
      const CanMsgCheck *check = &current_safety_config.rx_checks[i].msg[status->index];
      if ((check->addr == MSG_SUBARU_Wheel_Speeds) && (check->bus == SUBARU_MAIN_BUS)) {
        const bool valid = status->msg_seen && status->valid_checksum && status->valid_quality_flag &&
                           !status->lagging && (status->wrong_counters == 0);
        const uint32_t age = safety_get_ts_elapsed(microsecond_timer_get(), status->last_timestamp);
        accepted = subaru_long_speed_limits(bands, sizeof(bands) / sizeof(bands[0]),
                                            (uint16_t)vehicle_speed.min, (uint16_t)vehicle_speed.max,
                                            valid, age, SUBARU_ALPHA_SPEED_FRESHNESS_US, limits);
        checked = true;
      }
    }
  }
  return accepted;
}

#endif

static bool subaru_alpha_long_tx(const CANPacket_t *msg) {
  bool allowed = false;
#ifdef ALLOW_DEBUG
  struct SubaruLongCommandLimits limits = {0U, 0U, 0U, 0U};
  const bool active_allowed = aol_rx_healthy() && get_longitudinal_allowed() && !safety.brake_pressed &&
    subaru_long_current_limits(&limits);
  const unsigned int raw = GET_BYTES_LE(msg, 2, 2);
  if (subaru_get_checksum(msg) == subaru_compute_checksum(msg)) {
    if (msg->addr == MSG_SUBARU_ES_Brake) {
      allowed = (raw == 0U) || (active_allowed && (raw <= limits.brake_max));
    } else if (msg->addr == MSG_SUBARU_ES_Distance) {
      const unsigned int throttle = raw & 0x1FFFU;
      const bool cancel = GET_BIT(msg, 56U);
      allowed = (throttle == 1818U) ||
                (!cancel && active_allowed && (throttle >= limits.throttle_min) && (throttle <= limits.throttle_max));
    } else if (msg->addr == MSG_SUBARU_ES_Status) {
      const unsigned int rpm = raw & 0x1FFFU;
      allowed = (rpm == 0U) || (active_allowed && (rpm <= limits.rpm_max));
    } else {
      // Other identifiers have no Alpha Long payload.
    }
  }
#else
  (void)msg;
#endif
  return allowed;
}

static uint8_t subaru_dash_data[8][8];
static uint32_t subaru_dash_ts[8];
static bool subaru_dash_valid[8];
static uint8_t subaru_dash_next;

static bool subaru_dash_tx(const CANPacket_t *msg) {
  const uint32_t now = microsecond_timer_get();
  bool allowed = false;
  for (uint8_t i = 0U; i < 8U; i++) {
    bool matches = subaru_dash_valid[i] && (safety_get_ts_elapsed(now, subaru_dash_ts[i]) <= 100000U);
    for (int j = 1; j < 8; j++) {
      const uint8_t stock = subaru_dash_data[i][j];
      matches &= (msg->data[j] == stock) || ((j == 6) && (msg->data[j] == (stock | 1U)));
    }
    if (matches && !allowed && (subaru_get_checksum(msg) == subaru_compute_checksum(msg))) {
      allowed = true;
      subaru_dash_valid[i] = false;
    }
  }
  return allowed;
}

static bool subaru_standard_tx_hook(const CANPacket_t *msg) {

  const TorqueSteeringLimits SUBARU_STEERING_LIMITS      = SUBARU_STEERING_LIMITS_GENERATOR(2047, 50, 70);
  const TorqueSteeringLimits SUBARU_EARLY_GLOBAL_STEERING_LIMITS = SUBARU_STEERING_LIMITS_GENERATOR(3071, 50, 70);
  const TorqueSteeringLimits SUBARU_GEN2_STEERING_LIMITS = SUBARU_STEERING_LIMITS_GENERATOR(1500, 35, 50);
  const AngleSteeringLimits SUBARU_ANGLE_STEERING_LIMITS = {
    .max_angle = (subaru_forester_angle ? 650 : SUBARU_JACOBW_MAX_ANGLE) * 100,
    .angle_deg_to_can = 100.,
    .frequency = 50U,
  };
  const AngleSteeringLimits SUBARU_FIXED_ANGLE_STEERING_LIMITS = {
    .max_angle = 545 * 100,
    .angle_deg_to_can = 100.,
    .angle_rate_up_lookup = {{0.0, 5.0, 35.0}, {5.0, 0.8, 0.15}},
    .angle_rate_down_lookup = {{0.0, 5.0, 35.0}, {5.0, 0.8, 0.15}},
    .frequency = 50U,
  };
  // Only Crosstrek 2025 selects this VM profile. Match the host CarParams
  // vehicle model instead of the frozen generic angle example's Ascent geometry.
  const AngleSteeringParams SUBARU_CROSSTREK_2025_ANGLE_PARAMS = {
    .slip_factor = -0.0006281955319491566,
    .steer_ratio = 13.0,
    .wheelbase = 2.6700000762939453,
  };

  const AngleSteeringParams SUBARU_FORESTER_2022_ANGLE_PARAMS = {
    .slip_factor = -0.0006281956135115129,
    .steer_ratio = 17.0,
    .wheelbase = 2.6700000762939453,
  };

  const LongitudinalLimits SUBARU_LONG_LIMITS = {
    .min_gas = 808,       // appears to be engine braking
    .max_gas = 3400,      // approx  2 m/s^2 when maxing cruise_rpm and cruise_throttle
    .inactive_gas = 1818,  // this is zero acceleration
    .max_brake = 600,     // approx -3.5 m/s^2

    .min_transmission_rpm = 0,
    .max_transmission_rpm = 3600,
  };

  bool tx = false;
  if (!subaru_angle_invalid) {
    tx = true;
    bool violation = false;

    if (msg->addr == MSG_SUBARU_Dashlights) {
      violation |= (msg->bus == SUBARU_CAM_BUS) ? !subaru_dash_tx(msg) : !subaru_stop_start_tx(msg);
    }

    if (msg->addr == 0x6BBU) {
      violation |= !subaru_avh_tx(msg);
    }

    // steer cmd checks
    if (msg->addr == MSG_SUBARU_ES_LKAS) {
      int desired_torque = ((GET_BYTES_LE(msg, 0, 4) >> 16) & 0x1FFFU);
      desired_torque = -1 * to_signed(desired_torque, 13);

      bool steer_req = (msg->data[3] >> 5) & 1U;

      const TorqueSteeringLimits limits = subaru_early_global_torque ? SUBARU_EARLY_GLOBAL_STEERING_LIMITS :
        (safety_setup.subaru_gen2 ? SUBARU_GEN2_STEERING_LIMITS : SUBARU_STEERING_LIMITS);
      violation |= steer_torque_cmd_checks(desired_torque, steer_req, limits);
    }
    if (msg->addr == MSG_SUBARU_ES_LKAS_ANGLE) {
      int desired_angle = GET_BYTES_LE(msg, 5, 3) & 0x1FFFFU;
      desired_angle = -1 * to_signed(desired_angle, 17);
      bool lkas_request = GET_BIT(msg, 12U);
      violation |= lkas_request && !safety.acc_main_on;
      if (subaru_angle_main_bus) {
        violation |= SAFETY_ABS(desired_angle) > SUBARU_FIXED_ANGLE_STEERING_LIMITS.max_angle;
      }
      if (subaru_fixed_angle_limits) {
        violation |= steer_angle_cmd_checks(desired_angle, lkas_request, SUBARU_FIXED_ANGLE_STEERING_LIMITS);
      } else {
        if (!subaru_forester_angle) {
          violation |= SAFETY_ABS(desired_angle) > SUBARU_ANGLE_STEERING_LIMITS.max_angle;
        }
        violation |= steer_angle_cmd_checks_vm(desired_angle, lkas_request, SUBARU_ANGLE_STEERING_LIMITS, subaru_forester_angle ? SUBARU_FORESTER_2022_ANGLE_PARAMS : SUBARU_CROSSTREK_2025_ANGLE_PARAMS);
      }
    }

    if (msg->addr == MSG_SUBARU_ES_LKAS_Alert) {
      violation |= subaru_get_checksum(msg) != subaru_compute_checksum(msg);
    }

    // check es_distance cruise_throttle limits
    if (msg->addr == MSG_SUBARU_ES_Distance) {
      int cruise_throttle = (GET_BYTES_LE(msg, 2, 2) & 0x1FFFU);
      bool cruise_cancel = (msg->data[7] >> 0) & 1U;

      // If openpilot is not controlling long, only allow ES_Distance for cruise cancel requests,
      // (when Cruise_Cancel is true, and Cruise_Throttle is inactive)
      violation |= (cruise_throttle != SUBARU_LONG_LIMITS.inactive_gas);
      violation |= (!cruise_cancel);
    }

    if (violation){
      tx = false;
    }
  }

  if ((msg->addr == 0x40U) || (msg->addr == 0x139U)) {
    tx = subaru_sng_tx(msg);
  }
  if (msg->addr == 0x146U) {
    tx = subaru_software_tx(msg);
  }
  return tx;
}

static bool subaru_tx_hook(const CANPacket_t *msg) {
  const bool alpha_command = subaru_alpha_long && ((msg->addr == MSG_SUBARU_ES_Brake) ||
    (msg->addr == MSG_SUBARU_ES_Distance) || (msg->addr == MSG_SUBARU_ES_Status));
  return alpha_command ? subaru_alpha_long_tx(msg) : subaru_standard_tx_hook(msg);
}

static safety_config subaru_init(uint16_t raw_param) {
  const bool early_global_bit = GET_FLAG(raw_param, SUBARU_EARLY_TORQUE_WORD);
  const bool ordinary_early_global = ((raw_param == 8192U) || (raw_param == 8200U)) &&
    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
#ifdef ALLOW_DEBUG
  subaru_alpha_long = (raw_param == SUBARU_ALPHA_LONG_WORD) && ((unsigned int)safety.alternative_experience == 0U);
  subaru_early_global_torque = subaru_alpha_long || ordinary_early_global;
  uint16_t param = subaru_alpha_long ? 0U : (subaru_early_global_torque ? (raw_param & ~SUBARU_EARLY_TORQUE_WORD) : raw_param);
#else
  subaru_alpha_long = false;
  subaru_early_global_torque = ordinary_early_global;
  uint16_t param = subaru_early_global_torque ? (raw_param & ~SUBARU_EARLY_TORQUE_WORD) : raw_param;
#endif
  const bool impreza_main = (param == 4096U) || (param == 4104U) || (param == 4608U) || (param == 4616U);
  if (impreza_main) {
    param &= ~4096U;
  }
#ifdef ALLOW_DEBUG
  const bool avh = ((param == 1169U) || (param == 1425U) || (param == 1041U) || (param == 3089U)) &&
    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
#else
  const bool avh = false;
#endif
  const bool stop_start = ((param == 401U) || (param == 465U) || (avh && (param == 1425U))) &&
    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
  const uint16_t base_param = stop_start ? ((param == 465U) ? 209U : 145U) : (avh ? (param & ~1024U) : param);
  const bool sibling_hud = (base_param == 2065U);
  static const CanMsg SUBARU_TX_MSGS[] = {
    SUBARU_BASE_TX_MSGS(SUBARU_MAIN_BUS, MSG_SUBARU_ES_LKAS)
    SUBARU_COMMON_TX_MSGS(SUBARU_MAIN_BUS)
  };

  static const CanMsg SUBARU_SOFTWARE_TX_MSGS[] = {
    SUBARU_BASE_TX_MSGS(SUBARU_MAIN_BUS, MSG_SUBARU_ES_LKAS)
    SUBARU_COMMON_TX_MSGS(SUBARU_MAIN_BUS)
    {0x146U, SUBARU_MAIN_BUS, 8, .check_relay = false},
  };

  static const CanMsg SUBARU_SNG_TX_MSGS[] = {
    SUBARU_BASE_TX_MSGS(SUBARU_MAIN_BUS, MSG_SUBARU_ES_LKAS)
    SUBARU_COMMON_TX_MSGS(SUBARU_MAIN_BUS)
    {0x40U, SUBARU_CAM_BUS, 8, .check_relay = true, .disable_static_blocking = true},
    {0x139U, SUBARU_CAM_BUS, 8, .check_relay = true, .disable_static_blocking = true},
  };
  static const CanMsg SUBARU_SNG_SOFTWARE_TX_MSGS[] = {
    SUBARU_BASE_TX_MSGS(SUBARU_MAIN_BUS, MSG_SUBARU_ES_LKAS)
    SUBARU_COMMON_TX_MSGS(SUBARU_MAIN_BUS)
    {0x146U, SUBARU_MAIN_BUS, 8, .check_relay = false},
    {0x40U, SUBARU_CAM_BUS, 8, .check_relay = true, .disable_static_blocking = true},
    {0x139U, SUBARU_CAM_BUS, 8, .check_relay = true, .disable_static_blocking = true},
  };

  static const CanMsg SUBARU_GEN2_TX_MSGS[] = {
    SUBARU_BASE_TX_MSGS(SUBARU_ALT_BUS, MSG_SUBARU_ES_LKAS)
    SUBARU_COMMON_TX_MSGS(SUBARU_ALT_BUS)
  };
  static const CanMsg SUBARU_GEN2_ANGLE_TX_MSGS_LIST[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
  };

  static const CanMsg SUBARU_ASCENT_ANGLE_TX_MSGS_LIST[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
  };

  static const CanMsg SUBARU_ASCENT_ALERT_TX_MSGS[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
    {MSG_SUBARU_ES_LKAS_Alert, SUBARU_MAIN_BUS, 8, .check_relay = true},
  };

  static const CanMsg SUBARU_LEGACY_ANGLE_TX_MSGS[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
    {MSG_SUBARU_ES_LKAS_Alert, SUBARU_MAIN_BUS, 8, .check_relay = true},
  };

  static const CanMsg SUBARU_STOP_START_TX_MSGS[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
    {MSG_SUBARU_ES_LKAS_Alert, SUBARU_MAIN_BUS, 8, .check_relay = true},
    {0x390U, SUBARU_ALT_BUS, 8, .check_relay = false},
  };

  static const CanMsg SUBARU_SIBLING_AVH_TX_MSGS[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
    {0x6BBU, SUBARU_ALT_BUS, 8, .check_relay = false},
  };
  static const CanMsg SUBARU_AVH_TX_MSGS[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
    {MSG_SUBARU_ES_LKAS_Alert, SUBARU_MAIN_BUS, 8, .check_relay = true},
    {0x6BBU, SUBARU_ALT_BUS, 8, .check_relay = false},
  };
  static const CanMsg SUBARU_AVH_STOP_START_TX_MSGS[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
    {MSG_SUBARU_ES_LKAS_Alert, SUBARU_MAIN_BUS, 8, .check_relay = true},
    {0x6BBU, SUBARU_ALT_BUS, 8, .check_relay = false},
    {0x390U, SUBARU_ALT_BUS, 8, .check_relay = false},
  };

  static const CanMsg SUBARU_FORESTER_ANGLE_TX_MSGS[] = {
    SUBARU_BASE_TX_MSGS(SUBARU_MAIN_BUS, MSG_SUBARU_ES_LKAS_ANGLE)
    {MSG_SUBARU_Dashlights, SUBARU_CAM_BUS, 8, .check_relay = true},
    SUBARU_COMMON_TX_MSGS(SUBARU_MAIN_BUS)
  };

  static const CanMsg SUBARU_OUTBACK_STOP_START_TX_MSGS[] = {
    SUBARU_GEN2_ANGLE_TX_MSGS(SUBARU_MAIN_BUS)
    {0x390U, SUBARU_ALT_BUS, 8, .check_relay = false},
  };

  const uint16_t SUBARU_PARAM_ASCENT_ALERT = 2048;
  const bool ascent_alert = param == (1U | 16U | 128U | 32U | SUBARU_PARAM_ASCENT_ALERT);
  const uint16_t SUBARU_PARAM_GEN2 = 1;
  const uint16_t SUBARU_PARAM_LKAS_ANGLE = 16;
  const uint16_t SUBARU_PARAM_FIXED_ANGLE = 128;

  const uint16_t SUBARU_PARAM_ANGLE_MAIN_BUS = 32;
  subaru_d_platform = (base_param == 209U) &&
    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
  subaru_angle_main_bus = GET_FLAG(param, SUBARU_PARAM_ANGLE_MAIN_BUS) || subaru_d_platform;

  subaru_forester_angle = (param == 16U) &&
    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
  safety_setup.subaru_gen2 = GET_FLAG(param, SUBARU_PARAM_GEN2);
  subaru_lkas_angle = GET_FLAG(param, SUBARU_PARAM_LKAS_ANGLE);
  subaru_fixed_angle_limits = GET_FLAG(param, SUBARU_PARAM_FIXED_ANGLE);
  subaru_angle_invalid = (subaru_lkas_angle && (base_param != (SUBARU_PARAM_GEN2 | SUBARU_PARAM_LKAS_ANGLE)) &&
                          (base_param != (SUBARU_PARAM_GEN2 | SUBARU_PARAM_LKAS_ANGLE | SUBARU_PARAM_FIXED_ANGLE)) &&
                          (base_param != (SUBARU_PARAM_GEN2 | SUBARU_PARAM_LKAS_ANGLE | SUBARU_PARAM_FIXED_ANGLE | SUBARU_PARAM_ANGLE_MAIN_BUS)) && !ascent_alert && !sibling_hud && !subaru_forester_angle && !subaru_d_platform) ||
                         ((subaru_fixed_angle_limits || subaru_angle_main_bus) && !subaru_lkas_angle);

  // TODO: re-enable once more work is done on the limits
  // revert this in the PR that re-enables Subaru longitudinal: https://github.com/commaai/opendbc/pull/3689

  subaru_avh_init(avh);
  subaru_dash_next = 0U;
  for (int i = 0; i < 8; i++) {subaru_dash_valid[i] = false;}
  subaru_stop_start_init(stop_start, (uint8_t)(subaru_d_platform ? SUBARU_ALT_BUS : SUBARU_MAIN_BUS), param == 465U);
  subaru_sng_reset(((param == 8U) || (param == 520U)) &&
    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U)));
  subaru_software_reset(((param == 512U) || (param == 520U)) && (((unsigned int)safety.alternative_experience == 0U) ||
    ((unsigned int)safety.alternative_experience == 32U)));
  subaru_aol_reset();
  subaru_aol_gear_bus = (uint8_t)(subaru_d_platform ? SUBARU_ALT_BUS : SUBARU_MAIN_BUS);
  const bool legacy_2025 = (base_param == 145U);
  subaru_aol_legacy_2025 = legacy_2025 || (base_param == 17U) || sibling_hud;
  subaru_aol_enabled = ((unsigned int)safety.alternative_experience == 32U) &&
    ((param == 209U) || (param == 465U) || (param == 16U) || (param == 0U) || (param == 1U) || (param == 17U) || (param == 145U) ||
     avh || sibling_hud || (param == 177U) || (param == 401U) || (param == 8U) || (param == 520U) || (param == 512U) || (param == 2225U));
  subaru_aol_main_arm = subaru_aol_enabled && ((base_param == 17U) || sibling_hud || impreza_main || subaru_d_platform || legacy_2025 || subaru_early_global_torque);
  if (subaru_aol_enabled) {
    static const AolSafetyPolicy policy = {
      .reset = subaru_aol_reset,
      .host_request = subaru_aol_host_request,
      .request_mask = subaru_aol_request,
      .permission_mask = subaru_aol_permission,
      .rx_invalid = subaru_aol_clear,
    };
    aol_policy = &policy;
  }

  safety_config ret;
  // Only one Subaru profile is active; share its mutable RX workspace.
  static RxCheck subaru_rx_workspace[8];
  int rx_count;
  if (subaru_lkas_angle) {
    static const RxCheck subaru_gen2_angle_rx_checks[] = {
      SUBARU_GEN2_ANGLE_RX_CHECKS()
      {.msg = {{MSG_SUBARU_ES_Distance, SUBARU_ALT_BUS, 8, 20U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    };
    rx_count = sizeof(subaru_gen2_angle_rx_checks) / sizeof(subaru_gen2_angle_rx_checks[0]);
    for (int i = 0; i < rx_count; i++) {
      subaru_rx_workspace[i] = subaru_gen2_angle_rx_checks[i];
    }
    // Only one Subaru angle profile is active. Rebind the complete topology
    // on every init; the safety selector resets every selected RX status afterward.
    subaru_rx_workspace[0].msg[0].bus = subaru_d_platform ? SUBARU_ALT_BUS : SUBARU_MAIN_BUS;
    subaru_rx_workspace[3].msg[0].bus = subaru_forester_angle ? SUBARU_MAIN_BUS : SUBARU_ALT_BUS;
    subaru_rx_workspace[4].msg[0].bus = subaru_forester_angle ? SUBARU_MAIN_BUS : SUBARU_ALT_BUS;
    subaru_rx_workspace[5].msg[0].bus = subaru_forester_angle ? SUBARU_CAM_BUS : SUBARU_ALT_BUS;
    ret = subaru_d_platform ? (stop_start ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_OUTBACK_STOP_START_TX_MSGS) :
                                          BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_ASCENT_ANGLE_TX_MSGS_LIST)) :
          subaru_forester_angle ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_FORESTER_ANGLE_TX_MSGS) :
          avh && (base_param == 17U) ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_SIBLING_AVH_TX_MSGS) :
          avh ? (stop_start ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_AVH_STOP_START_TX_MSGS) :
                              BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_AVH_TX_MSGS)) :
          stop_start ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_STOP_START_TX_MSGS) :
          (ascent_alert || sibling_hud) ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_ASCENT_ALERT_TX_MSGS) :
          legacy_2025 ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_LEGACY_ANGLE_TX_MSGS) :
          subaru_angle_main_bus ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_ASCENT_ANGLE_TX_MSGS_LIST) :
                                  BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_GEN2_ANGLE_TX_MSGS_LIST);
    // Keep the original seven checks on other profiles; only MAIN arming needs ACC health.
    if (!subaru_aol_main_arm) {
      rx_count--;
    }
  } else if (safety_setup.subaru_gen2) {
    static const RxCheck subaru_gen2_rx_checks[] = {
      SUBARU_COMMON_RX_CHECKS(SUBARU_ALT_BUS)
    };
    rx_count = sizeof(subaru_gen2_rx_checks) / sizeof(subaru_gen2_rx_checks[0]);
    for (int i = 0; i < rx_count; i++) {
      subaru_rx_workspace[i] = subaru_gen2_rx_checks[i];
    }
    ret = BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_GEN2_TX_MSGS);
  } else {
    static const RxCheck subaru_rx_checks[] = {
      SUBARU_COMMON_RX_CHECKS(SUBARU_MAIN_BUS)
      {.msg = {{MSG_SUBARU_ES_Distance, SUBARU_CAM_BUS, 8, 20U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    };
    rx_count = sizeof(subaru_rx_checks) / sizeof(subaru_rx_checks[0]);
    for (int i = 0; i < rx_count; i++) {
      subaru_rx_workspace[i] = subaru_rx_checks[i];
    }
    if (!subaru_aol_main_arm) {
      rx_count--;
    }
    static const CanMsg SUBARU_ALPHA_TX_MSGS[] = {
      SUBARU_BASE_TX_MSGS(SUBARU_MAIN_BUS, MSG_SUBARU_ES_LKAS)
      {MSG_SUBARU_ES_Distance, SUBARU_MAIN_BUS, 8, .check_relay = true},
      {MSG_SUBARU_ES_Brake, SUBARU_MAIN_BUS, 8, .check_relay = true},
      {MSG_SUBARU_ES_Status, SUBARU_MAIN_BUS, 8, .check_relay = true},
    };
    ret = subaru_alpha_long ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_ALPHA_TX_MSGS) :
      subaru_sng_enabled ? (subaru_software_enabled ?
      BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_SNG_SOFTWARE_TX_MSGS) : BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_SNG_TX_MSGS)) :
      subaru_software_enabled ? BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_SOFTWARE_TX_MSGS) :
                                   BUILD_SAFETY_CFG(subaru_rx_workspace, SUBARU_TX_MSGS);
  }
  ret.rx_checks_len = rx_count;
  if ((((unsigned int)safety.alternative_experience == 32U) && !subaru_aol_enabled) ||
      (impreza_main && ((unsigned int)safety.alternative_experience != 32U)) || (early_global_bit && !subaru_early_global_torque) || (((param == 1041U) || (param == 3089U)) && !avh)) {
    ret.tx_msgs = NULL;
    ret.tx_msgs_len = 0;
  }
  return ret;
}

static void subaru_optional_rx(const CANPacket_t *msg) {
  if (subaru_lkas_angle && msg_matches(msg, MSG_SUBARU_Dashlights, SUBARU_MAIN_BUS, 8U) &&
      (subaru_get_checksum(msg) == subaru_compute_checksum(msg))) {
    subaru_dash_valid[subaru_dash_next] = true;
    subaru_dash_ts[subaru_dash_next] = microsecond_timer_get();
    for (int j = 1; j < 8; j++) {subaru_dash_data[subaru_dash_next][j] = msg->data[j];}
    subaru_dash_next = (subaru_dash_next + 1U) % 8U;
  }
  subaru_aol_optional_rx(msg);
  subaru_software_optional_rx(msg);
  subaru_sng_rx(msg);
  subaru_stop_start_rx(msg);
  subaru_avh_rx(msg);
}

const safety_hooks subaru_hooks = {
  .init = subaru_init,
  .rx = subaru_rx_hook,
  .optional_rx = subaru_optional_rx,
  .fwd = subaru_sng_fwd,
  .tx = subaru_tx_hook,
  .get_counter = subaru_get_counter,
  .get_checksum = subaru_get_checksum,
  .compute_checksum = subaru_compute_checksum,
};

#endif  // SAFETY_MODES_SUBARU_H
