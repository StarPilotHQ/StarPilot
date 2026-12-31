#pragma once
#include <stddef.h>
#include "board/dual_safety.h"
#include "opendbc/safety/can_tx.h"

static SafetyEvent safety_event;
// Each safety engine reads the same sampled time and stages its own emissions.
// Only the paired driver may commit matching emissions to hardware.
uint32_t microsecond_timer_get(void);
uint32_t microsecond_timer_get(void) {
  return safety_event.now;
}

#include "opendbc/safety/safety.h"
#include "opendbc/safety/modes/tesla_preap_pedal_transport.h"

void can_send(CANPacket_t *packet, uint8_t bus, bool skip) {
  SafetyEmissions *out = &safety_event.emissions;
  if (skip || (bus != packet->bus) || (out->count >= 2U)) {
    out->overflow = true;
  } else if (safety_tx_hook(packet)) {
    out->frames[out->count] = *packet;
    out->count++;
  }
}

static bool run_rx(const CANPacket_t *msg, uint32_t now, SafetyEmissions *result) {
  safety_event.now = now;
  safety_event.emissions.count = 0U;
  safety_event.emissions.overflow = false;
  bool valid = safety_rx_hook(msg);
  result->count = (safety_event.emissions.count <= 2U) ? safety_event.emissions.count : 0U;
  result->overflow = safety_event.emissions.overflow || (safety_event.emissions.count > 2U);
  for (uint8_t i = 0U; i < result->count; i++) {
    result->frames[i] = safety_event.emissions.frames[i];
  }
  return valid;
}

static bool run_tx(CANPacket_t *msg, uint32_t now) {
  safety_event.now = now;
  return safety_tx_hook(msg);
}

static int run_forward(const CANPacket_t *msg, CANPacket_t *output, bool *replaced, uint32_t now) {
  safety_event.now = now;
#ifdef ALLOW_DEBUG
  if (
#ifdef STM32F4
      (safety.current_safety_mode == SAFETY_VOLKSWAGEN_MQB) &&
#endif
      safety_uses_forward_transform(msg)) {
    return safety_fwd_output_hook(msg, output, replaced);
  }
#else
  SAFETY_UNUSED(output);
  SAFETY_UNUSED(replaced);
#endif
  return safety_fwd_packet_hook(msg);
}

typedef struct {
  const safety_hooks *hooks;
  const RxCheck *rx;
  const CanMsg *tx;
  const AolSafetyPolicy *policy;
  const LongitudinalLimits *gm_limits;
  const AngleSteeringParams *pinion;
} SafetyBindings;

static volatile SafetyBindings bindings = {.hooks = &nooutput_hooks, .pinion = &ford_pinion_geometry[0]};

static bool bindings_valid(void) {
  return (current_hooks == bindings.hooks) && (current_safety_config.rx_checks == bindings.rx) &&
         (current_safety_config.tx_msgs == bindings.tx) && (aol_policy == bindings.policy) &&
         (safety_setup.gm_long_limits == bindings.gm_limits) && (ford_bp_pinion_params == bindings.pinion);
}

static int run_setup(uint16_t mode, uint16_t param, uint32_t now) {
  safety_event.now = now;
  int result = set_safety_hooks(mode, param);
  bindings = (SafetyBindings){current_hooks, current_safety_config.rx_checks, current_safety_config.tx_msgs, aol_policy, safety_setup.gm_long_limits, ford_bp_pinion_params};
  return result;
}

static void set_engaged(bool engaged) {
  safety.heartbeat_engaged = engaged;
}

static void check_engaged(void) {
  if (safety.controls_allowed && !safety.heartbeat_engaged) {
    safety.heartbeat_engaged_mismatches++;
    if (safety.heartbeat_engaged_mismatches >= 3U) {
      safety.controls_allowed = false;
    }
  } else {
    safety.heartbeat_engaged_mismatches = 0U;
  }
}

static void set_experience(int experience) {
  safety.alternative_experience = experience;
}

static void run_request(uint8_t mask, uint32_t now) {
  safety_event.now = now;
  aol_set_host_request(mask);
}

static uint8_t read_permissions(uint32_t now) {
  safety_event.now = now;
  return aol_get_permission_mask();
}

static uint8_t read_requests(uint32_t now) {
  safety_event.now = now;
  return aol_get_request_mask();
}

static void run_tick(uint32_t now) {
  safety_event.now = now;
  safety.safety_mode_cnt++;
  safety_tick();
}

static const SafetyField state_fields[] = {
  {&safety, sizeof(safety)},
  {&vehicle_speed, sizeof(vehicle_speed)},
  {&vehicle_speed_2, sizeof(vehicle_speed_2)},
  {&curvature_state, sizeof(curvature_state)},
  {&ford_bp_lateral, sizeof(ford_bp_lateral)},
  {&ford_bp_pinion_curvature, sizeof(ford_bp_pinion_curvature)},
  {&ford_bp_angle_mode_engaged, sizeof(ford_bp_angle_mode_engaged)},
  {&ford_bp_shadow_curvature_raw, sizeof(ford_bp_shadow_curvature_raw)},
  {&desired_path_angle_last, sizeof(desired_path_angle_last)},
  {&desired_path_offset_last, sizeof(desired_path_offset_last)},
  {&safety_setup, offsetof(SafetySetup, gm_long_limits)},
  {&current_safety_config.rx_checks_len, sizeof(current_safety_config.rx_checks_len)},
  {&current_safety_config.tx_msgs_len, sizeof(current_safety_config.tx_msgs_len)},
  {&current_safety_config.disable_forwarding, sizeof(current_safety_config.disable_forwarding)},
};

#ifdef SECONDARY_SAFETY
static bool same_authority(bool allowed, uint16_t mode, uint16_t param, bool malfunction) {
  return bindings_valid() && (safety.controls_allowed == allowed) && (safety.current_safety_mode == mode) &&
         (safety.current_safety_param == param) && (safety.relay_malfunction == malfunction);
}

const SafetyEngine dual_secondary = {
  .fields = state_fields,
  .rx = run_rx, .tx = run_tx, .forward = run_forward, .setup = run_setup,
  .heartbeat = set_engaged, .check_heartbeat = check_engaged, .experience = set_experience,
  .request = run_request, .permissions = read_permissions, .requests = read_requests,
  .configure = tesla_preap_pedal_config_word, .tick = run_tick, .matches = same_authority,
};
#endif
