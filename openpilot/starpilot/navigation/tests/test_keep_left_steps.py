from types import SimpleNamespace as NS

import pytest

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.starpilot.navigation.intent import cruise_ceiling, route_direction, turn_cue, turn_desire, turn_speed
from openpilot.starpilot.navigation.route_engine import NavigationRoute
from openpilot.starpilot.navigation.tests.test_intent import CP, NOW, sm as sm_fixture
from openpilot.starpilot.navigation.wire import maneuver_kind

sm = sm_fixture

# Route 17f on the 401, 12-16: routed steps typed turn/left, (metres to the step, vEgo) each second while
# openpilot braked at -1.0 with the cruise set at 35.56 m/s. The driver pressed the gas at 914 s and 1212 s.
KEEP_LEFT_401 = 'Keep left to stay on ON-401 E'
KEEP_LEFT_EXPRESS = 'Keep left to continue on ON 401 Express'
KEEP_LEFT_CITY = 'Keep left to continue on Mt Pleasant Rd'
CRUISE = 35.56
DRIVE_401 = [(1849.7, 33.84), (962.5, 35.53), (644.7, 34.76), (606.1, 34.60), (571.1, 34.19), (536.3, 33.18),
             (502.0, 32.22), (436.8, 30.12), (375.9, 28.05), (294.2, 29.15), (138.4, 32.80), (36.2, 32.04)]
DRIVE_EXPRESS = [(1859.2, 33.41), (843.1, 34.22), (633.8, 34.62), (591.9, 34.56), (556.7, 33.87), (492.0, 31.72),
                 (456.4, 30.68), (298.9, 33.43), (128.1, 33.98), (21.6, 34.00)]


@pytest.fixture
def corolla(monkeypatch):
  monkeypatch.setattr('openpilot.starpilot.navigation.intent.corolla_routing', lambda cp: True)


def route_step(sm, text, distance, v, modifier='left', next_step=None):
  nav = sm['starpilotNavigation'].navigation
  nav.source = ''
  nav.instruction = NS(text=text, maneuverType='turn', maneuverModifier=modifier, distanceMeters=distance)
  nav.nextManeuver = next_step or NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  cs = sm['carState']
  cs.vEgo, cs.leftBlinker, cs.rightBlinker = v, False, False
  return nav


@pytest.mark.parametrize('text', ['Keep left to stay on ON-401 E', 'Keep right to stay on ON-401 E', 'Stay left', 'keep left at the fork',
                                  'Bear right onto the ramp'])
def test_keep_and_stay_steps_are_forks(text):
  assert maneuver_kind('turn', text) == 'fork'


@pytest.mark.parametrize('kind,text,expected', [('turn', 'Turn left onto Hwy 6 N/Wellington 46', 'turn'),
                                                ('turn', 'Make a U-turn', 'turn'), ('turn', '', 'turn'),
                                                ('turn', 'Merge onto ON-401 E', 'merge'), ('on ramp', 'Keep right', 'on ramp'),
                                                ('turn', 'Bear Creek Rd', 'turn'), ('turn', 'Turn left onto Bear Creek Rd', 'turn'),
                                                ('turn', 'Keeper Ave', 'turn'), ('turn', 'Stayner Rd', 'turn'), ('turn', 'Merge Rd', 'turn'),
                                                ('end of road', 'Keep left', 'end of road')])
def test_real_turns_and_other_types_keep_their_type(kind, text, expected):
  assert maneuver_kind(kind, text) == expected


@pytest.mark.parametrize('auto_drive', [False, True])
@pytest.mark.parametrize('text,drive', [(KEEP_LEFT_401, DRIVE_401), (KEEP_LEFT_EXPRESS, DRIVE_EXPRESS)])
def test_logged_401_keep_left_never_slows(sm, corolla, text, drive, auto_drive):
  for distance, v in drive:
    route_step(sm, text, distance, v)
    assert cruise_ceiling(sm, CP, NOW, CRUISE, auto_drive=auto_drive) is None, (text, distance)
    assert turn_desire(sm, NOW, log.Desire.none, supported=True, corolla=True) == log.Desire.none


def test_same_approach_as_a_real_left_turn_still_brakes(sm, corolla):
  # The old reading of the step: a 14 mph left turn, so a ceiling below the cruise speed from about 600 m out.
  ceilings = []
  for distance, v in DRIVE_401:
    route_step(sm, 'Turn left onto Hwy 6 N/Wellington 46', distance, v)
    ceilings.append(cruise_ceiling(sm, CP, NOW, CRUISE))
  assert ceilings[0] is None
  assert ceilings[4] == pytest.approx(turn_speed(NS(maneuverType='turn', maneuverModifier='left', distanceMeters=571.1), 0.))
  assert ceilings[4] < 34.19
  assert all(c is not None for c in ceilings[3:])


def test_logged_city_turn_still_brakes(sm, corolla):
  # Route 17e at 893.6 s: a real left onto Hwy 6 N, 118 m ahead at 27.9 mph.
  route_step(sm, 'Turn left onto Hwy 6 N/Wellington 46\nContinue to follow Wellington 46', 118., 27.9 * CV.MPH_TO_MS)
  assert cruise_ceiling(sm, CP, NOW, 20.) == pytest.approx(turn_speed(NS(maneuverType='turn', maneuverModifier='left',
                                                                          distanceMeters=118.), 0.))
  route_step(sm, 'Turn left onto Hwy 6 N/Wellington 46', 65., 14.3 * CV.MPH_TO_MS)
  assert cruise_ceiling(sm, CP, NOW, 20.) < 20.


def test_city_keep_left_does_not_slow_to_turn_speed(sm, corolla):
  # Route 17f at 4841.7 s: a keep left onto Mt Pleasant Rd, 2317 m out at 18.9 mph, then approached.
  for distance in (2317., 300., 60., 20.):
    route_step(sm, KEEP_LEFT_CITY, distance, 18.9 * CV.MPH_TO_MS)
    assert cruise_ceiling(sm, CP, NOW, 13.) is None


def test_keep_left_as_the_next_step_does_not_slow(sm, corolla):
  # Route 17f at 15.7 s: the ramp onto the 401 with the keep left next. A next step carries no text of its own.
  steps = [{'distance': 500., 'duration': 20., 'maneuver': {'type': 'depart', 'instruction': 'Head east'}},
           {'distance': 600., 'duration': 30., 'maneuver': {'type': 'on ramp', 'modifier': 'right',
                                                            'instruction': 'Merge onto ON-401 E via the ramp to Toronto'}},
           {'distance': 0., 'duration': 0., 'maneuver': {'type': 'turn', 'modifier': 'left', 'instruction': KEEP_LEFT_401}}]
  route = NavigationRoute({'distance': 1100., 'duration': 50., 'geometry': {'coordinates': [[0., 0.], [.005, 0.], [.01, 0.]]},
                           'legs': [{'steps': steps}]})
  progress = route.progress((.004, 0.), 30.)
  assert progress.instruction['maneuverType'] == 'on ramp'
  assert progress.next_maneuver['maneuverType'] == 'fork'
  assert progress.next_maneuver['maneuverModifier'] == 'left'
  route_step(sm, 'Merge onto ON-401 E via the ramp to Toronto', 50., 30.,
             modifier='right', next_step=NS(**progress.next_maneuver))
  sm['starpilotNavigation'].navigation.instruction.maneuverType = 'on ramp'
  assert cruise_ceiling(sm, CP, NOW, CRUISE) is None


def test_keep_left_still_guides_toward_its_side(sm, corolla):
  nav = route_step(sm, KEEP_LEFT_401, 600., 34.)
  assert route_direction(nav.instruction) == -1
  sm['selfdriveState'] = NS(enabled=True)
  sm['controlsState'] = NS(longControlState='pid')
  assert turn_cue(sm, CP, NOW) == ''


def test_banner_with_only_a_road_name_still_reads_the_keep_instruction():
  steps = [{'distance': 1100., 'duration': 50., 'maneuver': {'type': 'depart', 'instruction': 'Head east'},
            'bannerInstructions': [{'primary': {'text': 'ON-401 E', 'type': 'turn', 'modifier': 'left'}}]},
           {'distance': 0., 'duration': 0., 'maneuver': {'type': 'turn', 'modifier': 'left', 'instruction': KEEP_LEFT_401}}]
  route = NavigationRoute({'distance': 1100., 'duration': 50., 'geometry': {'coordinates': [[0., 0.], [.005, 0.], [.01, 0.]]},
                           'legs': [{'steps': steps}]})
  assert route.progress((.004, 0.), 30.).instruction['maneuverType'] == 'fork'


def test_turn_onto_a_road_named_bear_still_brakes(sm, corolla):
  route_step(sm, 'Bear Creek Rd', 100., 15.)
  assert cruise_ceiling(sm, CP, NOW, 20.) is not None
