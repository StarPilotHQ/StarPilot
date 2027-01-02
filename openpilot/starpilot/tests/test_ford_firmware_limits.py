import pytest

from opendbc.car import structs
from opendbc.car.ford.tests import test_bluepilot_lateral as native
from opendbc.car.ford.values import CAR
from openpilot.starpilot.car.ford.starpilot_controller import StarPilotFordController
from openpilot.starpilot.car.ford.steering_limits import LIMITS, SUV, TRUCK, steering_limits
from openpilot.starpilot.tests import test_ford_starpilot_angle as angle


def eps(strategy, data):
  return [{"brand": "ford", "ecu": "eps", "address": 0x730, "bus": 0, "request": [request], "fwVersion": value}
          for request, value in ((b"\x22\xf1\x88", strategy), (b"\x22\xf1\x0a", data))]


@pytest.mark.parametrize("key,limits", LIMITS.items())
def test_exact_pair_required(key, limits):
  car, strategy, data = key
  cp = structs.CarParams(brand="ford", carFingerprint=car)
  answers = eps(strategy, data + b"\x00")
  cp.carFw = answers
  assert steering_limits(cp) == limits
  for invalid in (answers[:1], answers[1:], answers + eps(strategy, b"other"), eps(strategy, data + b"X"),
                  [answers[0], dict(answers[1], bus=1)], [answers[0], dict(answers[1], address=0x731)]):
    cp.carFw = invalid
    assert steering_limits(cp) is None
  cp.carFw = answers
  cp.carFingerprint = CAR.FORD_TRANSIT_MK5
  assert steering_limits(cp) is None


@pytest.mark.parametrize("sign", [-1., 1.])
def test_mach_e_limit_applied_before_native_envelope(sign):
  prior, cc, cs = angle.controller(speed=40.)
  cp = prior.CP
  cp.carFw = eps(b"LJ9C-14D003-GA", b"LJ9C-14D007-ANA")
  ctrl = StarPilotFordController(cp, prior.inputs, prior.shared)
  ctrl.update_angle_params(None)
  assert ctrl.module_limits == SUV
  angle.set_curve(ctrl, cc, cs, sign * .0015)
  for _ in range(40):
    ctrl.update_angle_strategy(cc, cs, cc.actuators)
  assert ctrl.bp_kappa_cmd == pytest.approx(sign * (2.5999756 + (1.1999512 - 2.5999756) * 14 / 30) / 1600)
  cc.latActive = False
  ctrl.update_angle_strategy(cc, cs, cc.actuators)
  assert ctrl.bp_path_angle_final == 0.


@pytest.mark.parametrize("startup", ["on", "on+pinion"])
def test_f150_limits_through_panda(monkeypatch, startup):
  init = StarPilotFordController.__init__
  observed = []
  update = StarPilotFordController.update_angle_strategy
  demands = []

  def record(self, cc, cs, actuators):
    result = update(self, cc, cs, actuators)
    if cc.latActive:
      demands.append((abs(actuators.curvature), abs(self.bp_kappa_cmd)))
    return result


  def setup(self, cp, inputs, shared):
    cp.carFw = eps(b"ML3V-14D003-BD", b"ML34-14D007-EDL")
    init(self, cp, inputs, shared)
    observed.append(self)

  monkeypatch.setattr(StarPilotFordController, "__init__", setup)
  monkeypatch.setattr(StarPilotFordController, "update_angle_strategy", record)
  monkeypatch.setattr(native, "SPEED", 40.)
  angle.test_candidate_packets_pass_existing_end_to_end_native_check(CAR.FORD_F_150_MK14, startup, monkeypatch)
  assert observed and all(ctrl.module_limits == TRUCK for ctrl in observed)
  limit = (2.1999512 + (2. - 2.1999512) * 14 / 30) / 1600
  assert max(request for request, _ in demands) > limit
  assert max(applied for _, applied in demands) == pytest.approx(limit)
