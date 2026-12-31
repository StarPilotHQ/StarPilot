#ifndef SAFETY_MODES_HONDA_H
#define SAFETY_MODES_HONDA_H

#include "opendbc/safety/declarations.h"
#include "opendbc/safety/modes/honda_interceptor.h"
#include "opendbc/safety/modes/honda_stock_aol.h"

// All common address checks except SCM_BUTTONS which isn't on one Nidec safety configuration
#define HONDA_COMMON_NO_SCM_FEEDBACK_RX_CHECKS(pt_bus)                                                                                      \
  {.msg = {{0x1A6, (pt_bus), 8, 25U, .max_counter = 3U, .ignore_quality_flag = true},                  /* SCM_BUTTONS */       \
           {0x296, (pt_bus), 4, 25U, .max_counter = 3U, .ignore_quality_flag = true}, { 0 }}},                                 \
  {.msg = {{0x158, (pt_bus), 8, 100U, .max_counter = 3U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  /* ENGINE_DATA */      \
  {.msg = {{0x17C, (pt_bus), 8, 100U, .max_counter = 3U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  /* POWERTRAIN_DATA */  \

#define HONDA_COMMON_RX_CHECKS(pt_bus)                                                                                                  \
  HONDA_COMMON_NO_SCM_FEEDBACK_RX_CHECKS(pt_bus)                                                                                        \
  {.msg = {{0x326, (pt_bus), 8, 10U, .max_counter = 3U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  /* SCM_FEEDBACK */  \

// Alternate brake message is used on some Honda Bosch, and Honda Bosch radarless (where PT bus is 0)
#define HONDA_ALT_BRAKE_ADDR_CHECK(pt_bus)                                                                                              \
  {.msg = {{0x1BE, (pt_bus), 3, 50U, .max_counter = 3U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  /* BRAKE_MODULE */  \

enum {
  HONDA_BTN_NONE = 0,
  HONDA_BTN_MAIN = 1,
  HONDA_BTN_CANCEL = 2,
  HONDA_BTN_SET = 3,
  HONDA_BTN_RESUME = 4,
};

static bool honda_hybrid_brake = false;

static int honda_brake_value(const CANPacket_t *msg, bool hybrid) {
  return hybrid ? ((msg->data[6] << 2) | (msg->data[7] >> 6)) : ((msg->data[0] << 2) | (msg->data[1] >> 6));
}

static bool honda_accord_angle = false;
#define HONDA_PARAM_ACCORD_ANGLE 4096U
static bool honda_mvl_stock = false;
// Accord 11G (CAN FD, MVL) with openpilot longitudinal: the radar is silenced from CarController once the
// relay is open and openpilot authors ACC_CONTROL and the radar look-alikes. Exact words 82/83, DEBUG only.
static bool honda_mvl_long = false;
static uint8_t honda_mvl_buttons_fresh = 0U;
static bool honda_rdx_high_gas = false;
static bool aol_honda_bosch_long = false;
// Legacy and source-bound Honda owners are mutually exclusive. Both require
// the same physical MAIN timestamp, so retain a single storage location.
#define aol_honda_main_ts honda_stock_aol_main_ts
#define AOL_HONDA_MAIN_TIMEOUT_US 300000U

static void aol_honda_reset(void) {
  aol_honda_bosch_long = false;
  aol_honda_main_ts = 0U;
}

static uint8_t aol_honda_request_mask(void) {
  return (safety.heartbeat_engaged && !safety.relay_malfunction && !safety.safety_rx_checks_invalid &&
          (safety_get_ts_elapsed(microsecond_timer_get(), safety.aol_host_request_ts) <= AOL_HOST_REQUEST_TIMEOUT_US)) ?
         safety.aol_host_axis_mask : 0U;
}

static uint8_t aol_honda_permission_mask(void) {
  const bool main_current = safety.acc_main_on &&
    (safety_get_ts_elapsed(microsecond_timer_get(), aol_honda_main_ts) <= AOL_HONDA_MAIN_TIMEOUT_US);
  uint8_t permission = 0U;
  if (main_current && aol_rx_healthy()) {
    const uint8_t request = aol_get_request_mask();
    permission = request & 0x1U;
    if (safety.controls_allowed && ((request & 0x2U) != 0U)) {
      permission |= 0x2U;
    }
  }
  return permission;
}

static unsigned int honda_get_pt_bus(void) {
  return ((safety_setup.honda_hw == HONDA_BOSCH) && !safety_setup.honda_bosch_radarless && !safety_setup.honda_bosch_canfd) ? 1U : 0U;
}

static uint32_t honda_get_checksum(const CANPacket_t *msg) {
  int checksum_byte = GET_LEN(msg) - 1U;
  return (uint8_t)(msg->data[checksum_byte]) & 0xFU;
}

static uint32_t honda_compute_checksum(const CANPacket_t *msg) {
  int len = GET_LEN(msg);
  uint8_t checksum = 0U;
  unsigned int addr = msg->addr;
  while (addr > 0U) {
    checksum += (uint8_t)(addr & 0xFU); addr >>= 4;
  }
  for (int j = 0; j < len; j++) {
    uint8_t byte = msg->data[j];
    checksum += (uint8_t)(byte & 0xFU) + (byte >> 4U);
    if (j == (len - 1)) {
      checksum -= (byte & 0xFU);  // remove checksum in message
    }
  }
  return (uint8_t)((8U - checksum) & 0xFU);
}

static uint8_t honda_get_counter(const CANPacket_t *msg) {
  int counter_byte = GET_LEN(msg) - 1U;
  return (msg->data[counter_byte] >> 4U) & 0x3U;
}

// The Accord angle-loop EPS firmware (39990-TVA,A16x) exists only on classic Bosch. On it a 0xE4 frame with
// STEER_CONTROL_ARM == 2 carries an angle setpoint in bytes 0-1 (-0.1 deg); the EPS runs its angle lane on no other
// frame, and the stock camera only ever sends 0 or 1 there.
static bool honda_angle_setpoint_capable(void) {
  return (safety_setup.honda_hw == HONDA_BOSCH) && honda_accord_angle;
}

// Wheel angle for the angle setpoint check: where a request may start from, and what a request-off frame may hold.
// STEERING_SENSORS is not a required RX check on Honda, so it arrives here, and its checksum is verified here.
static void honda_optional_rx_hook(const CANPacket_t *msg) {
  if (honda_angle_setpoint_capable() && msg_matches(msg, 0x14AU, honda_get_pt_bus(), 8U) &&
      (honda_get_checksum(msg) == honda_compute_checksum(msg))) {
    // STEER_ANGLE, -0.1 deg: the same units and sign as the 0xE4 setpoint
    update_sample(&safety.angle_meas, to_signed((msg->data[0] << 8) | msg->data[1], 16));
  }
}

static void honda_rx_hook(const CANPacket_t *msg) {
  const bool pcm_cruise = ((safety_setup.honda_hw == HONDA_BOSCH) && !safety_setup.honda_bosch_long) || ((safety_setup.honda_hw == HONDA_NIDEC) && !honda_interceptor);
  unsigned int pt_bus = honda_get_pt_bus();
  bool normal_engagement = false;

  // sample speed
  if (msg->addr == 0x158U) {
    safety.vehicle_moving = msg->data[0] | msg->data[1];
  }

  // speed for the angle setpoint check (Accord angle-loop EPS)
  if (honda_angle_setpoint_capable()) {
    if (msg_matches(msg, 0x158U, pt_bus)) {
      // ENGINE_DATA XMISSION_SPEED, 0.01 kph
      UPDATE_VEHICLE_SPEED(((msg->data[0] << 8) | msg->data[1]) * 0.01 * KPH_TO_MS);
    }
  }

  // check ACC main state
  // 0x326 for all Bosch and some Nidec, 0x1A6 for some Nidec
  if ((!aol_honda_bosch_long && ((msg->addr == 0x326U) || (msg->addr == 0x1A6U))) ||
      (aol_honda_bosch_long && msg_matches(msg, 0x326U, pt_bus, 8U))) {
    safety.acc_main_on = GET_BIT(msg, ((msg->addr == 0x326U) ? 28U : 47U));
    if (aol_honda_bosch_long && (msg->addr == 0x326U)) {
      aol_honda_main_ts = microsecond_timer_get();
    }
    if (!safety.acc_main_on) {
      safety.controls_allowed = false;
      aol_set_host_request(0U);
    }
  }

  // enter controls when PCM enters cruise state
  if (pcm_cruise && (msg->addr == 0x17CU)) {
    const bool cruise_engaged = GET_BIT(msg, 38U);
    // engage on rising edge
    if (cruise_engaged && !safety.cruise_engaged_prev) {
      normal_engagement = !safety.controls_allowed;
      enter_controls();
    }

    // Since some Nidec cars can brake down to 0 after the PCM disengages,
    // we don't disengage when the PCM does.
    if (!cruise_engaged && (safety_setup.honda_hw != HONDA_NIDEC)) {
      safety.controls_allowed = false;
    }
    safety.cruise_engaged_prev = cruise_engaged;
  }

  // state machine to enter and exit controls for button enabling
  // 0x1A6 for the ILX, 0x296 for the Civic Touring
  if ((!aol_honda_bosch_long && (msg_matches(msg, 0x1A6U, pt_bus) || msg_matches(msg, 0x296U, pt_bus))) ||
      (aol_honda_bosch_long && msg_matches(msg, 0x296U, pt_bus, 4U))) {
    if ((honda_mvl_stock || honda_mvl_long) && msg_matches(msg, 0x296U, pt_bus, 4U) && (honda_mvl_buttons_fresh > 0U)) {
      honda_mvl_buttons_fresh--;
    }
    int button = (msg->data[0] & 0xE0U) >> 5;

    // enter controls on the falling edge of set or resume
    bool set = (button != HONDA_BTN_SET) && (safety.cruise_button_prev == HONDA_BTN_SET);
    bool res = (button != HONDA_BTN_RESUME) && (safety.cruise_button_prev == HONDA_BTN_RESUME);
    if (safety.acc_main_on && !pcm_cruise && (set || res)) {
      // A rejected RESUME can leave controls_allowed set after its pending AOL grant expires.
      // A fresh button edge while the host is idle still needs its own acknowledgement.
      normal_engagement = !safety.controls_allowed || (!safety.heartbeat_engaged && (safety.aol_host_axis_mask == 0U));
      enter_controls();
    }

    // exit controls once main or cancel are pressed
    if ((button == HONDA_BTN_MAIN) || (button == HONDA_BTN_CANCEL)) {
      safety.controls_allowed = false;
      if ((button == HONDA_BTN_CANCEL) && honda_stock_aol_flag(HONDA_STOCK_ENABLED)) {
        // Retain only the existing lateral request without renewing its deadline.
        safety.aol_host_axis_mask &= 1U;
      } else {
        aol_set_host_request(0U);
      }
    }
    safety.cruise_button_prev = button;
  }

  // user brake signal on 0x17C reports applied brake from computer brake on accord
  // and crv, which prevents the usual brake safety from working correctly. these
  // cars have a signal on 0x1BE which only detects user's brake being applied so
  // in these cases, this is used instead.
  // most hondas: 0x17C
  // accord, crv: 0x1BE
  if (safety_setup.honda_alt_brake_msg) {
    if (msg->addr == 0x1BEU) {
      safety.brake_pressed = GET_BIT(msg, 4U);
    }
  } else {
    if (msg->addr == 0x17CU) {
      // also if brake switch is 1 for two CAN frames, as brake pressed is delayed
      const bool brake_switch = GET_BIT(msg, 32U);
      safety.brake_pressed = (GET_BIT(msg, 53U)) || (brake_switch && safety.honda_brake_switch_prev);
      safety.honda_brake_switch_prev = brake_switch;
    }
  }

  honda_interceptor_rx(msg);
  if (!honda_interceptor && (msg->addr == 0x17CU)) {
    safety.gas_pressed = msg->data[0] != 0U;
  }

  // disable stock Honda AEB in alternative experience
  if (!(safety.alternative_experience & ALT_EXP_DISABLE_STOCK_AEB)) {
    if (msg_matches(msg, 0x1FAU, 2U)) {
      bool honda_stock_aeb = GET_BIT(msg, 29U);
      int honda_stock_brake = honda_brake_value(msg, honda_hybrid_brake);

      // Forward AEB when stock braking is higher than openpilot braking
      // only stop forwarding when AEB event is over
      if (!honda_stock_aeb) {
        safety.honda_fwd_brake = false;
      } else if (honda_stock_brake >= safety.honda_brake) {
        safety.honda_fwd_brake = true;
      } else {
        // Leave Honda forward brake as is
      }
    }
  }
  honda_stock_aol_rx(msg, pt_bus, normal_engagement);
}

static bool honda_tx_hook(const CANPacket_t *msg) {
  const LongitudinalLimits HONDA_BOSCH_LONG_LIMITS = {
    // accel is used for brakes. Accord 11G alpha long: its controller's own cap, BOSCH_ACCEL_MAX (2.0 m/s^2)
    .max_accel = honda_mvl_long ? 200 : 350,
    .min_accel = -350,

    .max_gas = honda_rdx_high_gas ? 2200 : 2000,
    .inactive_gas = -30000,
  };

  const LongitudinalLimits HONDA_NIDEC_LONG_LIMITS = {
    .max_gas = 198,  // 0xc6
    .max_brake = 255,

    .inactive_speed = 0,
  };

  bool tx = true;

  if ((msg->addr == 0x6CD5554U) || (msg->addr == 0x6CD5557U) || (msg->addr == 0xF31AA54U)) {
    tx = (GET_LEN(msg) == 8U) && (honda_get_checksum(msg) == ((honda_compute_checksum(msg) + 10U) & 0xFU));
  }

  unsigned int bus_pt = honda_get_pt_bus();
  unsigned int bus_buttons = (safety_setup.honda_bosch_radarless) ? 2U : bus_pt;  // the camera controls ACC on radarless Bosch cars

  // ACC_HUD: safety check (nidec w/o pedal)
  if (msg_matches(msg, 0x30CU, bus_pt)) {
    int pcm_speed = (msg->data[0] << 8) | msg->data[1];
    int pcm_gas = msg->data[2];

    bool violation = false;
    violation |= longitudinal_speed_checks(pcm_speed, HONDA_NIDEC_LONG_LIMITS);
    violation |= longitudinal_gas_checks(pcm_gas, HONDA_NIDEC_LONG_LIMITS);
    if (violation) {
      tx = false;
    }
  }

  // BRAKE: safety check (nidec)
  if (msg_matches(msg, 0x1FAU, bus_pt)) {
    int brake = honda_brake_value(msg, honda_hybrid_brake);
    bool hybrid_pump = GET_BIT(msg, 11U);
    if ((honda_brake_value(msg, !honda_hybrid_brake) != 0) ||
        (hybrid_pump != (honda_hybrid_brake && (brake > 0))) ||
        (honda_hybrid_brake && (GET_BIT(msg, 8U) || (GET_BIT(msg, 16U) != (brake > 0)))) ||
        longitudinal_brake_checks(brake, HONDA_NIDEC_LONG_LIMITS)) {
      tx = false;
    }
    if (safety.honda_fwd_brake) {
      tx = false;
    }

    // AEB: block all actuation. stock AEB messages are forwarded from the camera instead
    bool aeb_req = GET_BIT(msg, 29U);  // AEB_REQ_1
    int aeb_req_2 = msg->data[3] & 0x7U;  // AEB_REQ_2
    int aeb_status = msg->data[5] & 0x3U;  // AEB_STATUS
    if (aeb_req || (aeb_req_2 != 0) || (aeb_status != 0)) {
      tx = false;
    }
    if (tx) {
      safety.honda_brake = brake;
    }
  }

  // BRAKE/GAS: safety check (bosch)
  if (msg_matches(msg, 0x1DFU, bus_pt)) {
    int accel = (msg->data[3] << 3) | ((msg->data[4] >> 5) & 0x7U);
    accel = to_signed(accel, 11);

    int gas = (msg->data[0] << 8) | msg->data[1];
    gas = to_signed(gas, 16);

    bool violation = false;
    violation |= longitudinal_accel_checks(accel, HONDA_BOSCH_LONG_LIMITS);
    violation |= longitudinal_gas_checks(gas, HONDA_BOSCH_LONG_LIMITS);

    // AEB: block all actuation
    violation |= GET_BIT(msg, 33U);  // AEB_STATUS
    violation |= GET_BIT(msg, 43U);  // AEB_PREPARE
    violation |= GET_BIT(msg, 47U);  // AEB_BRAKING
    violation |= (msg->data[5] & 0x70U) != 0U;  // other bits of the 4-bit field topped by AEB_BRAKING, set by stock AEB
    if (violation) {
      tx = false;
    }
  }

  // ACCEL: safety check (radarless)
  if (msg_matches(msg, 0x1C8U, bus_pt)) {
    int accel = (msg->data[0] << 4) | (msg->data[1] >> 4);
    accel = to_signed(accel, 12);

    bool violation = false;
    violation |= longitudinal_accel_checks(accel, HONDA_BOSCH_LONG_LIMITS);

    // AEB: block all actuation
    violation |= GET_BIT(msg, 33U);  // AEB_STATUS
    violation |= GET_BIT(msg, 43U);  // AEB_PREPARE
    violation |= GET_BIT(msg, 47U);  // AEB_BRAKING
    if (violation) {
      tx = false;
    }
  }

  // STEER: safety check
  if ((msg->addr == 0xE4U) || (msg->addr == 0x194U)) {
    if (!lateral_controls_allowed()) {
      bool steer_applied = msg->data[0] | msg->data[1];
      if (steer_applied) {
        tx = false;
      }
    }
  }

  // STEER: angle setpoint frames (STEER_CONTROL_ARM == 2, Accord angle-loop EPS) must stay inside the lateral
  // acceleration and jerk limits, checked with the vehicle model on the value as sent
  if ((msg->addr == 0xE4U) && (((msg->data[2] >> 2) & 0x3U) == 2U)) {
    const AngleSteeringLimits HONDA_ACCORD_ANGLE_LIMITS = {
      .max_angle = 4000,  // 400 deg, the EPS clamps its setpoint just above this
      .angle_deg_to_can = 10,
      .frequency = 100U,
    };

    // NOTE: HONDA_ACCORD, must match openpilot's VehicleModel
    const AngleSteeringParams HONDA_ACCORD_ANGLE_PARAMS = {
      .slip_factor = -0.0006999872680281922,  // calc_slip_factor(VM)
      .steer_ratio = 16.33,
      .wheelbase = 2.83,
    };

    const int desired_angle = to_signed((msg->data[0] << 8) | msg->data[1], 16);
    const bool steer_req = GET_BIT(msg, 23U);  // STEER_TORQUE_REQUEST

    bool violation = !honda_angle_setpoint_capable();
    if (!violation) {
      if (!steer_req && (desired_angle == 0)) {
        // request off with a zero field: nothing is commanded, the next request starts from the wheel
        safety.desired_angle_last = SAFETY_CLAMP(safety.angle_meas.values[0], -HONDA_ACCORD_ANGLE_LIMITS.max_angle, HONDA_ACCORD_ANGLE_LIMITS.max_angle);
      } else {
        violation |= steer_angle_cmd_checks_vm(desired_angle, steer_req, HONDA_ACCORD_ANGLE_LIMITS, HONDA_ACCORD_ANGLE_PARAMS);
        violation |= safety_max_limit_check(desired_angle, HONDA_ACCORD_ANGLE_LIMITS.max_angle, -HONDA_ACCORD_ANGLE_LIMITS.max_angle);
      }
    }
    if (violation) {
      tx = false;
    }
  }

  // Bosch supplemental control check
  if (msg->addr == 0xE5U) {
    if ((GET_BYTES_64_LE(msg, 0, 8) & 0x00FFFFFFFFFFFFFFULL) != 0x0000000010800004ULL) {
      tx = false;
    }
  }

  // FORCE CANCEL: safety check only relevant when spamming the cancel button in Bosch HW
  // ensuring that only the cancel button press is sent (VAL 2) when controls are off.
  // This avoids unintended engagements while still allowing resume spam
  if ((msg_matches(msg, 0x296U, bus_buttons) || ((honda_mvl_stock || honda_mvl_long) && msg_matches(msg, 0x296U, 2U, 4U))) &&
      !safety.controls_allowed) {
    if (((msg->data[0] >> 5) & 0x7U) != 2U) {
      tx = false;
    }
  }

  // Only tester present ("\x02\x3E\x80\x00\x00\x00\x00\x00") allowed on diagnostics address
  // Accord 11G long: the radar is silenced from CarController once the relay is open (silencing it from
  // CarInterface.init() under ELM327 raced the safety-mode switch and the brake module latched CRUISE_FAULT),
  // so exactly the extended-session request and the suppressed-response CommunicationControl disableRxAndTx
  // are also allowed, on bus 0 only. The matching enable stays blocked.
  if (msg->addr == 0x18DAB0F1U) {
    const uint64_t diag = GET_BYTES_64_LE(msg, 0, 8);
    bool allowed = diag == 0x0000000000803E02ULL;
    if (honda_mvl_long && (msg->bus == 0U)) {
      allowed = allowed || (diag == 0x0000000000031002ULL);  // 02 10 03: extended diagnostic session
      allowed = allowed || (diag == 0x0000000003832803ULL);  // 03 28 83 03: CommunicationControl disable rx/tx
    }
    if (!allowed) {
      tx = false;
    }
  }

  if (msg->addr == 0x200U) {
    tx = tx && honda_interceptor_tx(msg);
  }

  if (tx && (honda_mvl_stock || honda_mvl_long) && msg_matches(msg, 0x296U, 2U, 4U)) {
    honda_mvl_buttons_fresh = 10U;
  }
  return tx;
}

static safety_config honda_nidec_init(uint16_t param) {
  honda_mvl_stock = false;
  honda_mvl_long = false;
  honda_mvl_buttons_fresh = 0U;
  // 0x1FA is dynamically forwarded based on stock AEB
  // 0xE4 is steering on all cars except CRV and RDX, 0x194 for CRV and RDX,
  // 0x1FA is brake control, 0x30C is acc hud, 0x33D is lkas hud
  static const CanMsg HONDA_N_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x194, 0, 4, .check_relay = true},
    {0x1FA, 0, 8, .check_relay = false},
    {0x30C, 0, 8, .check_relay = true},
    {0x33D, 0, 5, .check_relay = true},
  };

  static const CanMsg HONDA_N_INTERCEPTOR_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x194, 0, 4, .check_relay = true},
    {0x1FA, 0, 8, .check_relay = false},
    {0x30C, 0, 8, .check_relay = true},
    {0x33D, 0, 5, .check_relay = true},
    {0x200, 0, 6, .check_relay = false},
  };
  static const RxCheck interceptor_source = {
    .msg = {{0x201, 0, 6, 50U, .ignore_checksum = true,
             .ignore_counter = true, .ignore_quality_flag = true}, {0}, {0}},
  };
  honda_hybrid_brake = (param == 64U) || (param == 96U) || ((safety.alternative_experience == 32) && (param == 608U));
  honda_interceptor_reset((param == 32U) || (param == 36U) || (param == 96U) ||
    ((safety.alternative_experience == 32) && ((param == 544U) || (param == 548U) || (param == 608U) || (param == 804U))));
  const uint16_t HONDA_PARAM_NIDEC_ALT = 4;

  safety_setup.honda_hw = HONDA_NIDEC;
  honda_accord_angle = false;
  safety.honda_brake = 0;
  safety.honda_brake_switch_prev = false;
  safety.honda_fwd_brake = false;
  safety_setup.honda_alt_brake_msg = false;
  safety_setup.honda_bosch_long = false;
  safety_setup.honda_bosch_radarless = false;
  safety_setup.honda_bosch_canfd = false;
  honda_rdx_high_gas = false;

  safety_config ret = {0};

  bool enable_nidec_alt = GET_FLAG(param, HONDA_PARAM_NIDEC_ALT);

  if (enable_nidec_alt) {
    // For Nidecs with main on signal on an alternate msg (missing 0x326)
    static const RxCheck honda_nidec_alt_rx_checks[] = {
      HONDA_COMMON_NO_SCM_FEEDBACK_RX_CHECKS(0)
      {.msg = {{0x1FA, 2, 8, 50U, .max_counter = 3U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  // BRAKE_COMMAND
    };

    _Static_assert((sizeof(honda_nidec_alt_rx_checks) / sizeof(honda_nidec_alt_rx_checks[0])) <= 5U, "Honda baseline RX capacity");
    ret = honda_copy_rx(honda_nidec_alt_rx_checks, sizeof(honda_nidec_alt_rx_checks) / sizeof(honda_nidec_alt_rx_checks[0]), ret);
  } else {
    // Nidec includes BRAKE_COMMAND
    static const RxCheck honda_nidec_common_rx_checks[] = {
      HONDA_COMMON_RX_CHECKS(0)
      {.msg = {{0x1FA, 2, 8, 50U, .max_counter = 3U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  // BRAKE_COMMAND
    };

    _Static_assert((sizeof(honda_nidec_common_rx_checks) / sizeof(honda_nidec_common_rx_checks[0])) <= 5U, "Honda baseline RX capacity");
    ret = honda_copy_rx(honda_nidec_common_rx_checks, sizeof(honda_nidec_common_rx_checks) / sizeof(honda_nidec_common_rx_checks[0]), ret);
  }

  if (honda_interceptor && (ret.rx_checks_len < 7)) {
    honda_rx_workspace[ret.rx_checks_len] = interceptor_source;
    ret.rx_checks_len++;
    SET_TX_MSGS(HONDA_N_INTERCEPTOR_TX_MSGS, ret);
  } else {
    SET_TX_MSGS(HONDA_N_TX_MSGS, ret);
  }
  ret = honda_stock_aol_configure(param, true, enable_nidec_alt, 0U, ret);

  return ret;
}

static safety_config honda_bosch_init(uint16_t requested_param) {
  // Apply the Accord flag only to the classic Bosch base configurations the host can select.
  const uint16_t param = (uint16_t)(requested_param & ~HONDA_PARAM_ACCORD_ANGLE);
  bool accord_base = (param == 0U) || (param == 1U);
#ifdef ALLOW_DEBUG
  accord_base = accord_base || (param == 2U) || (param == 3U) || (param == 2082U) || (param == 2083U);
#endif
  honda_accord_angle = GET_FLAG(requested_param, HONDA_PARAM_ACCORD_ANGLE) && accord_base;
  honda_mvl_stock = ((param == 80U) || (param == 81U)) && ((safety.alternative_experience == 0) || (safety.alternative_experience == 32));
  honda_mvl_buttons_fresh = 0U;
  honda_hybrid_brake = false;
  honda_interceptor_reset(false);
  // Bosch
  static const CanMsg HONDA_BOSCH_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0xE5, 0, 8, .check_relay = true},
    {0x296, 1, 4, .check_relay = false},
    {0x33D, 0, 5, .check_relay = true},
    {0x33D, 0, 8, .check_relay = true},
    {0x33DA, 0, 5, .check_relay = true},
    {0x33DB, 0, 8, .check_relay = true},
  };

  // Bosch w/ gas and brakes
  static const CanMsg HONDA_BOSCH_LONG_TX_MSGS[] = {
    {0xE4, 1, 5, .check_relay = true},
    {0x1DF, 1, 8, .check_relay = true},
    {0x1EF, 1, 8, .check_relay = false},
    {0x1FA, 1, 8, .check_relay = false},
    {0x30C, 1, 8, .check_relay = false},
    {0x33D, 1, 5, .check_relay = true},
    {0x33D, 1, 8, .check_relay = true},
    {0x33DA, 1, 5, .check_relay = true},
    {0x33DB, 1, 8, .check_relay = true},
    {0x39F, 1, 8, .check_relay = false},
    {0x18DAB0F1, 1, 8, .check_relay = false},
  };

  static const CanMsg HONDA_MVL_STOCK_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x296, 0, 4, .check_relay = false},
    {0x296, 2, 4, .check_relay = false},
    {0x33D, 0, 8, .check_relay = true},
  };

  // Bosch radarless
  static const CanMsg HONDA_RADARLESS_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x296, 2, 4, .check_relay = false},
    {0x33D, 0, 8, .check_relay = true},
  };

  // Bosch radarless w/ gas and brakes
  static const CanMsg HONDA_RADARLESS_LONG_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x33D, 0, 8, .check_relay = true},
    {0x1C8, 0, 8, .check_relay = true},
    {0x30C, 0, 8, .check_relay = true},
  };

#ifdef ALLOW_DEBUG
  static const CanMsg HONDA_RADARLESS_LONG_CLUSTER_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x33D, 0, 8, .check_relay = true},
    {0x1C8, 0, 8, .check_relay = true},
    {0x30C, 0, 8, .check_relay = true},
    {0x6CD5554, 0, 8, .check_relay = true},
    {0x6CD5557, 0, 8, .check_relay = true},
    {0xF31AA54, 0, 8, .check_relay = true},
  };
#endif

  static const CanMsg HONDA_CANFD_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x296, 0, 4, .check_relay = false},
    {0x33D, 0, 8, .check_relay = true},
  };

  // Accord 11G CAN FD w/ gas and brakes. The disabled radar's look-alikes (RADAR_HUD_CANFD 0x310, LANE_PATH
  // 0x6CD5558, HUD_OBJECTS 0x6CD5559, RADAR_LEAD2 0xF31AA52, RADAR_LEAD 0xF31AA5C, BOSCH_SUPPLEMENTAL_CANFD
  // 0x1A45AA4E) are consumed by both the powertrain (bus 0) and the camera behind the relay (bus 2), and
  // openpilot's own TX is not forwarded across the open relay, so they are allowed on both buses.
  // 0x296 on bus 2: openpilot takes over SCM_BUTTONS towards the camera to auto-disable stock LKAS.
  static const CanMsg HONDA_CANFD_LONG_TX_MSGS[] = {
    {0xE4, 0, 5, .check_relay = true},
    {0x1DF, 0, 8, .check_relay = true},
    {0x1EF, 0, 8, .check_relay = false},
    {0x30C, 0, 8, .check_relay = false},
    {0x33D, 0, 8, .check_relay = true},
    {0x296, 2, 4, .check_relay = false},
    {0x18DAB0F1, 0, 8, .check_relay = false},
    {0x310, 0, 8, .check_relay = false},
    {0x6CD5558, 0, 8, .check_relay = true},
    {0x6CD5559, 0, 8, .check_relay = false},
    {0xF31AA52, 0, 8, .check_relay = false},
    {0xF31AA5C, 0, 8, .check_relay = true},
    {0x1A45AA4E, 0, 8, .check_relay = false},
    {0x310, 2, 8, .check_relay = false},
    {0x6CD5558, 2, 8, .check_relay = true},
    {0x6CD5559, 2, 8, .check_relay = false},
    {0xF31AA52, 2, 8, .check_relay = false},
    {0xF31AA5C, 2, 8, .check_relay = true},
    {0x1A45AA4E, 2, 8, .check_relay = false},
  };

  const uint16_t HONDA_PARAM_ALT_BRAKE = 1;
  const uint16_t HONDA_PARAM_RADARLESS = 8;
  const uint16_t HONDA_PARAM_BOSCH_CANFD = 16;

  // Bosch radarless has the powertrain bus on bus 0
  static const RxCheck honda_bosch_pt0_rx_checks[] = {
    HONDA_COMMON_RX_CHECKS(0)
  };

  static const RxCheck honda_bosch_pt0_alt_brake_rx_checks[] = {
    HONDA_COMMON_RX_CHECKS(0)
    HONDA_ALT_BRAKE_ADDR_CHECK(0)
  };

  // Bosch has powertrain on bus 1, verified 0x1A6 does not exist
  static const RxCheck honda_bosch_pt1_rx_checks[] = {
    HONDA_COMMON_RX_CHECKS(1)
  };

  static const RxCheck honda_bosch_pt1_alt_brake_rx_checks[] = {
    HONDA_COMMON_RX_CHECKS(1)
    HONDA_ALT_BRAKE_ADDR_CHECK(1)
  };

  safety_setup.honda_hw = HONDA_BOSCH;
  safety.honda_brake_switch_prev = false;
  safety_setup.honda_bosch_radarless = GET_FLAG(param, HONDA_PARAM_RADARLESS);
  safety_setup.honda_bosch_canfd = GET_FLAG(param, HONDA_PARAM_BOSCH_CANFD);
  // Checking for alternate brake override from safety parameter
  safety_setup.honda_alt_brake_msg = GET_FLAG(param, HONDA_PARAM_ALT_BRAKE);
  honda_rdx_high_gas = false;
  honda_mvl_long = false;

  // radar disabled so allow gas/brakes
#ifdef ALLOW_DEBUG
  const uint16_t HONDA_PARAM_BOSCH_LONG = 2;
  safety_setup.honda_bosch_long = GET_FLAG(param, HONDA_PARAM_BOSCH_LONG);
  honda_rdx_high_gas = (param == 131U) || (param == 163U) || (param == 2211U);
  aol_honda_bosch_long = safety_setup.honda_bosch_long && ((param == 34U) || (param == 35U) || (param == 163U));
  // CAN FD (16) | MVL (64) | BOSCH_LONG (2), optionally | ALT_BRAKE (1): no other bits. With Always On Lateral
  // (alternative experience 32) also | AOL_BOSCH_LONG (32): 114/115, handled by the stock AOL module like 80/81.
  honda_mvl_long = safety_setup.honda_bosch_long && safety_setup.honda_bosch_canfd && ((param == 82U) || (param == 83U) ||
    (((param == 114U) || (param == 115U)) && (safety.alternative_experience == 32)));
#endif
  if (aol_honda_bosch_long) {
    static const AolSafetyPolicy aol_honda_policy = {
      .reset = aol_honda_reset,
      .host_request = NULL,
      .request_mask = aol_honda_request_mask,
      .permission_mask = aol_honda_permission_mask,
      .rx_invalid = NULL,
    };
    aol_policy = &aol_honda_policy;
  }

  safety_config ret = {0};
  if (safety_setup.honda_bosch_radarless || safety_setup.honda_bosch_canfd) {
    if (safety_setup.honda_alt_brake_msg) {
      _Static_assert((sizeof(honda_bosch_pt0_alt_brake_rx_checks) / sizeof(honda_bosch_pt0_alt_brake_rx_checks[0])) <= 5U, "Honda baseline RX capacity");
    ret = honda_copy_rx(honda_bosch_pt0_alt_brake_rx_checks, sizeof(honda_bosch_pt0_alt_brake_rx_checks) / sizeof(honda_bosch_pt0_alt_brake_rx_checks[0]), ret);
    } else {
      _Static_assert((sizeof(honda_bosch_pt0_rx_checks) / sizeof(honda_bosch_pt0_rx_checks[0])) <= 5U, "Honda baseline RX capacity");
    ret = honda_copy_rx(honda_bosch_pt0_rx_checks, sizeof(honda_bosch_pt0_rx_checks) / sizeof(honda_bosch_pt0_rx_checks[0]), ret);
    }
  } else {
   if (safety_setup.honda_alt_brake_msg) {
     _Static_assert((sizeof(honda_bosch_pt1_alt_brake_rx_checks) / sizeof(honda_bosch_pt1_alt_brake_rx_checks[0])) <= 5U, "Honda baseline RX capacity");
    ret = honda_copy_rx(honda_bosch_pt1_alt_brake_rx_checks, sizeof(honda_bosch_pt1_alt_brake_rx_checks) / sizeof(honda_bosch_pt1_alt_brake_rx_checks[0]), ret);
   } else {
     _Static_assert((sizeof(honda_bosch_pt1_rx_checks) / sizeof(honda_bosch_pt1_rx_checks[0])) <= 5U, "Honda baseline RX capacity");
    ret = honda_copy_rx(honda_bosch_pt1_rx_checks, sizeof(honda_bosch_pt1_rx_checks) / sizeof(honda_bosch_pt1_rx_checks[0]), ret);
   }
  }

  if (safety_setup.honda_bosch_radarless) {
    if (safety_setup.honda_bosch_long) {
      SET_TX_MSGS(HONDA_RADARLESS_LONG_TX_MSGS, ret);
#ifdef ALLOW_DEBUG
      if ((param == (8192U | 10U)) || (param == (8192U | 11U))) {
        SET_TX_MSGS(HONDA_RADARLESS_LONG_CLUSTER_TX_MSGS, ret);
      }
#endif
    } else {
      SET_TX_MSGS(HONDA_RADARLESS_TX_MSGS, ret);
    }
  } else if (safety_setup.honda_bosch_canfd) {
    if (honda_mvl_stock) {
      SET_TX_MSGS(HONDA_MVL_STOCK_TX_MSGS, ret);
    } else if (honda_mvl_long) {
      SET_TX_MSGS(HONDA_CANFD_LONG_TX_MSGS, ret);
    } else if ((param & 64U) == 0U) {
      SET_TX_MSGS(HONDA_CANFD_TX_MSGS, ret);
    } else {
      ret.tx_msgs = NULL;
      ret.tx_msgs_len = 0;
    }
  } else {
    if (safety_setup.honda_bosch_long) {
      SET_TX_MSGS(HONDA_BOSCH_LONG_TX_MSGS, ret);
    } else {
      SET_TX_MSGS(HONDA_BOSCH_TX_MSGS, ret);
    }
  }
  if (((param & 64U) != 0U) && !honda_mvl_stock && !honda_mvl_long) {
    ret.tx_msgs = NULL;
    ret.tx_msgs_len = 0;
  }
  ret = honda_stock_aol_configure(param, false, false, honda_get_pt_bus(), ret);
  return ret;
}

static bool honda_nidec_fwd_hook(int bus_num, int addr) {
  bool block_msg = false;

  if (bus_num == 2) {
    // forwarded if stock AEB is active
    bool is_brake_msg = addr == 0x1FA;
    block_msg = is_brake_msg && !safety.honda_fwd_brake;
  }

  return block_msg;
}

// A gearbox frame arriving after fingerprinting contradicts the manual Fit profile.
static void honda_nidec_optional_rx_hook(const CANPacket_t *msg) {
  if (honda_stock_aol_flag(HONDA_STOCK_MANUAL) && (msg_matches(msg, 0x191U, 0U, 8U) || msg_matches(msg, 0x1A3U, 0U, 8U))) {
    honda_stock_aol_set_flag(HONDA_STOCK_GEAR_CONFLICT, true);
  }
}

const safety_hooks honda_nidec_hooks = {
  .optional_rx = honda_nidec_optional_rx_hook,
  .init = honda_nidec_init,
  .rx = honda_rx_hook,
  .tx = honda_tx_hook,
  .fwd = honda_nidec_fwd_hook,
  .get_counter = honda_get_counter,
  .get_checksum = honda_get_checksum,
  .compute_checksum = honda_compute_checksum,
};

static bool honda_mvl_stock_fwd_hook(int bus_num, int addr) {
  // While openpilot's SCM_BUTTONS stream to the camera stays fresh, block the stock buttons from forwarding.
  bool block_msg = (honda_mvl_stock || honda_mvl_long) && safety.controls_allowed && (honda_mvl_buttons_fresh > 0U) &&
                   (bus_num == 0) && (addr == 0x296);
  // Accord 11G long: the radar disable handshake happens after the relay is open, so keep the radar's UDS
  // responses off the camera bus (the camera doesn't need them).
  block_msg = block_msg || (honda_mvl_long && (bus_num == 0) && (addr == 0x18DAF1B0));
  return block_msg;
}

const safety_hooks honda_bosch_hooks = {
  .fwd = honda_mvl_stock_fwd_hook,
  .init = honda_bosch_init,
  .rx = honda_rx_hook,
  .optional_rx = honda_optional_rx_hook,
  .tx = honda_tx_hook,
  .get_counter = honda_get_counter,
  .get_checksum = honda_get_checksum,
  .compute_checksum = honda_compute_checksum,
};

#endif  // SAFETY_MODES_HONDA_H
