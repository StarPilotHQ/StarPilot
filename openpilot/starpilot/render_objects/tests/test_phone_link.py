from concurrent.futures import Future
from io import BytesIO
import socket
import struct
import subprocess
import time
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from openpilot.starpilot.render_objects import channel, daemon, memory, phone_link, student


def reply(seq, stamp, rows):
  return (struct.pack("<4sBBIQffH", b"SPO1", 2, 0, seq, stamp, 9.5, 10., len(rows))
          + b"".join(struct.pack("<H16e", index, *values) for index, values in rows))


def serve_one(sock, rows):
  parts = {}
  while True:
    data, peer = sock.recvfrom(4096)
    magic, kind, flags, i, count, seq, stamp = struct.unpack_from("<4sBBHHIQ", data)
    assert (magic, kind, flags) == (b"SPO1", 1, 0)
    assert i < count and count > 1 and 22 < len(data) <= 1222
    if i < count - 1:
      assert len(data) == 1222
    parts[i] = data[22:]
    if len(parts) == count:
      sock.sendto(reply(seq ^ 1, stamp, []), peer)
      sock.sendto(reply(seq, stamp + 1, []), peer)
      sock.sendto(reply(seq, stamp, rows), peer)
      return b"".join(parts[k] for k in range(count))


def test_phone_round_trip():
  try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  except PermissionError:
    pytest.skip("UDP sockets unavailable")
  with sock:
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(1.)
    link = phone_link.PhoneLink(f"127.0.0.1:{sock.getsockname()[1]}")
    frame = np.zeros(student.INPUT, np.uint8)
    frame[0, :, :, :] = np.array([40, 80, 120, 160, 100, 180])[:, None, None]
    try:
      now = time.monotonic_ns()
      assert link.submit(frame, now, now + phone_link.FRESH_NS)
      assert link.poll() == (True, None)
      frame.fill(0)
      assert not link.submit(frame, now, now + phone_link.FRESH_NS)
      values = [4.2] + [-3.5] * 11 + [1., 1.25, 1.5, 2.]
      blob = serve_one(sock, [(2040, values)])
      while (result := link.poll())[0]:
        time.sleep(.001)
      head = result[1]
      assert head.shape == student.OUTPUT and head.dtype == np.float32
      np.testing.assert_array_equal(head[0, 2040], np.array(values, np.float16).astype(np.float32))
      assert (np.delete(head[0, :, :12], 2040, axis=0) < -30).all()
      boxes = student.decode(head, student.detect.Letterbox(640, 384, 1., 1.), 384)
      assert len(boxes) == 1 and boxes[0].cls == 0
      info = link.health()
      assert info["phone_lost"] == 0 and info["phone_replies"] == 1
      assert info["phone_rtt_ms"] >= 0 and info["phone_age_ms"] >= 0
      assert link.poll() == (False, None)
    finally:
      link.close()
  offset = 12
  for size, shape, pattern in zip(struct.unpack_from("<III", blob), [(384, 640), (192, 320), (192, 320)],
                                  [[[40, 80], [120, 160]], 100, 180], strict=True):
    with Image.open(BytesIO(blob[offset:offset+size])) as img:
      assert img.mode == "L" and img.format == "JPEG"
      plane = np.asarray(img)
      assert plane.shape == shape
      np.testing.assert_allclose(plane[:2, :2], pattern, atol=6)
    offset += size
  assert offset == len(blob)


def test_empty_max_and_malformed_replies():
  def unpack(data):
    return phone_link._unpack(data, 7, 123)

  empty = reply(7, 123, [])
  assert student.decode(unpack(empty), student.detect.Letterbox(640, 384, 1., 1.), 384) == []
  rows = [(5039 - i, [i + .125] * 16) for i in range(121)]
  head = unpack(reply(7, 123, rows[:120]))
  for index, values in rows[:120]:
    np.testing.assert_array_equal(head[0, index], values)
  for data in (empty[:-1], empty + b"x", b"xx" + empty[2:], reply(6, 123, []), reply(7, 124, []),
               reply(7, 123, rows), reply(7, 123, rows[:1] * 2), reply(7, 123, [(5040, [0.] * 16)]),
               reply(7, 123, [(0, [np.nan] * 16)]), reply(7, 123, rows[:1])[:-1]):
    assert unpack(data) is None


def test_expiry_drops_late_results_and_never_queues(monkeypatch):
  now = 1_000_000_000
  monkeypatch.setattr(phone_link, "time", SimpleNamespace(monotonic_ns=lambda: now))
  link = phone_link.PhoneLink("127.0.0.1")
  job = Future()
  monkeypatch.setattr(link._worker, "submit", lambda *args: job)
  frame = np.zeros(student.INPUT, np.uint8)
  end = now + 2_000_000_000
  assert not link.submit(frame, now - phone_link.FRESH_NS, end)
  assert not link.submit(frame, now, now)
  assert link.submit(frame, now, end)
  now += 100_000_000
  assert not link.submit(frame, now, end)
  assert link.poll() == (True, None)
  now += phone_link.FRESH_NS
  assert link.poll() == (False, None)
  assert link.health()["phone_lost"] == 1
  job.set_result((object(), now, 1.))
  assert link.poll() == (False, None)
  assert link.health()["phone_age_ms"] is None
  now += 600_000_000
  job = Future()
  assert link.submit(frame, now, end)
  job.set_result(("new", now, 2.))
  assert link.poll() == (False, "new")
  assert link.throttled and not link.submit(frame, now, end)
  link.close()


def test_params_default_off(tmp_path):
  from openpilot.common.params import Params
  params = Params(str(tmp_path))
  assert params.get_default_value("PhoneOffload") is False
  assert params.get_default_value("PhoneOffloadHost") == ""
  assert params.get_default_value("PhoneOffloadFallback") is False
  params.put_bool("PhoneOffload", True, block=True)
  assert not daemon._phone_host(params)
  params.put("PhoneOffloadHost", "127.0.0.1:5601", block=True)
  assert daemon._phone_host(params) == "127.0.0.1:5601"
  params.put_bool("PhoneOffload", False, block=True)
  assert not daemon._phone_host(params)


def test_no_driving_consumers():
  result = subprocess.run(["git", "grep", "-nE", "PhoneOffload|phone_link|render_objects", "--",
                           "openpilot/selfdrive/controls", "openpilot/selfdrive/selfdrived", "openpilot/selfdrive/planning"],
                          cwd=daemon.ROOT, capture_output=True, text=True)
  assert result.returncode == 1, result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["off", "fresh", "lost", "error", "thermal", "driving"])
def test_detector_offload_and_fallback(monkeypatch, tmp_path, mode):
  import sys
  from unittest.mock import Mock
  import openpilot.cereal
  from openpilot.starpilot.ui import view3d_log

  clock = 1_000_000_000
  path = str(tmp_path / "objects")
  monkeypatch.setenv("STARPILOT_RENDER_OBJECTS_PATH", path)
  reader = channel.Reader(path, clock=lambda: clock)
  frame = np.zeros(student.INPUT, np.uint8)
  head = np.full(student.OUTPUT, -100., np.float32)
  runner = Mock(student=True, host=frame, pieces=[1], next=1, busy=False)
  runner.step.return_value = True
  runner.result.return_value = (head, None)
  phone_head = head.copy()
  phone_head[0, 2280, 0] = 4.
  phone_head[0, 2280, 12:] = 3.
  job = Future()
  submit = Mock(return_value=job)
  monkeypatch.setattr(phone_link, "ThreadPoolExecutor", lambda **kw: Mock(submit=submit))
  if mode in ("lost", "error"):
    monkeypatch.setattr(phone_link, "FAILOVER_NS", 120_000_000)

  class Complete(Exception):
    pass

  class Signals(dict):
    def update(self, timeout):
      nonlocal clock
      if reader.latest() is not None:
        raise Complete
      assert clock < 2_000_000_000
      if timeout:
        clock += 50_000_000
        self["driverStateV2"].frameId += 1
      self.updated = {"extrinsicsCalibration": False, "drivingModelData": False, "driverStateV2": bool(timeout)}
      self.logMonoTime = dict.fromkeys(self, clock)
      if submit.called:
        if mode == "fresh":
          job.set_result((phone_head, clock, 16.))
        elif mode == "error":
          job.set_exception(OSError())
        self["deviceState"].thermalStatus = "hot" if mode == "thermal" else "ok"
        self["drivingModelData"].big = mode != "driving"

  sm = Signals(driverStateV2=SimpleNamespace(frameId=0, modelExecutionTime=.015),
               drivingModelData=SimpleNamespace(big=True, frameDropPerc=0.),
               deviceState=SimpleNamespace(thermalStatus="ok", memoryUsagePercent=10, cpuUsagePercent=[]))
  sm.valid = sm.seen = {**dict.fromkeys(sm, True), "carState": False, "deviceMotion": False}
  messaging = SimpleNamespace(SubMaster=lambda _: sm)
  monkeypatch.setattr(openpilot.cereal, "messaging", messaging, raising=False)
  monkeypatch.setitem(sys.modules, "openpilot.cereal.messaging", messaging)
  monkeypatch.setitem(sys.modules, "openpilot.cereal.visionipc", SimpleNamespace(VisionStreamType=Mock()))
  monkeypatch.setitem(sys.modules, "msgq.visionipc", SimpleNamespace(VisionIpcClient=Mock()))
  params = Mock(get_bool=lambda _: mode != "off", get=lambda _: "phone:5601")
  monkeypatch.setitem(sys.modules, "openpilot.common.params", SimpleNamespace(Params=lambda: params))
  monkeypatch.setitem(sys.modules, "openpilot.common.swaglog", SimpleNamespace(cloudlog=Mock()))
  monkeypatch.setattr(view3d_log, "write", Mock())
  monkeypatch.setattr(view3d_log, "set_process", Mock())
  monkeypatch.setattr(view3d_log, "versions", dict)
  monkeypatch.setattr(daemon, "time", SimpleNamespace(monotonic_ns=lambda: clock, monotonic=lambda: clock / 1e9,
                                                     thread_time=lambda: 0., sleep=lambda _: None))
  monkeypatch.setattr(daemon, "_configure_process", Mock())
  monkeypatch.setattr(daemon, "_pin_threads", Mock())
  monkeypatch.setattr(daemon, "allowed", lambda _: True)
  monkeypatch.setattr(daemon.Shedder, "ready", lambda _: True)
  monkeypatch.setattr(daemon, "verified_pieces", lambda: [1])
  monkeypatch.setattr(daemon, "Runner", lambda _: runner)
  monkeypatch.setattr(phone_link, "time", daemon.time)
  monkeypatch.setattr(daemon, "_frame", lambda *a, **kw: (1344, 760, 42, clock, clock / 1e9))
  with pytest.raises(Complete):
    daemon._run_detector(daemon._FullCollections())
  assert submit.call_count == int(mode != "off")
  packet = reader.latest()
  if mode in ("thermal", "driving"):
    assert packet.shed and packet.frame_id == -1
    objects = memory.ObjectMemory()
    objects.observe(.95, 0, [channel.Seen(0, .9, 10., 0.)])
    objects.observe(1., 1, [channel.Seen(0, .9, 10., 0.)])
    objects.observe(1., packet.frame_id, packet.objects, shed=packet.shed)
    assert objects.visible(1.)
    assert not objects.visible(1. + memory.FADE_S + .1)
  else:
    assert packet.frame_id == 42 and not packet.shed
    assert len(packet.objects) == int(mode == "fresh")
  assert runner.start.call_count == runner.result.call_count == int(mode in ("off", "lost", "error"))


def _clocked(monkeypatch):
  clock = [1_000_000_000]
  monkeypatch.setattr(phone_link, "time", SimpleNamespace(monotonic_ns=lambda: clock[0]))
  link = phone_link.PhoneLink("127.0.0.1")
  jobs = []

  def submit(*args):
    jobs.append(Future())
    return jobs[-1]
  monkeypatch.setattr(link._worker, "submit", submit)
  return link, clock, jobs


def _attempt(link, clock, jobs, answer):
  frame = np.zeros(student.INPUT, np.uint8)
  assert link.submit(frame, clock[0], clock[0] + 2_000_000_000)
  if answer:
    jobs[-1].set_result((object(), clock[0], 3.))
  else:
    jobs[-1].set_result(None)
    clock[0] += phone_link.FRESH_NS + 1
  head = link.poll()[1]
  clock[0] += phone_link.PROBE_NS
  return head


def test_lost_frames_alone_never_leave_the_phone(monkeypatch):
  link, clock, jobs = _clocked(monkeypatch)
  for answered in (True, False, False, True, False, True, False, False):
    _attempt(link, clock, jobs, answered)
  assert link.mode == "phone" and link.reason == "starting"


def test_four_silent_seconds_fall_back_then_eight_steady_replies_return(monkeypatch):
  link, clock, jobs = _clocked(monkeypatch)
  _attempt(link, clock, jobs, True)
  for _ in range(9):
    _attempt(link, clock, jobs, False)
  assert link.mode == "gpu" and link.reason == "no replies 4 s"
  assert link.health()["phone_mode"] == "gpu"
  assert link.poll() == (False, None) and not link.throttled
  for i in range(phone_link.RECOVER_REPLIES - 1):
    assert _attempt(link, clock, jobs, True) is None
    assert link.mode == "gpu"
  _attempt(link, clock, jobs, False)
  for i in range(phone_link.RECOVER_REPLIES - 1):
    _attempt(link, clock, jobs, True)
  assert link.mode == "gpu", "a miss restarts the count"
  assert _attempt(link, clock, jobs, True) is not None
  assert link.mode == "phone" and link.reason == "8 steady replies"


def test_probes_in_gpu_mode_never_make_the_daemon_wait(monkeypatch):
  link, clock, jobs = _clocked(monkeypatch)
  for _ in range(9):
    _attempt(link, clock, jobs, False)
  assert link.mode == "gpu"
  frame = np.zeros(student.INPUT, np.uint8)
  assert link.submit(frame, clock[0], clock[0] + 2_000_000_000)
  assert link.poll() == (False, None)
  assert not link.submit(frame, clock[0], clock[0] + 2_000_000_000), "one probe at a time, twice a second at most"


def test_a_long_idle_gap_is_not_silence(monkeypatch):
  link, clock, jobs = _clocked(monkeypatch)
  clock[0] += 600_000_000_000
  frame = np.zeros(student.INPUT, np.uint8)
  assert link.submit(frame, clock[0], clock[0] + 2_000_000_000)
  assert link.mode == "phone"


def test_every_part_is_sent_twice_and_a_lost_first_copy_still_completes(monkeypatch):
  try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  except PermissionError:
    pytest.skip("UDP sockets unavailable")
  with sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8_000_000)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(1.)
    frame = np.zeros(student.INPUT, np.uint8)
    frame[0, :, :, :] = np.array([40, 80, 120, 160, 100, 180])[:, None, None]
    now = time.monotonic_ns()
    job = phone_link._exchange(("127.0.0.1", sock.getsockname()[1]), 7, frame, now + 1_000_000_000, now + 50_000_000)
    assert job is None
    order = []
    count = None
    while True:
      try:
        data, _ = sock.recvfrom(4096)
      except TimeoutError:
        break
      _, _, _, i, count, _, _ = struct.unpack_from("<4sBBHHIQ", data)
      order.append(i)
    assert len(order) == 2 * count
    assert order[:count] == list(range(count)) and order[count:] == list(range(count - 1, -1, -1))


def test_phone_only_never_leaves_the_phone_and_says_when_it_is_silent(monkeypatch):
  link, clock, jobs = _clocked(monkeypatch)
  link.set_only(True)
  assert link.reason == phone_link.ONLY
  for _ in range(12):
    _attempt(link, clock, jobs, False)
  assert link.mode == "phone" and link.reason == phone_link.SILENT
  assert link.health()["phone_reason"] == "Phone silent"
  assert _attempt(link, clock, jobs, True) is not None
  assert link.mode == "phone" and link.reason == phone_link.ONLY
  link.set_only(False)
  for _ in range(12):
    _attempt(link, clock, jobs, False)
  assert link.mode == "gpu"


def test_replies_up_to_the_freshness_window_count(monkeypatch):
  assert phone_link.FRESH_NS == 400_000_000
