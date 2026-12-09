from types import SimpleNamespace as NS

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, ToyotaFlags
from openpilot.starpilot.navigation.signal_turn_side import CONFIRM_FRAMES, SideTurn, side_room, supported


def model(left_line=-1.8, right_line=1.8, left_edge=-5.5, right_edge=5.5):
  lines = [NS(y=[left_line - 3.6]), NS(y=[left_line]), NS(y=[right_line]), NS(y=[right_line + 3.6])]
  return NS(laneLines=lines, roadEdges=[NS(y=[left_edge]), NS(y=[right_edge])])


def run(frame, frames=CONFIRM_FRAMES, v=11.0, a=-0.6, left=False, right=True, standstill=False):
  side = SideTurn()
  return [side.update(frame, v, a, left, right, standstill) for _ in range(frames)]


def test_only_non_hybrid_corolla():
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  assert supported(cp)
  cp.flags |= int(ToyotaFlags.HYBRID)
  assert not supported(cp)
  assert not supported(CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2))


def test_room_is_measured_on_the_signaled_side():
  frame = model(right_line=2.3, right_edge=3.2, left_line=-1.5, left_edge=-6.0)
  assert side_room(frame, 1) == 3.2 - 2.3
  assert side_room(frame, -1) == 6.0 - 1.5


def test_slowing_toward_a_side_with_no_lane_is_a_turn_after_confirm():
  results = run(model(right_line=2.3, right_edge=3.2))
  assert not any(results[:-1]) and results[-1]


def test_lane_on_signaled_side_speed_coasting_or_two_blinkers_is_not_a_turn():
  assert not any(run(model(right_edge=5.6)))
  assert not any(run(model(right_line=2.3, right_edge=3.2), v=15.0))
  assert not any(run(model(right_line=2.3, right_edge=3.2), a=-0.1))
  assert not any(run(model(right_line=2.3, right_edge=3.2), left=True))
  assert not any(run(model(right_line=2.3, right_edge=3.2), standstill=True))
  assert not any(run(model(right_line=float('nan'))))


def test_any_break_restarts_confirmation():
  side, tight = SideTurn(), model(right_line=2.3, right_edge=3.2)
  for _ in range(CONFIRM_FRAMES - 1):
    side.update(tight, 11.0, -0.6, False, True, False)
  assert not side.update(tight, 11.0, 0.0, False, True, False)
  assert not side.update(tight, 11.0, -0.6, False, True, False)
