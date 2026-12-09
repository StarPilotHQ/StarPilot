"""Recorded SDGM route18: a steering request is not proof of EPS assistance."""
import pytest
from opendbc.can import CANPacker
from opendbc.car import Bus
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.tests import test_ascm_intercept as ascm_fixture
from opendbc.car.gm.tests.test_volt_sdgm_control import sdgm_params
from opendbc.car.gm.values import DBC


@pytest.mark.parametrize("c9", [False, True])
def test_sdgm_long_refused_steering_is_not_silently_active(c9):
  cp = sdgm_params(alpha=True, brake_c9=c9)
  ci = CarInterface(cp)
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
  case = ascm_fixture.TestAscmIntercept(methodName="runTest")
  for tick in range(40):
    cs = case.authority_frame(ci, packer, tick, status=1)
  for tick in range(40, 81):
    cs = case.authority_frame(ci, packer, tick, status=0)
  assert ci.CS.steering_authority.latched
  assert cs.steerFaultTemporary


@pytest.mark.parametrize("alpha", [False, True])
@pytest.mark.parametrize("status,active,speed,driver", [(1, True, 8., 0.), (0, False, 8., 0.),
  (0, True, 0., 0.), (0, True, 8., 3.), (2, True, 8., 0.), (3, True, 8., 0.)])
def test_sdgm_monitor_preserves_deliberate_pauses_and_factory_faults(alpha, status, active, speed, driver):
  cp = sdgm_params(alpha=alpha)
  ci = CarInterface(cp)
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
  case = ascm_fixture.TestAscmIntercept(methodName="runTest")
  for tick in range(60):
    cs = case.authority_frame(ci, packer, tick, status=status, active=active and alpha, speed=speed, driver=driver)
  assert not ci.CS.steering_authority.latched
  assert cs.steerFaultTemporary == (status == 2)
  assert cs.steerFaultPermanent == (status == 3)


@pytest.mark.parametrize("c9", [False, True])
def test_sdgm_refusal_requires_physical_disable_neutral_and_fresh_rearm(monkeypatch, c9):
  # Reuse the full original parser/controller physical sequence for this exact factory CP.
  monkeypatch.setattr(ascm_fixture, "params", lambda *args, **kwargs: sdgm_params(brake_c9=c9, radar=True))
  ascm_fixture.TestAscmIntercept(methodName="runTest").test_volt_steering_loss_requires_driver_rearm()


@pytest.mark.parametrize('bad_first', [True, False])
def test_sdgm_mixed_valid_and_malformed_batch_withdraws_source_credit(bad_first):
  authority = CarInterface(sdgm_params(alpha=True)).CS.steering_authority
  first_ns, second_ns = 1_000_000_000, 1_010_000_000
  valid = [(0x184, bytes((8,)) + bytes(7), 0), (0xC9, bytes(8), 0), (0xBE, bytes(6), 0)]
  malformed = [(0x184, b'', 0), (0xC9, bytes(7), 0), (0xBE, b'', 128)]
  first, second = (malformed, valid) if bad_first else (valid, malformed)
  authority.observe([(first_ns, first), (second_ns, second)])
  assert authority.status_ns == second_ns
  assert authority.status == -1
  assert authority.source_ns == {0xBE: second_ns if bad_first else first_ns}
  authority.observe([(second_ns + 1, valid)])
  assert authority.status == 1
  assert authority.source_ns == {0xC9: second_ns + 1, 0xBE: second_ns + 1}
