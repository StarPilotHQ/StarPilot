"""Vehicle-state admission shared by the onroad camera inference producers."""

from opendbc.car.structs import car

from openpilot.starpilot.parked_evidence import DEVICE_TTL_NS

GearShifter = car.CarState.GearShifter
# GM reports the Bolt's paddle regen modes as manumatic.
FORWARD_GEARS = (GearShifter.drive, GearShifter.low, GearShifter.manumatic)
CAR_STATE_TTL_NS = 500_000_000


def vision_drive_ready(sm, now_ns: int) -> bool:
  for name in ("deviceState", "carState"):
    ttl_ns = DEVICE_TTL_NS if name == "deviceState" else CAR_STATE_TTL_NS
    stamp = int(sm.logMonoTime[name])
    receipt = int(float(sm.recv_time[name]) * 1e9)
    if (not sm.seen[name] or not sm.alive[name] or not sm.valid[name] or
        not 0 < stamp <= now_ns or not 0 < receipt <= now_ns or
        now_ns - stamp > ttl_ns or now_ns - receipt > ttl_ns):
      return False
  return (bool(sm["deviceState"].started) and bool(sm["carState"].canValid) and
          sm["carState"].gearShifter in FORWARD_GEARS)
