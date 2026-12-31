#pragma once
#include "board/safety_engine.h"

void board_can_send(CANPacket_t *to_push, uint8_t bus_number, bool skip_tx_hook);

static volatile bool redundancy_fault = false;

static bool consistent(bool agree) {
  if (!agree || !bindings_valid() || !dual_secondary.matches(safety.controls_allowed, safety.current_safety_mode, safety.current_safety_param, safety.relay_malfunction)) {
    redundancy_fault = true;
  }
  if (redundancy_fault) {
    safety.controls_allowed = false;
    safety.aol_host_axis_mask = 0U;
  }
  return !redundancy_fault;
}

static bool frames_match(const CANPacket_t *a, const CANPacket_t *b) {
  bool same = (a->addr == b->addr) && (a->bus == b->bus) && (a->fd == b->fd) &&
              (a->extended == b->extended) && (a->returned == b->returned) &&
              (a->rejected == b->rejected) && (a->data_len_code == b->data_len_code) &&
              (a->checksum == b->checksum);
  for (unsigned int i = 0U; same && (i < GET_LEN(a)); i++) {
    same = a->data[i] == b->data[i];
  }
  return same;
}

static bool paired_rx(const CANPacket_t *msg) {
  uint32_t now = board_microsecond_timer_get();
  SafetyEmissions a;
  SafetyEmissions b;
  bool secondary = dual_secondary.rx(msg, now, &b);
  bool primary = run_rx(msg, now, &a);
  bool same = (primary == secondary) && !a.overflow && !b.overflow && (a.count == b.count) && (a.count <= 2U);
  for (uint8_t i = 0U; same && (i < a.count); i++) {
    same = frames_match(&a.frames[i], &b.frames[i]);
  }
  bool agreed = consistent(same);
  if (agreed && primary) {
    for (uint8_t i = 0U; i < a.count; i++) {
      board_can_send(&a.frames[i], a.frames[i].bus, true);
    }
  }
  return agreed && primary;
}

static bool paired_tx(CANPacket_t *msg) {
  uint32_t now = board_microsecond_timer_get();
  CANPacket_t other = *msg;
  bool secondary = dual_secondary.tx(&other, now);
  bool primary = run_tx(msg, now);
  return consistent((primary == secondary) && frames_match(msg, &other)) && primary;
}

static int paired_forward(const CANPacket_t *msg, CANPacket_t *out, bool *replaced) {
  uint32_t now = board_microsecond_timer_get();
  CANPacket_t other = {0};
  bool changed = false;
  *out = (CANPacket_t){0};
  int secondary = dual_secondary.forward(msg, &other, &changed, now);
  int primary = run_forward(msg, out, replaced, now);
  bool same = (primary == secondary) && (changed == *replaced) && (!changed || frames_match(out, &other));
  return consistent(same) ? primary : -1;
}

static bool safety_state_matches(void);

static int paired_setup(uint16_t mode, uint16_t param) {
  uint32_t now = board_microsecond_timer_get();
  int secondary = dual_secondary.setup(mode, param, now);
  int primary = run_setup(mode, param, now);
  bool matched = consistent((primary == secondary) && safety_state_matches());
  return (matched || (mode == SAFETY_SILENT)) ? primary : -1;
}

static uint8_t paired_permissions(void) {
  uint32_t now = board_microsecond_timer_get();
  uint8_t secondary = dual_secondary.permissions(now);
  uint8_t primary = read_permissions(now);
  return consistent(primary == secondary) ? primary : 0U;
}

static uint8_t paired_requests(void) {
  uint32_t now = board_microsecond_timer_get();
  uint8_t secondary = dual_secondary.requests(now);
  uint8_t primary = read_requests(now);
  return consistent(primary == secondary) ? primary : 0U;
}

static void paired_request(uint8_t mask) {
  uint32_t now = board_microsecond_timer_get();
  dual_secondary.request(mask, now);
  run_request(mask, now);
  (void)consistent(true);
}

static void paired_heartbeat(bool engaged) {
  dual_secondary.heartbeat(engaged);
  set_engaged(engaged);
}

static bool safety_field_matches(unsigned int i) {
  const uint8_t *a = state_fields[i].address;
  const uint8_t *b = dual_secondary.fields[i].address;
  bool same = state_fields[i].size == dual_secondary.fields[i].size;
  for (unsigned int j = 0U; same && (j < state_fields[i].size); j++) {
    same = a[j] == b[j];
  }
  return same;
}

static bool safety_state_matches(void) {
  bool same = true;
  for (unsigned int i = 0U; same && (i < (sizeof(state_fields) / sizeof(state_fields[0]))); i++) {
    same = safety_field_matches(i);
  }
  return same;
}

static void paired_tick(void) {
  uint32_t now = board_microsecond_timer_get();
  dual_secondary.tick(now);
  run_tick(now);
  (void)consistent(safety_state_matches());
}
