#pragma once
#include "opendbc/safety/can_tx.h"

static uint8_t tesla_preap_crc(const CANPacket_t *msg) {
  unsigned int crc = 255U;
  for (int i = 0; i < 7; i++) {
    crc ^= msg->data[i];
    for (int bit = 0; bit < 8; bit++) {
      crc = ((crc & 128U) != 0U) ? ((crc << 1U) ^ 29U) : (crc << 1U);
      crc &= 255U;
    }
  }
  return (uint8_t)(crc ^ 255U);
}

static bool tesla_preap_radar_enabled = false;
static const CANPacket_t *tesla_preap_radar_ticket = NULL;

// Host radar config (safety-param bit 16): the host streams 0x560 (three records, consumed by the tx hook and never put on
// a bus) with the radar position, the EPAS type and an optional donor VIN, and the gateway stays silent until all three
// records have arrived with useRadar set. Without bit 16 the position comes from bit 4 and nothing else changes.
#define TESLA_PREAP_RADAR_VIN_LEN 17U
static bool tesla_preap_radar_host_config = false;
static uint8_t tesla_preap_radar_records = 0U;
static bool tesla_preap_radar_use = false;
static uint32_t tesla_preap_radar_position = 0U;
static uint32_t tesla_preap_radar_epas = 0U;
static uint8_t tesla_preap_radar_vin[TESLA_PREAP_RADAR_VIN_LEN];

static void tesla_preap_radar_configure(bool host_config, bool nosecone) {
  tesla_preap_radar_host_config = host_config;
  tesla_preap_radar_records = 0U;
  tesla_preap_radar_use = false;
  tesla_preap_radar_position = (!host_config && nosecone) ? 1U : 0U;
  tesla_preap_radar_epas = 0U;
  for (unsigned int i = 0U; i < TESLA_PREAP_RADAR_VIN_LEN; i++) { tesla_preap_radar_vin[i] = (uint8_t)' '; }
  tesla_preap_radar_ticket = NULL;
}

static bool tesla_preap_radar_ready(void) {
  return !tesla_preap_radar_host_config || ((tesla_preap_radar_records == 7U) && tesla_preap_radar_use);
}

// 17 spaces (or NULs) mean this car's own VIN: no substitution.
static bool tesla_preap_radar_donor_active(void) {
  bool active = false;
  if (tesla_preap_radar_host_config && (tesla_preap_radar_records == 7U)) {
    for (unsigned int i = 0U; i < TESLA_PREAP_RADAR_VIN_LEN; i++) {
      active = active || ((tesla_preap_radar_vin[i] != 0U) && (tesla_preap_radar_vin[i] != (uint8_t)' '));
    }
  }
  return active;
}

// One host 0x560 record: 0 = [0, 1, flags, 0, 0, VIN 0-2] with flags useRadar (bit 0), position (bits 1-2, 0..2) and
// EPAS type (bits 3-5, 0..4); 1 = [1, VIN 3-9]; 2 = [2, VIN 10-16]. Ignored while locked (controls allowed or an engage
// latch armed), so the radar contract cannot change mid-engagement. A record 0 out of range is ignored whole.
static void tesla_preap_radar_config(const CANPacket_t *msg, bool locked) {
  if (tesla_preap_radar_host_config && !locked && (msg->bus == 0U) && (GET_LEN(msg) == 8U) && !msg->fd && !msg->extended) {
    const uint8_t record = msg->data[0];
    if (record == 0U) {
      const uint32_t flags = msg->data[2];
      const uint32_t position = (flags >> 1U) & 3U;
      const uint32_t epas = (flags >> 3U) & 7U;
      if ((msg->data[1] == 1U) && (msg->data[3] == 0U) && (msg->data[4] == 0U) && ((flags & 0xC0U) == 0U) &&
          (position <= 2U) && (epas <= 4U)) {
        tesla_preap_radar_use = (flags & 1U) != 0U;
        tesla_preap_radar_position = position;
        tesla_preap_radar_epas = epas;
        for (unsigned int i = 0U; i < 3U; i++) { tesla_preap_radar_vin[i] = msg->data[5U + i]; }
        tesla_preap_radar_records |= 1U;
      }
    } else if ((record == 1U) || (record == 2U)) {
      const unsigned int first = (record == 1U) ? 3U : 10U;
      for (unsigned int i = 0U; i < 7U; i++) { tesla_preap_radar_vin[first + i] = msg->data[1U + i]; }
      tesla_preap_radar_records |= (record == 1U) ? 2U : 4U;
    } else {
    }
  }
}

// Read-only radar UDS on bus 1 (0x641): exactly these six frames, host config only and never while locked.
// No write (0x2E), routine (0x31) or security access (0x27).
static bool tesla_preap_radar_uds_tx(const CANPacket_t *msg, bool locked) {
  static const uint8_t allowed[6][8] = {
    {0x02U, 0x3EU, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},  // tester present
    {0x02U, 0x10U, 0x01U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},  // default session
    {0x02U, 0x10U, 0x03U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},  // extended session
    {0x03U, 0x22U, 0xF1U, 0x90U, 0x00U, 0x00U, 0x00U, 0x00U},  // read DID F190 (VIN)
    {0x30U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},  // ISO-TP flow control
    {0x02U, 0x3EU, 0x80U, 0x00U, 0x00U, 0x00U, 0x00U, 0x00U},  // tester present, no response
  };
  bool accepted = false;
  if (tesla_preap_radar_host_config && !locked && (msg->bus == 1U) && (GET_LEN(msg) == 8U) && !msg->fd && !msg->extended) {
    for (unsigned int i = 0U; i < 6U; i++) {
      bool match = true;
      for (unsigned int b = 0U; b < 8U; b++) { match = match && (msg->data[b] == allowed[i][b]); }
      accepted = accepted || match;
    }
  }
  return accepted;
}

static bool tesla_preap_radar_tx(const CANPacket_t *msg) {
  const CANPacket_t *expected = tesla_preap_radar_ticket;
  tesla_preap_radar_ticket = NULL;
  bool accepted = tesla_preap_radar_enabled && (expected != NULL) &&
    (msg->bus == 1U) && (msg->addr == expected->addr) &&
    (GET_LEN(msg) == GET_LEN(expected)) && !msg->fd && !msg->extended && !msg->returned && !msg->rejected;
  if (expected != NULL) {
    for (unsigned int i = 0U; i < GET_LEN(expected); i++) {
      accepted = accepted && (msg->data[i] == expected->data[i]);
    }
  }
  return accepted;
}

static uint32_t tesla_preap_radar_word(const CANPacket_t *msg, unsigned int offset) {
  return (uint32_t)msg->data[offset] | ((uint32_t)msg->data[offset + 1U] << 8U) |
    ((uint32_t)msg->data[offset + 2U] << 16U) | ((uint32_t)msg->data[offset + 3U] << 24U);
}

static void tesla_preap_radar_put(CANPacket_t *msg, unsigned int offset, uint32_t value) {
  for (unsigned int i = 0U; i < 4U; i++) { msg->data[offset + i] = (uint8_t)(value >> (8U * i)); }
}

static void tesla_preap_radar_emit(CANPacket_t *packet) {
  if (tesla_preap_radar_enabled && !safety.relay_malfunction && (tesla_preap_radar_ticket == NULL)) {
    can_set_checksum(packet);
    tesla_preap_radar_ticket = packet;
    can_send(packet, 1U, false);
    tesla_preap_radar_ticket = NULL;
  }
}

static void tesla_preap_radar_copy(const CANPacket_t *source, uint32_t destination) {
  CANPacket_t packet = {0};
  packet.addr = destination;
  packet.bus = 1U;
  packet.data_len_code = source->data_len_code;
  for (unsigned int i = 0U; i < GET_LEN(source); i++) { packet.data[i] = source->data[i]; }
  tesla_preap_radar_emit(&packet);
}

// VIP_405HS (0x405) to 0x2B9. With a donor VIN, mux 0x10 carries VIN 0-2 in bytes 5-7, 0x11 VIN 3-9 and 0x12 VIN 10-16
// in bytes 1-7; every other record passes through unchanged.
static void tesla_preap_radar_vin_feed(const CANPacket_t *source) {
  CANPacket_t packet = {0};
  packet.addr = 0x2B9U;
  packet.bus = 1U;
  packet.data_len_code = source->data_len_code;
  for (unsigned int i = 0U; i < 8U; i++) { packet.data[i] = source->data[i]; }
  const uint8_t record = source->data[0];
  if (tesla_preap_radar_donor_active() && (record >= 0x10U) && (record <= 0x12U)) {
    unsigned int start = 1U;
    unsigned int first = 10U;
    if (record == 0x10U) {
      start = 5U;
      first = 0U;
    } else if (record == 0x11U) {
      first = 3U;
    } else {
    }
    for (unsigned int i = 1U; i < 8U; i++) {
      packet.data[i] = (i < start) ? 0U : tesla_preap_radar_vin[first + (i - start)];
    }
  }
  tesla_preap_radar_emit(&packet);
}

static void tesla_preap_radar_rx(const CANPacket_t *msg) {
  if (tesla_preap_radar_enabled && tesla_preap_radar_ready() && (msg->bus == 0U) && !msg->fd && !msg->extended &&
      !msg->returned && !msg->rejected) {
    if (msg_matches(msg, 0x45U, 0U, 8U)) { tesla_preap_radar_copy(msg, 0x219U); }
    else if (msg_matches(msg, 0x108U, 0U, 8U)) { tesla_preap_radar_copy(msg, 0x109U); }
    else if (msg_matches(msg, 0x145U, 0U, 8U)) { tesla_preap_radar_copy(msg, 0x149U); }
    else if (msg_matches(msg, 0x20AU, 0U, 8U)) { tesla_preap_radar_copy(msg, 0x159U); }
    else if (msg_matches(msg, 0x308U, 0U, 8U)) { tesla_preap_radar_copy(msg, 0x209U); }
    else if (msg_matches(msg, 0x30AU, 0U, 8U)) { tesla_preap_radar_copy(msg, 0x2D9U); }
    else if (msg_matches(msg, 0x405U, 0U, 8U)) { tesla_preap_radar_vin_feed(msg); }
    else if (msg_matches(msg, 0x398U, 0U, 8U)) {
      CANPacket_t packet = {0};
      packet.addr = 0x2A9U;
      packet.bus = 1U;
      packet.data_len_code = 8U;
      uint32_t low = (tesla_preap_radar_word(msg, 0U) & 0xFFFFF33FU) | 0x100U | 0x440U;
      const uint32_t high = (tesla_preap_radar_word(msg, 4U) & 0xCFFF0F0FU) | 0x10000000U |
        (tesla_preap_radar_position << 4U) | (tesla_preap_radar_epas << 12U);
      // The radar checks xWD against the VIN on 0x2B9: a donor VIN with char 8 '2' or '4' (dual motor) declares 4WD.
      // Without a donor the car's own 0x398 bit is kept.
      if (tesla_preap_radar_donor_active() &&
          ((tesla_preap_radar_vin[7] == (uint8_t)'2') || (tesla_preap_radar_vin[7] == (uint8_t)'4'))) {
        low |= 8U;
      }
      tesla_preap_radar_put(&packet, 0U, low);
      tesla_preap_radar_put(&packet, 4U, high);
      // Byte 7 stays the patched config byte, as in both references: 0x2A9 carries no checksum.
      tesla_preap_radar_emit(&packet);
    } else if (msg_matches(msg, 0xEU, 0U, 8U) && (tesla_preap_crc(msg) == msg->data[7])) {
      CANPacket_t packet = *msg;
      packet.bus = 1U;
      packet.addr = 0x199U;
      uint32_t low = tesla_preap_radar_word(msg, 0U);
      uint32_t high = tesla_preap_radar_word(msg, 4U);
      if (((low >> 16U) & 0xFF3FU) == 0xFF3FU) {
        low = (low & 0x00C0FFFFU) | 0x00200000U;
        high = (high & 0x00FFFFF0U) | 4U;
        tesla_preap_radar_put(&packet, 0U, low);
        tesla_preap_radar_put(&packet, 4U, high);
        packet.data[7] = tesla_preap_crc(&packet);
      }
      tesla_preap_radar_emit(&packet);
    } else if (msg_matches(msg, 0x115U, 0U, 6U)) {
      tesla_preap_radar_copy(msg, 0x129U);
      CANPacket_t packet = {0};
      packet.addr = 0x1A9U;
      packet.bus = 1U;
      packet.data_len_code = 5U;
      const unsigned int counter = msg->data[4] >> 4U;
      tesla_preap_radar_put(&packet, 0U, 0x000C0000U | ((uint32_t)counter << 28U));
      packet.data[4] = (uint8_t)((0x38U + 12U + (counter << 4U)) & 255U);
      tesla_preap_radar_emit(&packet);
    } else if (msg_matches(msg, 0x118U, 0U, 6U)) {
      tesla_preap_radar_copy(msg, 0x119U);
      const unsigned int raw_speed = (tesla_preap_radar_word(msg, 0U) >> 16U) & 4095U;
      uint32_t speed = 8191U;
      if (raw_speed != 4095U) {
        const int mph_x100 = ((int)raw_speed * 5) - 2500;
        const int kph_x100 = (mph_x100 * 1609) / 1000;
        const int scaled_speed = kph_x100 / 4;
        speed = (kph_x100 < 0) ? 0U : ((uint32_t)scaled_speed & 8191U);
      }
      CANPacket_t packet = {0};
      packet.addr = 0x169U;
      packet.bus = 1U;
      packet.data_len_code = 8U;
      const uint32_t low = speed | (speed << 13U) | (speed << 26U);
      const uint32_t high = ((speed >> 6U) | (speed << 7U) | ((uint32_t)(msg->data[4] & 15U) << 20U)) & 0x00FFFFFFU;
      tesla_preap_radar_put(&packet, 0U, low);
      tesla_preap_radar_put(&packet, 4U, high);
      unsigned int checksum = 0x76U;
      for (unsigned int i = 0U; i < 7U; i++) { checksum += packet.data[i]; }
      packet.data[7] = (uint8_t)(checksum & 255U);
      tesla_preap_radar_emit(&packet);
    } else {
    }
  }
}
