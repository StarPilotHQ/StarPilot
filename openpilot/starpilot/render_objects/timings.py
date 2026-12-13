"""Bounded display-only counters. No camera data, object coordinates or routes."""
from __future__ import annotations

from collections import deque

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
    self.stale_input = self.stale_result = 0
    self.slowest_slot = 0.

  def slot(self, elapsed, pieces):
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
    return dict(detector_device='QCOM', detector_runs_sampled=len(self.samples), detector_ms_p50_p95_max=times,
                dm_slots_late=self.late_slots, dm_slots_admitted=self.accepted_slots, dm_slots_empty=self.short_slots,
                detector_slot_peak_ms=round(1000. * self.slowest_slot, 1), stale_input=self.stale_input, stale_result=self.stale_result)


class Receiver:
  """Sample each new packet once, independently from the UI frame rate."""

  def __init__(self):
    self.previous = None
    self.reset()

  def reset(self):
    self.ages = deque(maxlen=CAP)
    self.shed = self.profiles = self.old_profiles = 0
    self.drawn = self.crossing = 0
    self.model_big = self.model_small = 0

  def frame(self, packet, now, model_big, cars, crossing, limit):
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
    delay = max(0., now - packet.stamp_ns * 1e-9) if packet.stamp_ns else 0.
    age = packet.age_s + delay
    self.ages.append((packet.age_s, delay, age))
    self.profiles += len(packet.profiles)
    if age > limit:
      self.old_profiles += len(packet.profiles)

  def summary(self):
    names = ('inference', 'delivery', 'display')
    times = {name: distribution(1000. * x for x in col) for name, col in zip(names, zip(*self.ages))}
    return dict(new_packets_sampled=len(self.ages), object_ms_p50_p95_max=times, shed_frames=self.shed,
                profile_boxes=self.profiles, profile_boxes_late=self.old_profiles, car_frames=self.drawn,
                crossing_track_frames=self.crossing, big_model_frames=self.model_big, small_model_frames=self.model_small)
