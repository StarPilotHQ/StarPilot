from unittest import mock

from opendbc.car import car_helpers, gen_empty_fingerprint
from opendbc.car.ford.discovery import CAMERA_STEERING_LAYOUT, NORMAL_BUS0_LAYOUT, essential_ecu_count, normal_bus_layout_present
from opendbc.car.ford.values import CAR
from opendbc.car.fw_versions import VERSIONS
from opendbc.car.structs import CarParams

VIN = '1FTVW1EL3NWG00001'


def lightning_fw(*addresses):
  fw = []
  for (ecu, address, subaddress), versions in VERSIONS['ford'][CAR.FORD_F_150_LIGHTNING_MK1].items():
    if addresses and address not in addresses:
      continue
    fw.append(CarParams.CarFw(ecu=ecu, fwVersion=versions[0], address=address, subAddress=subaddress or 0,
                              responseAddress=address + 8, request=[b'\x22\xf1\x88'], brand='ford', bus=0))
  return fw


def ford_finger():
  finger = gen_empty_fingerprint()
  for (bus, address), length in (NORMAL_BUS0_LAYOUT | {(2, 0x3D6): CAMERA_STEERING_LAYOUT[(2, 0x3D6)]}).items():
    finger[bus][address] = length
  return finger


def discover(scan_fw, retry_fw, finger, *, passive_brand=None):
  retry = mock.Mock(side_effect=lambda *a, **k: list(retry_fw))
  with mock.patch.dict(car_helpers.os.environ, {'FINGERPRINT': '', 'SKIP_FW_QUERY': '', 'DISABLE_FW_CACHE': ''}), \
       mock.patch.object(car_helpers.time, 'sleep'), \
       mock.patch.object(car_helpers, 'normal_bus_query_brand', return_value=passive_brand), \
       mock.patch.object(car_helpers, 'get_vin', return_value=(0x7e8, 0, VIN)), \
       mock.patch.object(car_helpers, 'get_present_ecus', return_value=set()), \
       mock.patch.object(car_helpers, 'get_fw_versions_ordered', return_value=list(scan_fw)), \
       mock.patch.object(car_helpers, 'get_fw_versions', retry), \
       mock.patch.object(car_helpers, 'can_fingerprint', return_value=(None, finger)):
    result = car_helpers.fingerprint(lambda **k: [], lambda msgs: None, lambda on: None, None)
  return result, retry


def test_helpers_read_ford_layout_and_essential_ecus():
  assert normal_bus_layout_present(ford_finger())
  assert not normal_bus_layout_present(gen_empty_fingerprint())
  assert essential_ecu_count(lightning_fw(0x760)) == 1


def test_cold_wake_partial_scan_retries_and_identifies_lightning():
  (car_fingerprint, _, _, car_fw, source, exact), retry = discover(lightning_fw(0x760), lightning_fw(), ford_finger())
  assert retry.called
  assert car_fingerprint == CAR.FORD_F_150_LIGHTNING_MK1
  assert source == CarParams.FingerprintSource.fw
  assert len({(fw.address, fw.subAddress) for fw in car_fw}) == len(car_fw)


def test_complete_scan_does_not_retry():
  (car_fingerprint, *_), retry = discover(lightning_fw(), [], ford_finger())
  assert not retry.called
  assert car_fingerprint == CAR.FORD_F_150_LIGHTNING_MK1


def test_non_ford_layout_does_not_retry():
  (_, *_), retry = discover([], lightning_fw(), gen_empty_fingerprint())
  assert not retry.called
