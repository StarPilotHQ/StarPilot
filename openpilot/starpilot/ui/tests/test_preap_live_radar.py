"""Live Radar (NAP's RadarMonitorDialog): radar status decoding, the plot math, the read-only feed and a headless render."""
from contextlib import ExitStack
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest

from openpilot.cereal import messaging
from openpilot.starpilot.ui import preap_live_radar as view
from openpilot.starpilot.ui import preap_live_radar_data as data
from openpilot.starpilot.ui.preap_live_radar_data import LiveRadarMonitor, LiveRadarStatus, RadarTrack


def bits(*indices, length=8) -> bytes:
  out = bytearray(length)
  for i in indices:
    out[i // 8] |= 1 << (i % 8)
  return bytes(out)


def radar_tracks(points=(), can_error=False, radar_fault=False, unavailable=False):
  msg = messaging.new_message("radarTracks")
  rt = msg.radarTracks
  rt.errors.canError, rt.errors.radarFault, rt.errors.radarUnavailableTemporary = can_error, radar_fault, unavailable
  pts = rt.init("points", len(points))
  for p, (tid, d, y, v, measured) in zip(pts, points, strict=True):
    p.trackId, p.dRel, p.yRel, p.vRel, p.deprecated.measured = tid, d, y, v, measured
  return msg.as_reader().radarTracks


def car_config(awd: bool, position: int, epas: int) -> bytes:
  lo = 0x08 if awd else 0
  hi = (position << 4) | (epas << 12)
  return lo.to_bytes(4, "little") + hi.to_bytes(4, "little")


def test_lamps_alerts_and_car_config_are_decoded_from_the_radar_bus_only():
  m = LiveRadarMonitor()
  s = m.update(0.0, [(0x301, bits(45, 44), 1), (0x501, bits(36, 60, 6), 1), (0x2A9, car_config(True, 2, 3), 129)])
  assert (s.hw_fail, s.sgu_fail, s.dirty) == (True, False, True)
  assert s.alerts == ("sensorBlinded", "vinValidity", "radPositionMismatch") and s.rejects == ("VIN", "POS")
  assert (s.awd, s.position, s.epas_type, s.gtw_live) == (True, 2, 3, True)
  # the car's own 0x501 on bus 0 and the radar frames on other buses are not the radar's
  s = m.update(0.1, [(0x501, bits(41), 0), (0x301, bits(46), 2), (0x2A9, car_config(False, 0, 0), 0)])
  assert s.rejects == ("VIN", "POS") and not s.sgu_fail and s.awd is True


def test_no_vin_is_decoded_or_kept():
  m = LiveRadarMonitor()
  s = m.update(0.0, [(0x2B9, b"\x10\x00\x00\x00\x005YJ", 1), (0x2B9, b"\x11SA1E2" + b"6Z", 1), (0x560, b"\x00\x01", 1)])
  assert s == LiveRadarStatus(sgu_age_s=None, tracks_age_s=None)
  assert not any("vin" in name.lower() for name in LiveRadarStatus.__dataclass_fields__)


def test_tracks_come_from_card_radar_tracks_with_its_errors():
  m = LiveRadarMonitor()
  s = m.update(1.0, [], radar_tracks([(7, 30.0, -1.5, -2.0, True), (9, 5.0, 0.4, 0.0, False)], unavailable=True))
  assert s.tracks == (RadarTrack(7, 30.0, -1.5, -2.0, True), RadarTrack(9, 5.0, pytest.approx(0.4), 0.0, False))  # ty: ignore[invalid-argument-type]
  assert s.radar_unavailable and not s.can_error and s.tracks_age_s == 0.0
  closest = s.closest()
  assert closest is not None and closest.track_id == 9 and [t.track_id for t in s.align_tracks()] == [9]
  # no new radarTracks: the last table stays, and its age grows
  assert m.update(1.5, []).tracks == s.tracks and m.status.tracks_age_s == 0.5


@pytest.mark.parametrize("status, state", [
  (LiveRadarStatus(), data.WAIT_GTW),
  (LiveRadarStatus(gtw_live=True, hw_fail=True, alerts=("vinValidity",)), data.FAULT),
  (LiveRadarStatus(gtw_live=True, radar_fault=True), data.FAULT),
  (LiveRadarStatus(gtw_live=True, can_error=True), data.CAN_ERROR),
  (LiveRadarStatus(gtw_live=True, alerts=("xwdValidity",), sgu_fail=True), data.REJECTED),
  (LiveRadarStatus(gtw_live=True, alerts=("sensorBlinded",), sgu_fail=True), data.SGU_FAULT),
  (LiveRadarStatus(gtw_live=True, radar_unavailable=True), data.UNAVAILABLE),
  (LiveRadarStatus(gtw_live=True), data.NO_TRACKS),
  (LiveRadarStatus(tracks=(RadarTrack(1, 10, 0, 0, True),)), data.LIVE),
])
def test_state_is_the_worst_condition_first(status, state):
  assert status.state == state


def test_a_table_that_stops_changing_for_five_seconds_is_frozen():
  m = LiveRadarMonitor()
  same = radar_tracks([(i, 10.0 + i, 0.0, 0.0, True) for i in range(4)])
  for t in range(50):
    s = m.update(t * 0.1, [], same)
  assert not s.table_frozen
  s = m.update(5.0, [], same)
  assert s.table_frozen and s.state == data.FROZEN
  assert not m.update(5.1, [], radar_tracks([(i, 11.0 + i, 0.0, 0.0, True) for i in range(4)])).table_frozen
  # fewer than four tracks never counts as frozen (a parked car ahead stays still)
  m = LiveRadarMonitor()
  few = radar_tracks([(1, 10.0, 0.0, 0.0, True)])
  assert not any(m.update(t * 0.1, [], few).table_frozen for t in range(80))


def test_plot_math_puts_the_car_at_the_bottom_center_and_left_on_the_left():
  rect = SimpleNamespace(x=100, y=50, width=400, height=600)
  assert view.plot_point(rect, 0, 0) == (300, 650)
  assert view.plot_point(rect, view.RANGE_M, 0) == (300, 50)
  assert view.plot_point(rect, 60, 4)[0] < 300 < view.plot_point(rect, 60, -4)[0]
  assert view.plot_point(rect, 500, 99) == view.plot_point(rect, view.RANGE_M, view.LATERAL_M)   # clamped to the edge
  ring = view.ring_points(rect, 20)
  assert ring[0] == pytest.approx((300 + 400 * 20 / 16, 650)) and ring[len(ring) // 2] == pytest.approx((300, 650 - 100))


def test_align_shows_only_the_alignment_area_sorted_by_range():
  s = LiveRadarStatus(tracks=(RadarTrack(1, 30, 0, 0, True), RadarTrack(2, 9, -0.9, 0, True), RadarTrack(3, 3, 0.2, 0, True),
                              RadarTrack(4, 8, 1.5, 0, True), RadarTrack(5, 2.4, 0, 0, True)))
  assert [t.track_id for t in view.visible_tracks(s, True)] == [3, 2]
  assert [t.track_id for t in view.visible_tracks(s, False)] == [5, 3, 4, 2, 1]
  assert view.track_cells(RadarTrack(12, 9.04, -0.5, 1.234, True)) == ("12", "9.0", "-0.50", "+1.23")


def test_chips_flag_what_is_wrong_and_stale_data():
  s = LiveRadarStatus(hw_fail=True, alerts=("vinValidity", "strRackMismatch"), awd=False, position=1, epas_type=2,
                      tracks_age_s=3.0)
  rows = dict(view.chip_rows(s))
  assert rows[view.LAMPS] == [(view.HW_FAULT, "bad"), ("SGU fault", "off"), (view.DIRTY, "off")]
  assert rows[view.REJECTS] == [("VIN", "bad"), ("XWD", "off"), ("POS", "off"), ("RACK", "bad")]
  assert rows[view.CAR_CONFIG] == [("2WD", "off"), ("Position 1", "off"), ("EPAS 2", "off")]
  assert rows[view.DATA] == [("Tracks 0", "off"), ("Age 3.0 s", "warn")]
  assert dict(view.chip_rows(LiveRadarStatus()))[view.CAR_CONFIG][0] == ("-", "off")
  assert [view.state_level(x) for x in (data.LIVE, data.REJECTED, data.FAULT)] == ["ok", "warn", "bad"]


class FakeSock:
  pass


def test_feed_subscribes_only_while_open_and_never_publishes():
  can = messaging.new_message("can", 4)
  for c, (addr, dat, src) in zip(can.can, [(0x301, bits(46), 1), (0x123, b"\x01", 1), (0x2A9, car_config(True, 0, 1), 129),
                                           (0x2B9, b"\x10" * 8, 1)], strict=True):
    c.address, c.dat, c.src = addr, dat, src
  socks = {"can": FakeSock(), "radarTracks": FakeSock()}
  feed = view.LiveRadarFeed(monotonic=lambda: 2.0)
  with patch.object(messaging, "sub_sock", side_effect=lambda name, conflate: socks[name]) as sub, \
       patch.object(messaging, "drain_sock", return_value=[can.as_reader()]) as drain, \
       patch.object(messaging, "recv_sock", return_value=messaging.new_message("radarTracks").as_reader()), \
       patch.object(messaging, "pub_sock") as pub, patch.object(messaging, "PubMaster") as pm:
    assert feed.poll() == LiveRadarStatus() and not sub.called   # closed: nothing read
    feed.open()
    s = feed.poll()
    assert sorted(c.args[0] for c in sub.call_args_list) == ["can", "radarTracks"]
    assert drain.call_args.args[0] is socks["can"]
    assert s.sgu_fail and s.awd and s.epas_type == 1 and s.tracks_age_s == 0.0
    feed.close()
    drain.reset_mock()
    feed.poll()
    assert not drain.called and not pub.called and not pm.called


def test_screen_renders_headless_with_only_the_shared_corner():
  from openpilot.starpilot.ui import shape
  from openpilot.starpilot.ui.raylib import rl
  from openpilot.system.ui.lib import application
  status = LiveRadarStatus(tracks=(RadarTrack(1, 8.0, 0.3, 0.0, True), RadarTrack(2, 50.0, -3.0, -4.0, False)), gtw_live=True,
                           alerts=("vinValidity",), awd=True, position=0, epas_type=1, tracks_age_s=0.1)
  feed = cast(view.LiveRadarFeed, SimpleNamespace(open=lambda: None, close=lambda: None, poll=lambda: status))
  with ExitStack() as stack:
    fill = stack.enter_context(patch.object(rl, "draw_rectangle_rounded"))
    stroke = stack.enter_context(patch.object(rl, "draw_rectangle_rounded_lines_ex"))
    for name in ("draw_rectangle_rec", "draw_rectangle", "draw_rectangle_lines_ex", "draw_line_ex", "draw_circle",
                 "draw_text_ex", "begin_scissor_mode", "end_scissor_mode"):
      stack.enter_context(patch.object(rl, name))
    circle = rl.draw_circle
    stack.enter_context(patch.object(application.gui_app, "font", return_value=rl.Font()))
    stack.enter_context(patch("openpilot.system.ui.lib.text_measure.measure_text_cached",
                              side_effect=lambda _f, text, size, *a: rl.Vector2(len(text) * size * .55, size)))
    stack.enter_context(patch("openpilot.system.ui.widgets.button.Button.render"))
    screen = view.create_live_radar_screen(feed)
    screen.render(rl.Rectangle(0, 0, 2160, 1080))
    assert circle.call_count == 2 and fill.called
    for call in fill.call_args_list:
      rect, roundness = call.args[0], call.args[1]
      assert roundness == 1.0 or roundness == pytest.approx(shape.roundness(rect))
    assert all(c.args[1] in (1.0, pytest.approx(shape.roundness(c.args[0], shape.RADIUS + 0.5))) for c in stroke.call_args_list)
    screen._toggle_align()
    circle.reset_mock()
    screen.render(rl.Rectangle(0, 0, 2160, 1080))
    assert circle.call_count == 1   # Align: only the track in the alignment area


def test_open_button_pushes_the_live_radar_screen():
  from openpilot.starpilot.ui import preap_actions
  from openpilot.starpilot.ui.preap_radar_feature import ACTION_KEYS, DEVICE_ONLY, LIVE_RADAR
  assert LIVE_RADAR in preap_actions.ACTIONS and LIVE_RADAR in ACTION_KEYS and LIVE_RADAR in DEVICE_ONLY
  with patch.object(preap_actions.gui_app, "push_widget") as push, \
       patch.object(view, "create_live_radar_screen", return_value="screen") as create:
    preap_actions.handle(SimpleNamespace(), SimpleNamespace(key=LIVE_RADAR))
  create.assert_called_once_with()
  push.assert_called_once_with("screen")
