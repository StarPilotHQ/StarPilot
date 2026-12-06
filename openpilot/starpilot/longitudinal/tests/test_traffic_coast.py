from types import SimpleNamespace as NS

from opendbc.car.toyota.values import CAR
from openpilot.starpilot.longitudinal.traffic_coast import (
  COAST_ACCEL, LIFT_LIMIT, TrafficCoast, hard_stop_clear, required_decel, supported,
)


def step(policy, target, frames=40, **kw):
  args = {'active': True, 'leads': ((True, 12.0, 3.5, -0.4),), 'v_ego': 4.5, 'mpc_target': target, 'model_target': target, 'cruise_target': 1.0}
  args.update(kw)
  out = target
  for _ in range(frames):
    out = policy.update(target, **args)
  return out


def _cp(**kwargs):
  return NS(brand='toyota', passive=False, dashcamOnly=False, notCar=False, **kwargs)


def test_only_corolla_with_longitudinal_control():
  assert supported(_cp(carFingerprint=CAR.TOYOTA_COROLLA_TSS2, openpilotLongitudinalControl=True))
  assert not supported(_cp(carFingerprint=CAR.TOYOTA_COROLLA_TSS2, openpilotLongitudinalControl=False))
  assert not supported(_cp(carFingerprint=CAR.TOYOTA_CAMRY_TSS2, openpilotLongitudinalControl=True))


def test_coasts_when_gap_absorbs_a_gentle_lead_slowdown():
  assert required_decel(12.0, 4.5, 3.5, -0.4) < 0.8
  assert step(TrafficCoast(), -0.5) == COAST_ACCEL


def test_fades_in_rather_than_stepping():
  policy = TrafficCoast()
  first = step(policy, -0.6, frames=1)
  assert -0.6 < first < COAST_ACCEL


def test_brakes_when_coasting_would_need_firm_braking_later():
  policy = TrafficCoast()
  assert step(policy, -0.8, leads=((True, 7.0, 0.5, -1.5),), v_ego=5.0) == -0.8


def test_never_lifts_hard_braking_or_inactive_frames():
  assert step(TrafficCoast(), LIFT_LIMIT - 0.1) == LIFT_LIMIT - 0.1
  assert step(TrafficCoast(), -0.5, active=False) == -0.5


def test_respects_model_braking_for_something_beyond_the_lead():
  assert step(TrafficCoast(), -0.9, mpc_target=-0.2, model_target=-0.9) == -0.9


def test_needs_a_lead_and_room_for_a_hard_stop():
  assert step(TrafficCoast(), -0.5, leads=((False, 0.0, 0.0, 0.0),)) == -0.5
  assert not hard_stop_clear(10.0, 15.0, 15.0)
  assert step(TrafficCoast(), -0.5, leads=((True, 10.0, 15.0, 0.0),), v_ego=15.0) == -0.5


def test_any_tracked_lead_can_veto():
  leads = ((True, 30.0, 4.0, 0.0), (True, 6.0, 1.0, -1.0))
  assert step(TrafficCoast(), -0.5, leads=leads) == -0.5


def test_releases_quickly_when_lead_brakes():
  policy = TrafficCoast()
  assert step(policy, -0.5) == COAST_ACCEL
  out = step(policy, -1.0, frames=5, leads=((True, 7.0, 0.5, -2.0),))
  assert out == -1.0


def test_never_above_cruise_target():
  assert step(TrafficCoast(), -0.5, cruise_target=-0.4) == -0.4


def test_planner_wires_policy_only_for_corolla():
  from openpilot.selfdrive.controls.lib import longitudinal_planner as lp
  assert lp.traffic_coast_supported is supported
