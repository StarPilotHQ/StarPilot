import numpy as np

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
