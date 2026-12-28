"""Chill: hold the set speed and follow the lead without the End to End acceleration target."""

from openpilot.starpilot.saved_source import read_saved

KEY = "ChillMode"
DESCRIPTION = ("Holds your set speed and follows the lead. Does not stop for traffic lights or stop signs. " +
               "While engaged below 30 km/h (19 mph), End to End stays on until you speed up or disengage.")
MIN_SWITCH_SPEED = 30 / 3.6  # m/s


def chill_selected(params) -> bool:
  return read_saved(params, KEY, 8) == (b"1", True)


def leaving_end_to_end_blocked(*, end_to_end: bool, engaged: bool, v_ego: float) -> bool:
  # End to End may be stopping, or holding the car, for a light. Leaving it there would let the car set off.
  return end_to_end and engaged and v_ego < MIN_SWITCH_SPEED
