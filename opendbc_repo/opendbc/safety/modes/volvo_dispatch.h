#pragma once

#include "opendbc/safety/modes/volvo_c1.h"
#include "opendbc/safety/modes/volvo_cma.h"
#include "opendbc/safety/modes/volvo_eucd.h"

// safetyParam: 0 = CMA/SPA (XC40 Recharge, S60 Recharge, Polestar 2), 2 = C1 (V40), 8 = EUCD (V60).
// C1 adds its own bits on top of 2 (volvo_c1.h): 18 = LONG, 50 = LONG|BRAKE_TEST, 114 = +TAKEOVER, 178 = +PULLAWAY.
// safety.h admits exactly 0, 2, 8, 18, 50, 114, 178 for SAFETY_VOLVO; anything else is noOutput.
#define VOLVO_FLAG_C1 2U
#define VOLVO_FLAG_EUCD 8U
// The C1 params below are the literal 18/50/114/178 safety.h admits; a flag change here must change safety.h too.
_Static_assert(((VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG) == 18U) &&
               ((VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG | VOLVO_C1_PARAM_BRAKE_TEST) == 50U) &&
               ((VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG | VOLVO_C1_PARAM_BRAKE_TEST | VOLVO_C1_PARAM_TAKEOVER) == 114U) &&
               ((VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG | VOLVO_C1_PARAM_BRAKE_TEST | VOLVO_C1_PARAM_PULLAWAY) == 178U),
               "C1 params out of step with safety.h's SAFETY_VOLVO allowlist");

static bool volvo_dispatch_c1;
static bool volvo_dispatch_eucd;

static safety_config volvo_dispatch_init(uint16_t param) {
  volvo_dispatch_c1 = (param == VOLVO_FLAG_C1) || (param == (VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG)) ||
                      (param == (VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG | VOLVO_C1_PARAM_BRAKE_TEST)) ||
                      (param == (VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG | VOLVO_C1_PARAM_BRAKE_TEST | VOLVO_C1_PARAM_TAKEOVER)) ||
                      (param == (VOLVO_FLAG_C1 | VOLVO_C1_PARAM_LONG | VOLVO_C1_PARAM_BRAKE_TEST | VOLVO_C1_PARAM_PULLAWAY));
  volvo_dispatch_eucd = param == VOLVO_FLAG_EUCD;
  safety_config ret;
  if (volvo_dispatch_eucd) {
    ret = volvo_eucd_init(param);
  } else if (volvo_dispatch_c1) {
    ret = volvo_c1_init(param);
  } else {
    ret = volvo_cma_init(param);
  }
  return ret;
}

static void volvo_dispatch_rx(const CANPacket_t *msg) {
  if (volvo_dispatch_eucd) {
    volvo_eucd_rx_hook(msg);
  } else if (volvo_dispatch_c1) {
    volvo_c1_rx_hook(msg);
  } else {
    volvo_cma_rx_hook(msg);
  }
}

static bool volvo_dispatch_tx(const CANPacket_t *msg) {
  bool tx;
  if (volvo_dispatch_eucd) {
    tx = volvo_eucd_tx_hook(msg);
  } else if (volvo_dispatch_c1) {
    tx = volvo_c1_tx_hook(msg);
  } else {
    tx = volvo_cma_tx_hook(msg);
  }
  return tx;
}

static void volvo_dispatch_optional_rx(const CANPacket_t *msg) {
  if (volvo_dispatch_eucd) {
    volvo_eucd_optional_rx(msg);
  } else {
    if (volvo_dispatch_c1) {
      volvo_c1_optional_rx(msg);
    }
  }
}

// CMA/SPA hands replaced frames back to stock; C1 and EUCD have their own relay rules.
static bool volvo_dispatch_fwd(int bus_num, int addr) {
  bool fwd;
  if (volvo_dispatch_eucd) {
    fwd = volvo_eucd_fwd_hook(bus_num, addr);
  } else if (volvo_dispatch_c1) {
    fwd = volvo_c1_fwd_hook(bus_num, addr);
  } else {
    fwd = volvo_cma_fwd_hook(bus_num, addr);
  }
  return fwd;
}

// Every Volvo RX check sets ignore_counter, so safety.h never calls this (7.1.2 dropped CMA's LCA2 counter).
static uint8_t volvo_dispatch_get_counter(const CANPacket_t *msg) {
  SAFETY_UNUSED(msg);
  return 0U;
}

// C1 and EUCD declare no checksum or quality checks; all of their RX checks ignore them.
static uint32_t volvo_dispatch_get_checksum(const CANPacket_t *msg) {
  return (volvo_dispatch_c1 || volvo_dispatch_eucd) ? 0U : volvo_cma_get_checksum(msg);
}

static uint32_t volvo_dispatch_compute_checksum(const CANPacket_t *msg) {
  return (volvo_dispatch_c1 || volvo_dispatch_eucd) ? 0U : volvo_cma_compute_checksum(msg);
}

static bool volvo_dispatch_quality(const CANPacket_t *msg) {
  return volvo_dispatch_c1 || volvo_dispatch_eucd || volvo_cma_quality(msg);
}

const safety_hooks volvo_dispatch_hooks = {
  .init = volvo_dispatch_init,
  .rx = volvo_dispatch_rx,
  .tx = volvo_dispatch_tx,
  .optional_rx = volvo_dispatch_optional_rx,
  .fwd = volvo_dispatch_fwd,
  .get_counter = volvo_dispatch_get_counter,
  .get_checksum = volvo_dispatch_get_checksum,
  .compute_checksum = volvo_dispatch_compute_checksum,
  .get_quality_flag_valid = volvo_dispatch_quality,
};
