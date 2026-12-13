#!/usr/bin/env python3
from opendbc.can import CANParser
from opendbc.car import Bus, structs
from opendbc.car.carlog import carlog
from opendbc.car.interfaces import RadarInterfaceBase
from opendbc.car.chrysler.values import DBC, WK2_2019
from opendbc.car.chrysler.wk2_radar import RADAR_BUS, Wk2RadarTracker

RADAR_MSGS_C = list(range(0x2c2, 0x2d4+2, 2))  # c_ messages 706,...,724
RADAR_MSGS_D = list(range(0x2a2, 0x2b4+2, 2))  # d_ messages
LAST_MSG = max(RADAR_MSGS_C + RADAR_MSGS_D)
NUMBER_MSGS = len(RADAR_MSGS_C) + len(RADAR_MSGS_D)
WK2_MAX_STEP_GAP_FRAMES = 20  # 200 ms of the 100 Hz card loop, five 25 Hz radar cycles


def _create_radar_can_parser(car_fingerprint):
  if Bus.radar not in DBC[car_fingerprint]:
    return None

  msg_n = len(RADAR_MSGS_C)
  # list of [(signal name, message name or number), (...)]
  # [('RADAR_STATE', 1024),
  #  ('LONG_DIST', 1072),
  #  ('LONG_DIST', 1073),
  #  ('LONG_DIST', 1074),
  #  ('LONG_DIST', 1075),

  messages = list(zip(RADAR_MSGS_C +
                      RADAR_MSGS_D,
                      [20] * msg_n +  # 20Hz (0.05s)
                      [20] * msg_n, strict=True))  # 20Hz (0.05s)

  return CANParser(DBC[car_fingerprint][Bus.radar], messages, 1)


def _address_to_track(address):
  if address in RADAR_MSGS_C:
    return (address - RADAR_MSGS_C[0]) // 2
  if address in RADAR_MSGS_D:
    return (address - RADAR_MSGS_D[0]) // 2
  raise ValueError("radar received unexpected address %d" % address)


class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP):
    super().__init__(CP)
    self.rcp = _create_radar_can_parser(CP.carFingerprint)
    self.updated_messages = set()
    self.trigger_msg = LAST_MSG
    # WK2 2019 alpha long only: raw decode + phantom filter, see wk2_radar.py.
    self.wk2 = Wk2RadarTracker() if CP.carFingerprint in WK2_2019 and not CP.radarUnavailable else None
    self.wk2_confirmed = []
    self.wk2_radar_valid = True
    self.wk2_last_step_frame = 0

  def update(self, can_strings):
    if self.rcp is None or self.CP.radarUnavailable:
      return super().update(None)

    vls = self.rcp.update(can_strings)
    self.updated_messages.update(vls)

    if self.wk2 is not None:
      return self._update_wk2(can_strings)

    if self.trigger_msg not in self.updated_messages:
      return None

    ret = structs.RadarData()
    if not self.rcp.can_valid:
      ret.errors.canError = True

    for ii in self.updated_messages:  # ii should be the message ID as a number
      cpt = self.rcp.vl[ii]
      trackId = _address_to_track(ii)

      if trackId not in self.pts:
        self.pts[trackId] = structs.RadarData.RadarPoint()
        self.pts[trackId].trackId = trackId

      if 'LONG_DIST' in cpt:  # c_* message
        self.pts[trackId].dRel = cpt['LONG_DIST']  # from front of car
        # our lat_dist is positive to the right in car's frame.
        # LAT_DIST is right-positive, yRel is left-positive
        self.pts[trackId].yRel = -cpt['LAT_DIST']  # in car frame's y axis, left is positive
      else:  # d_* message
        self.pts[trackId].vRel = cpt['REL_SPEED']

    # We want a list, not a dictionary. Filter out LONG_DIST==0 because that means it's not valid.
    ret.points = [x for x in self.pts.values() if x.dRel != 0]

    self.updated_messages.clear()
    return ret

  def _update_wk2(self, can_strings):
    # The radar cycles at 25 Hz (one cycle ends with the last c_ frame) and every cycle feeds
    # the tracker, but radarTracks is declared as a 20 Hz service. Publish the latest
    # confirmed tracks every 5th call of the 100 Hz card loop, like RadarInterfaceBase.
    self.frame += 1
    for nanos, frames in can_strings:
      for address, dat, src in frames:
        if src != RADAR_BUS:
          continue
        self.wk2.add_frame(address, dat)
        if address == self.trigger_msg:
          self.wk2_confirmed = self.wk2.step(nanos * 1e-9)
          self.wk2_last_step_frame = self.frame
    self.updated_messages.clear()

    if self.frame % 5 != 0:
      return None
    ret = structs.RadarData()
    # Without a completed radar cycle the last confirmed tracks are stale; never republish them.
    if self.frame - self.wk2_last_step_frame > WK2_MAX_STEP_GAP_FRAMES:
      self.wk2_confirmed = []
    # WK2 radar only refines vision leads. When its bus is unusable, drop it (vision-only leads)
    # instead of reporting canError, which would raise radarFault and invalidate radarState.
    if self.rcp.can_valid != self.wk2_radar_valid:
      self.wk2_radar_valid = self.rcp.can_valid
      carlog.warning(f"wk2 radar {'usable' if self.wk2_radar_valid else 'unusable, ignoring radar tracks'}")
    if not self.wk2_radar_valid:
      self.wk2.reset()
      self.wk2_confirmed = []
      return ret
    points = []
    for trk in self.wk2_confirmed:
      pt = structs.RadarData.RadarPoint()
      pt.trackId = trk.track_id
      pt.dRel = trk.meas.d_rel
      pt.yRel = trk.meas.y_rel
      pt.vRel = trk.meas.v_rel
      points.append(pt)
    ret.points = points
    return ret
