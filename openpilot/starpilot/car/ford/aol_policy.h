#pragma once

#include "openpilot/selfdrive/pandad/aol_protocol.h"
#include "opendbc/safety/modes/ford_param.h"

static inline bool ford_aol_param(uint16_t param) {
  bool result = false;
  switch (ford_profile_word(param) & ~256U) {
    case 0U: case 1U: case 2U: case 3U:
    case 8U: case 9U: case 10U: case 11U: case 12U: case 13U:
      result = true;
      break;
    default:
      break;
  }
  return result;
}
inline constexpr AolSafetyProfile FORD_AOL_PROFILE{6U, ford_aol_param, true};

inline bool ford_retry_combined_after_expiry(const std::optional<aol_safety_health_t> &before,
                                            const AolAxisInput &axis, const AolWritePlan &plan,
                                            const AolOutcome &outcome, uint64_t now_ns) {
  return before && before->safety_mode == FORD_AOL_PROFILE.mode &&
         (before->request_mask & 3U) == 3U && (before->permission_mask & 3U) == 3U &&
         axis.alive_valid && axis.qualified && axis.desired_lateral && axis.desired_longitudinal &&
         !axis.session.empty() && axis.session == outcome.session &&
         axis.observed_ns > 0U && axis.message_ns == axis.observed_ns &&
         axis.observed_ns <= axis.valid_until_ns && axis.valid_until_ns < now_ns &&
         now_ns - axis.message_ns <= AOL_AXIS_MESSAGE_MAX_AGE_NS &&
         plan.capable && plan.request_mask == 0U && outcome.compatible &&
         outcome.status && outcome.status->request_mask == 0U && outcome.status->permission_mask == 0U;
}
