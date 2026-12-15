def event_rules(cp) -> dict:
  if cp.brand == "ford" and cp.openpilotLongitudinalControl and cp.pcmCruise:
    from opendbc.car.ford.values import CAR
    if cp.carFingerprint == CAR.FORD_ESCAPE_MK4_5:
      from openpilot.cereal import log
      from openpilot.selfdrive.selfdrived.events import ET, NoEntryAlert
      # The Escape can report movement before the next brake-release frame.
      # Require a fresh cruise engagement after release so Panda keeps its veto.
      return {log.OnroadEvent.EventName.preEnableStandstill: {ET.NO_ENTRY: NoEntryAlert("Release Brake, Then Set Cruise")}}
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


def unsupported_gear(cp, gear, *, regen_braking=False) -> bool:
  if cp.brand == "gm":
    from openpilot.starpilot.car.gm.events import unsupported_gear as gm_unsupported
    return gm_unsupported(cp, gear, regen_braking=regen_braking)
  if cp.brand == "subaru":
    from opendbc.car.structs import car
    from opendbc.car.subaru.values import CAR, FROGGER_ANGLE_SIBLINGS
    return cp.carFingerprint not in FROGGER_ANGLE_SIBLINGS | {CAR.SUBARU_LEGACY_2025} and gear == car.CarState.GearShifter.manumatic
  return False
