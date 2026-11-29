def event_rules(cp) -> dict:
  if cp.brand == "gm":
    from openpilot.starpilot.car.gm.events import event_rules as gm_rules
    return gm_rules(cp)
  if cp.brand == "honda":
    from openpilot.starpilot.car.honda.events import event_rules as honda_rules
    return honda_rules(cp)
  if cp.brand == "leapmotor":
    from openpilot.starpilot.car.leapmotor.events import event_rules as leapmotor_rules
    return leapmotor_rules(cp)
  return {}


def unsupported_gear(cp, gear) -> bool:
  if cp.brand == "gm":
    from openpilot.starpilot.car.gm.events import unsupported_gear as gm_unsupported
    return gm_unsupported(cp, gear)
  if cp.brand == "subaru":
    from opendbc.car.structs import car
    from opendbc.car.subaru.values import CAR, FROGGER_ANGLE_SIBLINGS
    return cp.carFingerprint not in FROGGER_ANGLE_SIBLINGS | {CAR.SUBARU_LEGACY_2025} and gear == car.CarState.GearShifter.manumatic
  return False
