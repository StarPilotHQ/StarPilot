#pragma once
#include "opendbc/safety/declarations.h"
#include "tesla_preap_pedal.h"
#include "tesla_preap_radar.h"

static bool tesla_preap_admitted = false;
static bool tesla_preap_no_pedal_acc = false;
static bool tesla_preap_stock_cruise = false;
static bool tesla_preap_stock_acc_armed = false;
static bool tesla_preap_stock_enabled = false;
static bool tesla_preap_stock_override = false;
static bool tesla_preap_pedal_held = true;
static uint8_t tesla_preap_raw_pedal = 0U;
static uint32_t tesla_preap_pedal_ts = 0U;
static uint32_t tesla_preap_esp_ts = 0U;
static uint32_t tesla_preap_set_ts = 0U;
static float tesla_preap_set_mps = 0.0F;

typedef struct {
  uint32_t unsettled_ts;
  uint32_t rise_ts;
  uint8_t counter;
  float rpm;
  float avg_rpm;
  float avg_torque;
  float energy;
  float error;
  bool ready;
  bool ramp;
  float last_torque;
  uint32_t torque_change_ts;
  uint32_t correction_ts;
  uint8_t floor;
} TeslaPreapCruiseThrottle;
static TeslaPreapCruiseThrottle tesla_preap_throttle;
static bool tesla_preap_stock_pull_seen = false;
static uint32_t tesla_preap_stock_pull_ts = 0U;
static uint32_t tesla_preap_stock_cruise_ts = 0U;
static bool tesla_preap_speed_tx_seen = false;
static uint32_t tesla_preap_speed_tx_ts = 0U;
static bool tesla_preap_pedal_long_armed = false;
static bool tesla_preap_pedal_pull_seen = false;
static bool tesla_preap_doors_open = true;
static int tesla_preap_gear = 0;
static int tesla_preap_lever_previous = 2;
static uint32_t tesla_preap_engage_ts = 0U;
static bool tesla_preap_pending_physical = false;
static bool tesla_preap_engage_seen = false;
static bool tesla_preap_brake_valid = false;
static bool tesla_preap_brake_msg = true;
static bool tesla_preap_brake_di = true;
static bool tesla_preap_eps_fault = true;
static bool tesla_preap_eps_temporary = false;
static bool tesla_preap_belt_seen = false;
static bool tesla_preap_belt_latched = false;
static bool tesla_preap_belt_valid = false;
static uint32_t tesla_preap_belt_ts = 0U;
static bool tesla_preap_axis = false;
static bool tesla_preap_requested = false;
static bool tesla_preap_stw_seen = false;
static bool tesla_preap_physical_counter_seen = false;
static bool tesla_preap_echo_pending = false;
static uint8_t tesla_preap_stw[8];
static uint8_t tesla_preap_echo[8];
static uint32_t tesla_preap_stw_ts = 0U;
static uint32_t tesla_preap_echo_ts = 0U;

static inline float tesla_preap_abs(float x) {
  return (x < 0.0F) ? -x : x;
}

static void tesla_preap_clear(void) {
  tesla_preap_stock_acc_armed = false;
  tesla_preap_stock_pull_seen = false;
  if (tesla_preap_pedal_configured) { pcm_cruise_check(false); }
  tesla_preap_pedal_long_armed = false;
  tesla_preap_pedal_pull_seen = false;
  tesla_preap_pedal_tx_seen = false;
  tesla_preap_pedal_tx_enabled = false;
  tesla_preap_engage_seen = false;
  tesla_preap_pending_physical = false;
  tesla_preap_lever_previous = 2;
  tesla_preap_echo_pending = false;
  tesla_preap_stw_seen = false;
  tesla_preap_physical_counter_seen = false;
}

static void tesla_preap_reset(void) {
  tesla_preap_clear();
  tesla_preap_pending_physical = false;
  tesla_preap_belt_seen = false;
  tesla_preap_belt_latched = false;
  tesla_preap_belt_valid = false;
  tesla_preap_requested = false;
  tesla_preap_stw_seen = false;
  tesla_preap_echo_pending = false;
}

static uint32_t tesla_preap_checksum(const CANPacket_t *msg) { return msg->data[7]; }
static uint32_t tesla_preap_compute_checksum(const CANPacket_t *msg) { return tesla_preap_crc(msg); }

static bool tesla_preap_sources_ready(bool require_belt) {
  bool ready = tesla_preap_admitted && !safety.safety_rx_checks_invalid && tesla_preap_brake_valid &&
    !tesla_preap_eps_fault && tesla_preap_belt_seen && tesla_preap_belt_valid && (!require_belt || tesla_preap_belt_latched) &&
    (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_belt_ts) <= 1000000U) && tesla_preap_stw_seen &&
    (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_stw_ts) <= 300000U);
  const uint32_t now = microsecond_timer_get();
  for (int i = 0; i < current_safety_config.rx_checks_len; i++) {
    ready = ready && safety.rx_status[i].msg_seen &&
      safety.rx_status[i].valid_checksum &&
      safety.rx_status[i].valid_quality_flag &&
      (safety.rx_status[i].wrong_counters < MAX_WRONG_COUNTERS) &&
      (safety_get_ts_elapsed(now, safety.rx_status[i].last_timestamp) <= 1000000U);
  }
  return ready;
}

static void tesla_preap_host_request(uint8_t mask) { tesla_preap_requested |= mask != 0U; }

static uint8_t tesla_preap_request_mask(void) {
  uint8_t request = 0U;
  const bool expired = tesla_preap_requested &&
    (safety_get_ts_elapsed(microsecond_timer_get(), safety.aol_host_request_ts) > AOL_HOST_REQUEST_TIMEOUT_US);
  if (expired || safety.relay_malfunction || !aol_rx_healthy() || !tesla_preap_sources_ready(false) ||
      (tesla_preap_pedal_configured && !tesla_preap_pedal_feedback_ready(microsecond_timer_get()))) {
    tesla_preap_pending_physical = false;
    tesla_preap_clear();
  } else if (!safety.heartbeat_engaged) {
    tesla_preap_engage_seen = false;
  } else {
    if (tesla_preap_pending_physical &&
      (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_engage_ts) <= 300000U) &&
      ((safety.aol_host_axis_mask & 1U) != 0U)) {
      tesla_preap_engage_seen = true;
      tesla_preap_pending_physical = false;
    }
    request = safety.aol_host_axis_mask & ((tesla_preap_pedal_configured || tesla_preap_no_pedal_acc) ? 3U : 1U);
  }
  return request;
}

static bool tesla_preap_stock_acc_current(void) {
  return tesla_preap_stock_acc_armed && tesla_preap_stock_cruise &&
    (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_stock_cruise_ts) <= 250000U);
}

static uint8_t tesla_preap_permission(void) {
  const uint8_t request = tesla_preap_request_mask();
  const bool lateral_ready = tesla_preap_engage_seen && (tesla_preap_gear == 4) && !tesla_preap_doors_open &&
    !safety.steering_disengage && !tesla_preap_eps_temporary;
  uint8_t permission = lateral_ready ? (request & 1U) : 0U;
  const bool ordinary_ready = tesla_preap_engage_seen && (tesla_preap_gear == 4) && !tesla_preap_doors_open &&
    !safety.steering_disengage && !tesla_preap_eps_fault;
  if (tesla_preap_pedal_configured && tesla_preap_pedal_long_armed && tesla_preap_pedal_tx_seen && ordinary_ready && safety.controls_allowed && !safety.brake_pressed && !safety.gas_pressed &&
      tesla_preap_sources_ready(true) && tesla_preap_pedal_feedback_ready(microsecond_timer_get())) {
    permission |= request & 2U;
  }
  if (tesla_preap_no_pedal_acc && ordinary_ready && safety.controls_allowed && !safety.brake_pressed &&
      tesla_preap_stock_acc_current() && tesla_preap_sources_ready(true)) {
    permission |= request & 2U;
  }
  return permission;
}

static void tesla_preap_optional_rx(const CANPacket_t *msg) {
  tesla_preap_radar_rx(msg);
  if ((msg->addr == 0x552U) && tesla_preap_pedal_configured && (msg->bus == tesla_preap_pedal_bus)) {
    bool ready = false;
    if (GET_LEN(msg) == 6U) {
      ready = tesla_preap_pedal_feedback(msg->data, msg->bus, microsecond_timer_get());
    } else {
      tesla_preap_pedal_feedback_healthy = false;
      tesla_preap_pedal_feedback_seen = false;
    }
    safety.gas_pressed = tesla_preap_pedal_gas(ready, microsecond_timer_get());
    if (!ready) {
      safety.controls_allowed = false;
      tesla_preap_clear();
    } else if (safety.gas_pressed || (tesla_preap_pedal_feedback_state != TESLA_PREAP_PEDAL_STATE_OK)) {
      // Preserve the existing engaged mode through gas override, but require a
      // real zero/disabled command before any resumed active demand. The same
      // holds once the interceptor is back in its idle timeout state.
      tesla_preap_pedal_tx_seen = false;
      tesla_preap_pedal_tx_enabled = false;
    } else {
      // Healthy feedback without driver demand preserves the accepted TX state.
    }
  }

  if (msg_matches(msg, 0x201U, 0U, 5U)) {
    tesla_preap_belt_seen = true;
    tesla_preap_belt_ts = microsecond_timer_get();
    const unsigned int buckle = (msg->data[0] >> 4U) & 3U;
    tesla_preap_belt_valid = buckle <= 1U;
    tesla_preap_belt_latched = buckle == 1U;
    if (!tesla_preap_belt_latched) {
      safety.controls_allowed = false;
      if (tesla_preap_pedal_configured) { pcm_cruise_check(false); }
      tesla_preap_pedal_long_armed = false;
      tesla_preap_pedal_pull_seen = false;
      tesla_preap_pedal_tx_seen = false;
      tesla_preap_pedal_tx_enabled = false;
      if (!tesla_preap_axis || !tesla_preap_belt_valid) { tesla_preap_clear(); }
    }
  }
}

// DI_pedalPos includes factory throttle. A speed estimate alone cannot authorize
// an automatic stalk step. Require three seconds of observed speed regulation.
static void tesla_preap_update_throttle(const CANPacket_t *msg, uint32_t now) {
  TeslaPreapCruiseThrottle *s = &tesla_preap_throttle;
  const uint8_t counter = msg->data[1] >> 5U;
  const uint8_t raw = msg->data[6];
  const uint32_t torque_raw = GET_BYTES_LE(msg, 0, 2) & 8191U;
  const float torque = (float)to_signed((int)torque_raw, 13) * 0.25F;
  const float rpm = (float)to_signed((int)GET_BYTES_LE(msg, 4, 2), 16);
  if ((safety_get_ts_elapsed(now, tesla_preap_pedal_ts) > 50000U) || (counter != ((s->counter + 1U) & 7U))) {
    s->unsettled_ts = now;
    s->energy = 0.0F;
    s->error = 0.0F;
    s->rpm = rpm;
    s->avg_rpm = rpm;
    s->avg_torque = torque;
  }
  s->counter = counter;
  // A first drop after a steady pedal may just be a partial release.
  const bool falling = (raw < tesla_preap_raw_pedal) && (torque <= s->last_torque);
  if (safety_get_ts_elapsed(now, s->torque_change_ts) >= 100000U) {
    s->unsettled_ts = now;
  }
  if (falling) {
    s->correction_ts = now;
  }
  // CAN delivery can cross the next DI sample. Never carry permission over
  // renewed demand, a lost sample, or a change of set speed.
  const bool correcting = falling || (s->ready && (raw <= tesla_preap_raw_pedal) && (torque <= s->last_torque) &&
    (safety_get_ts_elapsed(now, s->correction_ts) <= 30000U));
  if (torque != s->last_torque) {
    s->torque_change_ts = now;
    s->last_torque = torque;
  }
  if (raw > tesla_preap_raw_pedal) {
    s->rise_ts = now;
  }
  // Estimate the opposing torque response at 100 Hz, as in CruiseThrottle.
  s->rpm += 0.1F * (rpm - s->rpm);
  s->avg_rpm += 0.04F * (s->rpm - s->avg_rpm);
  s->avg_torque += 0.04F * (torque - s->avg_torque);
  const float dr = 0.5F * (s->rpm - s->avg_rpm);
  const float dq = torque - s->avg_torque;
  const float residual = dq + dr;
  s->error += 0.01F * ((residual * residual) - s->error);
  s->energy += 0.01F * ((dq * dq) + (dr * dr) - s->energy);
  s->ramp = (torque > 6.0F) && (dq > 6.0F);
  if (!tesla_preap_stock_enabled || (raw == 0U) || (raw > 250U) || (rpm <= 0.0F) || (rpm > 17000.0F) ||
      (tesla_preap_abs(torque) > 750.0F) || (tesla_preap_abs(residual) >= 2.5F) || (tesla_preap_abs(dq) >= 6.0F)) {
    s->unsettled_ts = now;
  }
  if (s->unsettled_ts == now) {
    s->floor = 250U;
  }
  if ((raw > 0U) && (raw < s->floor)) {
    s->floor = raw;
  }
  s->ready = (raw <= s->floor) && (safety_get_ts_elapsed(now, s->unsettled_ts) >= 3000000U) &&
    correcting && (dq < -0.5F) && (dr > 0.5F) &&
    (safety_get_ts_elapsed(now, s->rise_ts) >= 100000U) && (s->energy > 0.25F) && (s->error < (0.36F * s->energy));
}

static bool tesla_preap_override_fresh(uint32_t now) {
  return (safety_get_ts_elapsed(now, tesla_preap_stock_cruise_ts) <= 250000U) &&
         (safety_get_ts_elapsed(now, tesla_preap_esp_ts) <= 100000U) &&
         (safety_get_ts_elapsed(now, tesla_preap_pedal_ts) <= 50000U);
}

static void tesla_preap_rx_hook(const CANPacket_t *msg) {
  if (msg->addr == 0x552U) { tesla_preap_optional_rx(msg); }
  if (msg->bus == 0U) {
    if (tesla_preap_no_pedal_acc && (msg->addr == 0x368U)) {
      const unsigned int cruise = msg->data[1] >> 4U;
      tesla_preap_stock_cruise_ts = microsecond_timer_get();
      const bool active = ((cruise == 2U) || (cruise == 4U)) && (msg->data[6] > 0U) && (msg->data[6] <= 250U);
      if (tesla_preap_stock_acc_armed && tesla_preap_stock_cruise && !active) {
        tesla_preap_stock_acc_armed = false;
        tesla_preap_stock_pull_seen = false;
      }
      tesla_preap_stock_cruise = active;
      tesla_preap_stock_override = cruise == 4U;
      // On Pre-AP, byte 6 holds the factory set speed. Bit 31 selects km/h.
      const float target = (float)msg->data[6] * (((msg->data[3] & 0x80U) != 0U) ? KPH_TO_MS : 0.44704F);
      if (!tesla_preap_stock_enabled || (target != tesla_preap_set_mps)) {
        tesla_preap_set_ts = tesla_preap_stock_cruise_ts;
        tesla_preap_throttle.unsettled_ts = tesla_preap_stock_cruise_ts;
        tesla_preap_throttle.floor = 250U;
        tesla_preap_throttle.ready = false;
        tesla_preap_set_mps = target;
      }
      tesla_preap_stock_enabled = active && (cruise == 2U);
      if (!tesla_preap_stock_enabled) {
        tesla_preap_pedal_held = tesla_preap_raw_pedal != 0U;
      }
    }
    if (msg->addr == 0x370U) {
      const unsigned int angle_raw = ((msg->data[4] & 0x3FU) << 8U) | msg->data[5];
      const int angle = (int)angle_raw - 8192;
      update_sample(&safety.angle_meas, angle);
      const int hands = msg->data[4] >> 6U;
      const int status = msg->data[6] >> 5U;
      const int error = msg->data[2] >> 4U;
      tesla_preap_eps_temporary = status == 0;
      tesla_preap_eps_fault = (status >= 3) || (error == 15);
      safety.steering_disengage = tesla_preap_eps_fault || (hands >= 2) || ((status == 0) && (error >= 6) && (error <= 9));
    }
    if (msg->addr == 0x155U) {
      const float speed = ((msg->data[5] << 8U) | msg->data[6]) * 0.01F * KPH_TO_MS;
      UPDATE_VEHICLE_SPEED(speed);
      tesla_preap_esp_ts = microsecond_timer_get();
      safety.vehicle_moving = speed > (0.5F * KPH_TO_MS);
    }
    if ((msg->addr == 0x108U) && !tesla_preap_pedal_configured) {
      if (tesla_preap_no_pedal_acc) {
        tesla_preap_update_throttle(msg, microsecond_timer_get());
      }
      tesla_preap_raw_pedal = msg->data[6];
      tesla_preap_pedal_ts = microsecond_timer_get();
      safety.gas_pressed = tesla_preap_raw_pedal != 0U;
      if (!safety.gas_pressed) {
        tesla_preap_pedal_held = false;
      }
    }
    if (tesla_preap_no_pedal_acc && ((msg->addr == 0x108U) || (msg->addr == 0x155U) || (msg->addr == 0x368U))) {
      const uint32_t now = microsecond_timer_get();
      const float speed = (float)vehicle_speed.values[0] / VEHICLE_SPEED_FACTOR;
      if (!tesla_preap_override_fresh(now) || (tesla_preap_raw_pedal > 250U) || (speed >= 100.0F)) {
        tesla_preap_pedal_held = true;
        tesla_preap_throttle.ready = false;
        tesla_preap_throttle.unsettled_ts = now;
      }
      if (tesla_preap_stock_enabled && (tesla_preap_raw_pedal != 0U) &&
          (safety_get_ts_elapsed(now, tesla_preap_set_ts) >= 3000000U) &&
          ((speed > (tesla_preap_set_mps + (2.0F * 0.44704F))) || tesla_preap_throttle.ramp)) {
        tesla_preap_pedal_held = true;
      }
      safety.gas_pressed = tesla_preap_stock_override ||
        ((tesla_preap_raw_pedal != 0U) && (!tesla_preap_stock_enabled || tesla_preap_pedal_held));
    }
    if (msg->addr == 0x20AU) {
      const unsigned int brake = (msg->data[0] >> 2U) & 3U;
      tesla_preap_brake_valid = (brake == 1U) || (brake == 2U);
      tesla_preap_brake_msg = brake != 1U;
      safety.brake_pressed = tesla_preap_brake_msg || tesla_preap_brake_di;
      if (!tesla_preap_brake_valid) { tesla_preap_clear(); }
    }
    if (msg->addr == 0x118U) {
      tesla_preap_gear = (msg->data[1] >> 4U) & 7U;
      // DI_brakePedal: second brake source, as in both references. Either source holds brake_pressed.
      tesla_preap_brake_di = (msg->data[1] & 0x80U) != 0U;
      safety.brake_pressed = tesla_preap_brake_msg || tesla_preap_brake_di;
    }
    if (msg->addr == 0x318U) {
      tesla_preap_doors_open = (((msg->data[1] >> 4U) & 3U) != 0U) ||
        (((msg->data[1] >> 6U) & 3U) != 0U) || (((msg->data[2] >> 6U) & 3U) != 0U) ||
        (((msg->data[3] >> 5U) & 3U) != 0U) || (((msg->data[6] >> 2U) & 3U) != 0U) ||
        (((msg->data[5] >> 6U) & 3U) != 0U);
    }
    if ((tesla_preap_gear != 4) || tesla_preap_doors_open || safety.steering_disengage || safety.brake_pressed) {
      tesla_preap_stock_acc_armed = false;
      tesla_preap_stock_pull_seen = false;
      safety.controls_allowed = false;
      if (tesla_preap_pedal_configured) { pcm_cruise_check(false); }
      tesla_preap_pedal_long_armed = false;
      tesla_preap_pedal_pull_seen = false;
      tesla_preap_pedal_tx_seen = false;
      tesla_preap_pedal_tx_enabled = false;
      // Known Reverse/Neutral withdraw every axis but retain an established
      // physical arm. Permission still requires current Drive and source health.
      const bool gear_paused = (tesla_preap_gear == 2) || (tesla_preap_gear == 3);
      if (((tesla_preap_gear != 4) && !gear_paused) || tesla_preap_doors_open || safety.steering_disengage) {
        tesla_preap_clear();
      }
    }
    if (msg->addr != 0x45U) { tesla_preap_radar_rx(msg); }
    if (msg->addr == 0x45U) {
      bool echo = tesla_preap_echo_pending &&
        (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_echo_ts) <= 100000U);
      for (int i = 0; i < 8; i++) { echo = echo && (msg->data[i] == tesla_preap_echo[i]); }
      if (echo) {
        tesla_preap_echo_pending = false;
      } else if ((tesla_preap_crc(msg) != msg->data[7]) || ((msg->data[0] & 128U) != 0U)) {
        tesla_preap_clear();
      } else {
        static uint8_t tesla_preap_physical_counter = 0U;
        const uint8_t counter = msg->data[6] >> 4U;
        const bool established_counter = tesla_preap_physical_counter_seen;
        if (established_counter && (counter != ((tesla_preap_physical_counter + 1U) & 15U))) {
          tesla_preap_clear();
        } else {
          tesla_preap_physical_counter = counter;
          tesla_preap_physical_counter_seen = true;
          for (int i = 0; i < 8; i++) { tesla_preap_stw[i] = msg->data[i]; }
          tesla_preap_stw_seen = true;
          tesla_preap_stw_ts = microsecond_timer_get();
          const int lever = msg->data[0] & 0x3FU;
          if (established_counter && (lever == 2) && (tesla_preap_lever_previous == 0) && tesla_preap_sources_ready(!tesla_preap_axis) &&
              (tesla_preap_gear == 4) && !tesla_preap_doors_open && !safety.steering_disengage && (!safety.brake_pressed || tesla_preap_axis)) {
            if (tesla_preap_no_pedal_acc) {
              const uint32_t now = microsecond_timer_get();
              tesla_preap_stock_acc_armed = tesla_preap_stock_pull_seen && !safety.brake_pressed &&
                (safety_get_ts_elapsed(now, tesla_preap_stock_pull_ts) < 500000U);
              tesla_preap_stock_pull_seen = true;
              tesla_preap_stock_pull_ts = now;
            }
            if (tesla_preap_pedal_configured) {
              static uint32_t tesla_preap_pedal_pull_ts = 0U;
              const uint32_t now = microsecond_timer_get();
              tesla_preap_pedal_long_armed = tesla_preap_pedal_pull_seen && !safety.brake_pressed &&
                tesla_preap_pedal_feedback_ready(now) &&
                (safety_get_ts_elapsed(now, tesla_preap_pedal_pull_ts) < 500000U);
              tesla_preap_pedal_pull_seen = true;
              tesla_preap_pedal_pull_ts = now;
            }
            if (tesla_preap_belt_latched) {
              if (tesla_preap_pedal_configured) {
                // A heartbeat drop can clear controls while leaving the previous cruise edge latched.
                if (!safety.brake_pressed && !safety.relay_malfunction && tesla_preap_pedal_feedback_ready(microsecond_timer_get())) {
                  if (!safety.controls_allowed) {
                    safety.cruise_engaged_prev = false;
                  }
                  pcm_cruise_check(true);
                }
              } else if (!safety.brake_pressed && !safety.relay_malfunction) {
                // Each validated physical MAIN edge is a separate cruise request.
                enter_controls();
              } else {
              }
            }
            tesla_preap_engage_ts = microsecond_timer_get();
            tesla_preap_engage_seen = !tesla_preap_axis;
            tesla_preap_pending_physical = tesla_preap_axis;
          } else if (lever == 1) {
            pcm_cruise_check(false);
            tesla_preap_clear();
            tesla_preap_pending_physical = false;
          } else {
          }
          tesla_preap_lever_previous = lever;
          tesla_preap_radar_rx(msg);
        }
      }
    }
  }
}

static bool tesla_preap_tx_hook(const CANPacket_t *msg) {
  const AngleSteeringLimits limits = {.max_angle = 3600, .angle_deg_to_can = 10, .frequency = 50U};
  const AngleSteeringParams vm = {.slip_factor = -0.0005666F, .steer_ratio = 15.0F, .wheelbase = 2.96F};
  bool accepted = false;
  // Locked while controls are allowed or an engage latch is armed: no radar config change and no radar UDS then.
  // Lateral permission requires the engage latch (tesla_preap_permission), so it is covered here too.
  const bool radar_locked = safety.controls_allowed || tesla_preap_engage_seen || tesla_preap_pending_physical ||
    tesla_preap_pedal_long_armed;
  if (msg->addr == 0x560U) {
    // Host radar config: consumed here, never sent.
    tesla_preap_radar_config(msg, radar_locked);
  } else if (msg->addr == 0x551U) {
    const bool allowed = tesla_preap_admitted && tesla_preap_pedal_long_armed && tesla_preap_sources_ready(true) &&
      (tesla_preap_gear == 4) && !tesla_preap_doors_open && !safety.brake_pressed && !safety.steering_disengage &&
      !tesla_preap_eps_fault && get_longitudinal_allowed();
    accepted = tesla_preap_pedal_tx(msg->data, msg->bus, microsecond_timer_get(),
      (float)vehicle_speed.values[0] / VEHICLE_SPEED_FACTOR, allowed);
  } else if (msg->bus == 1U) {
    accepted = (msg->addr == 0x641U) ? tesla_preap_radar_uds_tx(msg, radar_locked) : tesla_preap_radar_tx(msg);
  } else if (msg->addr == 0x214U) {
    const unsigned int sum = 0x14U + 2U + msg->data[0] + msg->data[1];
    accepted = tesla_preap_admitted && ((msg->data[0] & 7U) <= 1U) &&
      ((msg->data[0] & 248U) == 0U) && ((msg->data[1] & 240U) == 0U) &&
      ((sum & 255U) == msg->data[2]);
  } else if (msg->addr == 0x45U) {
    const int lever = msg->data[0] & 63U;
    const bool engage = (lever == 16) && tesla_preap_engage_seen &&
      (!tesla_preap_no_pedal_acc || (!tesla_preap_stock_cruise && !safety.gas_pressed && tesla_preap_stock_acc_armed &&
        (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_stock_pull_ts) <= 500000U)));
    const bool speed_button = (lever == 4) || (lever == 8) || (lever == 16) || (lever == 32);
    const float vehicle_speed_mps = (float)vehicle_speed.values[0] / VEHICLE_SPEED_FACTOR;
    const float min_speed_change_mps = 17.1F * 0.44704F;
    const bool speed_change = tesla_preap_no_pedal_acc && tesla_preap_stock_acc_current() && speed_button &&
      tesla_preap_stock_enabled && tesla_preap_override_fresh(microsecond_timer_get()) &&
      ((tesla_preap_raw_pedal == 0U) || (tesla_preap_throttle.ready &&
        (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_throttle.correction_ts) <= 30000U))) &&
      !safety.gas_pressed && safety.controls_allowed && longitudinal_controls_allowed() &&
      (vehicle_speed_mps >= min_speed_change_mps) && (vehicle_speed_mps < 100.0F);
    const uint32_t now = microsecond_timer_get();
    const bool speed_spacing = !tesla_preap_no_pedal_acc || !speed_button || !tesla_preap_speed_tx_seen ||
      (safety_get_ts_elapsed(now, tesla_preap_speed_tx_ts) >= 300000U);
    accepted = tesla_preap_admitted && speed_spacing && tesla_preap_stw_seen && tesla_preap_sources_ready(true) &&
      (safety_get_ts_elapsed(microsecond_timer_get(), tesla_preap_stw_ts) <= 300000U) &&
      ((lever == 1) || ((engage || speed_change) && !safety.brake_pressed &&
       (tesla_preap_gear == 4) && !tesla_preap_doors_open && !safety.steering_disengage && !tesla_preap_eps_temporary)) &&
      ((msg->data[0] & 192U) == 64U) && (tesla_preap_crc(msg) == msg->data[7]) &&
      ((msg->data[6] >> 4U) == (((tesla_preap_stw[6] >> 4U) + 1U) & 15U));
    for (int i = 1; i < 6; i++) { accepted = accepted && (msg->data[i] == tesla_preap_stw[i]); }
    accepted = accepted && ((msg->data[6] & 15U) == (tesla_preap_stw[6] & 15U));
    if (accepted && !safety.relay_malfunction) {
      if (tesla_preap_no_pedal_acc && speed_button) {
        tesla_preap_speed_tx_ts = now;
        tesla_preap_speed_tx_seen = true;
      }
      for (int i = 0; i < 8; i++) { tesla_preap_echo[i] = msg->data[i]; }
      tesla_preap_echo_pending = true;
      tesla_preap_echo_ts = microsecond_timer_get();
    }
  } else {
    const unsigned int angle_raw = ((msg->data[0] & 0x7FU) << 8U) | msg->data[1];
    const int angle = (int)angle_raw - 16384;
    const int type = msg->data[2] >> 6U;
    unsigned int checksum = 0x88U + 4U;
    for (int i = 0; i < 3; i++) { checksum += msg->data[i]; }
    bool violation = !tesla_preap_admitted || ((type != 0) && (type != 1)) ||
      ((checksum & 0xFFU) != msg->data[3]);
    violation |= (type == 1) && (!tesla_preap_sources_ready(!tesla_preap_axis) || (tesla_preap_gear != 4) ||
      tesla_preap_doors_open || safety.steering_disengage || (safety.brake_pressed && !tesla_preap_axis));
    // BogPilot's per-frame rate table and absolute cap, applied on top of the vehicle-model limits: the
    // table is the tighter one at low speed, the model at speed.
    static const struct lookup_t rate_up = {{2.0F, 7.0F, 17.0F}, {8.0F, 4.0F, 2.5F}};
    static const struct lookup_t rate_down = {{2.0F, 7.0F, 17.0F}, {9.0F, 5.0F, 4.5F}};
    const float table_speed = ((float)vehicle_speed.min / VEHICLE_SPEED_FACTOR) - 1.0F;
    const float delta_up_can = (safety_interpolate(rate_up, table_speed) * 10.0F) + 1.0F;
    const float delta_down_can = (safety_interpolate(rate_down, table_speed) * 10.0F) + 1.0F;
    const int delta_up = (int)delta_up_can;
    const int delta_down = (int)delta_down_can;
    const int highest = safety.desired_angle_last + ((safety.desired_angle_last > 0) ? delta_up : delta_down);
    const int lowest = safety.desired_angle_last - ((safety.desired_angle_last >= 0) ? delta_down : delta_up);
    bool table_violation = (angle > limits.max_angle) || (angle < -limits.max_angle);
    if ((type == 1) && lateral_controls_allowed()) { table_violation |= (angle > highest) || (angle < lowest); }
    violation |= steer_angle_cmd_checks_vm(angle, type == 1, limits, vm);
    if (table_violation) {
      violation = true;
      safety.desired_angle_last = SAFETY_CLAMP(safety.angle_meas.values[0], -limits.max_angle, limits.max_angle);
    }
    accepted = !violation;
  }
  return accepted;
}

static bool tesla_preap_fwd_hook(int bus, int addr) {
  (void)bus;
  (void)addr;
  return true;
}

static bool tesla_preap_no_pedal_param(uint16_t param) {
  return (param == 8U) || (param == 10U) || (param == 14U);
}

static safety_config tesla_preap_init(uint16_t param) {
  // Words: bit 1 pedal, bit 2 radar, bit 4 radar position 1, bit 8 no-pedal ACC, bit 16 host radar config (position
  // from 0x560, not bit 4). Host radar config is not combined with no-pedal ACC.
  const bool pedal_word = (param == 1U) || (param == 3U) || (param == 7U) || (param == 19U);
  const bool pedal = pedal_word && tesla_preap_pedal_profile_init(param);
  if (!pedal_word) { tesla_preap_pedal_startup.staged_ready = false; }
  tesla_preap_no_pedal_acc = tesla_preap_no_pedal_param(param);
  tesla_preap_stock_cruise = false;
  tesla_preap_stock_enabled = false;
  tesla_preap_stock_override = false;
  tesla_preap_pedal_held = true;
  tesla_preap_raw_pedal = 0U;
  tesla_preap_throttle = (TeslaPreapCruiseThrottle){0};
  tesla_preap_set_ts = 0U;
  tesla_preap_set_mps = 0.0F;
  tesla_preap_pedal_ts = 0U;
  tesla_preap_esp_ts = 0U;
  tesla_preap_stock_cruise_ts = 0U;
  tesla_preap_speed_tx_seen = false;
  tesla_preap_speed_tx_ts = 0U;
  tesla_preap_admitted = (((param == 0U) || (param == 2U) || (param == 6U) || (param == 18U)) || pedal || tesla_preap_no_pedal_acc) &&
    ((safety.alternative_experience == 0) || (safety.alternative_experience == 32));
  tesla_preap_axis = safety.alternative_experience == 32;
  tesla_preap_reset();
  tesla_preap_radar_enabled = tesla_preap_admitted && ((param & 2U) != 0U);
  tesla_preap_radar_configure(tesla_preap_radar_enabled && ((param & 16U) != 0U), (param & 4U) != 0U);
  tesla_preap_doors_open = true;
  tesla_preap_brake_valid = false;
  tesla_preap_brake_msg = true;
  tesla_preap_brake_di = true;
  tesla_preap_eps_fault = true;
  tesla_preap_gear = 0;
  tesla_preap_lever_previous = 2;
  tesla_preap_engage_ts = 0U;
  tesla_preap_engage_seen = false;
  static const CanMsg tx[] = {
    {0x488, 0, 4, .check_relay = false, .disable_static_blocking = true},
    {0x214, 0, 3, .check_relay = false, .disable_static_blocking = true},
    {0x45, 0, 8, .check_relay = false, .disable_static_blocking = true},
    {0x551, 0, 6, .check_relay = false, .disable_static_blocking = true},
    {0x551, 2, 6, .check_relay = false, .disable_static_blocking = true},
  };
  if (tesla_preap_admitted && tesla_preap_axis) {
    static const AolSafetyPolicy policy = {
      .reset = tesla_preap_reset, .host_request = tesla_preap_host_request,
      .request_mask = tesla_preap_request_mask, .permission_mask = tesla_preap_permission,
      .rx_invalid = tesla_preap_clear,
    };
    aol_policy = &policy;
  }
  static const CanMsg radar_tx[] = {
    {0x488, 0, 4, .check_relay = false, .disable_static_blocking = true},
    {0x214, 0, 3, .check_relay = false, .disable_static_blocking = true},
    {0x45, 0, 8, .check_relay = false, .disable_static_blocking = true},
    {0x551, 0, 6, .check_relay = false, .disable_static_blocking = true},
    {0x551, 2, 6, .check_relay = false, .disable_static_blocking = true},
    {0x219, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x109, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x149, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x159, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x209, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x2d9, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x2b9, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x2a9, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x199, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x129, 1, 6, .check_relay = false, .disable_static_blocking = true},
    {0x1a9, 1, 5, .check_relay = false, .disable_static_blocking = true},
    {0x119, 1, 6, .check_relay = false, .disable_static_blocking = true},
    {0x169, 1, 8, .check_relay = false, .disable_static_blocking = true},
  };
  static const CanMsg host_radar_tx[] = {
    {0x488, 0, 4, .check_relay = false, .disable_static_blocking = true},
    {0x214, 0, 3, .check_relay = false, .disable_static_blocking = true},
    {0x45, 0, 8, .check_relay = false, .disable_static_blocking = true},
    {0x551, 0, 6, .check_relay = false, .disable_static_blocking = true},
    {0x551, 2, 6, .check_relay = false, .disable_static_blocking = true},
    {0x219, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x109, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x149, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x159, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x209, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x2d9, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x2b9, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x2a9, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x199, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x129, 1, 6, .check_relay = false, .disable_static_blocking = true},
    {0x1a9, 1, 5, .check_relay = false, .disable_static_blocking = true},
    {0x119, 1, 6, .check_relay = false, .disable_static_blocking = true},
    {0x169, 1, 8, .check_relay = false, .disable_static_blocking = true},
    {0x560, 0, 8, .check_relay = false, .disable_static_blocking = true},  // host radar config: consumed, never sent
    {0x641, 1, 8, .check_relay = false, .disable_static_blocking = true},  // radar UDS: read-only F190 allow-list
  };
  static RxCheck rx[] = {
    {.msg = {{0x370, 0, 8, 25U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x108, 0, 8, 100U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x118, 0, 6, 100U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x20a, 0, 8, 50U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x368, 0, 8, 10U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x318, 0, 8, 10U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x45, 0, 8, 10U, .ignore_quality_flag = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x155, 0, 8, 50U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x552, 0, 6, 50U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
  };
  safety_config config = BUILD_SAFETY_CFG(rx, tx);
  if (pedal) {
    rx[config.rx_checks_len - 1].msg[0].bus = tesla_preap_pedal_bus;
    safety.rx_status[config.rx_checks_len - 1] = (RxStatus){0};
  } else {
    config.rx_checks_len--;
  }
  if (tesla_preap_radar_host_config) {
    SET_TX_MSGS(host_radar_tx, config);
  } else if (tesla_preap_radar_enabled) {
    SET_TX_MSGS(radar_tx, config);
  } else {
  }
  if (!tesla_preap_admitted) { config.tx_msgs_len = 0; }
  return config;
}

const safety_hooks tesla_preap_hooks = {
  .init = tesla_preap_init, .rx = tesla_preap_rx_hook, .optional_rx = tesla_preap_optional_rx, .tx = tesla_preap_tx_hook, .fwd = tesla_preap_fwd_hook,
  .get_checksum = tesla_preap_checksum, .compute_checksum = tesla_preap_compute_checksum,
};
