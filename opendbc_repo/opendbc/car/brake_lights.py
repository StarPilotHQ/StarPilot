"""Receive-only lamp reports. Never substitute pedal, brake pressure or ACC requests."""

import math
from collections.abc import Mapping
from enum import StrEnum
from typing import NamedTuple

from opendbc.can import CANParser
from opendbc.car import Bus
from opendbc.car.can_definitions import CanData


class LampSource(NamedTuple):
  bus: Bus
  message: str
  signal: str
  max_age_ns: int


# Allow several missed reports, but never delay a change of state.
_TCS = LampSource(Bus.pt, "TCS13", "BrakeLight", 150_000_000)
_SUBARU = LampSource(Bus.pt, "Brake_Pedal", "Brake_Lights", 150_000_000)
_STALK = LampSource(Bus.pt, "Stalk", "Brake_Light", 350_000_000)
_REAR = LampSource(Bus.alt, "Licht_hinten_01", "LH_Bremslicht_H_aktiv", 350_000_000)
_MEB = _REAR._replace(bus=Bus.pt)

# Match the actual vehicle DBC, never a make or a numeric address alone.
SOURCES = {
  # The Mach-E reports changes immediately and repeats unchanged status about once per second.
  "ford_lincoln_base_pt": LampSource(Bus.pt, "BCM_Lamp_Stat_FD1", "StopLghtOn_B_Stat", 1_500_000_000),
  "chrysler_cusw": LampSource(Bus.pt, "BRAKE_2", "BRAKE_LIGHTS", 150_000_000),
  "hyundai_can_generated": _TCS,
  "hyundai_can_refresh_generated": _TCS,
  "hyundai_palisade_2023_generated": _TCS,
  "nissan_x_trail_2017_generated": LampSource(Bus.pt, "DOORS_LIGHTS", "BRAKE_LIGHT", 350_000_000),
  "subaru_global_2017_generated": _SUBARU,
  "subaru_global_2020_hybrid_generated": _SUBARU,
  "subaru_forester_2017_generated": _STALK,
  "subaru_outback_2015_generated": _STALK,
  "subaru_outback_2019_generated": _STALK,
  "vw_mlb": _REAR,
  "vw_mqb": _REAR,
  "vw_meb_generated": _MEB,
  "vw_meb_2024_generated": _MEB,
  "vw_pq": LampSource(Bus.pt, "Gate_Komf_1", "GK1_Bremslicht", 350_000_000),
}


class BrakeLightReader:
  def __init__(self, dbc: str, bus: int, source: LampSource):
    self.source = source
    # Keep optional reception and validation isolated from control CAN health.
    self.parser = CANParser(dbc, [(source.message, math.nan)], bus,
                            signals={source.message: (source.signal,)}, store_history=False)
    address = self.parser.dbc.name_to_msg[source.message].address
    self.parser.message_states[address].require_exact_size = True

  @classmethod
  def for_parsers(cls, parsers: Mapping[StrEnum, CANParser]):
    pt = parsers.get(Bus.pt)
    if pt is None:
      return None
    source = SOURCES.get(pt.dbc_name)
    if source is None:
      return None
    parser = parsers.get(source.bus)
    if parser is None or parser.dbc_name != pt.dbc_name:
      return None
    return cls(parser.dbc_name, parser.bus, source)

  def update(self, packets: list[tuple[int, list[CanData]]]) -> bool | None:
    if not packets:
      return None
    self.parser.update(packets)
    source = self.source
    stamp = self.parser.ts_nanos[source.message][source.signal]
    if not stamp or not 0 <= packets[-1][0] - stamp <= source.max_age_ns:
      return None
    return bool(self.parser.vl[source.message][source.signal])
