import socket
from types import SimpleNamespace

import numpy as np

from openpilot.starpilot.audio import starport_alerts as alerts


def test_alert_tap_and_preview_use_car_volume_and_restore_music(tmp_path, monkeypatch):
  # macOS has a shorter path limit and no Linux abstract sockets.
  monkeypatch.chdir(tmp_path)
  monkeypatch.setattr(alerts, 'ADDRESS', 'alerts.sock')
  mixer = alerts.AlertMixer.open()
  tap = alerts.AlertTap()
  music = np.full((4, 2), 8000, dtype='<i2').tobytes()
  owner = SimpleNamespace(current_sound=1, current_sound_frame=2, loaded_sounds={1: np.array([0.5, -0.5])})
  try:
    tap.capture(owner)
    expected = [[10192, 10192], [-6192, -6192], [8000, 8000], [8000, 8000]]
    assert np.frombuffer(mixer.mix(music, 50, True), dtype='<i2').reshape(-1, 2).tolist() == expected
    tap.capture(owner)
    assert mixer.mix(music, 50, True) == music

    for duck, duck_level, expected_ducked in (
      (True, 50, [[12192, 12192], [-4192, -4192], [8000, 8000], [8000, 8000]]),
      (True, 0, [[8192, 8192], [-8192, -8192], [8000, 8000], [8000, 8000]]),
      (True, 100, [[16192, 16192], [-192, -192], [8000, 8000], [8000, 8000]]),
      (False, 0, [[16192, 16192], [-192, -192], [8000, 8000], [8000, 8000]]),
    ):
      tap.cursor = 0
      tap.capture(owner)
      assert np.frombuffer(mixer.mix(music, 50, duck, duck_level), dtype='<i2').reshape(-1, 2).tolist() == expected_ducked

    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
      client.sendto(alerts.PREVIEW, alerts.ADDRESS)
    silent = bytes(len(mixer.preview) * 2)
    played = np.frombuffer(mixer.mix(silent, 100, False), dtype='<i2').reshape(-1, 2)
    assert played.any()
    np.testing.assert_array_equal(played[:, 0], np.frombuffer(mixer.preview, dtype='<i2'))
    np.testing.assert_array_equal(played[:, 0], played[:, 1])
    assert mixer.mix(music, 100, True) == music
  finally:
    mixer.sock.close()
    if tap.sock is not None:
      tap.sock.close()


def test_mute_comma_speaker_requires_active_starport(tmp_path, monkeypatch):
  from openpilot.starpilot.soloist import preferences
  from openpilot.starpilot.soloist.paths import Layout

  monkeypatch.chdir(tmp_path)
  monkeypatch.setattr(alerts, 'ADDRESS', 'alerts.sock')
  layout = Layout(tmp_path / 'soloist')
  preferences.set_enabled(True, layout)
  preferences.save(preferences.Preferences(output='starport', car_alerts=True, alert_volume=70, mute_comma_alerts=True), layout)
  mixer = alerts.AlertMixer.open()
  tap = alerts.AlertTap()
  try:
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is True

    preferences.save(preferences.Preferences(output='starport', car_alerts=True, alert_volume=0, mute_comma_alerts=True), layout)
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is False

    preferences.save(preferences.Preferences(output='starport', car_alerts=True, alert_volume=70, mute_comma_alerts=False), layout)
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is False

    preferences.save(preferences.Preferences(output='starport', car_alerts=False, alert_volume=70, mute_comma_alerts=True), layout)
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is False

    preferences.save(preferences.Preferences(output='bluetooth', car_alerts=True, alert_volume=70, mute_comma_alerts=True), layout)
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is False

    preferences.save(preferences.Preferences(output='starport', car_alerts=True, alert_volume=70, mute_comma_alerts=True), layout)
    preferences.set_enabled(False, layout)
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is False

    preferences.set_enabled(True, layout)
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is True
    mixer.sock.close()
    assert alerts.should_mute_comma_speaker(tap, layout=layout) is False
  finally:
    mixer.sock.close()
    if tap.sock is not None:
      tap.sock.close()


def test_paused_music_plays_alerts_over_silence_only_when_car_can_take_them(tmp_path, monkeypatch):
  from openpilot.starpilot.soloist import preferences
  from openpilot.starpilot.system.starport import media_audio as ma

  monkeypatch.chdir(tmp_path)
  monkeypatch.setattr(alerts, 'ADDRESS', 'alerts.sock')
  monkeypatch.setattr(ma.PipeSource, 'active', lambda self, now: True)
  monkeypatch.setattr(ma.PipeSource, 'read', lambda self, limit: b'')
  prefs = preferences.Preferences(output='starport', car_alerts=True, alert_volume=100, duck_alerts=False)
  monkeypatch.setattr(preferences, 'load', lambda layout=None: prefs)
  now = [10.0]
  source = ma.AlertPipeSource(tmp_path / 'pipe', lambda: True, lambda *a, **k: None, clock=lambda: now[0])
  tap = alerts.AlertTap()
  owner = SimpleNamespace(current_sound=1, current_sound_frame=2, loaded_sounds={1: np.array([0.5, -0.5])})
  try:
    source.active(now[0])
    assert source.mixer is None and not tap.connected()

    source.deliverable = True
    source.active(now[0])
    assert tap.connected()
    assert source.read(4096) == b''
    now[0] += 0.1
    tap.capture(owner)
    played = np.frombuffer(source.read(4096), dtype='<i2').reshape(-1, 2)
    assert played.tolist() == [[16384, 16384], [-16384, -16384]]

    source.deliverable = False
    source.active(now[0])
    assert source.mixer is None and not tap.connected()
  finally:
    source.close()
    if tap.sock is not None:
      tap.sock.close()
