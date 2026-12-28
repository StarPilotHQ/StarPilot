import pytest
from types import SimpleNamespace

from openpilot.selfdrive.controls.lib import volvo_stop_braking as sb


def test_cem_stop_or_force_stop_episode():
  assert sb.stop_braking_requested(True, True, 'cem_stop', False, 0)
  assert sb.stop_braking_requested(False, False, '', True, 123)
  assert not sb.stop_braking_requested(True, True, 'curve', False, 0)  # experimental for another reason
  assert not sb.stop_braking_requested(True, False, 'cem_stop', False, 0)  # not (or no longer) experimental
  assert not sb.stop_braking_requested(False, True, 'cem_stop', False, 0)  # stale
  assert not sb.stop_braking_requested(False, False, '', False, 123)  # stale episode
  assert not sb.stop_braking_requested(True, False, '', True, 0)


class SM(dict):
  def __init__(self, now, ages, cem, episode):
    super().__init__(slcState=SimpleNamespace(conditionalMode=cem),
                     starpilotLongitudinalPlan=SimpleNamespace(forceStopEpisodeMonoTime=episode))
    self.seen = dict.fromkeys(self, True)
    self.valid = dict.fromkeys(self, True)
    self.logMonoTime = {k: now - ages.get(k, 0) for k in self}


def test_from_sm_freshness():
  now = 10_000_000_000
  cem = SimpleNamespace(experimental=True, reason='cem_stop')
  assert sb.from_sm(SM(now, {}, cem, 0), now)
  assert not sb.from_sm(SM(now, {'slcState': sb.FRESH_NS + 1}, cem, 0), now)
  idle = SimpleNamespace(experimental=False, reason='no_trigger')
  assert sb.from_sm(SM(now, {}, idle, 5), now)
  assert not sb.from_sm(SM(now, {'starpilotLongitudinalPlan': sb.FRESH_NS + 1}, idle, 5), now)
  assert not sb.from_sm({}, now)  # nothing to read: never brakes


def test_stop_decel_from_the_model_horizon():
  # route 0000002e stop 2: 47 km/h, horizon 92 m: the driver stopped at about 1.07 m/s^2 steady; less the ~13 m covered
  # before the brakes build, 1.33
  assert abs(sb.stop_decel(47 / 3.6, 92.) - 1.33) < 0.01
  assert sb.stop_decel(13., None) == 0. and sb.stop_decel(0., 50.) == 0.
  assert sb.stop_decel(5., 10.) == 25. / (2 * sb.MIN_STOP_DISTANCE_M)  # never closer than 5 m


def test_stop_decel_holds_through_a_missing_horizon():
  d = sb.StopDecel()
  assert d.update(0, True, 13., 92.) > 1.
  held = d.update(500_000_000, True, 12., None)
  assert held > 1.  # kept within a second
  assert d.update(1_100_000_000, True, 11., None) == 0.  # then gone
  assert d.update(1_200_000_000, False, 11., 50.) == 0.  # never outside a stop


def test_plan_accel_ahead():
  t = [0., 0.5, 1.0, 1.5, 2.0, 2.5]
  assert sb.plan_accel_ahead([0., 0., -0.2, -0.6, -0.9, -1.2], t) == -0.9  # lowest within 0.5-2 s
  assert sb.plan_accel_ahead([], t) == 0.



def test_closing_lead():
  # route 00000035 at 67.8 s: 76 m out, closing at 13.6 m/s, the plan slowing as "cruise"
  assert sb.closing_lead(True, -13.6, -0.66)
  assert not sb.closing_lead(True, -1.0, -0.66)  # an ordinary follow: the plan's source decides
  assert not sb.closing_lead(True, -13.6, 0.2)  # the plan doesn't slow
  assert not sb.closing_lead(False, -13.6, -0.66)



def test_stopped_lead_decel():
  # route 00000035 at 135.8 s (FSM stopped and held): 25 km/h, already below the approach speed -> 0, the FSM's
  assert sb.stopped_lead_decel(True, 32., 25 / 3.6, -25 / 3.6) == 0.
  # 50 km/h, a stopped car 100 m out: (13.9^2 - 8.3^2) / 2 (100 - 35 - 13.9) = 1.21
  assert abs(sb.stopped_lead_decel(True, 100., 50 / 3.6, -50 / 3.6) - 1.21) < 0.01
  assert sb.stopped_lead_decel(True, 100., 50 / 3.6, -5.) == 0.  # the lead moves at 8.9 m/s: not stopped
  assert sb.stopped_lead_decel(False, 100., 50 / 3.6, -50 / 3.6) == 0.


def test_full_stop_aims_5_m_closer():
  # routes 00000040-42: with OP full stop the car stopped 4-5 m short of the line
  v, horizon = 30 / 3.6, 60.
  handoff = sb.stop_decel(v, horizon)
  full = sb.stop_decel(v, horizon, sb.FULL_STOP_MARGIN_M)
  assert full < handoff
  d = sb.StopDecel()
  assert d.update(1, True, v, horizon, full_stop=True) == pytest.approx(full)
  assert d.update(2, True, v, horizon) == pytest.approx(handoff)


def _commit(sd, horizons, v, dt_ns=10_000_000, t0=0):
  out = []
  for i, h in enumerate(horizons):
    out.append(sd.update(t0 + i * dt_ns, True, v, h, full_stop=True))
  return out


def test_commit_below_15_only_shrinks():
  # route 7b at 512 s: the horizon receded 22 -> 43 m at 5 km/h while the line stayed put
  sd = sb.StopDecel()
  v = 5. / 3.6
  first = _commit(sd, [30.], v)[0]
  d0 = sd.commit_m
  assert abs(d0 - (30. - sb.FULL_STOP_MARGIN_M - v * sb.COMMIT_BRAKE_DELAY_S)) < 1e-6
  later = _commit(sd, [43.] * 100, v, t0=10_000_000)[-1]  # 1 s at 5 km/h, the horizon receding
  assert sd.commit_m < d0 - 1.3 and later >= first and later >= sb.COMMIT_FLOOR


def test_commit_follows_a_nearer_horizon():
  sd = sb.StopDecel()
  _commit(sd, [30.], 3.)
  _commit(sd, [15.], 3., t0=10_000_000)
  assert sd.commit_m <= 15. - sb.FULL_STOP_MARGIN_M - 3. * sb.COMMIT_BRAKE_DELAY_S


def test_commit_floor_and_cap():
  sd = sb.StopDecel()
  assert _commit(sd, [200.], 1.)[0] == sb.COMMIT_FLOOR  # far away: at least the floor
  sd = sb.StopDecel()
  assert _commit(sd, [7.5], 4.)[0] == sb.COMMIT_MAX  # nearly there: capped


def test_no_commit_above_15_without_full_stop_or_after_the_stop():
  sd = sb.StopDecel()
  sd.update(0, True, 20. / 3.6, 40., full_stop=True)
  assert sd.commit_m is None
  sd.update(0, True, 10. / 3.6, 40., full_stop=False)
  assert sd.commit_m is None
  sd.update(0, True, 10. / 3.6, 40., full_stop=True)
  assert sd.commit_m is not None
  sd.update(10_000_000, False, 10. / 3.6, 40., full_stop=True)
  assert sd.commit_m is None and sd.value == 0.


def test_commit_without_a_horizon_starts_from_the_last_decel():
  sd = sb.StopDecel()
  sd.update(0, True, 20. / 3.6, 40., full_stop=True)
  v = 14. / 3.6
  sd.update(10_000_000, True, v, None, full_stop=True)
  assert sd.commit_m is not None and sd.commit_m > 0.


# Handoff 0.49 G1 / 0.50 (routes 9a/9b): OP stopped 4.5 m before the line the driver stops at
def test_stop_targets_after_routes_9a_9b():
  assert sb.FULL_STOP_MARGIN_M == 5.0
  assert sb.SIGNAL_SETBACK_M == 6.0
  assert sb.COMMIT_BRAKE_DELAY_S == 0.3
  assert sb.BRAKE_DELAY_S == 1.0  # the onset's delay (the brake module from cruising) is unchanged


def test_signal_decel_is_capped():
  # 9a at 114.6 s: 28.5 km/h, the mapped node 21.5 m ahead -> the 5 m floor asked 5.6 m/s^2
  assert sb.signal_stop_decel(28.5 / 3.6, 21.5) == sb.SIGNAL_DECEL_MAX == 2.0
  assert sb.signal_stop_decel(50 / 3.6, 120.) < 2.0  # far out: unchanged by the cap


def test_commit_room_uses_the_short_delay():
  # 9a S2 at 195.0 s: 12 km/h, horizon 10.7 m. The old 6 m + 1.0 s left 1.3 m (capped at 2.0); 5 m + 0.3 s leave 4.7 m
  sd = sb.StopDecel()
  v = 12. / 3.6
  _commit(sd, [10.7], v)
  assert sd.commit_m == pytest.approx(10.7 - 5.0 - v * 0.3)
  assert sd.value < sb.COMMIT_MAX


def test_signal_target_moves_2_m_nearer_the_node():
  # the same approach (30 km/h, the node 40 m ahead) asks for a gentler stop that ends 2 m nearer the node (8 -> 6 m)
  v = 30. / 3.6
  d = sb.signal_stop_decel(v, 40.)
  assert v ** 2 / (2 * d) == pytest.approx(40. - 6. - v * 1.0)


@pytest.mark.parametrize('model_stop, planner_stop, valid, blocked', [
  (False, False, True, False), (True, False, True, True), (False, True, True, True), (False, False, False, True),
])
def test_v40_card_plan(monkeypatch, model_stop, planner_stop, valid, blocked):
  from openpilot.cereal import messaging
  from openpilot.common.prefix import OpenpilotPrefix
  import time

  with OpenpilotPrefix():
    inputs = sb.V40PlanInput()
    sm = inputs.sm
    monkeypatch.setattr(sm, 'update', lambda timeout: None)
    for tick in range(25):
      plan = messaging.new_message('longitudinalPlan', valid=True)
      plan.longitudinalPlan.aTarget = -1.25
      plan.longitudinalPlan.longitudinalPlanSource = 'lead0'
      plan.longitudinalPlan.shouldStop = planner_stop
      model = messaging.new_message('modelV2', valid=valid)
      model.modelV2.action.shouldStop = model_stop
      sm.update_msgs(10. + tick * .05, [plan.as_reader(), model.as_reader()])
    result = inputs.update(time.monotonic_ns(), 10., -1.)
    assert result.resume_blocked == blocked
    assert result.lead_braking and result.plan_accel == -1.25
