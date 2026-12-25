from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.fingerprints import FW_VERSIONS
from opendbc.car.hyundai.hyundaican import create_lkas11, hyundai_checksum
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR


def i30_params(*, is_release=False, wrong_firmware=None):
  model = CAR.HYUNDAI_I30_2026
  fp = gen_empty_fingerprint()
  fp[2].update(dict.fromkeys((0x340, 0x420, 0x421, 0x485), 8))
  firmware = [structs.CarParams.CarFw.new_message(ecu=int(ecu), address=address, subAddress=subaddress or 0,
                                                  fwVersion=versions[0] + b'X' if ecu == wrong_firmware else versions[0])
              for (ecu, address, subaddress), versions in FW_VERSIONS[model].items()]
  return CarInterface.get_params(model, fp, firmware, False, is_release, False)


@pytest.mark.parametrize('is_release', (False, True))
def test_i30_steers_with_known_firmware_only(is_release):
  cp = i30_params(is_release=is_release)
  assert not cp.dashcamOnly
  assert cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hyundai
  assert cp.safetyConfigs[0].safetyParam == 0x6200
  assert not cp.openpilotLongitudinalControl
  for ecu in (key[0] for key in FW_VERSIONS[CAR.HYUNDAI_I30_2026]):
    cp = i30_params(is_release=is_release, wrong_firmware=ecu)
    assert cp.dashcamOnly
    assert cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.noOutput


def i30_interface():
  model = CAR.HYUNDAI_I30_2026
  fp = gen_empty_fingerprint()
  fp[2].update(dict.fromkeys((0x340, 0x420, 0x421, 0x485), 8))
  firmware = [structs.CarParams.CarFw.new_message(ecu=int(ecu), address=address, subAddress=subaddress or 0, fwVersion=versions[0])
              for (ecu, address, subaddress), versions in FW_VERSIONS[model].items()]
  cp = CarInterface.get_params(model, fp, firmware, False, False, False)
  return CarInterface(cp)



def test_i30_yields_to_factory_camera_before_sending_any_torque():
  ci = i30_interface()
  assert ci.CC.params.STEER_MAX == 320
  assert ci.CP.safetyConfigs[0].safetyParam == 0x6200
  assert ci.CP.minSteerSpeed == 0
  state = structs.CarState.new_message(vEgo=12)
  state.cruiseState.enabled = True
  ci.CS.out = state.as_reader()
  control = structs.CarControl.new_message(enabled=True, latActive=True)
  control.actuators.torque = 0.5
  cc = control.as_reader()
  ci.CS.lkas11 = dict.fromkeys(ci.can_parsers[Bus.cam].vl['LKAS11'], 0)
  idle_camera = ci.CS.lkas11.copy()

  for _ in range(6):
    output, send = ci.CC.update(cc, ci.CS, 0)
    assert [packet[0] for packet in send] == [0x340]
  assert output.torqueOutputCan > ci.CC.params.STEER_DELTA_UP

  for field, value in (('CF_Lkas_ActToi', 1), ('CR_Lkas_StrToqReq', -3), ('CF_Lkas_ToiFlt', 1)):
    ci.CS.lkas11 = {**idle_camera, field: value}
    output, send = ci.CC.update(cc, ci.CS, 0)
    assert not send and output.torqueOutputCan == 0
    ci.CS.lkas11 = idle_camera.copy()
    output, send = ci.CC.update(cc, ci.CS, 0)
    assert [packet[0] for packet in send] == [0x340]
    assert output.torqueOutputCan == ci.CC.params.STEER_DELTA_UP

  state.cruiseState.enabled = False
  ci.CS.out = state.as_reader()
  output, send = ci.CC.update(cc, ci.CS, 0)
  assert not send and output.torqueOutputCan == 0


@pytest.mark.parametrize("camera_state,camera_warning,camera_fault,steer_req,expected", [
  (0, 0, False, True, (3, 0)),
  (1, 0, False, True, (3, 0)),
  (3, 0, False, True, (3, 0)),
  (2, 0, False, True, (3, 0)),
  (4, 0, False, True, (3, 0)),
  (5, 0, False, True, (5, 0)),
  (6, 0, False, True, (6, 0)),
  (7, 0, False, True, (7, 0)),
  (2, 4, False, True, (2, 4)),
  (4, 0, True, True, (4, 0)),
  (1, 4, False, True, (1, 4)),
  (15, 15, False, True, (15, 15)),
  (0, 0, True, True, (0, 0)),
  (0, 0, False, False, (0, 0)),
])
def test_i30_lkas_hud_uses_host_state_only_with_a_healthy_idle_camera(camera_state, camera_warning, camera_fault, steer_req, expected):
  packer = CANPacker("hyundai_can_generated")
  cp = SimpleNamespace(carFingerprint=CAR.HYUNDAI_I30_2026)
  camera = {"CF_Lkas_LdwsSysState": camera_state, "CF_Lkas_SysWarning": camera_warning, "CF_Lkas_ToiFlt": camera_fault}

  _, data, _ = create_lkas11(packer, 2, cp, 10, steer_req, False, {
    **camera, "CF_Lkas_ActToi": False, "CR_Lkas_StrToqReq": 0}, False, 3, True, True, True, 0, 0)

  assert ((data[0] >> 2) & 15, (data[0] >> 6) | ((data[1] & 3) << 2)) == expected
  assert bool(data[3] & 16) == camera_fault
  assert data[6] == hyundai_checksum(data[:6] + data[7:])



@pytest.mark.parametrize("idle_state", (0, 1, 2, 3, 4))
def test_i30_replaces_15_15_only_after_a_healthy_steering_handoff(idle_state):
  ci = i30_interface()
  state = structs.CarState.new_message(vEgo=16, canValid=True)
  state.cruiseState.enabled = True
  control = structs.CarControl.new_message(enabled=True, latActive=True)
  control.hudControl.leftLaneVisible = control.hudControl.rightLaneVisible = True
  quiet = dict.fromkeys(ci.can_parsers[Bus.cam].vl["LKAS11"], 0)
  quiet["CF_Lkas_LdwsSysState"] = idle_state
  warning = {**quiet, "CF_Lkas_LdwsSysState": 15, "CF_Lkas_SysWarning": 15}

  def send(camera):
    ci.CS.lkas11 = camera
    ci.CS.out = state.as_reader()
    _, frames = ci.CC.update(control.as_reader(), ci.CS, 0)
    _, data, _ = frames[0]
    assert data[6] == hyundai_checksum(data[:6] + data[7:])
    return (data[0] >> 2) & 15, (data[0] >> 6) | ((data[1] & 3) << 2)

  assert send(warning) == (15, 15)
  assert send(quiet) == (3, 0)
  assert send(warning) == (3, 0)

  control.hudControl.visualAlert = structs.CarControl.HUDControl.VisualAlert.steerRequired
  assert send(warning) == (3, 3)
  control.hudControl.visualAlert = structs.CarControl.HUDControl.VisualAlert.none

  # Scheduled EPS request cuts still clear ActToi and set the Toi fault bit.
  # Only the redundant camera cluster warning stays under display ownership.
  frames = ci.CC.create_can_msgs(False, 0, True, 0, 0, False, control.hudControl, control.actuators, ci.CS, control)
  _, inactive, _ = frames[0]
  assert ((inactive[0] >> 2) & 15, (inactive[0] >> 6) | ((inactive[1] & 3) << 2)) == (3, 0)
  assert inactive[3] & 0x18 == 0x10
  assert send(warning) == (3, 0)

  state.steerFaultTemporary = True
  assert send(warning) == (15, 15)
  state.steerFaultTemporary = False
  assert send(warning) == (15, 15)

  assert send(quiet) == (3, 0)
  assert send({**warning, "CF_Lkas_SysWarning": 4}) == (15, 4)
  assert send(warning) == (15, 15)
