from io import BytesIO
import socket
import struct
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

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
    frame = np.zeros(student.INPUT, np.uint8)
    frame[0, :, :, :] = np.array([40, 80, 120, 160, 100, 180])[:, None, None]
    now = time.monotonic_ns()
    end = now + phone_link.FRESH_NS
    camera = Mock()
    camera.read.side_effect = [phone_link.PhoneFrame(frame, 1344, 760, 42, now)]
    link = phone_link.PhoneLink(f"127.0.0.1:{sock.getsockname()[1]}", lambda: camera)
    try:
      assert link.update(end) == ("phone", None)
      values = [4.2] + [-3.5] * 11 + [1., 1.25, 1.5, 2.]
      blob = serve_one(sock, [(2040, values)])
      while (result := link.update(end)[1]) is None:
        assert time.monotonic_ns() < end
        time.sleep(.001)
      captured, head, rtt = result
      assert captured.frame_id == 42 and rtt >= 0
      assert head.shape == student.OUTPUT and head.dtype == np.float32
      np.testing.assert_array_equal(head[0, 2040], np.array(values, np.float16).astype(np.float32))
      assert (np.delete(head[0, :, :12], 2040, axis=0) < -30).all()
      boxes = student.decode(head, student.detect.Letterbox(640, 384, 1., 1.), 384)
      assert len(boxes) == 1 and boxes[0].cls == 0
      info = link.health()
      assert info["phone_lost"] == 0 and info["phone_replies"] == 1
      assert info["phone_rtt_ms"] >= 0 and info["phone_age_ms"] >= 0
      assert link.update(0) == ("phone", None)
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


def test_pinning_detector_threads_skips_phone_worker(monkeypatch):
  os = Mock(SCHED_OTHER=0, PRIO_PROCESS=0)
  os.sysconf.return_value = 8
  monkeypatch.setattr(phone_link, "os", os)
  monkeypatch.setattr(daemon, "os", os)
  monkeypatch.setattr(daemon, "_detector_cores", lambda: (4, 6))
  ready = threading.Event()
  tids = []

  def affinity(*args):
    tids.append(threading.get_native_id())
    ready.set()

  os.sched_setaffinity.side_effect = affinity
  camera = Mock()
  link = phone_link.PhoneLink("127.0.0.1", camera)
  try:
    assert ready.wait(1)
    tid = link.sender.native_id
    assert tids == [tid] and tid != threading.get_native_id()
    camera.assert_not_called()
    os.sched_param.assert_called_once_with(0)
    os.sched_setscheduler.assert_called_once_with(0, os.SCHED_OTHER, os.sched_param.return_value)
    os.setpriority.assert_called_once_with(os.PRIO_PROCESS, 0, 0)
    os.sched_setaffinity.assert_called_once_with(0, range(8))
    os.sched_setaffinity.reset_mock()
    main = threading.get_native_id()
    os.listdir.return_value = [str(main), str(tid)]
    os.sched_getaffinity.return_value = set(range(8))
    daemon._pin_threads(link)
    os.sched_getaffinity.assert_called_once_with(main)
    os.sched_setaffinity.assert_called_once_with(main, (4, 6))
  finally:
    link.close()
  assert not link.sender.is_alive()


def _frame(now):
  return phone_link.PhoneFrame(np.zeros(student.INPUT, np.uint8), 1344, 760, 42, now)


@pytest.mark.parametrize("wide", ["ok", "missing", "size", "timeout", "error", "recover"])
def test_sender_alternates_or_keeps_narrow_cadence(monkeypatch, wide):
  import sys
  from openpilot.cereal.visionipc import VisionStreamType

  clock = 1_000_000_000
  requests = []
  narrow = Mock(width=1344, height=760)
  side = Mock(width=1928 if wide == "size" else 1344, height=760)
  ipc = Mock(side_effect=lambda name, stream, conflate: side if stream == VisionStreamType.VISION_STREAM_WIDE_ROAD else narrow)
  ipc.available_streams.return_value = set() if wide == "missing" else {VisionStreamType.VISION_STREAM_WIDE_ROAD}
  monkeypatch.setitem(sys.modules, "msgq.visionipc", SimpleNamespace(VisionIpcClient=ipc))
  monkeypatch.setattr(daemon, "_student_encoder", Mock())

  def read(client, *, pack, timeout_ms):
    if client is side:
      if wide == "error":
        raise OSError()
      if wide == "timeout" or (wide == "recover" and len(requests) == 3):
        return None
    pack.host.fill(client is side)
    return 1344, 760, 42, clock, clock / 1e9

  def exchange(address, seq, packed, *args, **kwargs):
    requests.append((clock, packed.flat[0]))
    return "head", clock, 8.

  def ready(link):
    nonlocal clock
    if len(requests) == (22 if wide == "recover" else 6):
      return None
    clock = max(clock, link._gate())
    link.update(clock + phone_link.FRESH_NS)
    return link._epoch

  monkeypatch.setattr(daemon, "_frame", Mock(side_effect=read))
  monkeypatch.setattr(phone_link, "time", SimpleNamespace(monotonic_ns=lambda: clock))
  monkeypatch.setattr(phone_link, "_exchange", exchange)
  monkeypatch.setattr(phone_link.PhoneLink, "wait_ready", ready)
  link = phone_link.PhoneLink("phone", daemon._PhoneCamera, lambda: daemon._PhoneCamera(VisionStreamType.VISION_STREAM_WIDE_ROAD))
  link.sender.join(1.)
  assert not link.sender.is_alive()
  times, cameras = zip(*requests)
  info = link.health()
  assert info["phone_lost"] == 0 and info["phone_replies"] == len(requests) and info["phone_rtt_ms"] == 8.
  if wide == "ok":
    assert cameras == (0, 1) * 3
    assert list(np.diff(times)) == [50_000_000] * 5
    assert info["phone_replies_wide"] == info["phone_replies_narrow"] == 3
    assert ipc.call_count == 2
  elif wide == "recover":
    assert cameras[:3] == (0, 1, 0) and cameras[-3:] == (1, 0, 1)
    assert list(np.diff(times[2:18])) == [66_666_667] * 15
  else:
    assert cameras == (0,) * 6
    assert list(np.diff(times)) == [66_666_667] * 5
    assert info["phone_replies_wide"] == 0 and info["phone_replies_narrow"] == 6
    if wide in ("missing", "size"):
      assert all(call.args[0] is narrow for call in daemon._frame.call_args_list)
  link.close()


def test_latest_reply_owns_its_pixels_and_is_consumed_once(monkeypatch):
  import sys
  ready = threading.Event()
  client = Mock(frame_id=0, width=1344, height=760, stride=1344, uv_offset=1344*760, num_buffers=18)
  data = np.zeros(1344*760*3//2, np.uint8)

  def recv(timeout):
    if client.frame_id == 2:
      ready.set()
      time.sleep(timeout / 1000)
      return None
    client.frame_id += 1
    client.timestamp_eof = time.monotonic_ns()
    return SimpleNamespace(frame_id=client.frame_id, data=data)

  client.recv.side_effect = recv
  ipc = Mock(return_value=client)
  monkeypatch.setitem(sys.modules, "openpilot.cereal.visionipc", SimpleNamespace(VisionStreamType=Mock(VISION_STREAM_NARROW_ROAD=1)))
  monkeypatch.setitem(sys.modules, "msgq.visionipc", SimpleNamespace(VisionIpcClient=ipc))
  encoder = Mock()
  encoder.encode.side_effect = lambda y, uv, out: out.fill(client.frame_id)
  monkeypatch.setattr(daemon, "_student_encoder", lambda: encoder)
  monkeypatch.setattr(phone_link, "_exchange", lambda *args, **kwargs: (client.frame_id, time.monotonic_ns(), float(client.frame_id)))
  link = phone_link.PhoneLink("127.0.0.1", daemon._PhoneCamera)
  try:
    end = time.monotonic_ns() + 2_000_000_000
    assert link.update(end) == ("phone", None)
    assert ready.wait(1)
    ipc.assert_called_once_with("camerad", 1, True)
    assert 0 < client.recv.call_args.args[0] <= 50
    frame, head, rtt = link.update(end)[1]
    assert (frame.frame_id, frame.eof_ns, head, rtt) == (2, client.timestamp_eof, 2, 2.)
    assert np.all(frame.packed == 2) and np.all(encoder.encode.call_args_list[0].args[2] == 1)
    assert link.update(end) == ("phone", None)
  finally:
    link.close()


def test_alternating_phone_results_keep_both_display_tracks(monkeypatch, tmp_path):
  from openpilot.selfdrive.ui.onroad.birds_eye_objects import ObjectLayer
  from openpilot.starpilot.render_objects.classes import VEHICLE
  from openpilot.starpilot.render_objects.detect import Box

  clock = 1_000_000_000
  path = str(tmp_path / "objects")
  monkeypatch.setenv("STARPILOT_RENDER_OBJECTS_PATH", path)
  monkeypatch.setattr(daemon, "time", SimpleNamespace(monotonic_ns=lambda: clock, monotonic=lambda: clock / 1e9))
  monkeypatch.setattr(student, "decode", lambda boxes, *_: boxes)
  monkeypatch.setattr(student, "cv2", Mock())
  monkeypatch.setattr(student, "Regions", Mock())
  monkeypatch.setattr(daemon, "observed_lamp", Mock(return_value=0))
  reader = channel.Reader(path, clock=lambda: clock)
  layer = ObjectLayer(reader=reader, gyro=None, clock=lambda: clock / 1e9)
  sm = SimpleNamespace(seen={"carState": False, "deviceMotion": False})
  runner = Mock(student=True)
  narrow = daemon.Camera(1344, 760)
  wide = daemon.Camera(1344, 760, wide=True)

  def box(cam, x, y):
    u = cam.cx + cam.f * y / x
    v = cam.cy + cam.f * cam.height_m / x
    return Box(VEHICLE, .95, u - cam.f / x, v - 1.6 * cam.f / x, u + cam.f / x, v)

  def finish(cam, frame_id, boxes):
    nonlocal clock
    clock += 50_000_000
    packet = (None, frame_id, 760, cam, daemon.EgoMotion(clock / 1e9))
    assert daemon._finish(runner, packet, sm, boxes, None, clock + 1_000_000, packed=runner.host)[1]
    shown = layer.update(0., True)
    assert not layer.failed
    return layer.steady([(o.alpha, (o.x, o.y, 0.)) for o in shown], [o.track_id for o in shown], [])

  for i in range(5):
    finish(narrow, i, [box(narrow, 16., 0.), box(narrow, 16., 8.9)])
    poses = finish(wide, i, [box(wide, 16., 0.), box(wide, 16., 9.), box(wide, 12., -11.)])
    assert len(reader.latest().objects) == 2
    if i:
      assert len(poses) == 3
      assert all(alpha == 1. for alpha, _ in poses)
  assert [o.sightings for o in layer.memory.objects] == [5, 5, 5]
  assert all(o.missed_frames == 0 for o in layer.memory.objects)
  assert student.Regions.call_count == 5 and daemon.observed_lamp.call_count == 10
  for i in range(5, 9):
    finish(wide, i, [])
  assert [o.track_id for o in layer.shown] == [1, 2]
  assert all(o.alpha == 1. for o in layer.shown)


def test_vehicle_hands_over_between_cameras_without_a_new_id():
  objects = memory.ObjectMemory()
  for i, (wide, y) in enumerate([(False, 8.), (False, 8.7), (True, 9.5), (True, 9.8), (False, 8.7)]):
    now = i * .2
    objects.advance(now, 0., 0.)
    objects.observe(now, i + (channel.WIDE_FRAME if wide else 0), [channel.Seen(0, .95, 16., y)])
    assert len(objects.objects) == 1 and objects.objects[0].wide == wide
    if i:
      assert [o.track_id for o in objects.visible(now)] == [1]


def test_health_hold_cancels_capture_exchange_and_handoff(monkeypatch):
  link, clock, exchange = _clocked(monkeypatch)
  end = clock[0] + phone_link.FRESH_NS
  epoch = link.wait_ready()
  link.update(0)
  link.update(end)
  link.send(_frame(clock[0]), epoch)
  exchange.assert_not_called()
  permissions = []

  def pause(address, seq, packed, send_by, expires, allowed, info=None, copies=1, **kwargs):
    permissions.append(allowed())
    link.update(0)
    link.update(end)
    permissions.append(allowed())
    return "old", clock[0], 1.

  exchange.side_effect = pause
  link.send(_frame(clock[0]), link._epoch)
  exchange.assert_called_once()
  assert permissions == [True, False]
  assert link.update(end) == ("phone", None)
  assert link.health()["phone_replies"] == 0


def test_expiry_drops_late_results_and_retries_after_one_interval(monkeypatch):
  link, clock, exchange = _clocked(monkeypatch)
  epoch = link.wait_ready()
  link.send(_frame(clock[0] - phone_link.FRESH_NS), epoch)
  exchange.assert_not_called()

  def late(*args, **kwargs):
    clock[0] += phone_link.FRESH_NS
    return "late", clock[0], 400.

  exchange.side_effect = late
  link.send(_frame(clock[0]), epoch)
  end = clock[0] + 2_000_000_000
  assert link.update(end) == ("phone", None)
  assert link.health()["phone_lost"] == 1
  assert link.health()["phone_age_ms"] is None
  clock[0] += phone_link.INTERVAL_NS - 1
  link.send(_frame(clock[0]), epoch)
  exchange.assert_called_once()
  clock[0] += 1
  exchange.side_effect = None
  exchange.return_value = ("new", clock[0], 2.)
  link.send(_frame(clock[0]), epoch)
  assert link.update(end)[1][1] == "new"
  link.send(_frame(clock[0]), epoch)
  assert exchange.call_count == 2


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
  monkeypatch.setattr(phone_link, "time", SimpleNamespace(monotonic_ns=lambda: clock))
  monkeypatch.setattr(phone_link, "PhoneSender", Mock())
  link = phone_link.PhoneLink("phone:5601", Mock())
  monkeypatch.setattr(daemon, "PhoneLink", Mock(return_value=link))
  exchange = Mock(return_value=None)
  monkeypatch.setattr(phone_link, "_exchange", exchange)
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
        clock += timeout * 1_000_000 if mode == "fresh" else 50_000_000
        self["driverStateV2"].frameId += 1
      self.updated = {"extrinsicsCalibration": False, "drivingModelData": False, "driverStateV2": bool(timeout)}
      self.logMonoTime = dict.fromkeys(self, clock)
      if mode == "fresh":
        self.updated["driverStateV2"] = False
        self.logMonoTime["driverStateV2"] = 1_000_000_000
      if link._deadline and not exchange.called:
        if mode == "fresh":
          exchange.return_value = (phone_head, clock, 16.)
        elif mode == "error":
          exchange.side_effect = OSError()
        link.send(_frame(clock), link._epoch)
      if exchange.called:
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
  pickup = Mock(side_effect=lambda *a, **kw: (1344, 760, 42, clock, clock / 1e9))
  monkeypatch.setattr(daemon, "_frame", pickup)
  with pytest.raises(Complete):
    daemon._run_detector(daemon._FullCollections())
  assert exchange.call_count == int(mode != "off")
  assert pickup.call_count == int(mode in ("off", "lost", "error"))
  packet = reader.latest()
  if mode in ("thermal", "driving"):
    assert link._deadline == 0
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
  monkeypatch.setattr(phone_link, "PhoneSender", Mock())
  exchange = Mock(return_value=None)
  monkeypatch.setattr(phone_link, "_exchange", exchange)
  link = phone_link.PhoneLink("127.0.0.1", Mock())
  link.update(clock[0] + 2_000_000_000)
  return link, clock, exchange


def _attempt(link, clock, jobs, answer):
  end = clock[0] + 2_000_000_000
  link.update(end)
  jobs.return_value = (object(), clock[0], 3.) if answer else None
  calls = jobs.call_count
  link.send(_frame(clock[0]), link._epoch)
  assert jobs.call_count == calls + 1
  result = link.update(end)[1]
  clock[0] += phone_link.PROBE_NS
  return result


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
  assert link.update(clock[0] + phone_link.FRESH_NS) == ("gpu", None)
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
  assert link.update(clock[0] + 2_000_000_000) == ("gpu", None)
  epoch = link.wait_ready()
  link.send(_frame(clock[0]), epoch)
  count = jobs.call_count
  clock[0] += phone_link.PROBE_NS - 1
  link.send(_frame(clock[0]), epoch)
  assert jobs.call_count == count
  assert link.update(clock[0] + phone_link.FRESH_NS) == ("gpu", None)


def test_a_long_idle_gap_is_not_silence(monkeypatch):
  link, clock, _ = _clocked(monkeypatch)
  link.update(0)
  clock[0] += 600_000_000_000
  assert link.update(clock[0] + 2_000_000_000) == ("phone", None)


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
    job = phone_link._exchange(("127.0.0.1", sock.getsockname()[1]), 7, frame, now + 1_000_000_000, now + 50_000_000, copies=2)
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


def test_exchange_survives_a_lapsed_deadline_without_a_hold(monkeypatch):
  link, clock, exchange = _clocked(monkeypatch)
  end = clock[0] + 1
  epoch = link.wait_ready()
  link.update(end)
  permissions = []

  def slow(address, seq, packed, send_by, expires, allowed, info=None, copies=1, **kwargs):
    clock[0] += 50_000_000
    permissions.append(allowed())
    return "head", clock[0], 50.

  exchange.side_effect = slow
  link.send(_frame(clock[0]), epoch)
  assert permissions == [True]
  assert link.health()["phone_replies"] == 1


def test_window_counts_reasons_and_resets(monkeypatch):
  link, clock, exchange = _clocked(monkeypatch)
  assert _attempt(link, clock, exchange, True) is not None
  assert _attempt(link, clock, exchange, False) is None
  link.send(_frame(clock[0] - phone_link.FRESH_NS), link._epoch)
  win = link.window()
  assert (win["phone_win_sent"], win["phone_win_replies"], win["phone_win_timeout"], win["phone_win_skipped_stale"]) == (2, 1, 1, 1)
  assert win["phone_win_rtt_ms_p50_p95_max"] == [3., 3., 3.]
  again = link.window()
  assert (again["phone_win_sent"], again["phone_win_replies"], again["phone_win_rtt_ms_p50_p95_max"]) == (0, 0, None)


def test_phone_source_ignores_detector_core_load(monkeypatch):
  monkeypatch.setattr(daemon, "_detector_cores", lambda: (1, 2))
  now = [0.0]
  s = daemon.Shedder(clock=lambda: now[0])
  busy = SimpleNamespace(thermalStatus="ok", memoryUsagePercent=50, cpuUsagePercent=[10, 99, 99, 10])
  assert s.check(busy, None, phone=True) == ""
  now[0] += daemon.CPU_HOLD_S * 2
  assert s.check(busy, None, phone=True) == ""
  assert s.check(SimpleNamespace(thermalStatus="overheated", memoryUsagePercent=50, cpuUsagePercent=[10, 99, 99, 10]), None, phone=True) == "thermal"
  assert s.check(busy, None) == ""
  now[0] += daemon.CPU_HOLD_S
  assert s.check(busy, None) == "cpu"


def test_a_lapsed_health_deadline_keeps_the_exchange_in_flight(monkeypatch):
  link, clock, exchange = _clocked(monkeypatch)
  end = clock[0] + phone_link.FRESH_NS
  epoch = link.wait_ready()
  permissions = []

  def lapse(address, seq, packed, send_by, expires, allowed, info=None, copies=1, **kwargs):
    link.update(0, hold=False)
    permissions.append(allowed())
    return "head", clock[0], 5.

  exchange.side_effect = lapse
  link.update(end)
  link.send(_frame(clock[0]), epoch)
  assert permissions == [True]
  assert link.health()["phone_replies"] == 1
  assert link.update(end)[1] is not None


def test_jpeg_planes_decode_back():
  cv2 = pytest.importorskip("cv2")
  packed = np.random.default_rng(0).integers(0, 255, (1, 6, 192, 320), dtype=np.uint8)
  blob = phone_link._encode(packed)
  sizes = struct.unpack_from("<III", blob)
  offset = 12
  shapes = [(384, 640), (192, 320), (192, 320)]
  for size, shape in zip(sizes, shapes):
    img = cv2.imdecode(np.frombuffer(blob[offset:offset + size], np.uint8), cv2.IMREAD_GRAYSCALE)
    assert img.shape == shape
    offset += size
  assert offset == len(blob)


def test_single_copy_until_recent_loss(monkeypatch):
  link, clock, exchange = _clocked(monkeypatch)
  assert link.copies == 1
  for _ in range(3):
    _attempt(link, clock, exchange, False)
  assert link.copies == phone_link.COPIES
  assert exchange.call_args.kwargs["copies"] == 1
  _attempt(link, clock, exchange, True)
  assert exchange.call_args.kwargs["copies"] == phone_link.COPIES
  for _ in range(phone_link.LOSS_WINDOW):
    _attempt(link, clock, exchange, True)
  assert link.copies == 1
  assert link.window()["phone_win_copies"] == 1


def test_phone_only_needs_no_gpu_runner():
  assert daemon.PHONE_ONLY.student and daemon.PHONE_ONLY.pieces == () and not daemon.PHONE_ONLY.busy
