#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// TODO: time should just be passed into the hooks we expose
uint32_t timer_cnt = 0;
uint32_t microsecond_timer_get(void);
uint32_t microsecond_timer_get(void) {
  return timer_cnt;
}

#include "opendbc/safety/can.h"
#include "opendbc/safety/safety.h"
#include "opendbc/safety/modes/tesla_preap_pedal_transport.h"
#include "opendbc/safety/ignition.h"

// Capture checked internally scheduled CAN frames for native safety tests.
#define RECORDED_CAN_CAPACITY 32
static CANPacket_t recorded_can[RECORDED_CAN_CAPACITY];
static unsigned int recorded_can_count = 0U;

void reset_recorded_can(void) {
  recorded_can_count = 0U;
}

unsigned int get_recorded_can_count(void) {
  return recorded_can_count;
}

bool get_recorded_can(unsigned int index, CANPacket_t *out) {
  if (index >= recorded_can_count || out == NULL) {
    return false;
  }
  *out = recorded_can[index];
  return true;
}

void can_set_checksum(CANPacket_t *packet) {
  // This test harness inspects the CAN payload and exercises the TX hook;
  // Panda packet framing checksums are added by the device transport.
  packet->checksum = 0U;
}

void can_send(CANPacket_t *to_push, uint8_t bus_number, bool skip_tx_hook) {
  CANPacket_t packet = *to_push;
  packet.bus = bus_number;
  if ((skip_tx_hook || safety_tx_hook(&packet)) && recorded_can_count < RECORDED_CAN_CAPACITY) {
    recorded_can[recorded_can_count++] = packet;
  }
}

bool safety_config_valid() {
  if (current_safety_config.rx_checks_len <= 0) {
    printf("missing RX checks\n");
    return false;
  }

  for (int i = 0; i < current_safety_config.rx_checks_len; i++) {
    const RxStatus status = safety.rx_status[i];
    bool valid = status.msg_seen && !status.lagging && status.valid_checksum && (status.wrong_counters < MAX_WRONG_COUNTERS) && status.valid_quality_flag;
    if (!valid) {
      // printf("i %d seen %d lagging %d valid checksum %d wrong counters %d valid quality flag %d\n", i, status.msg_seen, status.lagging, status.valid_checksum, status.wrong_counters, status.valid_quality_flag);
      return false;
    }
  }
  return true;
}

// Exercise defensive AOL RX guards with configs that production safety init
// cannot construct. Restore the active mode's config before returning.
bool safety_test_rx_health_fixture(unsigned int variant, bool canfd) {
  const uint32_t now = microsecond_timer_get();
  RxCheck check = {
    .msg = {{.addr = 0x123, .bus = 0U, .len = 8,
             .frequency = (variant == 2U) ? 9U : 100U,
             .ignore_checksum = false, .ignore_counter = false,
             .max_counter = 0U, .ignore_quality_flag = false}, {0}, {0}},
  };
  const safety_config original = current_safety_config;
  const RxStatus saved_status = safety.rx_status[0];
  safety.rx_status[0] = (RxStatus){.msg_seen = true, .index = 0, .valid_checksum = true,
    .valid_quality_flag = true, .last_timestamp = (variant == 3U) ? now - 100001U : now};
  current_safety_config.rx_checks = (variant == 1U) ? NULL : &check;
  current_safety_config.rx_checks_len = (variant == 0U) ? 0 : 1;
  const bool healthy = canfd ? hyundai_canfd_ioniq6_rx_healthy() : aol_rx_healthy();
  current_safety_config = original;
  safety.rx_status[0] = saved_status;
  return healthy;
}

int get_rx_checks_len(void) {
  return current_safety_config.rx_checks_len;
}

// all RX checks valid, check stale last received age us ago
void set_rx_checks_received(int stale, uint32_t age) {
  for (int i = 0; i < current_safety_config.rx_checks_len; i++) {
    safety.rx_status[i].msg_seen = true;
    safety.rx_status[i].valid_checksum = true;
    safety.rx_status[i].valid_quality_flag = true;
    safety.rx_status[i].wrong_counters = 0;
    safety.rx_status[i].last_timestamp = (i == stale) ? (timer_cnt - age) : timer_cnt;
  }
}

void set_controls_allowed(bool c){
  safety.controls_allowed = c;
}

void set_heartbeat_engaged_mismatches(uint32_t count) {
  safety.heartbeat_engaged_mismatches = count;
}

uint32_t get_heartbeat_engaged_mismatches(void) {
  return safety.heartbeat_engaged_mismatches;
}

void set_aol_test_heartbeat(bool engaged) {
  safety.heartbeat_engaged = engaged;
}

void set_alternative_experience(int mode){
  safety.alternative_experience = mode;
}

void set_relay_malfunction(bool c){
  safety.relay_malfunction = c;
}

bool get_controls_allowed(void){
  return safety.controls_allowed;
}

bool get_ignition_can(void){
  return ignition_can;
}

bool get_relay_malfunction(void){
  return safety.relay_malfunction;
}

bool get_gas_pressed_prev(void){
  return safety.gas_pressed_prev;
}

void set_gas_pressed_prev(bool c){
  safety.gas_pressed_prev = c;
}

bool get_brake_pressed_prev(void){
  return safety.brake_pressed_prev;
}

bool get_regen_braking_prev(void){
  return safety.regen_braking_prev;
}

bool get_steering_disengage_prev(void){
  return safety.steering_disengage_prev;
}

bool get_cruise_engaged_prev(void){
  return safety.cruise_engaged_prev;
}

void set_cruise_engaged_prev(bool engaged){
  safety.cruise_engaged_prev = engaged;
}

bool get_vehicle_moving(void){
  return safety.vehicle_moving;
}

bool get_acc_main_on(void){
  return safety.acc_main_on;
}

float get_vehicle_speed_min(void){
  return vehicle_speed.min / VEHICLE_SPEED_FACTOR;
}

float get_vehicle_speed_max(void){
  return vehicle_speed.max / VEHICLE_SPEED_FACTOR;
}

int get_alternative_experience(void) {
  return (int)safety.alternative_experience;
}

int get_heartbeat_engaged(void) {
  return (int)safety.heartbeat_engaged;
}

int get_desired_torque_last(void) {
  return (int)safety.desired_torque_last;
}

int get_rt_torque_last(void) {
  return (int)safety.rt_torque_last;
}

int get_valid_steer_req_count(void) {
  return (int)safety.valid_steer_req_count;
}

int get_invalid_steer_req_count(void) {
  return (int)safety.invalid_steer_req_count;
}

int get_current_safety_mode(void){
  return safety.current_safety_mode;
}

int get_current_safety_param(void){
  return safety.current_safety_param;
}

void set_timer(uint32_t t){
  timer_cnt = t;
}

void set_torque_meas(int min, int max){
  safety.torque_meas.min = min;
  safety.torque_meas.max = max;
}

int get_torque_meas_min(void){
  return safety.torque_meas.min;
}

int get_torque_meas_max(void){
  return safety.torque_meas.max;
}

void set_torque_driver(int min, int max){
  safety.torque_driver.min = min;
  safety.torque_driver.max = max;
}

int get_torque_driver_min(void){
  return safety.torque_driver.min;
}

int get_torque_driver_max(void){
  return safety.torque_driver.max;
}

void set_rt_torque_last(int t){
  safety.rt_torque_last = t;
}

void set_desired_torque_last(int t){
  safety.desired_torque_last = t;
}

int get_desired_angle_last(void){
  return safety.desired_angle_last;
}

void set_desired_angle_last(int t){
  safety.desired_angle_last = t;
}

void set_angle_meas(int min, int max){
  safety.angle_meas.min = min;
  safety.angle_meas.max = max;
}

int get_angle_meas_min(void){
  return safety.angle_meas.min;
}

int get_angle_meas_max(void){
  return safety.angle_meas.max;
}

void set_desired_curvature_last(int t){
  curvature_state.desired_last = t;
}

int get_desired_curvature_last(void){
  return curvature_state.desired_last;
}

void set_curvature_meas(int min, int max){
  curvature_state.meas.min = min;
  curvature_state.meas.max = max;
}

int get_curvature_meas_min(void){
  return curvature_state.meas.min;
}

int get_curvature_meas_max(void){
  return curvature_state.meas.max;
}


// ***** car specific helpers *****

void set_honda_alt_brake_msg(bool c){
  safety_setup.honda_alt_brake_msg = c;
}

void set_honda_fwd_brake(bool c){
  safety.honda_fwd_brake = c;
}

bool get_honda_fwd_brake(void){
  return safety.honda_fwd_brake;
}

void init_tests(void){
  safety.safety_mode_cnt = 2U;  // avoid ignoring relay_malfunction logic
  safety.alternative_experience = 0;
  set_timer(0);
  safety.ts_steer_req_mismatch_last = 0;
  safety.valid_steer_req_count = 0;
  safety.invalid_steer_req_count = 0;

  // assumes autopark on safety mode init to avoid a fault. get rid of that for testing
  safety.tesla_autopark = false;

  ignition_can = false;
  ignition_can_cnt = 0U;
}

// Direct native callback contracts do not change registered public admission.
bool safety_test_selected_tx(const CANPacket_t *msg) {
  return (current_hooks != NULL) && (current_hooks->tx != NULL) && current_hooks->tx(msg);
}

bool safety_test_selected_fwd(int bus, int addr) {
  return (current_hooks != NULL) && (current_hooks->fwd != NULL) && current_hooks->fwd(bus, addr);
}

void safety_test_toyota_aol_observe(const CANPacket_t *msg) {
  toyota_aol_observe(msg);
}

bool safety_test_ford_aol_tx_bounds(int length, bool null_catalog) {
  if ((safety.current_safety_mode != SAFETY_FORD) || (current_safety_config.tx_msgs_len < 1) ||
      (current_safety_config.tx_msgs_len > 7)) {
    return false;
  }
  const uint16_t mode = safety.current_safety_mode;
  const uint16_t param = safety.current_safety_param;
  const int original_len = current_safety_config.tx_msgs_len;
  CanMsg original_tx[7];
  memcpy(original_tx, current_safety_config.tx_msgs, (size_t)original_len * sizeof(CanMsg));
  CanMsg source[8] = {
    {.addr = 0x3D3, .bus = 0U, .len = 8}, {.addr = 0x3D8, .bus = 0U, .len = 8}, {.addr = 0x18A, .bus = 0U, .len = 8}, {.addr = 0x83, .bus = 0U, .len = 8},
    {.addr = 0x3D3, .bus = 0U, .len = 8}, {.addr = 0x3D8, .bus = 0U, .len = 8}, {.addr = 0x18A, .bus = 0U, .len = 8}, {.addr = 0x83, .bus = 0U, .len = 8},
  };
  CanMsg workspace[7];
  safety_config fixture = {.tx_msgs = null_catalog ? NULL : source, .tx_msgs_len = length};
  ford_aol_bind_tx(&fixture, workspace);
  const bool valid_length = !null_catalog && (length > 0) && (length <= 7);
  bool contract = false;
  if (valid_length) {
    contract = (fixture.tx_msgs == workspace) && (fixture.tx_msgs_len == length) && ford_aol_enabled;
    for (int i = 0; i < length; i++) {
      contract &= (workspace[i].addr == source[i].addr) && (workspace[i].bus == source[i].bus) &&
                  (workspace[i].len == source[i].len) &&
                  (workspace[i].disable_static_blocking == (source[i].addr != 0x83));
    }
  } else {
    contract = (fixture.tx_msgs == NULL) && (fixture.tx_msgs_len == 0) && !ford_aol_enabled;
  }
  // The fixture starts from a fresh registered configuration and restores it.
  const int restored = set_safety_hooks(mode, param);
  contract &= (restored == 0) && (safety.current_safety_mode == mode) && (safety.current_safety_param == param) &&
              (current_safety_config.tx_msgs_len == original_len) &&
              (memcmp(original_tx, current_safety_config.tx_msgs, (size_t)original_len * sizeof(CanMsg)) == 0);
  return contract;
}

bool safety_test_gm_ascm_adas(const CANPacket_t *msg) {
  const unsigned int length = GET_LEN(msg);
  const bool fixed_shape = (msg->bus == 1U) &&
    (((msg->addr == 0xA1U) && (length == 7U)) || ((msg->addr == 0x306U) && (length == 8U)) ||
     ((msg->addr == 0x308U) && (length == 7U)) || ((msg->addr == 0x310U) && (length == 2U)));
  return fixed_shape && gm_ascm_adas_valid(msg);
}

bool safety_test_gm_bolt_invalid_profile(void) {
  const uint16_t mode = safety.current_safety_mode;
  const uint16_t param = safety.current_safety_param;
  const safety_config fixture = gm_bolt_cc_profile_init(0U);
  const bool denied = (fixture.tx_msgs_len == 1) && (fixture.tx_msgs[0].addr == 0) &&
                      (fixture.tx_msgs[0].bus == 0U) && (fixture.tx_msgs[0].len == 0);
  return (set_safety_hooks(mode, param) == 0) && denied;
}

bool safety_test_gm_bolt_unowned_tx(void) {
  const CANPacket_t msg = {.addr = 0x200U, .bus = 0U, .data_len_code = 6U};
  return gm_bolt_cc_profile_tx(&msg);
}


bool safety_test_hyundai_angle_invalid_capacity(unsigned int count) {
  if ((count != 0U) && (count != 65U)) {
    return false;
  }
  safety_config fixture = {.rx_checks_len = 1, .tx_msgs_len = (int)count};
  const bool bounded = hyundai_canfd_angle_aol_capacity(&fixture);
  return !bounded && (fixture.rx_checks_len == 0) && (fixture.tx_msgs_len == 0);
}

// Toyota's actual required-RxStatus guard, exercised without a periodic safety tick.
bool safety_test_toyota_rx_summary_invalid(void) {
  return safety.safety_rx_checks_invalid;
}

bool safety_test_toyota_invalid_counter_status(void) {
  if ((safety.current_safety_mode != SAFETY_TOYOTA) || (current_safety_config.rx_checks_len <= 0)) {
    return false;
  }
  safety.rx_status[0].wrong_counters = MAX_WRONG_COUNTERS;
  return !safety.safety_rx_checks_invalid;
}

// Test transport adapter only; enforces the actual board startup mode guard.
bool tesla_preap_test_config_word(uint16_t index, uint16_t value) {
  const bool non_car = (safety.current_safety_mode == SAFETY_SILENT) || (safety.current_safety_mode == SAFETY_NOOUTPUT) ||
    (safety.current_safety_mode == SAFETY_ELM327);
  return tesla_preap_pedal_config_word(index, value, non_car && !safety.controls_allowed && !safety.heartbeat_engaged);
}
unsigned int tesla_preap_test_config_read(uint8_t *out) {
  return tesla_preap_pedal_config_read(out);
}

// Tesla scroll speed sync state for native tests: one bit per flag in declaration
// order, whether a request was sent this session, and the request tokens in bits 16-23.
unsigned int safety_test_tesla_sync_state(void) {
  return (tesla_sync_enabled ? 1U : 0U) | (tesla_sync_seen ? 2U : 0U) | (tesla_sync_di_seen ? 4U : 0U) |
    (tesla_sync_di_valid ? 8U : 0U) | (tesla_sync_neutral ? 16U : 0U) | (tesla_sync_blocked ? 32U : 0U) |
    (tesla_sync_pending ? 64U : 0U) | (tesla_sync_drive ? 128U : 0U) | (tesla_sync_occupant ? 256U : 0U) |
    (tesla_sync_native_active ? 512U : 0U) | ((tesla_sync_steps != 0U) ? 1024U : 0U) | (tesla_sync_tokens << 16U);
}

bool safety_test_hyundai_stock_torque_aol_param(uint16_t param) {
  return hyundai_canfd_stock_torque_aol_param(param);
}

// A test-only mismatched catalog must leave the Niro mirror without any TX or RX authority.
bool safety_test_hyundai_niro_foreign_catalog(void) {
  bool denied = false;
#ifdef ALLOW_DEBUG
  set_safety_hooks(SAFETY_HYUNDAI_CANFD, 1U);
  niro_mirror.active = true;
  const safety_config config = hyundai_canfd_init_validated(1U);
  denied = !niro_mirror.active && (config.rx_checks_len == 0) && (config.tx_msgs_len == 0);
  set_safety_hooks(SAFETY_SILENT, 0U);
#endif
  return denied;
}

// A real foreign catalog must fail closed instead of acquiring the GV60 heartbeat.
bool safety_test_hyundai_gv60_catalog_rejection(bool alternate) {
  bool rejected = false;
#ifdef ALLOW_DEBUG
  uint16_t base = 0x15U;
  uint16_t gv60 = 0x9015U;
  if (alternate) {
    base = 0x95U;
    gv60 = 0x9095U;
  }
  const safety_config expected = hyundai_canfd_init(base);
  const safety_config replacement = hyundai_canfd_init(gv60);
  const safety_config foreign = hyundai_canfd_init(0x1U);
  if ((expected.tx_msgs_len > 0) && (replacement.tx_msgs_len > expected.tx_msgs_len) &&
      (foreign.tx_msgs_len > 0) && (foreign.tx_msgs != expected.tx_msgs)) {
    const safety_config result = hyundai_canfd_gv60_extend_tx(foreign, expected.tx_msgs, expected.tx_msgs_len,
                                                            replacement.tx_msgs, replacement.tx_msgs_len);
    rejected = (result.rx_checks_len == 0) && (result.tx_msgs_len == 0) && !hyundai_canfd_gv60_long;
  }
#else
  (void)alternate;
#endif
  return rejected;
}

// BluePilot lateral hooks (modes/ford.h): the startup state ford_init gave the library, and the pinion RX
// append's guard. A selected RX list with no room left denies TX instead of dropping a check.
bool get_ford_bp_lateral(void) { return ford_bp_lateral; }
bool get_ford_bp_pinion_curvature(void) { return ford_bp_pinion_curvature; }
int get_ford_rx_checks_len(void) { return current_safety_config.rx_checks_len; }

bool test_ford_bp_pinion_rx_overflow(void) {
  RxCheck workspace[11] = {0};
  safety_config config = current_safety_config;
  config.rx_checks = workspace;
  config.rx_checks_len = 11;
  ford_bp_append_pinion_rx(&config, workspace);
  return (config.tx_msgs == NULL) && (config.tx_msgs_len == 0) && (config.rx_checks_len == 11) && !ford_aol_enabled;
}

int safety_test_honda_aol_pair_index(unsigned int index, bool gear) {
  const uint8_t saved = honda_stock_aol_eps_index;
  honda_stock_aol_eps_index = (uint8_t)index;
  const RxCheck *check = gear ? honda_stock_aol_gear_check() : honda_stock_aol_eps_check();
  const int offset = (check == NULL) ? -1 : (int)(check - honda_rx_workspace);
  honda_stock_aol_eps_index = saved;
  return offset;
}

bool safety_test_honda_aol_source_age(unsigned int source, uint32_t age, bool seen) {
  const unsigned int index = honda_stock_aol_eps_index;
  if (index >= 7U) { return false; }
  const uint32_t now = microsecond_timer_get();
  const RxStatus saved_eps = safety.rx_status[index];
  const RxStatus saved_gear = safety.rx_status[index + 1U];
  const uint32_t saved_main = honda_stock_aol_main_ts;
  const uint32_t saved_sensor = honda_interceptor_sensor_us;
  const bool saved_seen = honda_interceptor_sensor_seen;
  const bool saved_valid = honda_interceptor_sensor_valid;
  safety.rx_status[index].msg_seen = true;
  safety.rx_status[index].last_timestamp = now;
  safety.rx_status[index + 1U].msg_seen = true;
  safety.rx_status[index + 1U].last_timestamp = now;
  honda_stock_aol_main_ts = now;
  honda_interceptor_sensor_seen = true;
  honda_interceptor_sensor_valid = true;
  honda_interceptor_sensor_us = now;
  if (source == 0U) {
    safety.rx_status[index].last_timestamp = now - age;
    safety.rx_status[index].msg_seen = seen;
  } else if (source == 1U) {
    safety.rx_status[index + 1U].last_timestamp = now - age;
    safety.rx_status[index + 1U].msg_seen = seen;
  } else if (source == 2U) {
    honda_stock_aol_main_ts = now - age;
  } else if (source == 3U) {
    honda_interceptor_sensor_us = now - age;
    honda_interceptor_sensor_seen = seen;
  }
  const bool current = honda_stock_aol_sources_current();
  safety.rx_status[index] = saved_eps;
  safety.rx_status[index + 1U] = saved_gear;
  honda_stock_aol_main_ts = saved_main;
  honda_interceptor_sensor_us = saved_sensor;
  honda_interceptor_sensor_seen = saved_seen;
  honda_interceptor_sensor_valid = saved_valid;
  return current;
}

bool safety_test_honda_aol_unconfigured_sources(void) {
  const uint8_t saved = honda_stock_aol_eps_index;
  honda_stock_aol_eps_index = 8U;
  const bool current = honda_stock_aol_sources_current();
  honda_stock_aol_eps_index = saved;
  return current;
}


bool safety_test_honda_rx_capacity(unsigned int count) {
  if ((safety.current_safety_mode != SAFETY_NOOUTPUT) || (count > 9U)) { return false; }
  RxCheck source[9] = {0};
  for (unsigned int i = 0U; i < 9U; i++) { source[i].msg[0].addr = 0x100U + i; }
  const unsigned int capacity = sizeof(honda_rx_workspace) / sizeof(honda_rx_workspace[0]);
  const unsigned int expected = (count <= capacity) ? count : 0U;
  const safety_config result = honda_copy_rx(source, count, (safety_config){0});
  bool copied = (result.rx_checks == honda_rx_workspace) && (result.rx_checks_len == (int)expected);
  for (unsigned int i = 0U; i < capacity; i++) {
    copied &= honda_rx_workspace[i].msg[0].addr == ((i < expected) ? source[i].msg[0].addr : 0U);
  }
  return copied;
}

int safety_test_honda_configuration_bounds(unsigned int count, unsigned int pt_bus) {
  if ((safety.current_safety_mode != SAFETY_NOOUTPUT) || safety.controls_allowed || (aol_policy != NULL) || (count > 9U)) { return -1; }
  RxCheck source[9] = {0};
  safety_config config = {.rx_checks = source, .rx_checks_len = (int)count};
  const int previous_experience = safety.alternative_experience;
  safety.alternative_experience = 32;
  config = honda_stock_aol_configure(0U, false, false, pt_bus, config);
  const int result = (honda_stock_aol_flag(HONDA_STOCK_ENABLED) ? 1 : 0) |
    ((aol_policy != NULL) ? 2 : 0) | (config.rx_checks_len << 2);
  safety.alternative_experience = previous_experience;
  set_safety_hooks(SAFETY_NOOUTPUT, 0U);
  return result;
}


#ifdef ALLOW_DEBUG
bool safety_test_subaru_long_limits_without_wheel_source(bool early) {
  if (safety.current_safety_mode != SAFETY_NOOUTPUT) { return false; }
  const bool previous = subaru_early_global_torque;
  subaru_early_global_torque = early;
  struct SubaruLongCommandLimits out = {0};
  const bool accepted = subaru_long_current_limits(&out);
  subaru_early_global_torque = previous;
  return accepted;
}

bool safety_test_subaru_speed_intersection(uint16_t upper, uint16_t throttle_min, uint16_t throttle_max) {
  const struct SubaruLongSpeedBand bands[] = {
    {1000U, {1000U, 2000U, 400U, 3000U}},
    {upper, {throttle_min, throttle_max, 500U, 3200U}},
  };
  struct SubaruLongCommandLimits out = {0};
  return subaru_long_speed_limits(bands, 2U, 500U, 1200U, true, 0U, SUBARU_ALPHA_SPEED_FRESHNESS_US, &out) &&
    out.throttle_min == 1200U && out.throttle_max == 1600U && out.brake_max == 400U && out.rpm_max == 3000U;
}
#endif


#ifdef ALLOW_DEBUG
bool safety_test_hyundai_main_tracks(void) {
  return hyundai_long_main_policy == HYUNDAI_MAIN_TRACK;
}

bool safety_test_gm_camera_brake_guard(bool admitted) {
  safety_config config = {.tx_msgs_len = 8};
  const bool previous = gm_volt_invalid;
  gm_volt_invalid = false;
  gm_configure_ascm_brake(&config, true, admitted);
  const bool rejected = gm_volt_invalid && (config.disable_forwarding == !admitted) &&
                        (config.tx_msgs_len == 8) && (config.tx_msgs == NULL);
  gm_volt_invalid = previous;
  return rejected;
}
#endif
