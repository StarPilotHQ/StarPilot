import numpy as np
import pytest

from openpilot.starpilot.ui.status_edge import LAP, OFF, PHASE, Sweep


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

def test_resizing_changes_the_target_gradient_without_interrupting_motion():
  diagonal = np.linspace(0, 1, len(PHASE))
  new_diagonal = diagonal**2
  engaged = (22, 127, 64)
  sweep = Sweep()
  sweep.select(OFF, diagonal, 0.)
  sweep.select(engaged, diagonal, 1.)
  sweep.advance(1.2)
  before = sweep.pixels.copy()
  sweep.select(engaged, new_diagonal, 1.2, resized=True)
  assert sweep.started == 1.
  np.testing.assert_array_equal(sweep.pixels, before)
  sweep.advance(10.)
  reference = Sweep()
  reference.select(engaged, new_diagonal, 10.)
  np.testing.assert_array_equal(sweep.pixels, reference.pixels)


def test_last_two_onroad_frames_land_without_a_bright_remnant():
  sweep = Sweep()
  sweep.select(OFF, PHASE, 0)
  sweep.select((22, 127, 64), PHASE, 1)
  for seconds_left, tolerance in ((2 / 24, 8), (1 / 24, 2)):
    sweep.advance(1 + 3 * LAP - seconds_left)
    difference = sweep.pixels[:, :3].astype(int) - sweep.static
    assert np.max(np.abs(difference)) <= tolerance


def test_cruise_border_dwell_and_one_lap_return(monkeypatch):
  from openpilot.starpilot.ui.status_edge import CRUISE, EXPERIMENTAL, StatusEdge, rl

  now = 0.
  monkeypatch.setattr(rl, 'get_time', lambda: now)
  edge = StatusEdge()

  def frame(role, active=True):
    shown, single = edge.cruise_handoff(role, active)
    edge.sweep.select(shown, PHASE, now, single_lap=single)
    edge.sweep.advance(now)
    return shown

  assert frame(CRUISE) == CRUISE
  now = 1.
  assert frame(EXPERIMENTAL) == EXPERIMENTAL
  assert edge.sweep.started == now
  for i in range(1, 77):
    now = 1 + i / 24
    role = frame(CRUISE)
    if role == CRUISE:
      break
    assert edge.sweep.role == EXPERIMENTAL
  assert role == CRUISE and edge.sweep.single_lap
  start = now
  origin = edge.sweep.pixels.copy()
  now += .5 * LAP
  frame(CRUISE)
  assert np.any(origin[:200] != edge.sweep.pixels[:200])
  np.testing.assert_array_equal(origin[512:], edge.sweep.pixels[512:])
  now = start + LAP
  frame(CRUISE)
  np.testing.assert_array_equal(edge.sweep.pixels[:700, :3], edge.sweep.static[:700])
  now = start + 1.25 * LAP
  frame(CRUISE)
  np.testing.assert_array_equal(edge.sweep.pixels[:, :3], edge.sweep.static)
  assert edge.sweep.started is None


def test_warning_control_loss_and_other_roles_cancel_pending_cruise_return(monkeypatch):
  from openpilot.starpilot.ui.status_edge import CRUISE, EXPERIMENTAL, StatusEdge, rl

  now = 0.
  monkeypatch.setattr(rl, 'get_time', lambda: now)
  for role, active in ((CRUISE, False), (OFF, False), ((10, 186, 181), False), ((201, 34, 49), True)):
    edge = StatusEdge()
    assert edge.cruise_handoff(EXPERIMENTAL, True) == (EXPERIMENTAL, False)
    assert edge.cruise_handoff(CRUISE, True) == (EXPERIMENTAL, False)
    assert edge.cruise_handoff(role, active) == (role, False)
    now += 5
    assert edge.cruise_handoff(CRUISE, True) == (CRUISE, False)


def test_following_a_lead_brief_cruise_gaps_hold_orange(monkeypatch):
  from openpilot.starpilot.ui.status_edge import CRUISE, EXPERIMENTAL, StatusEdge, rl

  edge = StatusEdge()
  monkeypatch.setattr(rl, 'get_time', lambda: now)
  for frame in range(15 * 24):
    now = frame / 24
    requested = CRUISE if 8 <= frame % 48 < 44 else EXPERIMENTAL
    assert edge.cruise_handoff(requested, True) == (EXPERIMENTAL, False)
  now = 16.
  assert edge.cruise_handoff(CRUISE, True) == (EXPERIMENTAL, False)
  now += 2
  assert edge.cruise_handoff(CRUISE, True) == (CRUISE, True)


def test_boost_repeats_until_release_and_curve_uses_one_warm_cue(monkeypatch):
  from openpilot.starpilot.ui.status_edge import CRUISE, EXPERIMENTAL, StatusEdge, rl

  edge = StatusEdge()
  monkeypatch.setattr(rl, 'get_time', lambda: now)
  for i in range(241):
    now = i / 24
    role, pulse = edge.glow(CRUISE, False, None, True, True)
    assert role == CRUISE
    if i % 24 == 12:
      assert pulse < -.479
  assert edge.glow(CRUISE, False, None, True, False) == (CRUISE, 0)
  for i in range(120):
    now = 11 + i / 24
    role, pulse = edge.glow(CRUISE, False, .001 if i < 40 else .015, True, True)
    assert role == EXPERIMENTAL
    assert (pulse > .479) == (i in (6, 22, 38, 54, 70))
    if i >= 77:
      assert pulse == 0
  assert edge.glow(CRUISE, True, .015, True, True) == (CRUISE, 0)
  assert edge.glow(OFF, False, None, False, True) == (OFF, 0)

  now = 30.
  assert edge.glow(CRUISE, False, .001, True, False) == (EXPERIMENTAL, 0)
  now += 4.
  assert edge.glow(CRUISE, False, None, True, False) == (CRUISE, 0)
  now += 1.
  assert edge.glow(CRUISE, False, .001, True, False) == (EXPERIMENTAL, 0)
  assert edge.curve_started == 30.
  edge.glow(CRUISE, False, None, True, False)
  now += 2.
  edge.glow(CRUISE, False, .001, True, False)
  assert edge.curve_started == now


@pytest.mark.parametrize("compact", [False, True])
def test_boost_breathes_once_per_second_until_release(monkeypatch, compact):
  from openpilot.starpilot.ui.status_edge import CRUISE, StatusEdge, rl

  edge = StatusEdge(compact_boost=compact)
  monkeypatch.setattr(rl, 'get_time', lambda: now)
  for i in range(121):
    now = 30 + i / 24
    role, pulse = edge.glow(CRUISE, False, None, True, True)
    assert role == CRUISE
    if i % 24 in (0, 6, 12, 18):
      expected = (0., -.24, -.48, -.24)[i % 24 // 6]
      assert abs(pulse - expected) < 1e-9
  assert edge.glow(CRUISE, False, None, True, False) == (CRUISE, 0.)


@pytest.mark.parametrize("compact", [False, True])
def test_finishes_only_the_displayed_breath(monkeypatch, compact):
  from openpilot.starpilot.ui.status_edge import CRUISE, StatusEdge, rl

  monkeypatch.setattr(rl, 'get_time', lambda: now)
  for release_frame in (3, 12, 19, 24, 39):
    edge = StatusEdge(compact_boost=compact)
    reference = StatusEdge(compact_boost=compact)
    end = ((release_frame - 1 + 23) // 24) * 24
    for frame in range(73):
      now = 30 + frame / 24
      expected = reference.glow(CRUISE, False, None, True, True)[1] if frame < end else 0.
      actual = edge.glow(CRUISE, False, None, True, frame < release_frame)[1]
      assert abs(actual - expected) < 1e-9

  for cancel in ('warning', 'curve', 'disengage', 'override', 'resume'):
    edge = StatusEdge(compact_boost=compact)
    for frame in range(17):
      now = frame / 24
      edge.glow(CRUISE, False, None, True, frame < 12)
    now = .75
    _, pulse = edge.glow(CRUISE, cancel == 'warning', .01 if cancel == 'curve' else None,
                         cancel != 'disengage', cancel == 'resume', boost_allowed=cancel != 'override')
    assert abs(pulse + .24) < 1e-9 if cancel == 'resume' else pulse == 0.


def test_headless_context_draws_without_a_window():
  from unittest.mock import patch
  from openpilot.starpilot.ui.status_edge import StatusEdge
  with patch('openpilot.starpilot.ui.status_edge.rl.is_window_ready', return_value=False):
    assert StatusEdge(headless_context=True)._gl_ready()
    assert not StatusEdge()._gl_ready()


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("reduce, disable", [(False, False), (True, False), (False, True), (True, True)])
def test_border_preferences_keep_gradients_and_side_indicators(monkeypatch, compact, reduce, disable):
  from types import SimpleNamespace
  from openpilot.starpilot.ui import status_edge as border

  now = 0.
  edge = border.StatusEdge(compact_boost=compact)
  edge.diagonal = PHASE
  monkeypatch.setattr(border, "rl", SimpleNamespace(get_time=lambda: now, cpu=SimpleNamespace(software=True),
                                                  Color=border.rl.Color))
  preferences = {"reduceBorderAnimations": reduce, "disableBorderAnimations": disable}
  halves = (border.rl.Color(255, 0, 0, 255), None)
  samples = []

  def capture(rect, stroke, roundness, role, warning, single_lap, pulse, sides, animate):
    assert sides is halves
    edge._update_sweep(role, False, single_lap, animate)
    samples.append(pulse)

  monkeypatch.setattr(edge, "_draw_software", capture)

  def frame(role, **kwargs):
    edge.draw(None, 10, 6, border.rl.Color(*role, 255), False, halves=halves, customization=preferences, longitudinal_active=True, **kwargs)

  frame(OFF)
  frame(border.CRUISE, boost=True)
  assert (edge.sweep.started is None) == disable
  now = .25
  frame(border.CRUISE, boost=True)
  assert (samples[-1] < 0.) == (not disable)
  now = 1.25 * LAP
  frame(border.CRUISE)
  assert (edge.sweep.started is None) == (reduce or disable)
  if reduce or disable:
    np.testing.assert_array_equal(edge.sweep.pixels[:, :3], edge.sweep.static)
  frame(border.CRUISE, curvature=.02)
  now += .16
  frame(border.CRUISE, curvature=.02)
  assert edge.sweep.role == border.EXPERIMENTAL
  assert (samples[-1] > 0.) == (not disable)
  preferences["disableBorderAnimations"] = True
  frame(border.CRUISE, curvature=.02)
  assert edge.sweep.started is None
  np.testing.assert_array_equal(edge.sweep.pixels[:, :3], edge.sweep.static)
