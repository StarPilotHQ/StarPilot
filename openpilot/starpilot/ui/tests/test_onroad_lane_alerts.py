from types import SimpleNamespace as NS

import pytest

from openpilot.selfdrive.selfdrived.events import Alert, EVENTS, ET, EventName
from openpilot.starpilot.ui.onroad_lane_alerts import lateral_lane_alert
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert


def sources(state='preLaneChange', direction='left'):
  return {'car': NS(canValid=True, canTimeout=False, leftBlindspot=False, rightBlindspot=False),
          'control': NS(latActive=True), 'selfdrive': NS(enabled=False),
          'model': NS(meta=NS(laneChangeState=state, laneChangeDirection=direction))}


@pytest.mark.parametrize('state,direction,blocked,event', [
  ('preLaneChange', 'left', False, 'preLaneChangeLeft'),
  ('preLaneChange', 'right', False, 'preLaneChangeRight'),
  ('preLaneChange', 'left', True, 'laneChangeBlocked'),
  ('laneChangeStarting', 'right', False, 'laneChange'),
  ('laneChangeFinishing', 'left', False, 'laneChange'),
])
def test_lateral_only_uses_original_warning_text(state, direction, blocked, event):
  data = sources(state, direction)
  data['car'].leftBlindspot = blocked
  alert = lateral_lane_alert(OnroadAlert(), **data)
  native = EVENTS[getattr(EventName, event)][ET.WARNING]
  assert isinstance(native, Alert)
  assert (alert.text1, alert.text2, alert.alert_type) == (native.alert_text_1, native.alert_text_2, event + '/warning')


@pytest.mark.parametrize('missing', ['car', 'control', 'model', 'selfdrive'])
def test_missing_display_source_does_not_invent_lane_notice(missing):
  data = sources()
  data[missing] = None
  assert lateral_lane_alert(OnroadAlert(), **data) == OnroadAlert()


def test_existing_alerts_and_actual_steering_state_take_priority():
  data = sources()
  existing = OnroadAlert(AlertSize.FULL, 'TAKE CONTROL', 'Communication Issue', True)
  assert lateral_lane_alert(existing, **data) is existing
  data['control'].latActive = False
  assert lateral_lane_alert(OnroadAlert(), **data) == OnroadAlert()
  data['control'].latActive = True
  data['selfdrive'].enabled = True
  assert lateral_lane_alert(OnroadAlert(), **data) == OnroadAlert()
  data['selfdrive'].enabled = False
  data['car'].canTimeout = True
  assert lateral_lane_alert(OnroadAlert(), **data) == OnroadAlert()


@pytest.mark.parametrize('state,direction', [('off', 'left'), ('preLaneChange', 'none')])
def test_no_notice_for_blinkers_without_lane_change_intent(state, direction):
  assert lateral_lane_alert(OnroadAlert(), **sources(state, direction)) == OnroadAlert()


@pytest.mark.parametrize('side,index,kind,title', [
  ('left', 1, 'turnLeft/info', 'Turning Left'), ('right', 2, 'turnRight/info', 'Turning Right'),
])
def test_compact_aol_turn_requires_matching_model_and_signal(side, index, kind, title):
  from openpilot.starpilot.ui.onroad_lane_alerts import turn_notice
  car = NS(gearShifter='drive', leftBlinker=side == 'left', rightBlinker=side == 'right')
  scores = [0., 0., 0., 0., 0.]
  model = NS(meta=NS(laneChangeState='off', desireState=scores))
  scores[3-index] = 1.
  assert turn_notice(car, model, '').size == AlertSize.NONE
  scores[3-index] = 0.
  scores[index] = .5
  assert turn_notice(car, model, '').size == AlertSize.NONE
  scores[index] = .95
  notice = turn_notice(car, model, '')
  assert (notice.text1, notice.alert_type) == (title, kind)
  scores[index] = .45
  assert turn_notice(car, model, kind) == notice
  for value in (.2, float('nan')):
    scores[index] = value
    assert turn_notice(car, model, kind).size == AlertSize.NONE
  scores[index] = 1.
  model.meta.laneChangeState = 'preLaneChange'
  assert turn_notice(car, model, kind).size == AlertSize.NONE
  model.meta.laneChangeState = 'off'
  car.gearShifter = 'reverse'
  assert turn_notice(car, model, kind).size == AlertSize.NONE
  car.gearShifter = 'drive'
  car.leftBlinker = car.rightBlinker = True
  assert turn_notice(car, model, kind).size == AlertSize.NONE
