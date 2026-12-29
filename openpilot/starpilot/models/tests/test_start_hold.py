from openpilot.starpilot.models.runtime_bridge.start_hold import StartHold

DT = 0.05


def released_after(requests, speed=0.0):
  hold = StartHold()
  for i, request in enumerate(requests):
    if not hold.holds(speed, request, DT):
      return (i + 1) * DT
  return None


def test_flicker_stays_stopped():
  assert released_after(([1.0] * 4 + [0.0] * 16) * 10) is None
  assert released_after([0.15] * 400) is None


def test_real_start_goes_and_a_stronger_one_goes_sooner():
  assert 0.7 < released_after([1.0] * 40) < 0.8
  assert released_after([2.0] * 40) < 0.4
  assert released_after([0.4] * 80) < 3.1


def test_moving_car_is_never_held_and_the_next_stop_starts_over():
  hold = StartHold()
  assert not hold.holds(5.0, -1.0, DT)
  while hold.holds(0.0, 1.0, DT):
    pass
  assert not hold.holds(0.1, 0.5, DT)
  hold.holds(1.0, 0.5, DT)
  assert hold.holds(0.0, 1.0, DT)


def test_release_ends_when_the_request_goes_away():
  hold = StartHold()
  while hold.holds(0.0, 1.0, DT):
    pass
  assert not hold.holds(0.0, 0.0, DT)
  for _ in range(80):
    held = hold.holds(0.0, -0.5, DT)
  assert held
