"""NAPRadarUpsideDown (NAP naponsp-alpha-prebuilt 757af40a3): an upside-down radar reports left/right mirrored.

NAP's formula, matched exactly: yRel = -(LatDist + offset), yvRel = -LatSpeed when on; unchanged when off.
The offset is negated with the lateral position, so a NAP-tuned offset keeps its numeric meaning and acts mirrored.
"""
import hashlib

import pytest

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.tesla.preap.radar_profile import RadarStartupContext, valid_context
from opendbc.car.tesla.radar_interface import RadarInterface
from opendbc.car.tesla.tests.test_preap_radar import frames, open_gate, radar_params

LAT_DIST = 1.0  # what frames() sends
LAT_SPEED = 0.25


def run(offset, upside_down=None, mount=False):
  cp = radar_params(offset, mount)
  raw = cp.to_bytes()
  args = (1, int(cp.safetyConfigs[0].safetyParam), hashlib.sha256(raw).digest(), offset)
  context = RadarStartupContext(*args) if upside_down is None else RadarStartupContext(*args, upside_down)
  with structs.CarParams.from_bytes(raw) as saved:
    ri = RadarInterface(saved)
    ri.configure_preap_radar(context, raw)
  open_gate(ri)
  packer = CANPacker("tesla_radar_bosch_generated")
  ri.update([])
  results = [ri.update([(tick * 125_000_000, frames(packer))]) for tick in range(1, 6)]
  assert len(results[-1].points) == 1
  return ri, results


@pytest.mark.parametrize("mount", (False, True))
@pytest.mark.parametrize("offset", (0.0, 0.25, -0.5))
def test_upside_down_mirrors_lateral_position_and_speed_exactly_like_nap(offset, mount):
  ri, results = run(offset, True, mount)
  assert ri.preap.radar_upside_down is True
  point = results[-1].points[0]
  # NAP: negate AFTER adding the offset.
  assert point.yRel == -(LAT_DIST + offset)
  assert point.deprecated.yvRel == -LAT_SPEED
  # Longitudinal fields are untouched.
  assert point.dRel == 30.0 and point.vRel == -2.0 and point.deprecated.aRel == 0.5 and point.deprecated.measured


@pytest.mark.parametrize("offset", (0.0, 0.25, -0.5))
def test_off_or_unset_is_byte_identical_to_the_unflipped_decoder(offset):
  _, unset = run(offset)
  _, off = run(offset, False)
  assert [r.to_bytes() for r in unset] == [r.to_bytes() for r in off]
  point = off[-1].points[0]
  assert point.yRel == LAT_DIST + offset and point.deprecated.yvRel == LAT_SPEED


def test_on_differs_from_off_only_in_the_lateral_fields():
  _, on = run(0.25, True)
  _, off = run(0.25, False)
  for a, b in zip(on, off, strict=True):
    da, db = a.to_dict(), b.to_dict()
    for pa, pb in zip(da.get("points", []), db.get("points", []), strict=True):
      assert pa.pop("yRel") == -pb.pop("yRel")
      assert pa["deprecated"].pop("yvRel") == -pb["deprecated"].pop("yvRel")
    assert da == db


def test_orientation_must_be_a_bool_in_the_frozen_context():
  cp = radar_params()
  raw = cp.to_bytes()
  base = (1, int(cp.safetyConfigs[0].safetyParam), hashlib.sha256(raw).digest(), 0.0)
  assert valid_context(cp, RadarStartupContext(*base, True), raw)
  for bad in (1, "1", None, 1.0):
    assert not valid_context(cp, RadarStartupContext(*base, bad), raw)


def test_radar_off_can_ignores_the_flag():
  cp = radar_params()
  ri = RadarInterface(cp)  # no startup context installed: the decoder stays off and unflipped
  assert ri.preap.radar_off_can and ri.preap.radar_upside_down is False
