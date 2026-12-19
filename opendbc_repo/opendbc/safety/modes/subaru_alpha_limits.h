#ifndef SUBARU_LONG_SPEED_LIMITS_H
#define SUBARU_LONG_SPEED_LIMITS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct SubaruLongCommandLimits {
  uint16_t throttle_min;
  uint16_t throttle_max;
  uint16_t brake_max;
  uint16_t rpm_max;
};

struct SubaruLongSpeedBand {
  uint16_t upper_speed_mm_per_s;
  struct SubaruLongCommandLimits limits;
};

// No production calibration is supplied. The last band defines the top of the
// qualified speed range. Intersect all bands covered by the recent speed window.
static bool subaru_long_speed_limits(const struct SubaruLongSpeedBand *bands, size_t count,
                                    uint16_t min_speed, uint16_t max_speed,
                                    bool speed_seen, uint32_t speed_age_us, uint32_t freshness_budget_us,
                                    struct SubaruLongCommandLimits *limits) {
  bool valid = speed_seen && (freshness_budget_us != 0U) && (speed_age_us < freshness_budget_us) &&
    (min_speed <= max_speed) && (bands != NULL) && (count != 0U);
  valid = valid && (max_speed < bands[count - 1U].upper_speed_mm_per_s);
  struct SubaruLongCommandLimits intersection = {0U, UINT16_MAX, UINT16_MAX, UINT16_MAX};
  uint16_t lower_speed = 0U;
  for (size_t i = 0U; valid && (i < count); ++i) {
    const struct SubaruLongSpeedBand *band = &bands[i];
    const struct SubaruLongCommandLimits l = band->limits;
    valid = (band->upper_speed_mm_per_s > lower_speed) && (l.throttle_min <= l.throttle_max);
    if (valid && (min_speed < band->upper_speed_mm_per_s) && (max_speed >= lower_speed)) {
      intersection.throttle_min = (intersection.throttle_min > l.throttle_min) ? intersection.throttle_min : l.throttle_min;
      intersection.throttle_max = (intersection.throttle_max < l.throttle_max) ? intersection.throttle_max : l.throttle_max;
      intersection.brake_max = (intersection.brake_max < l.brake_max) ? intersection.brake_max : l.brake_max;
      intersection.rpm_max = (intersection.rpm_max < l.rpm_max) ? intersection.rpm_max : l.rpm_max;
    }
    lower_speed = band->upper_speed_mm_per_s;
  }

  valid = valid && (intersection.throttle_min <= intersection.throttle_max);
  if (valid) {
    *limits = intersection;
  }
  return valid;
}

#endif
