"""Continental ARS510 ACC-target radar, one point per radar cycle.

Adapted from ds-sebastian/ars510-radar at fb5b29c2b5999f34afeb6f7ac494a73949d66c67.
Copyright (c) 2026 ARS510 radar contributors. MIT license; see THIRD_PARTY_NOTICES.md.
"""

from math import nan

from opendbc.can import CANParser
from opendbc.car.structs import RadarData
from opendbc.car.interfaces import RadarInterfaceBase

RADAR_DBC = "toyota_tss2_ars510"
TARGET_ADDRS = {0x235, 0x237, 0x239}


class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP):
    super().__init__(CP)
    # EVENT_STATE is not required: it carries the radar's fault flag
    self.rcp = CANParser(RADAR_DBC, [("ACC_TARGET_1", 50), ("ACC_TARGET_2", 50), ("ACC_TARGET_3", 50), ("EVENT_STATE", nan)], 1)
    self.trigger_msg = 0x237
    self.updated_messages = set()
    self.cycle = None
    self.last_record_t = None
    self.fault_cycles = 0
    self.target_id = None  # the radar's TARGET_ID of the published track, to tell a new target from the same one

  def update(self, can_strings):
    self.frame += 1
    packets = [(nanos, [(addr, dat, src) for addr, dat, src in frames if addr not in TARGET_ADDRS or len(dat) == 8]) for nanos, frames in can_strings]
    updated = self.rcp.update(packets)
    self.updated_messages.update(updated)
    if 0x196 in updated:
      # RADAR_FAULT is held while the radar declares itself blocked, and set on one cycle at power-up
      self.fault_cycles = self.fault_cycles + 1 if self.rcp.vl["EVENT_STATE"]["RADAR_FAULT"] else 0
    t = can_strings[-1][0] * 1e-9 if can_strings else None
    cycle = self.rcp.vl["ACC_TARGET_3"]["TIMESTAMP"]
    clock_seen = bool(self.rcp.ts_nanos["ACC_TARGET_3"]["TIMESTAMP"])
    # publish a cycle only from its own ACC_TARGET_1 / 2 / 3: they repeat every 20 ms
    fresh = {0x235, 0x237, 0x239} <= self.updated_messages
    if fresh and clock_seen and cycle == self.cycle:
      self.updated_messages.clear()  # a repeat of the published cycle
    if not fresh or not clock_seen or cycle == self.cycle:
      # Keep card publishing through startup or a stopped cycle clock, without erasing healthy tracks between scans.
      if t is None or self.frame % 5 != 0 or (self.last_record_t is not None and t - self.last_record_t <= 0.5):
        return None
      ret = RadarData()
      ret.errors.radarUnavailableTemporary = self.last_record_t is not None
      return ret

    self.cycle = cycle
    self.updated_messages.clear()
    self.last_record_t = t
    ret = RadarData()
    if not self.rcp.can_valid:
      ret.errors.canError = True
    elif self.fault_cycles >= 2:
      ret.errors.radarUnavailableTemporary = True
    else:
      ret.points = self.points()
    if not ret.points:
      self.target_id = None
    return ret

  def points(self):
    target, position = self.rcp.vl["ACC_TARGET_1"], self.rcp.vl["ACC_TARGET_2"]
    if not (target["STATE"] == 5 and position["PRESENT"]):
      return []
    # a new track for a new target or after a cycle without one; the radar's 6-bit TARGET_ID is reused
    if int(target["TARGET_ID"]) != self.target_id:
      self.target_id = int(target["TARGET_ID"])
      self.track_id += 1
    pt = RadarData.RadarPoint()
    pt.trackId = self.track_id
    pt.dRel = position["LONG_DIST"]
    pt.yRel = position["LAT_DIST"]
    pt.vRel = target["REL_SPEED"]
    pt.deprecated.aRel = pt.deprecated.yvRel = nan
    pt.deprecated.measured = True
    return [pt]
