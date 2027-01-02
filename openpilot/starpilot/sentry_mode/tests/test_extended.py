from dataclasses import replace
import io
import struct
from unittest.mock import Mock, patch

import numpy as np
import pytest

from openpilot.common.test import require_value
from openpilot.starpilot.galaxy.sentry_events import SentryEvents
from openpilot.starpilot.sentry_mode import storage
from openpilot.starpilot.sentry_mode.evidence import G, SECOND, Jolt, Obstruction
from openpilot.starpilot.sentry_mode.live import Live
from openpilot.starpilot.sentry_mode.mp4 import CHUNK_FRAMES, write_mp4
from openpilot.starpilot.sentry_mode.notifications import message_text
from openpilot.starpilot.sentry_mode.preferences import Preferences, decode, encode
from openpilot.starpilot.sentry_mode.tracking import Tracker


def test_fast_jolt_requires_repeated_readings_without_a_gap():
  def replay(values, threshold=20):
    detector = Jolt()
    return [peak for i, value in enumerate([0] * 20 + values)
            if value is not None and (peak := detector.observe((i+1) * 10_000_000, (0, 0, G * (1 + value)), threshold))]
  assert replay([0.8, 0, 0, 0]) == []
  assert replay([0.5, 0.5, None, None, None, 0.6]) == []
  assert replay([0.25] * 4, 40) == []
  assert replay([0.25, 0.3, 0.25, 0, 0.6, 0.6, 0.6]) == [(220_000_000, 300)]


def test_vehicle_requires_closing_motion_and_never_implies_contact():
  tracker = Tracker(50, vehicle=True)
  for i in range(30):
    assert not tracker.update(i * SECOND // 5, [(0.02 * i, 0.35, 0.4, 0.4)])
  tracker = Tracker(50, vehicle=True)
  alerts = []
  for i in range(16):
    alerts.extend(tracker.update(i * SECOND // 5, [(0.28, 0.32, 0.4, 0.23 + 0.015 * i)]))
  assert alerts == ["vehicle"]
  for trigger in ("vehicle", "impact", "obstruction"):
    text = message_text({"kind": "warning", "trigger": trigger}).lower()
    assert all(word not in text for word in ("crash", "impact", "collision", "hit", "tamper", "theft"))


def test_no_obstruction_on_dark_startup_or_short_occlusion():
  monitor = Obstruction()
  dark = np.zeros((10, 10))
  clear = np.arange(100).reshape(10, 10)
  for i in range(20):
    assert not monitor.observe(i * SECOND, dark)
  assert not monitor.observe(20 * SECOND, clear)
  assert not monitor.observe(21 * SECOND, dark)
  assert not monitor.observe(22 * SECOND, clear)
  assert [i for i in range(23, 50) if monitor.observe(i * SECOND, dark)] == [31]


def test_custom_limits_and_opt_in():
  opts = Preferences(True, live=True, cabin=True, vehicle=True, obstruction=True, growth=50, duration=8, threshold=25)
  assert decode(encode(opts)) == opts
  assert decode(encode(Preferences(True))) == Preferences(True)
  for key, bad in (("threshold", True), ("duration", 0), ("growth", 105), ("cabin", 1)):
    with pytest.raises(ValueError):
      encode(replace(Preferences(), **{key: bad}))
  tracker = Tracker(duration=8)
  assert [i for i in range(10) if tracker.update(i * SECOND, [(0.3, 0.2, 0.3, 0.6)])] == [8]


def test_protected_survives_rotation_and_bulk_delete(tmp_path, monkeypatch):
  monkeypatch.setattr(storage, "MAX_EVENTS", 2)
  store = storage.EventStore(tmp_path / "events")

  def record(i):
    return store.record("warning", i, cameras=1, permitted=lambda: True).event_id

  first, second = record(1), record(2)
  store.protect(first, True, permitted=lambda: True)
  third = record(3)
  assert {x["eventId"] for x in store.snapshot()["events"]} == {first, third}
  assert not (store.root / second).exists()
  store.protect(third, True, permitted=lambda: True)
  with pytest.raises(storage.StorageUnavailable):
    record(4)
  store.delete()
  assert len(store.snapshot()["events"]) == 2
  with pytest.raises(PermissionError):
    store.protect(third, False, permitted=lambda: False)
  store.protect(third, False, permitted=lambda: True)
  store.delete()
  assert store.snapshot()["events"][0]["eventId"] == first


def test_an_interrupted_clip_save_can_still_be_reclaimed(tmp_path, monkeypatch):
  monkeypatch.setattr(storage, "MAX_EVENTS", 1)
  store = storage.EventStore(tmp_path / "events")
  first = store.record("warning", 1, cameras=1, permitted=lambda: True).event_id
  leftover = store.root / first / ".wide.tmp"
  leftover.write_bytes(b"partial")
  leftover.chmod(0o600)
  second = store.record("warning", 2, cameras=1, permitted=lambda: True).event_id
  assert [event["eventId"] for event in store.snapshot()["events"]] == [second]
  assert not (store.root / first).exists()


def test_cleanup_skips_an_event_whose_folder_is_a_link(tmp_path, monkeypatch):
  monkeypatch.setattr(storage, "MAX_EVENTS", 3)  # the link counts too
  store = storage.EventStore(tmp_path / "events")
  linked = store.record("warning", 1, permitted=lambda: True).event_id
  (store.root / linked).symlink_to(tmp_path)
  second = store.record("warning", 2, cameras=1, permitted=lambda: True).event_id
  third = store.record("warning", 3, cameras=1, permitted=lambda: True).event_id
  assert {event["eventId"] for event in store.snapshot()["events"]} == {linked, third}
  assert not (store.root / second).exists()


def test_watchdog_and_status():
  live = Live(Mock())
  live.progress = {"wide": SECOND, "vision": SECOND}
  live.workers = [Mock()]
  live.started = SECOND
  live.renew = live.until = 20 * SECOND
  with patch("openpilot.starpilot.sentry_mode.live.boot_ns", return_value=SECOND), \
       patch("openpilot.starpilot.sentry_mode.live.sentry_lease") as lease:
    assert "DSP detection active" in live.health()
    with patch("openpilot.starpilot.sentry_mode.live.boot_ns", return_value=15 * SECOND):
      live.update(True)
      lease.assert_called_once_with(False)
      assert "Restarting" in live.health()


def test_clip_lease_invalidated_by_deletion(tmp_path):
  store = storage.EventStore(tmp_path / "events")
  event = store.record("warning", 1, cameras=2, permitted=lambda: True)
  nal = b"\x00\x00\x00\x01"
  sample = nal + b"\x67\x42\x00\x1f" + nal + b"\x68\x12" + nal + b"\x65\x01"
  for camera in ("wide", "cabin"):
    store.save_clip(event.event_id, [sample], camera, (640, 360))
  assert store.media(event.event_id) == {"wide": "mp4", "cabin": "mp4"}
  lease = store.video(event.event_id, "cabin")
  try:
    assert lease.current()
    store.delete(event.event_id)
    assert not lease.current()
  finally:
    lease.close()


def test_one_frame_and_lateral_pass_do_not_confirm_approach():
  tracker = Tracker(50, vehicle=True)
  assert not tracker.update(SECOND, [(0.1, 0.4, 0.35, 0.27)])
  assert not tracker.confirmed
  for i in range(1, 13):
    assert not tracker.update(SECOND + i * SECOND // 5, [(0.1+i*0.035, 0.4, 0.35, 0.27+i*0.02)])
  assert tracker.confirmed
  tracker.update(4 * SECOND, [])
  assert not tracker.confirmed


def test_external_low_space_does_not_wipe_inventory(tmp_path, monkeypatch):
  store = storage.EventStore(tmp_path / "events")
  old = store.record("warning", 1, images={"wide": b"\xff\xd8one\xff\xd9"}, permitted=lambda: True)
  monkeypatch.setattr(store, "_space", lambda _: 1 << 20)
  new = store.record("warning", 2, cameras=1, permitted=lambda: True)
  assert {x["eventId"] for x in store.snapshot()["events"]} == {old.event_id, new.event_id}


def test_dsp_retry_keeps_fresh_wide_recording():
  live = Live(Mock())
  live.started = SECOND
  live.workers = [Mock()]
  live.vision_retry = True
  live.progress = {"wide": 15 * SECOND, "vision": None}
  live.renew = live.until = 16 * SECOND
  with patch("openpilot.starpilot.sentry_mode.live.boot_ns", return_value=15 * SECOND):
    live.update(True)
    assert "Wide buffer active" in live.health()
    assert "DSP retrying" in live.health()
    assert live.until == 16 * SECOND


def test_motion_notification_keeps_sighting_separate():
  text = message_text({"kind": "warning", "trigger": "impact", "personAgeMs": 3200})
  assert text == "Strong movement recorded. Cause unknown. A person was in frame 3.2 seconds earlier."


def test_legacy_shared_growth_and_independent_thresholds():
  legacy = encode(Preferences(growth=75, vehicle_growth=75)).replace(b',"vehicle_growth":75', b'')
  assert b'vehicle_growth' not in legacy
  assert require_value(decode(legacy)).vehicle_growth == 75
  independent = Preferences(growth=75, vehicle_growth=50)
  assert decode(encode(independent)) == independent
  for field, value in (("person_score", 24), ("vehicle_score", 69), ("vehicle_growth", 49), ("obstruction_delay", 61)):
    with pytest.raises(ValueError):
      encode(replace(Preferences(), **{field: value}))


def test_adjustable_visibility_delay():
  monitor = Obstruction()
  assert not monitor.observe(SECOND, np.arange(100), delay=12)
  assert [i for i in range(2, 20) if monitor.observe(i * SECOND, np.zeros(100), delay=12)] == [14]


@pytest.mark.parametrize("count", (1, 10, 11, 20, 25))
def test_mp4_chunks_are_short_and_point_at_their_frames(count):
  nal = b"\x00\x00\x00\x01"
  keyframe = nal + b"\x67\x42\x00\x1f" + nal + b"\x68\x12" + nal + b"\x65"
  output = io.BytesIO()
  write_mp4(output, [keyframe + bytes([i + 1]) * (i + 1) for i in range(count)], 640, 360)
  data = output.getvalue()

  def table(kind):
    start = data.index(kind) + 4
    size = struct.unpack(">I", data[start - 8:start - 4])[0]
    return struct.unpack(f">{(size - 8) // 4}I", data[start:start + size - 8])

  offsets, sizes, runs = table(b"stco")[2:], table(b"stsz")[3:], table(b"stsc")[2:]
  per_chunk = []
  for first, frames, _ in zip(runs[::3], runs[1::3], runs[2::3], strict=True):
    per_chunk[first - 1:] = [frames] * (len(offsets) - first + 1)
  assert sum(per_chunk) == len(sizes) == count and max(per_chunk) <= CHUNK_FRAMES
  frame = 0
  for offset, frames in zip(offsets, per_chunk, strict=True):
    for size in sizes[frame:frame + frames]:
      frame += 1
      assert data[offset:offset + size] == struct.pack(">I", 1 + frame) + b"\x65" + bytes([frame]) * frame
      offset += size


def test_recording_lasts_until_each_camera_is_saved(tmp_path):
  store = storage.EventStore(tmp_path / "events")
  event = store.record("warning", 1, cameras=2, permitted=lambda: True).event_id
  live = Live(store)
  galaxy = SentryEvents(store, recording=live.recording)
  for buffer in (live.buffer, live.cabin):
    buffer.append(1, True, b"key")
    buffer.pending[event] = 1
  assert galaxy.snapshot()["events"][0]["recording"] == ["wide", "cabin"]
  save_clip = store.save_clip

  def saving(event_id, *args):
    assert live.recording() == {event: ["wide", "cabin"]}
    save_clip(event_id, *args)

  with patch.object(store, "save_clip", saving):
    live.save(31 * SECOND)
  assert live.failed_cameras == set()
  assert galaxy.snapshot()["events"][0]["recording"] == ["cabin"]
  with patch.object(store, "save_clip", side_effect=OSError):
    live.save(31 * SECOND, camera="cabin")
  assert live.recording() == {} and "recording" not in galaxy.snapshot()["events"][0]
  with patch("openpilot.starpilot.galaxy.sentry_events.time.time_ns", return_value=2**62):
    assert "recording" not in SentryEvents(store, recording=lambda: {event: ["cabin"]}).snapshot()["events"][0]
