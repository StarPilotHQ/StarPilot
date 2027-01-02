#pragma once
// Speed sync: experimental set-speed steps, as a right-wheel scroll frame (0x3C2) or a UI_cruiseControl step (0x213).
// No press/tilt/stalk authority.
// Disabled unless the separate debug-only flag AND longitudinal mode are set.
static bool tesla_sync_enabled = false;
static bool tesla_sync_seen = false;
static bool tesla_sync_di_seen = false;
static bool tesla_sync_di_valid = false;
static bool tesla_sync_neutral = false;
static bool tesla_sync_blocked = false;
static bool tesla_sync_pending = false;
static bool tesla_sync_drive = false;
static bool tesla_sync_occupant = false;
static bool tesla_sync_native_active = false;
static uint8_t tesla_sync_template[8];
static uint32_t tesla_sync_wheel_ts = 0U;
static uint32_t tesla_sync_di_ts = 0U;
static uint32_t tesla_sync_last_template = 0U;
// A request the Tesla never answered is released after this long, so the host
// can try again instead of waiting for the driver to change the speed.
#define TESLA_SYNC_PENDING_TIMEOUT_US 800000U
static unsigned int tesla_sync_steps = 0U;
// Rate limit instead of a per-session cap: a burst of up to 30 requests, then
// one more every second. Normal syncing never runs out; a runaway host is held to
// one request per second instead of being stopped for the rest of the drive.
#define TESLA_SYNC_TOKENS_MAX 30U
#define TESLA_SYNC_TOKEN_REFILL_US 1000000U
static unsigned int tesla_sync_tokens = TESLA_SYNC_TOKENS_MAX;
static uint32_t tesla_sync_refill_ts = 0U;
static int tesla_sync_speed = 0;
static unsigned int tesla_sync_units = 0U;
static unsigned int tesla_sync_sent_units = 0U;

// UI_cruiseControl (0x213): the step the car's own UI sends for each scroll. Bits 0-2 of byte 0: 0 idle, 1 +1, 2 up to
// the next multiple of 5, 3 -1, 4 down to a multiple of 5. Each step is one command frame, then idle. Never 5-7.
#define TESLA_SYNC_UI_FRESH_US 1200000U      // the UI sends it twice a second
#define TESLA_SYNC_SCROLL_QUIET_US 300000U   // the UI turns a scroll into a step up to 0.2 s later
#define TESLA_SYNC_CMD_SPACING_US 15000U
#define TESLA_SYNC_CMD_OPEN_MAX 12U          // steps sent since the set speed last changed
static bool tesla_sync_ui_seen = false;
static uint8_t tesla_sync_ui[3];
static uint32_t tesla_sync_ui_ts = 0U;
static uint32_t tesla_sync_scroll_ts = 0U;
static bool tesla_sync_scroll_seen = false;
static bool tesla_sync_cmd_asserted = false;  // our step is on the bus and nothing has returned it to idle yet
static uint32_t tesla_sync_cmd_ts = 0U;
static unsigned int tesla_sync_cmd_open = 0U;

static bool tesla_sync_wheel_neutral(const uint8_t *d) {
  return ((d[0] & 3U) == 1U) &&
    (((d[0] >> 3U) & 3U) == 1U) && (((d[0] >> 5U) & 3U) == 1U) &&
    ((d[1] & 3U) == 1U) && (((d[1] >> 2U) & 3U) == 1U) &&
    (((d[1] >> 4U) & 3U) == 1U) && (((d[1] >> 6U) & 3U) == 1U) &&
    ((d[2] & 63U) == 0U) && ((d[3] & 63U) == 0U) && ((d[4] & 15U) == 0U);
}

static void tesla_sync_configure(uint16_t param, bool longitudinal) {
  tesla_sync_enabled = false;
#ifdef ALLOW_DEBUG
  tesla_sync_enabled = longitudinal && GET_FLAG(param, 4096U);
#else
  (void)param;
  (void)longitudinal;
#endif
  tesla_sync_seen = false;
  tesla_sync_di_seen = false;
  tesla_sync_di_valid = false;
  tesla_sync_neutral = false;
  tesla_sync_blocked = false;
  tesla_sync_pending = false;
  tesla_sync_drive = false;
  tesla_sync_occupant = false;
  tesla_sync_native_active = false;
  tesla_sync_wheel_ts = 0U;
  tesla_sync_di_ts = 0U;
  tesla_sync_last_template = 0U;
  tesla_sync_steps = 0U;
  tesla_sync_tokens = TESLA_SYNC_TOKENS_MAX;
  tesla_sync_refill_ts = microsecond_timer_get();
  tesla_sync_ui_seen = false;
  tesla_sync_ui_ts = 0U;
  tesla_sync_scroll_seen = false;
  tesla_sync_scroll_ts = 0U;
  tesla_sync_cmd_asserted = false;
  tesla_sync_cmd_ts = 0U;
  tesla_sync_cmd_open = 0U;
}

static void tesla_sync_refill(uint32_t now) {
  uint32_t elapsed = safety_get_ts_elapsed(now, tesla_sync_refill_ts);
  while ((tesla_sync_tokens < TESLA_SYNC_TOKENS_MAX) && (elapsed >= TESLA_SYNC_TOKEN_REFILL_US)) {
    tesla_sync_tokens++;
    elapsed -= TESLA_SYNC_TOKEN_REFILL_US;
    tesla_sync_refill_ts += TESLA_SYNC_TOKEN_REFILL_US;
  }
  if (tesla_sync_tokens >= TESLA_SYNC_TOKENS_MAX) {
    tesla_sync_refill_ts = now;
  }
}

static void tesla_sync_optional_rx(const CANPacket_t *msg) {
  if (tesla_sync_enabled && msg_matches(msg, 0x3C2U, 1U)) {
    if (GET_LEN(msg) != 8U) {
      tesla_sync_seen = false;
    } else {
      unsigned int mux = msg->data[0] & 3U;
      if ((mux == 2U) || (mux == 3U)) {
        tesla_sync_seen = false;
        tesla_sync_neutral = false;
      } else if (mux == 1U) {
        tesla_sync_seen = true;
        tesla_sync_wheel_ts = microsecond_timer_get();
        tesla_sync_neutral = tesla_sync_wheel_neutral(msg->data);
        if ((msg->data[3] & 63U) != 0U) {
          tesla_sync_scroll_seen = true;
          tesla_sync_scroll_ts = tesla_sync_wheel_ts;
        }
        if (tesla_sync_neutral) {
          for (unsigned int i = 0U; i < 8U; i++) {
            tesla_sync_template[i] = msg->data[i];
          }
        }
        // Driver input during a request no longer latches the sync off. The
        // request stays open until the speed changes or it times out, and the
        // host recomputes from the observed speed.
      } else {
        // Index 0 carries no wheel input.
      }
    }
  }
  if (tesla_sync_enabled && msg_matches(msg, 0x213U, 1U)) {
    // Our own frames never come back here: the panda does not receive what it sends.
    uint8_t checksum = (uint8_t)(msg->data[0] + msg->data[1] + 0x15U);
    tesla_sync_ui_seen = (GET_LEN(msg) == 3U) && (msg->data[2] == checksum);
    if (tesla_sync_ui_seen) {
      for (unsigned int i = 0U; i < 3U; i++) {
        tesla_sync_ui[i] = msg->data[i];
      }
      tesla_sync_ui_ts = microsecond_timer_get();
      // The UI's own step stands in place of ours. Its idle frame does not end ours: the host's does.
      if ((msg->data[0] & 7U) != 0U) {
        tesla_sync_cmd_asserted = false;
      }
    }
  }
}

static void tesla_sync_rx(const CANPacket_t *msg) {
  if (tesla_sync_enabled) {
    if (msg_matches(msg, 0x118U, 0U, 8U)) {
      tesla_sync_drive = ((msg->data[2] >> 5U) & 7U) == 4U;
    }
    if (msg_matches(msg, 0x311U, 0U, 7U)) {
      // Occupant status is already part of the validated required RX set.
      // Exact bit positions are shared with tesla_screen_rx.
      tesla_sync_occupant = GET_BIT(msg, 13U) && !GET_BIT(msg, 28U);
    }
    if (msg_matches(msg, 0x286U, 0U, 8U)) {
      static unsigned int tesla_sync_counter = 0U;
      unsigned int counter = msg->data[1] & 15U;
      bool advancing = !tesla_sync_di_seen || (((counter - tesla_sync_counter) & 15U) == 1U);
      tesla_sync_counter = counter;
      tesla_sync_di_seen = true;
      tesla_sync_di_valid = advancing;
      if (advancing) {
        unsigned int state = (msg->data[1] >> 4U) & 7U;
        int speed = ((msg->data[2] << 1U) | (msg->data[1] >> 7U)); // half display units
        unsigned int units = msg->data[3] & 1U;
        tesla_sync_di_ts = microsecond_timer_get();
        tesla_sync_native_active = (state == 2U) || (state == 4U);
        if ((state == 0U) || (state == 1U)) {
          tesla_sync_pending = false;
          tesla_sync_blocked = false;
          tesla_sync_steps = 0U;
        }
        if (speed != tesla_sync_speed) {
          tesla_sync_cmd_open = 0U;
        }
        if (tesla_sync_pending && (units != tesla_sync_sent_units)) {
          tesla_sync_blocked = true;
        }
        if (tesla_sync_pending && (speed != tesla_sync_speed)) {
          // Feedback releases one request; it does not establish its origin.
          // The host must recompute direction from this newly observed speed.
          tesla_sync_pending = false;
        }
        tesla_sync_speed = speed;
        tesla_sync_units = units;
      }
    }
  }
}

static uint32_t tesla_sync_sent_ts = 0U;

// What every step needs, as a wheel frame or a command.
static bool tesla_sync_step_allowed(uint32_t now, bool stock_aeb, bool autopark, bool stock_lkas) {
  if (tesla_sync_pending && (safety_get_ts_elapsed(now, tesla_sync_sent_ts) > TESLA_SYNC_PENDING_TIMEOUT_US)) {
    tesla_sync_pending = false;
  }
  if (tesla_sync_cmd_asserted && (safety_get_ts_elapsed(now, tesla_sync_cmd_ts) > TESLA_SYNC_PENDING_TIMEOUT_US)) {
    tesla_sync_cmd_asserted = false;
  }
  tesla_sync_refill(now);
  return tesla_sync_enabled &&
    safety.controls_allowed && safety.heartbeat_engaged && aol_rx_healthy() && !safety.relay_malfunction &&
    safety.vehicle_moving && !safety.brake_pressed && !stock_aeb && !autopark && !stock_lkas &&
    tesla_sync_drive && tesla_sync_occupant && tesla_sync_native_active && tesla_sync_di_valid &&
    tesla_sync_seen && tesla_sync_neutral && !tesla_sync_blocked && !tesla_sync_pending && !tesla_sync_cmd_asserted &&
    (tesla_sync_tokens > 0U) && (tesla_sync_speed > 2) && (tesla_sync_speed < 508) &&
    (safety_get_ts_elapsed(now, tesla_sync_wheel_ts) <= 250000U) &&
    (safety_get_ts_elapsed(now, tesla_sync_di_ts) <= 250000U);
}

static bool tesla_sync_scroll_quiet(uint32_t now) {
  return !tesla_sync_scroll_seen || (safety_get_ts_elapsed(now, tesla_sync_scroll_ts) > TESLA_SYNC_SCROLL_QUIET_US);
}

// One step on UI_cruiseControl, or the idle frame that ends it.
static bool tesla_sync_cmd_tx(const CANPacket_t *msg, bool stock_aeb, bool autopark, bool stock_lkas) {
  uint32_t now = microsecond_timer_get();
  unsigned int tick = msg->data[0] & 7U;
  uint8_t checksum = (uint8_t)(msg->data[0] + msg->data[1] + 0x15U);
  // A copy of the UI's latest frame: only the step and the counter differ.
  bool valid = tesla_sync_enabled && msg_matches(msg, 0x213U, 1U, 3U) && tesla_sync_ui_seen && (msg->data[2] == checksum) &&
    ((msg->data[0] & 0xF8U) == (tesla_sync_ui[0] & 0xF8U)) && ((msg->data[1] & 0xF0U) == (tesla_sync_ui[1] & 0xF0U));
  if (tick == 0U) {
    // Ends our own step (always allowed), or the one the UI still holds for the driver's last scroll: our steps then end
    // on that same one. Ending the UI's step spends a token like a step, since the UI's next frame applies it again.
    bool own_step = tesla_sync_cmd_asserted;
    bool held_end = false;
    if (!own_step && ((tesla_sync_ui[0] & 7U) != 0U)) {
      bool allowed = tesla_sync_step_allowed(now, stock_aeb, autopark, stock_lkas);
      held_end = allowed && tesla_sync_scroll_quiet(now);
    }
    valid = valid && (own_step || held_end);
    if (valid) {
      if (held_end) {
        tesla_sync_tokens--;
      }
      tesla_sync_cmd_asserted = false;
    }
  } else {
    if (safety_get_ts_elapsed(now, tesla_sync_cmd_ts) > TESLA_SYNC_PENDING_TIMEOUT_US) {
      tesla_sync_cmd_open = 0U;
    }
    bool allowed = tesla_sync_step_allowed(now, stock_aeb, autopark, stock_lkas);
    valid = valid && allowed && (tick <= 4U) && tesla_sync_scroll_quiet(now) && (tesla_sync_cmd_open < TESLA_SYNC_CMD_OPEN_MAX) &&
      (safety_get_ts_elapsed(now, tesla_sync_ui_ts) <= TESLA_SYNC_UI_FRESH_US) &&
      (safety_get_ts_elapsed(now, tesla_sync_cmd_ts) >= TESLA_SYNC_CMD_SPACING_US);
    if (valid) {
      tesla_sync_cmd_asserted = true;
      tesla_sync_cmd_ts = now;
      tesla_sync_cmd_open++;
      tesla_sync_tokens--;
    }
  }
  return valid;
}

static bool tesla_sync_tx(const CANPacket_t *msg, bool stock_aeb, bool autopark, bool stock_lkas) {
  uint32_t now = microsecond_timer_get();
  bool allowed = tesla_sync_step_allowed(now, stock_aeb, autopark, stock_lkas);
  bool valid = allowed && msg_matches(msg, 0x3C2U, 1U, 8U) &&
    ((tesla_sync_steps == 0U) || (tesla_sync_wheel_ts != tesla_sync_last_template));
  unsigned int ticks = msg->data[3] & 63U;
  // One click (+-1), or one fast flick (+-5) that moves the Tesla to the next
  // multiple of 5. Both are a single frame, as the driver's own wheel sends.
  valid = valid && ((ticks == 1U) || (ticks == 63U) || (ticks == 5U) || (ticks == 59U));
  for (unsigned int i = 0U; i < 8U; i++) {
    uint8_t mask = (i == 3U) ? 0xC0U : 0xFFU;
    valid = valid && ((msg->data[i] & mask) == (tesla_sync_template[i] & mask));
  }
  if (valid) {
    tesla_sync_pending = true;
    tesla_sync_sent_units = tesla_sync_units;
    tesla_sync_last_template = tesla_sync_wheel_ts;
    tesla_sync_sent_ts = now;
    tesla_sync_tokens--;
    if (tesla_sync_steps < 0xFFFFU) {
      tesla_sync_steps++;  // only marks that a request was sent this session
    }
  }
  return valid;
}

#ifdef ALLOW_DEBUG
static bool tesla_sync_param_valid(uint16_t param) {
  // Scroll speed sync is 4096 on a word with LONG_CONTROL: base 1/257, screen AOL 513/769/1537/1793 and ordinary AOL 2049/2305/3073/3329.
  const uint16_t base = (uint16_t)(param & ~4096U);
  return GET_FLAG(param, 4096U) &&
         ((base == 1U) || (base == 257U) || (base == 513U) || (base == 769U) || (base == 1537U) || (base == 1793U) ||
          (base == 2049U) || (base == 2305U) || (base == 3073U) || (base == 3329U));
}
#endif

// A word outside the base Tesla namespace: screen or ordinary AOL, or one of the scroll speed sync words.
// RELEASE has no speed sync word.
static bool tesla_extended_param_valid(uint16_t param) {
  bool valid = tesla_screen_param_valid(param);
#ifdef ALLOW_DEBUG
  valid = valid || tesla_sync_param_valid(param);
#endif
  return valid;
}

// Speed sync rides on top of a base, screen AOL or ordinary AOL word: that word configures everything else.
static uint16_t tesla_sync_base_param(uint16_t param) {
  uint16_t base = param;
#ifdef ALLOW_DEBUG
  if (tesla_sync_param_valid(param)) {
    base = (uint16_t)(param & ~4096U);
  }
#endif
  return base;
}
