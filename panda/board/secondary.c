#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
void *memcpy(void *, const void *, size_t);
void *memset(void *, int, size_t);
#define SECONDARY_SAFETY
#include "board/safety_engine.h"
