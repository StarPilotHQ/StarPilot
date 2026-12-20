from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.starpilot.navigation import drawn_route as dr
from openpilot.starpilot.navigation import nav_model_feed as feed
from openpilot.starpilot.navigation.navmapd import MapFeed
from openpilot.starpilot.navigation.tests.test_nav_model_feed import CENTER, NOW, nav_state, renderer, step  # noqa: F401

HERE = (float(CENTER[0]), float(CENTER[1]))
JUNCTION = dr.move(HERE, 0., 100.)


def branch(angle, away=100., at=JUNCTION):
  return NS(angleDegrees=angle, distanceMeters=away, junctionLongitude=at[0], junctionLatitude=at[1])


def phone(kind='turn', modifier='right', away=100., session='phone:googleMaps:1', stamp=NOW):
  return NS(sessionId=session, instruction=step(kind, modifier, away), locationMonoTime=stamp, frameMonoTime=stamp)


def test_line_runs_to_the_junction_and_out_the_instructed_side():
  drawn = dr.DrawnRoute()
  lon, lat, bearing, line = drawn.update(phone(), HERE, 10., 0., [branch(90.), branch(0.), branch(-88.)], NOW)
  assert (lon, lat) == HERE and bearing == pytest.approx(0., abs=.5)
  assert len(line) == 4
  assert dr.distance(HERE, tuple(line[0])) == pytest.approx(dr.BACK_M, rel=.01) and dr.bearing(tuple(line[0]), HERE) == pytest.approx(0., abs=.5)
  assert tuple(line[1]) == HERE and tuple(line[2]) == JUNCTION
  assert dr.distance(JUNCTION, tuple(line[3])) == pytest.approx(dr.TAIL_M, rel=.01) and dr.bearing(JUNCTION, tuple(line[3])) == pytest.approx(90., abs=.5)

  left = dr.DrawnRoute().update(phone(modifier='left'), HERE, 10., 0., [branch(90.), branch(-88.)], NOW)
  assert dr.bearing(JUNCTION, tuple(left[3][3])) == pytest.approx(272., abs=.5)


def test_heading_turns_toward_the_exit_ahead_of_the_junction_like_a_real_route():
  drawn = dr.DrawnRoute()
  far = drawn.update(phone(), HERE, 10., 0., [branch(90.)], NOW)
  near = drawn.update(phone(away=30.), dr.move(HERE, 0., 70.), 10., 0., None, NOW)
  assert far[2] == pytest.approx(0., abs=.5) and 5. < near[2] < 30.


@pytest.mark.parametrize('nav,branches', [
  (phone(), [branch(90.), branch(92., at=dr.move(HERE, 20., 100.))]),            # two junctions fit
  (phone(), [branch(45.), branch(120.)]),                                        # two roads to that side
  (phone(), [branch(90., away=140.)]),                                           # distance disagrees
  (phone(), [branch(-90.)]),                                                     # only the other side
  (phone(), [branch(10.)]), (phone(), [branch(170.)]),                           # not a turn
  (phone(), [branch(90., at=dr.move(HERE, 0., 160.))]),                          # further than the road distance allows
  (phone(), [branch(float('nan'))]), (phone(), []), (phone(), None),
  (phone('turn', 'uturn'), [branch(90.)]), (phone('turn', ''), [branch(90.)]), (phone('fork', 'right'), [branch(90.)]),
  (phone('arrive', 'right'), [branch(90.)]), (phone(away=float('nan')), [branch(90.)]), (phone(stamp=NOW + 1), [branch(90.)]),
])
def test_nothing_is_drawn_unless_one_junction_fits(nav, branches):
  assert dr.DrawnRoute().update(nav, HERE, 10., 0., branches, NOW) is None


def test_junction_is_kept_while_the_instruction_stands_and_dropped_when_it_changes():
  drawn = dr.DrawnRoute()
  assert drawn.update(phone(), HERE, 10., 0., [branch(90.)], NOW) is not None
  closer = dr.move(HERE, 0., 40.)
  assert drawn.update(phone(away=60.), closer, 10., 0., None, NOW) is not None
  assert drawn.update(phone(away=60.), closer, 10., 0., [branch(90., away=60., at=dr.move(JUNCTION, 90., 300.))], NOW)[3][2] == pytest.approx(JUNCTION)
  assert drawn.update(phone(modifier='left', away=60.), closer, 10., 0., None, NOW) is None
  assert drawn.update(phone(away=60., session='phone:googleMaps:2'), closer, 10., 0., None, NOW) is None


def test_exit_heading_stops_following_the_car_close_in_and_the_line_ends_past_the_junction():
  drawn = dr.DrawnRoute()
  drawn.update(phone(), HERE, 10., 0., [branch(90.)], NOW)
  inside = dr.move(dr.move(HERE, 0., 80.), 90., 6.)
  line = drawn.update(phone(away=20.), inside, 5., 0., None, NOW)[3]
  assert dr.bearing(JUNCTION, tuple(line[3])) == pytest.approx(90., abs=4.)
  drifted = dr.move(inside, 270., 12.)
  assert dr.bearing(JUNCTION, tuple(drawn.update(phone(away=20.), drifted, 5., 0., None, NOW)[3][3])) == pytest.approx(dr.bearing(JUNCTION, tuple(line[3])))

  at_junction = drawn.update(phone(away=0.), JUNCTION, 5., 45., None, NOW)
  assert len(at_junction[3]) == 3 and tuple(at_junction[3][1]) == JUNCTION
  out = dr.move(JUNCTION, dr.bearing(JUNCTION, tuple(line[3])), 40.)
  leaving = drawn.update(phone(away=0.), out, 8., 90., None, NOW)
  assert leaving is not None and 60. < leaving[2] < 100.
  gone = dr.move(JUNCTION, 90., dr.PAST_M + 5.)
  assert drawn.update(phone(away=0.), gone, 8., 90., None, NOW) is None
  assert drawn.update(phone(away=0.), gone, 8., 90., [branch(90., away=0.)], NOW) is None
  assert drawn.update(phone(away=20.), gone, 8., 90., [branch(90., away=20., at=dr.move(gone, 90., 20.))], NOW) is None

  following = dr.move(gone, 90., 120.)
  again = drawn.update(phone(away=120.), gone, 8., 90., [branch(90., away=120., at=following)], NOW)
  assert again is not None and tuple(again[3][2]) == pytest.approx(following)


@pytest.mark.parametrize('away', [400., 145., 60.])
def test_a_junction_is_dropped_when_the_instruction_is_no_longer_about_it(away):
  drawn = dr.DrawnRoute()
  assert drawn.update(phone(), HERE, 10., 0., [branch(90.)], NOW) is not None
  assert drawn.update(phone(away=away), HERE, 10., 0., None, NOW) is None
  assert drawn.junction is None


def test_two_fitting_junctions_are_ambiguous_whatever_their_order():
  other = dr.move(HERE, 20., 100.)
  for branches in ([branch(90., away=104.), branch(90., away=101., at=other)], [branch(90., away=101., at=other), branch(90., away=104.)]):
    assert dr.find_junction(branches, 1, 100., HERE) is None
  assert dr.find_junction([branch(90., at=dr.move(HERE, 0., 300.))], 1, 100., HERE) is None


def test_going_straight_past_the_junction_drops_the_line():
  drawn = dr.DrawnRoute()
  drawn.update(phone(), HERE, 10., 0., [branch(90.)], NOW)
  beside = dr.move(dr.move(HERE, 0., 95.), 270., 14.)
  assert drawn.update(phone(away=5.), beside, 10., 0., None, NOW) is not None and not drawn.reached
  beyond = dr.move(dr.move(HERE, 0., 115.), 270., 14.)
  assert drawn.update(phone(away=0.), beyond, 10., 0., None, NOW) is not None and drawn.reached
  assert drawn.update(phone(away=0.), dr.move(HERE, 0., 140.), 10., 0., None, NOW) is None
  assert drawn.update(phone(away=0.), dr.move(HERE, 0., 150.), 10., 0., [branch(90., away=0.)], NOW) is None


def test_bad_or_endless_branch_lists_are_bounded_and_never_raise(renderer):  # noqa: F811
  class Bad:
    angleDegrees = 'x'

  many = [Bad()] + [branch(-90.)] * (dr.MAX_BRANCHES - 1) + [branch(90.)]
  assert dr.find_junction(many, 1, 100., HERE) is None
  assert dr.find_junction([Bad(), branch(90.)], 1, 100., HERE) is not None
  assert dr.DrawnRoute().update(phone(), (float('nan'), 0.), 10., 0., [branch(90.)], NOW) is None
  maps = MapFeed(renderer)
  maps.drawn.update = lambda *args: 1 / 0
  assert maps.packet(phone_nav(), (NOW, HERE, 10., 0.), NOW, [branch(90.)]) == feed.encode(NOW, None, None)


def test_lock_is_cleared_whenever_turn_only_guidance_is_not_in_control(renderer):  # noqa: F811
  fix = (NOW, HERE, 10., 0.)
  maps = MapFeed(renderer)
  assert feed.decode(maps.packet(phone_nav(), fix, NOW, [branch(90.)]), NOW)[0] is not None and maps.drawn.junction is not None
  maps.packet(phone_nav(control=False), fix, NOW, None)
  assert maps.drawn.junction is None
  assert maps.packet(phone_nav(), fix, NOW, None) == feed.encode(NOW, None, None)
  assert feed.decode(maps.packet(phone_nav(), fix, NOW, [branch(90.)]), NOW)[0] is not None
  maps.packet(phone_nav(), None, NOW, [branch(90.)])
  assert maps.drawn.junction is None


def test_heading_uses_where_the_car_came_from():
  drawn = dr.DrawnRoute()
  start = dr.move(HERE, 225., 40.)
  for travelled in range(0, 41, 5):
    here = dr.move(start, 45., float(travelled))
    result = drawn.update(phone(away=100.), here, 10., 45., [branch(90., at=dr.move(here, 45., 100.))] if travelled == 0 else None, NOW)
  assert result is not None and result[2] == pytest.approx(45., abs=3.)
  drawn.update(phone(away=100.), dr.move(HERE, 0., 5000.), 10., 0., None, NOW)
  assert len(drawn.trail) == 1


def phone_nav(**changes):
  values = dict(instruction=step('turn', 'right', 100.), following=step(), source='phone:googleMaps', route=[])
  nav = nav_state(**(values | changes))
  nav.sessionId = 'phone:googleMaps:1'
  return nav


def test_map_feed_draws_only_for_phone_turn_instructions(renderer, monkeypatch):  # noqa: F811
  fix = (NOW, HERE, 10., 0.)
  junctions = [branch(90.), branch(0.)]
  maps = MapFeed(renderer)
  image, vector = feed.decode(maps.packet(phone_nav(), fix, NOW, junctions), NOW)
  assert image is not None and vector[10] == 1 and vector[-1] == pytest.approx(1.)
  plain, _ = renderer.render(HERE[0], HERE[1], 0., np.array([HERE, HERE]))
  assert (image != plain).any()

  # without a drawn map nothing at all is sent, exactly as before
  for nav, branches in ((phone_nav(), None), (phone_nav(), []), (phone_nav(instruction=step('turn', 'right', 400.)), junctions)):
    assert MapFeed(renderer).packet(nav, fix, NOW, branches) == feed.encode(NOW, None, None)
  assert feed.decode(MapFeed(renderer).packet(phone_nav(control=False), fix, NOW, junctions), NOW) == (None, None)
  assert feed.decode(MapFeed(renderer).packet(phone_nav(status='routing'), fix, NOW, junctions), NOW) == (None, None)
  image, vector = feed.decode(MapFeed(renderer, command=False).packet(phone_nav(), fix, NOW, junctions), NOW)
  assert image is not None and vector is None

  never = MapFeed(renderer)
  monkeypatch.setattr(never.drawn, 'update', lambda *args: 1 / 0)
  assert feed.decode(never.packet(nav_state(route=[], following=step()), fix, NOW, junctions), NOW) == (None, None)
  routed = never.packet(nav_state(), fix, NOW, junctions)
  assert routed == MapFeed(renderer).packet(nav_state(), fix, NOW)
  phone_route = never.packet(nav_state(source='phone:iphoneGoogleMaps'), fix, NOW, junctions)
  assert phone_route == MapFeed(renderer).packet(nav_state(source='phone:iphoneGoogleMaps'), fix, NOW)
  assert feed.decode(routed, NOW)[0] is not None
