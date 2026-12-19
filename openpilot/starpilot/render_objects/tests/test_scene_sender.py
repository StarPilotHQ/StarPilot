import socket
import struct
import unittest

from unittest.mock import patch

from openpilot.starpilot.render_objects.scene_sender import DatagramChannel, SceneSender, SofSceneSender

MS = 1_000_000
START = 10**16
XYZ = tuple(range(-346, 347))
CONF = (.25, .5, .75, 1., 2., 3.)


def planes(n=2000):
  return struct.pack("<III", n, 4, 4) + b"\xff\xd8" + bytes(n - 4) + b"\xff\xd9" + b"\xff\xd8\xff\xd9" * 2


class Sink:
  def __init__(self):
    self.generation = None
    self.now = START
    self.trusted = True
    self.packets = []
    self.accept = True
    self.advance = 0

  def bind(self, generation, calibration, key, expiry):
    self.generation, self.calibration, self.key, self.expiry = generation, calibration, key, expiry
    self.channel = DatagramChannel(self)
    return self.channel

  type = socket.SOCK_DGRAM

  def gettimeout(self):
    return 0

  def getpeername(self):
    return "bench" if self.trusted else "revoked"

  def send(self, packet, flags):
    self.now += self.advance
    if self.accept:
      self.packets.append(packet)
    return len(packet) if self.accept else 0

  def decode(self, stream, seq=1, magic=b"SN04"):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    parts = []
    for packet in self.packets:
      header = packet[:32]
      magic, generation, cid, number, k, index, count, reserved = struct.unpack("<4s16sIIBBBB", header)
      assert (magic, generation, cid, number, k, index, count, reserved) == (
        magic, self.generation, self.calibration, seq, stream, len(parts), len(self.packets), 0)
      assert len(packet) <= 1200
      parts.append(AESGCM(self.key).decrypt(header[20:], packet[32:], header))
    self.packets.clear()
    return b"".join(parts)


class TestSceneSender(unittest.TestCase):
  def setUp(self):
    self.sink = Sink()
    self.sender = SceneSender(lambda: self.sink.now)
    self.args = dict(opt_in=True, bind=self.sink.bind, calibration=9, start_ns=START, expires_ns=START+5000*MS)

  def test_opt_in_and_renewal(self):
    self.assertFalse(self.sender.ego(START, 1, 2, 3, generation=self.sink.generation))
    for override in ({'opt_in': False}, {'bind': None}, {'calibration': 0}, {'start_ns': START+1},
                     {'expires_ns': START}, {'expires_ns': START+5000*MS+1}, {'bind': lambda *_: None}):
      self.assertFalse(self.sender.open(**(self.args | override)))
      self.assertFalse(self.sender.ego(START, 1, 2, 3, generation=self.sink.generation))
    self.assertTrue(self.sender.open(**self.args))
    old = self.sink.generation, self.sink.key
    self.assertTrue(self.sender.open(**self.args))
    self.assertNotEqual(old[0], self.sink.generation)
    self.assertNotEqual(old[1], self.sink.key)
    self.assertFalse(self.sender.open())
    self.assertFalse(self.sender.ego(START, 1, 2, 3, generation=self.sink.generation))
    self.assertEqual(self.sink.packets, [])

  def test_layout(self):
    self.assertTrue(self.sender.open(**self.args))
    for cam in (0, 1):
      data = planes(65516)
      self.assertTrue(self.sender.camera(cam, 42, START, START, 9, data, generation=self.sink.generation))
      self.assertEqual(len(self.sink.packets), 57)
      self.assertEqual(self.sink.decode(cam), struct.pack("<IQQ", 42, START, START) + data)
    self.assertTrue(self.sender.ego(START, 20, -.5, .25, generation=self.sink.generation))
    self.assertEqual(self.sink.decode(3), struct.pack("<Q3f", START, 20, -.5, .25))
    self.sink.now += 100*MS
    self.assertTrue(self.sender.road(START, self.sink.now, 0, 9, CONF, XYZ, generation=self.sink.generation))
    self.assertEqual(len(self.sink.packets), 2)
    self.assertEqual(self.sink.decode(2), struct.pack("<4s16sIQQQI6f693h", b"RD03", self.sink.generation, 1,
                                                     START, self.sink.now, 0, 9, *CONF, *XYZ))

  def test_invalid_samples(self):
    self.assertTrue(self.sender.open(**self.args))
    for data in (planes(65517), planes()[:-1], b"", bytes(24)):
      self.assertFalse(self.sender.camera(1, 1, START, START, 9, data, generation=self.sink.generation))
    for eof, exposure, cid in ((START, START+1, 9), (START, 0, 8), (START-200*MS-1, 0, 9), (START+1, 0, 9)):
      self.assertFalse(self.sender.camera(0, 1, exposure, eof, cid, planes(), generation=self.sink.generation))
    for pub in (START+1, START-100*MS-1, 0):
      self.assertFalse(self.sender.ego(pub, 1, 2, 3, generation=self.sink.generation))
    self.assertFalse(self.sender.ego(START, float('nan'), 2, 3, generation=self.sink.generation))
    for age, pose, cid, conf, xyz in ((176, 0, 9, CONF, XYZ), (1, START+1, 9, CONF, XYZ),
                                     (1, 0, 7, CONF, XYZ), (1, 0, 9, (2,)*6, XYZ), (1, 0, 9, CONF, (32768,)*693)):
      self.assertFalse(self.sender.road(START-age*MS, START, pose, cid, conf, xyz, generation=self.sink.generation))
    self.assertEqual(self.sink.packets, [])

  def test_drop_and_pacing(self):
    self.assertTrue(self.sender.open(**self.args))
    self.sink.accept = False
    self.assertFalse(self.sender.camera(0, 1, START, START, 9, planes(), generation=self.sink.generation))
    self.sink.accept = True
    self.sink.now += MS
    self.assertFalse(self.sender.camera(0, 2, self.sink.now, self.sink.now, 9, planes(), generation=self.sink.generation))
    self.assertTrue(self.sender.ego(self.sink.now, 1, 2, 3, generation=self.sink.generation))
    self.sink.decode(3)
    self.sink.now += 50*MS
    self.assertFalse(self.sender.camera(0, 3, START, START, 9, planes(), generation=self.sink.generation))
    self.assertTrue(self.sender.camera(0, 4, self.sink.now, self.sink.now, 9, planes(), generation=self.sink.generation))
    self.sink.decode(0, 2)

  def test_expiry_mid_frame(self):
    for advance in (201*MS, 5000*MS):
      self.setUp()
      self.assertTrue(self.sender.open(**self.args))
      self.sink.advance = advance
      self.assertFalse(self.sender.camera(0, 1, START, START, 9, planes(), generation=self.sink.generation))
      self.assertEqual(len(self.sink.packets), 1)
      self.assertEqual(self.sender.ego(self.sink.now, 1, 2, 3, generation=self.sink.generation), advance == 201*MS)

  def test_revocation_rollback_and_wrap(self):
    for cause in ('trust', 'rollback', 'wrap', 'error', 'close'):
      self.setUp()
      self.assertTrue(self.sender.open(**self.args))
      if cause == 'trust':
        self.sink.trusted = False
      elif cause == 'rollback':
        self.sink.now -= 1
      elif cause == 'wrap':
        self.sender._seq[3] = 0xffffffff
      elif cause == 'error':
        self.sink.send = lambda *_: 1/0
      else:
        self.sender.close()
      self.assertFalse(self.sender.ego(self.sink.now, 1, 2, 3, generation=self.sink.generation))
      self.sink.trusted = True
      self.sink.now = START+MS
      self.assertFalse(self.sender.camera(0, 1, self.sink.now, self.sink.now, 9, planes(), generation=self.sink.generation))
      self.assertEqual(self.sink.packets, [])

  def test_capture_belongs_to_active_grant(self):
    self.assertTrue(self.sender.open(**self.args))
    old = self.sink.generation
    self.sink.now += 20*MS
    self.assertTrue(self.sender.open(**self.args))
    now = self.sink.now
    gen = self.sink.generation
    for exposure in (0, START):
      self.assertFalse(self.sender.camera(0, 1, exposure, now, 9, planes(), generation=gen))
    for eof, pose in ((START, 0), (now, START)):
      self.assertFalse(self.sender.road(eof, now, pose, 9, CONF, XYZ, generation=gen))
    self.assertFalse(self.sender.ego(START, 1, 2, 3, generation=gen))
    self.assertFalse(self.sender.ego(now, 1, 2, 3, generation=old))
    self.assertFalse(self.sender.camera(0, 1, now, now, 9, planes(), generation=old))
    self.assertFalse(self.sender.road(now, now, 0, 9, CONF, XYZ, generation=old))
    self.assertEqual(self.sink.packets, [])
    self.assertTrue(self.sender.road(now, now, 0, 9, CONF, XYZ, generation=gen))

  def test_missing_crypto_invalidates_old_grant(self):
    self.assertTrue(self.sender.open(**self.args))
    with patch.dict("sys.modules", {"cryptography.hazmat.primitives.ciphers.aead": None}):
      self.assertFalse(self.sender.open(**self.args))
    self.assertFalse(self.sink.channel.valid())
    self.assertFalse(self.sender.ego(START, 1, 2, 3, generation=self.sink.generation))

  def test_interrupted_fragment_never_resumes(self):
    for cause in ("renew", "revoke", "short", "busy"):
      with self.subTest(cause=cause):
        self.setUp()
        self.assertTrue(self.sender.open(**self.args))
        generation = self.sink.generation
        send = self.sink.send

        def interrupt(packet, flags):
          if not self.sink.packets:
            n = send(packet, flags)
            if cause == "revoke":
              self.sink.channel.revoke()
            if cause == "renew":
              self.assertFalse(self.sender.open(**self.args))
            return n
          if cause == "short":
            return len(packet) - 1
          raise BlockingIOError

        self.sink.send = interrupt
        self.assertFalse(self.sender.camera(0, 1, START, START, 9, planes(5000), generation=generation))
        self.assertEqual(len(self.sink.packets), 1)
        self.sink.packets.clear()
        self.sink.send = send
        now = self.sink.now = START+60*MS
        expected = 2
        if cause in ("renew", "revoke"):
          self.assertFalse(self.sender.ego(now, 1, 2, 3, generation=generation))
          self.assertTrue(self.sender.open(**self.args))
          self.assertNotEqual(generation, self.sink.generation)
          expected = 1
        self.assertTrue(self.sender.camera(0, 2, now, now, 9, planes(), generation=self.sink.generation))
        self.sink.decode(0, expected)

  def test_byte_budget_across_cameras_and_renewal(self):
    self.assertTrue(self.sender.open(**self.args))
    for i in range(5):
      now = self.sink.now = START + (i // 2)*50*MS
      if i == 4:
        self.assertTrue(self.sender.open(**self.args))
      self.assertEqual(self.sender.camera(i % 2, i, now, now, 9, planes(65516), generation=self.sink.generation), i < 4)
    self.assertEqual(len(self.sink.packets), 4*57)
    self.assertTrue(self.sender.ego(now, 1, 2, 3, generation=self.sink.generation))
    now = self.sink.now = START + 1000*MS
    self.assertTrue(self.sender.camera(0, 5, now, now, 9, planes(65516), generation=self.sink.generation))

  def test_packet_budget_even_on_drop(self):
    self.sink.accept = False
    for _ in range(320):
      self.assertTrue(self.sender.open(**self.args))
      self.assertFalse(self.sender.ego(START, 1, 2, 3, generation=self.sink.generation))
    self.sink.accept = True
    self.assertTrue(self.sender.open(**self.args))
    self.assertFalse(self.sender.ego(START, 1, 2, 3, generation=self.sink.generation))
    self.assertEqual(self.sink.packets, [])
    self.sink.now += 1000*MS
    self.assertTrue(self.sender.ego(self.sink.now, 1, 2, 3, generation=self.sink.generation))

  def test_channel_rejects_blocking_and_oversize(self):
    self.sink.gettimeout = lambda: None
    with self.assertRaises(ValueError):
      DatagramChannel(self.sink)
    self.sink.gettimeout = lambda: 0
    channel = DatagramChannel(self.sink)
    self.assertFalse(channel.try_send(bytes(1201)))
    self.sink.gettimeout = lambda: 1
    self.assertFalse(channel.try_send(bytes(1)))
    self.assertEqual(self.sink.packets, [])

  def test_nonblocking_udp_localhost(self):
    with socket.socket(type=socket.SOCK_DGRAM) as receiver, socket.socket(type=socket.SOCK_DGRAM) as writer:
      receiver.bind(("127.0.0.1", 0))
      receiver.settimeout(1)
      writer.connect(receiver.getsockname())
      writer.setblocking(False)
      channel = DatagramChannel(writer)
      self.assertTrue(channel.try_send(b"bench"))
      self.assertEqual(receiver.recv(16), b"bench")
      channel.revoke()
      self.assertFalse(channel.try_send(b"late"))


class TestSofSceneSender(unittest.TestCase):
  def setUp(self):
    self.sink = Sink()
    self.sender = SofSceneSender(lambda: self.sink.now)
    self.assertTrue(self.sender.open(opt_in=True, bind=self.sink.bind, calibration=9, start_ns=START, expires_ns=START+5000*MS))

  def test_sof_layout(self):
    self.sink.now += 30*MS
    sof, eof = START + 1, START + 10*MS
    self.assertFalse(hasattr(self.sender, "camera"))
    self.assertTrue(self.sender.camera_sof(0, 7, sof, eof, 9, planes(), generation=self.sink.generation))
    self.assertEqual(self.sink.decode(0, magic=b"SN05"), struct.pack("<IQQ", 7, sof, eof) + planes())
    self.assertTrue(self.sender.ego(self.sink.now, 1, 2, 3, generation=self.sink.generation))
    self.assertEqual(self.sink.decode(3, magic=b"SN05"), struct.pack("<Q3f", self.sink.now, 1, 2, 3))

  def test_sof_rejects(self):
    self.sink.now += 30*MS
    for sof, eof, cid in ((START+10*MS, START+10*MS, 9), (0, START+10*MS, 9), (START-1, START+10*MS, 9), (START+1, START+10*MS, 8)):
      self.assertFalse(self.sender.camera_sof(0, 7, sof, eof, cid, planes(), generation=self.sink.generation))
    self.assertEqual(self.sink.packets, [])
