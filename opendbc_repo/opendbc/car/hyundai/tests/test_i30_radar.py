import pytest

from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.fingerprints import FW_VERSIONS
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.radar_interface import CAMERA_RADAR_DBC, RadarInterface, camera_radar_track_family
from opendbc.car.hyundai.values import CAR

BANK = range(0x210, 0x220)
CYCLE_NS = 10_000_000


def i30(bank=None):
  model = CAR.HYUNDAI_I30_2026
  fp = gen_empty_fingerprint()
  fp[2].update(dict.fromkeys((0x340, 0x420, 0x421, 0x485), 8))
  fp[1].update(dict.fromkeys(BANK, 32) if bank is None else bank)
  firmware = [structs.CarParams.CarFw.new_message(ecu=int(ecu), address=address, subAddress=subaddress or 0, fwVersion=versions[0])
              for (ecu, address, subaddress), versions in FW_VERSIONS[model].items()]
  cp = CarInterface.get_params(model, fp, firmware, False, False, False)
  cp.carFw = firmware  # set by car_helpers after get_params
  return cp, camera_radar_track_family(cp, fp, firmware)


class Radar:
  """Calls the interface at 100 Hz. The car sends the track bank every fifth cycle."""

  def __init__(self):
    cp, family = i30()
    self.interface = RadarInterface(cp, camera_family=family)
    self.packer = CANPacker(CAMERA_RADAR_DBC[1])
    self.tick = self.counter = 0

  def run(self, cycles, *, missing=(), corrupt=False):
    out = []
    for _ in range(cycles):
      frames = []
      if self.tick % 5 == 0:
        self.counter = (self.counter + 1) % 256
        for addr in BANK:
          track = {'1_STATE_ALT': 2, '1_LONG_DIST': 45, '1_LAT_DIST': 1.35, '1_REL_SPEED': -3.2} if addr == 0x213 else {}
          address, data, bus = self.packer.make_can_msg(addr, 1, {'COUNTER': self.counter, **track})
          if corrupt:
            data = bytes([data[0] ^ 1]) + data[1:]
          if addr not in missing:
            frames.append((address, data, bus))
      out.append(self.interface.update([(1_000_000_000 + self.tick * CYCLE_NS, frames)]))
      self.tick += 1
    return out


def test_i30_radar_needs_the_complete_bank():
  cp, family = i30()
  assert family == 1
  assert not cp.radarUnavailable
  assert not cp.openpilotLongitudinalControl
  assert cp.safetyConfigs[0].safetyParam == 0x6200
  for bank in ({}, dict.fromkeys(BANK[1:], 32), dict.fromkeys(BANK, 24)):
    cp, family = i30(bank)
    assert family == 0
    assert cp.radarUnavailable
    assert not cp.dashcamOnly


def test_i30_radar_tracks():
  radar = Radar()
  assert radar.interface.rcp.bus == 1
  tracks = [rr for rr in radar.run(100) if rr is not None][-1]
  assert not tracks.errors.canError
  assert len(tracks.points) == 1
  assert (tracks.points[0].dRel, tracks.points[0].yRel, tracks.points[0].vRel) == pytest.approx((45, 1.35, -3.2))


@pytest.mark.parametrize('fault', ({'missing': BANK}, {'missing': (0x21F,)}, {'missing': (0x213,)}, {'corrupt': True}))
def test_i30_radar_loss_keeps_publishing_without_error(fault):
  radar = Radar()
  radar.run(100)
  out = radar.run(300, **fault)
  published = [i for i, rr in enumerate(out) if rr is not None]
  assert published[0] <= 10
  assert max(b - a for a, b in zip(published, published[1:], strict=False)) <= 10
  assert not any(rr.errors.canError for rr in out if rr is not None)
  assert not out[published[-1]].points
  recovered = [rr for rr in radar.run(200) if rr is not None]
  assert len(recovered[-1].points) == 1
