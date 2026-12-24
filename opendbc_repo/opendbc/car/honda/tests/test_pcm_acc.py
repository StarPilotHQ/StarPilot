"""Clarity with a pedal: the PCM stays in ACC while openpilot is engaged."""
import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.honda import pcm_acc
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.tests.test_nidec_interceptor import source_frames
from opendbc.car.honda.values import CAR, DBC

T0 = 1_000_000_000
DT = 10_000_000


class PcmAccPacker:
  """the interceptor tests' packer with POWERTRAIN_DATA ACC_STATUS set to the PCM state under test"""
  def __init__(self, identity, acc_status, overrides=None):
    self.packer = CANPacker(DBC[identity][Bus.pt])
    self.overrides = {**(overrides or {}), "POWERTRAIN_DATA": {"ACC_STATUS": acc_status}}

  def make_can_msg(self, name, bus, values):
    return self.packer.make_can_msg(name, bus, {**values, **self.overrides.get(name, {})})


def params(identity=CAR.HONDA_CLARITY, *, pedal=True, hybrid=True):
  fp = gen_empty_fingerprint()
  fp[0][0x1A3] = 8
  if pedal:
    fp[0][0x201] = 6
  if hybrid:
    fp[0][0x184] = 8
  return CarInterface.get_params(identity, fp, [], False, False, False)


def drive(acc_status, *, cp=None, pedal=True, ticks=50, overrides=None):
  cp = params(pedal=pedal) if cp is None else cp
  ci = CarInterface(cp)
  packer = PcmAccPacker(cp.carFingerprint, acc_status, overrides)
  for tick in range(ticks):
    cs = ci.update([(T0 + tick * DT, source_frames(cp, packer, tick, sensor=pedal))])
  return cp, ci, cs


def apply(ci, enabled, long_active, accel, cancel=False, ticks=20, state="pid"):
  command = structs.CarControl(enabled=enabled, longActive=long_active)
  command.actuators.accel = accel
  command.actuators.longControlState = state
  command.cruiseControl.cancel = cancel
  brake, hud = [], []
  for tick in range(ticks):
    _, frames = ci.apply(command.as_reader(), T0 + (60 + tick) * DT)
    brake += [f for f in frames if f[0] == 0x1FA]
    hud += [f for f in frames if f[0] == 0x30C]
  return brake, hud


def hud_values(frame):
  parser = CANParser(DBC[CAR.HONDA_CLARITY][Bus.pt], [("ACC_HUD", 10)], 0)
  parser.update([(T0, [frame])])
  return parser.vl["ACC_HUD"]


def cancelled(frame):
  return bool((frame[1][2] >> 1) & 1)


@pytest.mark.parametrize("identity, pedal, hybrid, expected", [
  (CAR.HONDA_CLARITY, True, True, True), (CAR.HONDA_CLARITY, False, True, False),
  (CAR.HONDA_CLARITY, True, False, False), (CAR.HONDA_CIVIC, True, True, False)])
def test_only_a_hybrid_clarity_with_a_pedal(identity, pedal, hybrid, expected):
  ci = CarInterface(params(identity, pedal=pedal, hybrid=hybrid))
  assert ci.CC.keep_pcm_acc == expected and ci.CS.keep_pcm_acc == expected


def test_hud_gas_follows_stock_braking_values():
  assert pcm_acc.hud_gas(0.0) == 38
  assert pcm_acc.hud_gas(6.5 * CV.MPH_TO_MS) == 62
  assert pcm_acc.hud_gas(60 * CV.MPH_TO_MS) == 98
  values = [pcm_acc.hud_gas(v * CV.MPH_TO_MS) for v in range(70)]
  assert values == sorted(values)


@pytest.mark.parametrize("pedal", [False, True])
def test_pcm_acc_is_hidden_from_openpilot_only_with_a_pedal(pedal):
  _, ci, cs = drive(1, pedal=pedal)
  assert ci.CS.pcm_acc_active
  assert cs.cruiseState.enabled == (not pedal)


def test_passive_reports_the_pcm_state():
  cp, ci, cs = drive(1)
  assert not cs.cruiseState.enabled
  cp.passive = True
  cs = ci.update([(T0 + 50 * DT, source_frames(cp, PcmAccPacker(CAR.HONDA_CLARITY, 1), 50))])
  assert cs.cruiseState.enabled


def test_engaged_keeps_pcm_acc_with_the_stock_braking_hud():
  _, ci, cs = drive(1)
  brake, hud = apply(ci, enabled=True, long_active=True, accel=-1.0)
  assert brake and not any(cancelled(f) for f in brake)
  values = hud_values(hud[-1])
  assert values["PCM_SPEED"] == 0
  assert values["PCM_GAS"] == pcm_acc.hud_gas(cs.vEgo) > 0


@pytest.mark.parametrize("acc_status", [0, 1])
def test_disengaged_cancels_only_an_active_pcm_acc(acc_status):
  _, ci, _ = drive(acc_status)
  brake, hud = apply(ci, enabled=False, long_active=False, accel=0.0)
  assert brake and all(cancelled(f) == bool(acc_status) for f in brake)
  assert hud_values(hud[-1])["PCM_GAS"] == 0


def test_driver_gas_override_keeps_pcm_acc_and_zeroes_hud_gas():
  _, ci, _ = drive(1)
  brake, hud = apply(ci, enabled=True, long_active=False, accel=0.0)
  assert brake and not any(cancelled(f) for f in brake)
  assert hud_values(hud[-1])["PCM_GAS"] == 0


def test_another_pedal_honda_is_unchanged():
  _, ci, cs = drive(1, cp=params(CAR.HONDA_CIVIC))
  assert cs.cruiseState.enabled
  brake, hud = apply(ci, enabled=True, long_active=True, accel=-1.0, cancel=True)
  assert brake and all(cancelled(f) for f in brake)
  assert hud_values(hud[-1])["PCM_GAS"] == 0
