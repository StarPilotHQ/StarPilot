import json
import pytest
import tempfile
from pathlib import Path

from openpilot.starpilot.system.starport.projection_slc_action import MAX_AGE_NS, SlcActionReceiver, SlcActionSender
from openpilot.starpilot.ui.onroad_state import SlcActionKind, SlcUiRequest


def test_request_round_trips_and_malformed_input_is_dropped():
  # AF_UNIX paths are short on macOS; pytest's tmp_path is not.
  with tempfile.TemporaryDirectory(dir='/tmp') as directory:
    path = Path(directory) / 's.sock'
    receiver, sender = SlcActionReceiver(path), SlcActionSender(path)
    try:
      request = SlcUiRequest(SlcActionKind.ADOPT, 'drive-1', 7, 9, 22.0)
      assert sender.send(request)
      sender.sock.sendto(b'not json', str(path))
      sender.sock.sendto(b'{"kind": "explode"}', str(path))
      assert receiver.drain() == [request]
      assert receiver.drain() == []
    finally:
      sender.close()
      receiver.close()


def test_experimental_request_round_trips_and_rejects_malformed_values():
  from openpilot.starpilot.ui.onroad_state import OnroadRequest
  now = 2 * MAX_AGE_NS
  with tempfile.TemporaryDirectory(dir='/tmp') as directory:
    path = Path(directory) / 's.sock'
    receiver, sender = SlcActionReceiver(path), SlcActionSender(path, clock=lambda: now)
    try:
      # The native token is not visible to the projection and is not sent.
      assert sender.send(OnroadRequest('set_experimental', True, 'projection-token'))
      assert not sender.send(OnroadRequest('set_experimental', None))
      assert not sender.send(OnroadRequest('open_settings', True))
      sender.sock.sendto(b'{"kind": "set_experimental", "value": "yes", "requested": 1}', str(path))
      sender.sock.sendto(b'{"kind": "set_experimental", "value": false}', str(path))
      sender.sock.sendto(b'{"kind": "set_experimental", "value": false, "requested": true}', str(path))
      sender.sock.sendto(b'[1]', str(path))
      assert receiver.drain(now) == [OnroadRequest('set_experimental', True)]
      sender.sock.sendto(json.dumps({'kind': 'set_experimental', 'value': False,
                                     'requested': now - MAX_AGE_NS - 1}).encode(), str(path))
      assert receiver.drain(now) == []
    finally:
      sender.close()
      receiver.close()


def _native_session(experimental_enabled, binding):
  from types import SimpleNamespace as NS
  from unittest.mock import Mock
  from openpilot.starpilot.favorites.actions import EXPERIMENTAL
  from openpilot.starpilot.ui import runtime_app
  session = runtime_app.StarShellSession.__new__(runtime_app.StarShellSession)
  session.snapshot = Mock(return_value=NS(onroad=NS(experimental_enabled=experimental_enabled)))
  session._native_favorite_actions = lambda: {EXPERIMENTAL: binding} if binding is not None else {}
  session._unavailable = Mock()
  session.slc_actions = Mock()
  return session


def _binding(available=True, result=True):
  from types import SimpleNamespace as NS
  from unittest.mock import Mock
  return NS(available=available, invoke=Mock(return_value=result), token='native')


@pytest.mark.parametrize('started,replay', [(True, None), (False, None), (True, 1)])
def test_native_poll_rejects_retired_mode_and_only_routes_live_speed_limits(monkeypatch, started, replay):
  from types import SimpleNamespace as NS
  from unittest.mock import Mock
  from openpilot.starpilot.ui import runtime_app
  from openpilot.starpilot.ui.onroad_state import OnroadRequest
  slc = SlcUiRequest(SlcActionKind.ACCEPT, 'drive-1', 7, 9, 22.0)
  session = _native_session(False, _binding())
  session._projection_slc = NS(drain=lambda _now: [OnroadRequest('set_experimental', True), slc])
  session._projection_experimental = Mock()
  monkeypatch.setattr(runtime_app, 'ui_state', NS(started=started, replay_clock=replay))
  session._poll_projection_slc(0)
  session._projection_experimental.assert_not_called()
  if started and replay is None:
    session.slc_actions.dispatch.assert_called_once_with(slc)
  else:
    session.slc_actions.dispatch.assert_not_called()


def test_projected_wheel_tap_hits_the_drawn_wheel_on_a_1280x720_head_unit():
  from dataclasses import replace
  from openpilot.starpilot.system.starport.projection_geometry import projection_geometry
  from openpilot.starpilot.system.starport.projection_layout import default_layout_for_viewport, projection_customization
  from openpilot.starpilot.ui.onroad_customization import default_document, offset, widget_size
  from openpilot.starpilot.ui.onroad_state import OnroadInput, OnroadRequest, OnroadState, SpeedLimitObservation
  geometry = projection_geometry(1280, 720)
  width = geometry.logical_width
  assert width == 1920
  customization = projection_customization(default_layout_for_viewport((width, geometry.logical_height)), default_document())
  state = replace(OnroadState(True, True, 15, 80, SpeedLimitObservation()), customization=customization,
                  experimental_available=True, viewport_width=width)
  # Where SteeringWheelWidget.render draws it on a canvas `width` wide.
  dx, dy = offset(customization, 'large', 'steering_wheel')
  size, _ = widget_size(customization, 'large', 'steering_wheel')
  x, y = width - 146 - 96 + dx + size / 2, 45 + dy + size / 2
  emitted = []
  gesture = OnroadInput(emitted.append)
  gesture.press(x, y, state)
  assert gesture.claimed
  gesture.release(x, y, state)
  assert emitted == [OnroadRequest('set_experimental', True, '')]
  # The comma's default width put the target off the drawn wheel.
  gesture.press(x, y, replace(state, viewport_width=2160.0))
  assert not gesture.claimed


def test_projected_taps_tolerate_touchscreen_drift():
  from dataclasses import replace
  from openpilot.starpilot.system.starport.projection_geometry import projection_geometry
  from openpilot.starpilot.system.starport.projection_layout import default_layout_for_viewport, projection_customization
  from openpilot.starpilot.ui.onroad_customization import default_document, offset, widget_size
  from openpilot.starpilot.ui.onroad_state import OnroadInput, OnroadRequest, OnroadState, SpeedLimitObservation
  geometry = projection_geometry(1280, 720)
  width = geometry.logical_width
  customization = projection_customization(default_layout_for_viewport((width, geometry.logical_height)), default_document())
  state = replace(OnroadState(True, True, 15, 80, SpeedLimitObservation()), customization=customization,
                  experimental_available=True, viewport_width=width)
  dx, dy = offset(customization, 'large', 'steering_wheel')
  size, _ = widget_size(customization, 'large', 'steering_wheel')
  x, y = width - 146 - 96 + dx + size / 2, 45 + dy + size / 2
  emitted = []
  gesture = OnroadInput(emitted.append, slop=30)
  gesture.press(x, y, state)
  gesture.move(x + 12, y - 9, state)
  gesture.release(x + 15, y - 12, state)
  assert emitted == [OnroadRequest('set_experimental', True, '')]
  gesture.press(x, y, state)
  gesture.release(x + 40, y, state)
  assert len(emitted) == 1
