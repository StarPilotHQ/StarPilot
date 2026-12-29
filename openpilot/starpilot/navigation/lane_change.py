"""Additional evidence required for an unsignalled route lane change."""

from openpilot.cereal import log
from openpilot.starpilot.lateral.adjacent_lane_evidence import MIN_MARKING_PROB
from openpilot.starpilot.lateral.auto_lane_change import auto_trigger_engaged, boottime_ns
from openpilot.starpilot.lateral.lane_change_preferences import DEFAULT_LANE_WIDTH_M
from openpilot.starpilot.navigation.notification import current_frame
from openpilot.starpilot.speed_limits.map_source import MATCHED, copy_frame


def divided_road(sm, now_boot_ns):
  # Width alone cannot distinguish an adjacent lane from opposing traffic.
  try:
    road = sm['mapdOut']
    frame = copy_frame(road, event_valid=sm.valid['mapdOut'], event_boot_ns=sm.logMonoTime['mapdOut'])
    return (sm.alive['mapdOut'] and frame.event_valid and frame.status in MATCHED and frame.tile_loaded and
            frame.way_id > 0 and frame.way_selection == 'current' and current_frame(frame, now_boot_ns) and
            road.oneWay and road.lanes >= 2 and road.directionalLanes == road.lanes)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def marked_lane(model, direction, width):
  # auto_evidence already checks all point arrays and the median widths. Also require ordered markings near the car.
  inner, outer, edge = (1, 0, 0) if direction < 0 else (2, 3, 1)
  minimum = max(DEFAULT_LANE_WIDTH_M, width)
  return (model.laneLineProbs[inner] >= MIN_MARKING_PROB and model.laneLineProbs[outer] >= MIN_MARKING_PROB and
          all(minimum <= direction * (model.laneLines[outer].y[i] - model.laneLines[inner].y[i]) <= 4.572 and
              direction * (model.roadEdges[edge].y[i] - model.laneLines[inner].y[i]) >= minimum
              for i in (0, 8, 12)))


def select_desire(sm, intent, helper, now_ns, *, supported, model_stop, stop_ahead, side_turn):
  previous_step = intent.key
  desire = intent.select(sm, now_ns, helper.desire, supported=supported, model_stop=model_stop,
                         waiting_for_lane=helper.waiting_for_lane(sm['carState']), stop_ahead=stop_ahead, side_turn=side_turn)
  # A route lane change is queued one frame before inference. Recheck the request against the new inputs.
  confirmed = helper.lane_change_state != log.LaneChangeState.laneChangeStarting
  if helper.nav_direction and (intent.key != previous_step or
                               not helper.nav_allowed(sm['carState'], intent.lane_request, now_ns, confirmed=confirmed) or
                               not auto_trigger_engaged(sm, helper.policy, openpilot_longitudinal=True, now_mono_ns=now_ns) or
                               not divided_road(sm, boottime_ns())):
    intent.lane_request = 0
    return log.Desire.none
  return desire
