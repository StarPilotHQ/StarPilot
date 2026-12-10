"""Use the factory gap as StarPilot's personality on Toyota SecOC long."""

from opendbc.car import Bus
from opendbc.car.toyota.values import CAR, DBC, ToyotaFlags
from openpilot.starpilot.saved_source import read_saved

KEY = "ToyotaDashDistanceSync"
CARS = frozenset(car for car in CAR if car.config.flags & ToyotaFlags.SECOC and DBC[car][Bus.pt] == "toyota_secoc_pt_generated")
MAX_GAP_AGE_NS = 300_000_000


def supported(cp):
  return bool(cp is not None and cp.brand == 'toyota' and cp.carFingerprint in CARS and cp.flags & ToyotaFlags.SECOC and
              cp.pcmCruise and cp.openpilotLongitudinalControl and not (cp.notCar or cp.passive or cp.dashcamOnly))


def enabled(cp, params):
  return supported(cp) and read_saved(params, KEY, 8) == (b"1", True)


def observed_gap(ci, cs):
  if not (cs.canValid and not cs.canTimeout and cs.cruiseState.available and not cs.accFaulted):
    return 0
  parser = ci.can_parsers[Bus.pt]
  stamp = parser.ts_nanos["PCM_CRUISE_2"]["PCM_FOLLOW_DISTANCE"]
  value = ci.CS.pcm_follow_distance
  return int(value) if value in (1, 2, 3) and 0 < stamp and 0 <= parser._last_update_nanos - stamp <= MAX_GAP_AGE_NS else 0


def admitted_personality(sm, car_state_ns, now_ns):
  if not (0 < car_state_ns <= now_ns <= car_state_ns + MAX_GAP_AGE_NS and sm.valid['starpilotCarState']):
    return None
  companion = sm['starpilotCarState']
  if (companion.sourceCarStateMonoTime == car_state_ns == sm.logMonoTime['starpilotCarState'] and
      companion.toyotaDashGap in (1, 2, 3)):
    return 3 - int(companion.toyotaDashGap)
  return None
