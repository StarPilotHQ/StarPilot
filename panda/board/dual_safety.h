#pragma once
#include "opendbc/safety/can.h"

typedef struct {
  CANPacket_t frames[2];
  uint8_t count;
  bool overflow;
} SafetyEmissions;

typedef struct {
  uint32_t now;
  SafetyEmissions emissions;
} SafetyEvent;

typedef struct {
  const void *address;
  unsigned int size;
} SafetyField;

typedef struct {
  const SafetyField *fields;
  bool (*rx)(const CANPacket_t *, uint32_t, SafetyEmissions *);
  bool (*tx)(CANPacket_t *, uint32_t);
  int (*forward)(const CANPacket_t *, CANPacket_t *, bool *, uint32_t);
  int (*setup)(uint16_t, uint16_t, uint32_t);
  void (*heartbeat)(bool);
  void (*check_heartbeat)(void);
  void (*experience)(int);
  void (*request)(uint8_t, uint32_t);
  uint8_t (*permissions)(uint32_t);
  uint8_t (*requests)(uint32_t);
  bool (*configure)(uint16_t, uint16_t, bool);
  void (*tick)(uint32_t);
  bool (*matches)(bool, uint16_t, uint16_t, bool);
  void (*health)(uint8_t, uint8_t, bool, bool);
} SafetyEngine;

extern const SafetyEngine dual_secondary;
