"""2024 Tucson with the Santa Cruz camera and EPS: recognition, policy selection and torque."""
from types import SimpleNamespace

import pytest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.car_helpers import interfaces
from opendbc.car.fw_versions import match_fw_to_car
from opendbc.car.hyundai.values import CAR
from opendbc.car.structs import CarParams
from opendbc.car.vehicle_model import VehicleModel
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.controller_selection import ControllerMode, policy_for

Ecu = CarParams.Ecu
STEER_MAX = 409


def fw(ecu, address, version):
  return CarParams.CarFw(ecu=ecu, address=address, brand='hyundai', fwVersion=b'\xf1\x00' + version)


CW020 = fw(Ecu.fwdCamera, 0x7c4, b'NX4 FR_CMR AT USA LHD 1.00 1.00 99211-CW020 14Z')
CW010 = fw(Ecu.fwdCamera, 0x7c4, b'NX4 FR_CMR AT USA LHD 1.00 1.00 99211-CW010 14X')
N9260 = fw(Ecu.fwdCamera, 0x7c4, b'NX4 FR_CMR AT USA LHD 1.00 1.00 99211-N9260 14Y')
TUCSON_RADAR = fw(Ecu.fwdRadar, 0x7d0, b'NX4__               1.01 1.00 99110-N9100         ')
SANTA_CRUZ_RADAR = fw(Ecu.fwdRadar, 0x7d0, b'NX4__               1.01 1.00 99110-K5000         ')


def params(car_fw, vehicle=CAR.HYUNDAI_TUCSON_4TH_GEN):
  cp = interfaces[vehicle].get_params(vehicle, gen_empty_fingerprint(), car_fw, False, False, False)
  cp.carFw = car_fw
  return cp


def controller(car_fw, mode=ControllerMode.STARPILOT):
  cp = params(car_fw)
  return LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=mode), VehicleModel(cp)


def step(lac, vm, accel, speed, active=True, pressed=False, limited=False, measured=0.):
  curvature = measured / speed ** 2
  angle = -vm.get_steer_from_curvature(curvature, speed, 0.) * 57.29578
  cs = SimpleNamespace(vEgo=speed, steeringAngleDeg=angle, steeringPressed=pressed, leftBlinker=False, rightBlinker=False)
  live = SimpleNamespace(angleOffsetDeg=0., roll=0.)
  return lac.update(active, cs, vm, live, limited, accel / speed ** 2, False, .3)[0]


def test_recognition_needs_the_tucson_radar():
  assert match_fw_to_car([CW020, TUCSON_RADAR], '', allow_fuzzy=False)[1] == {CAR.HYUNDAI_TUCSON_4TH_GEN}
  assert match_fw_to_car([CW020, SANTA_CRUZ_RADAR], '', allow_fuzzy=False)[1] == {CAR.HYUNDAI_SANTA_CRUZ_1ST_GEN}
  assert match_fw_to_car([CW020], '', allow_fuzzy=False)[1] == set()


def test_only_this_camera_changes_the_tune():
  stock = params([])
  assert policy_for(stock) == 'tucson_4th_gen'
  for car_fw in ([CW010, TUCSON_RADAR], [N9260, TUCSON_RADAR], [TUCSON_RADAR]):
    cp = params(car_fw)
    assert policy_for(cp) == 'tucson_4th_gen'
    assert cp.lateralTuning.torque.to_dict() == stock.lateralTuning.torque.to_dict()

  cp = params([CW020, TUCSON_RADAR])
  assert policy_for(cp) == 'tucson_cw020'
  assert (cp.lateralTuning.torque.latAccelFactor, cp.lateralTuning.torque.friction) == pytest.approx((8.2, .045))
  for field in ('passive', 'dashcamOnly', 'notCar'):
    other = cp.as_reader().as_builder()
    setattr(other, field, True)
    assert policy_for(other) is None

  santa_cruz = params([CW020, SANTA_CRUZ_RADAR], CAR.HYUNDAI_SANTA_CRUZ_1ST_GEN)
  assert policy_for(santa_cruz) == policy_for(params([], CAR.HYUNDAI_SANTA_CRUZ_1ST_GEN))


@pytest.mark.parametrize('side', (-1., 1.))
@pytest.mark.parametrize('speed,units', ((10., 57.), (15., 33.), (20., 30.), (30., 30.)))
def test_steady_curve_torque_matches_the_measured_steering(speed, units, side):
  # holding 1 m/s²: only the feed-forward is left
  def steady(car_fw):
    lac, vm = controller(car_fw)
    for frame in range(300):
      output = step(lac, vm, side, speed, active=frame >= 100, measured=side)
    return output

  output = steady([CW020, TUCSON_RADAR])
  assert abs(output) * STEER_MAX == pytest.approx(units, abs=1.5)
  assert output * side < 0.  # left is positive in the output

  assert abs(output) < abs(steady([]))


def test_engagement_override_reset_and_limits():
  lac, vm = controller([CW020, TUCSON_RADAR])
  assert step(lac, vm, .5, 20., active=False) == 0.
  assert abs(step(lac, vm, .5, 20.)) < .15
  for _ in range(100):
    step(lac, vm, .5, 20.)
  held = lac.pid.i
  assert held != 0.
  step(lac, vm, .5, 20., pressed=True)
  step(lac, vm, .5, 20., limited=True)
  assert abs(lac.pid.i) <= abs(held)
  for _ in range(300):
    assert abs(step(lac, vm, 40., 10.)) <= 1.
  assert step(lac, vm, .5, 20., active=False) == 0.
  assert lac.pid.i == 0.


def test_standard_controller_gets_the_same_numbers():
  lac, _ = controller([CW020, TUCSON_RADAR], ControllerMode.STANDARD)
  assert lac.starpilot_extension is None
  assert (lac.torque_params.latAccelFactor, lac.torque_params.friction) == pytest.approx((8.2, .045))
