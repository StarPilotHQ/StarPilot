"""StarPort Native live source: the road camera and ego motion straight to one phone, never waiting on detector replies.

Off unless the StarPortNative param holds {"host": ..., "port": ..., "key": <64 hex>}. The key is a shared secret the phone
already holds. Every lease draws a fresh traffic key and generation and announces them in one SL05 datagram sealed with
that secret, so the comma opens no listener. Display only: nothing that drives the car reads anything here.
"""
import json
import math
import os
import secrets
import socket
import struct
import time
import zlib

import numpy as np

from openpilot.starpilot.render_objects import phone_link, student
from openpilot.starpilot.render_objects.scene_sender import INTERVAL, MS, DatagramChannel, SofSceneSender

PARAM = "StarPortNative"
LEASE_NS = 4000 * MS
LEASE_HEAD = struct.Struct("<4s16s12s")
LEASE_BODY = struct.Struct("<32sIQQHHB3f")
MAX_AGE_NS = 100 * MS
CORES = (1, 2)
CONFIG_S = 2.0


def config(raw):
  try:
    c = json.loads(raw or "")
    host, port, key = str(c["host"]).strip(), int(c["port"]), bytes.fromhex(c["key"])
  except (ValueError, TypeError, KeyError, AttributeError):
    return None
  if not host or not 0 < port < 65536 or len(key) != 32:
    return None
  return host, port, key


def calibration_id(width, height, wide, rpy):
  rounded = tuple(round(a, 4) for a in rpy)
  return zlib.crc32(struct.pack("<HHB3f", width, height, wide, *rounded)) or 1


def lease_packet(psk, generation, key, calibration, start_ns, expires_ns, width, height, wide, rpy):
  from cryptography.hazmat.primitives.ciphers.aead import AESGCM
  head = LEASE_HEAD.pack(b"SL05", generation, secrets.token_bytes(12))
  body = LEASE_BODY.pack(key, calibration, start_ns, expires_ns, width, height, wide, *rpy)
  return head + AESGCM(psk).encrypt(head[20:], body, head)


class Live:
  def __init__(self, target, clock=time.monotonic_ns):
    host, port, self.psk = target
    self.clock = clock
    self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.sock.connect((host, port))
    self.sock.setblocking(False)
    self.sender = SofSceneSender(clock)
    self.generation = None
    self.renew_at = 0
    self.next_camera = 0
    self.camera = None
    self.stats = {"frames": 0, "camera": 0, "ego": 0, "leases": 0, "encode_ms": 0.}

  def close(self):
    self.sender.close()
    self.generation = None
    self.sock.close()

  def lease(self, camera):
    """camera is (width, height, wide, rpy). Rotates the key; a changed camera or calibration forces a new lease."""
    now = self.clock()
    if self.generation is not None and camera == self.camera and now < self.renew_at:
      return True
    width, height, wide, rpy = camera
    cid = calibration_id(width, height, wide, rpy)

    def bind(generation, calibration, key, expires_ns):
      packet = lease_packet(self.psk, generation, key, calibration, now, expires_ns, width, height, wide, rpy)
      for _ in range(2):
        try:
          self.sock.send(packet)
        except OSError:
          pass
      self.generation = generation
      return DatagramChannel(self.sock)

    self.generation = None
    if not self.sender.open(opt_in=True, bind=bind, calibration=cid, start_ns=now, expires_ns=now + LEASE_NS + 1000 * MS):
      self.generation = None
      return False
    self.camera, self.renew_at, self.cid = camera, now + LEASE_NS, cid
    self.stats["leases"] += 1
    return True

  def wants_camera(self, stream):
    return self.clock() >= self.next_camera

  def send_camera(self, stream, frame_id, sof_ns, eof_ns, packed):
    now = self.clock()
    if self.generation is None or not 0 <= now - eof_ns <= MAX_AGE_NS:
      return False
    self.next_camera = now + INTERVAL[stream]
    blob = phone_link._encode(packed)
    self.stats["encode_ms"] += (self.clock() - now) / MS
    ok = self.sender.camera_sof(stream, frame_id, sof_ns, eof_ns, self.cid, blob, generation=self.generation)
    self.stats["camera"] += ok
    return ok

  def send_ego(self, publication_ns, speed, accel, yaw):
    if self.generation is None:
      return False
    ok = self.sender.ego(publication_ns, speed, accel, yaw, generation=self.generation)
    self.stats["ego"] += ok
    return ok


def _configure_process():
  from openpilot.common.hardware import PC
  if PC:
    return
  from openpilot.common.realtime import drop_realtime
  try:
    drop_realtime()
    os.setpriority(os.PRIO_PROCESS, 0, 0)
    os.sched_setaffinity(0, CORES)
  except (AttributeError, OSError):
    pass


class _Pack:
  def __init__(self, encoder):
    self.encoder = encoder
    self.host = np.empty(student.INPUT, np.uint8)


def main():
  import openpilot.cereal.messaging as messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from msgq.visionipc import VisionIpcClient
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog
  from openpilot.starpilot.render_objects.daemon import _frame, _student_encoder

  _configure_process()
  params = Params()
  sm = messaging.SubMaster(["carState", "extrinsicsCalibration"])
  pack = _Pack(_student_encoder())
  stream = 0
  client = None
  live = None
  raw = None
  checked = 0.
  logged = time.monotonic()
  rpy = (0., 0., 0.)
  try:
    while True:
      t = time.monotonic()
      if t - checked >= CONFIG_S:
        checked = t
        latest = params.get(PARAM) or ""
        if latest != raw:
          raw = latest
          if live is not None:
            live.close()
            live = None
          target = config(raw)
          if target is not None:
            try:
              live = Live(target)
            except OSError as e:
              cloudlog.warning(f"scene_live: target unreachable {e}")
      if live is None:
        time.sleep(CONFIG_S)
        continue

      if client is None or not client.is_connected():
        client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
        if not client.connect(False):
          client = None
          time.sleep(.1)
          continue

      sm.update(0)
      if sm.updated["extrinsicsCalibration"]:
        calib = tuple(sm["extrinsicsCalibration"].rpyCalib)
        if len(calib) == 3 and all(math.isfinite(a) for a in calib):
          rpy = calib
      if sm.updated["carState"] and sm.valid["carState"]:
        cs = sm["carState"]
        live.send_ego(sm.logMonoTime["carState"], cs.vEgo, cs.aEgo, cs.yawRate)

      if not live.wants_camera(stream):
        client.recv(20)
        continue
      try:
        got = _frame(client, pack=pack, timeout_ms=20)
      except ValueError as e:
        cloudlog.warning(f"scene_live: camera layout {e}")
        time.sleep(CONFIG_S)
        continue
      if got is None:
        continue
      w, h, frame_id, eof_ns, received = got
      sof_ns = int(client.timestamp_sof)
      live.stats["frames"] += 1
      if received is None or int(client.frame_id) != frame_id or not live.lease((w, h, stream, rpy)):
        continue
      live.send_camera(stream, frame_id, sof_ns, eof_ns, pack.host)

      if t - logged >= 30.:
        cloudlog.info(f"scene_live: {live.stats}")
        logged = t
  finally:
    if live is not None:
      live.close()


if __name__ == "__main__":
  main()
