"""JEEP_GRAND_CHEROKEE_2019 fusion-radar decode, phantom filter and radar interface."""
import math
import unittest

from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.chrysler.radar_interface import RadarInterface
from opendbc.car.chrysler.values import CAR, DBC
from opendbc.car.chrysler.wk2_radar import (BEARING_ZERO_RAW, C_ADDRS, CONFIRM_HITS, D_ADDRS, LONG_DIST_SCALE, MAX_MISSES,
                                             REL_SPEED_OFFSET, REL_SPEED_SCALE, Wk2RadarTracker, decode_c, decode_d)

CYCLE = 0.04  # 25 Hz radar cycle
DBC_LONG_DIST_SCALE = 0.073  # private fusion DBC scale; reads 16% long on WK2


def c_frame(long_dist, bearing_raw=BEARING_ZERO_RAW):
  raw = round(long_dist / LONG_DIST_SCALE)
  dat = bytearray(8)
  dat[2], dat[3] = (bearing_raw >> 8) & 0x07, bearing_raw & 0xFF
  dat[4], dat[5] = (raw >> 8) & 0x07, raw & 0xFF
  return bytes(dat)


def d_frame(rel_speed):
  raw = round((rel_speed - REL_SPEED_OFFSET) / REL_SPEED_SCALE)
  dat = bytearray(8)
  dat[2], dat[3] = (raw >> 8) & 0x03, raw & 0xFF
  return bytes(dat)


def cycle(tracker, objects, t):
  """objects: {slot: (long_dist, bearing_raw, rel_speed)}; empty slots report zero range."""
  for slot in range(len(C_ADDRS)):
    long_dist, bearing_raw, rel_speed = objects.get(slot, (0., BEARING_ZERO_RAW, 0.))
    tracker.add_frame(D_ADDRS[slot], d_frame(rel_speed))
    tracker.add_frame(C_ADDRS[slot], c_frame(long_dist, bearing_raw))
  return tracker.step(t)


class TestWk2RadarDecode(unittest.TestCase):
  def test_decode_uses_wk2_scales_on_dbc_bit_layout(self):
    # Same LONG_DIST bits as the DBC, rescaled: 411 counts is 30.003 m in the DBC, 25.69 m here.
    packer = CANPacker(DBC[CAR.JEEP_GRAND_CHEROKEE_2019][Bus.radar])
    _, dat_c, _ = packer.make_can_msg('c_1', 1, {'LONG_DIST': 411 * DBC_LONG_DIST_SCALE, 'LAT_DIST': -994.83})
    d_rel, _ = decode_c(dat_c)
    self.assertAlmostEqual(d_rel, 411 * 0.0625, places=6)
    # REL_SPEED: 0.25 m/s per count, zero at 512.
    self.assertAlmostEqual(decode_d(d_frame(0.)), 0., places=6)
    self.assertAlmostEqual(decode_d(bytes([0, 0, 0x01, 0xD8])), (0x1D8 - 512) * 0.25, places=6)

  def test_bearing_sign_and_zero(self):
    _, y0 = decode_c(c_frame(30.))
    _, y_left = decode_c(c_frame(30., BEARING_ZERO_RAW - 100))
    _, y_right = decode_c(c_frame(30., BEARING_ZERO_RAW + 100))
    self.assertAlmostEqual(y0, 0., places=6)
    self.assertGreater(y_left, 0.)
    self.assertLess(y_right, 0.)
    # ~-0.0256 deg/LSB: 100 LSB at 30 m is ~1.34 m
    self.assertAlmostEqual(y_left, 30. * math.tan(math.radians(2.56)), delta=0.01)

  def test_empty_and_out_of_view_slots_are_dropped(self):
    self.assertIsNone(decode_c(c_frame(0.)))
    self.assertIsNone(decode_c(c_frame(30., BEARING_ZERO_RAW + 1000)))
    self.assertIsNone(decode_c(b'\x00' * 4))


class TestWk2RadarTracker(unittest.TestCase):
  def test_consistent_stationary_object_confirms_and_survives_slot_hops(self):
    tracker, v_ego, d = Wk2RadarTracker(), 5., 45.
    ids = set()
    for i in range(40):
      slot = i // 7 % 3  # the radar moves objects between slots
      out = cycle(tracker, {slot: (d, BEARING_ZERO_RAW + 150, -v_ego)}, i * CYCLE)
      if i + 1 < CONFIRM_HITS:
        self.assertEqual(out, [])
      ids.update(trk.track_id for trk in out)
      d -= v_ego * CYCLE
    self.assertEqual(len(ids), 1)
    self.assertEqual(len(out), 1)
    self.assertLess(out[0].meas.y_rel, -1.)

  def test_phantom_with_inconsistent_range_rate_never_confirms(self):
    # Mirror/multipath ghost: reports closing at 12 m/s while its range does not change.
    tracker = Wk2RadarTracker()
    for i in range(100):
      self.assertEqual(cycle(tracker, {0: (20., BEARING_ZERO_RAW, -12.)}, i * CYCLE), [])

  def test_track_dropped_after_misses(self):
    tracker = Wk2RadarTracker()
    for i in range(20):
      cycle(tracker, {0: (30., BEARING_ZERO_RAW, 0.)}, i * CYCLE)
    self.assertEqual(len(tracker.tracks), 1)
    for i in range(20, 20 + MAX_MISSES + 1):
      cycle(tracker, {}, i * CYCLE)
    self.assertEqual(tracker.tracks, {})


class TestWk2RadarInterface(unittest.TestCase):
  def _cp(self, radar_unavailable=False, car=CAR.JEEP_GRAND_CHEROKEE_2019):
    cp = structs.CarParams()
    cp.carFingerprint = car
    cp.radarUnavailable = radar_unavailable
    return cp

  def _frames(self, d, rel_speed, counter, bus=1):
    # Packed through the DBC so the radar parser's checksum/counter checks pass.
    packer = CANPacker(DBC[CAR.JEEP_GRAND_CHEROKEE_2019][Bus.radar])
    lat_dist_center = BEARING_ZERO_RAW * 0.005 - 1000.
    frames = []
    for slot in range(len(C_ADDRS)):
      long_dist = d if slot == 0 else 0.
      frames.append(packer.make_can_msg(f'd_{slot + 1}', bus, {'REL_SPEED': rel_speed if slot == 0 else 0.}))
      frames.append(packer.make_can_msg(f'c_{slot + 1}', bus, {'LONG_DIST': long_dist, 'LAT_DIST': lat_dist_center,
                                                               'COUNTER': counter % 16}))
    return frames

  def test_publishes_confirmed_tracks_at_20hz(self):
    ri = RadarInterface(self._cp())
    self.assertIsNotNone(ri.wk2)
    published = []
    t_ns, d = 0, 40.
    for frame in range(200):  # 2 s of the 100 Hz card loop, radar cycle every 4th call
      cans = [(t_ns, self._frames(d, -4., frame // 4))] if frame % 4 == 0 else [(t_ns, [])]
      if frame % 4 == 0:
        d -= 4. * CYCLE
      rr = ri.update(cans)
      if rr is not None:
        published.append(rr)
      t_ns += 10_000_000
    self.assertEqual(len(published), 40)
    self.assertTrue(any(len(rr.points) == 1 for rr in published))
    self.assertTrue(all(len(rr.points) <= 1 for rr in published))

  def test_other_bus_frames_ignored(self):
    ri = RadarInterface(self._cp())
    for frame in range(100):
      ri.update([(frame * 10_000_000, self._frames(40., 0., frame, bus=0))])
    self.assertEqual(ri.wk2.tracks, {})

  def test_invalid_radar_can_is_ignored_without_error(self):
    # The radar is only an aide: an unusable radar bus must yield no points and no error,
    # so radard falls back to vision leads instead of raising radarFault.
    ri = RadarInterface(self._cp())
    bad = [(addr, b'\x00' * 8, 1) for addr in C_ADDRS + D_ADDRS]
    out = [rr for frame in range(50) if (rr := ri.update([(frame * 10_000_000, bad)])) is not None]
    self.assertTrue(out)
    self.assertTrue(all(len(rr.points) == 0 and not any(rr.errors.to_dict().values()) for rr in out))

  def test_radar_recovers_after_invalid_period_without_stale_tracks(self):
    ri = RadarInterface(self._cp())
    t_ns = 0

    def run(frames, n, d=40.):
      nonlocal t_ns
      out = []
      for frame in range(n):
        cans = [(t_ns, frames(d, frame))] if frame % 4 == 0 else [(t_ns, [])]
        if (rr := ri.update(cans)) is not None:
          out.append(rr)
        t_ns += 10_000_000
      return out

    def good(d, frame):
      return self._frames(d, 0., frame // 4)

    self.assertTrue(any(len(rr.points) == 1 for rr in run(good, 200)))
    silent = run(lambda d, frame: [], 200)
    self.assertTrue(all(len(rr.points) == 0 and not any(rr.errors.to_dict().values()) for rr in silent[-10:]))
    self.assertEqual(ri.wk2.tracks, {})
    recovered = run(good, 200)
    self.assertTrue(all(not any(rr.errors.to_dict().values()) for rr in recovered))
    self.assertTrue(any(len(rr.points) == 1 for rr in recovered))

  def test_missing_cycle_trigger_stops_publishing_tracks(self):
    ri = RadarInterface(self._cp())
    t_ns, published = 0, []
    for frame in range(400):
      frames = self._frames(40., 0., frame // 4)
      if frame >= 200:  # every slot but the cycle-ending one keeps arriving
        frames = [f for f in frames if f[0] != ri.trigger_msg]
      if (rr := ri.update([(t_ns, frames if frame % 4 == 0 else [])])) is not None:
        published.append((frame, rr))
      t_ns += 10_000_000
    self.assertTrue(any(len(rr.points) == 1 for frame, rr in published if frame < 200))
    self.assertTrue(all(len(rr.points) == 0 for frame, rr in published if frame >= 230))

  def test_silent_slot_misses_instead_of_replaying(self):
    # The slot's frames stop while cycles keep ending; its last measurement must not be replayed.
    tracker, d = Wk2RadarTracker(), 45.
    for i in range(20):
      out = cycle(tracker, {0: (d, BEARING_ZERO_RAW, -5.)}, i * CYCLE)
      d -= 5. * CYCLE
    self.assertEqual(len(out), 1)
    for i in range(20, 20 + MAX_MISSES + 1):
      self.assertEqual(tracker.step(i * CYCLE), [])
    self.assertEqual(tracker.tracks, {})

  def test_other_chrysler_and_radar_off_do_not_use_wk2_tracker(self):
    self.assertIsNone(RadarInterface(self._cp(radar_unavailable=True)).wk2)
    self.assertIsNone(RadarInterface(self._cp(car=CAR.CHRYSLER_PACIFICA_2020)).wk2)


if __name__ == '__main__':
  unittest.main()
