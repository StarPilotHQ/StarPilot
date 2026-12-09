from opendbc.car import structs
from openpilot.starpilot.navigation.signal_stop_ahead import COMMITTED_TURN_DEG, EXIT_FRAMES, StopAhead, supported


def test_holds_through_stop_and_releases_on_go():
  owner = StopAhead()
  assert not owner.update(12., 10.)
  assert owner.update(1.5, 10.)
  assert owner.update(4., 3.)
  assert owner.update(0., 0.)
  for _ in range(EXIT_FRAMES - 1):
    assert owner.update(8., 1.)
  assert owner.update(4., 1.)
  for _ in range(EXIT_FRAMES - 1):
    assert owner.update(8., 1.)
  assert not owner.update(8., 1.)


def test_needs_motion_and_finite_plan():
  owner = StopAhead()
  assert not owner.update(0., 0.5)
  assert not owner.update(float('nan'), 10.)
  assert owner.update(1., 10.)
  assert not owner.update(float('nan'), 10.)


def test_committed_turn_never_holds():
  owner = StopAhead()
  assert owner.update(1., 8., 10.)
  assert not owner.update(1., 8., -COMMITTED_TURN_DEG)
  assert not owner.update(1., 8., COMMITTED_TURN_DEG + 20.)
  assert owner.update(1., 8., 5.)


def test_corolla_gas_only():
  assert not supported(structs.CarParams.new_message(carFingerprint='HYUNDAI_IONIQ_6', brand='hyundai'))
