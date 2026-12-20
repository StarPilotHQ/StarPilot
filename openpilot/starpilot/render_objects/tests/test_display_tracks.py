import math
from types import SimpleNamespace

import numpy as np

from openpilot.starpilot.render_objects import channel
from openpilot.starpilot.render_objects.classes import HEADLIGHTS, TAILLIGHTS, TRAFFIC_LIGHT, VEHICLE
from openpilot.starpilot.render_objects.detect import Box, Letterbox, observed_lamp, vehicle_lights
from openpilot.starpilot.render_objects.display_tracks import DisplayTracks
from openpilot.starpilot.render_objects.memory import ObjectMemory

DT = 0.05


def _shown(tid, x, y, vx=0., vy=0., moving=False, score=0.9, unseen=0., face=0):
  return SimpleNamespace(track_id=tid, x=x, y=y, vx=vx, vy=vy, moving=moving, score=score, unseen=unseen, face=face)


def _track(tid, t, x, y):
  return SimpleNamespace(track_id=tid, last_seen=t, age_s=0., rx=x, ry=y)


def _drive(frames, v_ego=0., yaw=0.):
  """frames: [(t, [(tid, x, y, heading, vx, vy, face)])] with a fresh camera sighting every third frame."""
  d = DisplayTracks()
  out = []
  for k, (t, cars) in enumerate(frames):
    fresh = k % 3 == 0
    shown = [_shown(tid, x, y, vx, vy, math.hypot(vx, vy) >= 3., unseen=0. if fresh else DT * (k % 3), face=face)
             for tid, x, y, h, vx, vy, face in cars]
    tracks = [_track(tid, t if fresh else t - DT * (k % 3), x, y) for tid, x, y, h, vx, vy, face in cars]
    proposals = [(1., (x, y, h), tid) for tid, x, y, h, vx, vy, face in cars]
    out.append(d.update(proposals, shown, t, v_ego, yaw, (), tracks))
  return out


def _headings(out):
  return [[h for _, (_, _, h), _ in frame] for frame in out]


def test_outer_highway_track_needs_independent_sightings():
  d = DisplayTracks()
  for k in range(14):
    t = k * DT
    last = 0. if k < 3 else .15
    car = _shown(1, 9., 18., vx=26., moving=True, score=.77, unseen=t - last)
    assert not d.update([(1., (9., 18., 0.), 1)], [car], t, 26., 0., (), [_track(1, last, 9., 18.)])
  far = _drive([(k * DT, [(1, 9., 18., 0., 26., 0., 0)]) for k in range(15)], v_ego=26.)
  assert not far[0] and far[-1][0][0] == 1.
  near = _drive([(0., [(1, 9., 3.6, 0., 26., 0., 0)])], v_ego=26.)
  assert near[0][0][0] == 1.


def test_highway_clipping_bounds_outward_drift_but_preserves_bearing():
  d, reference = DisplayTracks(), DisplayTracks()
  for k in range(9):
    t = k * DT
    y = 14. if k < 8 else 21.
    car = _shown(1, 10., y, vx=26., moving=True)
    out = d.update([(1., (10., y, 0.), 1)], [car], t, 26., 0., (), [_track(1, t, 10., y)])
    # Same proposals and motion fit without the outer-camera classification.
    car.y = 11.
    expected = reference.update([(1., (10., y, 0.), 1)], [car], t, 26., 0., (), [_track(1, t, 10., y)])
    if k == 7:
      assert out[0][1][1] == 14.
    if k == 8:
      x, lateral, _ = out[0][1]
      assert 14. < lateral <= 14.13
      ref_x, ref_y, _ = expected[0][1]
      assert ref_y > lateral and math.isclose(lateral / x, ref_y / ref_x)


def test_a_parked_car_does_not_flip_when_its_proposal_toggles():
  frames = []
  for k in range(60):
    h = 0. if (k // 3) % 2 == 0 else -math.pi / 2
    frames.append((k * DT, [(7, 20., 4., h, 0., 0., 0)]))
  hs = [f[0] for f in _headings(_drive(frames)) if f]
  assert hs and all(abs(h) < 0.05 for h in hs)


def test_an_oncoming_car_faces_us_once_its_motion_is_clear():
  frames = [(k * DT, [(3, 40. - 20. * k * DT, -3.5, 0., -10., 0., 0)]) for k in range(40)]
  out = _drive(frames, v_ego=10.)
  shown = [f for f in _headings(out) if f]
  assert shown, 'the car is drawn'
  assert abs(abs(shown[-1][0]) - math.pi) < 0.1
  flips = sum(abs(math.remainder(b[0] - a[0], math.tau)) > 1. for a, b in zip(shown, shown[1:], strict=False))
  assert flips == 0, 'it is not drawn the wrong way first'


def test_headlights_turn_a_stopped_car_towards_us():
  frames = [(k * DT, [(4, 30., -4., 0., 0., 0., 3)]) for k in range(30)]
  shown = [f for f in _headings(_drive(frames)) if f]
  assert shown and all(abs(abs(h[0]) - math.pi) < 0.1 for h in shown)


def test_taillights_keep_a_stopped_car_facing_away():
  frames = [(k * DT, [(4, 30., 4., math.pi, 0., 0., -3)]) for k in range(30)]
  shown = [f for f in _headings(_drive(frames)) if f]
  assert shown and all(abs(h[0]) < 0.1 for h in shown)


def test_a_car_that_returns_as_a_new_track_keeps_its_body():
  frames = [(k * DT, [(1, 25., 3., 0., 0., 0., 0)]) for k in range(30)]
  frames += [(k * DT, []) for k in range(30, 33)]
  frames += [(k * DT, [(2, 25.3, 3.1, 0., 0., 0., 0)]) for k in range(33, 45)]
  out = _drive(frames)
  keys = {key for frame in out for _, _, key in frame}
  assert len(keys) == 1
  assert all(frame for frame in out[10:]), 'no gap while the track is replaced'


def test_a_one_frame_box_is_never_drawn():
  frames = [(0., [(9, 30., 2., 0., 0., 0., 0)])] + [(k * DT, []) for k in range(1, 30)]
  assert not any(_drive(frames))


def test_a_car_unseen_right_in_front_of_the_camera_fades():
  d = DisplayTracks()
  for k in range(80):
    t = k * DT
    unseen = max(0., t - 1.)
    shown = [_shown(5, 20., 0.5, unseen=unseen)]
    out = d.update([(1., (20., 0.5, 0.), 5)], shown, t, 0., 0., (), [_track(5, min(t, 1.), 20., 0.5)])
  assert not out


def test_a_held_car_never_covers_a_lead():
  d = DisplayTracks()
  for k in range(30):
    d.update([(1., (20., 0., 0.), 5)], [_shown(5, 20., 0.)], k * DT, 0., 0., (), [_track(5, k * DT, 20., 0.)])
  out = d.update([], [], 30 * DT, 0., 0., [(19., 0.2, 0.)], [])
  assert not out


def _night(lamps, body=20):
  patch = np.full((20, 40, 3), body, np.uint8)
  for (r, c), colour in lamps:
    patch[r:r + 2, c:c + 2] = colour
  return patch


def test_vehicle_lights_reads_lit_lamps_only_on_dark_cars():
  white, red = (255, 255, 255), (30, 30, 220)
  assert vehicle_lights(_night([((14, 4), white), ((14, 34), white)])) == HEADLIGHTS
  assert vehicle_lights(_night([((14, 4), red), ((14, 34), red)])) == TAILLIGHTS
  assert vehicle_lights(_night([((14, 4), white), ((14, 34), red)])) == 0
  assert vehicle_lights(_night([((14, 4), white), ((14, 34), white)], body=150)) == 0, 'daylight'
  assert vehicle_lights(np.full((20, 40, 3), 255, np.uint8)) == 0, 'a white car is not a lamp'


def test_observed_lamp_skips_cars_cut_by_the_image_edge():
  host = np.zeros((1, 3, 40, 80), np.uint8)
  host[0, :, 30:32, 10:12] = 255
  host[0, :, 30:32, 40:42] = 255
  lb = Letterbox(80, 40, 1., 1.)
  assert observed_lamp(host, lb, Box(VEHICLE, .8, 5, 15, 50, 38)) == HEADLIGHTS
  assert observed_lamp(host, lb, Box(VEHICLE, .8, 0, 15, 50, 38)) == 0


def test_the_channel_keeps_vehicle_lamps_apart_from_signal_colours(tmp_path):
  path = str(tmp_path / 'ch')
  seen = [channel.Seen(VEHICLE, .9, 20., 1., lamp=HEADLIGHTS), channel.Seen(VEHICLE, .9, 30., 1., lamp=1),
          channel.Seen(TRAFFIC_LIGHT, .9, 30., 1., lamp=HEADLIGHTS), channel.Seen(TRAFFIC_LIGHT, .9, 30., 3., lamp=2)]
  channel.publish(seen, stamp_ns=1, frame_id=1, path=path)
  with open(path, 'rb') as f:
    frame = channel._parse(f.read())
  assert [o.lamp for o in frame.objects] == [HEADLIGHTS, 0, 0, 2]


def test_memory_counts_lamp_votes_on_a_car():
  m = ObjectMemory()
  for k in range(6):
    t = k * 0.15
    m.advance(t, 0., 0.)
    m.observe(t, k, [channel.Seen(VEHICLE, .9, 20., 1., lamp=HEADLIGHTS if k < 5 else TAILLIGHTS)])
  shown = m.visible(0.9)
  assert shown and shown[0].face == 3


def test_unseen_split_does_not_first_appear_while_coasting_toward_us():
  d = DisplayTracks()
  for i in range(14):
    t = i * DT
    x = 34. - 34. * t
    shown = [_shown(9, x, 0., -5., moving=True, unseen=t)]
    assert not d.update([(1., (x, 0., math.pi), 9)], shown, t, 29., 0., (), [_track(9, 0., 34., 0.)])
  assert d.update([(1., (10., 0., math.pi), 9)], [_shown(9, 10., 0., -5., moving=True)], .7, 29., 0.)


def test_fast_handover_predicts_coasting_body_only_once():
  d = DisplayTracks()
  for i in range(30):
    t = i * DT
    out = d.update([(1., (28., 3.5, 0.), 1)], [_shown(1, 28., 3.5, vx=30., moving=True)], t, 30., 0.,
                   tracks=[_track(1, t, 28., 3.5)])
  key = out[0][2]
  for i in range(30, 37):
    out = d.update([], [], i * DT, 30., 0.)
    assert abs(out[0][1][0] - 28.) < .1
  t = 37 * DT
  out = d.update([(1., (28., 3.5, 0.), 9)], [_shown(9, 28., 3.5, vx=30., moving=True)], t, 30., 0.,
                 tracks=[_track(9, t, 28., 3.5)])
  assert len(out) == 1 and out[0][2] == key and abs(out[0][1][0] - 28.) < .1


def test_handover_does_not_move_a_car_one_lane_over():
  d = DisplayTracks()
  for i in range(22):
    d.update([(1., (42., 3.6, 0.), 1)], [_shown(1, 42., 3.6)], i * DT, 0., 0.)
  d.update([(1., (42., 7.2, 0.), 2)], [_shown(2, 42., 7.2)], 22 * DT, 0., 0.)
  assert d._by_track[1] != d._by_track[2]


def test_opposing_split_needs_a_fresh_separate_bearing():
  from openpilot.starpilot.render_objects.memory import Shown
  d = DisplayTracks()
  for i in range(36):
    t = DT * i
    seen = [Shown(VEHICLE, 20., -3.2, 1., True, track_id=1, score=.96, vx=26., ray=-.16)]
    if i >= 20:
      age = (i - 20) * DT
      x = max(6., 19.4 - 43. * age)
      seen.append(Shown(VEHICLE, x, -3.3, 1., True, track_id=2, score=.95, vx=-17.,
                        ray=-3.3/x if i < 25 or i >= 30 else None, unseen=age if i < 25 else 0.))
    out = d.update([(1., (o.x, o.y, 0.), o.track_id) for o in seen], seen, t, 26., 0.)
    if 20 <= i < 30:
      assert len(out) == 1 and out[0][2] == 1
  assert len(out) == 2


def test_distant_weak_echo_needs_a_separate_bearing():
  from openpilot.starpilot.render_objects.memory import Shown
  d = DisplayTracks()
  for i in range(35):
    t = DT * i
    seen = [Shown(VEHICLE, x, y, 1., True, track_id=k, score=score, vx=29., ray=y/x)
            for k, x, y, score in ((1, 20., 4., .96), (2, 32., 6., .5), (3, 32., -4., .6))]
    out = d.update([(1., (o.x, o.y, 0.), o.track_id) for o in seen], seen, t, 29., 0.,
                   tracks=[_track(o.track_id, t, o.x, o.y) for o in seen])
    assert all(y < 5. for _, (_, y, _), _ in out)
  assert sorted(y for _, (_, y, _), _ in out) == [-4., 4.]


def test_missing_pacing_vehicle_does_not_slide_back_at_ego_speed():
  d = DisplayTracks()
  for i in range(24):
    t = i * DT
    seen = [_shown(1, 35., 3.6, vx=30., moving=True)]
    d.update([(1., (35., 3.6, 0.), 1)], seen, t, 30., 0., tracks=[_track(1, t, 35., 3.6)])
  for i in range(24, 30):
    out = d.update([], [], i * DT, 30., 0.)
    assert len(out) == 1 and abs(out[0][1][0] - 35.) < .1


def test_overlapping_highway_split_takes_over_before_second_body_appears():
  from openpilot.starpilot.render_objects.memory import Shown
  d = DisplayTracks()
  last = None
  for i in range(40):
    t = DT * i
    seen = []
    if i <= 34:
      age = max(0., (i - 28) * DT)
      seen.append(Shown(VEHICLE, 36. + 29. * age, 9.7, 1., True, track_id=1, score=.91,
                        unseen=age, vx=31., ray=.24))
    if i >= 28:
      seen.append(Shown(VEHICLE, max(31., 36. - 1.25 * (i - 28)), 9.6, 1., True, track_id=2,
                        score=.94, vx=29., ray=.27))
    proposals = [(1., (o.x, o.y, 0.), o.track_id) for o in seen]
    tracks = [_track(o.track_id, t - o.unseen, o.x, o.y) for o in seen]
    out = d.update(proposals, seen, t, 30., 0., tracks=tracks)
    if i >= 27:
      assert len(out) == 1 and out[0][2] == 1
      if last is not None:
        assert abs(out[0][1][0] - last) < 1.8
      last = out[0][1][0]


def test_weak_highway_pass_fades_after_camera_exit():
  from openpilot.starpilot.render_objects.memory import Shown
  d = DisplayTracks()
  for i in range(61):
    t = i / 24.
    age = max(0., t - 1.)
    o = Shown(VEHICLE, 4., 3.6, 1., True, track_id=1, score=.73 if t >= 1. else .95, vx=25., unseen=age)
    out = d.update([(1., (6.3, 3.6, 0.), 1)], [o], t, 25., 0.)
    if i == 36:
      assert out and out[0][0] > .95
    if i == 42:
      assert out and .45 < out[0][0] < .55
    if i >= 48:
      assert not out


def _parked(d, until, x=15., y=3.5, v_ego=0., start=0.):
  out = None
  for k in range(round(start / DT), round(until / DT)):
    t = k * DT
    out = d.update([(1., (x - v_ego * t, y, 0.), 7)], [_shown(7, x - v_ego * t, y)], t, v_ego, 0., (), [_track(7, t, x - v_ego * t, y)])
  return out


def test_a_new_car_waits_for_a_second_look_before_it_is_drawn():
  from openpilot.starpilot.render_objects.display_tracks import SHOW_AFTER_S
  d = DisplayTracks()
  for k in range(round(SHOW_AFTER_S / DT)):
    assert not d.update([(1., (25., 3., 0.), 7)], [_shown(7, 25., 3., score=.6)], k * DT, 0., 0., (), [_track(7, k * DT, 25., 3.)])
  assert _parked(DisplayTracks(), SHOW_AFTER_S + 0.2, x=25., y=3.)


def test_a_lost_car_coasts_with_our_motion_then_fades():
  from openpilot.starpilot.render_objects.display_tracks import HOLD_S, HOLD_SOLID_S
  d = DisplayTracks()
  v = 5.
  _parked(d, 2., v_ego=v)
  lost = 2.
  seen = []
  for k in range(round(lost / DT), round((lost + HOLD_S + 0.2) / DT)):
    t = k * DT
    out = d.update([], [], t, v, 0., (), [])
    seen.append((t - lost, out))
  for gone, out in seen:
    if gone < HOLD_SOLID_S:
      assert out and out[0][0] > .95
      x = out[0][1][0]
      assert abs(x - (15. - v * (lost + gone))) < 0.3, 'a parked car stays put on the road while we drive past'
    elif gone >= HOLD_S:
      assert not out
  alphas = [out[0][0] for gone, out in seen if HOLD_SOLID_S <= gone < HOLD_S and out]
  assert alphas == sorted(alphas, reverse=True) and alphas[-1] < .3


def test_a_doubted_car_dims_slowly_instead_of_blinking():
  from openpilot.starpilot.render_objects.display_tracks import DIM_S
  d = DisplayTracks()
  _parked(d, 2.)
  t = 2.
  out = d.update([(0., (15., 3.5, 0.), 7)], [_shown(7, 15., 3.5, unseen=.1)], t, 0., 0., (), [_track(7, t - .1, 15., 3.5)])
  assert out and out[0][0] >= 1. - 2 * DT / DIM_S
  out = d.update([(1., (15., 3.5, 0.), 7)], [_shown(7, 15., 3.5)], t + DT, 0., 0., (), [_track(7, t + DT, 15., 3.5)])
  assert out and out[0][0] > .9 and len({key for _, _, key in out}) == 1


def test_a_car_that_drops_out_and_returns_keeps_one_body_without_a_gap():
  d = DisplayTracks()
  _parked(d, 2.)
  outs = [d.update([], [], k * DT, 0., 0., (), []) for k in range(40, 50)]
  outs += [d.update([(1., (15.2, 3.4, 0.), 8)], [_shown(8, 15.2, 3.4)], k * DT, 0., 0., (), [_track(8, k * DT, 15.2, 3.4)])
           for k in range(50, 60)]
  assert all(outs)
  assert len({key for out in outs for _, _, key in out}) == 1


def test_a_lost_car_with_no_known_motion_paces_us_on_the_highway_instead_of_sliding_back():
  from openpilot.starpilot.render_objects.display_tracks import HOLD_SOLID_S
  d = DisplayTracks()
  v = 25.
  for k in range(round(1. / DT)):
    t = k * DT
    d.update([(1., (40., 0.5, 0.), 7)], [_shown(7, 40., 0.5)], t, v, 0., (), [_track(7, t, 40., 0.5)])
  lost = 1.
  for k in range(round(lost / DT), round((lost + HOLD_SOLID_S) / DT)):
    out = d.update([], [], k * DT, v, 0., (), [])
    assert out and abs(out[0][1][0] - 40.) < 0.5, 'it does not close on us at our own speed'
