import math
from types import SimpleNamespace

import pytest
from opendbc.car import gen_empty_fingerprint
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR
from openpilot.starpilot.car.ford.stopped_lead import (APPROACH_MAX_DECEL, APPROACH_MAX_GAP, APPROACH_RAMP_END, FINISH_DECEL, FINISH_RELEASE_JERK,
                                                       FINISH_SPEED, FINISH_START, HANDOVER_APPLY_JERK, HANDOVER_BAND_DECEL, HANDOVER_GAP, HANDOVER_HOLD_SPEED, HANDOVER_MAX_DECEL,
                                                       HANDOVER_MIN_DECEL, HANDOVER_RELEASE_JERK, HANDOVER_SPEED, HOLD_MARGIN,
                                                       HOLD_RELEASE_LEAD_SPEED,
                                                       NUDGE_GAP, NUDGE_MAX_SPEED, NUDGE_MIN_BRAKE, NUDGE_WINDOW_NS, SOURCES,
                                                       RollingStoppedLead, StandstillStoppedLead, approach_decel, owner_for)
from openpilot.starpilot.tests.test_ford_release_long_preferences import StopApproachFrame, stopped_sample

STOP_DISTANCE = 5.5


def params(candidate):
  fp = gen_empty_fingerprint()
  fp[0][0x5A] = 8
  fp[2].update({0x3D6: 8, 0x186: 8})
  return CarInterface.get_params(candidate, fp, [], True, False, False)


def stopped_behind_lead(owner_cls=StandstillStoppedLead, d_rel=10.):
  owner, sm = owner_cls(STOP_DISTANCE), StopApproachFrame()
  sm['carState'].standstill, sm['carState'].vEgo = True, 0.
  sm['radarState'].leadOne.dRel = d_rel
  return owner, sm


def test_owner_is_lightning_hold_and_mache_unchanged():
  assert type(owner_for(params(CAR.FORD_F_150_LIGHTNING_MK1), STOP_DISTANCE)) is StandstillStoppedLead
  assert type(owner_for(params(CAR.FORD_MUSTANG_MACH_E_MK1), STOP_DISTANCE)) is RollingStoppedLead
  assert owner_for(params(CAR.FORD_F_150_MK14), STOP_DISTANCE) is None


def test_standstill_behind_a_close_stopped_lead_stays_stopped():
  owner, sm = stopped_behind_lead()
  assert stopped_sample(owner, sm, target=.3, stopping=False) == (0., True)
  assert stopped_sample(owner, sm, target=-.4, stopping=True) == (-.4, True)
  sm['carState'].standstill, sm['carState'].vEgo = False, .3
  assert stopped_sample(owner, sm, target=.3) == (0., True)


@pytest.mark.parametrize('defect', ['departing', 'far', 'offcenter', 'uncertain', 'absent', 'gas', 'brake'])
def test_hold_releases_for_departing_far_or_unqualified_leads_and_the_driver(defect):
  owner, sm = stopped_behind_lead()
  lead = sm['radarState'].leadOne
  if defect == 'departing':
    lead.vLead = .450001
  elif defect == 'far':
    lead.dRel = STOP_DISTANCE + HOLD_MARGIN + 1e-6
  elif defect == 'offcenter':
    lead.yRel = 1.750001
  elif defect == 'uncertain':
    lead.radar, lead.modelProb = False, .949999
  elif defect == 'absent':
    lead.present = False
  else:
    setattr(sm['carState'], defect + 'Pressed', True)
  assert stopped_sample(owner, sm, target=.3) == (.3, False)


def test_standstill_speed_noise_below_zero_keeps_the_hold():
  owner, sm = stopped_behind_lead()
  sm['carState'].vEgo = -1.1e-11
  assert stopped_sample(owner, sm, target=.1) == (0., True)


def test_held_stop_waits_for_a_creeping_lead_to_really_leave():
  owner, sm = stopped_behind_lead(d_rel=6.1)
  lead = sm['radarState'].leadOne
  lead.vLead = .3
  assert stopped_sample(owner, sm, target=.1) == (0., True)
  lead.vLead = HOLD_RELEASE_LEAD_SPEED
  assert stopped_sample(owner, sm, target=.1) == (0., True)
  lead.vLead = HOLD_RELEASE_LEAD_SPEED + 1e-6
  assert stopped_sample(owner, sm, target=.1) == (.1, False)
  lead.vLead = .5
  assert stopped_sample(owner, sm, target=.1) == (.1, False)


def released_nudge(owner_cls=StandstillStoppedLead, d_rel=4.5, v_lead=0., speed=.8, after_ns=500_000_000, nudge=True):
  from openpilot.starpilot.car.ford.stopped_lead import SOURCES
  owner, sm = owner_cls(STOP_DISTANCE, nudge=nudge), StopApproachFrame()
  sm['radarState'].leadOne.dRel, sm['radarState'].leadOne.vLead = d_rel, v_lead
  sm['carState'].vEgo, sm['carState'].gasPressed = speed, True
  stopped_sample(owner, sm)
  sm['carState'].gasPressed = False
  now = 1_000_000_000 + after_ns
  sm.logMonoTime = dict.fromkeys(SOURCES, now)
  return stopped_sample(owner, sm, now_ns=now, target=-.85)


def test_gas_nudge_behind_a_stopped_lead_brakes_only_for_the_room_left():
  target, stopping = released_nudge()
  assert target == pytest.approx(-NUDGE_MIN_BRAKE) and not stopping
  assert released_nudge(owner_cls=RollingStoppedLead)[0] == pytest.approx(-NUDGE_MIN_BRAKE)


def test_gas_nudge_softening_also_bounds_the_standstill_hold():
  target, stopping = released_nudge(speed=.4)
  assert target == pytest.approx(-NUDGE_MIN_BRAKE) and stopping


@pytest.mark.parametrize('case', ['expired', 'too close', 'lead moving', 'needs more', 'too fast', 'not enabled'])
def test_gas_nudge_softening_never_applies_outside_its_case(case):
  kwargs = {'expired': {'after_ns': NUDGE_WINDOW_NS + 1}, 'too close': {'d_rel': NUDGE_GAP - .1},
            'lead moving': {'v_lead': 1.}, 'needs more': {'speed': 2.5, 'd_rel': 4.},
            'too fast': {'speed': NUDGE_MAX_SPEED + .1}, 'not enabled': {'nudge': False}}[case]
  assert released_nudge(**kwargs)[0] == -.85


def test_mache_standstill_behavior_is_unchanged():
  owner, sm = stopped_behind_lead(RollingStoppedLead)
  assert stopped_sample(owner, sm, target=.3) == (.3, False)


def test_lightning_keeps_the_rolling_approach_cap():
  for cls in (RollingStoppedLead, StandstillStoppedLead):
    owner, sm = cls(STOP_DISTANCE), StopApproachFrame()
    assert stopped_sample(owner, sm) == (-.05, False)
    sm['carState'].vEgo = .4
    target, stopping = stopped_sample(owner, sm)
    assert target == pytest.approx(-.21272727272727274) and stopping


PLAN_DT = .05


def roll_to_stop(owner_cls=StandstillStoppedLead, speed=HANDOVER_SPEED, d_rel=8.4, target=-1.28, v_lead=0., change=None, trace=None):
  owner, sm = owner_cls(STOP_DISTANCE), StopApproachFrame()
  lead = sm['radarState'].leadOne
  lead.vLead = v_lead
  now, travelled, outs = 1_000_000_000, 0., []
  sm['carState'].vEgo, lead.dRel = 3., d_rel + 2.
  stopped_sample(owner, sm, target=target)
  while speed > .5 and len(outs) < 200:
    now += int(PLAN_DT * 1e9)
    sm.logMonoTime = dict.fromkeys(SOURCES, now)
    sm['carState'].vEgo, lead.dRel = speed, d_rel - travelled
    if change is not None:
      change(len(outs), sm)
    out, stopping = stopped_sample(owner, sm, now_ns=now, target=target)
    assert not stopping
    outs.append(out)
    if trace is not None:
      trace.append(speed)
    speed = max(speed + out * PLAN_DT, 0.)
    travelled += speed * PLAN_DT
  return outs, d_rel - travelled - speed ** 2 / (2 * -outs[-1])


def band_of(outs, speeds):
  return [out for out, speed in zip(outs, speeds, strict=True) if FINISH_START < speed <= HANDOVER_HOLD_SPEED]


def held(outs, speeds):
  band = band_of(outs, speeds)
  return band and all(b <= a + 1e-9 for a, b in zip(band, band[1:], strict=False))


def finished(outs, speeds):
  finish = [out for out, speed in zip(outs, speeds, strict=True) if speed <= FINISH_START]
  return finish and all(0. <= b - a <= FINISH_RELEASE_JERK * PLAN_DT + 1e-9 for a, b in zip(finish, finish[1:], strict=False))


def test_firm_lead_stop_holds_one_decel_through_the_friction_handover():
  speeds = []
  outs, gap = roll_to_stop(trace=speeds)
  steps = [b - a for a, b in zip(outs, outs[1:], strict=False)]
  assert all(-HANDOVER_APPLY_JERK * PLAN_DT - 1e-9 <= step <= HANDOVER_RELEASE_JERK * PLAN_DT + 1e-9 for step in steps)
  assert held(outs, speeds) and finished(outs, speeds)
  assert -HANDOVER_MAX_DECEL <= min(outs) and max(outs[1:]) <= -FINISH_DECEL
  assert HANDOVER_GAP - .3 < gap < HANDOVER_GAP + 1.


def test_moderate_planner_stop_eases_before_friction_then_holds():
  speeds = []
  outs, gap = roll_to_stop(d_rel=11.5, target=-.85, trace=speeds)
  assert held(outs, speeds) and finished(outs, speeds)
  assert all(out == pytest.approx(-FINISH_DECEL) for out, speed in zip(outs, speeds, strict=True) if speed <= FINISH_SPEED)
  assert HANDOVER_GAP - .5 < gap < HANDOVER_GAP + 1.


def test_a_late_firm_planner_stop_is_held_not_eased():
  speeds = []
  outs, gap = roll_to_stop(speed=HANDOVER_HOLD_SPEED - .2, d_rel=8.4, trace=speeds)
  assert held(outs, speeds) and finished(outs, speeds) and outs[0] == -1.28
  assert gap > HANDOVER_GAP


@pytest.mark.parametrize('case', ['gentle', 'fast', 'close', 'moving', 'far', 'emergency', 'mache'])
def test_handover_leaves_the_planner_alone_outside_a_firm_stopped_lead_stop(case):
  kwargs = {'gentle': {'speed': 2., 'd_rel': 11., 'target': -.59}, 'fast': {'speed': HANDOVER_SPEED + .1, 'target': -.3},
            'close': {'d_rel': HANDOVER_GAP + 1.}, 'moving': {'v_lead': .9},
            'far': {'d_rel': STOP_DISTANCE + HOLD_MARGIN + 1., 'target': -.9},
            'emergency': {'target': -2.5}, 'mache': {'owner_cls': RollingStoppedLead}}[case]
  outs, _ = roll_to_stop(**kwargs)
  assert all(out == kwargs.get('target', -1.28) for out in outs[:3])


def test_lead_closing_in_hands_the_stop_back_to_the_planner():
  def back_up(i, sm):
    if i == 6:
      sm['radarState'].leadOne.dRel = 3.5
  outs, _ = roll_to_stop(target=-1.5, change=back_up)
  assert outs[5] != -1.5 and outs[6] == -1.5


def approach(speed=10., d_rel=40., target=None, lead_one=None, v_lead=0., gain=1.):
  owner, sm = StandstillStoppedLead(STOP_DISTANCE), StopApproachFrame()
  lead = sm['radarState'].leadOne
  lead.vLead = v_lead
  if lead_one is not None:
    sm['radarState'].leadOne, sm['radarState'].leadTwo = SimpleNamespace(present=True, radar=True, modelProb=1., yRel=0., **lead_one), lead
  if target is None:
    target = -approach_decel(speed, d_rel - HANDOVER_GAP, max(-v_lead, 0.))
  now, travelled, outs, speeds = 1_000_000_000, 0., [], []
  while speed > .5 and len(outs) < 400:
    sm.logMonoTime = dict.fromkeys(SOURCES, now)
    sm['carState'].vEgo, lead.dRel = speed, d_rel - travelled
    if lead_one is not None:
      sm['radarState'].leadOne.dRel = lead_one['dRel'] - travelled
    out, _ = stopped_sample(owner, sm, now_ns=now, target=target)
    outs.append(out)
    speeds.append(speed)
    speed = max(speed + gain * out * PLAN_DT, 0.)
    travelled += (speed - v_lead * min(speed, 1.)) * PLAN_DT
    now += int(PLAN_DT * 1e9)
  return outs, speeds, d_rel - travelled - (1. - v_lead) * speed ** 2 / (2 * -gain * outs[-1]), target


def test_approach_decel_is_constant_when_gentle_and_firmer_above_the_band_when_not():
  assert approach_decel(2., 10.) == pytest.approx(.2)
  assert HANDOVER_BAND_DECEL < approach_decel(HANDOVER_HOLD_SPEED, HANDOVER_HOLD_SPEED ** 2 / (2 * HANDOVER_BAND_DECEL)) < HANDOVER_MAX_DECEL
  firm = approach_decel(10., 27.)
  assert HANDOVER_BAND_DECEL < 10. ** 2 / 54. < firm <= APPROACH_MAX_DECEL
  assert approach_decel(10., 35., .4) > approach_decel(10., 35.)
  assert approach_decel(10., 25.) == math.inf


@pytest.mark.parametrize('gain', [1., .9])
def test_regen_takes_the_stop_so_friction_blends_in_at_the_band_decel(gain):
  outs, speeds, gap, target = approach(gain=gain)
  assert outs[0] == target
  settled = [out for out, speed in zip(outs, speeds, strict=True) if FINISH_START < speed <= APPROACH_RAMP_END]
  assert max(settled) - min(settled) < 1e-9
  assert all(out == pytest.approx(-HANDOVER_BAND_DECEL, abs=.06) for out in band_of(outs, speeds))
  assert held(outs, speeds) and finished(outs, speeds)
  assert all(out == pytest.approx(-FINISH_DECEL) for out, speed in zip(outs, speeds, strict=True) if speed <= FINISH_SPEED)
  assert -APPROACH_MAX_DECEL <= min(outs) < -1.
  steps = [b - a for a, b in zip(outs, outs[1:], strict=False)]
  assert all(-HANDOVER_APPLY_JERK * PLAN_DT - 1e-9 <= step <= HANDOVER_RELEASE_JERK * PLAN_DT + 1e-9 for step in steps)
  assert HANDOVER_GAP - .3 < gap < HANDOVER_GAP + 1.


def test_radar_closing_on_a_stopped_lead_is_budgeted():
  outs, speeds, gap, _ = approach(v_lead=-.4)
  band = band_of(outs, speeds)
  assert max(band) - min(band) < .1 and finished(outs, speeds)
  assert gap == pytest.approx(HANDOVER_GAP, abs=.5)


@pytest.mark.parametrize('case', ['planner coasting', 'planner firmer', 'far', 'behind a moving lead', 'too much'])
def test_approach_leaves_the_planner_alone(case):
  kwargs = {'planner coasting': {'target': -.3}, 'planner firmer': {'target': -2.4},
            'far': {'speed': 11., 'd_rel': APPROACH_MAX_GAP + 10., 'target': -1.},
            'behind a moving lead': {'lead_one': {'dRel': 20., 'vLead': 5.}, 'target': -1.2},
            'too much': {'d_rel': 25., 'target': -2.2}}[case]
  outs, _, _, target = approach(**kwargs)
  assert all(out == target for out in outs[:10])
