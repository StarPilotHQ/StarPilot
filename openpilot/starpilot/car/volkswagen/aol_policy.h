#pragma once
#include "selfdrive/pandad/aol_protocol.h"
inline bool volkswagen_stock_aol_param(uint16_t param) {
  return (param == 8U) || (param == 24U) || (param == 40U);
}
inline bool volkswagen_long_aol_param(uint16_t param) {
  return (param == 9U) || (param == 25U) || (param == 41U) ||
         (param == 0x49U) || (param == 0x59U) || (param == 0x69U);
}
inline constexpr AolSafetyProfile VOLKSWAGEN_LONG_AOL_PROFILE{15U, volkswagen_long_aol_param, true};
inline constexpr AolSafetyProfile VOLKSWAGEN_STOCK_AOL_PROFILE{15U, volkswagen_stock_aol_param, true};

inline bool volkswagen_meb_aol_param(uint16_t param) {
  return (param == 8U) || (param == 10U) || (param == 12U) || (param == 14U) ||
         (param == 24U) || (param == 26U) || (param == 28U) || (param == 30U);
}
inline constexpr AolSafetyProfile VOLKSWAGEN_MEB_AOL_PROFILE{34U, volkswagen_meb_aol_param, true};

inline bool volkswagen_pq_aol_param(uint16_t param) {
  return (param == 8U) || (param == 9U);
}
inline constexpr AolSafetyProfile VOLKSWAGEN_PQ_AOL_PROFILE{21U, volkswagen_pq_aol_param, true};

// Watch for the first longitudinal request between health polls. A wakeup only
// schedules a normal handshake; permission still comes from the native reply.
inline bool volkswagen_watch_long_request(bool onroad, bool healthy, const AolWritePlan &plan, const AolOutcome &outcome) {
  return onroad && healthy && plan.capable && (plan.request_mask & 2U) == 0U &&
         outcome.compatible && !outcome.session.empty() && outcome.status &&
         outcome.status->safety_mode == VOLKSWAGEN_LONG_AOL_PROFILE.mode &&
         volkswagen_long_aol_param(outcome.status->safety_param) &&
         (outcome.status->request_mask & 2U) == 0U;
}

// A SET/RES release can reach carState just before selfdrived publishes its
// request. Spend at most 2 ms of idle time, leaving 6 ms for the normal handshake.
inline bool volkswagen_wait_for_long_request(bool button_enable, bool pending_long, uint64_t axis_source_ns,
                                             uint64_t state_ns, uint64_t now_ns, double remaining_ms) {
  return button_enable && !pending_long && axis_source_ns > 0U && axis_source_ns < state_ns &&
         state_ns <= now_ns && now_ns - state_ns < 10000000ULL && remaining_ms >= 8.;
}

// One confirmation between normal health ticks for the first manual MQB OP-long request.
class VolkswagenManualAolStartupPoll {
public:
  bool due(uint64_t frame) {
    if (frame % 10U != 5U || !scheduled_) return false;
    scheduled_ = false;
    return true;
  }

  void observe(bool onroad, bool ordinary_engaged, bool healthy, const AolWritePlan &plan, const AolOutcome &outcome) {
    if (!onroad) {
      observed_first_request_ = scheduled_ = false;
    } else if (!observed_first_request_ && outcome.compatible && !outcome.session.empty() &&
               outcome.status && outcome.status->safety_mode == VOLKSWAGEN_LONG_AOL_PROFILE.mode &&
               (outcome.status->safety_param == 25U || outcome.status->safety_param == 0x59U) && plan.request_mask != 0U) {
      observed_first_request_ = true;
      scheduled_ = healthy && !ordinary_engaged && plan.request_mask == 1U && plan.retain_lateral_arm &&
                   outcome.status->request_mask == 1U && outcome.status->permission_mask == 0U;
    }
  }

private:
  bool observed_first_request_ = false;
  bool scheduled_ = false;
};
