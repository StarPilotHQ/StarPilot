from types import SimpleNamespace as NS

import pytest

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR
from openpilot.cereal import log
from openpilot.starpilot.longitudinal.corolla_follow import CorollaFollow, FOLLOW_SECONDS, LIFT_MAX_ACCEL, highway_follow, supported

AGG = log.LongitudinalPersonality.aggressive
STD = log.LongitudinalPersonality.standard
REL = log.LongitudinalPersonality.relaxed
DT = 0.05


def _cp(car, long=True):
  cp = CarInterface.get_non_essential_params(car)
  cp.openpilotLongitudinalControl = long
  return cp


def lead(a=0.0, vrel=0.0, present=True, radar=True):
  return NS(present=present, radar=radar, aLeadK=a, aLeadTau=1.5, vRel=vrel, dRel=30.0, vLead=30.0 + vrel)


NONE = lead(present=False)


def settle(follow, personality, v, base, lead_=None, traffic=False, frames=200):
  out = None
  for _ in range(frames):
    out = follow.step(personality, traffic, v, base, DT, (lead_ or lead(), NONE))
  return out


def test_only_corolla_with_longitudinal_control():
  assert supported(_cp(CAR.TOYOTA_COROLLA_TSS2))
  assert not supported(_cp(CAR.TOYOTA_COROLLA_TSS2, long=False))
  assert not supported(_cp(CAR.TOYOTA_CAMRY_TSS2))


def test_highway_curve_and_floor():
  assert highway_follow(50 / 3.6) == pytest.approx(FOLLOW_SECONDS[0])
  assert highway_follow(130 / 3.6) == pytest.approx(FOLLOW_SECONDS[1])
  assert min(FOLLOW_SECONDS) >= 0.8


@pytest.mark.parametrize("personality", [STD, REL])
def test_other_personalities_untouched(personality):
  assert settle(CorollaFollow(), personality, 30.0, 1.45) is None


def test_traffic_mode_untouched():
  assert settle(CorollaFollow(), AGG, 30.0, 1.0, traffic=True) is None
  assert settle(CorollaFollow(), AGG, 30.0, 1.0, traffic=None) is None


def test_aggressive_gets_closer_on_highway_only():
  assert settle(CorollaFollow(), AGG, 50 / 3.6, 1.25) is None
  assert settle(CorollaFollow(), AGG, 110 / 3.6, 1.016) == pytest.approx(0.9)


def test_closer_user_setting_wins():
  assert settle(CorollaFollow(), AGG, 110 / 3.6, 0.5) is None


def test_tightens_slowly_and_releases_at_once():
  follow = CorollaFollow()
  first = follow.step(AGG, False, 30.0, 1.25, DT, (lead(), NONE))
  assert first == pytest.approx(1.25 - 0.25 * DT)
  settle(follow, AGG, 30.0, 1.25)
  assert follow.follow == pytest.approx(0.9)
  assert follow.step(AGG, False, 30.0, 1.25, DT, (lead(a=-1.5), NONE)) is None
  assert follow.follow is None
  assert follow.step(AGG, False, 30.0, 1.25, DT, (lead(vrel=-3.0), NONE)) is None
  assert follow.step(AGG, False, 30.0, 1.25, DT, (lead(a=float('nan')), NONE)) is None


def test_second_lead_braking_releases():
  follow = CorollaFollow()
  settle(follow, AGG, 30.0, 1.25)
  assert follow.step(AGG, False, 30.0, 1.25, DT, (lead(), lead(a=-1.5, vrel=-3.0))) is None
  assert follow.follow is None


def test_model_lift_only_for_steady_radar_lead():
  def lift(raw, mpc, **kw):
    args = dict(v_ego=30.0, leads=(lead(), NONE), steady_road=True, blocked=False)
    args.update(kw)
    return CorollaFollow.model_target(raw, raw, mpc, **args)
  assert lift(0.0, 0.2) == pytest.approx(0.2)
  assert lift(0.0, 1.0) == pytest.approx(LIFT_MAX_ACCEL)
  assert lift(0.0, -0.4) == 0.0
  assert lift(-0.5, 0.3) == -0.5
  assert lift(0.0, 0.3, blocked=True) == 0.0
  assert lift(0.0, 0.3, steady_road=False) == 0.0
  assert lift(0.0, 0.3, v_ego=10.0) == 0.0
  assert lift(0.0, 0.3, leads=(lead(radar=False), NONE)) == 0.0
  assert lift(0.0, 0.3, leads=(NONE, NONE)) == 0.0
  assert lift(0.0, 0.3, leads=(lead(a=-0.8), NONE)) == 0.0
  assert lift(0.0, 0.3, leads=(lead(vrel=-1.5), NONE)) == 0.0
  assert lift(0.0, 0.3, leads=(lead(), lead(a=-1.5))) == 0.0


def test_lift_gates_on_raw_model_braking():
  assert CorollaFollow.model_target(-0.2, -0.4, 0.3, v_ego=30.0, leads=(lead(), NONE), steady_road=True, blocked=False) == -0.2


def test_no_lead_or_bad_lead_does_not_tighten():
  follow = CorollaFollow()
  assert follow.step(AGG, False, 30.0, 1.25, DT, (NONE, NONE)) is None
  assert follow.follow is None
  bad = lead()
  bad.aLeadTau = float('nan')
  assert follow.step(AGG, False, 30.0, 1.25, DT, (bad, NONE)) is None
  bad.aLeadTau = None
  assert follow.step(AGG, False, 30.0, 1.25, DT, (bad, NONE)) is None


def test_mpc_keeps_failed_status_after_reset():
  from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalMpc

  class Failing:
    def __init__(self, solver):
      self.solver = solver

    def solve(self):
      return 4

    def __getattr__(self, name):
      return getattr(self.solver, name)

  mpc = LongitudinalMpc()
  mpc.solver = Failing(mpc.solver)
  mpc.run()
  assert mpc.solution_status == 0
  assert mpc.last_solution_status == 4
