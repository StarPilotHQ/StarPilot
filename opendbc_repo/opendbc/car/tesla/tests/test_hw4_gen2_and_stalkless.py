"""2026 Model Y (HW4 gen2, lukasloetkolben) detection and the stalkless Model 3 flag."""
import re

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.tesla.carstate import CarState
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.radar_interface import RADAR_START_ADDR
from opendbc.car.tesla.values import CANBUS, CAR, FW_QUERY_CONFIG, TeslaFlags, TeslaSafetyFlags

ButtonType = structs.CarState.ButtonEvent.Type


def params(car, **buses):
  fingerprint = gen_empty_fingerprint()
  fingerprint[CANBUS.autopilot_party][0x489] = 8
  for bus, addrs in buses.items():
    for addr in addrs:
      fingerprint[getattr(CANBUS, bus)][addr] = 8
  return CarInterface.get_params(car, fingerprint, [], True, False, False)


def test_hw4_gen2_detection():
  cp = params(CAR.TESLA_MODEL_Y)
  assert not cp.flags & (TeslaFlags.HW4_GEN2 | TeslaFlags.HW4_GEN2_VEHICLE_BUS)
  cp = params(CAR.TESLA_MODEL_Y, autopilot_party=[0x399])
  assert cp.flags & TeslaFlags.HW4_GEN2 and not cp.flags & TeslaFlags.HW4_GEN2_VEHICLE_BUS
  assert cp.safetyConfigs[0].safetyParam == TeslaSafetyFlags.HW4_GEN2 | TeslaSafetyFlags.LONG_CONTROL
  cp = params(CAR.TESLA_MODEL_Y, autopilot_party=[0x399], vehicle=[0x3F5, RADAR_START_ADDR])
  assert cp.flags & TeslaFlags.HW4_GEN2_VEHICLE_BUS
  assert cp.radarUnavailable, 'the tapped vehicle bus carries an unrelated RADAR_START_ADDR'
  assert Bus.adas in CarState.get_can_parsers(cp)
  # only a Model Y
  assert not params(CAR.TESLA_MODEL_3, autopilot_party=[0x399]).flags & TeslaFlags.HW4_GEN2


def test_hw4_gen2_never_requires_ui_warning_or_das_status():
  # A read registers the message with the parser; the gen2 car sends neither, so it would never be CAN-valid
  cp = params(CAR.TESLA_MODEL_Y, autopilot_party=[0x399], vehicle=[0x3F5])
  cs = CarState(cp)
  parsers = CarState.get_can_parsers(cp)
  cs.update(parsers)
  party = set(parsers[Bus.party].vl)
  ap = set(parsers[Bus.ap_party].vl)
  assert 'UI_warning' not in party and 'DAS_status' not in ap
  assert 'DAS_statusGen2' in ap and 'VehicleState' in party and 'DAS_settings' in party


def test_hw4_gen2_doors():
  cp = params(CAR.TESLA_MODEL_Y, autopilot_party=[0x399])
  cs = CarState(cp)
  parsers = CarState.get_can_parsers(cp)
  for door_open in (0, 1, 0):
    parsers[Bus.party].vl["VehicleState"]["anyDoorOpen"] = door_open
    assert cs.update(parsers).doorOpen == bool(door_open)


def test_hw4_gen2_seatbelt_is_the_drivers_and_only_from_page_0():
  cp = params(CAR.TESLA_MODEL_Y, autopilot_party=[0x399], vehicle=[0x3F5])
  cs = CarState(cp)
  parsers = CarState.get_can_parsers(cp)
  status = parsers[Bus.adas].vl["VCFRONT_vehicleStatus"]

  def unlatched(page, buckled):
    status.update({"VCFRONT_vehicleStatusIndex": page, "VCFRONT_driverBuckleStatus": buckled})
    return cs.update(parsers).seatbeltUnlatched
  assert unlatched(1, 1), 'unlatched until page 0 is seen'
  assert not unlatched(0, 1)
  assert not unlatched(1, 0), 'other pages carry other signals'
  assert unlatched(0, 0)


def test_stalkless_cancel_only_with_cruise_on():
  cp = params(CAR.TESLA_MODEL_3, vehicle=[0x3DF])
  cs = CarState(cp)
  parsers = CarState.get_can_parsers(cp)

  def step(acc_state, cruise):
    parsers[Bus.ap_party].vl["DAS_control"]["DAS_accState"] = acc_state
    parsers[Bus.party].vl["DI_state"]["DI_cruiseState"] = 2 if cruise else 1
    return [(event.type, event.pressed) for event in cs.update(parsers).buttonEvents if event.type == ButtonType.cancel]
  assert step(4, False) == []
  assert step(13, False) == [], 'cruise off: the DAS sends it on brake and accelerator presses too'
  assert step(13, True) == [], 'cruise coming on with it already up is not a press'
  assert step(4, True) == []
  assert step(13, True) == [(ButtonType.cancel, True)]
  assert step(13, False) == [], 'held while the car drops cruise'
  assert step(4, False) == [(ButtonType.cancel, False)]


def test_stalkless_only_on_a_model_3_with_the_vehicle_bus_and_no_stalk():
  assert params(CAR.TESLA_MODEL_3, vehicle=[0x3DF]).flags & TeslaFlags.STALKLESS
  assert not params(CAR.TESLA_MODEL_3, vehicle=[0x3DF, 0x229]).flags & TeslaFlags.STALKLESS, 'has a right stalk'
  assert not params(CAR.TESLA_MODEL_3).flags & TeslaFlags.STALKLESS, 'no vehicle bus: cannot tell'
  assert not params(CAR.TESLA_MODEL_Y, vehicle=[0x3DF]).flags & TeslaFlags.STALKLESS


def test_hw4_5_firmware_ids_parse():
  for fw in (b'TeMYG4_Main_0.0.0 (78),Y4OC.E80.003.07.0', b'TeMYG4_Main_0.0.0 (78),Y4003.06.0'):
    assert re.fullmatch(FW_QUERY_CONFIG.fw_version_regex, fw), fw
