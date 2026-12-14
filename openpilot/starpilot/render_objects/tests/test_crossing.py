from types import SimpleNamespace
import json
import math
import pytest

from openpilot.starpilot.render_objects.channel import _parse, publish, Frame, Seen, Silhouette, MAX_BYTES
from openpilot.starpilot.render_objects.classes import TRAFFIC_LIGHT, VEHICLE
from openpilot.starpilot.render_objects.crossing import CrossTraffic, silhouettes
from openpilot.starpilot.render_objects.detect import Box
from openpilot.starpilot.render_objects.geometry import Camera
from openpilot.starpilot.render_objects.memory import Shown


def pair(i):
  return tuple(Silhouette(.9, 16., y - .22 * i, 672. + 70. * y - 15. * i, 390., 310., 110.) for y in (-3., 4.))


def frame(i, profiles=(), lamp_count=2, shed=False, delay=.2):
  lights = tuple(Seen(TRAFFIC_LIGHT, .8, 30., 3. * j) for j in range(lamp_count))
  return Frame(round((20. + i * .2 + delay) * 1e9), i, shed, lights, delay, profiles)


def activate(tr, lamp_count=2):
  for i in range(4):
    out = tr.update([], frame(i, pair(i), lamp_count), 20.2 + i * .2, 0., 0.)
  return out


def test_optional_channel_roundtrip_and_bounded_invalid_metadata(tmp_path):
  path = tmp_path / 'observations'
  publish([], stamp_ns=1, frame_id=1, path=str(path), profiles=pair(1))
  raw = json.loads(path.read_bytes())
  assert _parse(path.read_bytes()).profiles == pair(1)
  a = raw['profiles'][0]
  raw['profiles'] = [a[:-1], a[:-1] + [True], a[:-1] + [3], a[:-2] + [math.nan, 0], a[:-2] + [-3, 0], {}]
  assert _parse(json.dumps(raw).encode()).profiles == pair(1)[:1]
  raw.pop('profiles')
  assert _parse(json.dumps(raw).encode()).profiles == ()
  publish([Seen(VEHICLE, .8, 12., 1.)] * 50, stamp_ns=1, frame_id=1, path=str(path), profiles=pair(2) * 50)
  assert len(path.read_bytes()) < MAX_BYTES
  assert len(_parse(path.read_bytes()).profiles) == 40


def test_clipped_candidate_requires_a_full_match_and_never_establishes_a_direction_alone():
  tr = CrossTraffic()
  assert activate(tr, 1) == []
  assert len(activate(tr)) == 2
  camera = Camera(1344, 760)
  edge = silhouettes(camera, [Box(VEHICLE, .86, 0, 318, 488, 560)], 0.)
  assert len(edge) == 1 and edge[0].edge == -1
  for i in (4, 5):
    out = tr.update([], frame(i, pair(i) + edge), 20.2 + i * .2, 0., 0.)
    assert len(out) == 2
  full = silhouettes(camera, [Box(VEHICLE, .84, 189, 320, 891, 553)], 0.)
  assert len(full) == 1 and full[0].edge == 0
  o = Shown(VEHICLE, 7., -3., 1., True, track_id=72, unseen=.2)
  past = SimpleNamespace(cls=VEHICLE, track_id=72, rx=7., ry=-2.74, age_s=.2, last_seen=21.2, vy=1.)
  other = Shown(VEHICLE, 26., 5., 1., False, track_id=89)
  out = tr.update([o, other], frame(6, pair(6) + full), 21.4, 0., 0., [past])
  assert other in out and o not in out and len(out) == 4
  assert sum(p.crossing == 1 and p.vy > 6. for p in out) == 1
  fresh = Shown(VEHICLE, 7., -3., 1., True, track_id=72)
  assert fresh in tr.update([fresh], None, 21.6, 0., 0.)


@pytest.mark.parametrize('speed,yaw,shed', [(None, 0., False), (0., None, False), (0., .2, False), (9., 0., False), (0., 0., True)])
def test_shedding_missing_motion_and_turns_discard_history(speed, yaw, shed):
  tr = CrossTraffic()
  assert len(activate(tr)) == 2
  assert not tr.update([], frame(4, pair(4), shed=shed), 21., speed, yaw)
  assert not tr.live and not tr.claimed


def test_repeated_late_and_reordered_packets_cannot_make_new_cars():
  tr = CrossTraffic()
  for _ in range(6):
    assert not tr.update([], frame(1, pair(1)), 20.4, 0., 0.)
  assert not tr.update([], frame(2, pair(2), delay=.75), 21.15, 0., 0.)
  assert len(activate(tr)) == 2
  assert tr.update([], None, 22.1, 0., 0.) == []
  assert not tr.update([], frame(1, pair(1)), 20.4, 0., 0.)


def test_passing_car_does_not_erase_stationary_vehicle_at_same_bearing():
  tr = CrossTraffic()
  stationary = Silhouette(.90, 19.7, -5.9, 328., 410., 248., 96.)
  parked = Shown(VEHICLE, 19.7, -5.9, 1., False, track_id=41, score=.9)
  for i in range(7):
    side = ()
    if i >= 4:
      y = 2.2 - 3. * (i - 4)
      side = (Silhouette(.9, 23., y, 672. + y * 48., 396., 220., 77.),)
    out = tr.update([parked], frame(i, (*pair(i), stationary, *side)), 20.2 + i * .2, 0., 0.)
    assert parked in out
  assert any(p.vy < -10 and abs(p.y + 6.8) < .1 for p in out)


def test_repeated_broadside_holds_through_a_partial_box_only_until_motion_or_expiry():
  from dataclasses import replace
  parked = Shown(VEHICLE, 19.7, -5.9, 1., False, side=True, track_id=11, score=.9)
  box = Silhouette(.9, 19.7, -5.9, 328., 410., 248., 96.)
  partial = replace(parked, side=False, x=20., y=-6.8)
  for speed, yaw, now in ((.25, 0., 20.65), (0., .04, 20.65), (0., 0., 21.5)):
    tr = CrossTraffic()
    for i in (0, 1):
      assert tr.update([parked], frame(i, (box,)), 20.2 + i * .2, 0., 0.) == [parked]
    assert tr.update([partial], frame(2), 20.6, 0., 0.) == [parked]
    assert tr.update([partial], None, now, speed, yaw) == [partial]


def test_stopped_profile_never_draws_a_departed_vehicle_or_claims_an_unrelated_id():
  from dataclasses import replace
  parked = Shown(VEHICLE, 19.7, -5.9, 1., False, side=True, track_id=11)
  box = Silhouette(.9, 19.7, -5.9, 328., 410., 248., 96.)
  tr = CrossTraffic()
  for i in (0, 1):
    tr.update([parked], frame(i, (box,)), 20.2 + i * .2, 0., 0.)
  other = replace(parked, track_id=17, side=False)
  assert tr.update([other], None, 20.45, 0., 0.) == [other]
  assert not tr.fixed and not tr.update([], None, 20.5, 0., 0.)


@pytest.mark.parametrize('direction', [-1, 1])
def test_split_profile_cannot_launch_a_closing_car(direction):
  from openpilot.starpilot.render_objects.memory import Remembered
  tr = CrossTraffic()
  activate(tr)
  y = -3.88 if direction == -1 else 3.12
  car = Remembered(VEHICLE, 9., y, .82, 20.8, 21., vx=-12., sightings=2, rx=12.2, ry=y, age_s=.2, track_id=20)
  shown = Shown(VEHICLE, 9., y, 1., True, track_id=20, vx=-12.)
  tr.claimed[20] = car.first_seen
  assert shown not in tr.update([shown], frame(4, pair(4)), 21., 0., 0., [car])
  assert tr.fragments == {20}
  edge = Silhouette(.8, 12., direction * 6., 95. if direction < 0 else 1249., 466., 388., 141., direction)
  car.rx, car.ry, car.sightings, car.last_seen = 11., direction * 5.5, 3, 21.2
  assert shown not in tr.update([shown], frame(5, pair(5) + (edge,)), 21.2, 0., 0., [car])
  assert not tr.fragments
  car.sightings, car.last_seen = 4, 21.4
  assert shown in tr.update([shown], frame(6, pair(6)), 21.4, 0., 0., [car])


@pytest.mark.parametrize('claimed, y, speed', [(False, -3.9, 0.), (True, -1., 0.), (True, -3.9, 2.)])
def test_independent_approach_keeps_its_measurement(claimed, y, speed):
  from openpilot.starpilot.render_objects.memory import Remembered
  tr = CrossTraffic()
  activate(tr)
  if claimed:
    tr.claimed[20] = 20.8
  car = Remembered(VEHICLE, 9., y, .82, 20.8, 21., vx=-12., sightings=2, rx=12.2, ry=y, age_s=.2, track_id=20)
  shown = Shown(VEHICLE, 9., y, 1., True, track_id=20, vx=-12.)
  assert shown in tr.update([shown], frame(4, pair(4)), 21., speed, 0., [car])


def test_covering_car_keeps_its_entrance_track():
  tr = CrossTraffic()
  for i in range(6):
    still = Silhouette(.9, 16., -4., 340., 460., 345., 116.)
    tr._observe(10. + i * .2, [still], 0., 0.)
  background, = tr.live
  partial = Silhouette(.85, 15.7, -4.2, 360., 459., 257., 125.)
  edge = Silhouette(.8, 13.3, -6.7, 95., 466., 390., 142., -1)
  tr._observe(11.2, [partial, edge], 0., 0.)
  entering = tr.live[-1]
  full = Silhouette(.89, 13., -3.8, 338., 464., 467., 141.)
  tr._observe(11.35, [full], 0., 0.)
  assert background.box == partial and entering.box == full and entering.direction == 1
  tr._observe(11.55, [still], 0., 0.)
  assert background.box == still and background.count == 8


def test_motion_blur_allowance_needs_large_confident_profile():
  cam = Camera(1344, 760)
  def visible(score, height, ratio):
    return silhouettes(cam, [Box(VEHICLE, score, 180., 390., 180. + height * ratio, 390. + height)], 0.)
  assert visible(.86, 145., 3.7)
  assert not visible(.6, 145., 3.7)
  assert not visible(.9, 95., 3.7)
  assert not visible(.9, 145., 3.9)


@pytest.mark.parametrize("sign", [-1, 1])
def test_nearly_static_first_pair_does_not_lock_opposite_heading(sign):
  from openpilot.starpilot.render_objects.crossing import _Track
  def profile(y, u):
    return Silhouette(.91, 20., sign*y, 672. + sign*u, 390., 268., 104.)
  box = profile(-3.3, -182.)
  track = _Track(-1, box, 10., box.x, box.y)
  track.observe(profile(-3.3, -181.7), 10.15, 3., sign*.096)
  assert track.progress == 0. and track.direction == 0
  track.observe(profile(-4.3, -240.), 10.45, 3., sign*.035)
  assert track.direction == -sign
  track.observe(profile(-5.0, -279.), 10.65, 3., sign*.035)
  assert track.direction == -sign
  fast = _Track(-2, box, 10., box.x, box.y)
  fast.observe(profile(-1.5, -80.), 10.15, 3., 0.)
  assert fast.direction == sign
