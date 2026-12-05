import pytest

from openpilot.selfdrive.controls.lib.drive_helpers import clip_curvature


@pytest.mark.parametrize("direction", [-1, 1])
def test_i30_lateral_accel_cap_applies_after_roll_compensation(direction):
  speed = 20.
  curvature = direction * 5. / speed**2
  roll = direction * .20

  limited, changed = clip_curvature(speed, curvature, curvature, roll, absolute_lat_accel_limit=4.)
  standard, _ = clip_curvature(speed, curvature, curvature, roll)

  assert changed
  assert limited * speed**2 == pytest.approx(direction * 4.)
  assert abs(standard * speed**2) > 4.
