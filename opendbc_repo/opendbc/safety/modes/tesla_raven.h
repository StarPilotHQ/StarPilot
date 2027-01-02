#pragma once
#include "opendbc/safety/modes/tesla_hw1.h"

// XNOR Raven dual Panda (xnor-tech/opendbc 6f035f1c). Each Panda sees only its local buses.
#define TESLA_RAVEN 8224U
#define TESLA_RAVEN_PT 8228U
#define TESLA_RAVEN_PT_LONG 8229U
static bool tesla_raven_pt = false;

static uint8_t tesla_raven_counter(const CANPacket_t *msg) {
  return (msg->addr == 0x27DU) ? (msg->data[1] & 0xFU) : tesla_hw1_counter(msg);
}

static uint32_t tesla_raven_checksum(const CANPacket_t *msg) {
  return msg->data[GET_LEN(msg) - 1U];
}

static uint32_t tesla_raven_compute_checksum(const CANPacket_t *msg) {
  const unsigned int addr = (msg->addr == 0x2BFU) ? 0x2B9U : msg->addr;
  unsigned int sum = (addr & 0xFFU) + (addr >> 8);
  for (unsigned int i = 0U; (i + 1U) < GET_LEN(msg); i++) {
    sum += msg->data[i];
  }
  return sum & 0xFFU;
}

static void tesla_raven_rx_hook(const CANPacket_t *msg) {
  if (!tesla_raven_pt && (((msg->bus == 0U) && (msg->addr == 0x370U)) ||
                          ((msg->bus == 2U) && (msg->addr == 0x488U)))) {
    tesla_hw1_rx_hook(msg);
  }
  if (tesla_raven_pt && (msg->bus == 2U) && (msg->addr == 0x2BFU)) {
    tesla_hw1_stock_aeb = (msg->data[2] & 3U) != 0U;
  }
  if (msg->bus == (tesla_raven_pt ? 0U : 1U)) {
    if (!tesla_raven_pt && (msg->addr == 0x155U)) {
      UPDATE_VEHICLE_SPEED(((msg->data[6] | (msg->data[5] << 8)) * 0.01F) * KPH_TO_MS);
    }
    if (tesla_raven_pt && (msg->addr == 0x106U)) {
      safety.gas_pressed = msg->data[6] != 0U;
    }
    if (msg->addr == (tesla_raven_pt ? 0x1F8U : 0x20AU)) {
      safety.brake_pressed = ((msg->data[0] >> 2) & 3U) != 1U;
    }
    if (msg->addr == (tesla_raven_pt ? 0x256U : 0x368U)) {
      const int state = msg->data[1] >> 4;
      const bool engaged = (state == 2) || (state == 3) || (state == 4) || (state == 6) || (state == 7);
      safety.vehicle_moving = state != 3;
      safety.acc_main_on = (state == 1) || engaged;
      pcm_cruise_check(engaged);
    }
  }
}

static bool tesla_raven_tx_hook(const CANPacket_t *msg) {
  const LongitudinalLimits limits = {.max_accel = 425, .min_accel = 288, .inactive_accel = 375};
  bool valid = false;
  if (!tesla_raven_pt && (msg->addr == 0x488U)) {
    valid = tesla_hw1_tx_hook(msg);
  } else if (!tesla_raven_pt && (msg->addr == 0x27DU) && (GET_LEN(msg) == 3U)) {
    valid = (msg->data[0] == 1U) && (msg->data[1] <= 15U) && (tesla_raven_checksum(msg) == tesla_raven_compute_checksum(msg));
  } else if (tesla_raven_pt && (msg->addr == 0x2BFU) && (GET_LEN(msg) == 8U)) {
    valid = (tesla_raven_checksum(msg) == tesla_raven_compute_checksum(msg)) && !tesla_legacy_long_violation(msg, limits);
  } else {
  }
  return valid;
}

static bool tesla_raven_fwd_hook(int bus_num, int addr) {
  const bool block = tesla_raven_pt ? ((addr == 0x2BF) && tesla_hw1_long && !tesla_hw1_stock_aeb) :
                     ((addr == 0x27D) || ((addr == 0x488) && !tesla_hw1_stock_lkas));
  return (bus_num == 2) && block;
}

static safety_config tesla_raven_init(uint16_t param) {
  tesla_raven_pt = param != TESLA_RAVEN;
  tesla_hw1_long = param == TESLA_RAVEN_PT_LONG;
  tesla_hw1_stock_aeb = false;
  tesla_hw1_stock_lkas = false;
  tesla_hw1_stock_lkas_prev = false;
  static const CanMsg STEER_TX[] = {
    {0x488, 0, 4, .check_relay = true, .disable_static_blocking = true},
    {0x27D, 0, 3, .check_relay = true, .disable_static_blocking = true},
  };
  static const CanMsg PT_TX[] = {
    {0x2BF, 0, 8, .check_relay = true, .disable_static_blocking = true},
  };
  static RxCheck steer_rx[] = {
    {.msg = {{0x370, 0, 8, 100U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x155, 1, 8, 50U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x20A, 1, 8, 50U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x368, 1, 8, 10U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
    {.msg = {{0x488, 2, 4, 50U, .ignore_quality_flag = true, .max_counter = 15U}, {0}, {0}}},
    {.msg = {{0x27D, 2, 3, 10U, .ignore_quality_flag = true, .max_counter = 15U}, {0}, {0}}},
  };
  safety_config cfg = BUILD_SAFETY_CFG(steer_rx, STEER_TX);
  if (tesla_raven_pt) {
    static RxCheck pt_rx[] = {
      {.msg = {{0x106, 0, 8, 100U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
      {.msg = {{0x1F8, 0, 8, 50U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
      {.msg = {{0x256, 0, 8, 10U, .ignore_quality_flag = true, .ignore_checksum = true, .ignore_counter = true}, {0}, {0}}},
      {.msg = {{0x2BF, 2, 8, 25U, .ignore_quality_flag = true, .max_counter = 7U}, {0}, {0}}},
    };
    cfg = BUILD_SAFETY_CFG(pt_rx, PT_TX);
  }
  return cfg;
}

const safety_hooks tesla_raven_hooks = {
  .init = tesla_raven_init, .rx = tesla_raven_rx_hook, .tx = tesla_raven_tx_hook, .fwd = tesla_raven_fwd_hook,
  .get_counter = tesla_raven_counter, .get_checksum = tesla_raven_checksum, .compute_checksum = tesla_raven_compute_checksum,
};
