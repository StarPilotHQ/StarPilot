import pytest

from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint
from opendbc.car.hyundai.adas_drv_interceptor import (
  HEARTBEAT_ADDRESS, decode_heartbeat, interceptor_bus,
)
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR


@pytest.mark.parametrize(('hda2', 'bus', 'length', 'expected'), (
  (True, 0, 64, 0),
  (True, 0, 8, None),
  (True, 1, 64, None),
  (True, 0, None, None),
  (False, 0, 64, None),
))
@pytest.mark.parametrize("alpha_long", (False, True))
def test_candidate_presence_leaves_production_config_identical(hda2, bus, length, expected, alpha_long):
  fingerprint = gen_empty_fingerprint()
  if hda2:
    fingerprint[2][0x50] = 16
  fingerprint[int(hda2)][0x1CF] = 8
  baseline = CarInterface.get_params(CAR.HYUNDAI_IONIQ_5, fingerprint, [], alpha_long, False, False)
  if length is not None:
    fingerprint[bus][HEARTBEAT_ADDRESS] = length
  candidate = CarInterface.get_params(CAR.HYUNDAI_IONIQ_5, fingerprint, [], alpha_long, False, False)
  assert interceptor_bus(candidate, fingerprint) == expected
  assert candidate.to_dict() == baseline.to_dict()


@pytest.mark.parametrize(('mode', 'version', 'active'), ((0, 0, False), (5, 0, False), (5, 1, True), (5, 2, False)))
def test_heartbeat_decodes_pinned_wire_layout(mode, version, active):
  packer = CANPacker('hyundai_canfd_generated')
  address, data, bus = packer.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {
    'COUNTER': 87, 'CURRENT_SAFETY_MODE': mode, 'CURRENT_SAFETY_PARAM': version,
    'CURRENT_FEATURE_1': 1, 'CURRENT_FEATURE_NAV_SEGMENT': 1,
  })
  result = decode_heartbeat(address, data, bus, 0)
  assert (result.counter, result.mode, result.version, result.features, result.protocol_active) == (87, mode, version, 5, active)
  assert decode_heartbeat(address, data, 1, 0) is None
  assert decode_heartbeat(address, data, 128, 0) is None
  assert decode_heartbeat(address, data[:-1], bus, 0) is None
  assert decode_heartbeat(address, bytes([data[0] ^ 1]) + data[1:], bus, 0) is None


def test_probe_requires_independent_advancing_samples():
  from opendbc.car.hyundai.adas_drv_interceptor import InterceptorProbe

  probe = InterceptorProbe(0)
  packer = CANPacker('hyundai_canfd_generated')

  def packet(stamp, counter, bus=0):
    values = {'COUNTER': counter, 'CURRENT_SAFETY_MODE': 5, 'CURRENT_SAFETY_PARAM': 1}
    return [(stamp, [packer.make_can_msg('INTERCEPTOR_HEARTBEAT', bus, values)])]

  assert probe.observe(packet(1_000_000_000, 255), 1_000_000_000) is None
  assert probe.observe(packet(1_010_000_000, 0, 128), 1_010_000_000) is None
  assert probe.observe(packet(1_000_000_000, 255), 1_000_000_000) is None
  result = probe.observe(packet(1_020_000_000, 0), 1_020_000_000)
  assert result.protocol_active and result.counter == 0
  assert probe.observe(packet(4_020_000_000, 1), 4_020_000_000) is None
