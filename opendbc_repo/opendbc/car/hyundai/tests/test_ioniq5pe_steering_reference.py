import pytest

from opendbc.car import structs
from opendbc.car.hyundai import carcontroller
from opendbc.car.hyundai.ioniq5pe_steering_reference import PESteeringReference
from opendbc.car.hyundai.tests.test_angle_fault_recovery import controller
from opendbc.car.hyundai.tests.test_pe_direct_angle_envelope import direct
from opendbc.car.hyundai.values import CAR


@pytest.mark.parametrize('sign', (-1, 1))
def test_pe_steering_reference_bounded_ramp_and_freshness(sign):
  learner = PESteeringReference()
  now = 1_000_000_000
  previous = 0.
  for tick in range(4500):
    now += 10_000_000
    offset = learner.update((now, sign * .9), now, healthy=True, tracking=True)
    if tick < 300:
      assert offset == 0.
    assert abs(offset - previous) <= .00075001
    previous = offset
  assert offset == pytest.approx(sign * .75, abs=.02)
  assert learner.update((now, sign * .9), now + 31_000_000, healthy=True, tracking=True) == 0.
  assert learner.update((now, sign * .9), now, healthy=True, tracking=True) == 0.


@pytest.mark.parametrize('sign', (-1, 1))
def test_pe_direct_command_translates_motor_reference_without_changing_authority(monkeypatch, sign):
  now = 1_000_000_000
  monkeypatch.setattr(carcontroller, 'clock_boot_ns', lambda: now)
  ci, _ = controller(CAR.HYUNDAI_IONIQ_5_PE, True, False)
  cs = ci.CS
  cs.out.vEgo = cs.out.vEgoRaw = 30.
  cs.out.canValid = True
  cs.out.gearShifter = 'drive'
  cs.out.steeringPressed = False
  cs.out.steeringTorque = 0.
  cs.out.brakePressed = cs.out.gasPressed = False
  cc = structs.CarControl(enabled=True, latActive=True)
  cc.actuators.steeringAngleDeg = sign * 1.
  ci.CC.apply_angle_last = sign * 1.
  ci.CC.angle_gain_last = .848
  for tick in range(2000):
    now += 10_000_000
    cs.angle_steering_angle = ci.CC.apply_angle_last
    cs.out.steeringAngleDeg = cs.angle_steering_angle + sign * .9
    cs.pe_angle_reference = (now, sign * .9)
    _, frames = ci.apply(cc.as_reader(), now)
    angle, active, gain, bus = direct(frames)
    assert active == 2 and 0 < gain <= 1. and bus == 1
    if tick < 300:
      assert angle == pytest.approx(sign * 1.)
  assert 0.2 < sign * angle < .6
  cs.out.steeringPressed = True
  now += 10_000_000
  ci.apply(cc.as_reader(), now)
  assert ci.CC.pe_steering_reference.offset == 0.
  cs.out.steerFaultTemporary = True
  _, frames = ci.apply(cc.as_reader(), now)
  _, active, gain, _ = direct(frames)
  assert active == 1 and gain == 0.


@pytest.mark.parametrize('platform,long', ((CAR.HYUNDAI_IONIQ_5_PE, False), (CAR.KIA_EV9, True)))
def test_other_angle_profiles_keep_original_reference(platform, long):
  ci, _ = controller(platform, long, False)
  assert ci.CC.pe_steering_reference is None


def test_pe_angle_reference_requires_both_recent_sensor_frames():
  from opendbc.can import CANPacker
  from opendbc.car.hyundai.tests.test_direct_angle_rate import frame_inputs

  ci, _ = controller(CAR.HYUNDAI_IONIQ_5_PE, True, False)
  packer = CANPacker('hyundai_canfd_generated')
  wheel = packer.make_can_msg('STEERING_SENSORS', 1, {})[0]
  for tick in range(1, 15):
    frames = frame_inputs(packer, tick, 30., 0.)
    frames = [f for f in frames if f[0] != wheel]
    if tick <= 10:
      frames.append(packer.make_can_msg('STEERING_SENSORS', 1, {'COUNTER': tick, 'STEERING_ANGLE': .9}))
    ci.update([(tick * 10_000_000, frames)])
    if tick == 10:
      stamp, offset = ci.CS.pe_angle_reference
      assert stamp == tick * 10_000_000
      assert offset == pytest.approx(.9)
  assert ci.CS.pe_angle_reference is None
