import math
from types import SimpleNamespace

import pytest

from opendbc.car import DT_CTRL, gen_empty_fingerprint, structs
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR, HondaFlags
from opendbc.car.vehicle_model import VehicleModel
from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.lateral_controller_factory import create_lateral_controller
from openpilot.starpilot.lateral.controller_selection import ControllerMode


@pytest.mark.parametrize(("mph", "desired", "pressed", "long_active", "flags", "gain_scale"), [
  (20., 2., False, False, 0, .40),
  (39., -2., False, False, 0, .40),
  (44., 2., False, False, 0, .70),
  (32., 6., False, False, 0, .70),
  (18., 10., False, False, 0, 1.),
  (52., 2., False, False, 0, 1.),
  (28., 2., True, False, 0, 1.),
  (28., 2., False, True, 0, 1.),
  (28., 2., False, False, HondaFlags.EPS_MODIFIED, 1.),
  (28., 2., False, False, HondaFlags.EPS_FW_UNREAD, 1.),
])
def test_accord_city_pid_damps_only_small_stock_steering_requests(mph, desired, pressed, long_active, flags, gain_scale):
  eps = structs.CarParams.CarFw.new_message(ecu="eps", address=0x18DA30F1, fwVersion=b"39990-TVA-A160\x00\x00", brand="honda")
  cp = CarInterface.get_params(CAR.HONDA_ACCORD, gen_empty_fingerprint(), [eps], False, False, False)
  cp.openpilotLongitudinalControl = long_active
  cp.flags |= int(flags)
  ci = CarInterface(cp)
  vm = VehicleModel(cp)
  lac = create_lateral_controller(cp, ci, DT_CTRL, mode=ControllerMode.STANDARD)
  speed = mph * CV.MPH_TO_MS
  cs = structs.CarState.new_message(vEgo=speed, steeringAngleDeg=desired - 1., steeringPressed=pressed)
  curvature = -vm.calc_curvature(math.radians(desired), cs.vEgo, 0.)
  args = (cs, vm, SimpleNamespace(angleOffsetDeg=0., roll=0.), False, curvature, False, cp.steerActuatorDelay)
  steer, steer_angle, tuning = lac.update(True, *args)
  assert steer_angle == pytest.approx(desired)
  assert tuning.angleError == pytest.approx(1.)
  assert tuning.p == pytest.approx(cp.lateralTuning.pid.kpV[0] * gain_scale)
  assert tuning.i == pytest.approx(0. if pressed else cp.lateralTuning.pid.kiV[0] * DT_CTRL * gain_scale)
  assert -1. <= steer <= 1.
  assert lac.update(False, *args)[0] == 0.
