from unittest.mock import patch

import pytest

from opendbc.car import fw_versions, structs, vin
from opendbc.car.can_definitions import CanData
from opendbc.car.car_helpers import fingerprint
from opendbc.car.fw_query_definitions import StdQueries
from opendbc.car.rivian.values import CAR


# Recorded before the OBD switch on the affected GEN1 R1T.
FRAMES = [CanData(address, bytes.fromhex(data), bus) for bus, address, data in (
  (0, 0x150, 'f0524425900cba'),
  (0, 0x380, '7d43756040'),
  (0, 0x321, '720d2033530100'),
  (2, 0x100, 'b90d000000000000'),
  (2, 0x120, 'e30d80015a400490'),
)]
EPS_FW = b'R1TS_v4.5.1(69),4.5.1\x00'


@pytest.mark.parametrize('eps_fw, expected_exact', [(EPS_FW, True), (b'R1TS_unknown', False), (None, False)])
def test_rivian_discovery_keeps_normal_can_wiring(eps_fw, expected_exact):
  switches = []
  queries = []

  class Query:
    def __init__(self, send, recv, bus, addresses, requests, responses, response_offset, **kwargs):
      queries.append(bus)
      assert response_offset == 0x40 and all(address in (0x733, (0x733, None)) for address in addresses)
      self.request = requests[-1]

    def get_data(self, timeout):
      if not eps_fw:
        return {}
      if self.request == StdQueries.UDS_VIN_REQUEST:
        return {(0x733, None): b'7FCTGAAA0PN000000'}
      if self.request == StdQueries.SUPPLIER_SOFTWARE_VERSION_REQUEST:
        return {(0x733, None): eps_fw}
      return {}

  with patch.object(vin, 'IsoTpParallelQuery', Query), patch.object(fw_versions, 'IsoTpParallelQuery', Query), \
       patch('opendbc.car.car_helpers.get_present_ecus', return_value=set()) as present, \
       patch('opendbc.car.car_helpers.get_fw_versions_ordered', return_value=[]) as generic_query, \
       patch('opendbc.car.car_helpers.can_fingerprint', return_value=(None, {})):
    car, _, _, firmware, source, exact = fingerprint(lambda wait_for_one=False: [FRAMES],
                                                     lambda frames: None, switches.append, None)

  assert switches and not any(switches)
  assert set(queries) == {0}
  present.assert_not_called()
  generic_query.assert_not_called()
  if eps_fw:
    assert car == CAR.RIVIAN_R1
    assert source == structs.CarParams.FingerprintSource.fw
    assert exact == expected_exact
    assert [(fw.address, fw.responseAddress, fw.bus, fw.fwVersion) for fw in firmware] == [(0x733, 0x773, 0, eps_fw)]
  else:
    assert car is None
    assert not firmware


def test_rivian_discovery_requires_complete_valid_traffic():
  from opendbc.car.rivian.discovery import normal_bus0_topology

  assert normal_bus0_topology([FRAMES])
  for i, (address, data, bus) in enumerate(FRAMES):
    others = FRAMES[:i] + FRAMES[i + 1:]
    assert not normal_bus0_topology([others])
    for bad in (CanData(address, data[:-1], bus), CanData(address, data, bus + 128),
                CanData(address, bytes([data[0] ^ 1]) + data[1:], bus)):
      assert not normal_bus0_topology([[*others, bad]])
