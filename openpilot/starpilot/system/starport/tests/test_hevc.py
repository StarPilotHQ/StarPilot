"""H.265 is an opt-in for a car that offers nothing else; every car with an H.264 mode is chosen exactly as before."""
import itertools
from collections import deque

import pytest

from openpilot.starpilot.system.starport import hw_encoder
from openpilot.starpilot.system.starport.hw_encoder import HEVC_AUD, normalize_access_unit_hevc
from openpilot.starpilot.system.starport.session import (CODEC_H264_BP, CODEC_H265, START_CODE, VIDEO_UI_CONFIG_REPLY,
                                                         VIDEO_UI_CONFIG_REQUEST, ProjectionSession, VideoMode, choose_video_mode,
                                                         codec_config, codec_config_hevc, field, hevc_keyframe_summary,
                                                         wire_frame, wire_frame_hevc)

SC = b"\x00\x00\x00\x01"


def config(resolution, codec, margin_w=0, margin_h=0, fps=2):
  return {1: [resolution], 2: [fps], 3: [margin_w], 4: [margin_h], 10: [codec]}


def channels(*configs):
  return [{"id": 3, "video_configs": list(configs), "display_type": 0}]


# What Bugsink showed one "AndroidAuto" unit offering: every mode H.265, none H.264 (enums 8, 7, 6 are portrait).
H265_ONLY = channels(config(8, 7, 288, 1378), config(7, 7, 0, 811), config(6, 7, 0, 541), config(3, 7, 0, 360))
H264_OFFERS = [
  channels(config(2, 3, 0, 240)),
  channels(config(1, 3), config(2, 3, 0, 240), config(3, 3, 0, 360)),
  channels(config(3, 3, 0, 360), config(2, 3, 0, 240, fps=1)),
  channels(config(1, 3)),
]


def test_without_the_setting_an_h265_only_car_is_refused_with_a_hint():
  with pytest.raises(ValueError, match="supported H.264 video mode.*Developer > StarPort"):
    choose_video_mode(H265_ONLY)
  with pytest.raises(ValueError, match="supported H.264 video mode.*Developer > StarPort"):
    choose_video_mode(H265_ONLY, False)


def test_with_the_setting_an_h265_only_car_gets_the_1080p_h265_mode_inside_the_known_resolutions():
  mode = choose_video_mode(H265_ONLY, True)
  assert (mode.codec, mode.width, mode.height, mode.margin_height) == (CODEC_H265, 1920, 1080, 360)
  assert mode.as_dict()["codec"] == "H.265"


@pytest.mark.parametrize("offer", H264_OFFERS)
def test_a_car_with_an_h264_mode_is_chosen_identically_whatever_the_setting(offer):
  without, with_setting = choose_video_mode(offer), choose_video_mode(offer, True)
  assert without == with_setting and without.codec == CODEC_H264_BP
  assert "codec" not in without.as_dict()  # H.264 reports and screen files are unchanged


def test_mixed_offers_never_prefer_h265_over_h264():
  for h264, h265 in itertools.product(H264_OFFERS, [H265_ONLY, channels(config(2, 7, 0, 240))]):
    mixed = [{"id": 3, "video_configs": h264[0]["video_configs"] + h265[0]["video_configs"]}]
    assert choose_video_mode(mixed, True) == choose_video_mode(h264)


def test_h265_prefers_the_smaller_known_resolution_like_h264():
  mode = choose_video_mode(channels(config(3, 7, 0, 360), config(2, 7, 0, 240)), True)
  assert (mode.codec, mode.width, mode.height) == (CODEC_H265, 1280, 720)


def au(*kinds):
  """An Annex B H.265 access unit with the given NAL types."""
  return b"".join(SC + bytes([kind << 1, 1]) + b"\x42" * 6 for kind in kinds)


def test_hevc_codec_config_and_wire_frame_use_the_two_byte_header():
  frame = au(35, 32, 33, 34, 19)
  assert START_CODE.findall(codec_config_hevc(frame)) == [SC] * 3
  assert b"".join(bytes([kind << 1, 1]) + b"\x42" * 6 for kind in (32, 33, 34)) == codec_config_hevc(frame).replace(SC, b"")
  assert wire_frame_hevc(frame, drop_config=True) == SC + bytes([19 << 1, 1]) + b"\x42" * 6
  assert wire_frame_hevc(frame, drop_config=False) == au(32, 33, 34, 19)  # the AUD is always dropped
  assert codec_config_hevc(au(35, 1)) == b""


def test_h264_functions_are_unchanged_by_the_h265_ones():
  h264 = SC + b"\x09\xf0" + SC + b"\x67" + b"\x01" * 5 + SC + b"\x68" + b"\x02" * 3 + SC + b"\x65" + b"\x03" * 9
  assert codec_config(h264) == SC + b"\x67" + b"\x01" * 5 + SC + b"\x68" + b"\x02" * 3
  assert wire_frame(h264, drop_config=True) == SC + b"\x65" + b"\x03" * 9


def test_hevc_access_units_are_checked_like_the_h264_ones():
  keyframe = normalize_access_unit_hevc(au(32, 33, 34, 20), keyframe=True)
  assert keyframe.startswith(HEVC_AUD) and keyframe.count(SC) == 5
  assert normalize_access_unit_hevc(au(35, 1), keyframe=False).startswith(HEVC_AUD)
  # The comma's encoder emits two slices per picture; both belong to the same picture.
  assert normalize_access_unit_hevc(au(32, 33, 34, 19, 19), keyframe=True).count(SC) == 6
  assert normalize_access_unit_hevc(au(1, 1), keyframe=False).count(SC) == 3
  for bad, key in ((au(32, 33, 34), True), (au(35), False), (au(33, 34, 19), True), (au(32, 33, 34, 1), True), (au(19, 1), False)):
    with pytest.raises(RuntimeError):
      normalize_access_unit_hevc(bad, keyframe=key)
  with pytest.raises(RuntimeError):
    normalize_access_unit_hevc(b"not annex b", keyframe=False)


def test_the_hevc_encoder_class_only_changes_what_h265_needs():
  h264, hevc = hw_encoder.HardwareH264Encoder, hw_encoder.HardwareHevcEncoder
  assert (h264.max_width, h264.max_height, h264.codec_options, h264.required_abi) == (1280, 720, 0, 2)
  assert (hevc.max_width, hevc.max_height, hevc.codec_options, hevc.required_abi) == (1920, 1080, hw_encoder.OPTION_HEVC, 4)
  assert hw_encoder.OPTION_HEVC & hw_encoder.OPTION_CBR == 0


def test_h265_never_falls_back_to_another_codec(monkeypatch, tmp_path):
  monkeypatch.setattr(hw_encoder, "LIBRARY", tmp_path / "missing.so")
  events = []
  with pytest.raises(RuntimeError, match="needs H.265 and the hardware encoder could not start it"):
    hw_encoder.create_hevc_encoder(1920, 1080, bitrate_kbps=6000, margin_height=360, log=lambda *a, **k: events.append(a))
  assert events == []  # nothing was announced as started


def test_video_mode_defaults_to_h264():
  assert VideoMode(3, 0, 1280, 720, 30, 0, 240).codec == CODEC_H264_BP


def ui_config_body():
  from openpilot.starpilot.system.starport.session import field

  def insets(top, bottom):
    return field(1, top) + field(2, bottom) + field(3, 0) + field(4, 0)
  return field(1, field(1, insets(0, 541)) + field(2, insets(0, 0)) + field(3, insets(0, 0)) + field(4, 0) + field(5, 1))


def video_session(codec):
  sent, events = [], []

  class VideoSession(ProjectionSession):
    def send(self, channel: int, kind: int, body: bytes = b"", encrypted: bool = True, control: bool = False,
             *, deadline: float | None = None) -> int:
      sent.append((channel, kind, body))
      return 1

  session = VideoSession.__new__(VideoSession)
  session.audio = session.nav = None
  session.mode = VideoMode(1, 2, 720, 1280, 60, 0, 541, codec=codec)
  session.ignored_counts = {}
  session.last_ui_config = b""
  session.touch = None
  session.touch_events = deque()
  session._log = lambda name, **values: events.append(name)
  return session, sent, events


@pytest.mark.parametrize("codec", [CODEC_H265, CODEC_H264_BP])
def test_session_answers_the_ui_config_request_with_the_same_config(codec):
  session, sent, events = video_session(codec)
  body = ui_config_body()
  session.handle(1, VIDEO_UI_CONFIG_REQUEST, body)
  assert sent == [(1, VIDEO_UI_CONFIG_REPLY, body)]
  assert events[0] == "ui_config_request"


def test_repeated_ui_config_request_is_logged_once():
  session, sent, events = video_session(CODEC_H264_BP)
  session.handle(1, VIDEO_UI_CONFIG_REQUEST, ui_config_body())
  session.handle(1, VIDEO_UI_CONFIG_REQUEST, ui_config_body())
  assert events.count("ui_config_request") == 1 and len(sent) == 2


def ford_insets(right):
  return field(1, field(1, field(1, 66) + field(2, 66) + field(3, 0) + field(4, right)))


def test_ford_split_screen_moves_the_picture_into_the_visible_area_and_back():
  session, _, events = video_session(CODEC_H264_BP)
  session.mode = VideoMode(1, 1, 1280, 720, 60, 0, 132, content_left=0, content_top=66)
  session.handle(1, VIDEO_UI_CONFIG_REQUEST, ford_insets(390))
  assert (session.mode.margin_width, session.mode.content_left, session.mode.content_top) == (390, 0, 66)
  assert session.layout_changed and "layout_changed" in events
  session.layout_changed = False
  session.handle(1, VIDEO_UI_CONFIG_REQUEST, ford_insets(0))
  assert session.mode.margin_width == 0 and session.layout_changed


def test_insets_matching_the_centered_picture_do_not_restart_it():
  session, _, _ = video_session(CODEC_H264_BP)
  session.mode = VideoMode(1, 1, 1280, 720, 60, 200, 0)
  session.handle(1, VIDEO_UI_CONFIG_REQUEST, field(1, field(1, field(1, 0) + field(2, 0) + field(3, 100) + field(4, 100))))
  assert session.mode.content_left is None and not session.layout_changed


def test_insets_that_change_the_height_are_not_applied():
  session, _, events = video_session(CODEC_H264_BP)
  session.mode = VideoMode(1, 1, 1280, 720, 60, 0, 132, content_left=0, content_top=66)
  session.handle(1, VIDEO_UI_CONFIG_REQUEST, field(1, field(1, field(1, 0) + field(2, 0) + field(3, 0) + field(4, 390))))
  assert session.mode.margin_width == 0 and not session.layout_changed and "ui_config_unapplied" in events


def test_ui_config_insets_reads_the_margins():
  from openpilot.starpilot.system.starport.session import field, ui_config_insets
  from openpilot.starpilot.system.starport.wire import parse_fields
  insets = field(1, 66) + field(2, 66) + field(3, 0) + field(4, 390)
  assert ui_config_insets(parse_fields(field(1, field(1, insets)))) == {"top": 66, "bottom": 66, "left": 0, "right": 390}
  assert ui_config_insets({}) == {}
  assert ui_config_insets({1: [5]}) == {}


def test_keyframe_summary_reads_tier_and_level_through_emulation_prevention():
  sps_main = bytes([33 << 1, 1, 0x01, 0x01, 0x60, 0, 0, 3, 0, 0x90, 0, 0, 3, 0, 0, 3, 0, 123, 0xA0])
  sps_high = bytes([33 << 1, 1, 0x01, 0x21, 0x60, 0, 0, 3, 0, 0x90, 0, 0, 3, 0, 0, 3, 0, 150, 0xA0])
  frame = SC + bytes([32 << 1, 1, 5]) + SC + sps_main + SC + bytes([34 << 1, 1, 7]) + SC + bytes([19 << 1, 1, 9])
  assert hevc_keyframe_summary(frame) == {"nal_types": [32, 33, 34, 19], "tier": "main", "profile": 1, "level": 4.1}
  assert hevc_keyframe_summary(SC + sps_high)["tier"] == "high"
  assert hevc_keyframe_summary(SC + sps_high)["level"] == 5.0


@pytest.fixture(scope="module")
def identity(tmp_path_factory):
  from openpilot.starpilot.system.starport.tests.fake_head_unit import make_identity
  return make_identity(tmp_path_factory.mktemp("identity"))


def logging_session(identity, codec, test_mode):
  import socket
  from openpilot.starpilot.system.starport.session import AV_MEDIA_ACK, field
  events = []

  class TestModeSession(ProjectionSession):
    def send(self, channel: int, kind: int, body: bytes = b"", encrypted: bool = True, control: bool = False,
             *, deadline: float | None = None) -> int:
      return 1

  peer, _ = socket.socketpair()
  session = TestModeSession(peer, str(identity["phone_cert"]), str(identity["phone_key"]),
                            lambda name, **values: events.append((name, values)))
  session.mode = VideoMode(1, 2, 720, 1280, 60, 0, 541, codec=codec)
  session.focused, session.window, session.keyframe_test = True, 16, test_mode
  h264 = b"".join(SC + bytes([kind, 1]) for kind in (0x09, 0x67, 0x68, 0x65))
  keyframe = au(35, 32, 33, 34, 19) if codec == CODEC_H265 else h264
  session.send_frame(keyframe, 1000, keyframe=True)
  session.handle(1, AV_MEDIA_ACK, field(1, session.session_id) + field(2, 1))
  return session, [event for event in events if event[0] in ("video_frame_sent", "video_ack")]


def test_keyframe_test_logs_frames_and_acks_only_for_h265(identity):
  session, logged = logging_session(identity, CODEC_H265, True)
  assert session.keyframe_test_active()
  assert [name for name, _ in logged] == ["video_frame_sent", "video_ack"]
  frame = logged[0][1]
  assert frame["keyframe"] and frame["config_bytes"] > 0 and frame["timestamp_us"] == 1000
  assert frame["nal_types"][-1] == 19
  assert logged[1][1] == {"session": session.session_id, "count": 1, "pending": len(session.pending)}


@pytest.mark.parametrize("codec,test_mode", [(CODEC_H265, False), (CODEC_H264_BP, True), (CODEC_H264_BP, False)])
def test_without_keyframe_test_nothing_extra_is_logged(identity, codec, test_mode):
  session, logged = logging_session(identity, codec, test_mode)
  assert not session.keyframe_test_active() and logged == []


def test_keyframe_test_logging_is_bounded(identity):
  from openpilot.starpilot.system.starport import session as session_module
  session, _ = logging_session(identity, CODEC_H265, True)
  session.test_frames_logged = session_module.TEST_FRAMES_LOGGED
  session.test_acks_logged = session_module.TEST_ACKS_LOGGED
  events = []
  session._log = lambda name, **values: events.append(name)
  session.send_frame(au(35, 32, 33, 34, 19), 2000, keyframe=True)
  from openpilot.starpilot.system.starport.session import AV_MEDIA_ACK, field
  session.handle(1, AV_MEDIA_ACK, field(1, session.session_id) + field(2, 1))
  assert "video_frame_sent" not in events and "video_ack" not in events


def test_keyframe_test_is_off_unless_saved_as_true(tmp_path):
  import json
  from openpilot.starpilot.system.starport.identity import load_config
  path = tmp_path / "config.json"
  assert load_config(path)["keyframe_test"] is False
  for saved, expected in (("true", False), (1, False), (True, True)):
    path.write_text(json.dumps({"keyframe_test": saved}))
    assert load_config(path)["keyframe_test"] is expected


def test_tall_hevc_picks_the_1080x1920_mode_only_when_switched_on():
  assert (choose_video_mode(H265_ONLY, True).width, choose_video_mode(H265_ONLY, True).height) == (1920, 1080)
  mode = choose_video_mode(H265_ONLY, True, True)
  assert (mode.codec, mode.config_index, mode.width, mode.height, mode.margin_height) == (CODEC_H265, 1, 1080, 1920, 811)


@pytest.mark.parametrize("offer", H264_OFFERS + [channels(config(7, 3, 0, 811), config(2, 3, 0, 240))])
def test_tall_hevc_never_changes_an_h264_car(offer):
  assert choose_video_mode(offer, True, True) == choose_video_mode(offer)
