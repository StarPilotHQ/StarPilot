from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.fingerprints import FW_VERSIONS
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR


def test_i30_yields_to_factory_camera_before_sending_any_torque():
  model = CAR.HYUNDAI_I30_2026
  fp = gen_empty_fingerprint()
  fp[2].update(dict.fromkeys((0x340, 0x420, 0x421, 0x485), 8))
  firmware = [structs.CarParams.CarFw.new_message(ecu=int(ecu), address=address, subAddress=subaddress or 0, fwVersion=versions[0])
              for (ecu, address, subaddress), versions in FW_VERSIONS[model].items()]
  cp = CarInterface.get_params(model, fp, firmware, False, False, False)
  ci = CarInterface(cp)
  assert ci.CC.params.STEER_MAX == 90
  assert cp.safetyConfigs[0].safetyParam == 0x6200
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
