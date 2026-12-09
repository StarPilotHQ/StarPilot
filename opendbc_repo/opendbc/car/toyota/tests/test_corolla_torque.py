import pytest

from opendbc.car import structs
from opendbc.car.toyota import corolla_torque
from opendbc.car.toyota.carcontroller import CarController
from opendbc.car.toyota.tests.test_auto_hold import setup_hold
from opendbc.car.toyota.values import CAR, DBC, ToyotaFlags, ToyotaSafetyFlags
from opendbc.safety import ALTERNATIVE_EXPERIENCE

PERMISSION = ALTERNATIVE_EXPERIENCE.TOYOTA_COROLLA_TORQUE


def prepared(car=CAR.TOYOTA_COROLLA_TSS2):
  cp, _, command, cs = setup_hold(car, False)
  corolla_torque.prepare(cp)
  return cp, command, cs


def peak_torque(cp, command, cs, request):
  controller = CarController(DBC[cp.carFingerprint], cp)
  cs.out.vEgo = 10.
  cs.out.standstill = False
  cs.out.steeringTorqueEps = 3000.
  command.latActive = command.enabled = True
  command.actuators.torque = request
  peak = 0
  for _ in range(200):
    out = controller.update(command.as_reader(), cs, controller.frame * 10_000_000)[0]
    peak = max(peak, out.torqueOutputCan)
  return peak, out.torque


def test_corolla_gets_permission_and_raised_cap():
  cp, command, cs = prepared()
  assert cp.alternativeExperience & PERMISSION
  assert corolla_torque.configured(cp)
  assert corolla_torque.steer_scale(cp) == pytest.approx(1.2)
  peak, normalized = peak_torque(cp, command, cs, 1.2)
  assert peak == corolla_torque.COROLLA_STEER_MAX
  assert normalized == pytest.approx(1.2)


def test_corolla_keeps_stock_scale_below_old_cap():
  cp, command, cs = prepared()
  assert peak_torque(cp, command, cs, 0.5)[0] == 750


@pytest.mark.parametrize('case', ('hybrid', 'interceptor', 'dashcam', 'passive', 'secoc', 'alt_brake', 'camry'))
def test_gate_is_exact(case):
  cp, command, cs = prepared(CAR.TOYOTA_CAMRY_TSS2 if case == 'camry' else CAR.TOYOTA_COROLLA_TSS2)
  if case == 'hybrid':
    cp.flags |= int(ToyotaFlags.HYBRID)
  elif case == 'interceptor':
    cp.flags |= int(ToyotaFlags.GAS_INTERCEPTOR)
  elif case == 'dashcam':
    cp.dashcamOnly = True
  elif case == 'passive':
    cp.passive = True
  elif case == 'secoc':
    cp.secOcRequired = True
  elif case == 'alt_brake':
    cp.safetyConfigs[0].safetyParam |= int(ToyotaSafetyFlags.ALT_BRAKE)
  corolla_torque.prepare(cp)
  assert not cp.alternativeExperience & PERMISSION
  assert corolla_torque.steer_scale(cp) == 1.0
  assert peak_torque(cp, command, cs, 1.2)[0] == 1500


def test_prepare_clears_stale_permission():
  cp, _, _ = prepared(CAR.TOYOTA_CAMRY_TSS2)
  cp.alternativeExperience |= PERMISSION
  corolla_torque.prepare(cp)
  assert not cp.alternativeExperience & PERMISSION


def test_hybrid_corolla_from_fingerprint_is_excluded():
  cp, _, _ = prepared()
  cp.flags |= int(ToyotaFlags.HYBRID)
  cp.alternativeExperience |= PERMISSION
  assert not corolla_torque.configured(cp)
  assert structs.CarParams.SteerControlType.torque == cp.steerControlType
