import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.starpilot.ui.onroad_border import compact_border
from openpilot.starpilot.ui.onroad_customization import (CLUSTER_BOXES, DEFAULT_WIDGET_ORDER, RAIL_WIDGETS, STOPPED_TIMER_WIDGET, cluster_box,
                                                         compact_cluster, default_document, placement, validate_document, widget_order)
from openpilot.starpilot.ui.onroad_state import ObservationKind, OnroadAlert, OnroadState, SpeedLimitObservation, personality_bounds
from openpilot.starpilot.ui.presentation import Profile


def cluster_document():
  document = default_document()
  document['compactCluster'] = True
  return validate_document(document)


def onroad_state(document):
  return OnroadState(engaged=True, camera_available=True, speed_mps=20.0, cruise_kph=80.0,
                     speed_limit=SpeedLimitObservation(kind=ObservationKind.UNKNOWN), alert=OnroadAlert(), customization=document)


def test_preference_is_saved_only_when_on():
  document = default_document()
  assert not compact_cluster(validate_document(document))
  document['compactCluster'] = True
  assert validate_document(document)['compactCluster'] is True
  document['compactCluster'] = False
  assert 'compactCluster' not in validate_document(document)
  document['compactCluster'] = 'true'
  with pytest.raises(ValueError):
    validate_document(document)


def test_default_boxes_fit_the_full_screen_and_share_the_wheel_center():
  document = cluster_document()
  for key in CLUSTER_BOXES:
    x, y, width, height = cluster_box(document, key)
    assert 0 <= x and x + width <= 536 and 0 <= y and y + height <= 240
  centers = {key: (box[0] + box[2] / 2, box[1] + box[3] / 2)
             for key in ('steering_wheel', 'model_confidence', 'torque_bar') for box in [cluster_box(document, key)]}
  assert len(set(centers.values())) == 1
  assert centers['steering_wheel'] == (292, 198)


@pytest.mark.parametrize('size', [40, 50, 70])
def test_wheel_size_keeps_the_cluster_centered_and_on_screen(size):
  document = cluster_document()
  document['layouts']['compact']['steering_wheel']['size'] = size
  wheel, ring = cluster_box(document, 'steering_wheel'), cluster_box(document, 'model_confidence')
  assert wheel[2:] == (1.36 * size, 1.36 * size)
  assert wheel[0] + wheel[2] / 2 == pytest.approx(ring[0] + ring[2] / 2) == 292
  assert wheel[1] + wheel[3] / 2 == pytest.approx(ring[1] + ring[3] / 2)
  assert ring[1] + ring[3] <= 240


def test_saved_offsets_move_widgets_and_stay_on_screen():
  document = cluster_document()
  home = cluster_box(document, 'max_speed')
  document['layouts']['compact']['max_speed']['x'] += 30
  document['layouts']['compact']['max_speed']['y'] += 10
  assert cluster_box(document, 'max_speed')[:2] == (home[0] + 30, home[1] + 10)
  document['layouts']['compact']['max_speed']['y'] += 60
  x, y, width, height = cluster_box(document, 'max_speed')
  assert y + height == 240
  document['layouts']['compact']['conditional_mode']['y'] = 0
  assert cluster_box(document, 'conditional_mode')[1] == 0


def test_following_distance_tap_area_follows_the_layout():
  legacy = onroad_state(default_document())
  assert personality_bounds(Profile.COMPACT, legacy) == (476, 160, 536, 240)
  state = onroad_state(cluster_document())
  x, y, width, height = cluster_box(state.customization, 'following_distance')
  assert personality_bounds(Profile.COMPACT, state) == (472, y, 472 + width, y + height)
  limit = SpeedLimitObservation(kind=ObservationKind.VALID, source='dashboard', speed_limit_mps=20.0)
  shown = replace(state, speed_limit=limit, appearance=replace(state.appearance, show_speed_limit_sign=True))
  assert personality_bounds(Profile.COMPACT, shown) == (x, y, x + width, y + height)
  state.customization['layouts']['compact']['following_distance']['x'] -= 10
  assert personality_bounds(Profile.COMPACT, state)[0] == x - 10
  assert personality_bounds(Profile.LARGE, state) == personality_bounds(Profile.LARGE, legacy)


def test_border_spans_the_road_that_is_showing():
  document = default_document()
  legacy, stroke = compact_border(document)
  full, _ = compact_border(document, 536)
  assert legacy.width == 476 - 2 * stroke
  assert full.width == 536 - 2 * stroke
  assert (full.x, full.y, full.height) == (legacy.x, legacy.y, legacy.height)


def test_set_speed_no_longer_hides_driver_monitoring():
  from openpilot.starpilot.ui.onroad_dm import monitor_visible
  legacy = onroad_state(default_document())
  state = onroad_state(cluster_document())
  assert not monitor_visible(Profile.COMPACT, legacy, fresh=True, onroad=True, top_icons=True)
  assert monitor_visible(Profile.COMPACT, state, fresh=True, onroad=True, top_icons=True)


@pytest.mark.parametrize('alert,driver_camera', [('none', False), ('small', False), ('none', True)])
def test_ordered_layers_draw_cluster_widgets(alert, driver_camera):
  source = Path(__file__).parents[1] / 'onroad.py'
  method = next(node for node in ast.walk(ast.parse(source.read_text()))
                if isinstance(node, ast.FunctionDef) and node.name == '_ordered_widgets')
  seen = []
  namespace = {'CLOCK_WIDGET': 'clock', 'MODE_WIDGET': 'driving_mode_descriptions', 'NAV_CHIP_WIDGET': 'nav_chip',
               'placement': placement, 'widget_order': widget_order,
               'RAIL_WIDGETS': RAIL_WIDGETS, 'STOPPED_TIMER_WIDGET': STOPPED_TIMER_WIDGET, 'compact_cluster': compact_cluster,
               'render_rear_fog': lambda *args: None, 'compact_wheel_warning': lambda state: False,
               'manual_slc_confirmation': lambda profile, state: False, 'AlertSize': NS(NONE='none', FULL='full'),
               'CameraViewChoice': NS(NONE='none'), 'rl': NS(Rectangle=lambda *args: args)}
  exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'), namespace)
  view = NS(fonts=NS(profile='compact'), projection_viewport=None, pip_layer=None,
            navigation=NS(render=lambda state: None, render_chip=lambda state: None), personality=NS(render=lambda state: seen.append('following_distance')),
            compact_hud=NS(), compact_sidebar=NS(), _driving_mode=lambda *args: None, _clock=lambda *args: None,
            _weather=lambda *args: None, _stopped_timer=lambda *args: None)
  view.compact_cluster = NS(**{name: (lambda state, key=key: seen.append(key)) for name, key in (
    ('limit', 'speed_limit'), ('speed', 'max_speed'), ('wheel', 'steering_wheel'), ('torque', 'torque_bar'),
    ('ring', 'model_confidence'), ('mode', 'conditional_mode'))})
  document = cluster_document()
  document['widgetOrder'] = {'compact': list(DEFAULT_WIDGET_ORDER['compact'])}
  state = NS(customization=document, camera_available=True, viewport_width=536, alert=NS(size=alert), stopped_duration_s=None,
             appearance=NS(camera_view='road'))
  namespace['_ordered_widgets'](view, None, state, driver_camera=driver_camera)
  hud = ['speed_limit', 'max_speed', 'steering_wheel', 'torque_bar']
  rail = ['model_confidence', 'conditional_mode', 'following_distance']
  assert seen == ([] if driver_camera else hud + rail if alert == 'none' else rail)


def test_torque_color_warms_toward_the_limit():
  from openpilot.starpilot.ui.onroad_compact_cluster import torque_color
  calm, warm, limit = torque_color(0.2, 1), torque_color(0.85, 1), torque_color(1.0, 1)
  assert (calm.r, calm.g, calm.b) == (255, 255, 255)
  assert (warm.r, warm.g, warm.b) == (255, 176, 64)
  assert (limit.r, limit.g, limit.b) == (255, 84, 72)
  assert torque_color(1.0, 0.5).a < limit.a


def test_adjacent_camera_reaches_the_screen_edge_only_from_the_old_road_edge():
  from openpilot.starpilot.ui.onroad_customization import compact_pip_width
  assert compact_pip_width(default_document(), 0, 476) == 476
  assert compact_pip_width(cluster_document(), 0, 476) == 536
  assert compact_pip_width(cluster_document(), 0, 300) == 300


def test_wheel_and_torque_line_fill_the_open_strip():
  from openpilot.starpilot.ui.onroad_compact_cluster import WING, CompactCluster, cluster_radius
  cluster = CompactCluster(None, None, None)
  state = onroad_state(cluster_document())
  gap = cluster_radius(state.customization) + 8
  limit = SpeedLimitObservation(kind=ObservationKind.VALID, source='dashboard', speed_limit_mps=20.0)
  shown = replace(state, speed_limit=limit, appearance=replace(state.appearance, show_speed_limit_sign=True))
  fast = replace(shown, metric=True, speed_mps=33.4, cruise_kph=120.0)
  wings = []
  for case in (state, shown, fast):
    shift, wing = cluster._place(case)
    center = 292 + shift
    speed_right = cluster._speed_box(case)[2]
    right = personality_bounds(Profile.COMPACT, case)[0]
    assert 24 <= wing <= WING
    assert center - gap - wing >= speed_right + 8 - 1e-6
    assert center + gap + wing <= right - 8 + 1e-6
    wings.append(wing)
  assert wings[0] > wings[1] > wings[2] > 40
  state.customization['layouts']['compact']['steering_wheel']['x'] += 4
  assert cluster._place(state)[0] == 0
  cluster.settle(state, pinned=True)
  assert cluster._place(state) == (0, min(WING, 108 - gap))
