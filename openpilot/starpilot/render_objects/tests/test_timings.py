import json
from types import SimpleNamespace

from openpilot.starpilot.render_objects import daemon, channel
from openpilot.starpilot.render_objects.crossing import PROFILE_MAX_AGE_S
from openpilot.starpilot.render_objects.timings import CAP, Receiver
from openpilot.starpilot.ui import view3d_log


def test_detector_wait_and_stale_inputs_do_not_get_counted_as_gpu():
  stats = daemon.RunStats(0., interval=1.)
  pipeline = stats.pipeline
  pipeline.late_slots = 3
  pipeline.stale_input = 1
  pipeline.slot(.008, 2)
  pipeline.slot(.001, 0)
  pipeline.result(1., 1.05, 1.08, .01, .16, 1.75, 1.76, 1.78, True)
  report = stats.report(1.)
  assert report["detector_ms_p50_p95_max"] == {
    k: [v]*3 for k, v in (("capture", 50.), ("preprocess", 30.), ("wait", 500.), ("upload", 10.),
                            ("steps", 160.), ("readback", 10.), ("decode", 20.), ("ready", 780.))}
  assert report["dm_slots_late"] == 3 and report["dm_slots_admitted"] == 2 and report["dm_slots_empty"] == 1
  assert report["stale_input"] == 1 and report["stale_result"] == 0
  assert stats.pipeline is not pipeline and "dm_slots_late" not in stats.report(2.)


def test_one_sample_per_packet_even_across_reports():
  r = Receiver()
  frame = channel.Frame(1000000000, 9, False, (), .45, (object(), object()))
  for i in range(3):
    r.frame(frame, 1.11 + .05 * i, True, [1], True, PROFILE_MAX_AGE_S)
  report = r.summary()
  assert report["new_packets_sampled"] == 1 and report["profile_boxes_late"] == 2
  assert report["object_ms_p50_p95_max"] == {"inference": [450.]*3, "delivery": [110.]*3, "display": [560.]*3}
  assert report["car_frames"] == report["crossing_track_frames"] == report["big_model_frames"] == 3
  r.reset()
  r.frame(frame, 1.5, None, [], False, PROFILE_MAX_AGE_S)
  r.frame(channel.Frame(2000000000, -1, True, ()), 2., False, [], False, PROFILE_MAX_AGE_S)
  report = r.summary()
  assert report["new_packets_sampled"] == 0 and report["shed_frames"] == 1
  assert report["small_model_frames"] == 1 and report["big_model_frames"] == 0


def test_diagnostic_samples_are_bounded_and_coordinate_free():
  r = Receiver()
  p = daemon.RunStats(0.).pipeline
  for i in range(CAP * 3):
    p.result(0., .05, .1, .02, .05, .6, .7, .8, False)
    f = channel.Frame(1000000000, i, False, (channel.Seen(0, .75, 12345.678, 321.125),), .1)
    r.frame(f, 1.2, False, [], False, PROFILE_MAX_AGE_S)
  assert len(r.ages) == len(p.samples) == CAP
  assert p.stale_result == CAP * 3
  line = view3d_log._line("test", {**r.summary(), **p.summary()})
  assert len(line) < 1600 and "truncated" not in json.loads(line) and b"12345.678" not in line


def test_one_building_snapshot_per_pass():
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  v = BirdsEyeRenderer(text=object())
  counter = iter(range(20))
  v.clock = lambda: next(counter)
  u = SimpleNamespace(buildings=lambda: [next(counter)])
  v._tile_pass = object()
  a = v._tile_meshes(u)
  assert v._tile_meshes(u) is a
  v._tile_pass = object()
  assert v._tile_meshes(u) != a
  v._tile_pass = None
  assert v._tile_meshes(u) != v._tile_meshes(u)
