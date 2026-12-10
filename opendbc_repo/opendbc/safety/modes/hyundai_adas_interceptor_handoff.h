#ifndef HYUNDAI_ADAS_INTERCEPTOR_HANDOFF_H
#define HYUNDAI_ADAS_INTERCEPTOR_HANDOFF_H

// notes: SunnyPilot interceptor wire fields, Haibin Wen and contributors, opendbc bebdf118.
typedef struct {
  bool requested;
  bool seen;
  bool confirmed;
  uint8_t features;
  uint8_t counter;
  uint32_t requested_at;
  uint32_t heartbeat_at;
} HyundaiInterceptorHandoff;

static void hyundai_interceptor_begin(HyundaiInterceptorHandoff *handoff, bool alpha_long, uint32_t now) {
  *handoff = (HyundaiInterceptorHandoff){
    .requested = true,
    .features = alpha_long ? 0x4FU : 0x03U,
    .requested_at = now,
  };
}

static void hyundai_interceptor_rx(HyundaiInterceptorHandoff *handoff, const CANPacket_t *msg, uint32_t now,
                                  uint32_t max_age_us) {
  if (handoff->requested && msg_matches(msg, 0x1258U, 0U)) {
    const uint8_t delta = (uint8_t)(msg->data[2] - handoff->counter);
    const uint32_t age = safety_get_ts_elapsed(now, handoff->seen ? handoff->heartbeat_at : handoff->requested_at);
    const bool valid = (GET_LEN(msg) == 64U) &&
                       (GET_BYTES_LE(msg, 0, 2) == hyundai_common_canfd_compute_checksum(msg)) &&
                       (msg->data[3] == 0U) && (msg->data[4] == 5U) && (msg->data[5] == 0U) && (msg->data[6] == 1U) &&
                       ((msg->data[60] & 0x7FU) == handoff->features);
    if (!valid || (age == 0U) || (age > max_age_us) || (handoff->seen && ((delta == 0U) || (delta >= 128U)))) {
      *handoff = (HyundaiInterceptorHandoff){0};
    } else {
      handoff->confirmed = handoff->seen;
      handoff->seen = true;
      handoff->counter = msg->data[2];
      handoff->heartbeat_at = now;
    }
  }
}

static bool hyundai_interceptor_permitted(HyundaiInterceptorHandoff *handoff, uint32_t now, uint32_t max_age_us,
                                         bool ordinary_authority, bool factory_state_current, bool factory_emergency) {
  if (handoff->requested &&
      (safety_get_ts_elapsed(now, handoff->seen ? handoff->heartbeat_at : handoff->requested_at) > max_age_us)) {
    *handoff = (HyundaiInterceptorHandoff){0};
  }
  return handoff->confirmed && ordinary_authority && factory_state_current && !factory_emergency;
}
#endif
