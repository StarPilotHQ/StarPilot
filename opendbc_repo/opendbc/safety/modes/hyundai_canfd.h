#ifndef SAFETY_MODES_HYUNDAI_CANFD_H
#define SAFETY_MODES_HYUNDAI_CANFD_H

#include "opendbc/safety/declarations.h"
#include "opendbc/safety/modes/hyundai_common.h"
#include "opendbc/safety/modes/hyundai_daw.h"
#include "opendbc/safety/modes/hyundai_canfd_aol.h"
#include "opendbc/safety/modes/hyundai_canfd_angle_aol.h"
#include "hyundai_adas_interceptor_handoff.h"

static HyundaiInterceptorHandoff hyundai_interceptor;
static bool hyundai_interceptor_enabled = false;
static bool hyundai_interceptor_angle = false;
static uint32_t hyundai_interceptor_stock_angle_ts = 0U;
static bool hyundai_interceptor_stock_angle_seen = false;
static bool hyundai_interceptor_stock_esa = false;
static bool hyundai_interceptor_warning = false;
static bool hyundai_interceptor_aeb = false;
static bool hyundai_interceptor_lfa_seen = false;
static bool hyundai_interceptor_fca_seen = false;
static uint32_t hyundai_interceptor_lfa_ts = 0U;
static uint32_t hyundai_interceptor_fca_ts = 0U;
static void stock_ecu_check(bool stock_ecu_detected, bool immediate);
static unsigned int hyundai_canfd_get_lka_addr(void);

static bool hyundai_interceptor_scc_owned = false;
static uint32_t hyundai_interceptor_scc_ecan_ts = 0U;
static uint32_t hyundai_interceptor_scc_acan_ts = 0U;
static uint8_t hyundai_interceptor_scc_samples = 0U;
static bool hyundai_interceptor_scc_inactive = false;
static bool hyundai_interceptor_scc_primed = false;
static bool hyundai_interceptor_park = false;
static uint32_t hyundai_interceptor_gear_ts = 0U;
static uint8_t hyundai_interceptor_camera[32];
static bool hyundai_interceptor_camera_seen = false;
static uint32_t hyundai_interceptor_camera_ts = 0U;
static uint32_t hyundai_interceptor_feedback_ts = 0U;
static bool hyundai_interceptor_feedback_sent = false;
static bool hyundai_interceptor_feedback_pending = false;

typedef struct {
  uint8_t raw[32];
  uint32_t timestamp;
  bool valid;
} HyundaiInterceptorDisplay;

static HyundaiInterceptorDisplay hyundai_interceptor_display[3];

static int hyundai_interceptor_display_index(unsigned int addr) {
  return (addr == 0x161U) ? 0 : ((addr == 0x162U) ? 1 : ((addr == 0x1E0U) ? 2 : -1));
}

static bool hyundai_interceptor_emergency(void) {
  return hyundai_interceptor_warning || hyundai_interceptor_aeb ||
         (hyundai_interceptor_angle && hyundai_interceptor_stock_esa);
}

#define HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(bus) \
  {0x1CF, bus, 8, .check_relay = false},  /* CRUISE_BUTTON */   \

#define HYUNDAI_CANFD_LKA_STEER_MSG_COMMON_TX_MSGS(a_can, e_can) \
  HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(e_can)                        \
  {0x50,  a_can, 16, .check_relay = (a_can) == 0},  /* LKAS */      \
  {0x2A4, a_can, 24, .check_relay = (a_can) == 0},  /* CAM_0x2A4 */ \

#define HYUNDAI_CANFD_LKA_STEER_MSG_ALT_COMMON_TX_MSGS(a_can, e_can) \
  HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(e_can)                        \
  {0x110, a_can, 32, .check_relay = (a_can) == 0},  /* LKAS_ALT */  \
  {0x362, a_can, 32, .check_relay = (a_can) == 0},  /* CAM_0x362 */ \

#define HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(e_can)  \
  {0x12A, e_can, 16, .check_relay = (e_can) == 0},  /* LFA */            \
  {0x1E0, e_can, 16, .check_relay = (e_can) == 0},  /* LFAHDA_CLUSTER */ \

#define HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(e_can, longitudinal) \
  {0x1A0, e_can, 32, .check_relay = (longitudinal)},  /* SCC_CONTROL */ \

// *** Addresses checked in rx hook ***
// EV, ICE, HYBRID: ACCELERATOR (0x35), ACCELERATOR_BRAKE_ALT (0x100), ACCELERATOR_ALT (0x105)
#define HYUNDAI_CANFD_COMMON_RX_CHECKS(pt_bus)                                                                          \
  {.msg = {{0x35, (pt_bus), 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true},                  \
           {0x100, (pt_bus), 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true},                 \
           {0x105, (pt_bus), 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}}},               \
  {.msg = {{0x175, (pt_bus), 24, 50U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \
  {.msg = {{0xa0, (pt_bus), 24, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \
  {.msg = {{0xea, (pt_bus), 24, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \

// Only the three banked angle hybrids bind their observed fuel source exactly.
// Older profiles retain their established alternative-fuel RX definition.
#define HYUNDAI_CANFD_BANKED_ANGLE_RX_CHECKS(pt_bus, fuel_addr)                                                            \
  {.msg = {{(fuel_addr), (pt_bus), 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},             \
  {.msg = {{0x175, (pt_bus), 24, 50U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},                  \
  {.msg = {{0xa0, (pt_bus), 24, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},                  \
  {.msg = {{0xea, (pt_bus), 24, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},                  \

#define HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(pt_bus, fuel_addr)                                                        \
  HYUNDAI_CANFD_BANKED_ANGLE_RX_CHECKS(pt_bus, fuel_addr)                                                                  \
  {.msg = {{0x1cf, (pt_bus), 8, 50U, .ignore_checksum = true, .max_counter = 0xfU, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \

#define HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(pt_bus, fuel_addr)                                                        \
  HYUNDAI_CANFD_BANKED_ANGLE_RX_CHECKS(pt_bus, fuel_addr)                                                                  \
  {.msg = {{0x1aa, (pt_bus), 16, 50U, .ignore_checksum = true, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \

#define HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(pt_bus)                                                                                            \
  HYUNDAI_CANFD_COMMON_RX_CHECKS(pt_bus)                                                                                                       \
  {.msg = {{0x1cf, (pt_bus), 8, 50U, .ignore_checksum = true, .max_counter = 0xfU, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \

#define HYUNDAI_CANFD_ALT_BUTTONS_RX_CHECKS(pt_bus)                                                                                              \
  HYUNDAI_CANFD_COMMON_RX_CHECKS(pt_bus)                                                                                                         \
  {.msg = {{0x1aa, (pt_bus), 16, 50U, .ignore_checksum = true, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \

// SCC_CONTROL (from ADAS unit or camera)
#define HYUNDAI_CANFD_SCC_ADDR_CHECK(scc_bus)                                                                            \
  {.msg = {{0x1a0, (scc_bus), 32, 50U, .max_counter = 0xffU, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \

// Exact stock-SCC Ioniq 5 PE banked angle profile.
#define HYUNDAI_EV6_HDA2_STOCK_PARAM 0x7891U
#define HYUNDAI_EV6_HDA2_VOACC_PARAM 0x7895U
#define HYUNDAI_IONIQ5_PE_STOCK_PARAM 0x5491U
#define HYUNDAI_EV9_STOCK_PARAM 0x5C91U
#define HYUNDAI_EV9_LONG_PARAM 0x5C95U
#define HYUNDAI_IONIQ5_PE_LONG_PARAM 0x5495U
static bool hyundai_canfd_ccnc_ev_long = false;
static bool hyundai_canfd_wind_long = false;
static struct {
  bool enabled;
  bool seen;
  bool neutral;
  bool pending;
  uint8_t counter;
  uint32_t timestamp;
  uint32_t press;
} carnival_main;
static bool hyundai_canfd_pe_long = false;
static uint8_t hyundai_ev9_inactive_accel_count = 0U;
static bool hyundai_angle_aol_enabled = false;
static bool hyundai_ev9_long_aol = false;
static uint8_t hyundai_ev9_long_aol_permission_mask(void);
static bool hyundai_angle_aol_drive = false;
static bool hyundai_angle_aol_eps_fault = false;
static bool hyundai_angle_aol_gear_seen = false;
static uint32_t hyundai_angle_aol_gear_ts = 0U;
static uint8_t hyundai_angle_aol_fault_mask = 2U;
static uint8_t hyundai_angle_aol_permission_mask(void);
static bool hyundai_ordinary_angle_stock = false;
static bool hyundai_ev6_hda2_stock = false;
static bool hyundai_ordinary_angle_drive = false;
static bool hyundai_santa_fe_stock_angle = false;
static bool hyundai_ordinary_angle_eps_fault = false;
static bool hyundai_ordinary_angle_owned = false;
static bool hyundai_ordinary_angle_counter_seen = false;
static uint8_t hyundai_ordinary_angle_counter = 0U;
static uint32_t hyundai_ordinary_angle_accepted_ts = 0U;

static void hyundai_ordinary_angle_release(void) {
  hyundai_ordinary_angle_owned = false;
  hyundai_ordinary_angle_counter_seen = false;
  if (hyundai_ordinary_angle_stock || hyundai_santa_fe_stock_angle || hyundai_angle_aol_enabled) {
    // Match the shared limiter's inactive/violation baseline. Its rate and
    // acceleration envelopes and real-time message budget remain unchanged.
    safety.desired_angle_last = SAFETY_CLAMP(safety.angle_meas.values[0], -3600, 3600);
  }
}

static void hyundai_ordinary_angle_reset(void) {
  hyundai_angle_aol_enabled = false;
  hyundai_ev9_long_aol = false;
  hyundai_angle_aol_drive = false;
  hyundai_angle_aol_eps_fault = false;
  hyundai_angle_aol_gear_seen = false;
  hyundai_angle_aol_gear_ts = 0U;
  hyundai_ordinary_angle_release();
  hyundai_ordinary_angle_stock = false;
  hyundai_ev6_hda2_stock = false;
  hyundai_santa_fe_stock_angle = false;
  hyundai_canfd_ccnc_ev_long = false;
  hyundai_canfd_wind_long = false;
  hyundai_canfd_pe_long = false;
  hyundai_ev9_inactive_accel_count = 0U;
  hyundai_ordinary_angle_drive = false;
  hyundai_ordinary_angle_eps_fault = false;
  hyundai_ordinary_angle_counter_seen = false;
  hyundai_ordinary_angle_counter = 0U;
  hyundai_ordinary_angle_accepted_ts = 0U;
}

static void hyundai_ordinary_angle_host_request(uint8_t mask) {
  if ((mask & 1U) == 0U) {
    hyundai_ordinary_angle_release();
  }
}

static uint8_t hyundai_ordinary_angle_request_mask(void) {
  uint8_t result = 0U;
  if (hyundai_ordinary_angle_stock && safety.heartbeat_engaged && !safety.relay_malfunction && !safety.safety_rx_checks_invalid &&
      (safety_get_ts_elapsed(microsecond_timer_get(), safety.aol_host_request_ts) <= AOL_HOST_REQUEST_TIMEOUT_US)) {
    result = safety.aol_host_axis_mask & 1U;
  } else {
    hyundai_ordinary_angle_release();
  }
  return result;
}

static uint8_t hyundai_ordinary_angle_permission_mask(void) {
  uint8_t result = 0U;
  if (hyundai_angle_aol_enabled) {
    result = hyundai_ev9_long_aol ? (hyundai_ev9_long_aol_permission_mask() & 1U) : hyundai_angle_aol_permission_mask();
    if (result == 0U) {
      hyundai_ordinary_angle_release();
    }
  } else if (aol_rx_healthy() && safety.controls_allowed && safety.vehicle_moving && !hyundai_ordinary_angle_eps_fault &&
             !safety.brake_pressed && !safety.gas_pressed &&
             (hyundai_santa_fe_stock_angle ? (!safety.relay_malfunction && !safety.safety_rx_checks_invalid) :
               (hyundai_ordinary_angle_drive && ((hyundai_ordinary_angle_request_mask() & 1U) != 0U)))) {
    result = 1U;
  } else {
    hyundai_ordinary_angle_release();
  }
  return result;
}

static bool hyundai_ordinary_angle_owner_current(void) {
  if ((hyundai_ordinary_angle_permission_mask() == 0U) || !hyundai_ordinary_angle_owned ||
      (safety_get_ts_elapsed(microsecond_timer_get(), hyundai_ordinary_angle_accepted_ts) > AOL_HOST_REQUEST_TIMEOUT_US)) {
    hyundai_ordinary_angle_release();
  }
  return hyundai_ordinary_angle_owned;
}

static bool hyundai_canfd_fwd_hook(int bus, int addr) {
  bool blocked = false;
  if (hyundai_interceptor_enabled && (bus == 2) && ((unsigned int)addr == hyundai_canfd_get_lka_addr())) {
    const uint32_t now = microsecond_timer_get();
    const bool fresh = hyundai_interceptor_lfa_seen && hyundai_interceptor_fca_seen &&
                      (safety_get_ts_elapsed(now, hyundai_interceptor_lfa_ts) <= 100000U) &&
                      (safety_get_ts_elapsed(now, hyundai_interceptor_fca_ts) <= 100000U);
    blocked = hyundai_interceptor_feedback_sent &&
              (safety_get_ts_elapsed(now, hyundai_interceptor_feedback_ts) <= 30000U) &&
              hyundai_interceptor_permitted(&hyundai_interceptor, now, 100000U, !safety.relay_malfunction, fresh,
                                           hyundai_interceptor_emergency());
  } else if (hyundai_interceptor_angle && (bus == 2) && (addr == 0x362)) {
    blocked = false;
  } else {
    if ((bus == 2) && (((hyundai_ordinary_angle_stock || hyundai_santa_fe_stock_angle) &&
        ((addr == 0x110) || (addr == 0x362))) ||
        (!hyundai_ev9_long_aol && hyundai_angle_aol_enabled && ((addr == 0x50) || (addr == 0x110) || (addr == 0x12A) || (addr == 0xCB) || (addr == 0x2A4) || (addr == 0x362))))) {
      blocked = hyundai_ordinary_angle_owner_current();
    }
    if (hyundai_canfd_ccnc_ev_long) {
      if ((bus == 2) && ((addr == 0x110) || (addr == 0x362))) {
        blocked = hyundai_ev9_long_aol ? (((hyundai_ev9_long_aol_permission_mask() & 1U) != 0U) && hyundai_ordinary_angle_owner_current()) :
                  (safety.controls_allowed && aol_rx_healthy() && safety.vehicle_moving && hyundai_ordinary_angle_drive &&
                   !hyundai_ordinary_angle_eps_fault && !safety.brake_pressed && (!safety.gas_pressed || hyundai_canfd_wind_long));
      }
      // Original EV9 LONG replaces ADAS radar-track forwarding onto ECAN.
      blocked |= !hyundai_canfd_wind_long && (bus == 0) && (addr >= 0x3A5) && (addr <= 0x3C4);
    }
  }
  return blocked;
}

static bool hyundai_canfd_carnival_alt_resume = false;
static bool hyundai_canfd_carnival_source_valid = false;
static bool hyundai_canfd_carnival_previous_valid = false;
static bool hyundai_canfd_carnival_counter_seen = false;
static bool hyundai_canfd_carnival_counter_consumed = false;
static bool hyundai_canfd_angle_steering = false;
static bool hyundai_canfd_angle_observed_adas = false;
static bool hyundai_canfd_ioniq6_long = false;
static bool aol_ioniq6_long = false;
static bool hyundai_stock_torque_aol = false;
static bool aol_optional_release_policy = false;
static bool aol_optional_release_neutral = false;
static uint8_t aol_optional_release_previous = 0U;
static bool aol_optional_release_pending = false;
static bool aol_optional_release_latch = false;
static uint32_t aol_optional_release_ts = 0U;
static bool aol_optional_release_counter_seen = false;
static bool hyundai_torque_aol_cancel_preserves_lateral = false;
static bool hyundai_canfd_torque_ev_long = false;
static bool hyundai_canfd_lkas_damping_100 = false;
static bool aol_ioniq6_lateral_latch = false;
static bool aol_ioniq6_buttons_seen = false;
static bool aol_ioniq6_button_prev = false;
static bool aol_ioniq6_session_started = false;
static bool aol_ioniq6_request_seen = false;
static bool aol_ioniq6_lateral_token_claimed = false;
static uint32_t aol_ioniq6_gesture_ts = 0U;
static bool aol_ioniq6_enable_counter_seen = false;
static bool aol_ioniq6_enable_pending = false;
static int aol_stock_enable_previous = HYUNDAI_BTN_NONE;
static bool aol_ioniq6_enable_neutral = false;
static bool aol_ioniq6_enable_release = false;
static uint32_t aol_ioniq6_enable_release_ts = 0U;
static bool hyundai_canfd_ioniq6_lfa_unpaired = false;
static uint32_t hyundai_canfd_ioniq6_lfa_ts = 0U;
#ifdef ALLOW_DEBUG
static bool hyundai_canfd_gv60_long_param(uint16_t param) {
  return ((param == 0x9015U) || (param == 0x9095U)) && ((unsigned int)safety.alternative_experience == 0U);
}
#endif

static bool hyundai_canfd_gv60_long = false;
static bool hyundai_canfd_gv60_heartbeat_seen = false;
static uint8_t hyundai_canfd_gv60_heartbeat_counter = 0U;
static bool hyundai_canfd_ioniq6_heartbeat_seen = false;
static uint8_t hyundai_canfd_ioniq6_heartbeat_counter = 0U;
static bool hyundai_canfd_ioniq6_bsm_wheel_valid = false;
static bool hyundai_canfd_ioniq6_bsm_wheel_seen = false;
static uint8_t hyundai_canfd_ioniq6_bsm_wheel_counter = 0U;
static uint32_t hyundai_canfd_ioniq6_bsm_wheel_ts = 0U;
static bool hyundai_canfd_ioniq6_corner_valid = false;
static bool hyundai_canfd_ioniq6_corner_counter_seen = false;
static uint8_t hyundai_canfd_ioniq6_corner_counter = 0U;
static uint8_t hyundai_canfd_ioniq6_corner_bits = 0U;
static uint32_t hyundai_canfd_ioniq6_corner_ts = 0U;
static bool hyundai_canfd_ioniq6_lamp_valid = false;
static bool hyundai_canfd_ioniq6_left_lamp = false;
static bool hyundai_canfd_ioniq6_right_lamp = false;
static uint32_t hyundai_canfd_ioniq6_lamp_ts = 0U;
static uint32_t hyundai_canfd_ioniq6_left_lamp_off_ts = 0U;
static uint32_t hyundai_canfd_ioniq6_right_lamp_off_ts = 0U;
static bool hyundai_canfd_ioniq6_bsm_counter_seen = false;
static uint8_t hyundai_canfd_ioniq6_bsm_counter = 0U;
static bool hyundai_canfd_ioniq6_bsm_pair_pending = false;
static uint8_t hyundai_canfd_ioniq6_bsm_pair_counter = 0U;
static uint32_t hyundai_canfd_ioniq6_bsm_pair_ts = 0U;
static uint8_t hyundai_canfd_angle_model = 0U;
static uint8_t hyundai_canfd_carnival_consumed_counter = 0U;
static uint8_t hyundai_canfd_carnival_source[16] = {0};
static uint8_t hyundai_canfd_carnival_previous[16] = {0};

// Standard CRUISE_BUTTONS sources use either 0..14 or 0..15. Only the
// observed terminal rollover may omit 15; repeats and other gaps stay invalid.
static bool hyundai_canfd_button_counter_follows(uint8_t previous, uint8_t current, uint8_t maximum) {
  return (current == (uint8_t)((previous + 1U) & maximum)) ||
         ((maximum == 0xFU) && (previous == 0xEU) && (current == 0U));
}

static void aol_ioniq6_enable_reset(void) {
  aol_ioniq6_enable_counter_seen = false;
  aol_stock_enable_previous = HYUNDAI_BTN_NONE;
  aol_ioniq6_enable_neutral = false;
  aol_ioniq6_enable_pending = false;
  aol_ioniq6_enable_release = false;
}

static void aol_ioniq6_reset(void) {
  aol_ioniq6_long = false;
  hyundai_stock_torque_aol = false;
  aol_ioniq6_enable_reset();
  safety.aol_optional_release_capable = false;
  aol_optional_release_policy = false;
  aol_optional_release_neutral = false;
  aol_optional_release_counter_seen = false;
  aol_optional_release_previous = 0U;
  aol_optional_release_pending = false;
  aol_optional_release_latch = false;

  hyundai_torque_aol_cancel_preserves_lateral = false;
  hyundai_canfd_torque_ev_long = false;
  hyundai_canfd_lkas_damping_100 = false;
  aol_ioniq6_lateral_latch = false;
  aol_ioniq6_buttons_seen = false;
  aol_ioniq6_button_prev = false;
  aol_ioniq6_session_started = false;
  aol_ioniq6_request_seen = false;
  aol_ioniq6_lateral_token_claimed = false;
  aol_ioniq6_gesture_ts = 0U;
}

static void aol_ioniq6_host_request(uint8_t axis_mask) {
  const bool policy = safety.aol_optional_release_capable && ((axis_mask & 0x4U) != 0U);
  if (!policy || !aol_optional_release_policy) {
    aol_optional_release_neutral = false;
    aol_optional_release_counter_seen = false;
    aol_optional_release_previous = 0U;
    aol_optional_release_pending = false;
    aol_optional_release_latch = false;
  }
  aol_optional_release_policy = policy;
  if ((axis_mask & 0x1U) == 0U) {
    aol_optional_release_latch = false;
    aol_optional_release_pending = false;
  }
  if (policy && aol_optional_release_pending && ((axis_mask & 0x1U) != 0U) &&
      safety.heartbeat_engaged && aol_rx_healthy() && !safety.relay_malfunction &&
      (safety_get_ts_elapsed(microsecond_timer_get(), aol_optional_release_ts) <= AOL_HOST_REQUEST_TIMEOUT_US)) {
    aol_optional_release_latch = true;
    aol_optional_release_pending = false;
  }

  if (axis_mask != 0U) {
    aol_ioniq6_request_seen = true;
  }
}

static uint8_t aol_ioniq6_request_mask(void) {
  uint8_t request = 0U;
  const uint32_t now = microsecond_timer_get();
  // A fresh physical gesture may precede the first host request and heartbeat.
  const bool pre_session_expired = aol_ioniq6_lateral_latch && !aol_ioniq6_lateral_token_claimed &&
    (safety_get_ts_elapsed(now, aol_ioniq6_gesture_ts) > AOL_HOST_REQUEST_TIMEOUT_US);
  const bool request_expired = aol_ioniq6_request_seen &&
    (safety_get_ts_elapsed(now, safety.aol_host_request_ts) > AOL_HOST_REQUEST_TIMEOUT_US);
  // An EV9 SET/RES press can straddle expiry of an unclaimed MAIN gesture.
  // Expire the gesture alone. The independent release still needs a fresh
  // counter sequence, controls, heartbeat and both host axes before its deadline.
  const bool ev9_enable_in_progress = hyundai_ev9_long_aol && !hyundai_canfd_pe_long && !hyundai_canfd_wind_long &&
    (aol_ioniq6_enable_pending || aol_ioniq6_enable_release);
  if (ev9_enable_in_progress && pre_session_expired) {
    aol_ioniq6_lateral_latch = false;
  }
  if (safety.relay_malfunction || safety.safety_rx_checks_invalid ||
      (aol_ioniq6_session_started && !safety.heartbeat_engaged) || (pre_session_expired && !ev9_enable_in_progress) || request_expired) {
    aol_ioniq6_lateral_latch = false;
    aol_ioniq6_enable_reset();
    aol_optional_release_policy = false;
    aol_optional_release_neutral = false;
    aol_optional_release_counter_seen = false;
    aol_optional_release_previous = 0U;
    aol_optional_release_pending = false;
    aol_optional_release_latch = false;
    aol_ioniq6_buttons_seen = false;
    aol_ioniq6_button_prev = false;
    aol_ioniq6_session_started = false;
    aol_ioniq6_request_seen = false;
    aol_ioniq6_lateral_token_claimed = false;
    safety.aol_host_axis_mask = 0U;
  } else if (safety.heartbeat_engaged) {
    aol_ioniq6_session_started = true;
    if ((hyundai_stock_torque_aol || hyundai_canfd_ioniq6_long || hyundai_ev9_long_aol ||
         (safety.aol_optional_release_capable && !aol_optional_release_policy)) && safety.controls_allowed && aol_ioniq6_enable_release &&
        ((safety.aol_host_axis_mask & 0x3U) == (hyundai_stock_torque_aol ? 0x1U : 0x3U)) &&
        (safety_get_ts_elapsed(now, aol_ioniq6_enable_release_ts) <= AOL_HOST_REQUEST_TIMEOUT_US)) {
      aol_ioniq6_lateral_latch = true;
      aol_ioniq6_enable_release = false;
    }
    if (((safety.aol_host_axis_mask & 0x1U) != 0U) && aol_ioniq6_lateral_latch) {
      aol_ioniq6_lateral_token_claimed = true;
    }
    request = safety.aol_host_axis_mask;
  } else {
    // A pending physical gesture does not grant a host request before heartbeat.
  }
  return request;
}

static uint8_t aol_ioniq6_permission_mask(void) {
  uint8_t permission = 0U;
  if (!aol_rx_healthy()) {
    aol_ioniq6_lateral_latch = false;
    aol_ioniq6_enable_reset();
    aol_optional_release_policy = false;
    aol_optional_release_neutral = false;
    aol_optional_release_counter_seen = false;
    aol_optional_release_previous = 0U;
    aol_optional_release_pending = false;
    aol_optional_release_latch = false;
    aol_ioniq6_buttons_seen = false;
    aol_ioniq6_button_prev = false;
    aol_ioniq6_session_started = false;
    aol_ioniq6_request_seen = false;
    aol_ioniq6_lateral_token_claimed = false;
    safety.aol_host_axis_mask = 0U;
  } else {
    const uint8_t request = aol_get_request_mask();
    if (((request & 0x1U) != 0U) && (aol_ioniq6_lateral_latch || aol_optional_release_latch || (!hyundai_angle_aol_enabled && safety.controls_allowed))) {
      permission |= 0x1U;
    }
    if (safety_setup.hyundai_longitudinal && ((request & 0x2U) != 0U) && safety.controls_allowed) {
      permission |= 0x2U;
    }
  }
  return permission;
}

static uint8_t hyundai_angle_aol_permission_mask(void) {
  const uint8_t request = aol_ioniq6_permission_mask();
  const bool gear_current = hyundai_angle_aol_gear_seen &&
    (safety_get_ts_elapsed(microsecond_timer_get(), hyundai_angle_aol_gear_ts) <= 100000U);
  return (((request & 1U) != 0U) && gear_current && hyundai_angle_aol_drive && safety.vehicle_moving &&
         !hyundai_angle_aol_eps_fault) ? 1U : 0U;
}

static uint8_t hyundai_ev9_long_aol_permission_mask(void) {
  const uint8_t requested = aol_ioniq6_request_mask();
  const uint8_t permitted = aol_ioniq6_permission_mask();
  uint8_t result = permitted & 2U;
  const bool lateral_authorized = ((permitted & 1U) != 0U) || (safety.controls_allowed && ((requested & 1U) != 0U));
  // Pedals withdraw ordinary control, while a physically armed AOL lease
  // retains lateral only. The original gear, EPS and freshness gates remain.
  const bool pedal_allowed = (aol_ioniq6_lateral_latch || aol_optional_release_latch) || (!safety.brake_pressed && !safety.gas_pressed);
  const bool gear_current = hyundai_angle_aol_gear_seen &&
    (safety_get_ts_elapsed(microsecond_timer_get(), hyundai_angle_aol_gear_ts) <= 100000U);
  if (lateral_authorized && gear_current && hyundai_angle_aol_drive && safety.vehicle_moving &&
      !hyundai_angle_aol_eps_fault && !hyundai_ordinary_angle_eps_fault && pedal_allowed) {
    result |= 1U;
  }
  return result;
}

static void aol_ioniq6_rx_invalid(void) {
  aol_ioniq6_enable_reset();
  aol_optional_release_policy = false;
  aol_optional_release_neutral = false;
  aol_optional_release_counter_seen = false;
  aol_optional_release_previous = 0U;
  aol_optional_release_pending = false;
  aol_optional_release_latch = false;

  aol_ioniq6_lateral_latch = false;
  aol_ioniq6_lateral_token_claimed = false;
  aol_ioniq6_buttons_seen = false;
  aol_ioniq6_button_prev = false;
}

static bool hyundai_canfd_ioniq6_rx_healthy(void) {
  const uint32_t now = microsecond_timer_get();
  bool healthy = (current_safety_config.rx_checks_len > 0) && (current_safety_config.rx_checks != NULL);
  if (healthy) {
    for (int i = 0; i < current_safety_config.rx_checks_len; i++) {
      const RxCheck *check = &current_safety_config.rx_checks[i];
      const RxStatus *status = &safety.rx_status[i];
      healthy = status->msg_seen && !status->lagging && status->valid_checksum &&
                status->valid_quality_flag && (status->wrong_counters < MAX_WRONG_COUNTERS);
      if (healthy) {
        const uint32_t frequency = check->msg[status->index].frequency;
        if (frequency < 10U) {
          healthy = false;
        } else {
          const uint32_t period_limit = 10000000U / frequency;
          const uint32_t max_age = (period_limit > 100000U) ? period_limit : 100000U;
          healthy = safety_get_ts_elapsed(now, status->last_timestamp) <= max_age;
        }
      }
      if (!healthy) {
        break;
      }
    }
  }
  return healthy;
}
static uint32_t hyundai_canfd_carnival_source_ts = 0U;
static uint32_t hyundai_canfd_carnival_previous_ts = 0U;

static unsigned int hyundai_canfd_get_lka_addr(void) {
  return safety_setup.hyundai_canfd_lka_steer_msg_alt ? 0x110U : 0x50U;
}

static uint8_t hyundai_canfd_get_counter(const CANPacket_t *msg) {
  uint8_t ret = 0;
  if (GET_LEN(msg) == 8U) {
    ret = msg->data[1] >> 4;
  } else {
    ret = msg->data[2];
  }
  return ret;
}

static uint8_t hyundai_canfd_button_checksum(const CANPacket_t *msg) {
  uint8_t crc = 0U;
  for (int i = 1; i < 8; i++) {
    crc = crc8_update(crc, msg->data[i], 0x1DU);
  }
  return crc ^ 0x97U;
}

static uint32_t hyundai_canfd_get_checksum(const CANPacket_t *msg) {
  uint32_t chksum = msg->data[0] | (msg->data[1] << 8);
  return chksum;
}

static void hyundai_canfd_ioniq6_optional_rx_hook(const CANPacket_t *msg) {
  const uint32_t now = microsecond_timer_get();
  if (msg->addr == 0x36aU) {
    if ((GET_LEN(msg) == 16U) &&
        (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU)) &&
        ((!hyundai_canfd_ioniq6_corner_counter_seen) || (msg->data[2] != hyundai_canfd_ioniq6_corner_counter))) {
      hyundai_canfd_ioniq6_corner_valid = true;
      hyundai_canfd_ioniq6_corner_counter_seen = true;
      hyundai_canfd_ioniq6_corner_counter = msg->data[2];
      hyundai_canfd_ioniq6_corner_bits = msg->data[3] & 0x18U;
      hyundai_canfd_ioniq6_corner_ts = now;
    } else {
      hyundai_canfd_ioniq6_corner_valid = false;
    }
  } else if ((msg->addr == 0x413U) && (GET_LEN(msg) == 8U)) {
    if (!hyundai_canfd_ioniq6_lamp_valid || safety_get_ts_elapsed(now, hyundai_canfd_ioniq6_lamp_ts) > 1500000U) {
      // A new frame after source loss cannot create a hold from an old true.
      hyundai_canfd_ioniq6_left_lamp = false;
      hyundai_canfd_ioniq6_right_lamp = false;
      hyundai_canfd_ioniq6_left_lamp_off_ts = 0U;
      hyundai_canfd_ioniq6_right_lamp_off_ts = 0U;
    }
    const bool alternate = (msg->data[7] & 0x40U) != 0U;
    const bool left = alternate ? ((msg->data[7] & 0x08U) != 0U) : ((msg->data[2] & 0x10U) != 0U);
    const bool right = alternate ? ((msg->data[7] & 0x20U) != 0U) : ((msg->data[2] & 0x40U) != 0U);
    if (hyundai_canfd_ioniq6_left_lamp && !left) {
      hyundai_canfd_ioniq6_left_lamp_off_ts = now;
    }
    if (hyundai_canfd_ioniq6_right_lamp && !right) {
      hyundai_canfd_ioniq6_right_lamp_off_ts = now;
    }
    if (left) {
      hyundai_canfd_ioniq6_left_lamp_off_ts = 0U;
    }
    if (right) {
      hyundai_canfd_ioniq6_right_lamp_off_ts = 0U;
    }
    hyundai_canfd_ioniq6_left_lamp = left;
    hyundai_canfd_ioniq6_right_lamp = right;
    hyundai_canfd_ioniq6_lamp_valid = true;
    hyundai_canfd_ioniq6_lamp_ts = now;
  } else if (msg->addr == 0x413U) {
    hyundai_canfd_ioniq6_lamp_valid = false;
    hyundai_canfd_ioniq6_left_lamp = false;
    hyundai_canfd_ioniq6_right_lamp = false;
    hyundai_canfd_ioniq6_left_lamp_off_ts = 0U;
    hyundai_canfd_ioniq6_right_lamp_off_ts = 0U;
  } else {
    // No optional Ioniq 6 source update for unrelated addresses.
  }
}

#if defined(ALLOW_DEBUG) && !defined(STM32F4)
static bool hyundai_kona_ccnc_feedback = false;
static bool hyundai_sportage_standby_feedback = false;
typedef struct {
  bool seen;
  uint8_t counter;
  uint32_t ts;
} HyundaiKonaLfaState;

static HyundaiKonaLfaState hyundai_kona_camera;
static HyundaiKonaLfaState hyundai_kona_host;

static bool hyundai_kona_lfa_valid(const CANPacket_t *msg) {
  return !msg->extended && (GET_LEN(msg) == 16U) &&
         (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU));
}

static void hyundai_kona_camera_rx(const CANPacket_t *msg) {
  if (hyundai_kona_ccnc_feedback && (msg->addr == 0x12AU) && (msg->bus == 2U) &&
      msg->fd && hyundai_kona_lfa_valid(msg)) {
    const uint32_t now = microsecond_timer_get();
    const uint8_t delta = (uint8_t)(msg->data[2] - hyundai_kona_camera.counter);
    if (!hyundai_kona_camera.seen || (safety_get_ts_elapsed(now, hyundai_kona_camera.ts) > 50000U) ||
        ((delta > 0U) && (delta <= 127U))) {
      hyundai_kona_camera.seen = true;
      hyundai_kona_camera.counter = msg->data[2];
      hyundai_kona_camera.ts = now;
    }
  }
}

static bool hyundai_kona_button_forward_blocked(const CANPacket_t *msg) {
  return hyundai_kona_ccnc_feedback && (msg->addr == 0x1CFU) && (msg->bus == 0U) &&
         (msg->extended || (GET_LEN(msg) != 8U) ||
          (((msg->data[2] & 0x28U) != 0U) && (msg->data[0] != hyundai_canfd_button_checksum(msg))));
}

static void hyundai_kona_forward_output(const CANPacket_t *msg, CANPacket_t *output, bool *replaced) {
  if (hyundai_kona_ccnc_feedback && (msg->addr == 0x1CFU) && (msg->bus == 0U) && ((msg->data[2] & 0x28U) != 0U)) {
    *output = *msg;
    output->data[2] &= 0xD7U;
    output->data[0] = hyundai_canfd_button_checksum(output);
    *replaced = true;
  }

  const bool sportage_standby = hyundai_sportage_standby_feedback && (msg->addr == 0xEAU) &&
                               (msg->bus == 0U) && (GET_LEN(msg) == 24U) && (msg->data[6] == 0U) &&
                               ((msg->data[5] >> 6U) <= 1U) && !lateral_controls_allowed() && aol_rx_healthy();
  if ((hyundai_kona_ccnc_feedback || sportage_standby) && (msg->addr == 0xEAU) && (msg->bus == 0U) &&
      msg->fd && !msg->extended && (GET_LEN(msg) == 24U) &&
      ((msg->data[3] & 7U) == 0U) && ((msg->data[6] & 0xFCU) == 0U) &&
      ((msg->data[6] & 3U) <= 1U) && (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg))) {
    // The physical EPS frame is still used unchanged by the vehicle and RX safety.
    *output = *msg;
    output->data[6] = 0x04U;
    const uint16_t checksum = hyundai_common_canfd_compute_checksum(output);
    output->data[0] = (uint8_t)checksum;
    output->data[1] = (uint8_t)(checksum >> 8U);
    *replaced = true;
  }
}
#endif

#ifdef ALLOW_DEBUG
typedef struct {
  bool active;
  bool source_seen;
  bool source_valid;
  uint8_t source_count;
  uint8_t lamp_bits;
  uint32_t source_time;
  bool tx_seen;
  uint8_t tx_count;
  uint32_t tx_time;
} NiroMirror;
static NiroMirror niro_mirror;
static bool hyundai_carnival_gas_long = false;
static bool hyundai_carnival_hybrid_long = false;

static void hyundai_niro_mirror_rx(const CANPacket_t *msg) {
  if (niro_mirror.active && (msg->addr == 0x36AU) && (msg->bus == 1U) && (GET_LEN(msg) == 16U)) {
    const uint32_t now = microsecond_timer_get();
    const uint8_t delta = (uint8_t)(msg->data[2] - niro_mirror.source_count);
    const bool checksum_valid = hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU);
    const bool ordered = !niro_mirror.source_seen || ((delta > 0U) && (delta <= 127U));
    niro_mirror.source_valid = checksum_valid && ordered;
    if (niro_mirror.source_valid) {
      niro_mirror.source_seen = true;
      niro_mirror.source_count = msg->data[2];
      niro_mirror.source_time = now;
      niro_mirror.lamp_bits = (((msg->data[3] & 16U) != 0U) ? 1U : 0U) |
                              (((msg->data[3] & 8U) != 0U) ? 4U : 0U);
    }
  }
}
#endif

static bool hyundai_interceptor_scc_checksum(const CANPacket_t *msg) {
  return (GET_LEN(msg) == 32U) && (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg));
}

static void hyundai_canfd_optional_rx_hook(const CANPacket_t *msg) {
  if (hyundai_interceptor_enabled) {
    const uint32_t now = microsecond_timer_get();
    hyundai_interceptor_rx(&hyundai_interceptor, msg, now, 100000U);
    if ((msg->bus == 2U) && (msg->addr == hyundai_canfd_get_lka_addr())) {
      const unsigned int len = safety_setup.hyundai_canfd_lka_steer_msg_alt ? 32U : 16U;
      const uint16_t length_xor = (len == 16U) ? 0x041DU : 0U;
      hyundai_interceptor_camera_seen = (GET_LEN(msg) == len) &&
        (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ length_xor));
      if (hyundai_interceptor_camera_seen) {
        for (unsigned int i = 3U; i < len; i++) {
          hyundai_interceptor_camera[i] = msg->data[i];
        }
        hyundai_interceptor_camera_ts = now;
      }
    }
    const int panel = hyundai_interceptor_display_index(msg->addr);
    if ((panel >= 0) && (msg->bus <= 1U)) {
      const unsigned int len = (panel == 2) ? 16U : 32U;
      const uint16_t length_xor = (len == 16U) ? 0x041DU : 0U;
      HyundaiInterceptorDisplay *source = &hyundai_interceptor_display[panel];
      source->valid = (GET_LEN(msg) == len) &&
        (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ length_xor));
      if (source->valid) {
        source->timestamp = now;
        for (unsigned int i = 3U; i < len; i++) {
          source->raw[i] = msg->data[i];
        }
      }
    }
    if (safety_setup.hyundai_longitudinal && (msg->addr == 0x1A0U)) {
      if (msg->bus == 1U) {
        stock_ecu_check(hyundai_interceptor_scc_owned, true);
        hyundai_interceptor_scc_ecan_ts = now;
        hyundai_interceptor_scc_samples = 0U;
        hyundai_interceptor_scc_inactive = hyundai_interceptor_scc_checksum(msg) && ((msg->data[8] & 0x74U) == 0U) &&
                                          ((msg->data[23] & 1U) == 0U);
      } else if ((msg->bus == 0U) && hyundai_interceptor.confirmed && hyundai_interceptor_scc_primed &&
                 hyundai_interceptor_scc_checksum(msg)) {
        static uint8_t hyundai_interceptor_scc_counter = 0U;
        const uint8_t counter = msg->data[2];
        const uint8_t delta = (uint8_t)(counter - hyundai_interceptor_scc_counter);
        const uint32_t age = safety_get_ts_elapsed(now, hyundai_interceptor_scc_acan_ts);
        hyundai_interceptor_scc_samples = ((hyundai_interceptor_scc_samples > 0U) &&
                                           (delta == 1U) && (age > 0U) && (age <= 100000U)) ? 2U : 1U;
        hyundai_interceptor_scc_counter = counter;
        hyundai_interceptor_scc_acan_ts = now;
      } else {
        // Leave the retained SCC state untouched when neither bus qualifies.
      }
    }
    if (hyundai_interceptor_angle && (msg->bus <= 1U) && (msg->addr == 0xCBU)) {
      hyundai_interceptor_stock_angle_seen = (GET_LEN(msg) == 24U) &&
        (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg));
      if (hyundai_interceptor_stock_angle_seen) {
        hyundai_interceptor_stock_angle_ts = now;
        hyundai_interceptor_stock_esa = ((msg->data[7] & 0x03U) != 0U) || (msg->data[8] != 0U);
      }
    }
    if ((msg->bus <= 1U) && (GET_LEN(msg) == 16U)) {
      const bool checksum_ok = hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU);
      if (msg->addr == 0x12AU) {
        hyundai_interceptor_lfa_seen = checksum_ok;
        hyundai_interceptor_lfa_ts = now;
        // notes: SunnyPilot FCA / ELK classification for LFA.
        hyundai_interceptor_warning = ((msg->data[7] & 0x0EU) != 0U) || ((msg->data[8] & 0x31U) != 0U) ||
                                      ((msg->data[11] & 0x1CU) == 0x0CU) ||
                                      ((msg->data[11] & 0x20U) != 0U) || ((msg->data[12] & 0x20U) != 0U);
      }
      if (msg->addr == 0x160U) {
        hyundai_interceptor_fca_seen = checksum_ok;
        hyundai_interceptor_fca_ts = now;
        hyundai_interceptor_aeb = msg->data[5] != 0U;
      }
    }
  }
#ifdef ALLOW_DEBUG
  hyundai_niro_mirror_rx(msg);
#endif
#if defined(ALLOW_DEBUG) && !defined(STM32F4)
  hyundai_kona_camera_rx(msg);
#endif
  hyundai_daw_rx(msg);
  if (hyundai_canfd_ioniq6_long && (msg->bus == 1U)) {
    hyundai_canfd_ioniq6_optional_rx_hook(msg);
  }
}

static bool hyundai_canfd_ioniq6_bsm_sources_healthy(uint32_t now) {
  return hyundai_canfd_ioniq6_rx_healthy() && hyundai_canfd_ioniq6_corner_valid && hyundai_canfd_ioniq6_lamp_valid &&
         safety_get_ts_elapsed(now, hyundai_canfd_ioniq6_corner_ts) <= 100000U &&
         safety_get_ts_elapsed(now, hyundai_canfd_ioniq6_lamp_ts) <= 1500000U;
}

static uint8_t hyundai_canfd_ioniq6_bsm_level(bool detected, bool lamp, uint32_t lamp_off_ts, uint32_t now) {
  const bool held_lamp = lamp || ((lamp_off_ts != 0U) && (safety_get_ts_elapsed(now, lamp_off_ts) <= 500000U));
  return detected ? (held_lamp ? 2U : 1U) : 0U;
}

static struct {
  bool enabled;
  bool idle;
  bool cruise_ready;
  bool sent;
  uint8_t counter;
  uint32_t button_ts;
  uint32_t cruise_ts;
  uint32_t send_ts;
} hyundai_stock_slc;

static void hyundai_canfd_rx_hook(const CANPacket_t *msg) {
  if (hyundai_interceptor_enabled && msg_matches(msg, 0x35U, 1U, 32U)) {
    hyundai_interceptor_park = (msg->data[24] & 7U) == 0U;
    hyundai_interceptor_gear_ts = microsecond_timer_get();
  }
  if (hyundai_angle_aol_enabled) {
    const unsigned int pt = safety_setup.hyundai_canfd_lka_steer_msg ? 1U : 0U;
    const unsigned int gear_addr = safety_setup.hyundai_ev_gas_signal ? 0x35U : 0x70U;
    if (msg_matches(msg, gear_addr, pt)) {
      hyundai_angle_aol_drive = (safety_setup.hyundai_ev_gas_signal ? (msg->data[24] & 7U) : ((msg->data[7] >> 4U) & 7U)) == 5U;
      hyundai_angle_aol_gear_seen = true;
      hyundai_angle_aol_gear_ts = microsecond_timer_get();
    }
    if (msg_matches(msg, 0xEAU, pt)) {
      hyundai_angle_aol_eps_fault = (((msg->data[6] >> 6U) & 3U) != 0U) ||
        ((((msg->data[18] >> 4U) & 7U) & hyundai_angle_aol_fault_mask) != 0U);
    }
  }
  if ((hyundai_ordinary_angle_stock || hyundai_canfd_ccnc_ev_long) && (msg->bus == 1U) && (msg->addr == 0x35U)) {
    hyundai_ordinary_angle_drive = (msg->data[24] & 0x7U) == 5U;
  }

  if ((hyundai_ordinary_angle_stock || hyundai_canfd_ccnc_ev_long || hyundai_santa_fe_stock_angle) &&
      (msg->bus == 1U) && (msg->addr == 0xEAU)) {
    const uint8_t fault = (msg->data[18] >> 4U) & 0x7U;
    if (hyundai_santa_fe_stock_angle) {
      hyundai_ordinary_angle_eps_fault = ((fault & 2U) != 0U) || (((msg->data[6] >> 6U) & 3U) != 0U);
    } else if (hyundai_canfd_ccnc_ev_long && !hyundai_canfd_pe_long) {
      hyundai_ordinary_angle_eps_fault = (fault & 2U) != 0U;
    } else {
      hyundai_ordinary_angle_eps_fault = (fault != 0U) || (hyundai_canfd_pe_long && (((msg->data[6] >> 6U) & 3U) != 0U));
    }
  }
  const unsigned pt_bus = safety_setup.hyundai_canfd_lka_steer_msg ? 1U : 0U;
  const unsigned int scc_bus = safety_setup.hyundai_camera_scc ? 2U : pt_bus;

  // driver torque
  if (msg_matches(msg, 0xeaU, pt_bus)) {
    int torque_driver_new = ((msg->data[11] & 0x1fU) << 8U) | msg->data[10];
    torque_driver_new -= 4095;
    update_sample(&safety.torque_driver, torque_driver_new);
    if (hyundai_canfd_angle_steering) {
      const unsigned int offset = (hyundai_canfd_ccnc_ev_long || hyundai_ev6_hda2_stock) ? 16U : 12U;
      int angle_meas_new = (msg->data[offset + 1U] << 8U) | msg->data[offset];
      update_sample(&safety.angle_meas, to_signed(angle_meas_new, 16));
    }
  }

  // cruise buttons
  const unsigned int button_addr = safety_setup.hyundai_canfd_alt_buttons ? 0x1aaU : 0x1cfU;
  if (msg_matches(msg, button_addr, pt_bus)) {
    bool main_button = false;
    int cruise_button = 0;
    if (msg_matches(msg, 0x1cfU, pt_bus)) {
      cruise_button = msg->data[2] & 0x7U;
      main_button = GET_BIT(msg, 19U);
      if (hyundai_stock_slc.enabled) {
        hyundai_stock_slc.idle = ((msg->data[2] & 0xAFU) == 0U) && ((msg->data[3] & 0xAU) == 0U);
        hyundai_stock_slc.counter = hyundai_canfd_get_counter(msg);
        hyundai_stock_slc.button_ts = microsecond_timer_get();
      }
    } else {
      cruise_button = (msg->data[4] >> 4) & 0x7U;
      main_button = GET_BIT(msg, 34U);
    }
    const bool lkas_button = safety_setup.hyundai_canfd_alt_buttons ? GET_BIT(msg, 39U) : GET_BIT(msg, 23U);
    const bool previous_controls_allowed = safety.controls_allowed;
    const int previous_cruise_button = hyundai_stock_torque_aol ? aol_stock_enable_previous : safety.cruise_button_prev;
    const int main_policy = hyundai_canfd_wind_long ? HYUNDAI_MAIN_ENGAGE : (hyundai_canfd_ccnc_ev_long ? (hyundai_canfd_pe_long ? HYUNDAI_MAIN_WITHDRAW : HYUNDAI_MAIN_TRACK) : HYUNDAI_MAIN_NONE);
    const bool normal_main_button = hyundai_canfd_ccnc_ev_long && GET_BIT(msg, 21U);
    hyundai_common_cruise_buttons_check(cruise_button, main_button, normal_main_button, main_policy);
    // Factory-style MAIN is opt-in. A held, stale or mixed gesture cannot request longitudinal control.
    if (carnival_main.enabled) {
      const uint32_t now = microsecond_timer_get();
      const uint32_t dt = safety_get_ts_elapsed(now, carnival_main.timestamp);
      const bool fresh = carnival_main.seen && (dt > 0U) && (dt <= 100000U) &&
                         hyundai_canfd_button_counter_follows(carnival_main.counter, msg->data[2], 0xFFU);
      const bool clean = (GET_LEN(msg) == 16U) && !lkas_button && !GET_BIT(msg, 41U) &&
                         (cruise_button == HYUNDAI_BTN_NONE) && !safety.brake_pressed && safety.vehicle_moving &&
                         (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU)) &&
                         !safety.relay_malfunction && !safety.safety_rx_checks_invalid && aol_rx_healthy();
      if (!fresh || !clean) {
        carnival_main.pending = false;
      } else if (main_button && carnival_main.neutral) {
        carnival_main.pending = !previous_controls_allowed;
        carnival_main.press = now;
      } else if (!main_button && carnival_main.pending) {
        const uint32_t held = safety_get_ts_elapsed(now, carnival_main.press);
        if ((held >= 30000U) && (held <= 500000U) && !safety.controls_allowed) {
          enter_controls();
        }
        carnival_main.pending = false;
      } else {
        // Wait for release.
      }
      if (main_button) {
        safety.controls_allowed = false;
      }
      carnival_main.neutral = clean && !main_button;
      carnival_main.seen = true;
      carnival_main.counter = msg->data[2];
      carnival_main.timestamp = now;
    }
    if ((hyundai_stock_torque_aol || hyundai_canfd_ioniq6_long || hyundai_ev9_long_aol ||
         (safety.aol_optional_release_capable && !aol_optional_release_policy)) && aol_ioniq6_long) {
      static uint8_t aol_ioniq6_enable_counter = 0U;
      static uint32_t aol_ioniq6_enable_ts = 0U;
      const uint8_t counter = hyundai_canfd_get_counter(msg);
      const uint32_t now = microsecond_timer_get();
      const uint32_t elapsed = safety_get_ts_elapsed(now, aol_ioniq6_enable_ts);
      const bool fresh = aol_ioniq6_enable_counter_seen &&
        hyundai_canfd_button_counter_follows(aol_ioniq6_enable_counter, counter, safety_setup.hyundai_canfd_alt_buttons ? 0xFFU : 0xFU) && (elapsed > 0U) && (elapsed <= 100000U);
      if (!fresh || main_button || lkas_button) {
        aol_ioniq6_enable_pending = false;
        aol_ioniq6_enable_release = false;
      } else if (aol_ioniq6_enable_neutral && (previous_cruise_button == HYUNDAI_BTN_NONE) &&
                 ((cruise_button == HYUNDAI_BTN_SET) || (cruise_button == HYUNDAI_BTN_RESUME))) {
        aol_ioniq6_enable_pending = true;
      } else if (aol_ioniq6_enable_pending && (cruise_button == HYUNDAI_BTN_NONE) &&
                 ((previous_cruise_button == HYUNDAI_BTN_SET) || (previous_cruise_button == HYUNDAI_BTN_RESUME))) {
        if ((safety.controls_allowed || hyundai_stock_torque_aol) && aol_rx_healthy()) {
          safety.heartbeat_engaged_mismatches = 0U;
          aol_ioniq6_enable_release = true;
          aol_ioniq6_enable_release_ts = now;
        }
        aol_ioniq6_enable_pending = false;
      } else if ((cruise_button != HYUNDAI_BTN_SET) && (cruise_button != HYUNDAI_BTN_RESUME)) {
        aol_ioniq6_enable_pending = false;
      } else {
        // A held enable button does not renew the heartbeat grace.
      }
      aol_ioniq6_enable_neutral = !main_button && !lkas_button && (cruise_button == HYUNDAI_BTN_NONE);
      aol_ioniq6_enable_counter_seen = true;
      aol_ioniq6_enable_counter = counter;
      aol_ioniq6_enable_ts = now;
      aol_stock_enable_previous = cruise_button;
    }
    if (hyundai_canfd_ccnc_ev_long && !previous_controls_allowed && safety.controls_allowed) {
      hyundai_ev9_inactive_accel_count = 0U;
    }
    if (aol_ioniq6_long && (msg_matches(msg, safety_setup.hyundai_canfd_alt_buttons ? 0x1aaU : 0x1cfU, pt_bus))) {
      if (safety.aol_optional_release_capable && aol_optional_release_policy) {
        static uint8_t aol_optional_release_counter = 0U;
        static uint32_t aol_optional_release_sample_ts = 0U;
        const uint8_t counter = hyundai_canfd_get_counter(msg);
        const uint8_t maximum = safety_setup.hyundai_canfd_alt_buttons ? 0xffU : 0xfU;
        const uint32_t sample_ts = microsecond_timer_get();
        const uint32_t elapsed = safety_get_ts_elapsed(sample_ts, aol_optional_release_sample_ts);
        const bool fresh = !aol_optional_release_counter_seen ||
          (hyundai_canfd_button_counter_follows(aol_optional_release_counter, counter, maximum) &&
           (elapsed > 0U) && (elapsed <= 100000U));
        aol_optional_release_counter_seen = true;
        aol_optional_release_counter = counter;
        aol_optional_release_sample_ts = sample_ts;
        if (!fresh) {
          aol_optional_release_neutral = false;
          aol_optional_release_previous = 0U;
          aol_optional_release_pending = false;
          if ((elapsed == 0U) || (elapsed > 100000U)) {
            aol_optional_release_latch = false;
          }
        }
        const bool raw_neutral = fresh && !main_button &&
          !(safety_setup.hyundai_canfd_alt_buttons ? GET_BIT(msg, 39U) : GET_BIT(msg, 23U)) && (cruise_button == HYUNDAI_BTN_NONE);
        if (!aol_optional_release_neutral) {
          aol_optional_release_neutral = raw_neutral;
        } else if (fresh && ((aol_optional_release_previous == HYUNDAI_BTN_SET) ||
                    (aol_optional_release_previous == HYUNDAI_BTN_RESUME)) && (cruise_button == HYUNDAI_BTN_NONE)) {
          aol_optional_release_pending = true;
          aol_optional_release_ts = microsecond_timer_get();
        } else {
          // No release edge; retain the current neutral/release state.
        }
        aol_optional_release_previous = (uint8_t)cruise_button;
      }
      const bool gesture = main_button || lkas_button;
      if (cruise_button == HYUNDAI_BTN_CANCEL) {
        aol_ioniq6_enable_reset();
        aol_optional_release_pending = false;
        if ((!hyundai_torque_aol_cancel_preserves_lateral && !hyundai_angle_aol_enabled) ||
            (!aol_ioniq6_lateral_token_claimed && !aol_optional_release_latch)) {
          aol_ioniq6_lateral_latch = false;
          aol_optional_release_policy = false;
          aol_optional_release_neutral = false;
          aol_optional_release_counter_seen = false;
          aol_optional_release_previous = 0U;
          aol_optional_release_pending = false;
          aol_optional_release_latch = false;
          aol_ioniq6_lateral_token_claimed = false;
          aol_set_host_request(0U);
        }
      } else if (!aol_ioniq6_buttons_seen) {
        // A held button at safety init is not a fresh deliberate gesture.
        aol_ioniq6_buttons_seen = !gesture;
      } else if (gesture && !aol_ioniq6_button_prev && !aol_ioniq6_lateral_latch && !aol_optional_release_latch) {
        // Host owns the configured on/off toggle. A later MAIN/LKAS edge
        // cannot refresh an existing token or its original claim deadline.
        aol_ioniq6_lateral_latch = true;
        aol_ioniq6_lateral_token_claimed = false;
        aol_ioniq6_gesture_ts = microsecond_timer_get();
      } else {
        // No new deliberate gesture in this button sample.
      }
      aol_ioniq6_button_prev = gesture;
    }
  }
  if (hyundai_canfd_carnival_alt_resume && (msg_matches(msg, 0x1aaU, pt_bus))) {
    static uint8_t hyundai_canfd_carnival_rx_counter = 0U;
    const bool source_fresh = !hyundai_canfd_carnival_counter_seen ||
      hyundai_canfd_button_counter_follows(hyundai_canfd_carnival_rx_counter, msg->data[2], 0xFFU);
    hyundai_canfd_carnival_counter_seen = true;
    hyundai_canfd_carnival_rx_counter = msg->data[2];
    const bool preceding_valid = source_fresh && hyundai_canfd_carnival_source_valid &&
      hyundai_canfd_button_counter_follows(hyundai_canfd_carnival_source[2], msg->data[2], 0xFFU);
    hyundai_canfd_carnival_previous_valid = false;
    hyundai_canfd_carnival_source_valid = false;
    const bool idle_buttons = ((msg->data[4] & 0xF4U) == 0U) && ((msg->data[5] & 0x02U) == 0U);
    if (source_fresh && idle_buttons && ((!hyundai_canfd_carnival_counter_consumed) ||
                         (msg->data[2] != hyundai_canfd_carnival_consumed_counter)) &&
        (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU))) {
      if (preceding_valid) {
        for (int i = 0; i < 16; i++) {
          hyundai_canfd_carnival_previous[i] = hyundai_canfd_carnival_source[i];
        }
        hyundai_canfd_carnival_previous_ts = hyundai_canfd_carnival_source_ts;
        hyundai_canfd_carnival_previous_valid = true;
      }
      for (int i = 0; i < 16; i++) {
        hyundai_canfd_carnival_source[i] = msg->data[i];
      }
      hyundai_canfd_carnival_source_ts = microsecond_timer_get();
      hyundai_canfd_carnival_source_valid = true;
    }
  }

  // gas press, different for EV, hybrid, and ICE models
  if ((msg_matches(msg, 0x35U, pt_bus)) && safety_setup.hyundai_ev_gas_signal) {
    safety.gas_pressed = msg->data[5] != 0U;
  } else if ((msg_matches(msg, 0x105U, pt_bus)) && safety_setup.hyundai_hybrid_gas_signal) {
    safety.gas_pressed = GET_BIT(msg, 103U) || (msg->data[13] != 0U) || GET_BIT(msg, 112U);
  } else if ((msg_matches(msg, 0x100U, pt_bus)) && !safety_setup.hyundai_ev_gas_signal && !safety_setup.hyundai_hybrid_gas_signal) {
    safety.gas_pressed = GET_BIT(msg, 176U);
  } else {
  }

  // brake press
  if (msg_matches(msg, 0x175U, pt_bus)) {
    safety.brake_pressed = GET_BIT(msg, 81U);
    if (carnival_main.enabled && safety.brake_pressed) {
      carnival_main.pending = false;
      carnival_main.neutral = false;
    }
  }

  // vehicle moving
  if (msg_matches(msg, 0xa0U, pt_bus)) {
    uint32_t fl = (GET_BYTES_LE(msg, 8, 2)) & 0x3FFFU;
    uint32_t fr = (GET_BYTES_LE(msg, 10, 2)) & 0x3FFFU;
    uint32_t rl = (GET_BYTES_LE(msg, 12, 2)) & 0x3FFFU;
    uint32_t rr = (GET_BYTES_LE(msg, 14, 2)) & 0x3FFFU;
    safety.vehicle_moving = (fl > HYUNDAI_STANDSTILL_THRSLD) || (fr > HYUNDAI_STANDSTILL_THRSLD) ||
                     (rl > HYUNDAI_STANDSTILL_THRSLD) || (rr > HYUNDAI_STANDSTILL_THRSLD);

    // average of all 4 wheel speeds. Conversion: raw * 0.03125 / 3.6 = m/s
    UPDATE_VEHICLE_SPEED((fr + rr + rl + fl) / 4.0 * 0.03125 * KPH_TO_MS);
    if (hyundai_canfd_ioniq6_long) {
      // This hook runs only for valid required RX; TX also checks its freshness.
      const bool fresh_counter = !hyundai_canfd_ioniq6_bsm_wheel_seen ||
                                 (msg->data[2] == (uint8_t)(hyundai_canfd_ioniq6_bsm_wheel_counter + 1U));
      hyundai_canfd_ioniq6_bsm_wheel_valid = fresh_counter;
      if (fresh_counter) {
        hyundai_canfd_ioniq6_bsm_wheel_ts = microsecond_timer_get();
      }
      hyundai_canfd_ioniq6_bsm_wheel_seen = true;
      hyundai_canfd_ioniq6_bsm_wheel_counter = msg->data[2];
    }
  }

  // cruise state
  if (msg_matches(msg, 0x1a0U, scc_bus) && !safety_setup.hyundai_longitudinal) {
    // 1=enabled, 2=driver override
    int cruise_status = ((msg->data[8] >> 4) & 0x7U);
    bool cruise_engaged = (cruise_status == 1) || (cruise_status == 2);
    hyundai_common_cruise_state_check(cruise_engaged);
    if (hyundai_stock_slc.enabled) {
      hyundai_stock_slc.cruise_ready = (cruise_status == 1) && ((msg->data[9] & 0x10U) == 0U) &&
                                       (msg->data[12] > 0U) && (msg->data[12] < 255U);
      hyundai_stock_slc.cruise_ts = microsecond_timer_get();
    }
  }
}

static bool hyundai_canfd_gv60_heartbeat_valid(const CANPacket_t *msg) {
  static const uint8_t body[24] = {
    0, 0, 0, 2, 0, 0, 0xfc, 0xff, 0, 0, 0, 0, 0, 0x20, 0, 0,
    0x55, 0xff, 0, 0, 0x68, 0, 0, 0,
  };
  bool valid = hyundai_canfd_ioniq6_rx_healthy() &&
               (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg)) &&
               ((!hyundai_canfd_gv60_heartbeat_seen) || (msg->data[2] != hyundai_canfd_gv60_heartbeat_counter)) &&
               (GET_BIT(msg, 32U) == safety.brake_pressed) && (GET_BIT(msg, 176U) == safety.gas_pressed);
  for (int i = 3; i < 24; i++) {
    const uint8_t mask = ((i == 4) || (i == 22)) ? 0xfeU : 0xffU;
    valid &= (msg->data[i] & mask) == body[i];
  }
  if (valid) {
    hyundai_canfd_gv60_heartbeat_seen = true;
    hyundai_canfd_gv60_heartbeat_counter = msg->data[2];
  }
  return valid;
}

#ifdef ALLOW_DEBUG
static safety_config hyundai_canfd_gv60_extend_tx(const safety_config original, const CanMsg *expected, int expected_len,
                                                const CanMsg *replacement, int replacement_len) {
  safety_config ret = original;
  if ((ret.tx_msgs == expected) && (ret.tx_msgs_len == expected_len)) {
    ret.tx_msgs = replacement;
    ret.tx_msgs_len = replacement_len;
    hyundai_canfd_gv60_long = true;
  } else {
    ret.rx_checks_len = 0;
    ret.tx_msgs_len = 0;
  }
  return ret;
}
#endif

#define HYUNDAI_CANFD_STEER_MAX_TORQUE 409
#define HYUNDAI_CANFD_STEER_MAX_RATE_UP 10

static bool hyundai_canfd_tx_hook_valid(const CANPacket_t *msg) {
  static uint8_t hyundai_canfd_ioniq6_lfa_mirror[4] = {0};
  const TorqueSteeringLimits HYUNDAI_CANFD_STEERING_LIMITS = {
    .max_torque = HYUNDAI_CANFD_STEER_MAX_TORQUE,
    .max_rt_delta = 375,
    .max_rate_up = HYUNDAI_CANFD_STEER_MAX_RATE_UP,
    .max_rate_down = 3,
    .driver_torque_allowance = 250,
    .driver_torque_multiplier = 2,
    .type = TorqueDriverLimited,

    // the EPS faults when the steering angle is above a certain threshold for too long. to prevent this,
    // we allow setting torque actuation bit to 0 while maintaining the requested torque value for two consecutive frames
    .min_valid_request_frames = 89,
    .max_invalid_request_frames = 2,
    .min_valid_request_rt_interval = 810000,  // 810ms; a ~10% buffer on cutting every 90 frames
    .has_steer_req_tolerance = true,
  };
  const AngleSteeringLimits HYUNDAI_CANFD_ANGLE_LIMITS = {
    .max_angle = 3600,
    .angle_deg_to_can = 10,
    .frequency = 100U,
  };
  // These are the actual CP VehicleModel geometries, including tire-stiffness
  // derived slip. Selector bits 11-13 are valid only under the angle bit 14.
  const AngleSteeringParams HYUNDAI_CANFD_ANGLE_MODELS[] = {
    {.slip_factor = -0.0005844189175F, .steer_ratio = 14.6F,  .wheelbase = 2.87F},
    {.slip_factor = -0.0005844189054F, .steer_ratio = 17.1F,  .wheelbase = 2.87F},
    {.slip_factor = -0.0005685702046F, .steer_ratio = 14.14F, .wheelbase = 2.95F},
    {.slip_factor = -0.0005358728714F, .steer_ratio = 16.02F, .wheelbase = 3.13F},
    {.slip_factor = -0.0005793721360F, .steer_ratio = 13.5F,  .wheelbase = 2.895F},
    {.slip_factor = -0.0009169985667F, .steer_ratio = 13.27F, .wheelbase = 2.814F},
    {.slip_factor = -0.0006085930193F, .steer_ratio = 13.7F,  .wheelbase = 2.756F},
    {.slip_factor = -0.0005968975988F, .steer_ratio = 13.72F, .wheelbase = 2.81F},  // CCNC Santa Fe HEV
    {.slip_factor = -0.0006085929296F, .steer_ratio = 13.7F,  .wheelbase = 2.756F}, // CCNC Sportage 2026
    {.slip_factor = -0.0008898049378F, .steer_ratio = 14.26F, .wheelbase = 2.9F},   // EV6 2025
    {.slip_factor = -0.0008688329820F, .steer_ratio = 14.26F, .wheelbase = 2.97F}, // Ioniq 5 PE: typed CP geometry
    {.slip_factor = -0.0005410588126F, .steer_ratio = 16.0F, .wheelbase = 3.1F}, // EV9: typed CP geometry
  };

  bool tx = true;

  // steering
  const bool torque_lka_long = hyundai_canfd_ioniq6_long || hyundai_canfd_torque_ev_long ||
                               (safety_setup.hyundai_canfd_lka_steer_msg && safety_setup.hyundai_longitudinal && !hyundai_canfd_angle_steering);
  const unsigned int steer_addr = (safety_setup.hyundai_canfd_lka_steer_msg && !safety_setup.hyundai_longitudinal && !hyundai_interceptor_enabled) ?
                                  hyundai_canfd_get_lka_addr() : 0x12aU;
  if (msg->addr == steer_addr) {
    if (torque_lka_long) {
      // Even a rejected replacement invalidates an older unpaired command.
      hyundai_canfd_ioniq6_lfa_unpaired = false;
    }
    if (hyundai_canfd_ccnc_ev_long && (msg->addr == 0x12AU)) {
      // Reached original caller emits only neutral LFA outside Drive.
      const unsigned int torque_unsigned = (((unsigned int)msg->data[6] & 0xFU) << 7U) | ((unsigned int)msg->data[5] >> 1U);
      const int torque = (int)torque_unsigned - 1024;
      tx &= (torque == 0) && ((msg->data[6] & 0x30U) == 0U);
      for (int i = 7; i < 16; i++) {
        tx &= msg->data[i] == ((i == 13) ? 0x64U : 0U);
      }
    } else if (hyundai_canfd_angle_steering) {
      const int angle_active = (msg->data[9] >> 4U) & 0x3U;
      const bool steer_req = angle_active == 2;
      int desired_angle = (msg->data[11] << 6U) | (msg->data[10] >> 2U);
      desired_angle = to_signed(desired_angle, 14);
      const uint8_t gain_raw = msg->data[12];
      const unsigned int torque_high = ((unsigned int)msg->data[6] & 0xFU) << 7U;
      const unsigned int torque_low = (unsigned int)msg->data[5] >> 1U;
      const unsigned int torque_bits = torque_high | torque_low;
      const int torque_req = (int)torque_bits - 1024;
      const int torque_enabled = (msg->data[6] >> 4U) & 0x3U;
      // The current LFA DBC aliases FCA_ESA_CtrlSta onto a gain bit, so only
      // LKAS_ALT has an independently checkable FCA enable field.
      const bool fca_esa_enabled = (msg->addr == 0x110U) && ((msg->data[13] & 0x08U) != 0U);
      const bool neutral_status = hyundai_canfd_angle_observed_adas && (msg->addr == 0x12AU);
      if (((angle_active != 1) && (angle_active != 2)) || (gain_raw > 250U) ||
          (torque_req != 0) || (torque_enabled != 0) || fca_esa_enabled ||
          ((!steer_req) && (gain_raw != 0U)) ||
          (neutral_status && ((angle_active != 1) || steer_angle_cmd_inactive_check(desired_angle, HYUNDAI_CANFD_ANGLE_LIMITS.max_angle))) ||
          (!neutral_status && steer_angle_cmd_checks_vm(desired_angle, steer_req, HYUNDAI_CANFD_ANGLE_LIMITS,
                                                        HYUNDAI_CANFD_ANGLE_MODELS[hyundai_canfd_angle_model]))) {
        tx = false;
      }
    } else {
      int desired_torque = (((msg->data[6] & 0xFU) << 7U) | (msg->data[5] >> 1U)) - 1024U;
      bool steer_req = GET_BIT(msg, 52U);
      if (steer_torque_cmd_checks(desired_torque, steer_req, HYUNDAI_CANFD_STEERING_LIMITS)) {
        tx = false;
      }
      if (torque_lka_long || hyundai_interceptor_enabled) {
        // This E-CAN command is the sole limited steering authority. Other
        // angle/enable fields in the same payload remain the host's fixed
        // neutral status, and CRC must cover the exact wire bytes.
        for (int i = 7; i < 16; i++) {
          tx &= msg->data[i] == ((i == 13) ? 0x64U : 0U) ||
                (hyundai_interceptor_enabled && (i == 7) && (msg->data[i] == 1U));
        }
        tx &= hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU);
      }
      if ((torque_lka_long) && tx) {
        for (int i = 0; i < 4; i++) {
          hyundai_canfd_ioniq6_lfa_mirror[i] = msg->data[i + 3];
        }
        hyundai_canfd_ioniq6_lfa_ts = microsecond_timer_get();
        hyundai_canfd_ioniq6_lfa_unpaired = true;
      }
    }
  }

  // The HDA-II controller sends its limited E-CAN LFA command first, followed
  // by the identical steering/status request on A-CAN. The second channel may
  // mirror only that single fresh, accepted command; it must not run the global
  // torque limiter a second time or create independent steering authority.
  if ((torque_lka_long) && (msg->addr == hyundai_canfd_get_lka_addr())) {
    bool mirror = hyundai_canfd_ioniq6_lfa_unpaired &&
                  safety_get_ts_elapsed(microsecond_timer_get(), hyundai_canfd_ioniq6_lfa_ts) <= 10000U;
    const int mirror_torque = (((msg->data[6] & 0xFU) << 7U) | (msg->data[5] >> 1U)) - 1024U;
    const bool mirror_req = GET_BIT(msg, 52U);
    if (((mirror_torque != 0) || mirror_req) && !lateral_controls_allowed()) {
      mirror = false;
    }
    for (int i = 0; i < 4; i++) {
      mirror &= msg->data[i + 3] == hyundai_canfd_ioniq6_lfa_mirror[i];
    }
    if (msg->addr == 0x110U) {
      mirror &= (msg->data[13] & 0x08U) == 0U; // no FCA_ESA actuation
    }
    for (uint8_t i = 7U; i < GET_LEN(msg); i++) {
      mirror &= msg->data[i] == (((i == 8U) && hyundai_canfd_lkas_damping_100) ? 0x64U : 0U);
    }
    mirror &= hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^
                                                 ((GET_LEN(msg) == 16U) ? 0x041DU : 0U));
    hyundai_canfd_ioniq6_lfa_unpaired = false;
    tx &= mirror;
  }

  if (hyundai_canfd_ioniq6_long && ((msg->addr == 0x51U) || (msg->addr == 0x160U) || (msg->addr == 0x1EAU) ||
                                   (msg->addr == 0x200U) || (msg->addr == 0x345U) || (msg->addr == 0x1DAU))) {
    // These ADR V frames are constant-status emulation in the current host
    // controller. Reject any other actuation/enable payload, including one
    // with a recomputed CRC. Bytes 0-1 are CRC, byte 2 is the rolling counter;
    // 0x160 additionally has a 20-frame warning counter in byte 3.
    const uint8_t adr_51[29] = {0};
    const uint8_t adr_160[12] = {0, 0, 0, 2, 0xff, 0xfc, 9, 0, 0, 0, 0, 0};
    const uint8_t adr_1ea[29] = {[0] = 0x1c, [12] = 0xff, [26] = 0x0f, [27] = 0x0f};
    const uint8_t adr_200[5] = {0xe1, 0x3a, 0, 0, 0};
    const uint8_t adr_345[5] = {0x15, 0, 0, 0, 0};
    const uint8_t adr_1da[29] = {
      0x22, 0, 0x41, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
      0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    };
    const uint8_t *expected = NULL;
    if (msg->addr == 0x51U) expected = adr_51;
    if (msg->addr == 0x1EAU) expected = adr_1ea;
    if (msg->addr == 0x200U) expected = adr_200;
    if (msg->addr == 0x345U) expected = adr_345;
    if (msg->addr == 0x1DAU) expected = adr_1da;
    if (expected != NULL) {
      for (uint8_t i = 3U; i < GET_LEN(msg); i++) {
        tx &= msg->data[i] == expected[i - 3U];
      }
    } else {
      // 0x160 byte 3 is a source warning counter; all other bytes are fixed.
      for (uint8_t i = 4U; i < GET_LEN(msg); i++) {
        tx &= msg->data[i] == adr_160[i - 4U];
      }
    }
    uint16_t crc_xor = (GET_LEN(msg) == 8U) ? 0x5F29U : ((GET_LEN(msg) == 16U) ? 0x041DU : 0U);
    tx &= hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ crc_xor);
  }

  if (hyundai_canfd_gv60_long && (msg->addr == 0x100U)) {
    tx &= hyundai_canfd_gv60_heartbeat_valid(msg);
  }

  if (hyundai_canfd_ioniq6_long && (msg->addr == 0x100U)) {
    // User-route sendcan evidence: this A-CAN radar heartbeat keeps one
    // constant 24-byte body; only CRC, counter, physical brake, and physical
    // gas may vary. A duplicate counter cannot replay the last heartbeat.
    static const uint8_t body[24] = {
      0, 0, 0, 2, 0, 0, 0xfc, 0xff, 0, 0, 0, 0, 0, 0x20, 0, 0,
      0x55, 0xff, 0, 0, 0x68, 0, 0, 0,
    };
    bool valid = hyundai_canfd_ioniq6_rx_healthy() &&
                 (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg)) &&
                 ((!hyundai_canfd_ioniq6_heartbeat_seen) || (msg->data[2] != hyundai_canfd_ioniq6_heartbeat_counter)) &&
                 (GET_BIT(msg, 32U) == safety.brake_pressed) && (GET_BIT(msg, 176U) == safety.gas_pressed);
    for (int i = 3; i < 24; i++) {
      const uint8_t mask = ((i == 4) || (i == 22)) ? 0xfeU : 0xffU;
      valid &= (msg->data[i] & mask) == body[i];
    }
    if (valid) {
      hyundai_canfd_ioniq6_heartbeat_seen = true;
      hyundai_canfd_ioniq6_heartbeat_counter = msg->data[2];
    }
    tx &= valid;
  }

  if (hyundai_canfd_ioniq6_long && (msg->addr == 0x1baU)) {
    // 0x1BA begins a one-use, paired blind-spot dashboard status. Any new
    // attempt invalidates the older pending pair, accepted or rejected.
    hyundai_canfd_ioniq6_bsm_pair_pending = false;
    const uint32_t now = microsecond_timer_get();
    bool valid = hyundai_canfd_ioniq6_bsm_sources_healthy(now) &&
                 (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg)) &&
                 ((!hyundai_canfd_ioniq6_bsm_counter_seen) || (msg->data[2] != hyundai_canfd_ioniq6_bsm_counter));
    const uint8_t left = hyundai_canfd_ioniq6_bsm_level((hyundai_canfd_ioniq6_corner_bits & 0x10U) != 0U,
      hyundai_canfd_ioniq6_left_lamp, hyundai_canfd_ioniq6_left_lamp_off_ts, now);
    const uint8_t right = hyundai_canfd_ioniq6_bsm_level((hyundai_canfd_ioniq6_corner_bits & 0x08U) != 0U,
      hyundai_canfd_ioniq6_right_lamp, hyundai_canfd_ioniq6_right_lamp_off_ts, now);
    uint8_t body[24] = {0};
    body[3] = ((left || right) ? 1U : 0U) | (left << 6U);
    body[4] = right;
    // Retired FL_INDICATOR overlaps the right sound-warning bits; require zero.
    body[6] = right << 5U;
    body[7] = 0x80U | (SAFETY_MAX(left, right) << 3U);
    body[16] = left | (right << 2U);
    bool physical_body = true;
    bool neutral_body = hyundai_canfd_ioniq6_bsm_wheel_valid &&
                        (safety_get_ts_elapsed(now, hyundai_canfd_ioniq6_bsm_wheel_ts) <= 100000U);
    for (int i = 3; i < 24; i++) {
      physical_body &= msg->data[i] == body[i];
      // Only the complete frozen neutral indication may replace a detection.
      neutral_body &= msg->data[i] == ((i == 7) ? 0x80U : 0U);
    }
    valid &= physical_body || neutral_body;
    if (valid) {
      hyundai_canfd_ioniq6_bsm_counter_seen = true;
      hyundai_canfd_ioniq6_bsm_counter = msg->data[2];
      hyundai_canfd_ioniq6_bsm_pair_pending = true;
      hyundai_canfd_ioniq6_bsm_pair_counter = msg->data[2];
      hyundai_canfd_ioniq6_bsm_pair_ts = now;
    }
    tx &= valid;
  }
  if (hyundai_canfd_ioniq6_long && (msg->addr == 0x1e5U)) {
    const uint32_t now = microsecond_timer_get();
    static const uint8_t body[16] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0};
    bool valid = hyundai_canfd_ioniq6_bsm_pair_pending &&
                 hyundai_canfd_ioniq6_bsm_sources_healthy(now) &&
                 (safety_get_ts_elapsed(now, hyundai_canfd_ioniq6_bsm_pair_ts) <= 10000U) &&
                 (msg->data[2] == hyundai_canfd_ioniq6_bsm_pair_counter) &&
                 hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU);
    hyundai_canfd_ioniq6_bsm_pair_pending = false;
    for (int i = 3; i < 16; i++) {
      valid &= msg->data[i] == body[i];
    }
    tx &= valid;
  }

  if (msg->addr == 0xCBU) {
    if (!hyundai_canfd_angle_steering || (!hyundai_interceptor_angle && !hyundai_canfd_ccnc_ev_long &&
        (!hyundai_canfd_angle_observed_adas || safety_setup.hyundai_canfd_lka_steer_msg))) {
      tx = false;
    } else {
      const int angle_active = (msg->data[3] >> 4U) & 0xFU;
      const bool steer_req = angle_active == 2;
      int desired_angle = ((msg->data[5] & 0x3FU) << 8U) | msg->data[4];
      desired_angle = to_signed(desired_angle, 14);
      const uint8_t gain_raw = msg->data[6];
      if (hyundai_canfd_ccnc_ev_long) {
        tx &= (msg->bus == 1U) && aol_rx_healthy() && !safety.relay_malfunction &&
              (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg));
        if (steer_req) {
          if (hyundai_ev9_long_aol) {
            tx &= (hyundai_ev9_long_aol_permission_mask() & 1U) != 0U;
          } else {
            tx &= (safety.controls_allowed && safety.vehicle_moving && hyundai_ordinary_angle_drive &&
                 !hyundai_ordinary_angle_eps_fault && !safety.brake_pressed && (!safety.gas_pressed || hyundai_canfd_wind_long));
          }
        }
      }
      if (((angle_active != 1) && (angle_active != 2)) || (gain_raw > 250U) ||
          ((!steer_req) && (gain_raw != 0U)) || ((msg->data[3] & 0xFU) != 0U) ||
          ((msg->data[7] & 0x3U) != 0U) || (msg->data[8] != 0U) ||
          steer_angle_cmd_checks_vm(desired_angle, steer_req, HYUNDAI_CANFD_ANGLE_LIMITS,
                                    HYUNDAI_CANFD_ANGLE_MODELS[hyundai_canfd_angle_model])) {
        tx = false;
      }
    }
  }

  // cruise buttons check
  if (msg->addr == 0x1cfU) {
    int button = msg->data[2] & 0x7U;
    bool is_cancel = (button == HYUNDAI_BTN_CANCEL);
    bool is_resume = (button == HYUNDAI_BTN_RESUME);

    bool allowed = (is_cancel && safety.cruise_engaged_prev) || (is_resume && safety.controls_allowed);
    if (hyundai_stock_slc.enabled && (msg->data[2] == HYUNDAI_BTN_SET)) {
      const uint32_t now = microsecond_timer_get();
      const uint8_t counter = (hyundai_stock_slc.counter + 1U) % 15U;
      const unsigned int button_tx_bus = safety_setup.hyundai_canfd_lka_steer_msg ? 1U : 2U;
      allowed = (msg->bus == button_tx_bus) && safety.controls_allowed && safety.cruise_engaged_prev && safety.vehicle_moving &&
                !safety.brake_pressed && !safety.gas_pressed && !safety.safety_rx_checks_invalid && aol_rx_healthy() && !safety.relay_malfunction &&
                hyundai_stock_slc.idle && safety_get_ts_elapsed(now, hyundai_stock_slc.button_ts) <= 40000U &&
                hyundai_stock_slc.cruise_ready && safety_get_ts_elapsed(now, hyundai_stock_slc.cruise_ts) <= 60000U &&
                (!hyundai_stock_slc.sent || safety_get_ts_elapsed(now, hyundai_stock_slc.send_ts) >= 200000U) &&
                ((msg->data[1] & 0xFU) == 0U) && (hyundai_canfd_get_counter(msg) == counter) &&
                (msg->data[0] == hyundai_canfd_button_checksum(msg)) && (msg->data[3] == 0x20U) &&
                (GET_BYTES_LE(msg, 4, 4) == 0U);
      if (allowed && tx) {
        hyundai_stock_slc.sent = true;
        hyundai_stock_slc.send_ts = now;
      }
    }
    if (!allowed) {
      tx = false;
    }
  }
  if (msg->addr == 0x1aaU) {
    bool current_match = hyundai_canfd_carnival_source_valid &&
      safety_get_ts_elapsed(microsecond_timer_get(), hyundai_canfd_carnival_source_ts) <= 100000U &&
      (msg->data[2] == (uint8_t)(hyundai_canfd_carnival_source[2] + 1U));
    bool previous_match = hyundai_canfd_carnival_previous_valid &&
      safety_get_ts_elapsed(microsecond_timer_get(), hyundai_canfd_carnival_previous_ts) <= 100000U &&
      (msg->data[2] == (uint8_t)(hyundai_canfd_carnival_previous[2] + 1U));
    bool allowed = hyundai_canfd_carnival_alt_resume && safety.controls_allowed && !safety.safety_rx_checks_invalid &&
                   ((msg->data[3] & 0x30U) == 0x10U) && ((msg->data[4] & 0x70U) == 0x10U) &&
                   (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x041DU));
    for (int i = 3; i < 16; i++) {
      const uint8_t changed_bits = (i == 3) ? 0x30U : ((i == 4) ? 0x70U : 0U);
      const uint8_t stable_bits = (uint8_t)~changed_bits;
      current_match &= ((msg->data[i] & stable_bits) == (hyundai_canfd_carnival_source[i] & stable_bits));
      previous_match &= ((msg->data[i] & stable_bits) == (hyundai_canfd_carnival_previous[i] & stable_bits));
    }
    allowed &= current_match || previous_match;
    if (!allowed) {
      tx = false;
    } else {
      hyundai_canfd_carnival_consumed_counter = current_match ? hyundai_canfd_carnival_source[2] : hyundai_canfd_carnival_previous[2];
      hyundai_canfd_carnival_counter_consumed = true;
      hyundai_canfd_carnival_previous_valid = false;
      if (current_match) {
        hyundai_canfd_carnival_source_valid = false;
      }
    }
  }

  // UDS: only tester present ("\x02\x3E\x80\x00\x00\x00\x00\x00") allowed on diagnostics address
  if (((msg->addr == 0x730U) && safety_setup.hyundai_canfd_lka_steer_msg) || ((msg->addr == 0x7D0U) && !safety_setup.hyundai_camera_scc)) {
    if (GET_BYTES_64_LE(msg, 0, 8) != 0x0000000000803E02ULL) {
      tx = false;
    }
  }

  // ACCEL: safety check
  if (msg->addr == 0x1a0U) {
    int desired_accel_raw = (((msg->data[17] & 0x7U) << 8) | msg->data[16]) - 1023U;
    int desired_accel_val = ((msg->data[18] << 4) | (msg->data[17] >> 4)) - 1023U;

    bool violation = false;

    if (safety_setup.hyundai_longitudinal) {
      // Exact EV9's reached PID ceiling is 2.2 m/s2. Other vehicles retain
      // their existing 2.0 m/s2 maximum; this is narrower than original EV9 safety.
      const LongitudinalLimits ev9_long_limits = {.max_accel = 350, .min_accel = -350};
      const LongitudinalLimits limits = (hyundai_canfd_ccnc_ev_long && !hyundai_canfd_pe_long) ? ev9_long_limits : HYUNDAI_LONG_LIMITS;
      if (hyundai_canfd_ccnc_ev_long && ((desired_accel_raw != 0) || (desired_accel_val != 0))) {
        violation |= !aol_rx_healthy();
      }
      violation |= longitudinal_accel_checks(desired_accel_raw, limits);
      violation |= longitudinal_accel_checks(desired_accel_val, limits);
    } else {
      // only used to cancel on here
      const int acc_mode = (msg->data[8] >> 4) & 0x7U;
      if (acc_mode != 4) {
        violation = true;
      }

      if ((desired_accel_raw != 0) || (desired_accel_val != 0)) {
        violation = true;
      }
    }

    if (violation) {
      tx = false;
    }
  }

  if (hyundai_canfd_ccnc_ev_long) {
    // No reached EV9 LONG caller emits 110; its steering owner is direct CB.
    tx &= msg->addr != 0x110U;
    if (msg->addr == 0x362U) {
      tx &= hyundai_ev9_long_aol ? (((hyundai_ev9_long_aol_permission_mask() & 1U) != 0U) && hyundai_ordinary_angle_owner_current()) :
            (safety.controls_allowed && aol_rx_healthy() && safety.vehicle_moving && hyundai_ordinary_angle_drive &&
             !hyundai_ordinary_angle_eps_fault && !safety.brake_pressed && (!safety.gas_pressed || hyundai_canfd_wind_long));
    }
    if ((msg->addr != 0x730U) && (msg->addr != 0x1CFU)) {
      const unsigned int len = GET_LEN(msg);
      const uint32_t xor_out = (len == 16U) ? (uint32_t)0x041DU : ((len == 8U) ? (uint32_t)0x5F29U : (uint32_t)0U);
      tx &= hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ xor_out);
    }
    if (hyundai_canfd_wind_long) {
      static const uint8_t wind_1e0[13] = {0x02U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
      static const uint8_t wind_345[5] = {0x15U, 0x00U, 0x56U, 0x00U, 0x00U};
      static const uint8_t wind_38c[29] = {0xF7U, 0x9FU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
      static const uint8_t wind_100[21] = {0x00U, 0x00U, 0x00U, 0x21U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFBU, 0x02U, 0x00U, 0x00U, 0x70U, 0xFFU, 0xFFU, 0x00U, 0x08U, 0x00U, 0x00U, 0x00U};
      static const uint8_t wind_500[13] = {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
      static const uint8_t wind_160[13] = {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0xFCU, 0x01U, 0x00U, 0xA8U, 0x00U, 0x10U, 0x00U};
      static const uint8_t wind_161[29] = {0xC0U, 0x00U, 0x00U, 0x00U, 0x00U, 0xC0U, 0xFFU, 0xF0U, 0xC0U, 0x03U, 0x00U, 0x00U, 0x40U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
      static const uint8_t wind_162[29] = {0x27U, 0x00U, 0x00U, 0x00U, 0x00U, 0xC0U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
      static const uint8_t wind_1ba[21] = {0x00U, 0x00U, 0x00U, 0x00U, 0x88U, 0x02U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x01U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU};
      static const uint8_t wind_1e5[13] = {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x22U, 0x03U, 0x00U, 0x00U, 0x00U, 0x80U};
      static const uint8_t wind_1ea[29] = {0x08U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x0FU, 0x0FU, 0x00U};
      static const uint8_t wind_200[5] = {0x0CU, 0x40U, 0x1BU, 0x00U, 0x00U};
      static const uint8_t wind_1da[29] = {0x22U, 0x00U, 0x31U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
      const uint8_t *expected = NULL;
      unsigned int body_len = 0U;
      if (msg->addr == 0x1E0U) {
        expected = wind_1e0;
        body_len = sizeof(wind_1e0);
      } else if (msg->addr == 0x345U) {
        expected = wind_345;
        body_len = sizeof(wind_345);
      } else if (msg->addr == 0x38CU) {
        expected = wind_38c;
        body_len = sizeof(wind_38c);
      } else if (msg->addr == 0x100U) {
        expected = wind_100;
        body_len = sizeof(wind_100);
      } else if (msg->addr == 0x500U) {
        expected = wind_500;
        body_len = sizeof(wind_500);
      } else if (msg->addr == 0x160U) {
        expected = wind_160;
        body_len = sizeof(wind_160);
      } else if (msg->addr == 0x161U) {
        expected = wind_161;
        body_len = sizeof(wind_161);
      } else if (msg->addr == 0x162U) {
        expected = wind_162;
        body_len = sizeof(wind_162);
      } else if (msg->addr == 0x1BAU) {
        expected = wind_1ba;
        body_len = sizeof(wind_1ba);
      } else if (msg->addr == 0x1E5U) {
        expected = wind_1e5;
        body_len = sizeof(wind_1e5);
      } else if (msg->addr == 0x1EAU) {
        expected = wind_1ea;
        body_len = sizeof(wind_1ea);
      } else if (msg->addr == 0x200U) {
        expected = wind_200;
        body_len = sizeof(wind_200);
      } else if (msg->addr == 0x1DAU) {
        expected = wind_1da;
        body_len = sizeof(wind_1da);
      } else {
      }
      if ((msg->addr == 0x100U) || (msg->addr == 0x500U)) {
        tx &= !safety.vehicle_moving;
      }
      if (expected != NULL) {
        tx &= !safety.safety_rx_checks_invalid && aol_rx_healthy() && (GET_LEN(msg) == (body_len + 3U));
        for (unsigned int i = 0U; i < body_len; i++) {
          tx &= msg->data[i + 3U] == expected[i];
        }
      }
    }
    if ((msg->addr == 0x100U) && !hyundai_canfd_wind_long) {
      static const uint8_t ev9_heartbeat[24] = {
        0U, 0U, 0U, 0U, 0xFFU, 0U, 0x6FU, 0U, 0xE8U, 4U, 0U, 0U,
        0x12U, 1U, 3U, 0U, 0x55U, 0xFFU, 0xFFU, 0U, 0U, 0U, 0U, 0U,
      };
      static const uint8_t pe_heartbeat[24] = {
        0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0x1FU, 0xFFU, 0xFFU, 0x55U, 0xFFU, 0xFFU, 0x00U, 0xA8U, 0x00U, 0x00U, 0x00U,
      };
      for (int i = 3; i < 24; i++) {
        uint8_t expected = hyundai_canfd_pe_long ? pe_heartbeat[i] : ev9_heartbeat[i];
        if (i == 4) {
          expected = (uint8_t)((expected & 0xFEU) | (safety.brake_pressed ? 1U : 0U));
        } else if (i == 22) {
          expected = (uint8_t)((expected & 0xFEU) | (safety.gas_pressed ? 1U : 0U));
        } else {
          // The original caller changes only counter and physical pedal bits.
        }
        tx &= msg->data[i] == expected;
      }
    }
    if (tx && (msg->addr == 0x1A0U)) {
      const unsigned int raw_unsigned = (((unsigned int)msg->data[17] & 0x7U) << 8U) | (unsigned int)msg->data[16];
      const int raw = (int)raw_unsigned - 1023;
      const unsigned int val_unsigned = ((unsigned int)msg->data[18] << 4U) | ((unsigned int)msg->data[17] >> 4U);
      const int val = (int)val_unsigned - 1023;
      const bool inactive = (((msg->data[8] >> 4U) & 0x7U) == 0U) && (raw == 0) && (val == 0);
      hyundai_ev9_inactive_accel_count = inactive ? SAFETY_MIN(hyundai_ev9_inactive_accel_count + 1U, 10U) : 0U;
      if (hyundai_ev9_inactive_accel_count >= 10U) {
        safety.controls_allowed = false;
      }
    }
  }
  return tx;
}

static bool hyundai_canfd_tx_hook_checked(const CANPacket_t *msg) {
  bool tx = false;
  const bool ordinary_angle_mode = hyundai_ordinary_angle_stock || hyundai_santa_fe_stock_angle;
  const bool ordinary_angle_frame = ordinary_angle_mode && ((msg->addr == 0x110U) || (msg->addr == 0x362U));
  bool ordinary_angle_valid = true;
  const bool stock_angle_hda2 = hyundai_angle_aol_enabled && safety_setup.hyundai_canfd_lka_steer_msg && !hyundai_canfd_ccnc_ev_long;
  const bool independent_command = hyundai_angle_aol_enabled &&
    ((msg->addr == 0x50U) || (msg->addr == 0x110U) ||
     ((msg->addr == 0x12AU) && !hyundai_canfd_angle_observed_adas) || (msg->addr == 0xCBU));
  bool independent_active = false;
  if (independent_command) {
    independent_active = (msg->addr == 0xCBU) ? (((msg->data[3] >> 4U) & 0xFU) == 2U) : (((msg->data[9] >> 4U) & 3U) == 2U);
    if (independent_active) {
      const unsigned int len = GET_LEN(msg);
      const uint32_t xor_out = (len == 16U) ? 0x041DU : 0U;
      ordinary_angle_valid = (hyundai_ordinary_angle_permission_mask() != 0U) &&
        (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ xor_out));
      if (hyundai_ordinary_angle_counter_seen) {
        const uint8_t delta = (uint8_t)(msg->data[2] - hyundai_ordinary_angle_counter);
        ordinary_angle_valid &= (delta > 0U) && (delta <= 127U);
      }
    } else {
      if (stock_angle_hda2) {
        const uint32_t xor_out = (GET_LEN(msg) == 16U) ? 0x041DU : 0U;
        ordinary_angle_valid = hyundai_ordinary_angle_owner_current() &&
          (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ xor_out));
      }
      hyundai_ordinary_angle_release();
    }
  }
  if (stock_angle_hda2 && ((msg->addr == 0x2A4U) || (msg->addr == 0x362U))) {
    ordinary_angle_valid = hyundai_ordinary_angle_owner_current() &&
      (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg));
  }
  if (ordinary_angle_mode && !hyundai_angle_aol_enabled) {
    // Core whitelisting precedes this hook; relay is its only final denial.
    ordinary_angle_valid = !safety.relay_malfunction;
    if (ordinary_angle_frame) {
      // Recheck accepted-TX freshness before continuity, including a new 110.
      // An expired acquisition releases its counter and measured-angle baseline.
      const bool ordinary_angle_owner = hyundai_ordinary_angle_owner_current();
      ordinary_angle_valid &= (hyundai_ordinary_angle_permission_mask() != 0U) && (msg->bus == 0U) && (GET_LEN(msg) == 32U);
      if (msg->addr == 0x110U) {
        ordinary_angle_valid &= ((msg->data[9] >> 4U) & 0x3U) == 2U;
      }
      if (ordinary_angle_valid) {
        ordinary_angle_valid = hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg);
      }
      if ((msg->addr == 0x110U) && ordinary_angle_valid && hyundai_ordinary_angle_counter_seen) {
        const uint8_t delta = (uint8_t)(msg->data[2] - hyundai_ordinary_angle_counter);
        ordinary_angle_valid = (delta > 0U) && (delta <= 127U);
      }
      if (msg->addr == 0x362U) {
        ordinary_angle_valid &= ordinary_angle_owner;
      }
    }
  }
  if (ordinary_angle_valid && !((hyundai_canfd_ioniq6_long || hyundai_canfd_ccnc_ev_long) && safety.safety_rx_checks_invalid)) {
    tx = (msg->addr == 0x11AU) ? hyundai_daw_tx(msg) : hyundai_canfd_tx_hook_valid(msg);
  }
  if ((ordinary_angle_mode && !hyundai_angle_aol_enabled && (msg->addr == 0x110U) && tx) ||
      (independent_command && independent_active && tx)) {
    // Commit only after every shape, CRC, counter and actuation guard accepts.
    hyundai_ordinary_angle_owned = true;
    hyundai_ordinary_angle_accepted_ts = microsecond_timer_get();
    hyundai_ordinary_angle_counter_seen = true;
    hyundai_ordinary_angle_counter = msg->data[2];
  }
  if (((hyundai_angle_aol_enabled && independent_command) ||
       (hyundai_santa_fe_stock_angle && (msg->addr == 0x110U))) && !tx) {
    hyundai_ordinary_angle_release();
  }
  return tx;
}

#ifdef ALLOW_DEBUG
static bool hyundai_niro_mirror_tx(const CANPacket_t *msg) {
  const uint32_t now = microsecond_timer_get();
  bool valid = !(((msg->bus != 1U) || (GET_LEN(msg) != 24U) || !niro_mirror.source_valid || safety.relay_malfunction ||
      safety.safety_rx_checks_invalid || !hyundai_canfd_ioniq6_rx_healthy() ||
      (safety_get_ts_elapsed(now, niro_mirror.source_time) > 100000U) ||
      (hyundai_canfd_get_checksum(msg) != hyundai_common_canfd_compute_checksum(msg))));
  if (valid) {
    const uint8_t delta = (uint8_t)(msg->data[2] - niro_mirror.tx_count);
    valid = !niro_mirror.tx_seen || ((delta > 0U) && (delta <= 127U) && (safety_get_ts_elapsed(now, niro_mirror.tx_time) >= 40000U));
    if (valid) {
      uint8_t body[24] = {0};
      body[3] = 2U;
      body[7] = 0x88U;
      body[8] = 2U;
      body[16] = niro_mirror.lamp_bits;
      for (int i = 3; valid && (i < 24); ++i) {
        valid = msg->data[i] == body[i];
      }
    }
    if (valid) {
      niro_mirror.tx_seen = true;
      niro_mirror.tx_count = msg->data[2];
      niro_mirror.tx_time = now;
    }
  }
  return valid;
}
#endif

static bool hyundai_canfd_tx_hook_standard(const CANPacket_t *msg);

static bool hyundai_canfd_tx_hook_interceptor(const CANPacket_t *msg) {
  bool result = false;
  const uint32_t now = microsecond_timer_get();
  if (msg->addr == 0x1256U) {
    (void)hyundai_interceptor_permitted(&hyundai_interceptor, now, 100000U, false, false, false);
    const uint8_t features = safety_setup.hyundai_longitudinal ? 0x4FU : 3U;
    const bool valid = (msg->bus == 0U) && (GET_LEN(msg) == 8U) && !safety.relay_malfunction &&
                       (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ 0x5F29U)) &&
                       (msg->data[3] == 0U) && (msg->data[4] == 5U) &&
                       (msg->data[5] == 0U) && (msg->data[6] == 1U) && (msg->data[7] == features);
    if (valid && !hyundai_interceptor.requested && !safety.controls_allowed && !safety.vehicle_moving) {
      hyundai_interceptor_begin(&hyundai_interceptor, safety_setup.hyundai_longitudinal, now);
      hyundai_interceptor_scc_samples = 0U;
      hyundai_interceptor_scc_primed = false;
    }
    result = valid && hyundai_interceptor.requested;
  } else {
    static struct {
      uint16_t last_angle;
      uint16_t accepted_torque;
      uint32_t steering_ts;
    } feedback_state;
    const bool fresh = hyundai_interceptor_lfa_seen && hyundai_interceptor_fca_seen &&
                       (safety_get_ts_elapsed(now, hyundai_interceptor_lfa_ts) <= 100000U) &&
                       (safety_get_ts_elapsed(now, hyundai_interceptor_fca_ts) <= 100000U);
    const bool ordinary = !safety.safety_rx_checks_invalid && !safety.relay_malfunction && aol_rx_healthy();
    const bool allowed = hyundai_interceptor_permitted(&hyundai_interceptor, now, 100000U, ordinary, fresh,
                                                      hyundai_interceptor_emergency());
    const int panel = hyundai_interceptor_display_index(msg->addr);
    if (panel >= 0) {
      static const uint8_t lateral_owned[3][32] = {
        {0x00U, 0x00U, 0x00U, 0xC0U, 0x01U, 0x00U, 0x00U, 0x00U, 0x03U, 0x00U, 0x0FU, 0x3CU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0x0FU, 0x00U, 0x00U},
        {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},
        {0x00U, 0x00U, 0x00U, 0x80U, 0x00U, 0x80U, 0x01U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},
      };
      static const uint8_t long_owned[3][32] = {
        {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFCU, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xE0U, 0xFFU, 0xFFU, 0xFFU, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},
        {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0xFFU, 0x7FU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},
        {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},
      };
      const unsigned int len = (panel == 2) ? 16U : 32U;
      const uint16_t length_xor = (len == 16U) ? 0x041DU : 0U;
      const HyundaiInterceptorDisplay *source = &hyundai_interceptor_display[panel];
      bool safe = allowed && source->valid && (GET_LEN(msg) == len) &&
                  (safety_get_ts_elapsed(now, source->timestamp) <= 100000U);
      for (unsigned int i = 3U; i < len; i++) {
        const uint8_t owned = lateral_owned[panel][i] | (safety_setup.hyundai_longitudinal ? long_owned[panel][i] : 0U);
        safe &= ((msg->data[i] ^ source->raw[i]) & (uint8_t)~owned) == 0U;
      }
      result = safe && (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ length_xor));
    } else if (msg->addr == hyundai_canfd_get_lka_addr()) {
      const unsigned int len = safety_setup.hyundai_canfd_lka_steer_msg_alt ? 32U : 16U;
      const uint16_t length_xor = (len == 16U) ? 0x041DU : 0U;
      bool fits_camera = hyundai_interceptor_camera_seen && (GET_LEN(msg) == len) &&
                         (safety_get_ts_elapsed(now, hyundai_interceptor_camera_ts) <= 30000U);
      for (unsigned int i = 3U; i < len; i++) {
        uint8_t owned = (i == 5U) ? 0xFEU : ((i == 6U) ? 0x3FU : ((i == 7U) ? 1U : 0U));
        if (hyundai_interceptor_angle) {
          // The ADAS ECU receives angle feedback with steering gain zero.
          if ((i == 8U) || (i == 12U)) {
            owned = 0xFFU;
          } else if (i == 9U) {
            owned = 0x30U;
          } else if (i == 10U) {
            owned = 0xFCU;
          } else if (i == 11U) {
            owned = 0xFFU;
          } else {
          }
        }
        fits_camera &= ((msg->data[i] ^ hyundai_interceptor_camera[i]) & (uint8_t)~owned) == 0U;
      }
      const uint16_t torque_and_request = (uint16_t)(GET_BYTES_LE(msg, 5, 2) & 0x3FFEU);
      const uint16_t angle_bits = (uint16_t)(GET_BYTES_LE(msg, 10, 2) >> 2U);
      bool matched;
      if (hyundai_interceptor_angle) {
        matched = (torque_and_request == 0x0800U) && ((msg->data[9] & 0x30U) == 0x10U) &&
                  (angle_bits == feedback_state.last_angle) && (msg->data[12] == 0U) &&
                  ((msg->data[13] & 0x08U) == 0U) && (msg->data[8] == 100U);
      } else {
        matched = torque_and_request == feedback_state.accepted_torque;
      }
      const bool answer = hyundai_interceptor_feedback_pending && matched &&
                          (safety_get_ts_elapsed(now, feedback_state.steering_ts) <= 15000U);
      hyundai_interceptor_feedback_pending = false;
      const bool feedback = allowed && fits_camera && answer &&
        (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ length_xor));
      if (feedback) {
        hyundai_interceptor_feedback_sent = true;
        hyundai_interceptor_feedback_ts = now;
      }
      result = feedback;
    } else if (msg->addr == 0x1A0U) {
      const bool redirected = (hyundai_interceptor_scc_samples == 2U) &&
                              (safety_get_ts_elapsed(now, hyundai_interceptor_scc_acan_ts) <= 100000U) &&
                              (safety_get_ts_elapsed(now, hyundai_interceptor_scc_ecan_ts) > 100000U);
      if (allowed && hyundai_interceptor_scc_checksum(msg) && hyundai_canfd_tx_hook_checked(msg)) {
        if (redirected) {
          hyundai_interceptor_scc_owned = true;
          result = true;
        } else {
          // SunnyPilot's interceptor first needs to see the replacement on E-CAN.
          // Before ownership is observed, allow only an inactive parked SCC frame.
          bool neutral = true;
          for (unsigned int i = 3U; i < 32U; i++) {
            const uint8_t value = (i == 16U) ? 0xFFU : ((i == 17U) ? 0xF3U : ((i == 18U) ? 0x3FU : 0U));
            neutral &= msg->data[i] == value;
          }
          const bool parked = !safety.controls_allowed && !safety.vehicle_moving && hyundai_interceptor_park &&
                              (safety_get_ts_elapsed(now, hyundai_interceptor_gear_ts) <= 30000U);
          const bool recent_inactive = hyundai_interceptor_scc_inactive &&
                                       (safety_get_ts_elapsed(now, hyundai_interceptor_scc_ecan_ts) <= 100000U);
          const bool priming = !hyundai_interceptor_scc_owned && neutral && parked && recent_inactive;
          hyundai_interceptor_scc_primed |= priming;
          result = priming;
        }
      }
    } else if (hyundai_interceptor_angle && (msg->addr == 0xCBU)) {
      const bool stock_current = hyundai_interceptor_stock_angle_seen &&
                                  (safety_get_ts_elapsed(now, hyundai_interceptor_stock_angle_ts) <= 100000U);
      const bool active = (msg->data[3] >> 4U) == 2U;
      bool long_authority;
      if (hyundai_ev9_long_aol) {
        long_authority = (hyundai_ev9_long_aol_permission_mask() & 1U) != 0U;
      } else {
        long_authority = safety.controls_allowed && safety.vehicle_moving && hyundai_ordinary_angle_drive &&
                         !hyundai_ordinary_angle_eps_fault && !safety.brake_pressed && !safety.gas_pressed;
      }
      const bool authority = !active || (safety_setup.hyundai_longitudinal && long_authority) ||
                             (!safety_setup.hyundai_longitudinal && (hyundai_ordinary_angle_permission_mask() != 0U));
      const uint32_t angle_word = GET_BYTES_LE(msg, 4, 2) & 0x3FFFU;
      const int angle = to_signed((int)angle_word, 14);
      const int bound = (hyundai_canfd_angle_model == 10U) ? 1750 : 1400;
      hyundai_interceptor_feedback_pending = allowed && stock_current && authority &&
        (!active || ((angle <= bound) && (angle >= -bound))) &&
        (hyundai_canfd_get_checksum(msg) == hyundai_common_canfd_compute_checksum(msg)) &&
        hyundai_canfd_tx_hook_checked(msg);
      if (hyundai_interceptor_feedback_pending) {
        feedback_state.last_angle = (uint16_t)(GET_BYTES_LE(msg, 4, 2) & 0x3FFFU);
        feedback_state.steering_ts = now;
      }
      result = hyundai_interceptor_feedback_pending;
    } else if (!hyundai_interceptor_angle && (msg->addr == 0x12AU)) {
      hyundai_interceptor_feedback_pending = allowed && hyundai_canfd_tx_hook_checked(msg);
      if (hyundai_interceptor_feedback_pending) {
        feedback_state.accepted_torque = (uint16_t)(GET_BYTES_LE(msg, 5, 2) & 0x3FFEU);
        feedback_state.steering_ts = now;
      }
      result = hyundai_interceptor_feedback_pending;
    } else {
      result = hyundai_canfd_tx_hook_standard(msg);
    }
  }
  return result;
}

#ifdef ALLOW_DEBUG
static bool hyundai_carnival_adrv_tx(const CANPacket_t *msg) {
  static const uint8_t body_100[21] = {0x00U, 0xFDU, 0xFFU, 0xE8U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x87U, 0x3BU, 0x00U, 0x00U, 0x00U, 0xFFU, 0xFFU, 0x00U, 0x08U, 0x00U, 0x00U, 0x00U};
  static const uint8_t hybrid_body_100[21] = {0x00U, 0xFFU, 0xFFU, 0x3CU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x52U, 0x02U, 0x00U, 0x00U, 0x00U, 0xFFU, 0xFFU, 0x00U, 0x08U, 0x00U, 0x00U, 0x00U};
  static const uint8_t body_500[13] = {0U, 0U, 0U, 0U, 0U, 0U, 0U, 0U, 0U, 0U, 0U, 0U, 0U};
  static const uint8_t body_161[29] = {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xC0U, 0xFFU, 0xF0U, 0xC0U, 0x03U, 0x00U, 0x00U, 0x40U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
  static const uint8_t hybrid_body_161[29] = {0xC0U, 0x00U, 0x00U, 0x00U, 0x00U, 0xC0U, 0xFFU, 0xF0U, 0xC0U, 0x03U, 0x00U, 0x00U, 0x40U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
  static const uint8_t body_162[29] = {0x26U, 0x00U, 0x00U, 0x00U, 0x00U, 0xC0U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
  static const uint8_t hybrid_body_162[29] = {0x27U, 0x00U, 0x00U, 0x00U, 0x00U, 0xC0U, 0xFFU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
  static const uint8_t body_1e5[13] = {0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x22U, 0x03U, 0x00U, 0x00U, 0x00U, 0x80U};
  static const uint8_t body_38c[29] = {0xF7U, 0x9FU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U};
  const uint8_t *expected = NULL;
  unsigned int body_len = 0U;
  bool allowed = true;
  if (msg->addr == 0x100U) {
    expected = hyundai_carnival_hybrid_long ? hybrid_body_100 : body_100;
    body_len = sizeof(body_100);
  } else if (msg->addr == 0x500U) {
    expected = body_500;
    body_len = sizeof(body_500);
  } else if (msg->addr == 0x161U) {
    expected = hyundai_carnival_hybrid_long ? hybrid_body_161 : body_161;
    body_len = sizeof(body_161);
  } else if (msg->addr == 0x162U) {
    expected = hyundai_carnival_hybrid_long ? hybrid_body_162 : body_162;
    body_len = sizeof(body_162);
  } else if (msg->addr == 0x1E5U) {
    expected = body_1e5;
    body_len = sizeof(body_1e5);
  } else if (msg->addr == 0x38CU) {
    expected = body_38c;
    body_len = sizeof(body_38c);
  } else {
  }
  if (expected != NULL) {
    const uint32_t xor_out = (body_len == 13U) ? (uint32_t)0x041DU : (uint32_t)0U;
    allowed = !safety.relay_malfunction && !safety.safety_rx_checks_invalid && aol_rx_healthy() &&
              (GET_LEN(msg) == (body_len + 3U)) &&
              (hyundai_canfd_get_checksum(msg) == (hyundai_common_canfd_compute_checksum(msg) ^ xor_out));
    if ((msg->addr == 0x100U) || (msg->addr == 0x500U)) {
      allowed = allowed && !safety.vehicle_moving;
    }
    for (unsigned int i = 0U; allowed && (i < body_len); i++) {
      const bool drive_state = (msg->addr == 0x1E5U) && (i == 8U) && (msg->data[i + 3U] == 0x02U);
      allowed = drive_state || (msg->data[i + 3U] == expected[i]);
    }
  }
  return allowed;
}
#endif

static bool hyundai_canfd_tx_hook_standard(const CANPacket_t *msg) {

  bool allowed;
#ifdef ALLOW_DEBUG
  if (niro_mirror.active && (msg->addr == 0x1BAU)) {
    allowed = hyundai_niro_mirror_tx(msg);
  } else
#endif
  {
#if defined(ALLOW_DEBUG) && !defined(STM32F4)
  if (hyundai_kona_ccnc_feedback && (msg->addr == 0x12AU)) {
    const uint32_t now = microsecond_timer_get();
    const uint8_t delta = (uint8_t)(msg->data[2] - hyundai_kona_host.counter);
    const bool advancing = !hyundai_kona_host.seen ||
                           (safety_get_ts_elapsed(now, hyundai_kona_host.ts) > 50000U) ||
                           ((delta > 0U) && (delta <= 127U));
    const bool active = ((msg->data[5] & 0xFEU) != 0U) || ((msg->data[6] & 0x3FU) != 8U);
    const bool camera_current = hyundai_kona_camera.seen &&
                                (safety_get_ts_elapsed(now, hyundai_kona_camera.ts) <= 50000U);
    allowed = !safety.relay_malfunction && advancing && hyundai_kona_lfa_valid(msg) &&
              (!active || (!safety.safety_rx_checks_invalid && aol_rx_healthy() &&
                           lateral_controls_allowed() && camera_current)) &&
              hyundai_canfd_tx_hook_checked(msg);
    if (allowed) {
      hyundai_kona_host.seen = true;
      hyundai_kona_host.counter = msg->data[2];
      hyundai_kona_host.ts = now;
    }
  } else
#endif
  {
    allowed = hyundai_canfd_tx_hook_checked(msg);
  }
  }
#ifdef ALLOW_DEBUG
  if (hyundai_carnival_gas_long || hyundai_carnival_hybrid_long) {
    allowed = allowed && hyundai_carnival_adrv_tx(msg);
  }
#endif
  return allowed;
}

static bool hyundai_canfd_tx_hook(const CANPacket_t *msg) {
  return hyundai_interceptor_enabled ? hyundai_canfd_tx_hook_interceptor(msg) : hyundai_canfd_tx_hook_standard(msg);
}

static void hyundai_canfd_reset_ioniq6_state(void) {
  hyundai_canfd_ioniq6_long = false;
  aol_ioniq6_long = false;
  hyundai_stock_torque_aol = false;
  aol_ioniq6_enable_reset();
  safety.aol_optional_release_capable = false;
  aol_optional_release_policy = false;
  aol_optional_release_neutral = false;
  aol_optional_release_counter_seen = false;
  aol_optional_release_previous = 0U;
  aol_optional_release_pending = false;
  aol_optional_release_latch = false;

  hyundai_canfd_torque_ev_long = false;
  hyundai_canfd_lkas_damping_100 = false;
  hyundai_canfd_ioniq6_lfa_unpaired = false;
  hyundai_canfd_ioniq6_lfa_ts = 0U;
  hyundai_canfd_gv60_long = false;
  hyundai_canfd_gv60_heartbeat_seen = false;
  hyundai_canfd_gv60_heartbeat_counter = 0U;
  hyundai_canfd_ioniq6_heartbeat_seen = false;
  hyundai_canfd_ioniq6_heartbeat_counter = 0U;
  hyundai_canfd_ioniq6_bsm_wheel_valid = false;
  hyundai_canfd_ioniq6_bsm_wheel_seen = false;
  hyundai_canfd_ioniq6_bsm_wheel_counter = 0U;
  hyundai_canfd_ioniq6_bsm_wheel_ts = 0U;
  hyundai_canfd_ioniq6_corner_valid = false;
  hyundai_canfd_ioniq6_corner_counter_seen = false;
  hyundai_canfd_ioniq6_corner_counter = 0U;
  hyundai_canfd_ioniq6_corner_bits = 0U;
  hyundai_canfd_ioniq6_corner_ts = 0U;
  hyundai_canfd_ioniq6_lamp_valid = false;
  hyundai_canfd_ioniq6_left_lamp = false;
  hyundai_canfd_ioniq6_right_lamp = false;
  hyundai_canfd_ioniq6_lamp_ts = 0U;
  hyundai_canfd_ioniq6_left_lamp_off_ts = 0U;
  hyundai_canfd_ioniq6_right_lamp_off_ts = 0U;
  hyundai_canfd_ioniq6_bsm_counter_seen = false;
  hyundai_canfd_ioniq6_bsm_counter = 0U;
  hyundai_canfd_ioniq6_bsm_pair_pending = false;
  hyundai_canfd_ioniq6_bsm_pair_counter = 0U;
  hyundai_canfd_ioniq6_bsm_pair_ts = 0U;
}

static bool hyundai_canfd_angle_aol_capacity(safety_config *ret) {
  const bool bounded = (ret->tx_msgs_len > 0) && (ret->tx_msgs_len <= 64);
  if (!bounded) {
    ret->rx_checks_len = 0;
    ret->tx_msgs_len = 0;
  }
  return bounded;
}

static safety_config hyundai_canfd_init_validated(uint16_t supplied_param) {
  uint16_t param = supplied_param;
  const uint16_t HYUNDAI_PARAM_LONGITUDINAL = 4U;
  const uint16_t HYUNDAI_PARAM_CANFD_LKA_STEER_MSG_ALT = 128;
  const uint16_t HYUNDAI_PARAM_CANFD_ALT_BUTTONS = 32;
  const uint16_t HYUNDAI_PARAM_CARNIVAL_ALT_RESUME = 8192U;
  const uint16_t HYUNDAI_PARAM_CANFD_ANGLE = 16384U;
  const uint16_t HYUNDAI_PARAM_ANGLE_OBSERVED_ADAS = 512U;
  const uint16_t HYUNDAI_PARAM_ANGLE_CCNC_MODEL_BANK = 1024U;
  const uint16_t HYUNDAI_PARAM_ANGLE_MODEL_BANK = 8192U;
  const uint16_t HYUNDAI_PARAM_ANGLE_MODEL_MASK = 2048U | 4096U | HYUNDAI_PARAM_ANGLE_MODEL_BANK;
  const uint16_t HYUNDAI_PARAM_ANGLE_TOPOLOGY_MASK = 8U | 16U | 32U | 128U;
  // Bit 13 names Dom's explicit Carnival/GV70 camera damping calibration only
  // under torque LKA + LONG. Other uses of the bit retain their original meaning.
  const uint16_t damping_profile_mask = HYUNDAI_PARAM_CANFD_ANGLE | 16U | HYUNDAI_PARAM_LONGITUDINAL | 8192U;
  hyundai_canfd_lkas_damping_100 = (param & damping_profile_mask) == (16U | HYUNDAI_PARAM_LONGITUDINAL | 8192U);
  const bool carnival_hybrid_long_requested = (param == 0x20B6U) || (param == 0x28B6U);
  const bool sorento_mes_long = (param == 0x00B4U) || (param == 0x08B4U);
  const bool carnival_long_requested = (param == 0x20B4U) || (param == 0x28B4U) || carnival_hybrid_long_requested;
#ifdef ALLOW_DEBUG
  hyundai_carnival_gas_long = carnival_long_requested && !carnival_hybrid_long_requested;
  hyundai_carnival_hybrid_long = carnival_hybrid_long_requested;
#endif

  if (hyundai_canfd_lkas_damping_100) {
    param &= (uint16_t)~8192U;
  }
  const bool angle_requested = GET_FLAG(param, HYUNDAI_PARAM_CANFD_ANGLE);
  const bool ioniq6_stock_aol_requested = hyundai_canfd_stock_torque_aol_param(param);
#ifdef ALLOW_DEBUG
  const bool torque_long_aol_requested = ((carnival_long_requested && ((param & 0x0800U) != 0U)) || hyundai_canfd_torque_long_aol_param(param)) && ((unsigned int)safety.alternative_experience == 32U);
#else
  const bool torque_long_aol_requested = false;
#endif
  const bool angle_aol_requested = hyundai_canfd_angle_aol_param(param) && ((unsigned int)safety.alternative_experience == 32U);
  const bool pe_requested = (param == HYUNDAI_IONIQ5_PE_STOCK_PARAM) && (((unsigned int)safety.alternative_experience == 0U) || angle_aol_requested);
  const bool ev9_requested = (param == HYUNDAI_EV9_STOCK_PARAM) && (((unsigned int)safety.alternative_experience == 0U) || angle_aol_requested);
  const bool ev6_hda2_requested = (param == HYUNDAI_EV6_HDA2_STOCK_PARAM) && ((safety.alternative_experience == 0) || angle_aol_requested);
  const bool ordinary_angle_requested = pe_requested || ev9_requested || ev6_hda2_requested;
#ifdef ALLOW_DEBUG
  const bool ev9_long_requested = (param == HYUNDAI_EV9_LONG_PARAM) &&
                                  (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
  const bool pe_long_requested = (param == HYUNDAI_IONIQ5_PE_LONG_PARAM) &&
    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
#else
  const bool ev9_long_requested = false;
  const bool pe_long_requested = false;
#endif
#ifdef ALLOW_DEBUG
  const bool wind_long_requested = (param == HYUNDAI_EV6_HDA2_VOACC_PARAM) &&
                                    (((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U));
  const bool ccnc_long_requested = ev9_long_requested || pe_long_requested || wind_long_requested;
#else
  const bool wind_long_requested = false;
  const bool ccnc_long_requested = false;
#endif
  const uint16_t angle_strip_mask = HYUNDAI_PARAM_CANFD_ANGLE | HYUNDAI_PARAM_ANGLE_CCNC_MODEL_BANK | HYUNDAI_PARAM_ANGLE_MODEL_MASK |
                                    HYUNDAI_PARAM_ANGLE_OBSERVED_ADAS;
#ifdef ALLOW_DEBUG
  const bool gv60_long_requested = hyundai_canfd_gv60_long_param(param);
  const bool ioniq6_long_requested = GET_FLAG(param, 32768U) && !gv60_long_requested;
#endif
  // Model selector bits are shared with ordinary-mode metadata, but never passed
  // to common init as those meanings when the angle discriminator is present.
#ifdef ALLOW_DEBUG
  uint16_t common_param = (ioniq6_stock_aol_requested || torque_long_aol_requested) ? (param & (uint16_t)~2048U) : param;
  if (angle_requested) {
    common_param = param & (uint16_t)~angle_strip_mask;
  } else if (gv60_long_requested) {
    common_param = param & (uint16_t)~0x9000U;
  } else if (ioniq6_long_requested) {
    const uint16_t ioniq6_strip_mask = 32768U | 2048U;
    common_param = param & (uint16_t)~ioniq6_strip_mask;
  } else {
    // Ordinary safety parameters have no profile-specific bits to strip.
  }
#else
  const uint16_t common_param = angle_requested ? (uint16_t)(param & (uint16_t)~angle_strip_mask) :
                                (uint16_t)(ioniq6_stock_aol_requested ? (param & (uint16_t)~2048U) : param);
#endif

  static const CanMsg HYUNDAI_CANFD_LKA_STEER_MSG_TX_MSGS[] = {
    HYUNDAI_CANFD_LKA_STEER_MSG_COMMON_TX_MSGS(0, 1)
  };
  static const CanMsg HYUNDAI_CANFD_LKA_STEER_MSG_CARNIVAL_TX_MSGS[] = {
    HYUNDAI_CANFD_LKA_STEER_MSG_COMMON_TX_MSGS(0, 1)
    {0x1AA, 1, 16, .check_relay = false},
  };

  static const CanMsg HYUNDAI_CANFD_LKA_STEER_MSG_ALT_TX_MSGS[] = {
    HYUNDAI_CANFD_LKA_STEER_MSG_ALT_COMMON_TX_MSGS(0, 1)
  };
  static const CanMsg HYUNDAI_CANFD_ANGLE_LFA_TX_MSGS[] = {
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2)
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0x160, 0, 16, .check_relay = false}, // stock camera warning
  };
  static const CanMsg HYUNDAI_CANFD_ANGLE_LFA_ADAS_TX_MSGS[] = {
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2)
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0xCB, 0, 24, .check_relay = true},  // ADAS_CMD angle control (current DBC: LFA_ALT)
    {0x160, 0, 16, .check_relay = false}, // stock camera warning
  };
  static const CanMsg HYUNDAI_CANFD_ANGLE_LFA_ALT_BUTTONS_TX_MSGS[] = {
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0x160, 0, 16, .check_relay = false},
  };
  static const CanMsg HYUNDAI_CANFD_ANGLE_LFA_ALT_BUTTONS_ADAS_TX_MSGS[] = {
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0xCB, 0, 24, .check_relay = true},
    {0x160, 0, 16, .check_relay = false},
  };
  // Stock-SCC CCNC angle SUVs re-emit only the paired camera display sample.
  // These lists deliberately omit legacy 0x160, diagnostic and MDPS traffic.
  static const CanMsg HYUNDAI_CANFD_ANGLE_CCNC_LFA_TX_MSGS[] = {
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2)
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0x161, 0, 32, .check_relay = true},
    {0x162, 0, 32, .check_relay = true},
  };
  static const CanMsg HYUNDAI_CANFD_ANGLE_CCNC_LFA_ADAS_TX_MSGS[] = {
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2)
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0xCB, 0, 24, .check_relay = true},
    {0x161, 0, 32, .check_relay = true},
    {0x162, 0, 32, .check_relay = true},
  };
  static const CanMsg HYUNDAI_CANFD_ANGLE_CCNC_LFA_ALT_BUTTONS_TX_MSGS[] = {
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0x161, 0, 32, .check_relay = true},
    {0x162, 0, 32, .check_relay = true},
  };
  static const CanMsg HYUNDAI_CANFD_ANGLE_CCNC_LFA_ALT_BUTTONS_ADAS_TX_MSGS[] = {
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
    {0xCB, 0, 24, .check_relay = true},
    {0x161, 0, 32, .check_relay = true},
    {0x162, 0, 32, .check_relay = true},
  };
  static const CanMsg HYUNDAI_CANFD_LKA_STEER_MSG_ALT_CARNIVAL_TX_MSGS[] = {
    HYUNDAI_CANFD_LKA_STEER_MSG_ALT_COMMON_TX_MSGS(0, 1)
    {0x1AA, 1, 16, .check_relay = false},
  };

#define HYUNDAI_CANFD_LKA_STEER_MSG_LONG_TX_MSGS_BODY \
    HYUNDAI_CANFD_LKA_STEER_MSG_COMMON_TX_MSGS(0, 1) \
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(1) \
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(1, true) \
    {0x51,  0, 32, .check_relay = false}, /* ADRV_0x51 */ \
    {0x730, 1,  8, .check_relay = false}, /* tester present for ADAS ECU disable */ \
    {0x160, 1, 16, .check_relay = false}, /* ADRV_0x160 */ \
    {0x1EA, 1, 32, .check_relay = false}, /* ADRV_0x1ea */ \
    {0x200, 1,  8, .check_relay = false}, /* ADRV_0x200 */ \
    {0x345, 1,  8, .check_relay = false}, /* ADRV_0x345 */ \
    {0x1DA, 1, 32, .check_relay = false}, /* ADRV_0x1da */
  static const CanMsg HYUNDAI_CANFD_LKA_STEER_MSG_LONG_TX_MSGS[] = {
    HYUNDAI_CANFD_LKA_STEER_MSG_LONG_TX_MSGS_BODY
  };
#define HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS_BODY \
    HYUNDAI_CANFD_LKA_STEER_MSG_ALT_COMMON_TX_MSGS(0, 1) \
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(1) \
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(1, true) \
    {0x51,  0, 32, .check_relay = false}, /* ADRV_0x51 */ \
    {0x730, 1,  8, .check_relay = false}, /* tester present for ADAS ECU disable */ \
    {0x160, 1, 16, .check_relay = false}, /* ADRV_0x160 */ \
    {0x1EA, 1, 32, .check_relay = false}, /* ADRV_0x1ea */ \
    {0x200, 1,  8, .check_relay = false}, /* ADRV_0x200 */ \
    {0x345, 1,  8, .check_relay = false}, /* ADRV_0x345 */ \
    {0x1DA, 1, 32, .check_relay = false}, /* ADRV_0x1da */
  static const CanMsg HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS[] = {
    HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS_BODY
  };

  static const CanMsg HYUNDAI_CANFD_LFA_STEERING_TX_MSGS[] = {
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2)
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, false)
  };

  // ADRV_0x160 is checked for radar liveness
  static const CanMsg HYUNDAI_CANFD_LFA_STEERING_LONG_TX_MSGS[] = {
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2)
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0)
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, true)
    {0x160, 0, 16, .check_relay = true},  // ADRV_0x160
    {0x7D0, 0, 8, .check_relay = false},  // tester present for radar ECU disable
  };

  // Camera SCC retains the factory ADRV_0x160 collision-assist message.
#define HYUNDAI_CANFD_LFA_STEERING_CAMERA_SCC_TX_MSGS(longitudinal) \
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2) \
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0) \
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, (longitudinal))

// Ordinary CCNC without an ADAS steering ECU substitutes its two stock camera
// display frames for the older 0x160 warning frame. No camera/MDPS support
// traffic or LKA/angle-steering actuation is added by this topology.
#define HYUNDAI_CANFD_CCNC_CAMERA_SCC_TX_MSGS(longitudinal) \
    HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(2) \
    HYUNDAI_CANFD_LFA_STEERING_COMMON_TX_MSGS(0) \
    HYUNDAI_CANFD_SCC_CONTROL_COMMON_TX_MSGS(0, (longitudinal)) \
    {0x161, 0, 32, .check_relay = true}, /* CCNC_0x161 */ \
    {0x162, 0, 32, .check_relay = true}, /* CCNC_0x162 */ \

  hyundai_common_init(common_param);

  safety_setup.hyundai_canfd_alt_buttons = GET_FLAG(param, HYUNDAI_PARAM_CANFD_ALT_BUTTONS);
  hyundai_canfd_carnival_alt_resume = !angle_requested && GET_FLAG(common_param, HYUNDAI_PARAM_CARNIVAL_ALT_RESUME) &&
                                     safety_setup.hyundai_canfd_alt_buttons && !GET_FLAG(common_param, HYUNDAI_PARAM_LONGITUDINAL) && !safety_setup.hyundai_longitudinal;
  hyundai_canfd_carnival_source_valid = false;
  hyundai_canfd_carnival_previous_valid = false;
  hyundai_canfd_carnival_counter_seen = false;
  hyundai_canfd_carnival_counter_consumed = false;
  hyundai_canfd_carnival_source_ts = 0U;
  safety_setup.hyundai_canfd_lka_steer_msg_alt = GET_FLAG(param, HYUNDAI_PARAM_CANFD_LKA_STEER_MSG_ALT);
  hyundai_canfd_angle_steering = false;
  hyundai_canfd_angle_observed_adas = false;
  hyundai_canfd_angle_model = 0U;
#ifdef ALLOW_DEBUG
  hyundai_canfd_ioniq6_long = ioniq6_long_requested;
  hyundai_canfd_torque_ev_long = (param == 0x0015U) || (param == 0x0095U) || (torque_long_aol_requested && GET_FLAG(param, 16U) && !carnival_long_requested && !sorento_mes_long) || gv60_long_requested;
#endif
  hyundai_torque_aol_cancel_preserves_lateral = ioniq6_stock_aol_requested || torque_long_aol_requested ||
                                               (param == 0x8815U) || (param == 0x8895U);
  safety.aol_optional_release_capable = torque_long_aol_requested;
  hyundai_stock_torque_aol = ioniq6_stock_aol_requested;
  aol_ioniq6_long = ioniq6_stock_aol_requested || torque_long_aol_requested || (param == 0x8815U) || (param == 0x8895U);
  if (aol_ioniq6_long) {
    static const AolSafetyPolicy aol_ioniq6_policy = {
      .reset = aol_ioniq6_reset,
      .host_request = aol_ioniq6_host_request,
      .request_mask = aol_ioniq6_request_mask,
      .permission_mask = aol_ioniq6_permission_mask,
      .rx_invalid = aol_ioniq6_rx_invalid,
    };
    aol_policy = &aol_ioniq6_policy;
  }
  const uint16_t HYUNDAI_PARAM_CCNC = 1024U;
  const bool hyundai_canfd_ccnc = !angle_requested && GET_FLAG(param, HYUNDAI_PARAM_CCNC) && safety_setup.hyundai_camera_scc && !safety_setup.hyundai_canfd_lka_steer_msg;

  safety_config ret = {0};
  if (angle_requested) {
    // The unbanked seven models retain their exact 60 raw profiles. Angle-only
    // bit 10 selects CCNC geometry 0/1; Sportage permits documented camera
    // topology only. Observed 0xCB applies only to camera-LFA in either bank.
    const uint16_t topology = param & HYUNDAI_PARAM_ANGLE_TOPOLOGY_MASK;
    const bool topology_valid = (topology == 16U) || (topology == (16U | 128U)) ||
                                (topology == 8U) || (topology == (8U | 32U));
    const uint16_t angle_allowed_mask = HYUNDAI_PARAM_CANFD_ANGLE | HYUNDAI_PARAM_ANGLE_CCNC_MODEL_BANK | HYUNDAI_PARAM_ANGLE_MODEL_MASK |
                                        HYUNDAI_PARAM_ANGLE_OBSERVED_ADAS |
                                        HYUNDAI_PARAM_ANGLE_TOPOLOGY_MASK | 1U | 2U;
    const uint8_t model = (uint8_t)((param & HYUNDAI_PARAM_ANGLE_MODEL_MASK) >> 11U);
    const bool ccnc_bank = GET_FLAG(param, HYUNDAI_PARAM_ANGLE_CCNC_MODEL_BANK);
    const bool ev6_stock_profile = (param == 0x7809U) || (param == 0x7829U) || ev6_hda2_requested;
    const bool model_ev = ordinary_angle_requested || (!ccnc_bank && ((model == 1U) || (model == 3U) || ev6_stock_profile));
    const bool model_hybrid_capable = (!ccnc_bank && (model >= 4U) && (model <= 6U)) || (ccnc_bank && (model == 0U));
    const bool ev_flag = GET_FLAG(param, 1U);
    const bool hybrid_flag = GET_FLAG(param, 2U);
    const bool observed_adas = GET_FLAG(param, HYUNDAI_PARAM_ANGLE_OBSERVED_ADAS);
    const uint16_t invalid_angle_bits = (uint16_t)~angle_allowed_mask;
    const bool invalid_ccnc_model = !ordinary_angle_requested && ((model > 1U) || ((model == 1U) && ((topology & 8U) == 0U)));
    const bool invalid_model = (ccnc_bank && invalid_ccnc_model) || (!ccnc_bank && (model == 7U) && !ev6_stock_profile);
    const bool valid_angle = topology_valid && ((param & invalid_angle_bits) == 0U) && !invalid_model &&
                             (ev_flag == model_ev) && (!hybrid_flag || model_hybrid_capable) &&
                             (!observed_adas || ((topology & 8U) != 0U));
    if (valid_angle || ccnc_long_requested) {
    hyundai_canfd_angle_steering = true;
    hyundai_canfd_angle_observed_adas = observed_adas;
    hyundai_canfd_angle_model = (pe_requested || pe_long_requested) ? 10U : (ev9_requested || ev9_long_requested) ? 11U : ccnc_bank ? (uint8_t)(7U + model) : ((ev6_stock_profile || wind_long_requested) ? 9U : model);
    static RxCheck hyundai_canfd_angle_lka_rx_checks[] = {
      HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(1)
      HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
    };
    static RxCheck hyundai_canfd_banked_lka_ice_rx_checks[] = {
      HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x100)
      HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
    };
    static RxCheck hyundai_canfd_banked_lka_hybrid_rx_checks[] = {
      HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x105)
      HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
    };
    static RxCheck hyundai_canfd_banked_lfa_ice_rx_checks[] = {
      HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x100)
      HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
    };
    static RxCheck hyundai_canfd_banked_lfa_hybrid_rx_checks[] = {
      HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x105)
      HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
    };
    static RxCheck hyundai_canfd_banked_lfa_alt_ice_rx_checks[] = {
      HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x100)
      HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
    };
    static RxCheck hyundai_canfd_banked_lfa_alt_hybrid_rx_checks[] = {
      HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x105)
      HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
    };
    if (topology == 16U) {
      ret = BUILD_SAFETY_CFG(hyundai_canfd_angle_lka_rx_checks, HYUNDAI_CANFD_LKA_STEER_MSG_TX_MSGS);
    } else if (topology == (16U | 128U)) {
      static const CanMsg santa_fe_stock_angle_tx_msgs[] = {
        HYUNDAI_CANFD_CRUISE_BUTTON_TX_MSGS(1)
        {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
        {0x362, 0, 32, .check_relay = true, .disable_static_blocking = true},
      };
      hyundai_santa_fe_stock_angle = (param == 0x4492U) && (safety.alternative_experience == 0);
      ret = BUILD_SAFETY_CFG(hyundai_canfd_angle_lka_rx_checks, HYUNDAI_CANFD_LKA_STEER_MSG_ALT_TX_MSGS);
      if (hyundai_santa_fe_stock_angle) {
        SET_TX_MSGS(santa_fe_stock_angle_tx_msgs, ret);
      }
    } else if (topology == 8U) {
      static RxCheck hyundai_canfd_angle_lfa_rx_checks[] = {
        HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
      };
      if (ccnc_bank) {
        ret = observed_adas ? BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_rx_checks, HYUNDAI_CANFD_ANGLE_CCNC_LFA_ADAS_TX_MSGS) :
                              BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_rx_checks, HYUNDAI_CANFD_ANGLE_CCNC_LFA_TX_MSGS);
      } else {
        ret = observed_adas ? BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_rx_checks, HYUNDAI_CANFD_ANGLE_LFA_ADAS_TX_MSGS) :
                              BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_rx_checks, HYUNDAI_CANFD_ANGLE_LFA_TX_MSGS);
      }
    } else {
      static RxCheck hyundai_canfd_angle_lfa_alt_rx_checks[] = {
        HYUNDAI_CANFD_ALT_BUTTONS_RX_CHECKS(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
      };
      if (ccnc_bank) {
        ret = observed_adas ? BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_alt_rx_checks, HYUNDAI_CANFD_ANGLE_CCNC_LFA_ALT_BUTTONS_ADAS_TX_MSGS) :
                              BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_alt_rx_checks, HYUNDAI_CANFD_ANGLE_CCNC_LFA_ALT_BUTTONS_TX_MSGS);
      } else {
        ret = observed_adas ? BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_alt_rx_checks, HYUNDAI_CANFD_ANGLE_LFA_ALT_BUTTONS_ADAS_TX_MSGS) :
                              BUILD_SAFETY_CFG(hyundai_canfd_angle_lfa_alt_rx_checks, HYUNDAI_CANFD_ANGLE_LFA_ALT_BUTTONS_TX_MSGS);
      }
    }
    if (!ordinary_angle_requested && (model_hybrid_capable || ccnc_bank)) {
      if ((topology == 16U) || (topology == (16U | 128U))) {
        if (hybrid_flag) {
          SET_RX_CHECKS(hyundai_canfd_banked_lka_hybrid_rx_checks, ret);
        } else {
          SET_RX_CHECKS(hyundai_canfd_banked_lka_ice_rx_checks, ret);
        }
      } else if (topology == 8U) {
        if (hybrid_flag) {
          SET_RX_CHECKS(hyundai_canfd_banked_lfa_hybrid_rx_checks, ret);
        } else {
          SET_RX_CHECKS(hyundai_canfd_banked_lfa_ice_rx_checks, ret);
        }
      } else {
        if (hybrid_flag) {
          SET_RX_CHECKS(hyundai_canfd_banked_lfa_alt_hybrid_rx_checks, ret);
        } else {
          SET_RX_CHECKS(hyundai_canfd_banked_lfa_alt_ice_rx_checks, ret);
        }
      }
    }
    if (ccnc_long_requested) {
      static RxCheck ev9_long_rx_checks[] = {
        HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x35)
      };
      static const CanMsg ev9_long_tx_msgs[] = {
        {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
        {0x362, 0, 32, .check_relay = true, .disable_static_blocking = true},
        {0x1CF, 1, 8, .check_relay = false},
        {0xCB, 1, 24, .check_relay = false},
        {0x12A, 1, 16, .check_relay = false},
        {0x1E0, 1, 16, .check_relay = false},
        {0x1A0, 1, 32, .check_relay = true},
        {0x1BA, 1, 24, .check_relay = false},
        {0x1E5, 1, 16, .check_relay = false},
        {0x100, 0, 24, .check_relay = false},
        {0x730, 1, 8, .check_relay = false},
        {0x160, 1, 16, .check_relay = false},
        {0x161, 1, 32, .check_relay = false},
        {0x162, 1, 32, .check_relay = false},
        {0x1EA, 1, 32, .check_relay = false},
        {0x200, 1, 8, .check_relay = false},
        {0x345, 1, 8, .check_relay = false},
        {0x38C, 1, 32, .check_relay = false},
        {0x1DA, 1, 32, .check_relay = false},
      };
      ret = BUILD_SAFETY_CFG(ev9_long_rx_checks, ev9_long_tx_msgs);
      static const CanMsg pe_long_tx_msgs[] = {
        {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
        {0x362, 0, 32, .check_relay = true, .disable_static_blocking = true},
        {0x1CF, 1, 8, .check_relay = false},
        {0xCB, 1, 24, .check_relay = true, .check_relay_immediately = true},
        {0x12A, 1, 16, .check_relay = true, .check_relay_immediately = true},
        {0x1E0, 1, 16, .check_relay = true, .check_relay_immediately = true},
        {0x1A0, 1, 32, .check_relay = true, .check_relay_immediately = true},
        {0x1BA, 1, 24, .check_relay = true, .check_relay_immediately = true},
        {0x1E5, 1, 16, .check_relay = true, .check_relay_immediately = true},
        {0x100, 0, 24, .check_relay = true, .check_relay_immediately = true},
        {0x730, 1, 8, .check_relay = false},
        {0x160, 1, 16, .check_relay = true, .check_relay_immediately = true},
        {0x161, 1, 32, .check_relay = true, .check_relay_immediately = true},
        {0x162, 1, 32, .check_relay = true, .check_relay_immediately = true},
        {0x1EA, 1, 32, .check_relay = true, .check_relay_immediately = true},
        {0x200, 1, 8, .check_relay = true, .check_relay_immediately = true},
        {0x345, 1, 8, .check_relay = true, .check_relay_immediately = true},
        {0x38C, 1, 32, .check_relay = true, .check_relay_immediately = true},
        {0x1DA, 1, 32, .check_relay = true, .check_relay_immediately = true},
      };
      if (pe_long_requested) {
        SET_TX_MSGS(pe_long_tx_msgs, ret);
      }
      if (wind_long_requested) {
        static const CanMsg wind_long_tx_msgs[] = {
          {0xCB, 1, 24, .check_relay = true, .check_relay_immediately = true},
          {0x1E0, 1, 16, .check_relay = true, .check_relay_immediately = true},
          {0x1A0, 1, 32, .check_relay = true, .check_relay_immediately = true},
          {0x345, 1, 8, .check_relay = true, .check_relay_immediately = true},
          {0x38C, 1, 32, .check_relay = true, .check_relay_immediately = true},
          {0x100, 0, 24, .check_relay = true, .check_relay_immediately = true},
          {0x500, 0, 16, .check_relay = true, .check_relay_immediately = true},
          {0x100, 2, 24, .check_relay = true, .check_relay_immediately = true},
          {0x500, 2, 16, .check_relay = true, .check_relay_immediately = true},
          {0x160, 1, 16, .check_relay = true, .check_relay_immediately = true},
          {0x161, 1, 32, .check_relay = true, .check_relay_immediately = true},
          {0x162, 1, 32, .check_relay = true, .check_relay_immediately = true},
          {0x1BA, 1, 24, .check_relay = true, .check_relay_immediately = true},
          {0x1E5, 1, 16, .check_relay = true, .check_relay_immediately = true},
          {0x1EA, 1, 32, .check_relay = true, .check_relay_immediately = true},
          {0x200, 1, 8, .check_relay = true, .check_relay_immediately = true},
          {0x1DA, 1, 32, .check_relay = true, .check_relay_immediately = true},
          {0x730, 1, 8, .check_relay = false},
        };
        SET_TX_MSGS(wind_long_tx_msgs, ret);
      }
      hyundai_canfd_ccnc_ev_long = true;
#ifdef ALLOW_DEBUG
      hyundai_canfd_pe_long = pe_long_requested || wind_long_requested;
#endif
      hyundai_canfd_wind_long = wind_long_requested;
    }
    if (ordinary_angle_requested) {
      static RxCheck ordinary_angle_rx_checks[] = {
        HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x35)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
      };
      static const CanMsg ordinary_angle_tx_msgs[] = {
        {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
        {0x362, 0, 32, .check_relay = true, .disable_static_blocking = true},
        {0x1CF, 1, 8, .check_relay = false},
      };
      ret = BUILD_SAFETY_CFG(ordinary_angle_rx_checks, ordinary_angle_tx_msgs);
      hyundai_ordinary_angle_stock = true;
      hyundai_ev6_hda2_stock = ev6_hda2_requested;
      static const AolSafetyPolicy ordinary_angle_policy = {
        .reset = hyundai_ordinary_angle_reset,
        .host_request = hyundai_ordinary_angle_host_request,
        .request_mask = hyundai_ordinary_angle_request_mask,
        .permission_mask = hyundai_ordinary_angle_permission_mask,
        .rx_invalid = hyundai_ordinary_angle_release,
      };
      aol_policy = &ordinary_angle_policy;
    }
    }
  } else
#ifdef ALLOW_DEBUG
  if (hyundai_canfd_ioniq6_long) {
    // Exact HDA-II EV source and standard-button topology. Stock SCC 0x1A0
    // must already be silent from the prepublication UDS transaction.
    static RxCheck ioniq6_long_rx_checks[] = {
      HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x35)
    };
    static const CanMsg ioniq6_long_lkas_tx_msgs[] = {
      {0x50, 0, 16, .check_relay = true},
      {0x2A4, 0, 24, .check_relay = true},
      {0x12A, 1, 16, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1A0, 1, 32, .check_relay = true, .check_relay_immediately = true},
      {0x100, 0, 24, .check_relay = true, .check_relay_immediately = true},
      {0x1BA, 1, 24, .check_relay = true, .check_relay_immediately = true},
      {0x1E5, 1, 16, .check_relay = true, .check_relay_immediately = true},
      {0x51, 0, 32, .check_relay = false},
      {0x730, 1, 8, .check_relay = false},
      {0x160, 1, 16, .check_relay = false},
      {0x1EA, 1, 32, .check_relay = false},
      {0x200, 1, 8, .check_relay = false},
      {0x345, 1, 8, .check_relay = false},
      {0x1DA, 1, 32, .check_relay = false},
    };
    static const CanMsg ioniq6_long_lkas_alt_tx_msgs[] = {
      {0x110, 0, 32, .check_relay = true},
      {0x362, 0, 32, .check_relay = true},
      {0x12A, 1, 16, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1A0, 1, 32, .check_relay = true, .check_relay_immediately = true},
      {0x100, 0, 24, .check_relay = true, .check_relay_immediately = true},
      {0x1BA, 1, 24, .check_relay = true, .check_relay_immediately = true},
      {0x1E5, 1, 16, .check_relay = true, .check_relay_immediately = true},
      {0x51, 0, 32, .check_relay = false},
      {0x730, 1, 8, .check_relay = false},
      {0x160, 1, 16, .check_relay = false},
      {0x1EA, 1, 32, .check_relay = false},
      {0x200, 1, 8, .check_relay = false},
      {0x345, 1, 8, .check_relay = false},
      {0x1DA, 1, 32, .check_relay = false},
    };
    ret = ((param == 0x8095U) || (param == 0x8895U)) ? BUILD_SAFETY_CFG(ioniq6_long_rx_checks, ioniq6_long_lkas_alt_tx_msgs) :
                                                      BUILD_SAFETY_CFG(ioniq6_long_rx_checks, ioniq6_long_lkas_tx_msgs);
  } else
#endif
  if (safety_setup.hyundai_longitudinal) {
    if (safety_setup.hyundai_canfd_lka_steer_msg) {
      static const RxCheck hyundai_canfd_lka_steer_msg_long_rx_checks[] = {
        HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(1)
      };

      static const RxCheck hyundai_canfd_lka_alt_buttons_long_rx_checks[] = {
        HYUNDAI_CANFD_ALT_BUTTONS_RX_CHECKS(1)
      };
      static const RxCheck carnival_long_rx_checks[] = {
        HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(1, 0x100)
      };
      ret = BUILD_SAFETY_CFG(hyundai_canfd_lka_steer_msg_long_rx_checks, HYUNDAI_CANFD_LKA_STEER_MSG_LONG_TX_MSGS);
      static const RxCheck carnival_hybrid_long_rx_checks[] = {
        HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(1, 0x105)
      };
      if (carnival_hybrid_long_requested) {
        SET_RX_CHECKS(carnival_hybrid_long_rx_checks, ret);
      } else if (carnival_long_requested || sorento_mes_long) {
        SET_RX_CHECKS(carnival_long_rx_checks, ret);
      } else if (safety_setup.hyundai_canfd_alt_buttons) {
        SET_RX_CHECKS(hyundai_canfd_lka_alt_buttons_long_rx_checks, ret);
      } else {
        // Standard-button profiles retain their existing physical source.
      }
      if (safety_setup.hyundai_canfd_lka_steer_msg_alt) {
        SET_TX_MSGS(HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS, ret);
      }
#ifdef ALLOW_DEBUG
      if (hyundai_carnival_gas_long || hyundai_carnival_hybrid_long) {
        static const CanMsg carnival_long_tx_msgs[] = {
          HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS_BODY
          {0x100, 0, 24, .check_relay = false},
          {0x500, 0, 16, .check_relay = false},
          {0x100, 2, 24, .check_relay = false},
          {0x500, 2, 16, .check_relay = false},
          {0x161, 1, 32, .check_relay = false},
          {0x162, 1, 32, .check_relay = false},
          {0x1E5, 1, 16, .check_relay = false},
          {0x38C, 1, 32, .check_relay = false},
        };
        SET_TX_MSGS(carnival_long_tx_msgs, ret);
      }
#endif
    } else {
      // Longitudinal checks for LFA steering
      static const RxCheck hyundai_canfd_long_rx_checks[] = {
        HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(0)
      };

      static const RxCheck hyundai_canfd_alt_buttons_long_rx_checks[] = {
        HYUNDAI_CANFD_ALT_BUTTONS_RX_CHECKS(0)
      };

      static const CanMsg hyundai_canfd_lfa_steering_camera_scc_tx_msgs[] = {
        HYUNDAI_CANFD_LFA_STEERING_CAMERA_SCC_TX_MSGS(true)
      };
      static CanMsg hyundai_canfd_ccnc_camera_scc_tx_msgs[] = {
        HYUNDAI_CANFD_CCNC_CAMERA_SCC_TX_MSGS(true)
      };

      if (safety_setup.hyundai_canfd_alt_buttons) {
        SET_RX_CHECKS(hyundai_canfd_alt_buttons_long_rx_checks, ret);
      } else {
        SET_RX_CHECKS(hyundai_canfd_long_rx_checks, ret);
      }

      if (safety_setup.hyundai_camera_scc) {
        if (hyundai_canfd_ccnc) {
          SET_TX_MSGS(hyundai_canfd_ccnc_camera_scc_tx_msgs, ret);
        } else {
          SET_TX_MSGS(hyundai_canfd_lfa_steering_camera_scc_tx_msgs, ret);
        }
      } else {
        SET_TX_MSGS(HYUNDAI_CANFD_LFA_STEERING_LONG_TX_MSGS, ret);
      }
    }
  } else {
    if (safety_setup.hyundai_canfd_lka_steer_msg) {
      // *** LKA steering checks ***
      // E-CAN is on bus 1, SCC messages are sent on cars with ADRV ECU.
      static const RxCheck hyundai_canfd_lka_steer_msg_rx_checks[] = {
        HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(1)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
      };
      static RxCheck hyundai_canfd_lka_steer_msg_alt_buttons_rx_checks[] = {
        HYUNDAI_CANFD_ALT_BUTTONS_RX_CHECKS(1)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
      };

      // The petrol Sorento receives 0x1AA on E-CAN without Carnival's resume permission.
      if (hyundai_canfd_carnival_alt_resume || (param == 0x0030U) || (param == 0x00B0U)) {
        SET_RX_CHECKS(hyundai_canfd_lka_steer_msg_alt_buttons_rx_checks, ret);
      } else {
        SET_RX_CHECKS(hyundai_canfd_lka_steer_msg_rx_checks, ret);
      }
      if (safety_setup.hyundai_canfd_lka_steer_msg_alt) {
        if (hyundai_canfd_carnival_alt_resume) {
          SET_TX_MSGS(HYUNDAI_CANFD_LKA_STEER_MSG_ALT_CARNIVAL_TX_MSGS, ret);
        } else {
          SET_TX_MSGS(HYUNDAI_CANFD_LKA_STEER_MSG_ALT_TX_MSGS, ret);
        }
      } else {
        if (hyundai_canfd_carnival_alt_resume) {
          SET_TX_MSGS(HYUNDAI_CANFD_LKA_STEER_MSG_CARNIVAL_TX_MSGS, ret);
        } else {
          SET_TX_MSGS(HYUNDAI_CANFD_LKA_STEER_MSG_TX_MSGS, ret);
        }
      }
    } else if (!safety_setup.hyundai_camera_scc) {
      // Radar sends SCC messages on these cars instead of camera
      static const RxCheck hyundai_canfd_radar_scc_rx_checks[] = {
        HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
      };

      static const RxCheck hyundai_canfd_alt_buttons_radar_scc_rx_checks[] = {
        HYUNDAI_CANFD_ALT_BUTTONS_RX_CHECKS(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
      };

      SET_TX_MSGS(HYUNDAI_CANFD_LFA_STEERING_TX_MSGS, ret);

      if (safety_setup.hyundai_canfd_alt_buttons) {
        SET_RX_CHECKS(hyundai_canfd_alt_buttons_radar_scc_rx_checks, ret);
      } else {
        SET_RX_CHECKS(hyundai_canfd_radar_scc_rx_checks, ret);
      }
    } else {
      // *** LFA steering checks ***
      // Camera sends SCC messages on LFA steering cars.
      // Both button messages exist on some platforms, so we ensure we track the correct one using flag
      static const RxCheck hyundai_canfd_rx_checks[] = {
        HYUNDAI_CANFD_STD_BUTTONS_RX_CHECKS(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
      };

      static const RxCheck hyundai_canfd_alt_buttons_rx_checks[] = {
        HYUNDAI_CANFD_ALT_BUTTONS_RX_CHECKS(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
      };

      static const CanMsg hyundai_canfd_lfa_steering_camera_scc_tx_msgs[] = {
        HYUNDAI_CANFD_LFA_STEERING_CAMERA_SCC_TX_MSGS(false)
        {0x160, 0, 16, .check_relay = false},
      };
      static CanMsg hyundai_canfd_ccnc_camera_scc_tx_msgs[] = {
        HYUNDAI_CANFD_CCNC_CAMERA_SCC_TX_MSGS(false)
      };
      static CanMsg hyundai_canfd_ccnc_carnival_camera_scc_tx_msgs[] = {
        HYUNDAI_CANFD_CCNC_CAMERA_SCC_TX_MSGS(false)
        {0x1AA, 2, 16, .check_relay = false},
      };

      if (hyundai_canfd_ccnc) {
        if (hyundai_canfd_carnival_alt_resume) {
          SET_TX_MSGS(hyundai_canfd_ccnc_carnival_camera_scc_tx_msgs, ret);
        } else {
          SET_TX_MSGS(hyundai_canfd_ccnc_camera_scc_tx_msgs, ret);
        }
      } else {
        SET_TX_MSGS(hyundai_canfd_lfa_steering_camera_scc_tx_msgs, ret);
      }

      if (safety_setup.hyundai_canfd_alt_buttons) {
        SET_RX_CHECKS(hyundai_canfd_alt_buttons_rx_checks, ret);
      } else {
        SET_RX_CHECKS(hyundai_canfd_rx_checks, ret);
      }
    }
  }

  // Only one banked profile is active; keep its mutable RX status in RAM,
  // while the alternative configuration templates remain in flash.
  static RxCheck banked_rx_workspace[7];
  if (ioniq6_stock_aol_requested && (param != 0x0811U) && (param != 0x0891U)) {
    const RxCheck *selected = NULL;
    if (safety_setup.hyundai_canfd_lka_steer_msg) {
      if (safety_setup.hyundai_hybrid_gas_signal) {
        static const RxCheck torque_hda2_hybrid_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(1, 0x105)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
        };
        _Static_assert((sizeof(torque_hda2_hybrid_alt) / sizeof(torque_hda2_hybrid_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_hda2_hybrid_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x105)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
        };
        _Static_assert((sizeof(torque_hda2_hybrid_std) / sizeof(torque_hda2_hybrid_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_hda2_hybrid_alt : torque_hda2_hybrid_std;
      } else {
        static const RxCheck torque_hda2_ice_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(1, 0x100)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
        };
        _Static_assert((sizeof(torque_hda2_ice_alt) / sizeof(torque_hda2_ice_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_hda2_ice_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x100)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
        };
        _Static_assert((sizeof(torque_hda2_ice_std) / sizeof(torque_hda2_ice_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_hda2_ice_alt : torque_hda2_ice_std;
      }
    } else if (safety_setup.hyundai_camera_scc) {
      if (safety_setup.hyundai_ev_gas_signal) {
        static const RxCheck torque_camera_ev_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x35)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
        };
        _Static_assert((sizeof(torque_camera_ev_alt) / sizeof(torque_camera_ev_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_camera_ev_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x35)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
        };
        _Static_assert((sizeof(torque_camera_ev_std) / sizeof(torque_camera_ev_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_camera_ev_alt : torque_camera_ev_std;
      } else if (safety_setup.hyundai_hybrid_gas_signal) {
        static const RxCheck torque_camera_hybrid_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x105)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
        };
        _Static_assert((sizeof(torque_camera_hybrid_alt) / sizeof(torque_camera_hybrid_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_camera_hybrid_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x105)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
        };
        _Static_assert((sizeof(torque_camera_hybrid_std) / sizeof(torque_camera_hybrid_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_camera_hybrid_alt : torque_camera_hybrid_std;
      } else {
        static const RxCheck torque_camera_ice_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x100)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
        };
        _Static_assert((sizeof(torque_camera_ice_alt) / sizeof(torque_camera_ice_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_camera_ice_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x100)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
        };
        _Static_assert((sizeof(torque_camera_ice_std) / sizeof(torque_camera_ice_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_camera_ice_alt : torque_camera_ice_std;
      }
    } else {
      if (safety_setup.hyundai_ev_gas_signal) {
        static const RxCheck torque_radar_ev_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x35)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
        };
        _Static_assert((sizeof(torque_radar_ev_alt) / sizeof(torque_radar_ev_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_radar_ev_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x35)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
        };
        _Static_assert((sizeof(torque_radar_ev_std) / sizeof(torque_radar_ev_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_radar_ev_alt : torque_radar_ev_std;
      } else if (safety_setup.hyundai_hybrid_gas_signal) {
        static const RxCheck torque_radar_hybrid_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x105)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
        };
        _Static_assert((sizeof(torque_radar_hybrid_alt) / sizeof(torque_radar_hybrid_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_radar_hybrid_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x105)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
        };
        _Static_assert((sizeof(torque_radar_hybrid_std) / sizeof(torque_radar_hybrid_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_radar_hybrid_alt : torque_radar_hybrid_std;
      } else {
        static const RxCheck torque_radar_ice_alt[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x100)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
        };
        _Static_assert((sizeof(torque_radar_ice_alt) / sizeof(torque_radar_ice_alt[0])) == 6U, "Banked RX template size");
        static const RxCheck torque_radar_ice_std[] = {
          HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x100)
          HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
        };
        _Static_assert((sizeof(torque_radar_ice_std) / sizeof(torque_radar_ice_std[0])) == 6U, "Banked RX template size");
        selected = safety_setup.hyundai_canfd_alt_buttons ? torque_radar_ice_alt : torque_radar_ice_std;
      }
    }
    ret.rx_checks_len = 6;
    for (int i = 0; i < ret.rx_checks_len; i++) {
      banked_rx_workspace[i] = selected[i];
    }
    ret.rx_checks = banked_rx_workspace;
  }
  if (angle_aol_requested && hyundai_canfd_angle_steering && !safety_setup.hyundai_longitudinal) {
    static CanMsg independent_tx_msgs[64];
    const bool bounded = hyundai_canfd_angle_aol_capacity(&ret);
    if (bounded) {
      const RxCheck *selected = NULL;
      if (safety_setup.hyundai_canfd_lka_steer_msg) {
        if (safety_setup.hyundai_ev_gas_signal) {
          static const RxCheck angle_hda2_ev_alt[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(1, 0x35)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
          };
          _Static_assert((sizeof(angle_hda2_ev_alt) / sizeof(angle_hda2_ev_alt[0])) == 6U, "Banked RX template size");
          static const RxCheck angle_hda2_ev_std[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x35)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
          };
          _Static_assert((sizeof(angle_hda2_ev_std) / sizeof(angle_hda2_ev_std[0])) == 6U, "Banked RX template size");
          selected = safety_setup.hyundai_canfd_alt_buttons ? angle_hda2_ev_alt : angle_hda2_ev_std;
        }
        else if (safety_setup.hyundai_hybrid_gas_signal) {
          static const RxCheck angle_hda2_hybrid_alt[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(1, 0x105)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
            {.msg = {{0x70, 1, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_hda2_hybrid_alt) / sizeof(angle_hda2_hybrid_alt[0])) == 7U, "Banked RX template size");
          static const RxCheck angle_hda2_hybrid_std[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x105)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
            {.msg = {{0x70, 1, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_hda2_hybrid_std) / sizeof(angle_hda2_hybrid_std[0])) == 7U, "Banked RX template size");
          selected = safety_setup.hyundai_canfd_alt_buttons ? angle_hda2_hybrid_alt : angle_hda2_hybrid_std;
        }
        else {
          static const RxCheck angle_hda2_ice_alt[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(1, 0x100)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
            {.msg = {{0x70, 1, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_hda2_ice_alt) / sizeof(angle_hda2_ice_alt[0])) == 7U, "Banked RX template size");
          static const RxCheck angle_hda2_ice_std[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(1, 0x100)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
            {.msg = {{0x70, 1, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_hda2_ice_std) / sizeof(angle_hda2_ice_std[0])) == 7U, "Banked RX template size");
          selected = safety_setup.hyundai_canfd_alt_buttons ? angle_hda2_ice_alt : angle_hda2_ice_std;
        }
      }
      else {
        if (safety_setup.hyundai_ev_gas_signal) {
          static const RxCheck angle_camera_ev_alt[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x35)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
          };
          _Static_assert((sizeof(angle_camera_ev_alt) / sizeof(angle_camera_ev_alt[0])) == 6U, "Banked RX template size");
          static const RxCheck angle_camera_ev_std[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x35)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
          };
          _Static_assert((sizeof(angle_camera_ev_std) / sizeof(angle_camera_ev_std[0])) == 6U, "Banked RX template size");
          selected = safety_setup.hyundai_canfd_alt_buttons ? angle_camera_ev_alt : angle_camera_ev_std;
        }
        else if (safety_setup.hyundai_hybrid_gas_signal) {
          static const RxCheck angle_camera_hybrid_alt[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x105)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
            {.msg = {{0x70, 0, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_camera_hybrid_alt) / sizeof(angle_camera_hybrid_alt[0])) == 7U, "Banked RX template size");
          static const RxCheck angle_camera_hybrid_std[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x105)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
            {.msg = {{0x70, 0, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_camera_hybrid_std) / sizeof(angle_camera_hybrid_std[0])) == 7U, "Banked RX template size");
          selected = safety_setup.hyundai_canfd_alt_buttons ? angle_camera_hybrid_alt : angle_camera_hybrid_std;
        }
        else {
          static const RxCheck angle_camera_ice_alt[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_ALT_RX_CHECKS(0, 0x100)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
            {.msg = {{0x70, 0, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_camera_ice_alt) / sizeof(angle_camera_ice_alt[0])) == 7U, "Banked RX template size");
          static const RxCheck angle_camera_ice_std[] = {
            HYUNDAI_CANFD_BANKED_ANGLE_STD_RX_CHECKS(0, 0x100)
            HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
            {.msg = {{0x70, 0, 32, 100U, .max_counter = 0xffU, .ignore_quality_flag = true}, {0}, {0}}},
          };
          _Static_assert((sizeof(angle_camera_ice_std) / sizeof(angle_camera_ice_std[0])) == 7U, "Banked RX template size");
          selected = safety_setup.hyundai_canfd_alt_buttons ? angle_camera_ice_alt : angle_camera_ice_std;
        }
      }
      ret.rx_checks_len = safety_setup.hyundai_ev_gas_signal ? 6 : 7;
      for (int i = 0; i < ret.rx_checks_len; i++) {
        banked_rx_workspace[i] = selected[i];
      }
      ret.rx_checks = banked_rx_workspace;
      for (int i = 0; i < ret.tx_msgs_len; i++) {
        independent_tx_msgs[i] = ret.tx_msgs[i];
        const unsigned int addr = independent_tx_msgs[i].addr;
        if ((addr == 0x50U) || (addr == 0x110U) || (addr == 0x12AU) || (addr == 0xCBU) || (addr == 0x2A4U) || (addr == 0x362U)) {
          independent_tx_msgs[i].disable_static_blocking = true;
        }
      }
      ret.tx_msgs = independent_tx_msgs;
      hyundai_angle_aol_enabled = true;
      hyundai_angle_aol_fault_mask = (pe_requested || ev9_requested || ev6_hda2_requested) ? 7U : 2U;
      aol_ioniq6_long = true;
      static const AolSafetyPolicy independent_policy = {
        .reset = aol_ioniq6_reset,
        .host_request = aol_ioniq6_host_request,
        .request_mask = aol_ioniq6_request_mask,
        .permission_mask = hyundai_angle_aol_permission_mask,
        .rx_invalid = aol_ioniq6_rx_invalid,
      };
      aol_policy = &independent_policy;
    }
  }
#ifdef ALLOW_DEBUG
  if (gv60_long_requested) {
    // Keep the exact ordinary catalog plus GV60 heartbeat in flash, without
    // duplicating a 64-entry mutable table in the firmware RAM region.
    static const CanMsg gv60_standard_long_tx_msgs[] = {
      HYUNDAI_CANFD_LKA_STEER_MSG_LONG_TX_MSGS_BODY
      {0x100, 0, 24, .check_relay = true, .check_relay_immediately = true},
    };
    static const CanMsg gv60_alternate_long_tx_msgs[] = {
      HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS_BODY
      {0x100, 0, 24, .check_relay = true, .check_relay_immediately = true},
    };
    const CanMsg *expected = HYUNDAI_CANFD_LKA_STEER_MSG_LONG_TX_MSGS;
    int expected_len = (int)sizeof(HYUNDAI_CANFD_LKA_STEER_MSG_LONG_TX_MSGS) / (int)sizeof(CanMsg);
    const CanMsg *replacement = gv60_standard_long_tx_msgs;
    int replacement_len = (int)sizeof(gv60_standard_long_tx_msgs) / (int)sizeof(CanMsg);
    if (safety_setup.hyundai_canfd_lka_steer_msg_alt) {
      expected = HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS;
      expected_len = (int)sizeof(HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS) / (int)sizeof(CanMsg);
      replacement = gv60_alternate_long_tx_msgs;
      replacement_len = (int)sizeof(gv60_alternate_long_tx_msgs) / (int)sizeof(CanMsg);
    }
    ret = hyundai_canfd_gv60_extend_tx(ret, expected, expected_len, replacement, replacement_len);
  }
  if (niro_mirror.active) {
    static const CanMsg niro_mirror_tx_msgs[] = {
      HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS_BODY
      {0x1BA, 1, 24, .check_relay = true, .check_relay_immediately = true},
    };
    const int expected_len = (int)sizeof(HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS) / (int)sizeof(CanMsg);
    const int mirror_len = (int)sizeof(niro_mirror_tx_msgs) / (int)sizeof(CanMsg);
    if ((ret.tx_msgs == HYUNDAI_CANFD_LKA_STEER_MSG_ALT_LONG_TX_MSGS) &&
        (ret.tx_msgs_len == expected_len)) {
      ret.tx_msgs = niro_mirror_tx_msgs;
      ret.tx_msgs_len = mirror_len;
    } else {
      niro_mirror.active = false;
      ret.rx_checks_len = 0;
      ret.tx_msgs_len = 0;
    }
  }
#endif
  if (ccnc_long_requested && ((unsigned int)safety.alternative_experience == 32U)) {
    // Keep the LONG RX/TX catalogs. Stock-SCC RX and lateral-only policy cannot own this ECU.
    hyundai_ev9_long_aol = true;
    hyundai_angle_aol_enabled = true;
#ifdef ALLOW_DEBUG
    hyundai_angle_aol_fault_mask = (pe_long_requested || wind_long_requested) ? 7U : 2U;
#else
    hyundai_angle_aol_fault_mask = 2U;
#endif
    aol_ioniq6_long = true;
    static const AolSafetyPolicy ev9_combined_policy = {
      .reset = aol_ioniq6_reset,
      .host_request = aol_ioniq6_host_request,
      .request_mask = aol_ioniq6_request_mask,
      .permission_mask = hyundai_ev9_long_aol_permission_mask,
      .rx_invalid = aol_ioniq6_rx_invalid,
    };
    aol_policy = &ev9_combined_policy;
  }
  return ret;
}

static safety_config hyundai_canfd_init(uint16_t supplied_param) {
  uint16_t raw_param = supplied_param;
#ifdef ALLOW_DEBUG
  hyundai_carnival_gas_long = false;
  hyundai_carnival_hybrid_long = false;
#endif
  carnival_main.enabled = false;
  carnival_main.seen = false;
  carnival_main.neutral = false;
  carnival_main.pending = false;
#if defined(ALLOW_DEBUG) && !defined(PANDA_BODY)
  if ((supplied_param == 0x2CB6U) && ((unsigned int)safety.alternative_experience == 32U)) {
    carnival_main.enabled = true;
    raw_param = 0x28B6U;
  }
#endif
#if defined(ALLOW_DEBUG) && !defined(STM32F4)
  hyundai_sportage_standby_feedback = false;
#endif
  hyundai_interceptor_enabled = false;
  hyundai_interceptor_angle = false;
  hyundai_interceptor_stock_angle_seen = false;
  hyundai_interceptor_stock_esa = false;
  hyundai_interceptor = (HyundaiInterceptorHandoff){0};
  hyundai_interceptor_lfa_seen = false;
  hyundai_interceptor_fca_seen = false;
  hyundai_interceptor_warning = false;
  hyundai_interceptor_aeb = false;
  hyundai_interceptor_scc_owned = false;
  hyundai_interceptor_scc_ecan_ts = microsecond_timer_get();
  hyundai_interceptor_scc_samples = 0U;
  hyundai_interceptor_scc_inactive = false;
  hyundai_interceptor_scc_primed = false;
  hyundai_interceptor_park = false;
  hyundai_interceptor_camera_seen = false;
  hyundai_interceptor_feedback_pending = false;
  hyundai_interceptor_feedback_sent = false;
  for (unsigned int i = 0U; i < 3U; i++) {
    hyundai_interceptor_display[i] = (HyundaiInterceptorDisplay){0};
  }
  const bool intercepted_angle = (raw_param == 0xD491U) || (raw_param == 0xD495U) ||
                                 (raw_param == 0xDC91U) || (raw_param == 0xDC95U);
  const bool interceptor_alt = (raw_param == 0xD091U) || (raw_param == 0xD095U);
  const bool interceptor_long_requested = (raw_param == 0xD015U) || (raw_param == 0xD095U) ||
                                          (intercepted_angle && ((raw_param & 4U) != 0U));
#ifdef ALLOW_DEBUG
  const bool profile_allowed = true;
  const bool interceptor_requested = (raw_param == 0xD011U) || (raw_param == 0xD091U) ||
                                     intercepted_angle || interceptor_long_requested;
#else
  const bool profile_allowed = !interceptor_long_requested;
  const bool interceptor_requested = (raw_param == 0xD011U) || (raw_param == 0xD091U) || intercepted_angle;
#endif
  safety_config result = {0};
  if (profile_allowed && interceptor_requested &&
      ((safety.alternative_experience == 0) || (intercepted_angle && (safety.alternative_experience == 32)))) {
    static const CanMsg interceptor_stock[] = {
      {0x161, 1, 32, .check_relay = false},
      {0x162, 1, 32, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1256, 0, 8, .check_relay = false},
      {0x50, 0, 16, .check_relay = true, .disable_static_blocking = true},
      {0x12A, 1, 16, .check_relay = false},
      {0x1CF, 1, 8, .check_relay = false},
    };
    static const CanMsg interceptor_long[] = {
      {0x161, 1, 32, .check_relay = false},
      {0x162, 1, 32, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1256, 0, 8, .check_relay = false},
      {0x50, 0, 16, .check_relay = true, .disable_static_blocking = true},
      {0x12A, 1, 16, .check_relay = false},
      {0x1A0, 1, 32, .check_relay = false},
      {0x1CF, 1, 8, .check_relay = false},
    };
    static const CanMsg interceptor_stock_alt[] = {
      {0x161, 1, 32, .check_relay = false},
      {0x162, 1, 32, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1256, 0, 8, .check_relay = false},
      {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
      {0x12A, 1, 16, .check_relay = false},
      {0x1CF, 1, 8, .check_relay = false},
    };
    static const CanMsg interceptor_long_alt[] = {
      {0x161, 1, 32, .check_relay = false},
      {0x162, 1, 32, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1256, 0, 8, .check_relay = false},
      {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
      {0x12A, 1, 16, .check_relay = false},
      {0x1A0, 1, 32, .check_relay = false},
      {0x1CF, 1, 8, .check_relay = false},
    };
    static const CanMsg interceptor_angle_stock[] = {
      {0x161, 1, 32, .check_relay = false},
      {0x162, 1, 32, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1256, 0, 8, .check_relay = false},
      {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
      {0xCB, 1, 24, .check_relay = false},
      {0x1CF, 1, 8, .check_relay = false},
    };
    static const CanMsg interceptor_angle_long[] = {
      {0x161, 1, 32, .check_relay = false},
      {0x162, 1, 32, .check_relay = false},
      {0x1E0, 1, 16, .check_relay = false},
      {0x1256, 0, 8, .check_relay = false},
      {0x110, 0, 32, .check_relay = true, .disable_static_blocking = true},
      {0xCB, 1, 24, .check_relay = false},
      {0x1A0, 1, 32, .check_relay = false},
      {0x1CF, 1, 8, .check_relay = false},
    };
    hyundai_stock_slc.enabled = false;
    hyundai_daw_init(true, false);
    hyundai_canfd_reset_ioniq6_state();
    hyundai_ordinary_angle_reset();
    const uint16_t base = raw_param & (intercepted_angle ? 0x7FFFU : 0x00FFU);
    safety_config config = hyundai_canfd_init_validated(base);
    if (intercepted_angle) {
      if (interceptor_long_requested) {
        SET_TX_MSGS(interceptor_angle_long, config);
      } else {
        SET_TX_MSGS(interceptor_angle_stock, config);
      }
    } else if (interceptor_alt) {
      if (interceptor_long_requested) {
        SET_TX_MSGS(interceptor_long_alt, config);
      } else {
        SET_TX_MSGS(interceptor_stock_alt, config);
      }
    } else if (interceptor_long_requested) {
      SET_TX_MSGS(interceptor_long, config);
    } else {
      SET_TX_MSGS(interceptor_stock, config);
    }
    hyundai_interceptor_enabled = true;
    hyundai_interceptor_angle = intercepted_angle;
    result = config;
  } else if (profile_allowed) {
    hyundai_stock_slc.enabled = hyundai_canfd_stock_slc_param(raw_param) && (safety.alternative_experience == 0);
    hyundai_stock_slc.idle = false;
    hyundai_stock_slc.cruise_ready = false;
    hyundai_stock_slc.sent = false;
    if (hyundai_stock_slc.enabled) {
      raw_param ^= 0x1000U;
    }
    hyundai_daw_init(true, false);
    hyundai_canfd_reset_ioniq6_state();
    hyundai_ordinary_angle_reset();
#ifdef ALLOW_DEBUG
    niro_mirror = (NiroMirror){0};
    niro_mirror.active = (raw_param == 0x1895U) && (safety.alternative_experience == 32);
    if (niro_mirror.active) {
      raw_param = 0x0895U;
    }
#endif
#if defined(ALLOW_DEBUG) && !defined(STM32F4) && !defined(PANDA_BODY)
    hyundai_kona_ccnc_feedback = (raw_param == 0x1C0CU) && (safety.alternative_experience == 32);
    hyundai_kona_camera.seen = false;
    hyundai_kona_host.seen = false;
    const bool kona_profile_valid = (raw_param != 0x1C0CU) || hyundai_kona_ccnc_feedback;
    hyundai_sportage_standby_feedback = (raw_param == 0x182EU) && (safety.alternative_experience == 32);
    const uint16_t param = hyundai_kona_ccnc_feedback ? 0x0C0CU : (hyundai_sportage_standby_feedback ? 0x082EU : raw_param);
    const bool valid = !GET_FLAG(param, 32768U) || (param == 0x8015U) || (param == 0x8095U) ||
                       (param == 0x8815U) || (param == 0x8895U) ||
                       hyundai_canfd_gv60_long_param(param);
#else
    const bool kona_profile_valid = raw_param != 0x1C0CU;
    const uint16_t param = raw_param;
    const bool valid = !GET_FLAG(param, 32768U);
#endif
#if defined(ALLOW_DEBUG) && !defined(STM32F4) && !defined(PANDA_BODY)
    const bool sportage_profile_valid = (raw_param != 0x182EU) || hyundai_sportage_standby_feedback;
#else
    const bool sportage_profile_valid = raw_param != 0x182EU;
#endif
    safety_config ret = {.disable_forwarding = !kona_profile_valid || !sportage_profile_valid};
    const bool marker_valid = GET_FLAG(param, 16384U) || !GET_FLAG(param, 2048U) ||
                              hyundai_canfd_stock_torque_aol_param(param) ||
#ifdef ALLOW_DEBUG
                              (hyundai_canfd_torque_long_aol_param(param) && ((unsigned int)safety.alternative_experience == 32U)) ||
#endif
                              (param == 0x8815U) || (param == 0x8895U);
    const bool wind_profile_valid = (param != HYUNDAI_EV6_HDA2_VOACC_PARAM)
#ifdef ALLOW_DEBUG
                                    || ((unsigned int)safety.alternative_experience == 0U) || ((unsigned int)safety.alternative_experience == 32U)
#endif
                                    ;
    if (kona_profile_valid && sportage_profile_valid && valid && marker_valid && wind_profile_valid) {
      ret = hyundai_canfd_init_validated(param);
      const bool daw_profile = (param == 0x0011U) || (param == 0x0091U) || (param == 0x0811U) || (param == 0x0891U) ||
                               (param == 0x8015U) || (param == 0x8095U) || (param == 0x8815U) || (param == 0x8895U);
      ret = hyundai_daw_configure(ret, true, daw_profile);
    }
    result = ret;
  } else {
    // Keep the empty configuration for a RELEASE-ineligible interceptor profile.
  }
  return result;
}

const safety_hooks hyundai_canfd_hooks = {
  .init = hyundai_canfd_init,
  .rx = hyundai_canfd_rx_hook,
  .optional_rx = hyundai_canfd_optional_rx_hook,
  .tx = hyundai_canfd_tx_hook,
  .fwd = hyundai_canfd_fwd_hook,
#if defined(ALLOW_DEBUG) && !defined(STM32F4)
  .fwd_packet = hyundai_kona_button_forward_blocked,
  .fwd_output = hyundai_kona_forward_output,
#endif
  .get_counter = hyundai_canfd_get_counter,
  .get_checksum = hyundai_canfd_get_checksum,
  .compute_checksum = hyundai_common_canfd_compute_checksum,
};

#endif  // SAFETY_MODES_HYUNDAI_CANFD_H
