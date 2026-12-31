#ifndef SAFETY_H
#define SAFETY_H

#include "opendbc/safety/helpers.h"
#include "opendbc/safety/lateral.h"
#include "opendbc/safety/longitudinal.h"
#include "opendbc/safety/declarations.h"
#include "opendbc/safety/can.h"

// all the safety modes
#include "opendbc/safety/modes/defaults.h"
#include "opendbc/safety/modes/honda.h"
#include "opendbc/safety/modes/toyota.h"
#include "opendbc/safety/modes/tesla.h"
#include "opendbc/safety/modes/volvo_dispatch.h"
#include "opendbc/safety/modes/tesla_hw1.h"
#include "opendbc/safety/modes/tesla_raven.h"
#include "opendbc/safety/modes/tesla_preap.h"
#include "opendbc/safety/modes/gm.h"
#include "opendbc/safety/modes/ford.h"
#include "opendbc/safety/modes/hyundai.h"
#include "opendbc/safety/modes/chrysler.h"
#include "opendbc/safety/modes/chrysler_cusw.h"
#include "opendbc/safety/modes/rivian.h"
#include "opendbc/safety/modes/mg.h"
#include "opendbc/safety/modes/subaru.h"
#include "opendbc/safety/modes/subaru_preglobal.h"
#include "opendbc/safety/modes/mazda.h"
#include "opendbc/safety/modes/nissan.h"
#include "opendbc/safety/modes/volkswagen_mlb.h"
#include "opendbc/safety/modes/volkswagen_mqb.h"
#include "opendbc/safety/modes/volkswagen_meb.h"
#include "opendbc/safety/modes/volkswagen_pq.h"
#include "opendbc/safety/modes/elm327.h"
#include "opendbc/safety/modes/body.h"
#include "opendbc/safety/modes/psa.h"
#include "opendbc/safety/modes/byd.h"
#include "opendbc/safety/modes/gwm.h"
#include "opendbc/safety/modes/leapmotor.h"
#include "opendbc/safety/modes/hyundai_canfd.h"

uint32_t GET_BYTES_LE(const CANPacket_t *msg, int start, int len) {
  uint32_t ret = 0U;
  for (int i = 0; i < len; i++) {
    const uint32_t shift = i * 8;
    ret |= (((uint32_t)msg->data[start + i]) << shift);
  }
  return ret;
}

// Read up to eight bytes in little-endian order, without alignment assumptions.
uint64_t GET_BYTES_64_LE(const CANPacket_t *msg, int start, int len) {
  uint64_t ret = 0U;
  for (int i = 0; i < len; i++) {
    const uint32_t shift = i * 8;
    ret |= ((uint64_t)msg->data[start + i]) << shift;
  }
  return ret;
}

const int MAX_WRONG_COUNTERS = 5;

struct sample_t vehicle_speed;
struct sample_t vehicle_speed_2;
CurvatureSteeringState curvature_state;
#ifdef SECONDARY_SAFETY
__attribute__((section(".data.secondary_safety")))
#endif
SafetyState safety = {.current_safety_mode = SAFETY_SILENT};
SafetySetup safety_setup = {.toyota_dbc_eps_torque_factor = 100};
const AolSafetyPolicy *aol_policy = NULL;
void aol_set_host_request(uint8_t axis_mask) {
  if (aol_policy != NULL) {
    safety.aol_host_axis_mask = axis_mask & 0x3U;
    safety.aol_host_request_ts = microsecond_timer_get();
    if (aol_policy->host_request != NULL) {
      aol_policy->host_request(safety.aol_host_axis_mask | (safety.aol_optional_release_capable ? (axis_mask & 0x4U) : 0U));
    }
  } else {
    safety.aol_host_axis_mask = 0U;
  }
}

uint8_t aol_get_request_mask(void) {
  return ((aol_policy != NULL) && (aol_policy->request_mask != NULL)) ? aol_policy->request_mask() : 0U;
}

bool aol_rx_healthy(void) {
  const uint32_t now = microsecond_timer_get();
  bool healthy = (current_safety_config.rx_checks_len > 0) && (current_safety_config.rx_checks != NULL);
  for (int i = 0; healthy && (i < current_safety_config.rx_checks_len); i++) {
    const RxCheck *check = &current_safety_config.rx_checks[i];
    const RxStatus *status = &safety.rx_status[i];
    if (!status->msg_seen || status->lagging || !status->valid_checksum ||
        !status->valid_quality_flag || (status->wrong_counters >= MAX_WRONG_COUNTERS)) {
      healthy = false;
    } else {
      const uint32_t frequency = check->msg[status->index].frequency;
      if (frequency < 10U) {
        healthy = false;
      } else {
        const uint32_t expected_age = 10000000U / frequency;
        const uint32_t max_age = (expected_age > 100000U) ? expected_age : 100000U;
        healthy = safety_get_ts_elapsed(now, status->last_timestamp) <= max_age;
      }
    }
  }
  return healthy;
}

uint8_t aol_get_permission_mask(void) {
  return ((aol_policy != NULL) && (aol_policy->permission_mask != NULL)) ? aol_policy->permission_mask() : 0U;
}

bool lateral_controls_allowed(void) {
  bool allowed = safety.controls_allowed;
  if (aol_policy != NULL) {
    allowed = (aol_get_permission_mask() & 0x1U) != 0U;
  }
  return allowed;
}

bool longitudinal_controls_allowed(void) {
  bool allowed = safety.controls_allowed;
  if (aol_policy != NULL) {
    allowed = (aol_get_permission_mask() & 0x2U) != 0U;
  }
  return allowed;
}

// for safety modes with torque steering control

// state for controls_allowed timeout logic

// for safety modes with angle steering control

// for safety modes with curvature steering control

// time since safety mode has been changed

static const safety_hooks *current_hooks = &nooutput_hooks;
safety_config current_safety_config;

static void generic_rx_checks(void);

static bool is_msg_valid(int index) {
  bool valid = true;
  if (index != -1) {
    const RxStatus *status = &safety.rx_status[index];
    if (!status->valid_checksum || !status->valid_quality_flag || (status->wrong_counters >= MAX_WRONG_COUNTERS)) {
      valid = false;
      safety.controls_allowed = false;
      safety.aol_host_axis_mask = 0U;
      if ((aol_policy != NULL) && (aol_policy->rx_invalid != NULL)) {
        aol_policy->rx_invalid();
      }
    }
  }
  return valid;
}

static int get_addr_check_index(const CANPacket_t *msg, const RxCheck addr_list[], const int len) {
  int index = -1;
  for (int i = 0; i < len; i++) {
    RxStatus *status = &safety.rx_status[i];
    // if multiple msgs are allowed, determine which one is present on the bus
    if (!status->msg_seen) {
      for (uint8_t j = 0U; (j < MAX_ADDR_CHECK_MSGS) && (addr_list[i].msg[j].addr != 0U); j++) {
        if (msg_matches(msg, addr_list[i].msg[j].addr, addr_list[i].msg[j].bus, addr_list[i].msg[j].len)) {
          status->index = j;
          status->msg_seen = true;
          break;
        }
      }
    }

    if (status->msg_seen) {
      const CanMsgCheck *m = &addr_list[i].msg[status->index];
      if (msg_matches(msg, m->addr, m->bus, m->len)) {
        index = i;
        break;
      }
    }
  }
  return index;
}

static void update_counter(RxStatus *status, const CanMsgCheck *m, uint8_t counter) {
  uint8_t expected_counter = (status->last_counter + 1U) % (m->max_counter + 1U);
  status->wrong_counters += (expected_counter == counter) ? -1 : 1;
  status->wrong_counters = SAFETY_CLAMP(status->wrong_counters, 0, MAX_WRONG_COUNTERS);
  status->last_counter = counter;
}

static bool rx_msg_safety_check(const CANPacket_t *msg,
                                const safety_config *cfg,
                                const safety_hooks *safety_hooks) {

  int index = get_addr_check_index(msg, cfg->rx_checks, cfg->rx_checks_len);

  if (index != -1) {
    RxStatus *status = &safety.rx_status[index];
    const CanMsgCheck *m = &cfg->rx_checks[index].msg[status->index];
    status->last_timestamp = microsecond_timer_get();

    // checksum check
    if ((safety_hooks->get_checksum != NULL) && (safety_hooks->compute_checksum != NULL) && !m->ignore_checksum) {
      uint32_t checksum = safety_hooks->get_checksum(msg);
      uint32_t checksum_comp = safety_hooks->compute_checksum(msg);
      status->valid_checksum = checksum_comp == checksum;
    } else {
      status->valid_checksum = m->ignore_checksum;
    }

    // counter check
    if ((safety_hooks->get_counter != NULL) && (m->max_counter > 0U)) {
      uint8_t counter = safety_hooks->get_counter(msg);
      update_counter(status, m, counter);
    } else {
      status->wrong_counters = m->ignore_counter ? 0 : MAX_WRONG_COUNTERS;
    }

    // quality flag check
    if ((safety_hooks->get_quality_flag_valid != NULL) && !m->ignore_quality_flag) {
      status->valid_quality_flag = safety_hooks->get_quality_flag_valid(msg);
    } else {
      status->valid_quality_flag = m->ignore_quality_flag;
    }
  }
  return is_msg_valid(index);
}

bool safety_rx_hook(const CANPacket_t *msg) {
  bool controls_allowed_prev = safety.controls_allowed;

  bool valid = rx_msg_safety_check(msg, &current_safety_config, current_hooks);
  bool whitelisted = get_addr_check_index(msg, current_safety_config.rx_checks, current_safety_config.rx_checks_len) != -1;
  if (valid && whitelisted) {
    current_hooks->rx(msg);
  }
  if (!whitelisted && (current_hooks->optional_rx != NULL)) {
    // Optional ingress is interpreted by the exact mode-owned callback. It
    // cannot satisfy or weaken the required control RX health checks above.
    current_hooks->optional_rx(msg);
  }

  // Handles gas, brake, and regen paddle
  generic_rx_checks();

  // the relay malfunction hook runs on all incoming rx messages.
  // check all applicable tx msgs for liveness on sending bus.
  // used to detect a relay malfunction or control messages from disabled ECUs like the radar
  const int addr = msg->addr;
  for (int i = 0; i < current_safety_config.tx_msgs_len; i++) {
    const CanMsg *m = &current_safety_config.tx_msgs[i];
    if (m->check_relay) {
      stock_ecu_check((m->addr == addr) && (m->bus == msg->bus), m->check_relay_immediately);
    }
  }

  // reset mismatches on rising edge of controls_allowed to avoid rare race condition
  if (safety.controls_allowed && !controls_allowed_prev) {
    safety.heartbeat_engaged_mismatches = 0;
  }

  return valid;
}

static bool tx_msg_safety_check(const CANPacket_t *msg, const CanMsg msg_list[], int len) {
  bool whitelisted = false;
  for (int i = 0; i < len; i++) {
    if (msg_matches(msg, msg_list[i].addr, msg_list[i].bus, msg_list[i].len)) {
      whitelisted = true;
      break;
    }
  }
  return whitelisted;
}

bool safety_tx_hook(CANPacket_t *msg) {
  bool whitelisted = tx_msg_safety_check(msg, current_safety_config.tx_msgs, current_safety_config.tx_msgs_len);
  if ((safety.current_safety_mode == SAFETY_ALLOUTPUT) || (safety.current_safety_mode == SAFETY_ELM327)) {
    whitelisted = true;
  }

  bool safety_allowed = false;
  if (whitelisted) {
    safety_allowed = current_hooks->tx(msg);
  }

  return !safety.relay_malfunction && whitelisted && safety_allowed;
}

static int get_fwd_bus(int bus_num) {
  int destination_bus;
  if (bus_num == 0) {
    destination_bus = 2;
  } else if (bus_num == 2) {
    destination_bus = 0;
  } else {
    destination_bus = -1;
  }
  return destination_bus;
}

int safety_fwd_hook(int bus_num, int addr) {
  bool blocked = safety.relay_malfunction || current_safety_config.disable_forwarding;

  // Block messages that are being checked for relay malfunctions. Safety modes can opt out of this
  // in the case of selective AEB forwarding
  const int destination_bus = get_fwd_bus(bus_num);
  if (!blocked) {
    for (int i = 0; i < current_safety_config.tx_msgs_len; i++) {
      const CanMsg *m = &current_safety_config.tx_msgs[i];
      if (m->check_relay && !m->disable_static_blocking && (m->addr == addr) && (m->bus == (unsigned int)destination_bus)) {
        blocked = true;
        break;
      }
    }
  }

  if (!blocked && (current_hooks->fwd != NULL)) {
    blocked = current_hooks->fwd(bus_num, addr);
  }

  return blocked ? -1 : destination_bus;
}

int safety_fwd_packet_hook(const CANPacket_t *msg) {
  int destination_bus = safety_fwd_hook(msg->bus, msg->addr);
  if ((destination_bus >= 0) && (current_hooks->fwd_packet != NULL) && current_hooks->fwd_packet(msg)) {
    destination_bus = -1;
  }
  return destination_bus;
}

#if defined(ALLOW_DEBUG) || (!defined(STM32H7) && !defined(STM32F4))
bool safety_uses_forward_transform(const CANPacket_t *msg) {
  bool transform = false;
#ifdef ALLOW_DEBUG
  transform = (safety.current_safety_mode == SAFETY_VOLKSWAGEN_MQB) && vw_mqb_isolate_engagement &&
              safety_setup.volkswagen_longitudinal && (msg->bus == 0U) && (msg->addr == MSG_GRA_ACC_01);
#ifndef STM32F4
  transform = transform || ((safety.current_safety_mode == SAFETY_HYUNDAI_CANFD) && (msg->bus == 0U) &&
              ((hyundai_kona_ccnc_feedback && ((msg->addr == 0xEAU) || (msg->addr == 0x1CFU))) ||
               (hyundai_sportage_standby_feedback && (msg->addr == 0xEAU))));
#endif
#else
  (void)msg;
#endif
  return transform;
}

int safety_fwd_output_hook(const CANPacket_t *msg, CANPacket_t *output, bool *replaced) {
  const int destination = safety_fwd_packet_hook(msg);
  if ((destination >= 0) && (current_hooks->fwd_output != NULL)) {
    current_hooks->fwd_output(msg, output, replaced);
  }
  return destination;
}
#endif

// 1Hz safety function called by main. Now just a check for lagging safety messages
void safety_tick(void) {
  const uint8_t MAX_MISSED_MSGS = 10U;
  bool rx_checks_invalid = false;
  uint32_t ts = microsecond_timer_get();
  for (int i=0; i < current_safety_config.rx_checks_len; i++) {
    RxStatus *status = &safety.rx_status[i];
    uint32_t elapsed_time = safety_get_ts_elapsed(ts, status->last_timestamp);
    // lag threshold is max of: 1s and MAX_MISSED_MSGS * expected timestep.
    // Quite conservative to not risk false triggers.
    // 2s of lag is worse case, since the function is called at 1Hz
    uint32_t frequency = current_safety_config.rx_checks[i].msg[status->index].frequency;
    uint32_t timestep = 1000000U / SAFETY_MAX(frequency, 1U);  // frequency < 10Hz is invalid below
    bool lagging = elapsed_time > SAFETY_MAX(timestep * MAX_MISSED_MSGS, 1000000U);
    status->lagging = lagging;

    // enforce minimum frequency for safety-relevant messages
    bool frequency_invalid = frequency < 10U;
    if (lagging || frequency_invalid || !is_msg_valid(i)) {
      rx_checks_invalid = true;
      safety.controls_allowed = false;
      safety.aol_host_axis_mask = 0U;
    }
  }

  safety.safety_rx_checks_invalid = rx_checks_invalid;
}

static void relay_malfunction_set(void) {
  safety.relay_malfunction = true;
}

static void generic_rx_checks(void) {
  safety.gas_pressed_prev = safety.gas_pressed;

  // exit controls on rising edge of brake press
  if (safety.brake_pressed && (!safety.brake_pressed_prev || safety.vehicle_moving)) {
    safety.controls_allowed = false;
  }
  safety.brake_pressed_prev = safety.brake_pressed;

  // exit controls on rising edge of regen paddle
  if (safety.regen_braking && (!safety.regen_braking_prev || safety.vehicle_moving)) {
    safety.controls_allowed = false;
  }
  safety.regen_braking_prev = safety.regen_braking;

  // exit controls on rising edge of steering override/disengage
  if (safety.steering_disengage && !safety.steering_disengage_prev) {
    safety.controls_allowed = false;
  }
  safety.steering_disengage_prev = safety.steering_disengage;
}

static void stock_ecu_check(bool stock_ecu_detected, bool immediate) {
  // allow 1s of transition timeout after relay changes state before assessing malfunctioning
  const uint32_t RELAY_TRNS_TIMEOUT = 1U;

  // check if stock ECU is on bus broken by car harness
  if ((immediate || (safety.safety_mode_cnt > RELAY_TRNS_TIMEOUT)) && stock_ecu_detected) {
    relay_malfunction_set();
  }
}

int set_safety_hooks(uint16_t mode, uint16_t param) {
  tesla_preap_pedal_mode_reset(mode);
  const safety_hook_config safety_hook_registry[] = {
    {SAFETY_SILENT, &nooutput_hooks},
    {SAFETY_HONDA_NIDEC, &honda_nidec_hooks},
    {SAFETY_TOYOTA, &toyota_hooks},
    {SAFETY_ELM327, &elm327_hooks},
    {SAFETY_GM, &gm_hooks},
    {SAFETY_HONDA_BOSCH, &honda_bosch_hooks},
    {SAFETY_HYUNDAI, &hyundai_hooks},
    {SAFETY_CHRYSLER, &chrysler_hooks},
    {SAFETY_SUBARU, &subaru_hooks},
    {SAFETY_SUBARU_PREGLOBAL, &subaru_preglobal_hooks},
    {SAFETY_VOLKSWAGEN_MQB, &volkswagen_mqb_hooks},
    {SAFETY_VOLKSWAGEN_MEB, &volkswagen_meb_hooks},
    {SAFETY_NISSAN, &nissan_hooks},
    {SAFETY_NOOUTPUT, &nooutput_hooks},
    {SAFETY_HYUNDAI_LEGACY, &hyundai_legacy_hooks},
    {SAFETY_MAZDA, &mazda_hooks},
    {SAFETY_BODY, &body_hooks},
    {SAFETY_FORD, &ford_hooks},
    {SAFETY_RIVIAN, &rivian_hooks},
    {SAFETY_TESLA, &tesla_hooks},
    {SAFETY_TESLA_PREAP, &tesla_preap_hooks},
    {SAFETY_VOLVO, &volvo_dispatch_hooks},
    {SAFETY_GWM, &gwm_hooks},
    {SAFETY_HYUNDAI_CANFD, &hyundai_canfd_hooks},
#ifdef ALLOW_DEBUG
    {SAFETY_MG, &mg_hooks},
    {SAFETY_CHRYSLER_CUSW, &chrysler_cusw_hooks},
    {SAFETY_PSA, &psa_hooks},
    {SAFETY_BYD, &byd_hooks},
    {SAFETY_LEAPMOTOR, &leapmotor_hooks},
    {SAFETY_VOLKSWAGEN_MLB, &volkswagen_mlb_hooks},
    {SAFETY_VOLKSWAGEN_PQ, &volkswagen_pq_hooks},
    {SAFETY_ALLOUTPUT, &alloutput_hooks},
#endif
  };

  vehicle_speed = (struct sample_t){0};
  vehicle_speed_2 = (struct sample_t){0};
  curvature_state = (CurvatureSteeringState){0};
  ford_bp_shadow_curvature_raw = 0;
  (void)ford_bp_init(0U);
  safety = (SafetyState){
    .current_safety_mode = safety.current_safety_mode,
    .current_safety_param = safety.current_safety_param,
    .heartbeat_engaged = safety.heartbeat_engaged,
    .heartbeat_engaged_mismatches = safety.heartbeat_engaged_mismatches,
    .alternative_experience = safety.alternative_experience,
  };
  if ((aol_policy != NULL) && (aol_policy->reset != NULL)) {
    aol_policy->reset();
  }
  aol_policy = NULL;
  safety_setup = (SafetySetup){.toyota_dbc_eps_torque_factor = 100};
  current_safety_config = (safety_config){0};

  int set_status = -1;  // not set
  int hook_config_count = sizeof(safety_hook_registry) / sizeof(safety_hook_config);
  for (int i = 0; i < hook_config_count; i++) {
    if (safety_hook_registry[i].id == mode) {
#ifndef ALLOW_DEBUG
      if ((mode == SAFETY_SUBARU_PREGLOBAL) && (param != SUBARU_PG_OUTBACK_STOCK_ACC)) {
        current_hooks = &nooutput_hooks;
        safety.current_safety_mode = SAFETY_NOOUTPUT;
        safety.current_safety_param = 0;
        continue;
      }
#endif
      if ((mode == SAFETY_VOLVO) && (param != 0U) && (param != 2U) && (param != 8U) && (param != 18U) && (param != 50U) &&
          (param != 114U) && (param != 178U)) {
        current_hooks = &nooutput_hooks;
        safety.current_safety_mode = SAFETY_NOOUTPUT;
        safety.current_safety_param = 0;
        continue;
      }
      const bool preap_pedal_ready = ((param == 1U) || (param == 3U) || (param == 7U) || (param == 19U)) &&
        tesla_preap_pedal_startup.staged_ready && (tesla_preap_pedal_startup.staged[2] == param) &&
        tesla_preap_pedal_config_valid(tesla_preap_pedal_startup.staged);
      if ((mode == SAFETY_TESLA_PREAP) && (param != 0U) && (param != 2U) && (param != 6U) && (param != 18U) &&
          !tesla_preap_no_pedal_param(param) && !preap_pedal_ready) {
        current_hooks = &nooutput_hooks;
        safety.current_safety_mode = SAFETY_NOOUTPUT;
        safety.current_safety_param = 0;
        continue;
      }
      const bool raven = (mode == SAFETY_TESLA) && ((param == TESLA_RAVEN) || (param == TESLA_RAVEN_PT) || (param == TESLA_RAVEN_PT_LONG));
      if ((mode == SAFETY_TESLA) && !raven && (((param & ~(TESLA_HW1_FLAG | 257U)) != 0U) || ((param & TESLA_HW1_FLAG) && (param & 256U))) && !tesla_extended_param_valid(param)) {
        current_hooks = &nooutput_hooks;
        safety.current_safety_mode = SAFETY_NOOUTPUT;
        safety.current_safety_param = 0;
        continue;
      }
      current_hooks = ((mode == SAFETY_TESLA) && GET_FLAG(param, TESLA_HW1_FLAG)) ?
                      &tesla_hw1_hooks : safety_hook_registry[i].hooks;
      if (raven) {
        current_hooks = &tesla_raven_hooks;
      }
      safety.current_safety_mode = mode;
      safety.current_safety_param = param;
      set_status = 0;  // set
    }
  }
  if ((set_status == 0) && (current_hooks->init != NULL)) {
    current_safety_config = current_hooks->init(param);
  }
  return set_status;
}

// convert a trimmed integer to signed 32 bit int
int to_signed(int d, int bits) {
  int d_signed = d;
  int max_value = (1 << SAFETY_MAX((bits - 1), 0));
  if (d >= max_value) {
    d_signed = d - (1 << SAFETY_MAX(bits, 0));
  }
  return d_signed;
}

// given a new sample, update the sample_t struct
void update_sample(struct sample_t *sample, int sample_new) {
  for (int i = MAX_SAMPLE_VALS - 1; i > 0; i--) {
    sample->values[i] = sample->values[i-1];
  }
  sample->values[0] = sample_new;

  // get the minimum and maximum measured samples
  sample->min = sample->values[0];
  sample->max = sample->values[0];
  for (int i = 1; i < MAX_SAMPLE_VALS; i++) {
    if (sample->values[i] < sample->min) {
      sample->min = sample->values[i];
    }
    if (sample->values[i] > sample->max) {
      sample->max = sample->values[i];
    }
  }
}

int ROUND(float val) {
  return val + ((val > 0.0) ? 0.5 : -0.5);
}

void enter_controls(void) {
  safety.controls_allowed = true;
  safety.heartbeat_engaged_mismatches = 0U;
}

void pcm_cruise_check(bool cruise_engaged) {
  // Enter controls on rising edge of stock ACC, exit controls if stock ACC disengages
  if (!cruise_engaged) {
    safety.controls_allowed = false;
  }
  if (cruise_engaged && !safety.cruise_engaged_prev) {
    enter_controls();
  }
  safety.cruise_engaged_prev = cruise_engaged;
}

void speed_mismatch_check(const float speed_2) {
  // Disable controls if speeds from two sources are too far apart.
  // For safety modes that use speed to adjust torque or angle limits
  // compared in vehicle_speed's integer units, so the limit is exact
  const int MAX_SPEED_DELTA = 2 * (int)VEHICLE_SPEED_FACTOR;  // 2 m/s
  bool is_invalid_speed = SAFETY_ABS(ROUND(speed_2 * VEHICLE_SPEED_FACTOR) - vehicle_speed.values[0]) > MAX_SPEED_DELTA;
  if (is_invalid_speed) {
    safety.controls_allowed = false;
  }
}

#endif  // SAFETY_H
