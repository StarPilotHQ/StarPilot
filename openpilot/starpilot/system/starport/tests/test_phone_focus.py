from types import SimpleNamespace

from openpilot.starpilot.system.starport.session import (AV_STOP_INDICATION, INPUT_EVENT, VIDEO_FOCUS_REQUEST,
                                                         ProjectionSession)


def make_session(phone_focus: bool):
  session = ProjectionSession.__new__(ProjectionSession)
  session.focused, session.allow_projection, session.media_started = True, True, True
  session.focus_requested_at = session.focus_granted_at = session.focus_changed_at = session.grace_frame = session.touch = None
  session.frames_sent = session.acked = session.input_events = 0
  session.session_id = 1
  session.mode = SimpleNamespace(channel=3, config_index=0)
  session.input_channel = 4
  session.phone_focus = phone_focus
  session.keys = SimpleNamespace(decode=lambda data: [])
  session.media_control = None
  session.audio = session.nav = None
  session.sent, session.events = [], []
  session.send = lambda channel, kind, body=b"", **kwargs: session.sent.append((channel, kind))
  session._log = lambda name, **values: session.events.append(name)
  return session


def test_focus_loss_stops_video_and_first_touch_asks_for_the_screen_once():
  session = make_session(True)
  session._handle_focus(2, 0)
  assert session.sent == [(3, AV_STOP_INDICATION)]
  session.handle(4, INPUT_EVENT, b"")
  session.handle(4, INPUT_EVENT, b"")
  assert session.sent.count((3, VIDEO_FOCUS_REQUEST)) == 1
  assert "focus_reclaim" in session.events


def test_standard_profile_keeps_old_focus_behavior():
  session = make_session(False)
  session._handle_focus(2, 0)
  session.handle(4, INPUT_EVENT, b"")
  assert session.sent == []

