"""Only normal gateway MQB auto/manual/direct OP-long; native DEBUG grant is independent of lateral intent."""
from opendbc.car import structs
from opendbc.car.volkswagen.stock_aol import _qualified

WORDS = frozenset((9, 25, 41, 0x49, 0x59, 0x69))


def qualified(cp, *, marked_only=False):
  try:
    return bool(_qualified(cp, marked_only=marked_only, longitudinal=True))
  except (AttributeError, TypeError, ValueError, OverflowError, IndexError):
    return False


def mqb_long_owns_cruise(cp, cs, cc):
  # TSK reports the engine following our ACC_06 even when factory cruise is not the controller.
  return (qualified(cp) and cs.canValid and not cs.canTimeout and not cs.accFaulted and
          cs.cruiseState.available and cs.cruiseState.enabled and not cs.cruiseState.nonAdaptive and
          cc.enabled and cc.longActive and not cc.cruiseControl.override and
          not cs.gasPressed and not cs.brakePressed and not cs.regenBraking and not cs.parkingBrake and
          not any(b.pressed and b.type == structs.CarState.ButtonEvent.Type.cancel for b in cs.buttonEvents))
