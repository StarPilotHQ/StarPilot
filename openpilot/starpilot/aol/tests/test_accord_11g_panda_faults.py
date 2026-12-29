"""Accord 11G: the CAN2 startup interrupt-rate diagnostic does not block a marked Always On Lateral car.

Drive 2026-12-23: while the car was identified, bus 1 took a burst of CAN errors (16587 interrupts/s against
the 16000 limit). The Panda latched interruptRateCan2 until reboot and openpilot showed "Controls Mismatch"
for the whole drive, on 5 of 7 drives.
"""
import pytest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from openpilot.cereal import log
from openpilot.starpilot.aol.panda_faults import blocking_fault_list, blocking_fault_mask

CAN2 = log.PandaState.FaultType.interruptRateCan2


def accord(alpha=False, hybrid=True, marked=True):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  if hybrid:
    fingerprint[0][0x184] = 8
  cp = CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], alpha, False, False)
  cp.fingerprintSource = structs.CarParams.FingerprintSource.fw
  if marked:
    # what card does once Always On Lateral is armed
    cp.alternativeExperience = 32
    if alpha:
      cp.safetyConfigs[0].safetyParam = 114
  return cp


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('hybrid', (False, True))
def test_can2_startup_diagnostic_does_not_block(alpha, hybrid):
  cp = accord(alpha, hybrid)
  assert cp.openpilotLongitudinalControl == alpha
  assert cp.safetyConfigs[0].safetyParam == (114 if alpha else 80)
  assert not blocking_fault_mask(1 << 3, cp)
  assert not blocking_fault_list([CAN2], cp)


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('fault,value', tuple(log.PandaState.FaultType.schema.enumerants.items()))
def test_every_other_fault_still_blocks(alpha, fault, value):
  cp = accord(alpha)
  blocks = fault != 'interruptRateCan2'
  assert blocking_fault_mask(1 << value, cp) == blocks
  assert blocking_fault_mask((1 << value) | (1 << 3), cp) == blocks
  assert blocking_fault_list([value], cp) == blocks
  assert blocking_fault_list([CAN2, value], cp) == blocks


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('mutation', ('unmarked', 'can_fingerprint', 'fixed', 'two_pandas', 'wrong_word', 'other_model'))
def test_only_the_marked_single_panda_firmware_identified_car_is_exempt(alpha, mutation):
  cp = accord(alpha, marked=mutation != 'unmarked')
  if mutation == 'can_fingerprint':
    cp.fingerprintSource = structs.CarParams.FingerprintSource.can
  elif mutation == 'fixed':
    cp.fingerprintSource = structs.CarParams.FingerprintSource.fixed
  elif mutation == 'two_pandas':
    cp.safetyConfigs = [cp.safetyConfigs[0].to_dict(), cp.safetyConfigs[0].to_dict()]
  elif mutation == 'wrong_word':
    cp.safetyConfigs[0].safetyParam = 82 if alpha else 112
  elif mutation == 'other_model':
    cp.safetyConfigs[0].safetyModel = structs.CarParams.SafetyModel.hondaNidec
  assert blocking_fault_mask(1 << 3, cp)
  assert blocking_fault_list([CAN2], cp)
