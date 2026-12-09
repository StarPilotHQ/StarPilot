"""Brake-only continuation for the documented Prius low-speed radar dropout."""

from opendbc.car.toyota import prius_advert_filter
from opendbc.car.toyota.values import CAR

STATUS_MAX_AGE_NS = 150_000_000
LEAD_MAX_AGE_NS = 400_000_000
ENTRY_SPEED = 0.4
HOLD_SPEED = 0.6
RADAR_VERSION = b'8821F4702100\x00\x00\x00\x00'


def supported(cp):
  return (cp.carFingerprint == CAR.TOYOTA_PRIUS and cp.openpilotLongitudinalControl and
          not cp.radarUnavailable and len(cp.safetyConfigs) == 1 and
          cp.safetyConfigs[0].safetyParam == prius_advert_filter.LONG_WORD and prius_advert_filter.configured(cp) and
          any(fw.ecu == 'fwdRadar' and fw.bus == 0 and not fw.logging and bytes(fw.fwVersion) == RADAR_VERSION
              for fw in cp.carFw))


class RadarStopHold:
  def __init__(self):
    self.lead_ns = 0
    self.latched = False

  def observe(self, *, cs, cc, radar, tracks, now_ns, control_current):
    status = radar.vl['STATUS_MSG']
    status_ns = radar.ts_nanos['STATUS_MSG']['RADAR_STATUS']
    speed = max(abs(cs.vEgo), abs(cs.vEgoRaw))
    radar_current = 0 < status_ns <= now_ns and now_ns - status_ns <= STATUS_MAX_AGE_NS and radar.can_valid
    clear = radar_current and status['RADAR_PRE_FAULT'] == 0 and status['INVALID_COUNTER'] < 1358
    no_points = clear and status['RADAR_STATUS'] == 0

    engaged = cs.cruiseState.enabled and cc.enabled
    allowed = (engaged and cc.longActive and control_current and not cc.cruiseControl.cancel and
               cs.canValid and not cs.canTimeout and cs.cruiseState.available and not cs.accFaulted and
               not cs.stockAeb and not cs.steerFaultTemporary and not cs.steerFaultPermanent and
               not cs.brakePressed and not cs.gasPressed and not cs.doorOpen and
               not cs.seatbeltUnlatched and cs.gearShifter == 'drive')

    if not engaged:
      self.latched = False
    if not allowed:
      self.lead_ns = 0
      return False

    if not self.latched:
      if clear and status['RADAR_STATUS'] == 1 and tracks is not None and any(
          0 < p.dRel < 8 and abs(p.yRel) < 1.5 and abs(p.vRel + cs.vEgo) < 0.7 for p in tracks.points):
        self.lead_ns = now_ns
      self.latched = bool(no_points and speed <= ENTRY_SPEED and cc.actuators.accel < 0 and
                          0 < self.lead_ns <= status_ns and status_ns - self.lead_ns <= LEAD_MAX_AGE_NS)
    return bool(self.latched and speed <= HOLD_SPEED and clear and status['RADAR_STATUS'] in (0, 1))
