#ifndef BOARD_DRIVERS_CAN_COMMON_H
#define BOARD_DRIVERS_CAN_COMMON_H

#include "board/drivers/drivers.h"
#include "opendbc/safety/ignition.h"

#ifdef STM32H7
#define safety_access_open() mpu_safety_open()
#define safety_access_close() mpu_safety_close()
#elif defined(PAIRED_SAFETY)
#define safety_access_open() ENTER_CRITICAL()
#define safety_access_close() EXIT_CRITICAL()
#endif

uint32_t safety_tx_blocked = 0;
uint32_t safety_rx_invalid = 0;
uint32_t tx_buffer_overflow = 0;
uint32_t rx_buffer_overflow = 0;

// Bus-0 error IRQs update safety immediately. Paired H7 firmware must latch both engines,
// otherwise the next DAS_3 decision disagrees and the redundancy fault drops all controls.
static void board_safety_can_health_update(uint8_t bus, uint8_t tec, bool error_passive, bool bus_off) {
#if defined(STM32H7) || defined(PAIRED_SAFETY)
  safety_access_open();
#endif
#ifdef PAIRED_SAFETY
  paired_can_health_update(bus, tec, error_passive, bus_off);
#else
  safety_can_health_update(bus, tec, error_passive, bus_off);
#endif
#if defined(STM32H7) || defined(PAIRED_SAFETY)
  safety_access_close();
#endif
}

can_health_t can_health[PANDA_CAN_CNT] = {{0}, {0}, {0}};

bool can_silent = true;
bool can_loopback = false;

// ********************* instantiate queues *********************
#define can_buffer(x, size) \
  static CANPacket_t elems_##x[size]; \
  extern can_ring can_##x; \
  can_ring can_##x = { .w_ptr = 0, .r_ptr = 0, .fifo_size = (size), .elems = (CANPacket_t *)&(elems_##x) };

#ifdef STM32F4
#define CAN_RX_BUFFER_SIZE 1024U
#define CAN_TX_BUFFER_SIZE 256U
_Static_assert(sizeof(CANPacket_t) * (CAN_RX_BUFFER_SIZE + (3U * CAN_TX_BUFFER_SIZE)) <= (128U * 1024U), "F4 CAN queues exceed high SRAM1");
#else
#define CAN_RX_BUFFER_SIZE 4096U
#define CAN_TX_BUFFER_SIZE 416U
#endif

#ifdef STM32H7
// ITCM RAM and DTCM RAM are the fastest for Cortex-M7 core access
__attribute__((section(".axisram"))) can_buffer(rx_q, CAN_RX_BUFFER_SIZE)
__attribute__((section(".itcmram"))) can_buffer(tx1_q, CAN_TX_BUFFER_SIZE)
__attribute__((section(".itcmram"))) can_buffer(tx2_q, CAN_TX_BUFFER_SIZE)
#elif defined(STM32F4)
__attribute__((section(".canram"))) can_buffer(rx_q, CAN_RX_BUFFER_SIZE)
__attribute__((section(".canram"))) can_buffer(tx1_q, CAN_TX_BUFFER_SIZE)
__attribute__((section(".canram"))) can_buffer(tx2_q, CAN_TX_BUFFER_SIZE)
#else  // kept for PC
can_buffer(rx_q, CAN_RX_BUFFER_SIZE)
can_buffer(tx1_q, CAN_TX_BUFFER_SIZE)
can_buffer(tx2_q, CAN_TX_BUFFER_SIZE)
#endif
#ifdef STM32F4
__attribute__((section(".canram"))) can_buffer(tx3_q, CAN_TX_BUFFER_SIZE)
#else
can_buffer(tx3_q, CAN_TX_BUFFER_SIZE)
#endif

// FIXME:
// cppcheck-suppress misra-c2012-9.3
can_ring *can_queues[PANDA_CAN_CNT] = {&can_tx1_q, &can_tx2_q, &can_tx3_q};

#ifdef STM32F4
static void can_init_buffers(void) {
  (void)memset(can_rx_q.elems, 0, can_rx_q.fifo_size * sizeof(CANPacket_t));
  can_rx_q.w_ptr = 0U;
  can_rx_q.r_ptr = 0U;
  for (uint32_t i = 0U; i < PANDA_CAN_CNT; i++) {
    (void)memset(can_queues[i]->elems, 0, can_queues[i]->fifo_size * sizeof(CANPacket_t));
    can_queues[i]->w_ptr = 0U;
    can_queues[i]->r_ptr = 0U;
  }
}
#endif

// ********************* interrupt safe queue *********************
bool can_pop(can_ring *q, CANPacket_t *elem) {
  bool ret = false;

  ENTER_CRITICAL();
  if (q->w_ptr != q->r_ptr) {
    *elem = q->elems[q->r_ptr];
    if ((q->r_ptr + 1U) == q->fifo_size) {
      q->r_ptr = 0;
    } else {
      q->r_ptr += 1U;
    }
    ret = true;
  }
  EXIT_CRITICAL();

  return ret;
}

bool can_push(can_ring *q, const CANPacket_t *elem) {
  bool ret = false;
  uint32_t next_w_ptr;

  ENTER_CRITICAL();
  if ((q->w_ptr + 1U) == q->fifo_size) {
    next_w_ptr = 0;
  } else {
    next_w_ptr = q->w_ptr + 1U;
  }
  if (next_w_ptr != q->r_ptr) {
    q->elems[q->w_ptr] = *elem;
    q->w_ptr = next_w_ptr;
    ret = true;
  }
  EXIT_CRITICAL();
  if (!ret) {
    print("can_push failed!\n");
  }
  return ret;
}

uint32_t can_slots_empty(const can_ring *q) {
  uint32_t ret = 0;

  ENTER_CRITICAL();
  if (q->w_ptr >= q->r_ptr) {
    ret = q->fifo_size - 1U - q->w_ptr + q->r_ptr;
  } else {
    ret = q->r_ptr - q->w_ptr - 1U;
  }
  EXIT_CRITICAL();

  return ret;
}

void can_clear(can_ring *q) {
  ENTER_CRITICAL();
  q->w_ptr = 0;
  q->r_ptr = 0;
  EXIT_CRITICAL();
  // handle TX buffer full with zero ECUs awake on the bus
  refresh_can_tx_slots_available();
}

// assign CAN numbering
// bus num: CAN Bus numbers in panda, sent to/from USB
//    Min: 0; Max: 127; Bit 7 marks message as receipt (bus 129 is receipt for but 1)
// cans: Look up MCU can interface from bus number
// can number: numeric lookup for MCU CAN interfaces (0 = CAN1, 1 = CAN2, etc);
// bus_lookup: Translates from 'can number' to 'bus number'.
// can_num_lookup: Translates from 'bus number' to 'can number'.
// forwarding bus: If >= 0, forward all messages from this bus to the specified bus.

// Helpers
// Panda:       Bus 0=CAN1   Bus 1=CAN2   Bus 2=CAN3
bus_config_t bus_config[PANDA_CAN_CNT] = {
  { .bus_lookup = 0U, .can_num_lookup = 0U, .can_speed = 5000U, .can_data_speed = 20000U, .canfd_auto = false, .canfd_enabled = false, .brs_enabled = false, .canfd_non_iso = false },
  { .bus_lookup = 1U, .can_num_lookup = 1U, .can_speed = 5000U, .can_data_speed = 20000U, .canfd_auto = false, .canfd_enabled = false, .brs_enabled = false, .canfd_non_iso = false },
  { .bus_lookup = 2U, .can_num_lookup = 2U, .can_speed = 5000U, .can_data_speed = 20000U, .canfd_auto = false, .canfd_enabled = false, .brs_enabled = false, .canfd_non_iso = false },
};

void can_init_all(void) {
  for (uint8_t i=0U; i < PANDA_CAN_CNT; i++) {
    bus_config[i].canfd_enabled = false;
    can_clear(can_queues[i]);
    (void)can_init(i);
  }
}

void can_set_orientation(bool flipped) {
  bus_config[0].bus_lookup = flipped ? 2U : 0U;
  bus_config[0].can_num_lookup = flipped ? 2U : 0U;
  bus_config[2].bus_lookup = flipped ? 0U : 2U;
  bus_config[2].can_num_lookup = flipped ? 0U : 2U;
}

bool can_tx_check_min_slots_free(uint32_t min) {
  return
    (can_slots_empty(&can_tx1_q) >= min) &&
    (can_slots_empty(&can_tx2_q) >= min) &&
    (can_slots_empty(&can_tx3_q) >= min);
}

static uint8_t calculate_checksum(const uint8_t *dat, uint32_t len) {
  uint8_t checksum = 0U;
  for (uint32_t i = 0U; i < len; i++) {
    checksum ^= dat[i];
  }
  return checksum;
}

void can_set_checksum(CANPacket_t *packet) {
  packet->checksum = 0U;
  packet->checksum = calculate_checksum((uint8_t *) packet, CANPACKET_HEAD_SIZE + GET_LEN(packet));
}

bool can_check_checksum(CANPacket_t *packet) {
  return (calculate_checksum((uint8_t *) packet, CANPACKET_HEAD_SIZE + GET_LEN(packet)) == 0U);
}

void board_can_send(CANPacket_t *to_push, uint8_t bus_number, bool skip_tx_hook);

#ifndef PAIRED_SAFETY
void can_send(CANPacket_t *to_push, uint8_t bus_number, bool skip_tx_hook) {
  board_can_send(to_push, bus_number, skip_tx_hook);
}
#endif

void board_can_send(CANPacket_t *to_push, uint8_t bus_number, bool skip_tx_hook) {
  bool tx_allowed = skip_tx_hook;
  if (!tx_allowed) {
    #if defined(STM32H7) || defined(PAIRED_SAFETY)
    safety_access_open();
    #endif
#ifdef PAIRED_SAFETY
    tx_allowed = paired_tx(to_push);
#else
    tx_allowed = safety_tx_hook(to_push) != 0;
#endif
    #if defined(STM32H7) || defined(PAIRED_SAFETY)
    safety_access_close();
    #endif
  }
  #ifdef PAIRED_SAFETY
  tx_allowed = tx_allowed && !redundancy_fault;
  #endif
  if (tx_allowed) {
    if (bus_number < PANDA_CAN_CNT) {
      // add CAN packet to send queue
      tx_buffer_overflow += can_push(can_queues[bus_number], to_push) ? 0U : 1U;
      process_can(CAN_NUM_FROM_BUS_NUM(bus_number));
    }
  } else {
      safety_tx_blocked += 1U;
      to_push->returned = 0U;
      to_push->rejected = 1U;

      // data changed
      can_set_checksum(to_push);
      rx_buffer_overflow += can_push(&can_rx_q, to_push) ? 0U : 1U;
  }
}

bool is_speed_valid(uint32_t speed, const uint32_t *all_speeds, uint8_t len) {
  bool ret = false;
  for (uint8_t i = 0U; i < len; i++) {
    if (all_speeds[i] == speed) {
      ret = true;
    }
  }
  return ret;
}

#endif  // BOARD_DRIVERS_CAN_COMMON_H
