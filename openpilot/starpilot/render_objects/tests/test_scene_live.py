import json
import socket
import struct
import unittest

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from openpilot.starpilot.render_objects import student
from openpilot.starpilot.render_objects.scene_live import LEASE_BODY, LEASE_HEAD, Live, calibration_id, config
from openpilot.starpilot.render_objects.scene_sender import HEADER, MS

PSK = bytes(range(32))
START = 10**16
CAMERA = (1344, 760, 0, (0., .01, -.02))


class TestConfig(unittest.TestCase):
  def test_parse(self):
    good = {"host": "127.0.0.1", "port": 5300, "key": PSK.hex()}
    self.assertEqual(config(json.dumps(good)), ("127.0.0.1", 5300, PSK))
    for bad in ("", "{}", "[]", "nope", json.dumps(good | {"key": "00"}), json.dumps(good | {"port": 0}),
                json.dumps(good | {"host": " "}), json.dumps(good | {"key": "zz" * 32})):
      self.assertIsNone(config(bad))

  def test_calibration_id(self):
    a = calibration_id(*CAMERA)
    self.assertNotEqual(a, 0)
    self.assertEqual(a, calibration_id(1344, 760, 0, (0., .01, -.02000001)))
    self.assertNotEqual(a, calibration_id(1344, 760, 0, (0., .02, -.02)))
    self.assertNotEqual(a, calibration_id(1344, 760, 1, CAMERA[3]))


class TestLive(unittest.TestCase):
  def setUp(self):
    self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.rx.bind(("127.0.0.1", 0))
    self.rx.settimeout(1)
    self.now = START
    self.live = Live(("127.0.0.1", self.rx.getsockname()[1], PSK), clock=lambda: self.now)

  def tearDown(self):
    self.live.close()
    self.rx.close()

  def packets(self):
    out = []
    self.rx.settimeout(.05)
    try:
      while True:
        out.append(self.rx.recv(2048))
    except TimeoutError:
      return out

  def lease(self):
    packets = self.packets()
    self.assertEqual(len(packets), 2)
    head = packets[0][:LEASE_HEAD.size]
    magic, generation, nonce = LEASE_HEAD.unpack(head)
    self.assertEqual(magic, b"SL05")
    body = LEASE_BODY.unpack(AESGCM(PSK).decrypt(nonce, packets[0][LEASE_HEAD.size:], head))
    return generation, body

  def decode(self, key, packets):
    parts = {}
    for p in packets:
      magic, generation, cid, seq, stream, index, count, _ = HEADER.unpack_from(p)
      self.assertEqual(magic, b"SN05")
      parts.setdefault(stream, []).append(AESGCM(key).decrypt(p[20:32], p[32:], p[:32]))
    return {k: b"".join(v) for k, v in parts.items()}

  def test_lease_camera_and_ego(self):
    self.assertTrue(self.live.lease(CAMERA))
    generation, (key, cid, start, expires, w, h, wide, *rpy) = self.lease()
    self.assertEqual((cid, start, w, h, wide), (calibration_id(*CAMERA), START, 1344, 760, 0))
    self.assertLessEqual(expires - start, 5000 * MS)
    self.assertEqual(generation, self.live.generation)

    self.now += 30 * MS
    packed = np.zeros(student.INPUT, np.uint8)
    self.assertTrue(self.live.send_camera(0, 11, START + MS, START + 20 * MS, packed))
    self.assertFalse(self.live.wants_camera(0))
    self.assertTrue(self.live.send_ego(self.now, 12.5, .5, -.1))
    got = self.decode(key, self.packets())
    frame, sof, eof = struct.unpack_from("<IQQ", got[0])
    self.assertEqual((frame, sof, eof), (11, START + MS, START + 20 * MS))
    self.assertEqual(got[0][32:34], b"\xff\xd8")
    self.assertEqual(struct.unpack("<Q3f", got[3])[0], self.now)

  def test_stale_frame_dropped(self):
    self.assertTrue(self.live.lease(CAMERA))
    self.lease()
    self.now += 150 * MS
    self.assertFalse(self.live.send_camera(0, 1, START + MS, START + 20 * MS, np.zeros(student.INPUT, np.uint8)))
    self.assertEqual(self.packets(), [])

  def test_renewal_rotates_key(self):
    self.assertTrue(self.live.lease(CAMERA))
    first = self.lease()
    self.now += MS
    self.assertTrue(self.live.lease(CAMERA))
    self.assertEqual(self.packets(), [])
    self.now += 4000 * MS
    self.assertTrue(self.live.lease(CAMERA))
    second = self.lease()
    self.assertNotEqual(first[0], second[0])
    self.assertNotEqual(first[1][0], second[1][0])
    self.now += MS
    self.assertTrue(self.live.lease((1344, 760, 0, (0., .05, -.02))))
    self.assertNotEqual(self.lease()[1][1], second[1][1])


if __name__ == "__main__":
  unittest.main()
