from types import SimpleNamespace

from openpilot.starpilot.lateral.turn_unlock import TurnUnlock, UNLOCK_SPEED


def test_first_valid_sample_unlocks_and_subsequent_speed_does_not_revoke():
  turn = TurnUnlock()
  cs = SimpleNamespace(leftBlinker=True, rightBlinker=False, vEgo=UNLOCK_SPEED + .1)
  assert not turn.sample(cs, valid=True)
  cs.vEgo = UNLOCK_SPEED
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
  cs.leftBlinker, cs.rightBlinker, cs.vEgo = False, True, UNLOCK_SPEED + .1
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
