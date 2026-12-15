#pragma once

#include "selfdrive/pandad/aol_protocol.h"

inline bool tesla_preap_aol_param(uint16_t param) {
  return (param == 0U) || (param == 1U) || (param == 2U) || (param == 3U) || (param == 6U) || (param == 7U) ||
         (param == 8U) || (param == 10U) || (param == 14U) || (param == 18U) || (param == 19U);
}

inline constexpr AolSafetyProfile TESLA_PREAP_AOL_PROFILE{39U, tesla_preap_aol_param, true};

inline bool tesla_screen_aol_param(uint16_t param) {
  param &= ~256U;
  // Scroll speed sync (4096) rides on a word with longitudinal control; Always On Lateral sees the word without it,
  // as the panda's own screen policy does.
  if (((param & 4096U) != 0U) && ((param & 1U) != 0U)) {
    param &= ~4096U;
  }
  return param == 512U || param == 513U || param == 1536U || param == 1537U ||
         param == 2048U || param == 2049U || param == 3072U || param == 3073U;
}

inline constexpr AolSafetyProfile TESLA_SCREEN_AOL_PROFILE{10U, tesla_screen_aol_param, true};
