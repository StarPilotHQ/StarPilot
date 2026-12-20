// minimal code to fake a panda for tests
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>

#include "utils.h"

#define ALLOW_DEBUG

#define ENTER_CRITICAL() 0
#define EXIT_CRITICAL() 0

void print(const char *a) {
  printf("%s", a);
}

void puth(unsigned int i) {
  printf("%u", i);
}

typedef struct {
  uint32_t CNT;
} TIM_TypeDef;

TIM_TypeDef timer;
TIM_TypeDef *MICROSECOND_TIMER = &timer;

uint32_t board_microsecond_timer_get(void) {
  return MICROSECOND_TIMER->CNT;
}

#ifndef PAIRED_SAFETY
uint32_t microsecond_timer_get(void) {
  return board_microsecond_timer_get();
}
#endif

typedef uint32_t GPIO_TypeDef;
typedef uint32_t ADC_TypeDef;
typedef uint32_t IRQn_Type;
#define NUM_INTERRUPTS 163U
#include "stm32h7/lladc_declarations.h"
