import socket
import struct
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.starpilot.render_objects import daemon, phone_link, road_mask, student
from openpilot.starpilot.render_objects.geometry import Camera
from openpilot.starpilot.render_objects.lanes import fit_road
from openpilot.starpilot.render_objects.phone_link import MASK_H, MASK_W, MaskAssembler, mask_codes
from openpilot.starpilot.render_objects.road_mask import DRIVABLE, LINE, UNSEEN, edges_at, lines_at


def pack(codes):
  """The phone's packing (RoadMask.swift): row-major, 4 pixels a byte, first pixel in the low bits."""
  flat = codes.ravel()
  bits = bytearray(len(flat) // 4)
  for k, v in enumerate(flat):
    bits[k >> 2] |= int(v) << ((k & 3) * 2)
  return bytes(bits)


def packets(codes, seq, sent, ms=3.5, chunk=960):
  bits = pack(codes)
  count = (len(bits) + chunk - 1) // chunk
  return [struct.pack("<4sBBHHIQfHH", b"SPO1", 3, 1, i, count, seq, sent, ms, MASK_W, MASK_H) + bits[i * chunk:(i + 1) * chunk]
          for i in range(count)]


def reply(seq, stamp, rows=()):
  return (struct.pack("<4sBBIQffH", b"SPO1", 2, 0, seq, stamp, 9.5, 10., len(rows))
          + b"".join(struct.pack("<H16e", index, *values) for index, values in rows))


def _codes(seed=1):
  return np.random.default_rng(seed).integers(0, 4, (MASK_H, MASK_W)).astype(np.uint8)


def test_bit_order_is_first_pixel_in_the_low_bits():
  codes = np.zeros((MASK_H, MASK_W), np.uint8)
  codes[0, :4] = [1, 2, 3, 0]
  codes[1, 0] = 2
  bits = pack(codes)
  assert len(bits) == 3840 and bits[0] == 0b00_11_10_01 and bits[MASK_W // 4] == 0b10
  np.testing.assert_array_equal(mask_codes(bits), codes)


def test_chunks_reassemble_in_any_order_once():
  codes = _codes()
  parts = packets(codes, 7, 123)
  assert len(parts) == 4 and all(len(p) == 30 + 960 for p in parts)
  joiner = MaskAssembler()
  assert [joiner.add(p) for p in (parts[2], parts[0], parts[3])] == [None] * 3
  mask = joiner.add(parts[1])
  assert (mask.seq, mask.sent_ns, mask.model_ms) == (7, 123, 3.5)
  np.testing.assert_array_equal(mask.codes, codes)
  assert joiner.add(parts[1]) is None and joiner.add(parts[0]) is None, 'a duplicate copy is not a second mask'


def test_incomplete_and_malformed_masks_are_dropped():
  joiner = MaskAssembler()
  for seq in range(10):
    joiner.add(packets(_codes(seq), seq, 5)[0])
  assert joiner.incomplete == 10 - phone_link.MASK_PENDING and len(joiner.parts) == phone_link.MASK_PENDING
  good = packets(_codes(), 99, 5)
  bad = [good[0][:-1], b"SPO1\x03", good[0][:4] + b"\x03\x02" + good[0][6:],
         good[0][:26] + struct.pack("<HH", 80, 96) + good[0][30:],
         good[0][:8] + struct.pack("<H", 5) + good[0][10:],
         good[0][:6] + struct.pack("<H", 4) + good[0][8:]]
  assert all(joiner.add(p) is None for p in bad) and joiner.bad == len(bad)
  assert phone_link._unpack(good[0], 99, 5) is None, 'the detector parser never takes a mask chunk'


def test_mask_chunks_around_a_detector_reply_are_routed_and_the_reply_still_parses():
  try:
    phone = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  except PermissionError:
    pytest.skip("UDP sockets unavailable")
  with phone:
    phone.bind(("127.0.0.1", 0))
    phone.settimeout(1.)
    got = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    sock.connect(phone.getsockname())
    joiner = MaskAssembler()
    try:
      now = time.monotonic_ns()
      frame = np.zeros(student.INPUT, np.uint8)
      import threading
      def serve():
        parts = {}
        while True:
          data, peer = phone.recvfrom(4096)
          _, _, _, i, count, seq, stamp = struct.unpack_from("<4sBBHHIQ", data)
          parts[i] = 1
          if len(parts) == count:
            chunks = packets(_codes(), seq, stamp)
            for p in chunks[:2]:
              phone.sendto(p, peer)
            phone.sendto(reply(seq, stamp, [(5, [4.] + [-3.] * 11 + [1.] * 4)]), peer)
            for p in chunks[:1:-1]:
              phone.sendto(p, peer)
            return
      server = threading.Thread(target=serve)
      server.start()
      result = phone_link._exchange(None, 11, frame, now + 10**9, now + 10**9, get_sock=lambda: sock,
                                    on_mask=lambda d: got.append(joiner.add(d)))
      server.join(1.)
      head = result[0]
      assert head.shape == student.OUTPUT and head[0, 5, 0] == 4.
      time.sleep(.05)
      phone_link._drain(sock, lambda d: got.append(joiner.add(d)))
      masks = [m for m in got if m is not None]
      assert len(got) == 4 and len(masks) == 1 and masks[0].seq == 11
      np.testing.assert_array_equal(masks[0].codes, _codes())
    finally:
      sock.close()


def test_a_finished_mask_is_handed_over_with_its_frame(monkeypatch):
  monkeypatch.setattr(phone_link, "PhoneSender", Mock())
  sent = []
  def exchange(address, seq, packed, *args, info=None, on_mask=None, **kwargs):
    info["sent_ns"] = 500 + seq
    sent.append(seq)
    if len(sent) == 2:
      for p in packets(_codes(), sent[0], 500 + sent[0]):
        on_mask(p)
      for p in packets(_codes(), sent[1], 1):
        on_mask(p)
    return (np.zeros(student.OUTPUT, np.float32), time.monotonic_ns(), 5.)
  monkeypatch.setattr(phone_link, "_exchange", exchange)
  link = phone_link.PhoneLink("127.0.0.1", Mock())
  now = time.monotonic_ns()
  for frame_id in (42, 43):
    link.update(now + 10**9)
    link._next = 0
    assert link.send(phone_link.PhoneFrame(None, 1344, 760, frame_id, time.monotonic_ns(), frame_id == 43), link._epoch)
  mask, frame, _ = link.take_mask()
  assert mask.seq == sent[0] and frame.frame_id == 42 and not frame.wide
  assert link.take_mask() is None
  stats = link.window()
  assert stats["phone_win_masks"] == 1 and stats["phone_win_mask_unmatched"] == 1, 'a mask whose sent time differs is dropped'
  assert stats["phone_win_mask_model_ms_p50"] == 3.5


def _sent_frame_mask(camera, lb, left, right, line_y):
  """What the phone's 2-bit mask would be for a road from left to right, sampled like RoadMask.swift."""
  r, c = np.mgrid[0:MASK_H, 0:MASK_W]
  su, sv = c * 4 + 2., r * 4 + 2.
  u, v = su / lb.sx, sv / lb.sy
  rays = np.einsum('ij,rcj->rci', camera.rotation, np.stack(((u - camera.cx) / camera.f, (v - camera.cy) / camera.f,
                                                             np.ones_like(u)), -1))
  down = (rays[..., 2] > 1e-3) & (sv < lb.height)
  y = np.where(down, camera.height_m / np.where(down, rays[..., 2], 1.) * rays[..., 1], np.inf)
  codes = (down & (y >= left) & (y <= right)).astype(np.uint8) * DRIVABLE
  for ly in line_y:
    codes |= (down & (np.abs(y - ly) < 0.15)).astype(np.uint8) * LINE
  return codes


@pytest.mark.parametrize("wide", [False, True])
def test_the_sent_frame_mask_lands_on_the_ground_and_reaches_the_render(tmp_path, monkeypatch, wide):
  path = str(tmp_path / "mask.bin")
  monkeypatch.setenv("STARPILOT_ROAD_MASK_PATH", path)
  rpy, wide_from_device = (0., 0.03, 0.), (0., 0., 0.02)
  camera = Camera(1344, 760, rpy, wide=wide, wide_from_device=wide_from_device)
  lb = daemon._sent_letterbox(1344, 760)
  assert (lb.width, lb.height) == (640, 362)
  codes = _sent_frame_mask(camera, lb, -5.3, 5.3, (-1.75, 1.75))
  now = time.monotonic_ns()
  frame = phone_link.PhoneFrame(None, 1344, 760, 9, now - 50_000_000, wide)
  mask = phone_link.PhoneMask(1, 2, 3.5, codes)
  daemon._publish_mask((mask, frame, now), {}, {}, rpy, wide_from_device)
  source = road_mask.source({})
  got = source.latest()
  assert got.stamp_ns == frame.eof_ns and source.wide == wide and road_mask.fresh(got, now)
  tol = 0.25 if wide else 0.12
  left, right = edges_at(got, 12., 0.)
  assert abs(left + 5.3) < tol and abs(right - 5.3) < tol, (left, right)
  assert lines_at(got, 12., (left, right)) == 2
  scene = SimpleNamespace(valid=True, grid=np.linspace(0., 100., 101), lanes=[], lane_probs=[],
                          edges=[], edge_stds=[], path=np.zeros(101))
  road = fit_road(scene, mask=got)
  assert road.source == 'mask_path_lines' and road.lanes == 3 and abs(road.width - 10.6 / 3) < 0.15
  assert road_mask.source({'STARPILOT_ROAD_MASK': 'off'}) is None
  road_mask.clear()
  assert source.latest() is None


def test_a_stale_mask_is_not_published(tmp_path, monkeypatch):
  monkeypatch.setenv("STARPILOT_ROAD_MASK_PATH", str(tmp_path / "mask.bin"))
  frame = phone_link.PhoneFrame(None, 1344, 760, 9, time.monotonic_ns() - road_mask.MAX_AGE_NS - 1, False)
  daemon._publish_mask((phone_link.PhoneMask(1, 2, 3.5, _codes()), frame, 0), {}, {}, (0., 0., 0.), (0., 0., 0.))
  assert road_mask.PublishedMasks().latest() is None


def test_lines_need_a_clear_view_and_skip_the_edge_paint():
  xs, ys = road_mask.XS, road_mask.YS
  codes = np.zeros((len(xs), len(ys)), np.uint8)
  codes[:, np.abs(ys) < 5.] = DRIVABLE
  for y in (-4.9, 0., 4.9):
    codes[:, np.abs(ys - y) < 0.08] |= LINE
  dashed = codes.copy()
  dashed[np.abs(xs - 12.) < 3., :] &= ~np.uint8(LINE)
  mask = road_mask.RoadMask(xs, ys, codes, 0)
  assert lines_at(mask, 12., (-5., 5.)) == 1
  assert lines_at(road_mask.RoadMask(xs, ys, dashed, 0), 12., (-5., 5.)) == 1, 'a dash gap at 12 m is bridged'
  codes[:, :] = UNSEEN
  assert lines_at(mask, 12., (-5., 5.)) is None


def test_send_errors_are_counted_by_kind(monkeypatch):
  monkeypatch.setattr(phone_link, "PhoneSender", Mock())
  def refused(*args, **kwargs):
    raise ConnectionRefusedError(111, "Connection refused")
  monkeypatch.setattr(phone_link, "_exchange", refused)
  link = phone_link.PhoneLink("127.0.0.1", Mock())
  now = time.monotonic_ns()
  for _ in range(2):
    link.update(now + 10**9)
    link._next = 0
    link.send(phone_link.PhoneFrame(None, 1344, 760, 1, time.monotonic_ns(), False), link._epoch)
  stats = link.window()
  assert stats["phone_win_send_error"] == 2 and stats["phone_win_send_errors"] == {"ConnectionRefusedError:111": 2}
  assert link.window()["phone_win_send_errors"] == {}
