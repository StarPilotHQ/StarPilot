import math
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
from openpilot.selfdrive.ui.onroad.birds_eye_objects import ObjectLayer
from openpilot.selfdrive.ui.tests.test_birds_eye_math import RECT, _renderer_with_scene
from openpilot.starpilot.render_objects.channel import Frame, Seen
from openpilot.starpilot.render_objects.classes import CYCLIST, HYDRANT, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE
from openpilot.starpilot.render_objects.memory import Shown


@pytest.fixture(autouse=True)
def _rule_poses(monkeypatch):
  """These tests check the pose rules; the steadying after them is tested in test_display_tracks."""
  monkeypatch.setattr(ObjectLayer, 'steady', lambda self, poses, track_ids, leads, *_: poses)


class _Reader:
  def __init__(self):
    self.frame = None

  def latest(self):
    return self.frame


def _layer():
  t = [0.0]
  reader = _Reader()
  layer = ObjectLayer(reader=reader, gyro=None, clock=lambda: t[0])
  return layer, reader, t


def test_no_detector_costs_nothing_and_shows_nothing():
  layer, _, _ = _layer()
  assert layer.update(10.0, True) == [] and layer.memory.objects == []


def test_objects_appear_move_with_the_car_and_clear_when_the_drive_ends():
  layer, reader, t = _layer()
  for frame in (1, 2):
    t[0] += 0.25
    reader.frame = Frame(0, frame, False, (Seen(VEHICLE, 0.9, 20.0, 3.5),))
    shown = layer.update(0.0, True)
  assert len(shown) == 1 and shown[0].x == pytest.approx(20.0)
  reader.frame = None
  t[0] += 0.25
  assert layer.update(8.0, True)[0].x == pytest.approx(18.0)
  assert layer.update(8.0, False) == [] and layer.memory.objects == []


def test_delayed_frames_do_not_leave_a_pacing_car_behind():
  layer, reader, t = _layer()
  for frame in range(1, 81):
    t[0] = frame * 0.05
    if frame % 6 == 1:
      age = 0.30 if frame % 12 == 1 else 0.25
      reader.frame = Frame(round((t[0] - 0.03) * 1e9), frame, False, (Seen(VEHICLE, 0.9, 20 - 20 * age, 3.5),), age)
    shown = layer.update(20.0, True)
  assert len(shown) == 1 and shown[0].x == pytest.approx(20.0, abs=0.5)


def test_stale_frame_does_not_confirm_a_sign():
  layer, reader, t = _layer()
  for frame in (1, 2):
    t[0] = frame
    reader.frame = Frame(frame * 10**9, frame, False, (Seen(STOP_SIGN, 0.95, 30., 3.),), 1.1)
    assert not layer.update(10.0, True)
  assert not layer.memory.objects


def test_slow_detector_still_confirms_a_pacing_vehicle():
  layer, reader, t = _layer()
  for frame in range(1, 241):
    t[0] = frame * 0.05
    if frame % 16 == 1:
      reader.frame = Frame(round(t[0] * 1e9), frame, False, (Seen(VEHICLE, 0.9, 10., 3.5),), 0.75)
    shown = layer.update(20., True)
  assert len(shown) == 1 and shown[0].x == pytest.approx(25., abs=1)


def test_a_broken_feed_turns_the_layer_off_without_raising():
  class Broken:
    def latest(self):
      raise OSError("gone")
  layer = ObjectLayer(reader=Broken(), gyro=None)
  assert layer.update(10.0, True) == [] and layer.failed
  assert layer.update(10.0, True) == []


def test_detected_cars_draw_beside_but_never_on_top_of_a_lead():
  view, _ = _renderer_with_scene()  # a radar lead 30 m ahead in the lane
  view.objects.shown = [Shown(VEHICLE, 30.0 + 0.5, 0.2, 1.0, False), Shown(VEHICLE, 22.0, 3.6, 0.5, False),
                        Shown(VEHICLE, 30.0 + 5.0, -0.6, 1.0, False),  # the camera ranges it 6 m long: still the lead
                        Shown(PERSON, 15.0, -4.0, 1.0, False)]
  pv = bem.view_params(RECT, view.config)
  cars = view._object_car_poses(view.scene, pv, view._lead_poses(view.scene, pv))
  assert len(cars) == 1
  alpha, (x, y, _) = cars[0]
  assert alpha == 0.5 and x == pytest.approx(22.0 + 2.3) and y == pytest.approx(3.6)


def test_markers_draw_people_and_controls_but_skip_hydrants_and_objects_beyond_view(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  calls = []
  for name in ('draw_rectangle', 'draw_rectangle_rounded', 'draw_circle_v', 'draw_triangle', 'draw_ring'):
    monkeypatch.setattr(ber.rl, name, lambda *a, _n=name: calls.append(_n))
  pv = bem.view_params(RECT, view.config)
  for cls in (PERSON, CYCLIST, STOP_SIGN, TRAFFIC_LIGHT):
    calls.clear()
    view.objects.shown = [Shown(cls, 25.0, 2.0, 1.0, False)]
    view._object_markers(RECT, pv)
    assert calls, cls
    if cls == CYCLIST:
      assert calls.count('draw_ring') == 2
    if cls == STOP_SIGN:
      assert calls.count('draw_triangle') == 16
  calls.clear()
  view.objects.shown = [Shown(HYDRANT, 20., 2., 1., False), Shown(PERSON, pv.x_max + 50, 0.0, 1.0, False)]
  view._object_markers(RECT, pv)
  assert calls == []


def test_one_signal_per_cluster_and_separate_heads_across_the_road(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  lamps = []
  monkeypatch.setattr(ber.rl, 'draw_rectangle', lambda *a: None)
  monkeypatch.setattr(ber.rl, 'draw_rectangle_rounded', lambda *a: None)
  monkeypatch.setattr(ber.rl, 'draw_circle_v', lambda *a: lamps.append(a))
  view.objects.shown = [Shown(TRAFFIC_LIGHT, x, y, 1., False) for x, y in ((25, -5), (32, -6), (27, 5), (30, 6))]
  view._object_markers(RECT, bem.view_params(RECT, view.config))
  assert len(lamps) == 6


@pytest.mark.parametrize('distance', [12., 35., 85.])
def test_no_mapped_stop_with_empty_camera(monkeypatch, distance):
  from openpilot.starpilot.navigation.building_tiles import STOP_SIGN as MAP_STOP
  view, _ = _renderer_with_scene()
  calls = []
  monkeypatch.setattr(view, '_control_places', lambda *_: [(MAP_STOP, distance, 0., 1)])
  monkeypatch.setattr(view, '_post', lambda rect, pv, x, y, *_: calls.append((x, y)))
  view._traffic_controls(view.scene, RECT, bem.view_params(RECT, view.config))
  assert not calls


def test_poll_feeds_the_layer_with_the_car_speed(monkeypatch):
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _SM, _model
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  view = BirdsEyeRenderer(text=SimpleNamespace(measure=lambda text, size: (10.0, 10.0), draw=lambda *a: None))
  seen = []
  monkeypatch.setattr(view.objects, 'update', lambda v, active: seen.append((v, active)))
  radar = SimpleNamespace(leadOne=SimpleNamespace(present=False, dRel=0, yRel=0, vRel=0), leadTwo=SimpleNamespace(present=False, dRel=0, yRel=0, vRel=0))
  services = {'modelV2': _model(), 'radarState': radar,
              'carState': SimpleNamespace(steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=False, vEgo=12.0),
              'selfdriveState': SimpleNamespace(enabled=True, experimentalMode=False), 'longitudinalPlan': SimpleNamespace(allowThrottle=True)}
  services['modelV2'].big = True
  view.poll(_SM(services, frame=12, updated=True), started_frame=10)
  assert seen == [(12.0, True)]


def test_no_mapped_signal_even_when_detector_is_empty(monkeypatch):
  from openpilot.starpilot.navigation.building_tiles import TRAFFIC_SIGNALS
  view, _ = _renderer_with_scene()
  calls = []
  monkeypatch.setattr(view, '_control_places', lambda *_: [(TRAFFIC_SIGNALS, 35., 0., 1)])
  monkeypatch.setattr(view, '_post', lambda *args: calls.append(args))
  view.objects.shown = []
  view._traffic_controls(view.scene, RECT, bem.view_params(RECT, view.config))
  assert calls == []


def test_overhead_signal_has_no_invented_support_in_the_lane(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  pv = bem.view_params(RECT, view.config)
  poles = []
  monkeypatch.setattr(ber.rl, 'draw_rectangle', lambda *args: poles.append(args))
  cx, cy, _ = view._post(RECT, pv, 35., 0., True, 18., 1.)
  ground = bem.car_to_widget([[35., 0., 0.]], RECT, view=pv)[0]
  assert cy < ground[1] and abs(cx - ground[0]) < 1 and not poles
  view._post(RECT, pv, 35., 4., False, 18., 1.)
  assert len(poles) == 1


def test_separate_camera_rays_keep_heads_and_one_near_stop(monkeypatch):
  view, _ = _renderer_with_scene()
  posts = []
  def post(rect, config, x, y, signal, font, alpha):
    posts.append(signal)
  monkeypatch.setattr(view, '_post', post)
  view.objects.shown = [Shown(TRAFFIC_LIGHT, x, y, 1., False) for x, y in ((15, -7), (24, -8), (31, -7), (35, 1), (35, 8))]
  view.objects.shown += [Shown(STOP_SIGN, x, y, 1., False) for x, y in ((8, 4), (11, 5))]
  view._object_markers(RECT, bem.view_params(RECT, view.config))
  assert posts.count(True) == 5 and posts.count(False) == 1


@pytest.mark.parametrize("side", [-1., 1.])
def test_approaching_car_faces_us_on_either_side_and_a_parked_car_does_not_flip(side):
  view, _ = _renderer_with_scene()
  pv = bem.view_params(RECT, view.config)
  view.objects.shown = [Shown(VEHICLE, 22., side * 6., 1., True, track_id=5, score=0.9, vx=-10., vy=0.2),
                        Shown(VEHICLE, 14., side * 9., 1., False, track_id=8, score=0.9)]
  a, b = view._object_car_poses(view.scene, pv, [])
  assert math.cos(a[1][2]) < -0.95 and math.cos(b[1][2]) > 0.9


def test_tracker_can_keep_the_same_car_while_a_lead_flickers():
  view, _ = _renderer_with_scene()
  pv = bem.view_params(RECT, view.config)
  obj = Shown(VEHICLE, 31., 0., 1., True, track_id=3, score=0.9, vx=6.)
  view.objects.shown = [obj]
  leads = view._lead_poses(view.scene, pv)
  assert len(leads) == 1 and not view._object_car_poses(view.scene, pv, leads)
  view.scene.leads.clear()
  assert not view._lead_poses(view.scene, pv)
  assert len(view._object_car_poses(view.scene, pv, [])) == 1


def test_only_approaching_traffic_with_parallel_road_support_gets_a_range_correction():
  view, _ = _renderer_with_scene()
  obj = Shown(VEHICLE, 28., -8., 1., True, track_id=5, score=.91, vx=-10.)
  roads = [[[0., -11.5], [55., -11.5]], [[0., 1.], [55., 1.]]]
  scale = view._parallel_range(obj, 30., -8., math.pi, roads)
  assert 1. < scale <= 1.26
  assert view._parallel_range(obj, 30., -8., math.pi, roads[:1]) == 1.
  assert view._parallel_range(obj, 30., -8., 0., roads) == 1.
  assert view._parallel_range(obj, 30., -8., math.pi / 2, roads) == 1.
  parked = Shown(VEHICLE, 28., -8., 1., False, track_id=6, score=.91)
  assert view._parallel_range(parked, 30., -8., math.pi, roads) == 1.


def test_divided_road_flow_needs_independent_angular_motion_and_another_approaching_car():
  view, _ = _renderer_with_scene()
  roads = [[[0., -11.5], [60., -11.5]], [[0., 1.], [60., 1.]]]
  track = Shown(VEHICLE, 43., -9., 1., True, track_id=5, score=.9, vx=1., vy=-1.4)
  stationary = Shown(VEHICLE, 43., -9., 1., False, track_id=6, score=.9)
  away = Shown(VEHICLE, 43., -9., 1., True, track_id=7, score=.9, vx=9.)
  radial = Shown(VEHICLE, 43., -9., 1., True, track_id=8, score=.9, vx=3., vy=-27. / 43.)
  view.objects.shown = [track, stationary]
  assert not view._flow_supported(track, roads)
  other = Shown(VEHICLE, 23., -10., 1., True, track_id=9, score=.9, vx=-9.)
  view.objects.shown = [track, stationary, other]
  assert view._flow_supported(track, roads)
  assert not view._flow_supported(track, roads[:1])
  assert not view._flow_supported(stationary, roads)
  assert not view._flow_supported(radial, roads)
  assert not view._flow_supported(away, roads)
  view._lead_cars.add(track.track_id)
  assert not view._flow_supported(track, roads)


def test_turn_fit_needs_a_unique_street_along_the_path_and_an_actual_turn():
  import numpy as np
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.draw_distance = 45.
  scene.path = .6 * scene.grid - 2.
  scene.edges = [scene.path - 8., scene.path + 2.]
  scene.edge_stds = [1.1, 1.2]
  outgoing = np.array([[0., -4.], [35., 17.]])
  roads = np.array([outgoing, [[5., -20.], [5., 20.]]])
  assert view._turning_street(scene, roads, .01) is None
  assert view._turning_street(scene, roads, -.3) is None
  assert view._turning_street(scene, np.array([outgoing, outgoing + [0., 11.]]), .3) is None
  assert view._turning_street(scene, roads[1:], .3) is None
  shift = view._turning_street(scene, roads, .3)
  assert shift is not None and abs(shift[0]) < 2. and shift[1] == 0.
  scene.path = np.full_like(scene.grid, np.nan)
  assert view._turning_street(scene, roads, .3) is None


def test_oblique_pass_preserves_the_observed_offset_and_leaves_parked_cars_alone():
  view, _ = _renderer_with_scene()
  view._street_fit = math.atan(.6), -6.
  view._map_locked = True
  view._map_vis = 1.
  heading = math.pi + .55
  parked = Shown(VEHICLE, 9., -1., 1., False, track_id=11, score=.95, ray=-.08)
  assert view._turn_pass(parked, 11., -1., heading, 0., 4.) == (11., -1., heading)
  assert not view._turn_offsets
  approaching = Shown(VEHICLE, 9., -1., 1., True, track_id=12, score=.95, vx=-8., vy=-5., ray=-.08)
  x, y, _ = view._turn_pass(approaching, 11., -1., heading, 0., 4.)
  assert (x, y) == pytest.approx((11., -1.))
  x1, y1, _ = view._turn_pass(approaching, 10.8, -1.5, heading, .05, 4.)
  assert x - .8 < x1 < x
  assert abs(y1 - .6 * x1 - (y - .6 * x)) < .2


def test_curbs_round_only_where_street_ends_meet_a_unique_cross_street():
  import numpy as np
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.starpilot.ui.birds_eye_map import STREET, MAJOR, WIDTHS
  branch = (STREET, np.array([[-50., 0.], [0., 0.]]))
  crossing = (STREET, np.array([[0., -50.], [0., 50.]]))
  pair = list(ber._street_returns([branch, crossing]))
  assert len(pair) == 2
  for _, origin, arc, curb in pair:
    np.testing.assert_allclose(origin, [0., 0.])
    assert -arc[-1, 0] == pytest.approx(WIDTHS[STREET] / 2)
    assert abs(arc[0, 1]) == pytest.approx(WIDTHS[STREET] / 2)
    np.testing.assert_allclose(np.linalg.norm(arc - curb, axis=1), ber.MAP_EDGE_WIDTH)
  for invalid in [(MAJOR, crossing[1]), (STREET, crossing[1] + [4., 0.]), branch]:
    assert not list(ber._street_returns([branch, invalid]))
  assert not list(ber._street_returns([branch, crossing, crossing]))


def test_oblique_alignment_does_not_change_outgoing_line_or_shear_the_map():
  import numpy as np
  from openpilot.starpilot.ui.birds_eye_map import to_car
  view, _ = _renderer_with_scene()
  view.gpu_render = False
  view._map_locked = True
  view._street_fit = (.7, -4.)
  view._map_shift = (-2., .06)
  view._hold_tangent(0., .05, .02)
  pose = (50., 35., .6)
  points = np.array([[10., 12.], [21., 16.]])
  before = to_car(points, *pose, *view._map_shift)
  after = to_car(points, *view._aligned_pose(pose), *view._map_shift)
  assert after[0, 0] > before[0, 0]
  np.testing.assert_allclose(after - before, np.tile(view._along, (2, 1)))
  np.testing.assert_allclose((after - before) @ [-math.sin(.7), math.cos(.7)], 0., atol=1.e-9)
  view._hold_tangent(-2., 1., .02)
  assert view._aligned_pose(pose) == pose


def test_t_junction_range_marker_needs_independent_conflicting_evidence():
  import numpy as np
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, radar = _renderer_with_scene()
  view._map_locked = True
  view._map_vis = 1.
  view.scene.v_ego = .5
  view.scene.hard_brake = False
  view._map_segments = np.array([[[-50., -1.8], [10., -1.8]], [[10., -25.], [10., 20.]]])
  radar.leadOne.radar = False
  radar.leadOne.radarTrackId = -1
  radar.leadOne.dRel = 8.
  radar.leadOne.vRel = 0.
  lead = ber.scene_leads(radar, None)[0]
  assert lead.radar and lead.vision_only
  poses = [(lead, (11.8, 0., 0.))]
  def marker():
    return view._unconfirmed_at_junction(view.scene, poses)
  assert marker() is None
  view.objects.shown = [Shown(VEHICLE, 24., 2., 1., False, track_id=10, score=.91)]
  assert marker() is lead
  view.scene.hard_brake = True
  assert marker() is None
  view.scene.hard_brake = False
  lead.braking = True
  assert marker() is None
  lead.braking = False
  radar.leadOne.radar = True
  assert not ber.scene_leads(radar, None)[0].vision_only
  lead.vision_only = False
  assert marker() is None
  lead.vision_only = True
  view.objects.shown.append(Shown(VEHICLE, 8., .3, .75, False))
  assert marker() is None
  view.objects.shown.pop()
  view._map_segments = np.concatenate((view._map_segments, [[[10., -1.8], [25., -1.8]]]))
  assert marker() is None


def test_exit_fill_requires_stable_edges_around_a_single_mapped_street():
  import numpy as np
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.valid = True
  scene.draw_distance = 40.
  view.gpu_render = False
  view._map_locked = True
  view._street_fit = (.32, -3.)
  scene.path = scene.grid * .2
  scene.edges = [scene.path - 7., scene.path + 3.]
  scene.edge_stds = [1., 1.1]
  clock = [1.]
  view.clock = lambda: clock[0]
  def step():
    clock[0] += .10
    view._exit_surface(scene, .10)
  step()
  assert view._exit_strip() is None
  street = np.array([[[-20., -6.], [35., 5.]]])
  view._map_segments = np.concatenate((street, street + [0., 1.]))
  step()
  assert view._exit_strip() is None
  view._map_segments = street
  step()
  assert view._exit_strip() is None
  for _ in range(4):
    step()
  points, opacity = view._exit_strip()
  assert np.isfinite(points).all() and opacity == 1.
  scene.edge_stds = [1., 5.]
  for _ in range(4):
    step()
  assert view._exit_strip() is None
  view._map_locked = False
  step()
  assert view._exit_width is None


def _stopped_queues():
  import numpy as np
  view, _ = _renderer_with_scene()
  scene = view.scene
  view.gpu_render = False
  view._map_locked = scene.valid = True
  scene.v_ego = 0.
  scene.edges = [scene.grid * 0. - 7., scene.grid * 0. + 6.]
  scene.lanes = [scene.grid * 0. + v for v in (-4.5, -1.5, 1.5, 4.5)]
  scene.edge_stds = [2., 2.]
  view.objects.shown = [Shown(VEHICLE, 7., y, 1., False, score=.9, track_id=n) for n, y in enumerate((.1, 3.2), 1)]
  view._map_placed = [(object(), (100., 30., .4))]
  segments = np.array([[[-8., -1.], [25., 2.]], [[21., -30.], [19., 30.]]])
  return view, segments


def test_queue_geometry_requires_both_stopped_queues_and_a_single_approach():
  import numpy as np
  from dataclasses import replace
  view, segments = _stopped_queues()
  scene = view.scene
  assert view._queue_street(scene, segments) is not None
  assert view._queue_street(scene, segments[:1]) is None
  parallel = np.array([[[4., -9.], [19., -8.]]])
  assert view._queue_street(scene, np.concatenate((segments, parallel))) is None
  adjacent = view.objects.shown.pop()
  assert view._queue_street(scene, segments) is None
  for other in (replace(adjacent, y=.4), replace(adjacent, moving=True), replace(adjacent, crossing=1.),
                replace(adjacent, unseen=1.), replace(adjacent, side=True), replace(adjacent, score=.3)):
    view.objects.shown[1:] = [other]
    assert view._queue_street(scene, segments) is None
  view.objects.shown[1:] = [adjacent]
  scene.edge_stds[1] = 5.
  assert view._queue_street(scene, segments) is None
  scene.edge_stds[1] = 2.
  scene.edges[0][:] = -2.
  assert view._queue_street(scene, segments) is None


def test_queue_confirmation_and_world_space_after_moving():
  import numpy as np
  from openpilot.starpilot.ui.birds_eye_map import to_car
  view, segments = _stopped_queues()
  base = (0., 0.)
  t = [0.]
  view.clock = lambda: t[0]
  def step(dt=.1):
    t[0] += dt
    return view._queue_alignment(view.scene, segments, dt, False, True, base)
  for _ in range(4):
    assert step() == base
    assert view._approach_strip() is None
  for _ in range(16):
    fit = step()
  assert -.15 < fit[1] < -.05
  points, opacity = view._approach_strip()
  assert opacity == 1. and np.isfinite(points).all()
  anchor, pose = view._map_placed[0]
  view.objects.shown = []
  view.scene.v_ego = 3.
  moved = 102., 31., .5
  view._map_placed = [(anchor, moved)]
  step()
  shifted, _ = view._approach_strip()
  world = points @ np.array([[math.cos(.4), math.sin(.4)], [-math.sin(.4), math.cos(.4)]]) + pose[:2]
  np.testing.assert_allclose(shifted, to_car(world, *moved), atol=.001)
  view._map_placed = [(object(), moved)]
  step()
  assert view._approach_strip() is None


def test_queue_loses_unconfirmed_measurements_and_resets_for_gaps():
  view, segments = _stopped_queues()
  for i in range(9):
    view.clock = lambda: i * .1
    if i == 1:
      view.objects.shown.clear()
    view._queue_alignment(view.scene, segments, .1, False, True, (0., 0.))
  assert view._approach is None
  view, segments = _stopped_queues()
  view._queue_alignment(view.scene, segments, .1, False, True, (0., 0.))
  assert view._approach is not None
  view._queue_alignment(view.scene, segments, 1., False, True, (0., 0.))
  assert view._approach is None


def _parking_test():
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.valid = True
  scene.v_ego = 2.5
  scene.lane_probs = [0.] * 4
  scene.path = scene.grid * 0.
  scene.edges = [scene.path - 5., scene.path + 5.]
  view.objects.shown = [Shown(VEHICLE, x, y, 1., False, track_id=i, score=.75, ray=y/x)
                        for i, (x, y) in enumerate(((5., -5.), (8., -5.), (11., -5.), (6., 5.), (9., 5.), (20., -1.5)), 1)]
  return view


def test_parking_rows_require_two_camera_updates_and_preserve_the_car_at_the_exit():
  from dataclasses import replace
  view = _parking_test()
  assert view._parking_rows(view.scene, 2.) == {}
  view.objects.shown = [replace(o, unseen=.2) for o in view.objects.shown]
  assert view._parking_rows(view.scene, 2.2) == {}
  view.objects.shown = [replace(o, unseen=0.) for o in view.objects.shown]
  row = view._parking_rows(view.scene, 2.25)
  assert set(row) == {1, 2, 3, 4, 5}
  assert all(math.cos(p[2]) == pytest.approx(0., abs=.01) for p in row.values())
  assert not view._row_overlap(row[1], row[2])
  assert view._row_overlap(row[1], (row[1][0] + 1.4, *row[1][1:]))
  view.objects.shown[0] = replace(view.objects.shown[0], moving=True, vx=-4.5)
  assert 1 not in view._parking_rows(view.scene, 2.35)
  assert view._parking_rows(view.scene, 3.) == {}


@pytest.mark.parametrize('reason', ['lanes', 'speed', 'one_side', 'lead', 'long_spacing', 'moving'])
def test_passing_and_regular_traffic_do_not_become_a_parking_row(reason):
  from dataclasses import replace
  view = _parking_test()
  if reason == 'lanes':
    view.scene.lane_probs[1] = .84
  if reason == 'speed':
    view.scene.v_ego = 8.
  if reason == 'one_side':
    view.objects.shown = view.objects.shown[:3]
  if reason == 'lead':
    view._lead_cars = {5}
  if reason == 'long_spacing':
    view.objects.shown = [replace(o, x=o.x * 2) for o in view.objects.shown]
  if reason == 'moving':
    view.objects.shown = [replace(o, moving=True, vx=3.5) for o in view.objects.shown]
  for t in (1., 1.2, 1.4):
    assert not view._parking_rows(view.scene, t)


def _driveway_test():
  import numpy as np
  view, _ = _renderer_with_scene()
  view.gpu_render = False
  view._map_vis = 1.
  view._map_locked = True
  view._map_shift = (0., 0.)
  view._map_placed = [(object(), (10., 12., 0.))]
  view._map_segments = np.array([[[-15., 0.], [10., 0.]], [[10., -40.], [10., 40.]]])
  return view, Shown(VEHICLE, 20., 3., 1., False, track_id=3, score=.9, ray=.15)


def test_driveway_stays_aligned_to_the_house_through_a_turn():
  from dataclasses import replace
  view, car = _driveway_test()
  def pose(o, t):
    return view._driveway_pose(o, t, o.x, o.y, .0)
  assert pose(car, 1.) is None
  first = pose(car, 1.2)
  assert first is not None
  a = .25
  view._map_placed = [(view._map_placed[0][0], (10., 12., a))]
  c, s = math.cos(a), math.sin(a)
  x, y = c * first[0] + s * first[1], c * first[1] - s * first[0]
  turned = replace(car, x=x-2.3, y=y, ray=y/x)
  p = pose(turned, 1.4)
  assert math.dist(p[:2], (x, y)) < .2
  assert p[2] == pytest.approx(first[2] - a)
  assert pose(replace(turned, moving=True, vx=5.), 1.45) is None
  assert not view._driveways


def test_driveway_does_not_capture_traffic_on_the_street_or_hold_a_lost_tile():
  from dataclasses import replace
  view, car = _driveway_test()
  assert view._beyond_street(12., 1.) is None
  assert view._beyond_street(20., 1.) is not None
  assert view._driveway_pose(replace(car, moving=True), 1., 20., 3., .0) is None
  assert not view._driveways
  assert view._driveway_pose(car, 1., 20., 3., .0) is None
  assert view._driveway_pose(car, 1.2, 20., 3., .0) is not None
  view._map_placed = [(object(), (10., 12., 0.))]
  assert view._driveway_pose(car, 1.25, 20., 3., .0) is None
  assert not view._driveways


def test_camera_stop_without_a_map_fallback(monkeypatch):
  from openpilot.starpilot.navigation.building_tiles import STOP_SIGN as MAP_STOP
  view, _ = _renderer_with_scene()
  calls = []
  monkeypatch.setattr(view, '_control_places', lambda *_: [(MAP_STOP, 16., -2.3, 1)])
  monkeypatch.setattr(view, '_post', lambda rect, pv, x, y, *_: calls.append((x, y)))
  pv = bem.view_params(RECT, view.config)
  for objects in ([], [Shown(STOP_SIGN, 19., 4.4, 1., False, score=.72)], []):
    calls.clear()
    view.objects.shown = objects
    view._traffic_controls(view.scene, RECT, pv)
    assert not calls
    view._object_markers(RECT, pv)
    assert calls == [(o.x, o.y) for o in objects]


def test_mapped_yield_still_draws(monkeypatch):
  from openpilot.starpilot.navigation.building_tiles import YIELD_SIGN
  view, _ = _renderer_with_scene()
  calls = []
  monkeypatch.setattr(view, '_control_places', lambda *_: [(YIELD_SIGN, 21., 4., 1)])
  monkeypatch.setattr(view, '_post', lambda rect, pv, x, y, *_: calls.append(x))
  view._traffic_controls(view.scene, RECT, bem.view_params(RECT, view.config))
  assert calls == [21.]


def test_twin_stop_signs_keep_one_post_on_each_side(monkeypatch):
  view, _ = _renderer_with_scene()
  calls = []
  monkeypatch.setattr(view, '_post', lambda rect, pv, x, y, *_: calls.append((x, y)))
  view.objects.shown = [Shown(STOP_SIGN, x, y, 1., False) for x, y in
                        ((10., 3.3), (9., -6.8), (16., 4.2), (14.6, -9.1), (35., 3.2))]
  view._object_markers(RECT, bem.view_params(RECT, view.config))
  assert sorted(calls) == [(14.6, -9.1), (16., 4.2), (35., 3.2)]


def test_parked_profile_reconnects_only_one_recent_car_outside_the_street():
  import numpy as np
  from dataclasses import replace
  view, car = _driveway_test()
  view._map_segments = np.array([[[-40., 0.], [110., 0.]]])
  outside = replace(car, y=12., ray=.6)
  assert view._profile_pose(car, 1., 7.) is None
  assert view._profile_pose(outside, 1., 7.) == pytest.approx((20., 12., math.pi / 2.))
  view.objects.shown = [replace(outside, track_id=4), replace(outside, track_id=5)]
  view._reconnect_profiles(1.2)
  assert set(view._profiles) == {3}
  view.objects.shown.pop()
  view._reconnect_profiles(1.3)
  assert set(view._profiles) == {4}
  view.objects.shown = [replace(outside, track_id=6, moving=True, vy=-3.)]
  view._reconnect_profiles(1.4)
  assert set(view._profiles) == {4}
  view.objects.shown = []
  assert view._object_car_poses(view.scene, SimpleNamespace(x_max=90), []) == []


def test_a_clipped_parked_car_cannot_pull_itself_back_to_the_bumper():
  from dataclasses import replace
  view, car = _driveway_test()
  car = replace(car, x=12., y=3.)
  for i in range(13):
    x = max(7., 12. - .8 * i)
    pose = view._curb_pose(replace(car, x=x), 1. + .1 * i, 8., (x, 3., 0.))
  assert pose == pytest.approx((2.4, 3., 0.))
  moving = replace(car, moving=True, vy=3.)
  assert view._curb_pose(moving, 2.3, 8., (8., 4., .1)) == (8., 4., .1)
  assert not view._curb_cars


def test_crossing_requires_a_unique_road_and_signed_transverse_motion():
  from dataclasses import replace
  view, car = _driveway_test()
  cross = replace(car, x=40., y=6., vy=10., crossing=1.)
  roads = [((42., -30.), (42., 30.))]
  original = (40., 6., 0.)
  assert view._cross_street(cross, roads, original) == pytest.approx((40.65, 6.0975, math.pi / 2.))
  assert view._cross_street(car, roads, original) == original
  assert view._cross_street(cross, roads + [((36., -20.), (36., 20.))], original) == original
  assert view._cross_street(cross, [((42., 12.), (42., 50.))], original) == original
  assert view._cross_street(replace(cross, vy=-10.), roads, original) == original


def test_a_single_parallel_car_is_not_evidence_of_opposing_traffic():
  import numpy as np
  from dataclasses import replace
  view, car = _driveway_test()
  roads = np.array([[[-14., 1.], [110., 1.]], [[-14., -11.], [110., -11.]]])
  assert view._divided_exit(roads[:1], 0., 0.) is None
  assert view._divided_exit(roads * [1., 2.], 0., 0.) is None
  view._divider = view._divided_exit(roads, 0., 0.)
  assert view._divider is not None
  far = replace(car, x=25., y=-8., ray=-.32)
  view.objects.shown = [far]
  assert view._opposite_pose(far, 25., -8., 0.) == (25., -8., 0.)
  view.objects.shown.append(replace(far, track_id=9, x=37.))
  assert view._opposite_pose(far, 25., -8., 0.) == pytest.approx((25., -9.1, math.pi))
  assert view._opposite_pose(car, 20., 3., 0.) == (20., 3., 0.)
  assert view._profile_pose(far, 1., 7.) is None


def test_repeated_display_frames_do_not_confirm_a_faint_car():
  from dataclasses import replace
  view, car = _driveway_test()
  weak = replace(car, x=60., score=.54)
  alpha = view._vehicle_opacity(weak, 1.)
  assert 0. < alpha < .2
  assert view._vehicle_opacity(replace(weak, unseen=.2), 1.2) == pytest.approx(alpha)
  assert view._vehicle_opacity(weak, 1.4) > alpha
  assert view._vehicle_opacity(replace(weak, crossing=1.), 1.5) == weak.alpha


def test_no_camera_swing_from_predicted_bend_at_a_stop(monkeypatch):
  view, _ = _driveway_test()
  view.scene.v_ego = 0.
  view.clock = lambda: 1.
  view._camera_time = .9
  view._camera_yaw = 0.
  monkeypatch.setattr(view, '_heading_at', lambda *args: .45)
  view._views(RECT, view.config)
  assert view._camera_yaw == 0.


def test_cross_street_reacquisition_needs_an_ending_and_unique_camera_bearing():
  import numpy as np
  from dataclasses import replace
  view, car = _driveway_test()
  roads = np.array([[[-20., -1.], [40., -1.]], [[40., -30.], [40., -1.]], [[40., -1.], [40., 32.]]])
  view._map_segments = roads
  assert view._street_end(roads.tolist()) == 40.
  assert view._street_end(roads[:2].tolist()) is None
  assert view._street_end(roads.tolist() + [((40., -1.), (90., 6.))]) is None
  far = replace(car, x=52., y=2., ray=.04)
  side = replace(car, x=52., y=10., track_id=5, ray=.19)
  view.objects.shown = [far, side]
  first = view._end_poses(1.)
  assert set(first) == {3, 5}
  view.objects.shown = [replace(far, x=44., y=1.7, track_id=9), replace(far, unseen=.4), side]
  second = view._end_poses(1.2)
  assert second[3] is None and abs(second[9][0] - first[3][0]) <= .41
  assert second[5] == first[5]
  view.objects.shown = [replace(far, crossing=1., moving=True, vy=7.), replace(side, vy=-5., moving=True)]
  assert not view._end_poses(1.4)
  view._map_locked = False
  view.objects.shown = [far]
  assert not view._end_poses(1.6) and not view._end_cars


def test_parked_distance_fade_ignores_intermittent_motion():
  from dataclasses import replace
  view, car = _driveway_test()
  view._street_span = 10.
  for i, vx in enumerate([0., 5., -3., 0., 8., 4., -1., 0.]):
    noisy = replace(car, moving=abs(vx) > 2., vx=vx)
    assert view._parking_alpha(noisy, i * .2, 60. - i, 2., 0., 8.) == 0.
  assert 0. < view._parking_alpha(car, 1.6, 40., 3., 0., 8.) < .5
  assert view._parking_alpha(car, 1.7, 46., 3., 0., 8.) > .15
  assert view._parking_alpha(car, 1.8, 40., 3., 0., 8.) < .6


def test_parked_fade_exempts_confirmed_traffic_and_unplaced_map():
  from dataclasses import replace
  import math
  view, car = _driveway_test()
  def level(o, t=0., h=0., v=8.):
    return view._parking_alpha(o, t, 55., 3., h, v)
  assert level(car) == 1.
  view._street_span = 10.
  assert level(car) == 0.
  assert level(replace(car, crossing=1.)) == 1.
  assert level(car, h=math.pi) == 1.
  assert level(car, v=18.) == 1.
  view._lead_cars.add(car.track_id)
  assert level(car) == 1.
  view._lead_cars.clear()
  view._map_locked = False
  assert level(car) == 1.
  view._map_locked = True
  moving = replace(car, moving=True, vx=6.)
  assert [level(moving, .2 * i) for i in range(1, 8)][-1] == 1.


def test_measured_parking_width_requires_an_unambiguous_street():
  import numpy as np
  from types import SimpleNamespace
  view, _ = _driveway_test()
  view._map_segments = np.array([[[-30., -1.], [60., -1.]]])
  scene = SimpleNamespace(edges=[np.full(3, -6.), np.full(3, 4.)], edge_stds=[.7, .8], valid=True, grid=np.array([0., 12., 24.]),
                          v_ego=9., draw_distance=42., edge_ystds=[], lanes=[], lane_probs=[])
  view._street_span = view._measured_street(scene)
  assert view._street_span == 10. and len(view._road_pair(scene)) == 2
  scene.edge_stds[0] = 2.
  assert view._measured_street(scene) is None
  scene.edge_stds[0] = .7
  scene.edges[1][1] = 12.
  assert view._measured_street(scene) is None
  scene.edges[1][1] = 4.
  view._map_segments = np.repeat(view._map_segments, 2, axis=0)
  assert view._measured_street(scene) is None


def test_parked_fade_leaves_parallel_traffic_and_turning_car_visible():
  from dataclasses import replace
  view, car = _driveway_test()
  view._street_span = 10.
  for i in range(12):
    o = replace(car, moving=True, vx=13., score=.57)
    assert view._parking_alpha(o, i * .1, 54., 3.7, 0., 12.) == 1.
    turning = replace(car, track_id=4, moving=True, vx=6., vy=-1.8, score=.62)
    assert view._parking_alpha(turning, i * .1, 58., -8., -.2, 9.) == 1.


def test_parked_curb_uses_bounded_bearing_correction_only_on_supported_street():
  from types import SimpleNamespace
  from dataclasses import replace
  view, car = _driveway_test()
  view.scene = SimpleNamespace(valid=True, edges=[[-6., -6.], [4., 4.]], grid=[0., 60.], edge_stds=[.5, .6])
  near = replace(car, ray=.055, y=2.2)
  assert view._curb_measurement(near, 40., 2.2) == (40., 2.2)
  view._street_span = 10.
  x, y = view._curb_measurement(near, 40., 2.2)
  assert 40. < x <= 45.61 and 2.2 < y < 3.
  assert view._curb_measurement(near, 12., 2.2)[0] == 12.
  assert view._curb_measurement(near, 40., 3.3)[1] == 3.3
  assert view._curb_measurement(replace(near, ray=-.1), 40., 3.3) == (40., 3.3)
  view.scene.edge_stds[1] = 2.
  assert view._curb_measurement(near, 40., 2.2) == (40., 2.2)


def test_camera_fill_and_lines_end_at_t_without_a_vehicle_track():
  import numpy as np
  view, _ = _driveway_test()
  assert view._road_handoff(190., .75) == (7.5, 4. / 7.5)
  assert view._road_handoff(6., .5) == (6., .5)
  view._map_segments = np.array([[[-60., -1.], [95., -1.]], [[95., -1.], [94., -54.]], [[95., -1.], [97., 70.]]])
  assert view._road_handoff(190., .75)[0] == 92.5
  assert view._street_end(view._map_segments.tolist()) is None
  view._map_vis = .4
  assert view._road_handoff(190., .75) == (190., .75)
  view._map_vis = 1.
  view._map_locked = False
  assert view._road_handoff(190., .75) == (190., .75)


def test_camera_road_remains_open_for_through_and_one_sided_streets():
  import numpy as np
  view, _ = _driveway_test()
  view._map_segments = np.array([[[-35., 0.], [31., 0.]], [[31., 0.], [32., 28.]]])
  assert view._road_handoff(190., .75) == (190., .75)
  view._map_segments = np.concatenate((view._map_segments, [[[31., 0.], [31., -38.]], [[31., 0.], [77., 3.]]]))
  assert view._road_handoff(190., .75) == (190., .75)


def test_t_junction_caps_the_cpu_road_builder_without_a_detected_car(monkeypatch):
  from types import SimpleNamespace
  view, _ = _driveway_test()
  limits = []
  monkeypatch.setattr(view, '_build_road', lambda scene, ref, end, share: limits.append((end, share)))
  monkeypatch.setattr(view, '_with_map', lambda s: s)
  view._road_draw(view.scene, SimpleNamespace(key=123))
  assert limits and limits[-1][0] == 7.5


def test_left_exit_uses_two_matching_carriageways_and_consistent_path():
  from types import SimpleNamespace
  import numpy as np
  view, _ = _driveway_test()
  scene = SimpleNamespace(v_ego=7., grid=np.array([0., 18., 24., 30.]), path=np.array([0., -9., -12., -15.]))
  roads = np.array([[[0., 0.], [120., -60.]], [[-5., -10.], [115., -70.]]])
  fit = view._left_exit_fit(scene, roads)
  assert fit is not None and 1.5 < fit[0] < 2.5 and abs(fit[1]) < .01
  assert view._left_exit_fit(scene, roads[:1]) is None
  scene.path[2] = -6.
  assert view._left_exit_fit(scene, roads) is None
  scene.path = -scene.path
  assert view._left_exit_fit(scene, roads) is None


def test_road_surface_fades_through_brief_edge_confidence_loss():
  import numpy as np
  from types import SimpleNamespace
  view, _ = _driveway_test()
  s = SimpleNamespace(valid=True, v_ego=6., edges=[np.full(2,-5.), np.full(2,4.)], edge_stds=[.5,.55], grid=[0.,20.])
  view.clock = lambda: t
  levels = []
  for i in range(44):
    t = i / 20.
    if i >= 13:
      s.edge_stds = [.7, .8]
    if i == 16:
      s.edge_stds = [.5, .5]
    view._update_fill(s)
    levels.append(view._fill_amount)
  assert levels[12] == levels[18] == 1. and levels[-1] == 0.
  assert max(abs(a - b) for a,b in zip(levels, levels[1:])) < .1


def test_new_driveway_at_turn_uses_road_normal_and_never_captures_crossing():
  from dataclasses import replace
  import math
  import numpy as np
  view, car = _driveway_test()
  view._map_segments = np.array([[[-50., -16.], [100., 32.]]])
  view._turn_hold_until = 1.5
  street = math.atan(.32)
  parked = replace(car, x=40., y=2., moving=True, vx=4., vy=-2.)
  pose = view._profile_pose(parked, 1., 6.)
  assert pose is not None and abs(math.cos(pose[2] - street)) < .01
  coast = view._profile_pose(replace(parked, x=30., y=6., unseen=.15), 1.15, 6.)
  assert coast == pytest.approx(pose)
  assert view._profile_pose(replace(parked, crossing=1.), 1.2, 6.) is None
  assert view._profile_pose(replace(parked, track_id=5, y=12.), 1.25, 6.) is None
  view._map_segments = np.array([[[-50., -16.], [100., 32.]], [[40., -28.], [40., 18.]]])
  assert view._profile_pose(parked, 1.3, 6.) is None


@pytest.mark.parametrize('dt', [.05, .1, .15])
def test_near_pass_does_not_rotate_through_the_lane_on_small_range_reversal(dt):
  view, _ = _renderer_with_scene()
  view.gpu_render = False
  view.clock = lambda: now
  scene = SimpleNamespace(v_ego=11., braking=False, hard_brake=False)
  for i in range(int(1.6 / dt)):
    now = i * dt
    vx = -7. if i == 0 else 3.6
    obj = Shown(VEHICLE, 14. - now * 10., -3., 1., True, track_id=9, score=.92, vx=vx, vy=.45)
    _, _, heading = view._vehicle_pose(scene, obj, obj.x, obj.y, -.05)
    assert math.cos(heading) < -.92


def test_side_facing_keeps_axis_during_velocity_noise_but_releases_on_motion_or_gap():
  view, _ = _renderer_with_scene()
  def angle(t, direction, vy):
    o = Shown(VEHICLE, 25., 5., 1., False, track_id=7, score=.88, side=True, vy=vy)
    return math.sin(view._stable_facing(o, t, o.x, o.y, direction * math.pi / 2))
  assert angle(0., -1., -.7) < -.9
  assert angle(.1, 1., .5) < -.9
  assert angle(.2, 1., 6.) > .9
  assert angle(.7, -1., -.5) < -.9


def test_stall_coasts_with_ego_then_releases_for_traffic():
  from dataclasses import replace
  view = _parking_test()
  pose = (6., -5., 1.57)
  view._keep_stalls(view.scene, 2., {1: pose})
  assert view._keep_stalls(view.scene, 2.1, {})[1] == pytest.approx((5.75, -5., 1.57))
  view.objects.shown[0] = replace(view.objects.shown[0], moving=True, vx=5., score=.92)
  assert view._keep_stalls(view.scene, 2.2, {}) == {}
  stale = replace(view.objects.shown[0], unseen=2.1)
  assert view._lot_visibility(stale, 3., 5.) == 0.
  assert view._lot_visibility(replace(stale, crossing=1.), 3., 5.) == 1.
  view._lead_cars.add(1)
  assert view._lot_visibility(stale, 3., 5.) == 1.
  view._lead_cars.clear()
  assert view._lot_visibility(stale, 6., 5.) == 1.


def test_entry_row_needs_a_unique_mapped_aisle_and_neighbours():
  import numpy as np
  from types import SimpleNamespace
  view = _parking_test()
  view.gpu_render = False
  view._map_locked = True
  view._map_vis = 1.
  view.scene.steering_deg = -90.
  minor = np.array([[[-6., 0.], [23., 0.]]])
  draw = SimpleNamespace(minor=minor)
  view._map_placed = [(SimpleNamespace(drawn=draw), (0., 0., 0.))]
  assert set(view._entry_row(view.scene, 2., {})) == {1, 2, 3, 4, 5}
  draw.minor = np.concatenate([minor, minor + [0., 2.]])
  assert not view._entry_row(view.scene, 3., {})
  draw.minor = minor
  view.objects.shown = view.objects.shown[:1] + view.objects.shown[-1:]
  assert not view._entry_row(view.scene, 4., {})


def test_a_divided_road_does_not_swap_sides_when_gps_crosses_the_median():
  import numpy as np
  view, _ = _renderer_with_scene()
  lines = np.array([[[-30., -6.], [90., -6.]], [[-30., 7.], [90., 7.]]])
  match = view._parallel_match
  assert match(lines, (-6., 0.), 12., 1.5, 0., (-5.5, 0.)) == (7., 0.)
  assert match(lines, (-6., 0.), 12., 1.5, 0., (0., 0.)) == (-6., 0.)
  assert match(lines[:1], (-6., 0.), 12., 1.5, 0., (-5.5, 0.)) == (-6., 0.)
  fork = np.concatenate([lines, lines[1:] + [0., 1.]])
  assert match(fork, (-6., 0.), 12., 1.5, 0., (-5.5, 0.)) == (-6., 0.)


def test_crossing_body_keeps_vision_range_and_never_replaces_a_braking_or_radar_lead():
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, radar = _renderer_with_scene()
  view._map_locked = True
  view._map_vis = 1.
  view.scene.v_ego = 2.6
  view.scene.hard_brake = False
  radar.leadOne.radar = False
  radar.leadOne.radarTrackId = -1
  radar.leadOne.dRel = 10.
  radar.leadOne.vRel = -.5
  def hint():
    return view._unconfirmed_at_junction(view.scene, [(lead, (13.8, 0., 0.))])
  lead = ber.scene_leads(radar, None)[0]
  car = Shown(VEHICLE, 12., .5, 1., True, crossing=-1., track_id=12, score=.9, vy=-10.)
  view.objects.shown = [car]
  assert hint() is lead
  for other in [replace(car, unseen=.4), replace(car, vy=0.), replace(car, crossing=0.)]:
    view.objects.shown = [other]
    assert hint() is None
  view.objects.shown = [car, replace(car, track_id=13, crossing=0.)]
  assert hint() is None
  view.objects.shown = [car]
  lead.braking = True
  assert hint() is None
  radar.leadOne.radar = True
  radar.leadOne.radarTrackId = 102
  lead = ber.scene_leads(radar, None)[0]
  assert not lead.vision_only and hint() is None


def test_setback_requires_stationary_profile_and_an_independent_clear_edge():
  from dataclasses import replace
  view = _parking_test()
  s = view.scene
  s.edge_stds = [.4, .4]
  s.steering_deg = 0.
  s.draw_distance = 65.
  view._map_locked = True
  view._map_vis = 1.
  car = replace(view.objects.shown[0], x=20., y=-11., track_id=42)
  def hidden(obj):
    return view._set_back(s, obj, obj.x, obj.y)
  assert not hidden(car)
  view._profiles[42] = ()
  assert hidden(car) and hidden(replace(car, y=11.))
  for obj in [replace(car, y=-4.), replace(car, y=-7.2), replace(car, moving=True), replace(car, crossing=1.),
              replace(car, vy=1.2), replace(car, vx=3.)]:
    assert not hidden(obj)
  view._curb_cars[42] = ()
  assert not hidden(car)
  view._curb_cars.clear()
  view._lead_cars.add(42)
  assert not hidden(car)
  view._lead_cars.clear()
  view._divider = (0., 0., -14., 0., 0., 80.)
  assert not hidden(car)
  view._divider = None
  s.edge_stds[0] = 1.4
  assert not hidden(car)
  s.edge_stds[0] = .3
  view._car_visibility[42] = (0., 0., 1.)
  assert not hidden(car)


@pytest.mark.parametrize('side', [-1., 1.])
def test_lost_vehicle_beside_ego_preserves_the_side_of_the_pass(side):
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer as Renderer
  coast = Renderer._coasting_clearance
  car = Shown(VEHICLE, 1., side * 1.35, 1., True, unseen=1.)
  assert coast(car, .1, car.y, 0.) == pytest.approx((side * 1.9, 1.))
  assert coast(car, .1, side * .1, 0.) == pytest.approx((side * .1, 0.))
  for unchanged in (replace(car, unseen=.1), replace(car, crossing=1.), replace(car, side=True)):
    assert coast(unchanged, .1, car.y, 0.) == (car.y, 1.)
  assert coast(car, 12., car.y, 0.) == (car.y, 1.)
  assert coast(car, .1, car.y, math.pi / 2.) == (car.y, 1.)
  assert coast(car, .1, side * 3.5, 0.) == (side * 3.5, 1.)


def test_approaching_signed_t_requires_two_sides_far_vehicle_and_weak_vision_lead():
  import numpy as np
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view = _parking_test()
  view._map_locked, view._map_vis, view._map_shift = True, 1., (0., 0.)
  view._lead_cars.clear()
  scene = SimpleNamespace(hard_brake=False, v_ego=6.)
  view._map_segments = np.array([[[-15., 0.], [24., 0.]], [[24., -18.], [24., 16.]]])
  left = Shown(STOP_SIGN, 12., -6., 1., False, unseen=.5)
  right = replace(left, y=4.)
  far = Shown(VEHICLE, 36., -1., 1., False, score=.78, unseen=.2)
  lead = ber.BirdsEyeLead(16., .8, -4.3, vision_only=True, model_probability=.53)
  def hint(current, shown):
    view.objects.shown = shown
    return view._unconfirmed_at_junction(scene, [(current, (20., .8, 0.))])
  shown = [left, right, far]
  assert hint(lead, shown) is lead
  for other in (replace(lead, vision_only=False), replace(lead, braking=True), replace(lead, model_probability=.9),
                replace(lead, v_rel=0.)):
    assert hint(other, shown) is None
  for incomplete in ([left, right], [left, left, far], [right, far], [left, right, replace(far, unseen=.5)],
                     [left, right, replace(far, crossing=1.)], [*shown, replace(far, x=16.)]):
    assert hint(lead, incomplete) is None
  scene.hard_brake = True
  assert hint(lead, shown) is None
  scene.hard_brake = False
  view._map_segments = np.concatenate([view._map_segments, [[[24., 0.], [50., .1]]]])
  assert hint(lead, shown) is None


def test_crossing_profiles_never_replace_a_braking_ambiguous_or_moving_lead():
  from dataclasses import replace
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  lead = ber.BirdsEyeLead(16., 1., -.2)
  a = Shown(VEHICLE, 17., 2., 1., True, crossing=-1, track_id=-1, score=.8, vy=-1.)
  scene = SimpleNamespace(hard_brake=False, v_ego=.3)
  match = ber.BirdsEyeRenderer._crossing_lead
  assert match(scene, lead, [a]) is a
  assert match(scene, lead, [a, replace(a, track_id=-2)]) is None
  for other in (replace(lead, braking=True), replace(lead, v_rel=5.), replace(lead, d_rel=7.), replace(lead, y=-3.)):
    assert match(scene, other, [a]) is None
  for weak in (replace(a, unseen=.7), replace(a, score=.45), replace(a, vy=8.)):
    assert match(scene, lead, [weak]) is None
  scene.hard_brake = True
  assert match(scene, lead, [a]) is None


def test_transverse_heading_requires_nearby_consistent_aligned_map_geometry():
  import numpy as np
  view = _parking_test()
  view._map_locked, view._map_vis, view._map_shift = True, 1., (0., 0.)
  view._map_segments = np.array([[[8., -20.], [20., 20.]], [[40., -20.], [28., 20.]]])
  assert math.isclose(view._crossing_angle(15., 0., 1.), math.pi / 2 - math.atan(.3))
  view._map_segments[1, :, 0] -= 18.
  assert view._crossing_angle(15., 0., 1.) == math.pi / 2
  view._map_locked = False
  assert view._crossing_angle(15., 0., -1.) == -math.pi / 2


def test_stationary_broadside_cannot_flip_from_a_brief_crossing_estimate():
  from dataclasses import replace
  view = _parking_test()
  view._body_angles = {}
  car = Shown(VEHICLE, 20., -6., 1., False, side=True, track_id=4)
  angle = math.pi / 2
  assert view._stable_facing(car, 10., car.x, car.y, angle) == angle
  confused = replace(car, crossing=-1., vy=-2.27)
  assert view._stable_facing(confused, 10.05, car.x, car.y, -angle) == angle
  moving = replace(confused, side=False, moving=True, vy=-6.)
  assert view._stable_facing(moving, 10.1, car.x, car.y, -angle) == -angle


@pytest.mark.parametrize('dt', [.05, .1, .15])
def test_weak_reversal_requires_new_motion_evidence(dt):
  from dataclasses import replace
  view, _ = _renderer_with_scene()
  view.clock = lambda: now
  scene = SimpleNamespace(v_ego=7., braking=False, hard_brake=False)
  view._turn_hold_until = .27
  car = Shown(VEHICLE, 20., 9., 1., True, track_id=8, score=.83, vx=-3.4, vy=.3)
  for i in range(round(.6 / dt) + 1):
    now = i * dt
    o = replace(car, unseen=now, x=20. - 10.*now)
    assert math.cos(view._vehicle_pose(scene, o, o.x, o.y, 0.)[2]) > .9
  now += dt
  o = replace(car, x=13., vx=-8.)
  assert math.cos(view._vehicle_pose(scene, o, o.x, o.y, 0.)[2]) < -.9


def test_profile_gap_expires_without_refresh_and_yields_to_motion():
  from dataclasses import replace
  view, _ = _renderer_with_scene()
  car = Shown(VEHICLE, 20., 6., 1., True, track_id=7, score=.91, vx=3.4, vy=.2, ray=.3)
  view._body_angles[7] = 0., 21., 6.2, math.pi / 2
  assert view._brief_profile(car, .05)
  assert view._brief_profile(car, .2)
  assert not view._brief_profile(car, .26)
  for change in (dict(vx=6.), dict(vy=-4.), dict(crossing=1.), dict(y=2.), dict(x=25.), dict(track_id=8), dict(score=.65), dict(ray=.6)):
    assert not view._brief_profile(replace(car, **change), .1)


def test_turn_coasting_keeps_profile_until_new_observation():
  from dataclasses import replace
  view, _ = _renderer_with_scene()
  view._body_angles[5] = 0., 46.1, -5.57, 1.37
  o = Shown(VEHICLE, 45.92, -4.53, 1., False, track_id=5, unseen=.20)
  assert view._brief_profile(o, .05)
  assert view._brief_profile(replace(o, y=-3.5, unseen=.25), .1)
  for fields in [dict(unseen=0.), dict(unseen=.3), dict(track_id=9), dict(crossing=1.), dict(y=2.), dict(x=20.)]:
    assert not view._brief_profile(replace(o, **fields), .05)


def test_stationary_profile_keeps_centre_only_for_same_observation_through_turn():
  from dataclasses import replace
  view, _ = _renderer_with_scene()
  car = Shown(VEHICLE, 46., -5.6, 1., False, side=True, track_id=5, unseen=.15)
  assert not view._coasting_profile(car, 1.15)
  view._stable_facing(car, 1.15, car.x, car.y, 1.37)
  for i in range(1, 9):
    o = replace(car, side=False, unseen=.15 + .05 * i, y=car.y + i)
    assert view._coasting_profile(o, 1.15 + .05 * i)
  for change in (dict(unseen=.3), dict(unseen=0.), dict(moving=True), dict(crossing=1.), dict(x=12.), dict(track_id=6)):
    assert not view._coasting_profile(replace(replace(o, unseen=.60), **change), 1.60)
  assert not view._coasting_profile(replace(o, unseen=.66), 1.66)
  view._lead_cars.add(5)
  assert not view._coasting_profile(replace(o, unseen=.60), 1.60)


@pytest.mark.parametrize('side', [-1, 1])
def test_opposing_profile_in_a_separate_lane_is_not_the_lead(side):
  view, _ = _renderer_with_scene()
  pv = bem.view_params(RECT, view.config)
  view.objects.shown = [Shown(VEHICLE, 13., 3., 1., True, track_id=-7, crossing=side, score=.89, vy=side * 13.)]
  def placed(x, angle):
    return view._object_car_poses(view.scene, pv, [(object(), (x, 3., angle))])
  assert placed(18.3, -side * math.pi / 2)
  assert not placed(18.3, side * math.pi / 2)
  assert not placed(18.3, 0.)
  assert not placed(14., -side * math.pi / 2)


@pytest.mark.parametrize("reason", ["fallback", "dead", "invalid", "previous", "unknown"])
def test_detector_session_ends_without_removing_radar(reason):
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _SM, _model
  view, radar = _renderer_with_scene()
  layer, reader, t = _layer()
  view.objects = layer
  view.clock = lambda: t[0]
  def poll(i, status=None):
    t[0] = i * .1
    model = _model()
    if status != "unknown":
      model.big = status != "fallback"
    sm = _SM({"modelV2": model, "radarState": radar, "carState": SimpleNamespace(steeringAngleDeg=0., leftBlinker=False, rightBlinker=False)},
             frame=i, updated=True)
    if status == "dead":
      sm.alive = {"modelV2": False}
    elif status == "invalid":
      sm.valid["modelV2"] = False
    elif status == "previous":
      sm.recv_frame["modelV2"] = 0
    view.poll(sm, started_frame=1)
    assert any(lead.radar for lead in view.scene.leads)
  def packet(i, age=0.):
    reader.frame = Frame(i*100000000, i, False, (Seen(VEHICLE, .95, 20., 3.5),), age)
  for i in (1, 2):
    packet(i)
    poll(i)
  assert layer.shown and not layer.failed
  view._parked_bodies[1] = object()
  view._lead_matches[1] = object()
  poll(3, reason)
  assert not layer.shown and not layer.memory.objects and not layer.cross_traffic.live
  assert not view._lead_matches and not view._parked_bodies and layer.sample[0] is None
  if reason == "fallback":
    assert view.scene.valid
  poll(4)
  assert layer.sample[0] is None and not layer.shown
  packet(5, .2)
  poll(5)
  assert layer.sample[0] is None and not layer.memory.objects
  for i in (6, 7):
    packet(i)
    poll(i)
  assert layer.shown and not layer.failed


def test_detector_stats_follow_the_latest_frame():
  layer, reader, t = _layer()
  assert layer.stats is None
  stats = {"src": "gpu", "fps": 9.0, "n": 1, "why": "", "run": 22.0}
  reader.frame = Frame(0, 1, False, (), stats=stats)
  layer.update(10.0, True)
  assert layer.stats == stats
  reader.frame = None
  layer.update(10.0, True)
  assert layer.stats is None
  reader.frame = Frame(0, 2, False, (), stats=stats)
  layer.update(10.0, False)
  assert layer.stats is None


def test_detector_stats_are_drawn_in_a_corner_and_only_when_present():
  drawn = []
  renderer, _ = _renderer_with_scene()
  renderer.text = SimpleNamespace(measure=lambda text, size: (len(text) * size * .5, size),
                                  draw=lambda text, size, x, y, color: drawn.append((text, x, y)))
  renderer._detector_stats(RECT)
  assert not drawn
  renderer.objects.stats = {"src": "phone", "fps": 12.0, "n": 2, "why": "", "rtt": 20.0, "lost": 0, "rep": 10}
  renderer._detector_stats(RECT)
  texts = [text for text, _, _ in drawn]
  assert "Detector: Phone  12 fps  2 seen" in texts and any("Round trip 20 ms" in text for text in texts)
  assert all(x < RECT.x + RECT.width / 2 and y < RECT.y + RECT.height / 2 for _, x, y in drawn)


def test_final_faded_bodies_do_not_cover_fresh_cars_leads_or_ego():
  view, _ = _renderer_with_scene()
  fresh = (1., (12., 3.5, 0.))
  distant = (1., (32., 0., 0.))
  fading = (.5, (13., 4., math.pi / 2))
  edge = (.8, (12., 6., 0.))
  cars = [fading, distant, edge, fresh, (1., (1., 0., 0.)), (1., (21., 1., 0.))]
  assert view._separate_bodies(cars, [(20., 0., 0.)]) == [distant, fresh, edge]


def test_long_range_return_on_lead_ray_does_not_hide_adjacent_or_opposing_traffic():
  from dataclasses import replace
  view, _ = _renderer_with_scene()
  lead = (33., .1, 0.)
  same = Shown(VEHICLE, 43., .1, 1., True, track_id=4, ray=.003, vx=20.)
  assert view._behind_lead(same, lead)
  for other in (replace(same, y=3.5), replace(same, x=60.), replace(same, vx=-10.),
                replace(same, ray=.05), replace(same, x=18.)):
    assert not view._behind_lead(other, lead)


def test_outer_fill_eases_only_while_inner_lane_is_reliable():
  import numpy as np
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.v_ego = 25.
  scene.lanes = [np.full_like(scene.grid, y) for y in (-5.4, -1.8, 1.8, 5.4)]
  scene.lane_probs = np.array([.9, .9, .9, .9])
  scene.edges = []
  view.clock = lambda: 10.
  assert view._outer_lane_fill(scene) == (1., 1.)
  scene.lane_probs[3] = .05
  view.clock = lambda: 10.1
  view._outer_fill = view._outer_lane_fill(scene)
  assert 4.5 < view._road_pair(scene)[1][0][0] < 5.4
  assert scene.lane_probs[3] == .05
  scene.lane_probs[1] = .1
  assert view._outer_lane_fill(scene) is None
  scene.lane_probs[1] = .9
  assert view._outer_lane_fill(scene) == (1., 0.)
  view._map_vis = 1.
  assert view._outer_lane_fill(scene) is None


def test_a_pacing_car_supports_fill_only_with_room_beyond_the_line():
  import numpy as np
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.v_ego = 27.
  scene.lanes = [np.full_like(scene.grid, y) for y in (-5.4, -1.8, 1.8, 5.4)]
  scene.edges = [np.full_like(scene.grid, y) for y in (-7., 7.)]
  scene.lane_probs = np.array([0., .9, .9, 0.])
  view.objects.shown = [Shown(VEHICLE, 14., 3.6, 1., True, score=.95, vx=27.)]
  assert view._outer_lane_fill(scene) == (0., 1.)
  view._eased.clear()
  scene.edges[1][:] = 2.4
  assert view._outer_lane_fill(scene) == (0., 0.)
  scene.v_ego = 10.
  assert view._outer_lane_fill(scene) is None


def test_stopped_broadside_requires_distinct_recent_camera_frames():
  from openpilot.starpilot.render_objects.channel import Silhouette
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeLead
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.v_ego = 0.
  lead = BirdsEyeLead(10., 1.8, 0.)
  side = Silhouette(.95, 12., 1.7, 800., 450., 420., 150.)

  def sample(t, boxes=(side,)):
    view.objects.sample = Frame(round(t * 1e9), round(t * 10), False, (), profiles=boxes), t
    return view._stopped_side(scene, lead, t + .05)

  assert sample(1.) is None and sample(1.) is None and sample(1.1) is None
  assert sample(1.2) == pytest.approx((12.45, 1.8, -math.pi / 2))
  assert sample(1.3, ()) is not None
  assert sample(1.4, (side, side)) is None
  assert sample(1.5) is None and sample(1.6) is None
  scene.v_ego = 2.
  assert sample(1.7) is None
  scene.v_ego = 0.
  assert sample(1.8) is None
  assert sample(2.5, ()) is None


def test_cached_road_skips_map_projection_but_rebuilds_for_moving_tiles(monkeypatch):
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.lane_probs[:] = .95
  view._map_locked = True
  view._map_vis = 1.
  view._map_placed = [(object(), (10., 0., 0.))]
  t = [1.]
  view.clock = lambda: t[0]
  calls = []
  def project(source):
    calls.append(t[0])
    view._fuse_amount = .7
    return source
  monkeypatch.setattr(view, '_with_map', project)
  ref = view._reference(RECT.height, view.config.x_max)
  view._road_draw(scene, ref)
  view._fuse_amount = 0.
  t[0] += .05
  view._road_draw(scene, ref)
  assert len(calls) == 1 and view._fuse_amount == .7
  t[0] += .21
  view._road_draw(scene, ref)
  assert len(calls) == 2
  view._map_vis = 0.
  view._road_draw(scene, ref)
  assert len(calls) == 3


def test_motorway_surface_needs_parallel_edge_and_sustained_moving_vehicle():
  import numpy as np
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.v_ego = 28.
  scene.lanes = [np.full_like(scene.grid, y) for y in (-5.4, -1.8, 1.8, 5.4)]
  scene.lane_probs = np.ones(4)
  scene.edges = [np.full_like(scene.grid, y) for y in (-9., 12.)]
  scene.edge_stds = [1., 3.]
  view._map_locked, view._map_vis = True, 1.
  view.objects.shown = [Shown(VEHICLE, 26., 9.4, 1., True, score=.9, vx=28.)]
  t = [1.]
  view.clock = lambda: t[0]
  def sample():
    t[0] += .05
    view._traffic_widths = view._traffic_width(scene)
    return view._traffic_widths
  assert all(sample() == (0., 0.) for _ in range(4))
  for _ in range(45):
    left, right = sample()
  assert left == 0. and 6. <= right <= 6.7
  assert view._road_pair(scene)[1][0][0] > 11.
  assert scene.lanes[-1][0] == pytest.approx(5.4)
  scene.lane_probs[-1] = .05
  assert all(sample()[1] > 6. for _ in range(60))
  for _ in range(120):
    sample()
  assert sample() == (0., 0.)
  scene.lane_probs[-1] = .9
  for _ in range(45):
    sample()
  view.objects.shown = []
  assert all(sample()[1] > 6. for _ in range(70))
  scene.edges[1][:] = 6.
  assert view._road_pair(scene)[1][0][0] <= 6.
  for _ in range(130):
    sample()
  assert sample() == (0., 0.)
  view.objects.shown = [Shown(VEHICLE, 26., 9.4, 1., True, score=.9, vx=28.)]
  scene.edges[1][:] = 6.
  assert all(sample() == (0., 0.) for _ in range(45))


def test_offset_queue_needs_two_cars_and_a_cross_street():
  view, segments = _stopped_queues()
  scene = view.scene
  scene.edges = [scene.grid * 0. - 3., scene.grid * 0. + 7.5]
  assert view._offset_queue(scene, segments) is None
  view.objects.shown.append(Shown(VEHICLE, 8., 5.8, 1., False, score=.9, track_id=3))
  assert view._offset_queue(scene, segments[:1]) is None
  fit, _, centre, half, joint, _ = view._offset_queue(scene, segments)
  assert fit == view._map_shift and 18. < joint < 22.
  assert centre - half == pytest.approx(-3.)
  assert centre + half == pytest.approx(7.5)


def test_divider_needs_sustained_oncoming_traffic_and_follows_approach():
  view, segments = _stopped_queues()
  scene = view.scene
  scene.edges = [scene.grid * 0. - 3., scene.grid * 0. + 7.5]
  view.objects.shown.append(Shown(VEHICLE, 8., 5.8, 1., False, score=.9, track_id=3))
  t = [0.]
  view.clock = lambda: t[0]
  def step():
    t[0] += .1
    view._queue_alignment(scene, segments, .1, False, True, (0., 0.))
  for _ in range(17):
    step()
  assert view._approach.asymmetric and view._approach.opacity == 1.
  assert not view._opposing_surface(*view._approach_strip())
  view.objects.shown.append(Shown(VEHICLE, 14., -7., 1., True, score=.85, vx=-8., track_id=4))
  step()
  assert not view._opposing_surface(*view._approach_strip())
  for _ in range(10):
    step()
  assert view._approach.opposing_alpha == 1.
  assert len(view._opposing_surface(*view._approach_strip())) == 3
  car = Shown(VEHICLE, 4.5, -7.3, 1., True, score=.73, vx=1.9, vy=-3.3, ray=-1.19, track_id=5)
  pose = (6.8, -7.3, 0.)
  assert view._island_pose(scene, car, t[0], *pose) == (6.8, -7.3, math.pi)
  nearer = Shown(VEHICLE, 5., -7.6, 1., True, score=.74, vx=1.5, vy=-3., ray=-1.3, track_id=5)
  x, y, h = view._island_pose(scene, nearer, t[0] + .1, 7.4, -7.6, 0.)
  assert 6. < x < 6.8 and -7.41 < y < -7.3 and h == math.pi
  assert view._island_pose(scene, car, t[0] + 3., *pose) == pose
  assert view._island_pose(scene, car, t[0], 6.8, -3., 0.) == (6.8, -3., 0.)
  scene.v_ego = 3.
  assert view._island_pose(scene, car, t[0], *pose) == pose
  scene.v_ego = 0.
  view._map_locked = False
  step()
  assert view._approach is None


@pytest.mark.parametrize("vx,offset,angle,reset", [
  (-4.8, 5.1, 3.34, True),
  (-4.8, 5.1, -3.0, True),
  (-4.8, 1., 3.34, False),
  (-4.8, 5.1, .7, False),
  (1., 5.1, 3.34, False),
])
def test_lead_rejects_opposing_pose_at_another_range(vx, offset, angle, reset):
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import LEAD_LENGTH
  view, _ = _renderer_with_scene()
  view.clock = lambda: 1.
  scene = SimpleNamespace(v_ego=.85, braking=False, hard_brake=False)
  car = Shown(VEHICLE, 17.5 - offset, -.6, 1., True, track_id=76, score=.94, vx=vx, vy=-3.)
  view._vehicle_history[76] = (.875, 14.44, angle)
  x, _, heading = view._vehicle_pose(scene, car, 17.5, -.16, .01, lead=True)
  if reset:
    assert (x, heading) == pytest.approx((17.5 + LEAD_LENGTH / 2, .01))
  else:
    assert abs(heading - angle) <= .276


@pytest.mark.parametrize('side', [-1., 1.])
@pytest.mark.parametrize('age,offset,speed,match', [
  (.05, 1.605, 1., True),
  (.15, 1.605, 1., False),
  (.05, 1.8, 1., False),
  (.05, 1.605, 25., False),
])
def test_slow_lead_release_margin_expires(side, age, offset, speed, match):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  view.scene.v_ego = speed
  view.scene.leads = [ber.BirdsEyeLead(16., side * .25, 0., radar=True)]
  pv = bem.view_params(RECT, view.config)
  view.clock = lambda: now
  for now, gap in [(1., 1.55), (1. + age, offset)]:
    view.objects.shown = [Shown(VEHICLE, 12., side * (.25 - gap), 1., False, track_id=76, score=.9, vx=-1.5)]
    view._lead_poses(view.scene, pv)
  assert (76 in view._lead_cars) == match
  assert view._lead_matches[76][0] == 1.


@pytest.mark.parametrize('side', [-1., 1.])
def test_adjacent_pass_releases_on_crossing_or_weak_lane(side):
  from dataclasses import replace
  import numpy as np
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  scene = SimpleNamespace(grid=np.array([0., 12.]), lanes=[np.full(2, y) for y in (-5.5, -1.9, 1.9, 5.5)],
                          lane_probs=[.8, .95, .95, .8], lane_change_state=0, v_ego=24.)
  car = Shown(VEHICLE, 5., side * 2.6, 1., True, track_id=8, score=.96, vx=20., vy=-side * .5)
  def offset(o, y=2.6, h=0.):
    return side * BirdsEyeRenderer._passing_offset(scene, o, o.x + 2.3, side * y, h)
  assert offset(car) == pytest.approx(3.15)
  assert offset(replace(car, ray=.48 * side)) == offset(car)
  for change in (dict(vx=-20.), dict(vy=-side * 1.3), dict(x=18.), dict(side=True),
                 dict(crossing=1.), dict(moving=False), dict(y=1.8 * side), dict(score=.6)):
    assert offset(replace(car, **change)) == 2.6
  assert offset(car, 1.85) == 1.85
  assert offset(car, h=.25) == 2.6
  scene.lane_change_state = 1
  assert offset(car) == 2.6
  scene.lane_change_state = 0
  scene.lane_probs[2] = .4
  assert offset(car) == 2.6


@pytest.mark.parametrize('side', [-1, 1])
def test_mapped_highway_keeps_occluded_pavement_without_inventing_paint(side):
  import numpy as np
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.v_ego = 27.
  scene.lanes = [np.full_like(scene.grid, y) for y in (-5.4, -1.8, 1.8, 5.4)]
  scene.edges = [np.full_like(scene.grid, y) for y in (-7., 7.)]
  scene.edge_stds = [.8, 1.5]
  scene.lane_probs = np.array([0., .95, .95, 0.])
  view.objects.shown = [Shown(VEHICLE, 14., side * 3.6, 1., True, score=.95, vx=27.)]
  for visibility in (0., .5, 1.):
    view._map_vis = visibility
    view._outer_fill = view._outer_lane_fill(scene)
    pair = view._road_pair(scene)
    assert side * pair[int(side > 0)][0][0] == pytest.approx(5.4)
    assert -side * pair[int(side < 0)][0][0] == pytest.approx(1.8)
    assert scene.lane_probs[0] == scene.lane_probs[3] == 0.
  scene.edge_stds = [.3, .3]
  assert view._road_pair(scene)[1][0][0] >= 7.
