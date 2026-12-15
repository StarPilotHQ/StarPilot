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
    self.updated_messages = set()
    self.cycle = None
    self.last_record_t = None
    self.fault_cycles = 0

  def _consume_repeat(self):
    if not TARGET_ADDRS <= self.updated_messages or not self.rcp.ts_nanos["ACC_TARGET_3"]["TIMESTAMP"]:
      return None

    vl = self.rcp.vl
    if not (vl["ACC_TARGET_1"]["COUNTER"] == vl["ACC_TARGET_2"]["COUNTER"] == vl["ACC_TARGET_3"]["COUNTER"]):
      return None

    # The 4-bit counter wraps every 320 ms. Reject matches across a long gap.
    timestamps = [self.rcp.ts_nanos[addr]["COUNTER"] for addr in TARGET_ADDRS]
    if max(timestamps) - min(timestamps) >= 100_000_000:
      return None

    self.updated_messages.clear()  # consume repeats even if the cycle was already published
    return vl["ACC_TARGET_3"]["TIMESTAMP"]

  def update(self, can_strings):
    self.frame += 1
    packets = [(nanos, [(addr, dat, src) for addr, dat, src in frames if addr not in TARGET_ADDRS or len(dat) == 8]) for nanos, frames in can_strings]
    updated = self.rcp.update(packets)
    self.updated_messages.update(updated)
    if 0x196 in updated:
      # RADAR_FAULT is held while the radar declares itself blocked, and set on one cycle at power-up
      self.fault_cycles = self.fault_cycles + 1 if self.rcp.vl["EVENT_STATE"]["RADAR_FAULT"] else 0

    t = can_strings[-1][0] * 1e-9 if can_strings else None
    cycle = self._consume_repeat()
    if cycle is None or cycle == self.cycle:
      # Keep card publishing through startup or a stopped cycle clock, without erasing healthy tracks between scans.
      if t is None or self.frame % 5 != 0 or (self.last_record_t is not None and t - self.last_record_t <= 0.5):
        return None
      ret = RadarData()
      ret.errors.radarUnavailableTemporary = self.last_record_t is not None
      self.pts.clear()
      return ret

    self.cycle = cycle
    self.last_record_t = t
    target, position = self.rcp.vl["ACC_TARGET_1"], self.rcp.vl["ACC_TARGET_2"]
    ret = RadarData()
    if not self.rcp.can_valid:
      ret.errors.canError = True
    elif self.fault_cycles >= 2:
      ret.errors.radarUnavailableTemporary = True
    elif target["STATE"] == 5 and position["PRESENT"]:
      # The radar reuses TARGET_ID. Start a new track on a switch or after a gap.
      target_id = int(target["TARGET_ID"])
      if target_id not in self.pts:
        pt = RadarData.RadarPoint(trackId=self.track_id, deprecated={"aRel": nan, "yvRel": nan, "measured": True})
        self.pts = {target_id: pt}
        self.track_id += 1
      pt = self.pts[target_id]
      pt.dRel = position["LONG_DIST"]
      pt.yRel = position["LAT_DIST"]
      pt.vRel = target["REL_SPEED"]
      ret.points = [pt]
      return ret

    self.pts.clear()
    return ret
