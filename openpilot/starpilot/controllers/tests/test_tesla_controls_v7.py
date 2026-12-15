"""Tesla Model 3/Y controls in Wheel Controls: cards for the right scroll wheel (nudges and their holds), the right stalk
and the touchscreen's three-finger tap, saved as one exact document for one vehicle. Without the cable the same cards
show grayed, each control saying that it needs the cable."""
from dataclasses import replace
import json
from types import SimpleNamespace as NS

import pytest
from opendbc.car.structs import car
from opendbc.car.tesla.values import TeslaFlags
from openpilot.starpilot.common.car_control_config import (DEFAULT_BINDINGS, FIXED_BINDINGS, NO_ACTION, PARAM, SPEED_DOWN, SPEED_RESUME, SPEED_SET,
                                                           SPEED_UP, STALK_HOLD, STALK_TAP, STALK_TAP_FULL, effective_bindings, parse_assignments)
from openpilot.starpilot.favorites.actions import BOOKMARK, CYCLE_PERSONALITY
from openpilot.starpilot.tests.port_settings_fixture import Saved, request
from openpilot.starpilot.tests.tesla_set_speed_fixture import switch, tesla
from openpilot.starpilot.ui.feature_settings_state import row_change, row_default, row_request
from openpilot.starpilot.ui.tesla_controls_feature import (AOL_ACTION, AOL_KEY, AOL_NOTE, AOL_PENDING, KEYS, OPTIONS, PREFIX, SCREEN_HELP,
                                                           SET_SPEED_NEEDS, STALK_SECTION, STALK_SECTION_STOCK, TESLA_INPUTS, WHEEL_SECTION,
                                                           WHEEL_SECTION_STOCK, TeslaControlsFeature)
from openpilot.starpilot.ui.tesla_set_speed_feature import CABLE_MISSING

ROW_LABELS = ['Right Scroll Wheel', 'Nudge left', 'Nudge right', 'Hold left', 'Hold right',
              'Right stalk', 'Half press', 'Full press', 'Tesla touchscreen', 'Three-finger tap']
ROW_KEYS = ['heading:tesla_assign_wheel', PREFIX + 'right_wheel_left', PREFIX + 'right_wheel_right', PREFIX + 'right_wheel_left_hold',
            PREFIX + 'right_wheel_right_hold', 'heading:tesla_assign_stalk', PREFIX + STALK_TAP, PREFIX + STALK_TAP_FULL,
            'heading:tesla_assign_screen', PREFIX + 'screen_three_finger_tap']
LEFT = PREFIX + 'right_wheel_left'
SCREEN = PREFIX + 'screen_three_finger_tap'


DEFAULT = object()


class Rig:
  def __init__(self, tmp_path, cp=DEFAULT):
    self.params = Saved(tmp_path)
    self.cp = tesla() if cp is DEFAULT else cp
    self.parked = True
    owner = NS(params=self.params, vehicle_params=lambda: self.cp, authority=lambda _: self.parked,
               vehicle_fingerprint=lambda: getattr(self.cp, 'carFingerprint', None))
    self.feature = TeslaControlsFeature(owner)

  def rows(self):
    return {row.label: row for row in self.feature.rows()}

  def row(self, key):
    return next(row for row in self.feature.rows() if row.key == key)

  def choose(self, key, value):
    return self.feature.apply(row_request(self.row(key), value))

  def document(self):
    return json.loads((self.params.path / PARAM).read_bytes())

  def saved(self, key):
    path = self.params.path / key
    return path.read_bytes() if path.exists() else None


@pytest.fixture
def rig(tmp_path):
  return Rig(tmp_path)


def cabled_request(tmp_path, value='Bookmark'):
  """The request a Model 3 with the cable would send for its nudge left."""
  path = tmp_path / 'cabled'
  path.mkdir()
  return request(Rig(path).row(LEFT), value)


def test_the_keys_are_every_control_and_its_speed():
  assert TESLA_INPUTS == ('right_wheel_left', 'right_wheel_right', 'right_wheel_left_hold', 'right_wheel_right_hold',
                          STALK_TAP, STALK_TAP_FULL, 'screen_three_finger_tap')
  assert KEYS == frozenset(PREFIX + name + suffix for name in TESLA_INPUTS for suffix in ('', ':speed'))
  assert PREFIX == 'tesla_input:'


@pytest.mark.parametrize('model', ['TESLA_MODEL_3', 'TESLA_MODEL_Y'])
def test_rows_are_cards_of_the_controls_in_order(tmp_path, model):
  rig = Rig(tmp_path, tesla(model))
  rows = rig.feature.rows()
  assert [row.label for row in rows] == ROW_LABELS
  assert [row.key for row in rows] == ROW_KEYS
  # Each card says once how its controls work; the rows are plain.
  assert [rows[0].reason, rows[5].reason, rows[8].reason] == [WHEEL_SECTION, STALK_SECTION, '']
  half = rig.row(PREFIX + STALK_TAP)
  assert (half.value, half.available, half.default_value) == ('Resume Speed Limit + Offset', True, 'Resume Speed Limit + Offset')
  right = rig.row(PREFIX + 'right_wheel_right')
  assert (right.value, right.available, right.default_value) == ('Cycle Driving Personality', True, 'Cycle Driving Personality')
  for name in ('right_wheel_left', 'right_wheel_left_hold', 'right_wheel_right_hold', STALK_TAP_FULL, 'screen_three_finger_tap'):
    row = rig.row(PREFIX + name)
    assert (row.value, row.available, row.vehicle_fingerprint) == ('Unassigned', True, model)
  for name in ('right_wheel_left', 'right_wheel_left_hold', 'right_wheel_right_hold', STALK_TAP_FULL):
    assert rig.row(PREFIX + name).default_value == 'Unassigned'
  assert [row.reason for row in rows[1:5] + rows[6:8]] == [''] * 6, 'only the tap says more'
  assert rows[-1].reason == SCREEN_HELP + ' ' + AOL_NOTE
  assert AOL_NOTE.startswith('Always On Lateral on/off pauses or resumes steering')


@pytest.mark.parametrize('selected,comma', [(True, True), (True, False), (False, True), (False, False)])
def test_the_rows_are_the_same_whoever_owns_the_set_speed(tmp_path, selected, comma):
  rig = Rig(tmp_path, tesla(selected=selected))
  switch(rig.params, comma)
  assert [row.label for row in rig.feature.rows()] == ROW_LABELS, 'the same rows either way'
  rig.params.put('IsMetric', b'1', block=True)
  assert [row.label for row in rig.feature.rows()] == ROW_LABELS


# Without StarPilot speed control the Tesla's own cruise uses the distance it shows and the limit it detects. Without the
# cable StarPilot cannot see the stalk held.
@pytest.mark.parametrize('car,wheel,stalk', [({}, WHEEL_SECTION, STALK_SECTION), ({'long': False}, WHEEL_SECTION_STOCK, STALK_SECTION_STOCK),
                                             ({'cable': False}, WHEEL_SECTION, STALK_SECTION_STOCK)])
def test_the_cards_say_who_sets_the_following_distance_and_the_held_speed(tmp_path, car, wheel, stalk):
  rows = Rig(tmp_path, tesla(**car)).feature.rows()
  assert (rows[0].reason, rows[5].reason) == (wheel, stalk)


def test_the_comma_set_speed_steps_are_not_choices(rig):
  assert 'Increase Comma Set Speed' not in OPTIONS and 'Decrease Comma Set Speed' not in OPTIONS
  assert SPEED_UP not in OPTIONS.values() and SPEED_DOWN not in OPTIONS.values()
  assert OPTIONS['Unassigned'] == '' and OPTIONS['Set Speed To'] == SPEED_SET and OPTIONS['Resume Speed Limit + Offset'] == SPEED_RESUME
  for row in rig.feature.rows():
    assert 'Increase Comma Set Speed' not in row.choices and 'Decrease Comma Set Speed' not in row.choices
  for value in ('Increase Comma Set Speed', 'Decrease Comma Set Speed'):
    assert not rig.choose(LEFT, value)
  assert rig.saved(PARAM) is None


def test_retired_action_can_be_cleared_from_the_native_controls(rig):
  old = {'key': 'NostalgiaMode', 'value': None, 'label': 'Toggle NostalgiaMode'}
  saved = {'version': 1, 'vehicle': 'TESLA_MODEL_3', 'bindings': {'right_wheel_right': old}}
  rig.params.put(PARAM, json.dumps(saved).encode(), block=True)
  right = PREFIX + 'right_wheel_right'
  row = rig.row(right)
  assert old['label'] not in row.choices and row.value == 'Saved action no longer available'
  assert rig.document() == saved
  repair = row_change(row)
  assert repair is not None and repair.value == 'Unassigned' and rig.feature.apply(repair)
  assert rig.row(right).value == 'Unassigned'
  assert rig.feature.apply(row_default(rig.row(right)))
  assert rig.row(right).value == 'Cycle Driving Personality'


@pytest.mark.parametrize('saved', [SPEED_UP, SPEED_DOWN, BOOKMARK])
def test_a_saved_scroll_binding_is_not_shown_does_not_act_and_cannot_be_edited(rig, saved):
  document = {'version': 1, 'vehicle': 'TESLA_MODEL_3', 'bindings': {
    'right_wheel_up': {'key': saved, 'value': None, 'label': 'Saved by an older build'}}}
  rig.params.put(PARAM, json.dumps(document).encode(), block=True)
  assert [row.label for row in rig.feature.rows()] == ROW_LABELS
  parsed = parse_assignments(rig.saved(PARAM))
  assert 'right_wheel_up' not in effective_bindings(parsed) and effective_bindings(parsed, comma_speed=True)['right_wheel_up']['key'] == SPEED_UP
  stale = request(rig.row(LEFT), 'Bookmark')
  assert not rig.feature.apply(replace(stale, key=PREFIX + 'right_wheel_up'))
  assert rig.choose(LEFT, 'Bookmark')
  assert rig.document()['bindings']['right_wheel_up'] == document['bindings']['right_wheel_up'], 'left as saved'


def test_shared_settings_exact_document_and_vehicle_guards(rig):
  row = rig.row(LEFT)
  assert rig.feature.apply(request(row, 'Bookmark'))
  assert rig.document() == {'version': 1, 'vehicle': 'TESLA_MODEL_3', 'bindings': {
    'right_wheel_left': {'key': BOOKMARK, 'value': None, 'label': 'Bookmark'}}}
  assert rig.row(LEFT).value == 'Bookmark'
  assert not rig.feature.apply(request(row, 'End to End')), 'the row shown before the save is stale'
  rig.cp.flags = int(rig.cp.flags) | int(TeslaFlags.AOL_SCREEN_BUTTON)
  # Reserved for screen-tap AOL this drive, but still assignable: the choice applies after the next startup.
  assert rig.row(SCREEN).available and rig.row(SCREEN).reason == SCREEN_HELP + ' ' + AOL_PENDING
  current = rig.row(LEFT)
  rig.parked = False
  assert not rig.row(LEFT).available
  assert not rig.feature.apply(request(current, 'End to End'))
  rig.parked = True
  assert not rig.feature.apply(replace(request(current, 'End to End'), vehicle_fingerprint='TESLA_MODEL_Y'))
  assert not rig.feature.apply(replace(request(current, 'End to End'), vehicle_fingerprint=None))
  assert rig.document()['bindings']['right_wheel_left']['key'] == BOOKMARK
  assert rig.feature.apply(request(current, 'End to End'))


def test_unassigned_removes_a_binding_and_is_kept_over_a_default(rig):
  assert rig.choose(LEFT, 'Bookmark') and rig.choose(LEFT, 'Unassigned')
  assert rig.document()['bindings'] == {}
  assert STALK_TAP in DEFAULT_BINDINGS
  assert rig.choose(PREFIX + STALK_TAP, 'Unassigned')
  assert rig.document()['bindings'] == {STALK_TAP: {'key': NO_ACTION, 'value': None, 'label': 'Unassigned'}}
  assert rig.row(PREFIX + STALK_TAP).value == 'Unassigned'
  assert STALK_TAP not in effective_bindings(parse_assignments(rig.saved(PARAM)))
  assert rig.choose(PREFIX + STALK_TAP, 'Resume Speed Limit + Offset')
  assert rig.row(PREFIX + STALK_TAP).value == 'Resume Speed Limit + Offset'


def test_nudge_right_starts_on_cycle_driving_personality_and_can_be_changed(rig):
  right = PREFIX + 'right_wheel_right'
  assert set(DEFAULT_BINDINGS) == {STALK_TAP, 'right_wheel_right'}
  assert DEFAULT_BINDINGS['right_wheel_right'] == {'key': CYCLE_PERSONALITY, 'value': None, 'label': 'Cycle Driving Personality'}
  assert effective_bindings(parse_assignments(None))['right_wheel_right']['key'] == CYCLE_PERSONALITY
  assert rig.row(right).value == 'Cycle Driving Personality'
  assert rig.choose(right, 'Bookmark') and rig.row(right).value == 'Bookmark'
  assert effective_bindings(parse_assignments(rig.saved(PARAM)))['right_wheel_right']['key'] == BOOKMARK
  assert rig.choose(right, 'Unassigned') and rig.row(right).value == 'Unassigned'
  assert rig.document()['bindings']['right_wheel_right'] == {'key': NO_ACTION, 'value': None, 'label': 'Unassigned'}
  assert 'right_wheel_right' not in effective_bindings(parse_assignments(rig.saved(PARAM))), 'Unassigned is kept over the default'
  assert rig.choose(right, 'Cycle Driving Personality') and rig.row(right).value == 'Cycle Driving Personality'


def test_the_stalk_hold_is_fixed(rig):
  assert STALK_HOLD in FIXED_BINDINGS
  assert PREFIX + STALK_HOLD not in [row.key for row in rig.feature.rows()], "the stalk's card says what it does"
  row = replace(rig.row(PREFIX + STALK_TAP), key=PREFIX + STALK_HOLD)
  for value in ('Bookmark', 'Unassigned'):
    assert not rig.feature.apply(request(row, value))
  assert rig.saved(PARAM) is None
  rig.params.put(PARAM, json.dumps({'version': 1, 'vehicle': 'TESLA_MODEL_3', 'bindings': {
    STALK_HOLD: {'key': BOOKMARK, 'value': None, 'label': 'Bookmark'}}}).encode(), block=True)
  assert effective_bindings(parse_assignments(rig.saved(PARAM)))[STALK_HOLD]['key'] == SPEED_RESUME, 'whatever was saved for it'


@pytest.mark.parametrize('value', ['Not a choice', '', AOL_ACTION])
def test_only_listed_choices_are_saved(rig, value):
  assert not rig.choose(LEFT, value)
  assert rig.saved(PARAM) is None


def test_set_speed_to_adds_its_speed_in_the_device_units(rig):
  assert rig.choose(LEFT, 'Set Speed To')
  assert rig.document()['bindings']['right_wheel_left'] == {'key': SPEED_SET, 'value': 30, 'label': 'Set Speed To'}
  speed = rig.row(LEFT + ':speed')
  assert (speed.value, speed.unit, speed.minimum, speed.maximum, speed.step) == ('30', 'mph', 5, 90, 1.)
  assert speed.dependencies == (('IsMetric', None),) and speed.available
  assert [row.label for row in rig.feature.rows()][1:3] == ['Nudge left', 'Nudge left: set speed']
  assert speed.default_value == '30'
  assert rig.choose(LEFT + ':speed', '65')
  assert rig.document()['bindings']['right_wheel_left']['value'] == 65.
  stale = rig.row(LEFT + ':speed')
  for bad in ('4', '91', 'fast', 'nan'):
    assert not rig.feature.apply(request(stale, bad)), bad
  rig.params.put('IsMetric', b'1', block=True)
  assert not rig.feature.apply(request(stale, '70')), 'the units changed under the row'
  metric = rig.row(LEFT + ':speed')
  assert (metric.unit, metric.minimum, metric.maximum) == ('km/h', 8, 145)
  assert rig.feature.apply(request(metric, '110')) and rig.document()['bindings']['right_wheel_left']['value'] == 110.


@pytest.mark.parametrize('selected,comma', [(True, True), (True, False), (False, True)])
def test_set_speed_to_says_when_it_needs_the_switch(tmp_path, selected, comma):
  rig = Rig(tmp_path, tesla(selected=selected))
  switch(rig.params, comma)
  assert rig.row(LEFT).reason == ''
  assert rig.choose(LEFT, 'Set Speed To')
  row = rig.row(LEFT)
  assert row.value == 'Set Speed To' and row.available, 'it can be assigned either way'
  if selected and comma:
    assert row.reason == ''
  else:
    assert row.reason == SET_SPEED_NEEDS
    assert SET_SPEED_NEEDS == 'Turn on Sync dashboard set speed in Vehicle Settings to use this action.'
  assert rig.row(PREFIX + 'right_wheel_right').reason == ''
  switch(rig.params, True)
  assert (SET_SPEED_NEEDS in rig.row(LEFT).reason) is (not selected), 'the note follows the switch at once'


def test_saved_speed_explains_a_missing_cable_too(rig):
  assert rig.choose(LEFT, 'Set Speed To')
  rig.cp = tesla(cable=False)
  speed = rig.row(LEFT + ':speed')
  assert not speed.available and CABLE_MISSING in speed.reason


def test_a_speed_cannot_be_set_on_a_control_that_is_not_on_set_speed_to(rig):
  assert rig.choose(LEFT, 'Set Speed To')
  speed = request(rig.row(LEFT + ':speed'), '50')
  assert not rig.feature.apply(replace(speed, key=PREFIX + 'right_wheel_right:speed'))
  assert 'right_wheel_right' not in rig.document()['bindings']


@pytest.mark.parametrize('raw', [b'not json', b'[]', json.dumps({'version': 2, 'vehicle': 'TESLA_MODEL_3', 'bindings': {}}).encode(),
                                 json.dumps({'version': 1, 'vehicle': 'TESLA_MODEL_S', 'bindings': {}}).encode(),
                                 json.dumps({'version': 1, 'vehicle': 'TESLA_MODEL_3', 'bindings': {'unknown_control': {}}}).encode()])
def test_invalid_assignments_are_shown_and_never_overwritten(rig, raw):
  rig.params.put(PARAM, raw, block=True)
  rows = rig.feature.rows()
  assert [row.label for row in rows] == ROW_LABELS
  for row in rows:
    if row.key.startswith(PREFIX):
      assert row.value == "Saved choices can't be read" and not row.available
  assert not rig.choose(LEFT, 'Bookmark')
  assert rig.saved(PARAM) == raw


@pytest.mark.parametrize('here,there', [('TESLA_MODEL_3', 'TESLA_MODEL_Y'), ('TESLA_MODEL_Y', 'TESLA_MODEL_3')])
def test_assignments_saved_on_the_other_model_are_used_and_kept(tmp_path, here, there):
  # A Model 3 and a Model Y have the same controls: a comma moved between them keeps its assignments, and the next
  # change saves them under the car it is in.
  rig = Rig(tmp_path, tesla(here))
  saved = {'version': 1, 'vehicle': there, 'bindings': {'right_wheel_left': {'key': BOOKMARK, 'value': None, 'label': 'Bookmark'}}}
  rig.params.put(PARAM, json.dumps(saved).encode(), block=True)
  row = rig.row(LEFT)
  assert row.value == 'Bookmark' and row.available
  assert rig.choose(PREFIX + 'right_wheel_right', 'End to End')
  document = rig.document()
  assert document['vehicle'] == here
  assert document['bindings']['right_wheel_left'] == saved['bindings']['right_wheel_left']
  assert document['bindings']['right_wheel_right']['label'] == 'End to End'


def test_three_finger_tap_can_be_always_on_lateral_on_off(rig):
  row = rig.row(SCREEN)
  assert row.choices[-1] == AOL_ACTION and row.choices[:-1] == tuple(OPTIONS)
  assert AOL_ACTION not in rig.row(LEFT).choices, 'only on the tap'
  assert rig.choose(SCREEN, 'Bookmark') and rig.saved(AOL_KEY) == b'0', 'on by default, so another choice saves it off'
  assert rig.choose(SCREEN, AOL_ACTION)
  assert rig.saved(AOL_KEY) == b'1' and 'screen_three_finger_tap' not in rig.document()['bindings']
  assert rig.row(SCREEN).value == AOL_ACTION
  assert rig.choose(SCREEN, 'Bookmark')
  assert rig.saved(AOL_KEY) == b'0' and rig.row(SCREEN).value == 'Bookmark'
  assert rig.choose(SCREEN, AOL_ACTION) and rig.choose(SCREEN, 'Unassigned')
  assert rig.saved(AOL_KEY) == b'0' and rig.row(SCREEN).value == 'Unassigned'


def test_the_tap_shows_its_saved_switch(rig):
  rig.params.put(AOL_KEY, b'1', block=True)  # as startup saves it by default, or as chosen here
  assert rig.row(SCREEN).value == AOL_ACTION
  rig.params.put(AOL_KEY, b'0', block=True)
  assert rig.row(SCREEN).value == 'Unassigned'


def test_invalid_tap_switch_blocks_only_the_tap(rig):
  rig.params.put(AOL_KEY, b'bad', block=True)
  assert not rig.row(SCREEN).available and not rig.choose(SCREEN, 'Bookmark')
  assert rig.saved(PARAM) is None and rig.saved(AOL_KEY) == b'bad'
  assert rig.choose(LEFT, 'Bookmark')


def test_tap_reset_rechecks_the_separate_saved_switch(rig):
  assert rig.choose(SCREEN, 'Bookmark')
  reset = row_default(rig.row(SCREEN))
  saved = rig.saved(PARAM)
  rig.params.put(AOL_KEY, b'1', block=True)
  assert not rig.feature.apply(reset)
  assert rig.saved(PARAM) == saved


def test_tap_does_not_offer_a_speed_for_a_dormant_assignment(rig):
  assert rig.choose(SCREEN, 'Set Speed To')
  saved = rig.saved(PARAM)
  speed = row_change(rig.row(SCREEN + ':speed'))
  rig.params.put(AOL_KEY, b'1', block=True)
  assert rig.row(SCREEN).value == AOL_ACTION and SET_SPEED_NEEDS not in rig.row(SCREEN).reason
  assert SCREEN + ':speed' not in [row.key for row in rig.feature.rows()]
  assert not rig.feature.apply(speed)
  assert rig.saved(PARAM) == saved


def test_without_the_cable_the_same_controls_are_grayed_and_say_why(tmp_path):
  rig = Rig(tmp_path, tesla(cable=False))
  rows = rig.feature.rows()
  assert [row.label for row in rows] == ROW_LABELS
  assert CABLE_MISSING == 'Needs the Tesla CAN add-on cable'
  for row in rows:
    if row.key.startswith(PREFIX):
      assert not row.available and row.reason.startswith(CABLE_MISSING + '.')
  assert not rig.feature.apply(cabled_request(tmp_path))
  assert rig.saved(PARAM) is None


@pytest.mark.parametrize('make', [lambda: None, lambda: tesla('TESLA_MODEL_X'), lambda: tesla('TESLA_MODEL_S_HW1'),
                                  lambda: car.CarParams.new_message(brand='hyundai', carFingerprint='HYUNDAI_IONIQ_5', flags=8),
                                  lambda: car.CarParams.new_message(brand='toyota', carFingerprint='TOYOTA_RAV4_TSS2', flags=8)])
def test_other_cars_have_no_rows_and_nothing_is_saved_for_them(tmp_path, make):
  rig = Rig(tmp_path, make())
  assert rig.feature.rows() == []
  assert not rig.feature.apply(cabled_request(tmp_path))
  assert rig.saved(PARAM) is None
