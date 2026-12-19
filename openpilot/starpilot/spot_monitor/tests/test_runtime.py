"""Synthetic serialized cabin planes and fail-closed observation lifecycle."""

from pathlib import Path

import numpy as np
import pytest
from unittest.mock import Mock, patch

from openpilot.common.params import Params
from openpilot.starpilot.spot_monitor.inference import VASMInference, MODEL_SHA256
from openpilot.starpilot.spot_monitor.policy import decode_annotation
from openpilot.starpilot.spot_monitor.preferences import Preferences, encode
from openpilot.starpilot.spot_monitor.runtime import (VASMRuntime, cabin_client_factory, capture_regions, copy_cabin_crops, copy_cabin_nv12,
                                                      publish_observation, receive_cabin)


class State:
  def __init__(self, **kwargs):
    self.__dict__.update(kwargs)


class Messages:
  def __init__(self, clock):
    from opendbc.car.structs import car
    self.clock = clock
    self.seen = dict.fromkeys(("deviceState", "carState"), True)
    self.alive = self.seen.copy()
    self.valid = self.seen.copy()
    self.logMonoTime = dict.fromkeys(self.seen, clock[0])
    self.recv_time = dict.fromkeys(self.seen, clock[0] / 1e9)
    self.values = {"deviceState": State(started=True, cpuUsagePercent=[10.0] * 8),
                   "carState": State(canValid=True, gearShifter=car.CarState.GearShifter.drive)}

  def __getitem__(self, name):
    return self.values[name]

  def update(self, timeout):
    assert timeout == 0

  def refresh(self):
    for name in self.seen:
      self.logMonoTime[name] = self.clock[0]
      self.recv_time[name] = self.clock[0] / 1e9


class Client:
  width, height, stride, uv_offset = 32, 32, 40, 1320

  def __init__(self):
    self.frames = []
    self.connected = True

  def is_connected(self):
    return self.connected

  def connect(self, blocking):
    assert blocking is False
    self.connected = True

  def recv(self, timeout):
    assert timeout == 0
    if not self.frames:
      return None
    self.timestamp_eof, self.frame_id, raw = self.frames.pop(0)
    return State(data=raw)

  def add(self, eof, frame_id):
    raw = bytearray(self.uv_offset + self.stride * self.height // 2)
    for y in range(self.height):
      raw[y * self.stride:y * self.stride + self.width] = bytes([y]) * self.width
    raw[self.uv_offset:] = bytes([128]) * (len(raw) - self.uv_offset)
    self.frames.append((eof, frame_id, bytes(raw)))


class Model(VASMInference):
  def __init__(self):
    super().__init__(Path("/external/model.onnx"))
    self.loaded_sha256 = MODEL_SHA256

  def load(self):
    return True

  def infer_crops(self, crops, **kwargs):
    assert kwargs["width"] == kwargs["height"] == 32
    for side in kwargs["annotation"].configured_sides:
      assert crops[side].shape == (48, 32) and crops[side][31, 0] == 31 and crops[side][32, 0] == 128
    return dict.fromkeys(kwargs["annotation"].configured_sides, 0.96)


def warm_policy(runtime, now_ns):
  runtime._refresh_settings(now_ns)
  for i in range(10):
    for side in runtime.saved.preferences.annotation.configured_sides:
      runtime.policy.update(side, [0.04, 0.96], now=now_ns / 1e9 - .5 + i * .05, dt=.05)


def test_diagnostics_share_a_budget_and_summarize_healthy_operation():
  runtime = VASMRuntime(Mock(spec=Params), None, Client, lambda _event: None)
  with patch("openpilot.starpilot.spot_monitor.runtime.cloudlog.event") as log:
    runtime._diagnostic(1_000_000_000, "unavailable", "model_load", detail="unsupported model")
    for second in range(2, 31):
      runtime._diagnostic(second * 1_000_000_000, "unavailable", "camera_disconnected")
    assert log.call_count == 1
    assert log.call_args.kwargs["detail"] == "unsupported model"
    runtime._diagnostic(31_000_000_000, "stale", "camera_expired_after_inference", frame_age_ms=650)
    assert log.call_count == 2
    runtime._diagnostic(32_000_000_000, "valid", "inference_ok")
    assert log.call_count == 2
    runtime._diagnostic(91_000_000_000, "valid", "inference_ok")
    runtime._diagnostic(92_000_000_000, "valid", "inference_ok")
    assert log.call_count == 3


def test_stride_uv_offset_copy_and_short_buffer_refused():
  client = Client()
  client.add(2_000_000_000, 0)
  copied = copy_cabin_nv12(client)
  assert copied is not None
  image, eof, frame_id = copied
  assert image.shape == (48, 32) and eof == 2_000_000_000 and frame_id == 0
  assert image[31, 0] == 31 and image[32, 0] == 128
  client.frames.append((2_000_000_100, 1, b"short"))
  assert copy_cabin_nv12(client) is None


def test_real_vision_stream_enum_selects_only_existing_camerad_cabin():
  from openpilot.cereal.visionipc import VisionStreamType

  calls = []
  def constructor(*args):
    calls.append(args)
    return object()
  cabin_client_factory(constructor, VisionStreamType)
  assert calls == [("camerad", VisionStreamType.VISION_STREAM_CABIN, True)]


def test_vasm_uses_its_own_core_with_vision_and_restores_solo_cores(tmp_path):
  params = Params(str(tmp_path / "params"))
  clock = [1_000_000_000]
  runtime = VASMRuntime(params, Messages(clock), Client, lambda _event: None)
  with patch('openpilot.starpilot.spot_monitor.runtime.feature_requested', side_effect=[True, False, False]), \
       patch('openpilot.starpilot.spot_monitor.runtime.set_core_affinity') as affinity:
    runtime._refresh_settings(clock[0])
    assert runtime.inference_cores == (2,)
    clock[0] += 2_000_000_000
    runtime._refresh_settings(clock[0])
    assert runtime.inference_cores == (0, 1, 2)
  assert [call.args[0] for call in affinity.call_args_list] == [[2], [0, 1, 2]]



def test_vasm_reserves_own_core_for_speed_or_stop_vision_requests(tmp_path):
  params = Params(str(tmp_path / "params"))
  clock = [1_000_000_000]
  runtime = VASMRuntime(params, Messages(clock), Client, lambda _event: None)
  for vision, vision_stop in ((False, False), (True, False), (False, True), (True, True)):
    requests = {"vision": vision, "vision_stop": vision_stop}
    clock[0] += 2_000_000_000
    with patch('openpilot.starpilot.spot_monitor.runtime.feature_requested',
               side_effect=lambda _params, feature, requests=requests: requests[feature]), \
         patch('openpilot.starpilot.spot_monitor.runtime.set_core_affinity') as affinity:
      runtime._refresh_settings(clock[0])
      expected = (2,) if vision or vision_stop else (0, 1, 2)
      assert runtime.inference_cores == expected
      affinity.assert_called_once_with(list(expected))

@pytest.mark.parametrize("gear", ["drive", "low", "manumatic"])
def test_enabled_fresh_forward_gear_new_frames_and_stale_reset(tmp_path, gear):
  from opendbc.car.structs import car

  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  path = Path(params.get_param_path("VASMPreferences"))
  path.write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  messages.values["carState"].gearShifter = getattr(car.CarState.GearShifter, gear)
  client = Client()
  client.add(2_000_000_000, 0)
  events = []
  runtime = VASMRuntime(params, messages, lambda: client, events.append, model_path=Path("/external/model.onnx"),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                        model_factory=lambda _: Model())
  warm_policy(runtime, clock[0])
  event = runtime.tick()
  assert event is not None and event.status == "valid" and event.frame_id == 0
  assert event.display_right and not event.display_left
  assert event.left_frame_id == 0 and event.left_eof_boot_ns == 2_000_000_000
  assert event.observed_mono_ns == clock[0] and event.observed_boot_ns == clock[0] + 1_000_000_000
  assert event.sequence == 1
  assert len(event.settings_fingerprint) == 64 and len(event.session) == 32
  sent = []
  publish_observation(State(send=lambda service, message: sent.append((service, message))), event)
  service, envelope = sent[0]
  assert service == "spotMonitorState" and envelope.valid and envelope.logMonoTime == event.observed_mono_ns
  assert envelope.spotMonitorState.desiredCurvature == 0
  wire = envelope.spotMonitorState.observation
  assert wire.version == 1 and wire.sequence == 1 and wire.sourceFrameId == 0
  assert wire.right.status == "warning" and wire.right.sourceFrameEofBootTime == event.left_eof_boot_ns
  assert wire.left.status == "unknown" and wire.left.sourceFrameEofBootTime == 0
  clock[0] += 1_100_000_000
  messages.refresh()
  client.add(clock[0] + 1_000_000_000, 0)
  assert runtime.tick() is None  # duplicate frame cannot renew held warning
  assert events[-1].status == "stale" and not events[-1].display_right
  clock[0] += 600_000_000
  messages.refresh()
  messages.values["carState"].gearShifter = car.CarState.GearShifter.park
  assert runtime.tick() is None
  assert events[-1].status == "unavailable"
  assert not events[-1].display_right


def test_batched_sides_share_source_and_resume_resets(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[[0,0],[32,0],[32,32],[0,32]]}')
  params = Params(str(tmp_path / "params"))
  path = Path(params.get_param_path("VASMPreferences"))
  path.write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  offset = [1_000_000_000]
  messages = Messages(clock)
  client = Client()
  client.add(2_000_000_000, 0)
  events = []
  runtime = VASMRuntime(params, messages, lambda: client, events.append, model_path=Path("/external/model.onnx"),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + offset[0]),
                        model_factory=lambda _: Model())
  warm_policy(runtime, clock[0])
  first = runtime.tick()
  assert first is not None and first.display_right and first.display_left
  clock[0] += 350_000_000
  messages.refresh()
  client.add(clock[0] + offset[0], 1)
  second = runtime.tick()
  assert second is not None and second.display_right and second.display_left
  assert second.left_eof_boot_ns > first.left_eof_boot_ns
  assert second.right_eof_boot_ns == second.left_eof_boot_ns
  sent = []
  publish_observation(State(send=lambda service, message: sent.append(message)), second)
  wire = sent[0].spotMonitorState.observation
  assert wire.right.sourceFrameId == 1 and wire.left.sourceFrameId == 1
  assert wire.right.validUntilBootTime == second.left_eof_boot_ns + 3_000_000_000

  clock[0] += 1_100_000_000
  messages.refresh()
  offset[0] += 9_000_000_000  # suspend/resume clock-pair discontinuity
  client.add(clock[0] + offset[0], 2)
  assert runtime.tick() is None
  assert events[-1].status == "stale" and not events[-1].display_left and not events[-1].display_right


def test_authority_or_saved_doc_change_during_inference_denies_output(tmp_path):
  from opendbc.car.structs import car

  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  path = Path(params.get_param_path("VASMPreferences"))
  path.write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  client = Client()
  client.add(2_000_000_000, 0)
  events = []

  class ChangingModel(Model):
    def infer_crops(self, crops, **kwargs):
      clock[0] += 501_000_000
      messages.refresh()
      messages.values["carState"].gearShifter = car.CarState.GearShifter.park
      return super().infer_crops(crops, **kwargs)

  runtime = VASMRuntime(params, messages, lambda: client, events.append, model_path=Path("/external/model.onnx"),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                        model_factory=lambda _: ChangingModel())
  assert runtime.tick() is None
  assert all(event.status != "valid" for event in events)

  messages.values["carState"].gearShifter = car.CarState.GearShifter.drive
  client.add(clock[0] + 1_000_000_000, 1)

  class SavingModel(Model):
    def infer_crops(self, crops, **kwargs):
      clock[0] += 501_000_000
      messages.refresh()
      path.write_bytes(encode(Preferences(False, annotation)))
      return super().infer_crops(crops, **kwargs)

  runtime.model = SavingModel()
  assert runtime.tick() is None
  assert all(event.status != "valid" for event in events)


def test_reconnect_rejects_queued_preconnection_frame(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  path = Path(params.get_param_path("VASMPreferences"))
  path.write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  client = Client()
  client.add(2_000_000_000, 0)
  events = []
  runtime = VASMRuntime(params, messages, lambda: client, events.append, model_path=Path("/external/model.onnx"),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                        model_factory=lambda _: Model())
  assert runtime.tick() is not None
  client.connected = False
  clock[0] += 100_000_000
  messages.refresh()
  client.add(2_050_000_000, 1)  # queued from before the new connection
  assert runtime.tick() is None
  clock[0] += 100_000_000
  messages.refresh()
  assert runtime.tick() is None and events[-1].status == "stale"
  assert all(event.sequence <= 1 for event in events)


def test_model_load_failure_retries_only_after_bounded_backoff(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  path = Path(params.get_param_path("VASMPreferences"))
  path.write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  attempts = []

  class BadModel(Model):
    def load(self):
      attempts.append(clock[0])
      self.last_error = "unsupported model fixture"
      return False

  runtime = VASMRuntime(params, messages, Client, lambda event: None,
                        model_path=Path("/external/model.onnx"), mono_clock=lambda: clock[0],
                        pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000), model_factory=lambda _: BadModel())
  with patch("openpilot.starpilot.spot_monitor.runtime.cloudlog.event") as log:
    assert runtime.tick() is None
    assert log.call_args.kwargs["reason"] == "model_load"
    assert log.call_args.kwargs["detail"] == "unsupported model fixture"
  clock[0] += 4_000_000_000
  messages.refresh()
  assert runtime.tick() is None
  assert attempts == [1_000_000_000]
  clock[0] += 1_000_000_000
  messages.refresh()
  assert runtime.tick() is None
  assert attempts == [1_000_000_000, 6_000_000_000]


def test_source_timestamp_advancing_during_post_inference_update_is_checked_with_final_clock(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  path = Path(params.get_param_path("VASMPreferences"))
  path.write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]

  class UpdatingMessages(Messages):
    calls = 0

    def update(self, timeout):
      super().update(timeout)
      self.calls += 1
      if self.calls == 3:  # final update after inference receives a newer state
        clock[0] += 100_000_000
        self.refresh()

  messages = UpdatingMessages(clock)
  client = Client()
  client.add(2_000_000_000, 0)
  runtime = VASMRuntime(params, messages, lambda: client, lambda event: None,
                        model_path=Path("/external/model.onnx"), mono_clock=lambda: clock[0],
                        pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000), model_factory=lambda _: Model())
  event = runtime.tick()
  assert event is not None and event.status == "valid"
  assert event.observed_mono_ns == 1_100_000_000 and event.observed_boot_ns == 2_100_000_000


def test_late_inference_preserves_session_evidence_and_cooldown(tmp_path):
  from openpilot.starpilot.spot_monitor.observation import ObservationReader

  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[[0,0],[32,0],[32,32],[0,32]]}')
  params = Params(str(tmp_path / "params"))
  Path(params.get_param_path("VASMPreferences")).write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  client = Client()
  events, sides = [], []
  delays = iter((0, 501_000_000, 501_000_000, 0))

  class TimedModel(Model):
    def infer_crops(self, crops, **kwargs):
      sides.append(kwargs['annotation'].configured_sides)
      clock[0] += next(delays)
      messages.refresh()
      return super().infer_crops(crops, **kwargs)

  factory = Mock(return_value=client)
  runtime = VASMRuntime(params, messages, factory, events.append, model_path=Path("/external/model.onnx"),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                        model_factory=lambda _: TimedModel())
  client.add(clock[0] + 1_000_000_000, 0)
  warm_policy(runtime, clock[0])
  first = runtime.tick()
  assert first is not None and first.display_right
  reader = ObservationReader()
  sent = []
  publish_observation(State(send=lambda _service, message: sent.append(message)), first)
  assert reader.read(sent[0], now_mono_ns=clock[0], now_boot_ns=clock[0] + 1_000_000_000,
                     settings_fingerprint=first.settings_fingerprint).display_right.warning
  policy_state = {key: value.copy() if isinstance(value, dict) else value
                  for key, value in runtime.policy.__dict__.items()}

  for frame_id in (1, 2):
    clock[0] += 4_100_000_000
    messages.refresh()
    client.add(clock[0] + 1_000_000_000, frame_id)
    assert runtime.tick() is None
    stale = events[-1]
    assert stale.status == 'stale' and not stale.display_left and not stale.display_right
    assert stale.session == first.session and stale.sequence == first.sequence + frame_id
    assert runtime.client is client and runtime.policy.__dict__ == policy_state
    assert runtime.last_side_mono_ns == {'left': first.left_source_mono_ns, 'right': first.right_source_mono_ns}
    assert runtime.last_processed_ns == clock[0]
    sent = []
    publish_observation(State(send=lambda _service, message, sent=sent: sent.append(message)), stale)
    wire = sent[0].spotMonitorState.observation
    assert not sent[0].valid and wire.validUntilBootTime == 0
    assert not wire.left.warning and not wire.right.warning
    assert wire.right.validUntilBootTime == first.left_eof_boot_ns + 3_000_000_000
    current = reader.read(sent[0], now_mono_ns=clock[0], now_boot_ns=clock[0] + 1_000_000_000,
                          settings_fingerprint=first.settings_fingerprint)
    assert not current.display_left.warning and not current.display_right.warning
    clock[0] += 100_000_000
    messages.refresh()
    assert runtime.tick() is None
    assert len(sides) == frame_id + 1  # rejected results still enforce cooldown

  clock[0] += 4_000_000_000
  messages.refresh()
  client.add(clock[0] + 1_000_000_000, 3)
  recovered = runtime.tick()
  assert recovered is not None and recovered.status == 'valid'
  assert recovered.session == first.session and recovered.sequence == first.sequence + 3
  assert recovered.right_frame_id == 3 and recovered.left_frame_id == 3
  assert not recovered.display_right  # the old side's evidence expired without renewal
  assert sides == [('left', 'right')] * 4
  factory.assert_called_once()


def test_clock_change_during_late_inference_still_resets(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  Path(params.get_param_path("VASMPreferences")).write_bytes(encode(Preferences(True, annotation)))
  clock, offset = [1_000_000_000], [1_000_000_000]
  messages = Messages(clock)
  client = Client()
  client.add(clock[0] + offset[0], 0)
  events = []

  class ClockChangingModel(Model):
    def infer_crops(self, crops, **kwargs):
      clock[0] += 501_000_000
      offset[0] += 10_000_000
      messages.refresh()
      return super().infer_crops(crops, **kwargs)

  runtime = VASMRuntime(params, messages, lambda: client, events.append, model_path=Path("/external/model.onnx"),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + offset[0]),
                        model_factory=lambda _: ClockChangingModel())
  session = runtime.session
  assert runtime.tick() is None
  assert runtime.session != session and runtime.client is None
  assert runtime.last_processed_ns == 0 and runtime.policy.last_update == {'left': None, 'right': None}
  assert events[-1].status == 'stale'


def test_duration_backoff_preserves_healthy_waits_and_caps_at_four_times():
  from openpilot.starpilot.spot_monitor.runtime import _post_completion_interval_ns

  for duration_ns, factor in ((0, 1), (380_000_000, 1), (400_000_000, 1),
                              (450_000_000, 2.5), (500_000_000, 4), (2_000_000_000, 4)):
    for base_ns in (1_000_000_000, 300_000_000):
      assert _post_completion_interval_ns(base_ns, duration_ns) == int(base_ns * factor)


def test_duration_backoff_waits_after_completion_and_recovers_without_cpu_telemetry(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  Path(params.get_param_path("VASMPreferences")).write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  del messages.values['deviceState'].cpuUsagePercent
  client = Client()
  events, calls = [], []
  delays = iter((380_000_000, 480_000_000, 380_000_000, 380_000_000))

  class TimedModel(Model):
    def infer_crops(self, crops, **kwargs):
      calls.append(clock[0])
      clock[0] += next(delays)
      messages.refresh()
      return dict.fromkeys(kwargs['annotation'].configured_sides, 0.1)

  runtime = VASMRuntime(params, messages, lambda: client, events.append, model_path=Path('/external/model.onnx'),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                        model_factory=lambda _: TimedModel())
  client.add(clock[0] + 1_000_000_000, 0)
  assert runtime.tick() is not None
  assert runtime.last_processed_ns == 1_380_000_000
  from openpilot.starpilot.spot_monitor.runtime import BASE_INTERVAL_NS, _post_completion_interval_ns
  backoff_ns = _post_completion_interval_ns(BASE_INTERVAL_NS, 480_000_000)
  assert backoff_ns > BASE_INTERVAL_NS
  for wait_ns, expected_calls in ((BASE_INTERVAL_NS - 1_000_000, 1), (BASE_INTERVAL_NS, 2),
                                   (backoff_ns - 1_000_000, 2), (backoff_ns, 3),
                                   (BASE_INTERVAL_NS - 1_000_000, 3), (BASE_INTERVAL_NS, 4)):
    clock[0] = runtime.last_processed_ns + wait_ns
    messages.refresh()
    if expected_calls > len(calls):
      client.add(clock[0] + 1_000_000_000, expected_calls)
    runtime.tick()
    assert len(calls) == expected_calls
  assert all(event.status == 'valid' for event in events)
  assert len({event.session for event in events}) == 1


def test_crop_copies_pack_each_side_as_inference_reads_it_and_reuse_their_buffers():
  from openpilot.starpilot.spot_monitor.inference import nv12_crop

  client = Client()
  client.add(2_000_000_000, 0)
  client.add(2_000_000_100, 1)
  full = copy_cabin_nv12(client)
  assert full is not None
  frame = receive_cabin(client)
  assert frame is not None and frame.frame_id == 1
  polygons = b'"poly_left":[[3,5],[12,5],[12,11],[3,11]],"poly_right":[[17,1],[30,1],[30,31],[17,31]]'
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,' + polygons + b'}')
  regions = capture_regions(annotation, 32, 32)
  assert capture_regions(annotation, 32, 32) is regions
  buffers = {}
  crops = copy_cabin_crops(frame, regions, buffers)
  assert set(crops) == {"left", "right"}
  for side, x, y, w, h in regions:
    assert np.array_equal(crops[side], nv12_crop(full[0], width=32, height=32, x=x, y=y, w=w, h=h))
  again = copy_cabin_crops(frame, regions, buffers)
  assert all(again[side] is crops[side] for side in crops)


def test_quick_inference_runs_on_every_tick_start_to_start(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  Path(params.get_param_path("VASMPreferences")).write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  client = Client()
  calls = []

  class TimedModel(Model):
    def infer_crops(self, crops, **kwargs):
      calls.append(clock[0])
      clock[0] += 30_000_000
      messages.refresh()
      return dict.fromkeys(kwargs['annotation'].configured_sides, 0.1)

  runtime = VASMRuntime(params, messages, lambda: client, lambda _event: None, model_path=Path('/external/model.onnx'),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                        model_factory=lambda _: TimedModel())
  from openpilot.starpilot.spot_monitor.runtime import BASE_INTERVAL_NS
  for frame_id in range(4):
    client.add(clock[0] + 1_000_000_000, frame_id)
    runtime.tick()
    assert not runtime.waiting_for_frame
    clock[0] = calls[-1] + 50_000_000  # the loop's in-between 50 ms tick is not due yet
    messages.refresh()
    runtime.tick()
    assert calls[-1] + 50_000_000 == clock[0] and not runtime.waiting_for_frame
    clock[0] = calls[-1] + BASE_INTERVAL_NS  # due: start to start, 70 ms after a 30 ms inference ended
    messages.refresh()
  assert BASE_INTERVAL_NS == 100_000_000
  assert len(calls) == 4 and np.diff(calls).tolist() == [BASE_INTERVAL_NS] * 3
  # Due with no new frame yet: the loop looks again soon instead of a whole tick later.
  runtime.tick()
  assert len(calls) == 4 and runtime.waiting_for_frame


def test_waiting_for_a_frame_clears_on_the_next_tick_and_only_a_silent_camera_is_reported(tmp_path):
  annotation = decode_annotation(b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
  params = Params(str(tmp_path / "params"))
  Path(params.get_param_path("VASMPreferences")).write_bytes(encode(Preferences(True, annotation)))
  clock = [1_000_000_000]
  messages = Messages(clock)
  client = Client()
  runtime = VASMRuntime(params, messages, lambda: client, lambda _event: None, model_path=Path('/external/model.onnx'),
                        mono_clock=lambda: clock[0], pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                        model_factory=lambda _: Model())
  with patch.object(runtime, "_diagnostic") as diagnostic:
    runtime.tick()  # loads the model; no frame yet
    assert runtime.waiting_for_frame
    clock[0] += 5_000_000
    messages.refresh()
    runtime.tick()
    assert runtime.waiting_for_frame
    assert not [c for c in diagnostic.call_args_list if c.args[2] == "camera_frame_missing_or_invalid"]
    clock[0] += 600_000_000
    messages.refresh()
    runtime.tick()  # silent past the TTL
    assert [c for c in diagnostic.call_args_list if c.args[2] == "camera_frame_missing_or_invalid"]
  Path(params.get_param_path("VASMPreferences")).write_bytes(encode(Preferences(False, annotation)))
  clock[0] += 3_000_000_000
  messages.refresh()
  runtime.tick()  # disabled: an early return still clears the wait, so the loop goes back to its 50 ms tick
  assert not runtime.waiting_for_frame
