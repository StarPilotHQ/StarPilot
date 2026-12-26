#pragma once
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
      (current_safety_mode == SAFETY_VOLKSWAGEN_MQB) &&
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

static int run_setup(uint16_t mode, uint16_t param, uint32_t now) {
  safety_event.now = now;
  return set_safety_hooks(mode, param);
}

static void set_engaged(bool engaged) {
  heartbeat_engaged = engaged;
}

static void check_engaged(void) {
  if (controls_allowed && !heartbeat_engaged) {
    heartbeat_engaged_mismatches++;
    if (heartbeat_engaged_mismatches >= 3U) {
      controls_allowed = false;
    }
  } else {
    heartbeat_engaged_mismatches = 0U;
  }
}

static void set_experience(int experience) {
  alternative_experience = experience;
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
  safety_mode_cnt++;
  safety_tick();
}

#ifdef SECONDARY_SAFETY
static void run_health(uint8_t bus, uint8_t tec, bool error_passive, bool bus_off) {
  safety_can_health_update(bus, tec, error_passive, bus_off);
}
#endif

static const SafetyField state_fields[] = {
  {&controls_allowed, sizeof(controls_allowed)},
  {&relay_malfunction, sizeof(relay_malfunction)},
  {&gas_pressed, sizeof(gas_pressed)},
  {&gas_pressed_prev, sizeof(gas_pressed_prev)},
  {&brake_pressed, sizeof(brake_pressed)},
  {&brake_pressed_prev, sizeof(brake_pressed_prev)},
  {&regen_braking, sizeof(regen_braking)},
  {&regen_braking_prev, sizeof(regen_braking_prev)},
  {&steering_disengage, sizeof(steering_disengage)},
  {&steering_disengage_prev, sizeof(steering_disengage_prev)},
  {&cruise_engaged_prev, sizeof(cruise_engaged_prev)},
  {&vehicle_speed, sizeof(vehicle_speed)},
  {&vehicle_speed_2, sizeof(vehicle_speed_2)},
  {&vehicle_moving, sizeof(vehicle_moving)},
  {&acc_main_on, sizeof(acc_main_on)},
  {&cruise_button_prev, sizeof(cruise_button_prev)},
  {&safety_rx_checks_invalid, sizeof(safety_rx_checks_invalid)},
  {&desired_torque_last, sizeof(desired_torque_last)},
  {&rt_torque_last, sizeof(rt_torque_last)},
  {&valid_steer_req_count, sizeof(valid_steer_req_count)},
  {&invalid_steer_req_count, sizeof(invalid_steer_req_count)},
  {&torque_meas, sizeof(torque_meas)},
  {&torque_driver, sizeof(torque_driver)},
  {&ts_torque_check_last, sizeof(ts_torque_check_last)},
  {&ts_steer_req_mismatch_last, sizeof(ts_steer_req_mismatch_last)},
  {&heartbeat_engaged, sizeof(heartbeat_engaged)},
  {&heartbeat_engaged_mismatches, sizeof(heartbeat_engaged_mismatches)},
  {&rt_angle_msgs, sizeof(rt_angle_msgs)},
  {&ts_angle_check_last, sizeof(ts_angle_check_last)},
  {&desired_angle_last, sizeof(desired_angle_last)},
  {&angle_meas, sizeof(angle_meas)},
  {&curvature_state, sizeof(curvature_state)},
  {&alternative_experience, sizeof(alternative_experience)},
  {&safety_mode_cnt, sizeof(safety_mode_cnt)},
  {&current_safety_mode, sizeof(current_safety_mode)},
  {&current_safety_param, sizeof(current_safety_param)},
  {&rx_status, sizeof(rx_status)},
  {&aol_optional_release_capable, sizeof(aol_optional_release_capable)},
  {&aol_host_axis_mask, sizeof(aol_host_axis_mask)},
  {&aol_host_request_ts, sizeof(aol_host_request_ts)},
  {&can_bus0_degraded, sizeof(can_bus0_degraded)},
};

#ifdef SECONDARY_SAFETY
static bool same_authority(bool allowed, uint16_t mode, uint16_t param, bool malfunction) {
  return (controls_allowed == allowed) && (current_safety_mode == mode) &&
         (current_safety_param == param) && (relay_malfunction == malfunction);
}

const SafetyEngine dual_secondary = {
  .fields = state_fields,
  .rx = run_rx, .tx = run_tx, .forward = run_forward, .setup = run_setup,
  .heartbeat = set_engaged, .check_heartbeat = check_engaged, .experience = set_experience,
  .request = run_request, .permissions = read_permissions, .requests = read_requests,
  .configure = tesla_preap_pedal_config_word, .tick = run_tick, .matches = same_authority,
  .health = run_health,
};
#endif
