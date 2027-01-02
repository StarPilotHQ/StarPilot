from types import SimpleNamespace

from openpilot.starpilot.lateral.turn_unlock import TurnUnlock, CRAWL_SPEED


def test_first_valid_sample_unlocks_and_subsequent_speed_does_not_revoke():
  turn = TurnUnlock()
  cs = SimpleNamespace(leftBlinker=True, rightBlinker=False, vEgo=CRAWL_SPEED + .1)
  assert not turn.sample(cs, valid=True)
  cs.vEgo = CRAWL_SPEED
  assert not turn.sample(cs, valid=False)
  assert turn.sample(cs, valid=True)
  assert not turn.driver_initiated
  cs.vEgo *= 2
  assert turn.sample(cs, valid=True, driver_confirmed=True)
  assert turn.driver_initiated
  assert not turn.sample(cs, valid=False)
  assert turn.sample(cs, valid=True)


def test_cancel_direction_hazards_and_completion_reset_independently():
  turn = TurnUnlock()
  cs = SimpleNamespace(leftBlinker=True, rightBlinker=False, vEgo=0.)
  assert turn.sample(cs, valid=True, driver_confirmed=True)
  assert not turn.sample(cs, valid=True, ended=True)
  assert not turn.sample(cs, valid=True)
  cs.leftBlinker, cs.rightBlinker, cs.vEgo = False, True, CRAWL_SPEED + .1
  assert not turn.sample(cs, valid=True)
  assert not turn.driver_initiated
  cs.vEgo = 0.
  assert turn.sample(cs, valid=True)
  cs.leftBlinker = True
  assert not turn.sample(cs, valid=True)
  cs.leftBlinker, cs.rightBlinker = False, False
  assert not turn.sample(cs, valid=True)
  assert not turn.unlocked
  turn.reset()
  assert not turn.ended


def test_unlock_is_not_steering_authority_and_stop_guards_override_opt_in():
  turn = TurnUnlock()
  cs = SimpleNamespace(leftBlinker=False, rightBlinker=True, vEgo=0.)
  assert turn.sample(cs, valid=True)
  base = {'unlocked': True, 'automatic': False, 'lateral_ready': True, 'stopping': False, 'driver_braking': False, 'blindspot': False}
  assert not turn.permits(**base)
  assert turn.permits(**(base | {'automatic': True}))
  for flag in ('stopping', 'driver_braking', 'blindspot'):
    assert not turn.permits(**(base | {'automatic': True, flag: True}))
  assert not turn.permits(**(base | {'automatic': True, 'lateral_ready': False}))
  assert not turn.permits(**(base | {'automatic': True, 'unlocked': False}))
  assert turn.sample(cs, valid=True, driver_confirmed=True)
  assert turn.permits(**base)


def test_completed_sweep_cannot_rearm_on_same_signal():
  turn = TurnUnlock()
  cs = SimpleNamespace(leftBlinker=False, rightBlinker=True, vEgo=0.)
  assert turn.sample(cs, valid=True)
  cs.vEgo = 2.
  for _ in range(1000):
    assert turn.sample(cs, valid=True, curvature=.09)
  assert not turn.sample(cs, valid=True, curvature=0.)
  cs.vEgo = 0.
  assert not turn.sample(cs, valid=True)



def test_lateral_withdrawal_does_not_carry_driver_confirmation():
  turn = TurnUnlock()
  cs = SimpleNamespace(leftBlinker=True, rightBlinker=False, vEgo=0.)
  assert turn.sample(cs, valid=True, driver_confirmed=True)
  assert turn.driver_initiated
  assert turn.sample(cs, valid=True, lateral_active=False, driver_confirmed=True)
  assert not turn.driver_initiated
  cs.vEgo = 1.5
  assert turn.sample(cs, valid=True)
  assert not turn.driver_initiated


def departure(direction):
  cs = SimpleNamespace(leftBlinker=direction < 0, rightBlinker=direction > 0, vEgo=.8, aEgo=1.,
                       steeringDisengage=False, standstill=False)
  turn = TurnUnlock()
  assert turn.sample(cs, valid=True)
  cs.vEgo = 2.
  xs = [0., 1.5, 3., 4.]
  forecast = [.2, .8 if direction < 0 else 0., .8 if direction > 0 else 0., 0., 0., 0., 0., 0.]
  model = SimpleNamespace(position=SimpleNamespace(x=xs, y=[direction * .04 * x * x for x in xs]),
                          meta=SimpleNamespace(laneChangeState=0, desirePrediction=forecast * 4))
  return turn, cs, model


def test_departure_requires_uninterrupted_turn_evidence():
  for reason in ('stop', 'override', 'direction', 'straight', 'invalid', 'missing', 'lane', 'uncertain', 'coasting'):
    turn, cs, model = departure(1)
    assert turn.departure_curvature(cs, model, .002, admitted=True) > .002
    if reason == 'override':
      cs.steeringDisengage = True
    elif reason == 'straight':
      model.position.y = [0.] * 4
    elif reason == 'invalid':
      model.position.x[2] = float('nan')
    elif reason == 'missing':
      model.meta.desirePrediction = []
    elif reason == 'lane':
      model.meta.laneChangeState = 1
    elif reason == 'uncertain':
      model.meta.desirePrediction[8:11] = [.9, 0., .1]
    elif reason == 'coasting':
      cs.aEgo = 0.
    request = -.002 if reason == 'direction' else .002
    assert turn.departure_curvature(cs, model, request, admitted=reason != 'stop') == request
    _, cs, model = departure(1)
    assert turn.sample(cs, valid=True)
    assert turn.departure_curvature(cs, model, .002, admitted=True) == .002


def test_departure_ramps_in_both_directions_then_hands_back_to_model():
  for direction in (-1, 1):
    turn, cs, model = departure(direction)
    request = direction * .007
    assert TurnUnlock().departure_curvature(cs, model, request, admitted=True) == request
    assert turn.departure_curvature(cs, model, request, admitted=True) == request
    assert direction * turn.departure_curvature(cs, model, direction * .002, admitted=True) > .002
    values = [direction * turn.departure_curvature(cs, model, request, admitted=True) for _ in range(40)]
    assert all(0. <= b - a <= .000251 for a, b in zip([.007] + values, values, strict=False))
    assert .01299 < values[-1] < .01301
    assert turn.departure_curvature(cs, model, direction * .018, admitted=True) == direction * .018
    assert turn.departure_curvature(cs, model, request, admitted=True) == request


def test_departure_does_not_amplify_alternating_requests_or_restart_at_speed():
  turn, cs, model = departure(1)
  cs.vEgo = 1.4
  assert turn.departure_curvature(cs, model, .002, admitted=True) == .002
  cs.vEgo = 2.
  for request in [.0001, -.0001] * 20:
    result = turn.departure_curvature(cs, model, request, admitted=True)
    assert abs(result) <= 2 * abs(request)
    if request < 0.:
      assert result == request
  assert not turn.departure
  turn, cs, model = departure(1)
  cs.vEgo = 3.
  assert turn.sample(cs, valid=True)
  cs.vEgo = 2.
  assert turn.departure_curvature(cs, model, .002, admitted=True) == .002


def rolling_fixture(direction):
  _, cs, model = departure(direction)
  cs.vEgo = 3.5
  model.position.x = [0., 2., 4., 7., 8.]
  model.position.y = [direction * .04 * x * x for x in model.position.x]
  return TurnUnlock(), cs, model


def test_rolling_turn_requires_three_distinct_forecasts_and_measured_turn():
  for direction in (-1, 1):
    turn, cs, model = rolling_fixture(direction)
    request = direction * .009
    assert not turn.sample(cs, valid=True, curvature=-request)
    assert not turn.sample(cs, valid=True, curvature=0.)
    for frame in (10, 10, 10, 11, 11, 12):
      model.frameId = frame
      assert turn.sample(cs, valid=True, curvature=request)
      result = turn.departure_curvature(cs, model, request, admitted=True)
      assert result == request if frame < 12 else 0. < (result - request) * direction <= .000251
    assert turn.departure_curvature(cs, model, request, admitted=False) == request
    assert not turn.sample(cs, valid=True, curvature=request)
    assert not turn.unlocked


def test_rolling_turn_rejects_weak_forecast_lane_change_and_unwind():
  for reason in ('forecast', 'lane', 'opposite', 'short', 'slow', 'fast', 'braking', 'inactive', 'unwind'):
    turn, cs, model = rolling_fixture(1)
    if reason == 'forecast':
      model.meta.desirePrediction = [.4, 0., .6, 0., 0., 0., 0., 0.] * 4
    elif reason == 'lane':
      model.meta.laneChangeState = 1
    elif reason == 'opposite':
      model.position.y[-2] *= -1
    elif reason == 'short':
      model.position.x[-1] = 6.
    elif reason == 'slow':
      cs.vEgo = 1.4
    elif reason == 'fast':
      cs.vEgo = 4.5
    elif reason == 'braking':
      cs.aEgo = -.1
    for frame in range(6):
      model.frameId = frame
      admitted = turn.sample(cs, valid=True, curvature=.006, lateral_active=reason != 'inactive')
      request = -.009 if reason == 'unwind' else .009
      assert turn.departure_curvature(cs, model, request, admitted=admitted) == request


def test_pause_rechecks_the_live_turn_after_stopping_or_rolling():
  for direction in (-1, 1):
    for speed in (0., 1.6):
      turn, cs, model = rolling_fixture(direction)
      cs.vEgo = speed
      cs.standstill = speed == 0.
      request = direction * .025
      for _ in range(500):
        turn.sample(cs, valid=True)
        assert turn.resume_curvature(cs, model, request, admitted=False) == request
      cs.vEgo = 3.
      cs.standstill = False
      for frame in (1, 1, 2, 2, 3):
        model.frameId = frame
        turn.sample(cs, valid=True)
        result = turn.resume_curvature(cs, model, request, admitted=True)
        if frame < 3:
          assert result == request
        else:
          assert 0. < direction * (result - request) < .00026
      for frame in range(4, 40):
        model.frameId = frame
        assert 0. < direction * (turn.resume_curvature(cs, model, request, admitted=True) - request) <= .006001
      assert turn.resume_curvature(cs, model, -request, admitted=True) == -request
      assert turn.resume_curvature(cs, model, request, admitted=True) == request


def test_pause_never_replays_old_steering_when_evidence_disappears():
  for reason in ('authority', 'override', 'straight', 'nonfinite', 'signal', 'lane', 'forecast', 'stopped', 'speed'):
    turn, cs, model = rolling_fixture(1)
    cs.vEgo = 1.8
    for frame in range(6):
      model.frameId = frame
      turn.sample(cs, valid=True)
      target = turn.resume_curvature(cs, model, .024, admitted=True)
    assert target > .024
    if reason == 'override':
      cs.steeringDisengage = True
    elif reason == 'straight':
      model.position.y = [0.] * len(model.position.x)
    elif reason == 'nonfinite':
      model.position.x[1] = float('nan')
    elif reason == 'signal':
      cs.rightBlinker = False
    elif reason == 'lane':
      model.meta.laneChangeState = 1
    elif reason == 'forecast':
      model.meta.desirePrediction = []
    elif reason == 'stopped':
      cs.standstill = True
    elif reason == 'speed':
      cs.vEgo = 4.5
    turn.sample(cs, valid=True)
    assert turn.resume_curvature(cs, model, .024, admitted=reason != 'authority') == .024
    assert not turn.resume_demand


def test_rolling_turn_with_shallow_entry_requires_a_tightening_path():
  for direction in (-1, 1):
    for near, far, expected in ((.016, .08, True), (.016, .04, False), (.008, .08, False), (-.016, .08, False)):
      turn, cs, model = rolling_fixture(direction)
      model.position.y = [0., direction * .02, direction * near * 8., direction * far * 24.5, direction * 2.]
      request = .005 * direction
      for frame in range(3):
        model.frameId = frame
        assert turn.sample(cs, valid=True, curvature=request)
        result = turn.departure_curvature(cs, model, request, admitted=True)
        assert ((result - request) * direction > 0.) == (expected and frame == 2)
      assert turn.departure_curvature(cs, model, -request, admitted=True) == -request


def test_tightening_turn_allows_one_near_zero_acceleration_tick_without_growing():
  turn, cs, model = rolling_fixture(1)
  model.position.y[2] = .13
  for frame in range(6):
    model.frameId = frame
    assert turn.sample(cs, valid=True, curvature=.005)
    result = turn.departure_curvature(cs, model, .005, admitted=True)
  assert result > .005
  cs.aEgo = -.01
  assert turn.departure_curvature(cs, model, .005, admitted=True) == result
  assert turn.departure_curvature(cs, model, .005, admitted=True) == .005


def test_measured_rolling_turn_requires_matching_motion_and_a_stronger_live_path():
  for direction in (-1, 1):
    for reason in ('valid', 'straight', 'opposite', 'weak', 'speed', 'stop', 'decel'):
      owner, cs, model = rolling_fixture(direction)
      request = direction * .025
      measured = {'straight': 0., 'opposite': -request}.get(reason, request)
      if reason == 'weak':
        model.position.y = [direction * .02 * x * x for x in model.position.x]
      if reason == 'speed':
        cs.vEgo = 4.5
      if reason == 'decel':
        cs.aEgo = -.1
      for frame in (1, 1, 2, 3):
        model.frameId = frame
        owner.sample(cs, valid=True, curvature=measured)
        result = owner.resume_curvature(cs, model, request, admitted=reason != 'stop')
        assert (result != request) == (reason == 'valid' and frame == 3)
      owner.sample(cs, valid=True, curvature=0.)
      assert owner.resume_curvature(cs, model, request, admitted=True) == request


def test_rolling_entry_before_measured_steering_needs_live_matching_turn():
  for direction in (-1, 1):
    for loss in ('signal', 'authority', 'blind', 'stop', 'brake', 'override',
                 'forecast', 'desire', 'path', 'opposite', 'lane', 'gap', 'coast', 'stale', 'halt'):
      turn, cs, model = rolling_fixture(direction)
      cs.vEgo = 1.7
      cs.steeringPressed = cs.brakePressed = False
      model.meta.desireState = [0., float(direction < 0), float(direction > 0), 0., 0., 0., 0., 0.]
      model.frameAge = 0
      model.velocity = SimpleNamespace(x=[4.] * 33)
      model.position.x = [i / 4. for i in range(33)]
      model.position.y = [direction * .04 * x * x for x in model.position.x]
      model.action = SimpleNamespace(shouldStop=False)
      request = .0005 * direction

      def step(frame, failure='', turn=turn, cs=cs, model=model, request=request):
        model.frameId = frame
        assert not turn.sample(cs, valid=True)
        ready = turn.permits(unlocked=turn.slow_turn, automatic=failure != 'authority',
                             lateral_ready=not cs.steeringPressed, stopping=failure == 'stop',
                             driver_braking=cs.brakePressed, blindspot=failure == 'blind')
        return turn.resume_curvature(cs, model, request, admitted=ready)

      for frame in (1, 1, 2, 2):
        assert step(frame) == request
      for frame in range(3, 30):
        assert 0. < direction * (step(frame) - request) <= .006001
      if loss == 'signal':
        cs.leftBlinker = cs.rightBlinker = False
      elif loss == 'brake':
        cs.brakePressed = True
      elif loss == 'override':
        cs.steeringPressed = True
      elif loss == 'forecast':
        model.meta.desirePrediction = []
      elif loss == 'desire':
        model.meta.desireState = []
      elif loss == 'path':
        model.position.y[6] *= -1
      elif loss == 'opposite':
        assert turn.resume_curvature(cs, model, -.005 * direction, admitted=True) == -.005 * direction
      elif loss == 'lane':
        model.meta.laneChangeState = 1
      elif loss == 'stale':
        model.frameAge = 2
      elif loss == 'halt':
        model.velocity.x[10] = 0.
      elif loss == 'coast':
        cs.aEgo = 0.
      assert step(32 if loss == 'gap' else 30, loss) == request
      assert turn.resume_demand == 0.
