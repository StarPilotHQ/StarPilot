"""Only normal gateway MQB auto/manual/direct OP-long; native DEBUG grant is independent of lateral intent."""
from opendbc.car.volkswagen.stock_aol import GATEWAY_LONG, _qualified, safety_config

WORDS = frozenset((9, 25, 41, 0x49, 0x59, 0x69))


def qualified(cp, *, marked_only=False):
  try:
    return bool(_qualified(cp, marked_only=marked_only, longitudinal=True))
  except (AttributeError, TypeError, ValueError, OverflowError, IndexError):
    return False


def configure_gateway_long(cp):
  if qualified(cp):
    safety_config(cp).safetyParam |= GATEWAY_LONG
