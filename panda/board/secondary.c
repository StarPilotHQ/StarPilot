#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
void *memcpy(void *, const void *, size_t);
void *memset(void *, int, size_t);
#define SECONDARY_SAFETY
#include "board/safety_engine.h"
_Static_assert(offsetof(SafetySetup, gm_long_limits) + sizeof(safety_setup.gm_long_limits) == sizeof(SafetySetup), "SafetySetup pointer must be last");
