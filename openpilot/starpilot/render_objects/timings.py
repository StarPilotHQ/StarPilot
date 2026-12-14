"""Bounded display-only counters. No camera data, object coordinates or routes."""
from __future__ import annotations

from collections import deque
import math

CAP = 256


def distribution(values):
  seq = sorted(values)
  if not seq:
    return None
  return [round(seq[i], 1) for i in (len(seq) // 2, int(.95 * len(seq)), -1)]


class Pipeline:
  """Stage times in ms. Sensor to input, preprocessing, waiting, GPU, result and decoding."""

  def __init__(self):
    self.samples = deque(maxlen=CAP)
    self.late_slots = self.accepted_slots = self.short_slots = 0
    self.stale_input = self.stale_pending = self.stale_result = 0
    self.slowest_slot = 0.
    self.slot_ends = deque(maxlen=CAP)
    self.starts = deque(maxlen=CAP)
    self.pickups = deque(maxlen=CAP)
    self.launches = deque(maxlen=CAP)
    self.empty_starts = 0
    self.gap_count = self.gap_negative = self.gap_under5 = 0
    self.tightest = None
    self.ends_over_25ms = self.deferred = self.submit_expired = 0

  def monitor_gap(self, seconds, first, end):
    # Estimated time until the next monitoring cycle, not measured GPU idle time.
    # Keep the worst across the entire reporting interval, including late wakeups.
    self.gap_count += 1
    self.gap_negative += seconds < 0.
    self.gap_under5 += seconds < .005
    if self.tightest is None or seconds < self.tightest[0]:
      self.tightest = seconds, first, end

  def gap_summary(self):
    if self.tightest is None:
      return {}
    seconds, first, end = self.tightest
    return dict(dm_gap_est=dict(slots=self.gap_count, negative=self.gap_negative, under5=self.gap_under5,
                                min_ms=round(seconds * 1000., 2), first_piece=first, pieces=end - first))

  def pickup(self, lag, at, got, probe):
    # Signed age at the original poll, before any wait. Keep only durations.
    age = (at - got[3]) / 1e6 if got is not None and got[3] > 0 else None
    self.pickups.append((lag / 1e6, age, probe[0], probe[1] if age is not None else 0.))

  def launch(self, probe, same_slot):
    # Joined at the first upload attempt, even if the report window rolled over.
    self.launches.append((probe[0] is not None, same_slot))

  def camera_summary(self):
    if not self.pickups and not self.launches:
      return {}
    waits = [w for _, _, w, _ in self.pickups if w is not None]
    gains = [g for _, _, _, g in self.pickups if g > 0]
    ages = [a for _, a, _, _ in self.pickups if a is not None]
    return dict(camera_poll=dict(sampled=len(self.pickups), missing=len(self.pickups)-len(ages),
                waited=len(waits), refreshed=len(gains), launches=len(self.launches),
                waited_launches=sum(w for w, _ in self.launches),
                waited_missed=self.launches.count((True, False)), direct_missed=self.launches.count((False, False))),
                camera_ms_p50_p95_max=dict(after_dm=distribution(x[0] for x in self.pickups),
                age_at_poll=distribution(ages), wait=distribution(waits), gain=distribution(gains)))

  def start_slot(self, exposure, prepared, dm_at, uploaded, deadline, pieces):
    # Only the upload slot. Preserve signed offsets for early preparation and missed deadlines.
    self.starts.append((uploaded - exposure, prepared - dm_at, uploaded - dm_at, deadline - uploaded))
    self.empty_starts += pieces == 0

  def slot(self, elapsed, pieces, since_dm=None):
    # Includes wakeup, CPU preparation after monitoring, upload and all GPU pieces.
    if since_dm is not None:
      self.slot_ends.append(since_dm * 1000.)
      self.ends_over_25ms += since_dm > .025
    self.accepted_slots += 1
    self.short_slots += pieces == 0
    self.slowest_slot = max(self.slowest_slot, elapsed)

  def result(self, exposure, received, prepared, upload, gpu, result, ready, decoded, published):
    wait = max(0., result - prepared - upload - gpu)
    self.samples.append((max(0., received - exposure), prepared - received, wait, upload, gpu,
                         ready - result, decoded - ready, decoded - exposure))
    self.stale_result += not published

  def summary(self):
    names = ('capture', 'preprocess', 'wait', 'upload', 'steps', 'readback', 'decode', 'ready')
    times = {name: distribution(1000. * x for x in col) for name, col in zip(names, zip(*self.samples))}
    offsets = ('age_at_upload_end', 'prepared_minus_dm', 'uploaded_minus_dm', 'remaining')
    starts = {name: distribution(1000. * x for x in col) for name, col in zip(offsets, zip(*self.starts))}
    return dict(**self.camera_summary(), **self.gap_summary(), detector_start_ms_p50_p95_max=starts, detector_empty_starts=self.empty_starts,
                detector_starts_sampled=len(self.starts), detector_device='QCOM', detector_runs_sampled=len(self.samples), detector_ms_p50_p95_max=times,
                dm_slots_late=self.late_slots, dm_slots_admitted=self.accepted_slots, dm_slots_empty=self.short_slots,
                dm_to_step_end_ms=distribution(self.slot_ends), dm_ends_over_25ms=self.ends_over_25ms, dm_deferred=self.deferred, dm_submit_expired=self.submit_expired,
                detector_slot_peak_ms=round(1000. * self.slowest_slot, 1), stale_input=self.stale_input, stale_pending=self.stale_pending, stale_result=self.stale_result)


class Receiver:
  """Sample each new packet once, independently from the UI frame rate."""

  def __init__(self):
    self.previous = self.last_draw_key = None
    self.reset()

  def reset(self):
    self.ages = deque(maxlen=CAP)
    self.draw_ages = deque(maxlen=CAP)
    self.first_draw_ages = deque(maxlen=CAP)
    self.fresh_updates = 0
    self.shed = self.profiles = self.old_profiles = 0
    self.drawn = self.crossing = 0
    self.model_big = self.model_small = 0
    self.view_frames = self.fresh_frames = self.delivered = self.empty = 0
    self.gap_start = None
    self.longest_gap = 0.

  def frame(self, packet, now, model_big, cars, crossing, limit, *, drawn_at=None):
    # Count freshness on every rendered frame, including repeats. Missing and
    # shed frames stay in the denominator. The gap is clipped to this window.
    if drawn_at is not None:
      self.view_frames += 1
      if self.gap_start is None:
        self.gap_start = drawn_at
      self.longest_gap = max(self.longest_gap, drawn_at - self.gap_start)
      if packet is not None and not packet.shed and packet.stamp_ns > 0:
        delay_ns = round(drawn_at * 1e9) - packet.stamp_ns
        if delay_ns >= 0 and 0. <= packet.age_s and math.isfinite(packet.age_s):
          age_ns = packet.age_s * 1e9 + delay_ns
          self.fresh_frames += age_ns <= 250000000
          self.draw_ages.append(age_ns / 1e6)
          # A UI refresh can reuse a packet across reporting windows.
          key = packet.stamp_ns, packet.frame_id
          if key != self.last_draw_key:
            self.last_draw_key = key
            self.first_draw_ages.append(age_ns / 1e6)
            self.fresh_updates += age_ns <= 250000000
    self.drawn += bool(cars)
    self.crossing += bool(crossing)
    self.model_big += model_big is True
    self.model_small += model_big is False
    if packet is None:
      return
    if packet.shed:
      self.shed += 1
      return
    key = packet.stamp_ns, packet.frame_id
    if self.previous == key:
      return
    self.previous = key
    self.delivered += 1
    self.empty += not (packet.objects or packet.profiles)
    if drawn_at is not None:
      self.gap_start = drawn_at
    delay = max(0., now - packet.stamp_ns * 1e-9) if packet.stamp_ns else 0.
    age = packet.age_s + delay
    self.ages.append((packet.age_s, delay, age))
    self.profiles += len(packet.profiles)
    if age > limit:
      self.old_profiles += len(packet.profiles)

  def summary(self):
    names = ('inference', 'delivery', 'display')
    times = {name: distribution(1000. * x for x in col) for name, col in zip(names, zip(*self.ages))}
    return dict(object_packets=self.delivered, empty_packets=self.empty,
                object_fresh_250_pct=round(100. * self.fresh_frames / self.view_frames, 1) if self.view_frames else None,
                object_draw_samples=len(self.draw_ages), object_draw_ms_p50_p95_max=distribution(self.draw_ages),
                object_first_draw_ms_p50_p95_max=distribution(self.first_draw_ages),
                object_first_draw_samples=len(self.first_draw_ages), object_fresh_updates_250=self.fresh_updates,
                object_window_gap_ms=round(1000. * self.longest_gap, 1),
                new_packets_sampled=len(self.ages), object_ms_p50_p95_max=times, shed_frames=self.shed,
                profile_boxes=self.profiles, profile_boxes_late=self.old_profiles, car_frames=self.drawn,
                crossing_track_frames=self.crossing, big_model_frames=self.model_big, small_model_frames=self.model_small)


class MonitorPairs:
  """Diagnostic only. Compare driving message timing against the preceding ten monitoring frames."""

  def __init__(self):
    self.phase = deque(maxlen=10)
    self.recent = deque(maxlen=100)
    self.frame = self.stamp = -1

  def observe(self, frame, stamp, seconds, driving_stamp):
    if frame != self.frame + 1 or stamp <= self.stamp or stamp - self.stamp > 100_000_000:
      self.phase.clear()
    self.frame, self.stamp = frame, stamp
    item = None
    if stamp <= 0 or frame < 0 or not 0 < seconds < .05:
      self.phase.clear()
    else:
      # Exclude the current duration from the start estimate. Neither split is a launch threshold.
      if len(self.phase) == 10 and 0 < driving_stamp < stamp:
        delta = driving_stamp - (min(self.phase) + frame * 50_000_000)
        if -10_000_000 <= delta <= 15_000_000:
          item = (delta < 6_800_000, seconds > .022)
      self.phase.append(stamp - round(seconds * 1e9) - frame * 50_000_000)
    self.recent.append(item)

  def summary(self):
    valid = [x for x in self.recent if x is not None]
    return dict(dm_pair_missing=len(self.recent) - len(valid),
                dm_phase_under_6p8=sum(early for early, _ in valid),
                dm_phase_under_6p8_slow22=valid.count((True, True)),
                dm_phase_other=sum(not early for early, _ in valid),
                dm_phase_other_slow22=valid.count((False, True)))
