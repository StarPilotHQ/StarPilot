import numpy as np

from openpilot.starpilot.ui.status_edge import BOOST_BASE, BOOST_DURATION, BOOST_TAIL, LAP, OFF, PHASE, Sweep


def test_clockwise_takeover_interrupt_and_painted_finish():
  sweep = Sweep()
  diagonal = np.linspace(0, 1, len(PHASE))
  sweep.select(OFF, diagonal, 0)
  for role in ((10, 186, 181), (218, 111, 37), (22, 127, 64)):
    before = sweep.pixels.copy()
    sweep.select(role, diagonal, 0)
    sweep.advance(0)
    np.testing.assert_array_equal(sweep.pixels, before)
    sweep.advance(0.4 * LAP)
    assert np.any(sweep.pixels[100:200] != before[100:200])
    np.testing.assert_array_equal(sweep.pixels[440:], before[440:])
  sweep.advance(2.8 * LAP)
  np.testing.assert_array_equal(sweep.pixels[60:300, :3], sweep.static[60:300])
  sweep.advance(3 * LAP)
  assert sweep.started is None
  np.testing.assert_array_equal(sweep.pixels[:, :3], sweep.static)

def test_boost_sweep_circles_until_release_then_finishes_the_current_lap():
  sweep = Sweep()
  diagonal = np.linspace(0, 1, len(PHASE))
  engaged = (22, 127, 64)
  sweep.select(engaged, diagonal, 0.)
  resting = sweep.pixels.copy()
  sweep.start_boost(1.)
  sweep.advance(1. + BOOST_DURATION / 2)
  rgb = sweep.pixels[:, :3].astype(int)
  assert np.any((rgb[:, 0] > 210) & (rgb[:, 1] > 175) & (rgb[:, 2] < 190))
  assert np.any(np.all(sweep.pixels == resting, axis=1))
  sweep.advance(1. + 2.25 * BOOST_DURATION)
  at_quarter = sweep.pixels.copy()
  sweep.advance(1. + 2.75 * BOOST_DURATION)
  assert not np.array_equal(at_quarter, sweep.pixels)
  sweep.advance(1. + 3.25 * BOOST_DURATION, boost_active=False)
  np.testing.assert_array_equal(sweep.pixels, at_quarter)
  sweep.advance(1. + 3.99 * BOOST_DURATION, boost_active=False)
  assert sweep.boosting
  head_end = 1. + 4 * BOOST_DURATION
  for dt in (0, .04, .08):
    sweep.advance(head_end + dt, boost_active=False)
    assert sweep.boosting
    assert np.all(sweep.pixels[(PHASE > .2) & (PHASE < .85), :3] == BOOST_BASE)
    if dt:
      assert np.any(sweep.pixels[PHASE < .1, :3] != BOOST_BASE)
    assert np.any(sweep.pixels[PHASE > .9, :3] > BOOST_BASE)
  boundary = 1. + (4 + BOOST_TAIL) * BOOST_DURATION
  reference = Sweep()
  reference.select(OFF, diagonal, 0)
  reference.pixels[:, :3] = (159, 119, 77)
  reference.select(engaged, diagonal, head_end)
  for dt in np.linspace(0, 3 * LAP + .01, 100):
    sweep.advance(boundary + dt, boost_active=False)
    reference.advance(boundary + dt)
    np.testing.assert_array_equal(sweep.pixels, reference.pixels)
  assert not sweep.boosting and sweep.started is None
  np.testing.assert_array_equal(sweep.pixels, resting)

  sweep.start_boost(3.)
  sweep.advance(3.4)
  sweep.select((218, 111, 37), diagonal, 3.4)
  assert not sweep.boosting
  sweep.advance(3.4 + 3 * LAP + .01)
  np.testing.assert_array_equal(sweep.pixels[:, :3], sweep.static)


def test_resizing_changes_the_target_gradient_without_interrupting_motion():
  diagonal = np.linspace(0, 1, len(PHASE))
  new_diagonal = diagonal**2
  engaged = (22, 127, 64)
  for boost in (False, True):
    sweep = Sweep()
    sweep.select(OFF, diagonal, 0.)
    sweep.select(engaged, diagonal, 1.)
    if boost:
      sweep.start_boost(1.)
    sweep.advance(1.2)
    before = sweep.pixels.copy()
    sweep.select(engaged, new_diagonal, 1.2, resized=True)
    assert sweep.started == 1. and sweep.boosting == boost
    np.testing.assert_array_equal(sweep.pixels, before)
    sweep.advance(10.)
    reference = Sweep()
    reference.select(engaged, new_diagonal, 10.)
    if boost:
      reference.start_boost(1.)
      reference.advance(10.)
    np.testing.assert_array_equal(sweep.pixels, reference.pixels)

def test_last_two_onroad_frames_land_without_a_bright_remnant():
  sweep = Sweep()
  sweep.select(OFF, PHASE, 0)
  sweep.select((22, 127, 64), PHASE, 1)
  for seconds_left, tolerance in ((2 / 24, 8), (1 / 24, 2)):
    sweep.advance(1 + 3 * LAP - seconds_left)
    difference = sweep.pixels[:, :3].astype(int) - sweep.static
    assert np.max(np.abs(difference)) <= tolerance
