import pytest

from opendbc.car import structs
from opendbc.car.can_definitions import CanData
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR, SubaruFlags
from opendbc.safety.tests.libsafety import libsafety_py


@pytest.mark.parametrize("car", [car for car in CAR if car.config.flags & SubaruFlags.LKAS_ANGLE])
@pytest.mark.parametrize("release", [False, True])
def test_angle_cancel(car, release):
  cp = CarInterface.get_params(car, {0: {}, 1: {}, 2: {}}, [], False, release, False)
  safety = libsafety_py.libsafety
  cfg = cp.safetyConfigs[0]
  assert safety.set_safety_hooks(cfg.safetyModel.raw, cfg.safetyParam) == 0
  safety.init_tests()
  assert safety.safety_fwd_hook(0, 0x390) == -1
  assert safety.safety_fwd_hook(2, 0x390) == 0

  def rx(data, bus=0):
    return safety.safety_rx_hook(libsafety_py.make_CANPacket(0x390, bus, data))

  def tx(data, bus=2):
    return safety.safety_tx_hook(libsafety_py.make_CANPacket(0x390, bus, data))

  stock = bytes.fromhex("8bfffffffffffeff")
  unbuckled = bytes.fromhex("8cffffffffffffff")
  assert not tx(unbuckled)
  assert rx(bytes.fromhex("8bffffffffffffff"))
  assert not tx(unbuckled)
  assert rx(bytes.fromhex("93000000000000"))
  assert not tx(bytes.fromhex("9300000000000000"))
  for i, (cancel, brake, aeb, expected) in enumerate(((False, False, False, stock), (True, False, False, unbuckled),
                                                       (True, True, False, stock), (True, False, True, stock))):
    ci = CarInterface(cp)
    ci.update([(1_000_000_000, [CanData(0x390, stock, 0)] * 2)])
    ci.CS.out.brakePressed = brake
    ci.CS.out.stockAeb = aeb
    cc = structs.CarControl(cruiseControl=structs.CarControl.CruiseControl(cancel=cancel)).as_reader()
    sends = [f for f in ci.apply(cc)[1] if f[0] in (0x221, 0x390)]
    assert sends == [(0x390, expected, 2)] * 2
    assert not ci.CS.out.seatbeltUnlatched
    assert not any(f[0] in (0x221, 0x390) for f in ci.apply(cc)[1])
    ci.update([])
    assert not any(f[0] in (0x221, 0x390) for f in ci.apply(cc)[1])
    safety.set_timer(i * 200_000)
    assert rx(stock) and rx(stock)
    assert not tx(expected, 0)
    assert not tx(expected, 1)
    assert not tx(expected[:-1])
    assert not tx(bytes.fromhex("8afffffffffffefe"))
    assert not tx(bytes.fromhex("8bffffffffffffff"))
    assert tx(expected) and tx(expected)
    assert not tx(expected)

  assert rx(unbuckled)
  assert not tx(stock)
  assert tx(unbuckled)
  assert rx(stock, 1)
  assert not tx(unbuckled)
  assert rx(stock)
  safety.set_timer(700_001)
  assert not tx(unbuckled)


@pytest.mark.parametrize("param", [16, 17, 145, 177, 209, 401, 465, 1041, 1169, 1425, 2065, 2225, 3089])
def test_angle_dashlights_options(param):
  safety = libsafety_py.libsafety
  assert safety.set_safety_hooks(structs.CarParams.SafetyModel.subaru, param) == 0
  safety.init_tests()
  stock = bytes.fromhex("8bfffffffffffeff")
  cancel = bytes.fromhex("8cffffffffffffff")
  assert safety.safety_fwd_hook(0, 0x390) == -1
  assert safety.safety_rx_hook(libsafety_py.make_CANPacket(0x390, 0, stock))
  assert safety.safety_tx_hook(libsafety_py.make_CANPacket(0x390, 2, cancel))
  assert safety.set_safety_hooks(structs.CarParams.SafetyModel.subaru, 0) == 0
  assert safety.safety_fwd_hook(0, 0x390) == 2
  assert not safety.safety_tx_hook(libsafety_py.make_CANPacket(0x390, 2, cancel))
