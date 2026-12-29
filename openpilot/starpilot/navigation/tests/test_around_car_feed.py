from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.selfdrive.navigation.route import METERS_PER_DEGREE
from openpilot.starpilot.navigation import around_car, around_car_feed, nav_model_feed as feed

ORIGIN = (-80.0, 40.0)
SCALE = np.array([METERS_PER_DEGREE * np.cos(np.radians(ORIGIN[1])), METERS_PER_DEGREE])
CORNER = [(0, 0), (0, 300), (300, 300)]
SEC = 1_000_000_000


def place(east, north):
  return tuple(np.array(ORIGIN) + np.array([east, north]) / SCALE)


class Clock:
  now = 100.0

  def __call__(self):
    return self.now


@pytest.fixture
def world(monkeypatch):
  around = around_car_feed.AroundCar(NS(archive=None, zoom=15))

  def roads(longitude, latitude):
    here = (np.array([longitude, latitude]) - ORIGIN) * SCALE
    return np.array(CORNER, dtype=float) - here, np.array([0, 3]), np.array([200], dtype=np.uint8)
  monkeypatch.setattr(around.roads, "around", roads)
  clock = Clock()
  return around, around_car_feed.Motion(clock), clock


def guidance(now_ns, distance, route=CORNER, **changes):
  state = {"enabled": True, "status": "guiding", "controlValid": True, "locationMonoTime": now_ns, "frameMonoTime": now_ns,
           "route": [NS(longitude=p[0], latitude=p[1]) for p in (place(*r) for r in route)],
           "instruction": NS(maneuverType="turn", maneuverModifier="right", distanceMeters=distance),
           "nextManeuver": NS(maneuverType="arrive", maneuverModifier="", distanceMeters=distance + 300)}
  return NS(**{**state, **changes})


def drawn(world, east, north, bearing, distance, speed=10.0, **changes):
  around, motion, clock = world
  now_ns = int(clock.now * SEC)
  motion.update(0.0, 0.0)
  return around.draw(guidance(now_ns, distance, **changes), (now_ns, place(east, north), speed, bearing), motion, now_ns, delay=0.0)


def test_turn_ahead_is_drawn_and_numbered(world):
  picture, numbers = drawn(world, 0, 200, 0.0, 100.0)
  assert picture.shape == around_car.PICTURE_SHAPE and all(layer.any() for layer in picture)
  assert numbers[around_car.GROUPS.index("turn")] == 1 and numbers[9] == 1
  assert numbers[10] == pytest.approx(1.0, abs=0.05) and numbers[12] == pytest.approx(0.1, abs=0.003)
  assert numbers[around_car.CHANGE_LEN + around_car.GROUPS.index("arrive")] == 1


def test_passed_turn_stays_marked_until_its_road_is_behind(world):
  drawn(world, 0, 290, 0.0, 10.0)
  world[2].now += 1
  after = {"instruction": NS(maneuverType="arrive", maneuverModifier="", distanceMeters=290.0),
           "nextManeuver": NS(maneuverType="", maneuverModifier="", distanceMeters=0.0)}
  picture, numbers = drawn(world, 10, 300, 90.0, 0.0, **after)
  assert picture[2].any() and numbers[around_car.GROUPS.index("turn")] == 1
  world[2].now += 1
  picture, _ = drawn(world, 90, 300, 90.0, 0.0, **after)
  assert not picture[2].any()


def test_fix_beside_the_road_is_pulled_back_and_a_far_one_is_refused(world):
  picture, _ = drawn(world, 20, 200, 0.0, 100.0)
  route = np.flatnonzero(picture[1][170])
  assert abs(route.mean() - around_car.SIZE / 2) * around_car.METERS_PER_PIXEL < 8
  world[2].now += 1
  assert drawn(world, 45, 200, 0.0, 100.0) is None


@pytest.mark.parametrize("changes", [{"controlValid": False}, {"status": "arrived"}, {"route": []}, {"frameMonoTime": 1}])
def test_no_picture_without_live_guidance(world, changes):
  assert drawn(world, 0, 200, 0.0, 100.0, **changes) is None


def test_no_picture_against_the_route_or_before_the_course_is_known(world):
  assert drawn(world, 0, 200, None, 100.0) is None
  assert drawn(world, 0, 200, 180.0, 100.0) is None


def test_course_turns_with_the_car_between_fixes():
  clock = Clock()
  motion = around_car_feed.Motion(clock)
  motion.fix(clock.now, 10.0, 350.0)
  for _ in range(20):
    clock.now += 0.1
    motion.update(10.0, 10.0)
  assert motion.course == pytest.approx(10.0) and motion.at(clock.now)[0] == pytest.approx(20.0)
  motion.fix(clock.now, 2.0, 200.0)
  assert motion.course == pytest.approx(10.0)


def test_packet_is_all_or_nothing():
  picture = np.arange(3 * 256 * 256, dtype=np.uint32).astype(np.uint8).reshape(3, 256, 256)
  numbers = np.linspace(0, 1, 45, dtype=np.float32)
  packet = feed.encode_around_car(SEC, (picture, numbers))
  assert len(packet) == feed.AROUND_CAR_PACKET_SIZE
  out = feed.decode_around_car(packet, SEC + feed.MAP_AGE_NS)
  assert np.array_equal(out[0], picture) and np.array_equal(out[1], numbers)
  for bad, now in ((packet, SEC + feed.MAP_AGE_NS + 1), (packet, SEC - 1), (packet[:-1], SEC), (None, SEC),
                   (feed.encode_around_car(SEC, None), SEC), (feed.encode_around_car(SEC, (picture, numbers * np.nan)), SEC)):
    assert feed.decode_around_car(bad, now) == (None, None)
  assert feed.decode(packet, SEC) == (None, None)


def test_model_gets_the_map_and_loses_the_turn_request():
  picture, numbers = np.full((3, 256, 256), 7, np.uint8), np.ones(45, np.float32)
  packets = [feed.encode_around_car(SEC, (picture, numbers))]
  sock = NS(receive=lambda non_blocking: packets.pop() if packets else None)
  model = NS(npy={"nav_map": np.zeros((1, 3, 256, 256), np.float32), "navigation": np.zeros((1, 45), np.float32)})
  desire, inputs = np.ones(8, np.float32), {}
  modeld = feed.ModelFeed(sock)
  modeld.fill(model, inputs, desire, SEC)
  assert modeld.map_given and (inputs["nav_map"] == 7).all() and (inputs["navigation"] == 1).all()
  assert desire.tolist() == [1, 0, 0, 1, 1, 0, 0, 1]
  modeld.fill(model, inputs, np.ones(8, np.float32), 3 * SEC)
  assert not modeld.map_given and inputs["nav_map"] == 0.0
