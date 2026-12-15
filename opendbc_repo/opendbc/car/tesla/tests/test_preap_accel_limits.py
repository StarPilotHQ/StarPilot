"""Tests for Pre-AP longitudinal acceleration limits."""

import pytest

from opendbc.car.tesla.preap import pedal_profile
from opendbc.car.tesla.preap import virtual_das


CAPTURE_SPEED = 31.394  # m/s, mean over 4.7 seconds before the speed step
CAPTURE_STEADY_OUTER_ACCEL = 0.37296  # m/s², mean over the same window


@pytest.mark.parametrize(
  ("personality", "maximum_accel"),
  (
    (0, 0.70),
    (1, 0.60),
    (2, 0.50),
  ),
)
def test_highway_set_speed_step_uses_comfort_ceiling(personality, maximum_accel):
  """Keep a speed increase from reproducing the measured highway pedal surge."""
  # StarPilot port: pedal_profile.accel_max(speed, personality) is NAP's get_preap_accel_limits upper limit.
  accel_max = pedal_profile.accel_max(31.35, personality)

  assert accel_max <= maximum_accel


def test_highway_speed_step_bounds_pedal_command_rise():
  """Bound the 0x551 rise that produced 1.22 m/s² in the highway capture."""
  accel_max = pedal_profile.accel_max(CAPTURE_SPEED, 1)
  controller = virtual_das.VirtualDAS(dt=0.02)
  coast_pedal_di = virtual_das.coast_di(CAPTURE_SPEED)
  pedal_di = 0.0

  for _ in range(200):
    pedal_di = controller.update(
      CAPTURE_STEADY_OUTER_ACCEL,
      v_ego=CAPTURE_SPEED,
      prev_pedal_di=pedal_di,
      a_ego=0.0,
      freeze_integrator=True,
    )
  steady_pedal_di = pedal_di
  # The steady command sits above the coast point, which is now the fitted table's a = 0 column at this speed. The
  # old window (an inferred zero-torque state of 5 DI, and at most 0.65 of the captured command above it) described
  # the fallback table and its runtime zero-torque shift, both removed. With the integrator frozen and no measured
  # acceleration the command is the table at the request plus its proportional trim, nothing more.
  assert coast_pedal_di < steady_pedal_di
  assert steady_pedal_di == pytest.approx(
    virtual_das.feedforward_di((1.0 + controller.inner_pid.k_p) * CAPTURE_STEADY_OUTER_ACCEL, CAPTURE_SPEED))

  pedal_commands = []
  for _ in range(50):
    pedal_di = controller.update(
      accel_max,
      v_ego=CAPTURE_SPEED,
      prev_pedal_di=pedal_di,
      a_ego=0.0,
      freeze_integrator=True,
    )
    pedal_commands.append(pedal_di)

  pedal_rise_di = max(pedal_commands) - steady_pedal_di
  assert 1.0 <= pedal_rise_di <= 7.0


@pytest.mark.parametrize(
  ("personality", "expected_accel"),
  (
    (0, 1.0),
    (1, 0.9),
    (2, 0.8),
  ),
)
def test_city_accel_limits_are_unchanged(personality, expected_accel):
  accel_max = pedal_profile.accel_max(15.0, personality)

  assert accel_max == pytest.approx(expected_accel)
