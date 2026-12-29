import math
import time
from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker
from opendbc.car import ACCELERATION_DUE_TO_GRAVITY, Bus, gen_empty_fingerprint, structs
from opendbc.car.honda.bosch_longitudinal import BoschLongitudinal, qualified
from opendbc.car.honda.hondacan import CanBus, create_acc_commands
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR, DBC, CarControllerParams


def owner(identity=CAR.HONDA_ACCORD):
  cp = CarInterface.get_params(identity, gen_empty_fingerprint(), [], True, False, False)
  assert qualified(cp)
  return BoschLongitudinal(cp, CarControllerParams(cp))


def inputs(speed=0.0, measured=0.0, active=True, state="pid", gas=False, brake=False):
  cc = structs.CarControl(longActive=active)
  cc.actuators.longControlState = state
  cs = SimpleNamespace(out=SimpleNamespace(vEgo=speed, aEgo=measured, gasPressed=gas, brakePressed=brake))
  return cc, cs


def test_pitch_observation_retains_odd_frame_sample_for_next_command():
  controller = owner()
  controller.observe_orientation((0.0, 0.1, 0.0))
  controller.observe_orientation(())
  cc, cs = inputs(state="off")
  result = controller.update(cc, cs, 0.0)
  assert result[2] == pytest.approx(math.sin(0.1) * ACCELERATION_DUE_TO_GRAVITY)
  controller.observe_orientation((0.0, -0.1, 0.0))
  assert controller.update(cc, cs, 0.0)[2] < 0


def test_disabled_update_preserves_original_gas_ramp_without_requesting_brakes():
  controller = owner()
  cc, cs = inputs(active=False, state="off")
  controller.observe_orientation((0.0, 0.2, 0.0))
  first = controller.update(cc, cs, 0.0)
  second = controller.update(cc, cs, 0.0)
  assert first[1] == 60.0
  assert second[1] == 120.0
  assert first[3] is second[3] is False
  assert controller.bosch_gas_factor == controller.bosch_wind_factor == 1.0


@pytest.mark.parametrize("identity,rate", ((CAR.HONDA_ACCORD, 50.0), (CAR.HONDA_INSIGHT, 150.0),
                                         (CAR.ACURA_RDX_3G, 300.0), (CAR.ACURA_RDX_3G_MMR, 300.0)))
def test_learning_uses_actual_vehicle_rate_and_driver_gas_override(identity, rate):
  controller = owner(identity)
  cc, cs = inputs(measured=0.5)
  controller.update(cc, cs, 1.0)
  assert controller.bosch_gas_factor == pytest.approx(1.0 + 0.5 / rate)
  previous = controller.bosch_gas_factor
  cs.out.gasPressed = True
  controller.update(cc, cs, 1.0)
  assert controller.bosch_gas_factor == previous


def test_braking_hysteresis_stopping_and_inactive_release():
  controller = owner()
  cc, cs = inputs(state="off")
  assert controller.update(cc, cs, -0.13)[3]
  assert controller.update(cc, cs, -0.03)[3]
  assert not controller.update(cc, cs, -0.01)[3]
  cc.actuators.longControlState = "stopping"
  assert controller.update(cc, cs, 0.1)[3]
  cc.longActive = False
  assert not controller.update(cc, cs, 0.0)[3]


def test_saved_factors_keep_shared_learner_range_and_reject_invalid_values():
  controller = owner()
  controller.set_factors(0.01, 5.0)
  assert (controller.bosch_gas_factor, controller.bosch_wind_factor) == (0.01, 5.0)
  controller.set_factors(float("nan"), float("inf"))
  assert (controller.bosch_gas_factor, controller.bosch_wind_factor) == (1.0, 1.0)


def test_actual_controller_captures_pitch_on_non_transmit_frame():
  cp = CarInterface.get_params(CAR.HONDA_ACCORD, gen_empty_fingerprint(), [], True, False, False)
  ci = CarInterface(cp)
  ci.update([])
  command = structs.CarControl()
  command.actuators.longControlState = "off"
  ci.apply(command.as_reader(), 1_000_000_000)
  command.orientationNED = [0.0, 0.1, 0.0]
  ci.apply(command.as_reader(), 1_010_000_000)
  command.orientationNED = []
  ci.apply(command.as_reader(), 1_020_000_000)
  assert ci.CC.bosch_longitudinal.pitch == pytest.approx(0.1)
  assert ci.CC.bosch_longitudinal.bosch_last_gas > 0.0


def test_actual_configure_loads_typed_factors_without_startup_rewrite():
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.starpilot.controller_extensions import configure_controller

  with OpenpilotPrefix():
    saved = Params()
    saved.put("HondaGasFactorParams", 1.25, block=True)
    saved.put("HondaWindFactorParams", 0.85, block=True)
    cp = CarInterface.get_params(CAR.HONDA_ACCORD, gen_empty_fingerprint(), [], True, False, False)
    ci = CarInterface(cp)
    configure_controller(ci, saved)
    learning = ci.CC.bosch_learning_params
    assert learning.owner is ci.CC.bosch_longitudinal
    assert (learning.owner.bosch_gas_factor, learning.owner.bosch_wind_factor) == (1.25, 0.85)
    learning.owner.set_factors(1.1, 0.9)
    learning.persist(0)
    learning.persist(5999)
    assert saved.get("HondaGasFactorParams") == 1.25
    assert saved.get("HondaWindFactorParams") == 0.85
    learning.persist(6000)
    deadline = time.monotonic() + 2.0
    while saved.get("HondaWindFactorParams") != 0.9 and time.monotonic() < deadline:
      time.sleep(0.01)
    assert saved.get("HondaGasFactorParams") == pytest.approx(1.1)
    assert saved.get("HondaWindFactorParams") == pytest.approx(0.9)
    writes = []
    learning.params = SimpleNamespace(put=lambda *args: writes.append(args))
    learning.persist(12000)
    assert writes == []
    learning.owner.set_factors(1.2, 0.9)
    learning.persist(18000)
    assert writes == [("HondaGasFactorParams", 1.2), ("HondaWindFactorParams", 0.9)]


@pytest.mark.parametrize("identity,hybrid,enabled,active,accel,braking,stopping_counter,assist", (
  (CAR.HONDA_CIVIC_2022, True, True, True, -2.60, True, 0, True),
  (CAR.HONDA_CIVIC_2022, True, True, True, -2.74, True, 0, True),
  (CAR.HONDA_CIVIC_2022, True, True, True, -0.3, True, 50, True),
  (CAR.HONDA_CIVIC_2022, True, True, True, -0.1, False, 0, False),
  (CAR.HONDA_CIVIC_2022, True, True, True, 0.4, True, 0, False),
  (CAR.HONDA_CIVIC_2022, True, True, False, -2.6, True, 201, False),
  (CAR.HONDA_CIVIC_2022, True, False, True, -2.6, True, 0, False),
  (CAR.HONDA_CIVIC_2022, False, True, True, -2.6, True, 0, False),
  (CAR.HONDA_CIVIC_2022, False, True, True, -0.3, True, 201, True),
  (CAR.ACURA_ADX, False, True, True, -2.6, True, 0, False),
))
def test_radarless_civic_hybrid_brake_assist(identity, hybrid, enabled, active, accel, braking, stopping_counter, assist):
  fingerprint = gen_empty_fingerprint()
  if hybrid:
    fingerprint[0][0x184] = 8
  cp = CarInterface.get_params(identity, fingerprint, [], True, False, False)
  packer = CANPacker(DBC[identity][Bus.pt])
  ((address, data, bus),) = create_acc_commands(packer, CanBus(cp), enabled, active, accel, 0, stopping_counter, cp, braking=braking)
  assert (address, bus, len(data)) == (0x1C8, 0, 8)
  command = int.from_bytes(data[:2], 'big', signed=True) >> 4
  assert command * 0.01 == pytest.approx(accel if active else 0)
  assert bool(data[1] & 4) == enabled
  assert bool(data[1] & 1) == assist


def accord_hybrid():
  fingerprint = gen_empty_fingerprint()
  fingerprint[1][0x184] = 8
  cp = CarInterface.get_params(CAR.HONDA_ACCORD, fingerprint, [], True, False, False)
  return BoschLongitudinal(cp, CarControllerParams(cp))


@pytest.mark.parametrize("speed,target,pitch,expected", (
  (0.68, -0.39, 0.045, -0.69),
  (0.47, -0.33, 0.0, -0.63),
  (0.77, -0.35, 0.0, -0.608),
  (0.60, -2.6, 0.05, -2.6),
))
def test_accord_hybrid_final_braking(speed, target, pitch, expected):
  controller = accord_hybrid()
  controller.observe_orientation((0., pitch, 0.))
  cc, cs = inputs(speed, measured=0.1)
  cp = controller.CP
  packer = CANPacker(DBC[CAR.HONDA_ACCORD][Bus.pt])
  for state, counter in (("pid", 0), ("stopping", 1)):
    cc.actuators.longControlState = state
    accel, gas, force, braking = controller.update(cc, cs, target)
    assert accel == pytest.approx(expected)
    _, (address, data, _) = create_acc_commands(packer, CanBus(cp), True, True, accel, gas, counter, cp, force, braking)
    assert address == 0x1DF
    assert int.from_bytes(data[:2], "big", signed=True) == -30000
    assert (int.from_bytes(data[3:5], "big", signed=True) >> 5) == round(expected * 100)
    assert data[4] & 0x1C == (0x0C if counter else 0x14)
  assert controller.bosch_gas_factor == controller.bosch_wind_factor == 1.0
  cc.actuators.longControlState = "pid"
  assert not controller.update(cc, cs, 0.5)[3]


@pytest.mark.parametrize("kwargs,target", (
  ({"speed": 1.2}, -0.4), ({"speed": 0.5}, -0.1), ({"speed": 0.5}, 0.5),
  ({"active": False}, -0.4), ({"gas": True}, -0.4), ({"brake": True}, -0.4), ({"state": "off"}, -0.4),
))
def test_accord_hybrid_creep_exclusions(kwargs, target):
  cc, cs = inputs(**kwargs)
  assert accord_hybrid().update(cc, cs, target) == owner().update(cc, cs, target)
  assert owner().update(*inputs(0.5), -0.4)[0] == -0.4
