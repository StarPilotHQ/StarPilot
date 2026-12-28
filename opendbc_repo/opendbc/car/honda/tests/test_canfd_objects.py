import pytest

from opendbc.car.honda.canfd_objects import (
  DIST_SCALE, LAT_CENTER, LAT_SCALE, MAX_GAP, MIN_AGE, OBJECT_ADDRS, OBJECT_TRACK_ID_BASE, SPEED_CENTER, SPEED_SCALE,
  ObjectReader, decode,
)
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.radar_interface import RadarInterface
from opendbc.car.honda.values import CAR, HondaFlags

DT = 1 / 15


def slot(track_id=7, distance=150.0, lateral=-0.6, speed=-10.0, status=1):
  dat = bytearray(64)
  dat[4] = track_id
  dat[6:8] = (status << 12 | round(distance / DIST_SCALE)).to_bytes(2, 'little')
  dat[8:10] = (LAT_CENTER + round(lateral / LAT_SCALE)).to_bytes(2, 'little')
  dat[10:12] = (SPEED_CENTER + round(speed / SPEED_SCALE)).to_bytes(2, 'little')
  return bytes(dat)


def frames(t, *slots, bus=1, counter=None):
  """The 16 frames of one sweep in address order."""
  counter = round(t / DT) % 256 if counter is None else counter
  used = dict(zip(sorted(OBJECT_ADDRS), slots, strict=False))
  out = []
  for a in sorted(OBJECT_ADDRS):
    dat = bytearray(used.get(a, bytes(64)))
    dat[2] = counter
    out.append((a, bytes(dat), bus))
  return out


def sweep(t, *slots, bus=1):
  return [(int(t * 1e9), frames(t, *slots, bus=bus))]


def follow(reader, seconds, start=1.0, speed=-10.0, reported=None, distance=150.0, **kw):
  for n in range(round(seconds / DT) + 1):
    t = start + n * DT
    reader.update(sweep(t, slot(distance=distance + speed * n * DT, speed=speed if reported is None else reported, **kw)))
  return t


def test_decode():
  assert decode(slot()) == (7, pytest.approx(150.0, abs=0.03), pytest.approx(-0.6), pytest.approx(-10.0, abs=0.06))
  assert decode(bytes(64)) is None  # empty
  assert decode(slot(status=3)) is None
  assert decode(b'') is None


def test_track_needs_history():
  reader = ObjectReader(1)
  t = follow(reader, MIN_AGE - 2 * DT)
  assert reader.tracker.current(t) == []
  reader = ObjectReader(1)
  t = follow(reader, MIN_AGE + DT)
  (track,) = reader.tracker.current(t)
  assert (track.track_id, track.lateral) == (7, pytest.approx(-0.6))
  assert track.relative_speed == pytest.approx(-10.0, abs=0.2)


@pytest.mark.parametrize('speed, reported', [(-3.0, -25.0), (-25.0, -3.0)])
def test_smaller_closing_speed_wins(speed, reported):
  reader = ObjectReader(1)
  (track,) = reader.tracker.current(follow(reader, 1.0, speed=speed, reported=reported))
  assert track.relative_speed == pytest.approx(-3.0, abs=0.2)


def test_reused_slot_starts_over():
  reader = ObjectReader(1)
  t = follow(reader, 1.0) + DT
  reader.update(sweep(t, slot(distance=80.0)))
  assert reader.tracker.current(t) == []


def test_vanished_and_stale():
  reader = ObjectReader(1)
  t = follow(reader, 1.0)
  assert reader.tracker.current(t + MAX_GAP - 0.01)
  assert reader.tracker.current(t + MAX_GAP + 0.01) == []
  reader.update(sweep(t + DT))
  assert reader.tracker.current(t + DT) == []


def test_other_bus_is_ignored():
  reader = ObjectReader(1)
  for n in range(20):
    reader.update(sweep(1.0 + n * DT, slot(), bus=0))
  assert reader.tracker.objects == []


def radar(long=True, flags=HondaFlags.BOSCH_CANFD):
  cp = CarInterface.get_non_essential_params(CAR.HONDA_ACCORD_11G)
  cp.openpilotLongitudinalControl = long
  cp.flags = int(flags)
  assert cp.radarUnavailable
  return RadarInterface(cp)


def published(interface, seconds=1.0):
  out = []
  for n in range(round(seconds * 100)):  # card's 100 Hz loop, a sweep every 7th
    t = 1.0 + n / 100
    packets = sweep(t, slot(distance=150.0 - 0.1 * n)) if n % 7 == 0 else [(int(t * 1e9), [])]
    out.append(interface.update(packets))
  return out


def test_radar_interface_publishes_objects_at_20hz_without_errors():
  out = published(radar())
  messages = [m for m in out if m is not None]
  assert len(messages) == 20 and messages == out[4::5]
  assert len(messages[0].points) == 0 and [p.trackId for p in messages[-1].points] == [OBJECT_TRACK_ID_BASE + 7]
  assert messages[-1].points[0].vRel == pytest.approx(-10.0, abs=0.2)
  errors = messages[-1].errors
  assert not (errors.canError or errors.radarFault or errors.wrongConfig or errors.radarUnavailableTemporary)


@pytest.mark.parametrize('kw', [{'long': False}, {'flags': 0}])
def test_other_hondas_are_unchanged(kw):
  interface = radar(**kw)
  assert interface.objects is None
  assert all(m is None or len(m.points) == 0 for m in published(interface))


def test_scales():
  # 100 m ahead, closing at 10 m/s
  dat = bytearray(64)
  dat[4], dat[6:8], dat[8:10], dat[10:12] = 7, bytes.fromhex('d017'), bytes.fromhex('0060'), bytes.fromhex('a005')
  assert decode(bytes(dat)) == (7, pytest.approx(100.0), 0.0, pytest.approx(-10.0))


def shuffled(t, *slots, last):
  """A sweep in which the slots in `last` arrive after 0x080, as recorded in the car."""
  out = frames(t, *slots)
  return [f for f in out if f[0] not in last] + [f for f in out if f[0] in last]


def test_slot_after_0x080_belongs_to_the_same_sweep():
  reader = ObjectReader(1)
  for n in range(20):
    t = 1.0 + n * DT
    car, other = slot(distance=150.0 - 10.0 * n * DT), slot(track_id=9, distance=90.0, speed=0.0)
    late = (0x062,) if n % 3 else ()
    # spread over two packets, as the panda delivers them
    order = shuffled(t, car, other, last=late)
    reader.update([(int(t * 1e9), order[:9]), (int((t + 0.02) * 1e9), order[9:])])
    if t >= 1.0 + MIN_AGE + DT:
      assert sorted(o.track_id for o in reader.tracker.current(t + 0.02)) == [7, 9]
      (track,) = [o for o in reader.tracker.objects if o.track_id == 7]
      assert track.distance == pytest.approx(150.0 - 10.0 * n * DT, abs=DIST_SCALE)


def test_incomplete_sweep_is_dropped():
  reader = ObjectReader(1)
  t = follow(reader, 1.0)
  before = reader.tracker.objects
  reader.update([(int((t + DT) * 1e9), frames(t + DT, slot(distance=50.0))[:-1])])
  assert reader.tracker.objects is before and reader.tracker.last == pytest.approx(t)
  # and does not spoil the next one
  reader.update(sweep(t + 2 * DT, slot(distance=150.0 - 10.0 * (t + 2 * DT - 1.0))))
  assert [o.track_id for o in reader.tracker.current(t + 2 * DT)] == [7]


def test_old_half_sweep_is_not_completed_after_the_counter_wraps():
  reader = ObjectReader(1)
  reader.update([(int(1.0 * 1e9), frames(1.0, slot(), counter=5)[:8])])
  reader.update([(int(18.0 * 1e9), frames(18.0, slot(), counter=5)[8:])])
  assert reader.tracker.last == 0.0 and len(reader.slots) == 8


def test_short_frame_is_ignored():
  reader = ObjectReader(1)
  reader.update([(int(1e9), [(a, dat[:12], bus) for a, dat, bus in frames(1.0, slot())])])
  assert reader.slots == {} and reader.tracker.last == 0.0
