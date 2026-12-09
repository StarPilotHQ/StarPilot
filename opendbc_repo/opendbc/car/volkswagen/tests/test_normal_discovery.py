from unittest.mock import patch

import pytest

from opendbc.car.can_definitions import CanData
from opendbc.car.car_helpers import get_car
from opendbc.car.volkswagen.discovery import NORMAL_MQB_LAYOUT
from opendbc.car.volkswagen.mqbcan import volkswagen_mqb_meb_checksum
from opendbc.car.volkswagen.values import CAR
from opendbc.car.vin import VIN_UNKNOWN


@pytest.mark.parametrize('selection', ('fixed', 'environment', 'automatic', 'other'))
@pytest.mark.parametrize('layout', ('normal', 'missing', 'echo', 'wrong_dlc', 'bad_crc', 'no_counter_change'))
def test_fixed_golf_queries_normal_buses_with_live_mqb_layout(monkeypatch, selection, layout):
  monkeypatch.delenv('SKIP_FW_QUERY', raising=False)
  monkeypatch.delenv('FINGERPRINT', raising=False)
  identity = CAR.VOLKSWAGEN_GOLF_MK7
  forced = identity if selection == 'fixed' else None
  if selection == 'environment':
    monkeypatch.setenv('FINGERPRINT', identity)
  elif selection == 'other':
    forced = CAR.SEAT_ATECA_MK1

  wires = []
  for counter in (7, 8):
    frames = []
    for bus, address in sorted(NORMAL_MQB_LAYOUT):
      target = (bus, address) == (1, 0xFD)
      if target and layout == 'missing':
        continue
      data = bytearray((0, 7 if target and layout == 'no_counter_change' else counter, 0, 0, 0, 0, 0, 0))
      data[0] = volkswagen_mqb_meb_checksum(address, None, data)
      if target and layout == 'bad_crc':
        data[0] ^= 1
      if target and layout == 'wrong_dlc':
        data.pop()
      frames.append(CanData(address, bytes(data), bus + 128 if target and layout == 'echo' else bus))
    wires.append(frames)

  mux = []
  with (patch('opendbc.car.car_helpers.get_vin', return_value=(-1, -1, VIN_UNKNOWN)) as vin,
        patch('opendbc.car.car_helpers.get_fw_versions', return_value=[]) as fw,
        patch('opendbc.car.car_helpers.get_present_ecus', return_value=set()),
        patch('opendbc.car.car_helpers.get_fw_versions_ordered', return_value=[]),
        patch('opendbc.car.car_helpers.can_fingerprint', return_value=(None, {0: {0xAD: 8}, 1: {0xFD: 8}, 2: {}})),
        patch('opendbc.car.car_helpers.time.sleep')):
    car = get_car(lambda **_: wires, lambda _: None, mux.append, True, False, forced_candidate=forced)
  if layout == 'normal' and selection in ('fixed', 'environment'):
    assert mux and not any(mux)
    fw.assert_called_once()
    assert fw.call_args.kwargs == {'query_brand': 'volkswagen', 'normal_bus_only': True}
    assert vin.call_args.args[2] == (0, 1)
    assert car.CP.carFingerprint == identity
    assert car.CP.fingerprintSource == 'fixed'
    assert car.CP.networkLocation == 'gateway' and car.CP.transmissionType == 'automatic'
    assert car.CP.openpilotLongitudinalControl and car.CP.safetyConfigs[0].safetyParam == 1
  else:
    assert any(mux)
    fw.assert_not_called()
