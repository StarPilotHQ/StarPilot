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
