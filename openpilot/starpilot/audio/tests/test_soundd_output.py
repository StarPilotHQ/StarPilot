"""Actual soundd load, alert service, stream configuration and audio callback."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np
import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ui import soundd
from openpilot.starpilot.audio.sound_pack import DEFAULT_PACK, SoundPackLoader, read_wav


@pytest.mark.parametrize("device,ambient,base", [("tici", 30, 10), ("tizi", 30, 10), ("mici", 22, 20)])
def test_device_ambient_volume_curve(device, ambient, base):
  import importlib

  try:
    with patch.object(soundd.HARDWARE, "get_device_type", return_value=device):
      importlib.reload(soundd)
      daemon = soundd.Soundd.__new__(soundd.Soundd)
      for db in (0, ambient, ambient + 15, ambient + 30, 100):
        fraction = max(0., min(1., (db - ambient) / 30))
        expected = base ** (0.1 + fraction * 0.9 - 1)
        assert daemon.calculate_volume(db) == pytest.approx(expected)
  finally:
    importlib.reload(soundd)


@pytest.mark.parametrize("raw", [None, b"", b"default", b"Frog", b"frogpilot", b"missing", b"\xff"])
def test_default_repair_persists_and_flows_through_actual_stream(tmp_path, raw):
  params = Params(str(tmp_path / "params"))
  if raw is not None:
    Path(params.get_param_path("SoundPack")).write_bytes(raw)
  daemon = soundd.Soundd(params, pack_root=tmp_path / "packs")
  assert params.get("SoundPack") == DEFAULT_PACK
  root = Path(soundd.__file__).resolve().parents[1] / "assets/sounds_starpilot"
  class Stream:
    def __init__(self, **kw):
      self.kw = kw
  device = NS(_terminate=lambda: None, _initialize=lambda: None, OutputStream=Stream)
  stream = daemon.get_stream(device)
  assert stream.kw["samplerate"] == 48000 and stream.kw["channels"] == 1
  assert stream.kw["blocksize"] == 4096
  for alert in (soundd.AudibleAlert.engage, soundd.AudibleAlert.disengage,
                soundd.AudibleAlert.prompt, soundd.AudibleAlert.warningSoft, soundd.AudibleAlert.warningImmediate):
    daemon.current_alert = soundd.AudibleAlert.none
    class State:
      updated = {"selfdriveState": True}
      logMonoTime = {}
      valid = {"selfdriveState": True}
      alive = {"selfdriveState": True}
      def __init__(self, sound):
        self.sound = sound
      def __getitem__(self, service):
        return NS(alertSound=NS(raw=self.sound), alertType='')
    daemon.get_audible_alert(State(alert))
    daemon.current_volume = .5
    output = np.zeros((4096, 1), np.float32)
    with patch("pathlib.Path.open", side_effect=AssertionError("callback file IO")):
      stream.kw["callback"](output, 4096, None, None)
    assert np.isfinite(output).all() and np.max(np.abs(output)) <= .5 and np.any(output != 0)
    logical = soundd.sound_list[alert][0]
    from openpilot.starpilot.audio.sound_pack import BUILTIN_FILES
    expected = read_wav(root / BUILTIN_FILES[logical])
    np.testing.assert_array_equal(output[:, 0], expected[:4096] * .5)


def test_warning_assets_are_distinct_and_loop_finishes(tmp_path):
  daemon = soundd.Soundd(Params(str(tmp_path / "params")), pack_root=tmp_path / "packs")
  alerts = (soundd.AudibleAlert.promptRepeat, soundd.AudibleAlert.warningSoft, soundd.AudibleAlert.warningImmediate)
  rms, peak, waveforms = [], [], []
  for alert in alerts:
    samples = daemon.loaded_sounds[alert]
    rms.append(float(np.sqrt(np.mean(samples ** 2))))
    peak.append(float(np.max(np.abs(samples))))
    assert np.isfinite(samples).all() and 0 < rms[-1] <= peak[-1] < 1
    waveforms.append(samples.tobytes())
    daemon.update_alert(alert)
    daemon.current_sound_frame, daemon.current_volume = 0, 1.
    output = np.zeros((len(samples) * 2 + 4096, 1), np.float32)
    daemon.callback(output, len(output), None, None)
    np.testing.assert_array_equal(output[:len(samples), 0], samples)
    np.testing.assert_array_equal(output[len(samples):2*len(samples), 0], samples)
    daemon.update_alert(soundd.AudibleAlert.none)
    tail = np.zeros((len(samples), 1), np.float32)
    daemon.callback(tail, len(tail), None, None)
    assert daemon.current_alert == soundd.AudibleAlert.none
    output.fill(1)
    daemon.callback(output, len(output), None, None)
    assert not np.any(output)
  assert len(set(waveforms)) == len(alerts)


def test_builtin_loading_does_not_require_stock_and_damaged_clip_uses_stock(tmp_path):
  from openpilot.starpilot.audio.sound_pack import BUILTIN_FILES
  params = Params(str(tmp_path / "params"))
  params.put("SoundPack", DEFAULT_PACK, block=True)
  actual = Path(soundd.__file__).resolve().parents[1] / "assets"
  stock = tmp_path / "assets/sounds"
  builtin = stock.parent / "sounds_starpilot"
  builtin.mkdir(parents=True)
  for name in set(BUILTIN_FILES.values()):
    (builtin / name).write_bytes((actual / "sounds_starpilot" / name).read_bytes())
  loader = SoundPackLoader(params, stock, tmp_path / "packs")
  loaded = loader.refresh(("engage.wav", "warning.wav"), 0)
  assert loaded is not None
  assert np.any(loaded["engage.wav"])
  stock.mkdir()
  (stock / "engage.wav").write_bytes((actual / "sounds/engage.wav").read_bytes())
  (builtin / "engage.wav").write_text("version https://git-lfs.github.com/spec/v1\n")
  restored = loader.refresh(("engage.wav", "warning.wav"), 1)
  assert restored is not None
  np.testing.assert_array_equal(restored["engage.wav"], read_wav(stock / "engage.wav"))
  np.testing.assert_array_equal(restored["warning.wav"], loaded["warning.wav"])


@pytest.mark.parametrize("name", ["stock", "custom"])
def test_valid_explicit_pack_survives_restart(tmp_path, name):
  params = Params(str(tmp_path / "params"))
  packs = tmp_path / "packs"
  custom = packs / "custom/sounds"
  custom.mkdir(parents=True)
  params.put("SoundPack", name, block=True)
  soundd.Soundd(params, pack_root=packs)
  soundd.Soundd(params, pack_root=packs)
  assert params.get("SoundPack") == name


def test_comma_speaker_mute_silences_output_while_advancing_cursor_and_native_gain(tmp_path):
  from openpilot.starpilot.audio.native_playback import NativePlayback
  from openpilot.starpilot.audio.starport_alerts import AlertTap

  daemon = soundd.Soundd(Params(str(tmp_path / "params")), pack_root=tmp_path / "packs")
  daemon.update_alert(soundd.AudibleAlert.engage)
  daemon.current_volume = 0.5
  daemon.comma_speaker_muted = True

  samples = daemon.get_sound_data(2048)
  assert samples.shape == (2048,) and not np.any(samples)
  assert daemon.current_sound_frame == 2048

  sent = []
  tap = AlertTap()
  tap.connected = lambda: True
  with patch.object(tap, 'sock', NS(send=sent.append)):
    tap.capture(daemon)
  assert len(sent) == 1 and len(sent[0]) == 2048 * 2
  assert np.any(np.frombuffer(sent[0], dtype='<i2'))

  commands = []
  native = NativePlayback.__new__(NativePlayback)
  native.owner = daemon
  native.slots = {soundd.AudibleAlert.engage: 0}
  native.specs = soundd.sound_list
  native.critical_alerts = (soundd.AudibleAlert.warningSoft, soundd.AudibleAlert.warningImmediate)
  native.auto_min = soundd.STARPILOT_AUTO_MIN
  native.sounds = dict(daemon.loaded_sounds)
  native.builtin = {}
  native.previous_alert = soundd.AudibleAlert.engage
  native.previous_sound = soundd.AudibleAlert.engage
  native.restart = 0
  native.bank_sequence = 1
  native.stop_frame = 0
  native.last_command = None
  native.selection_sequence = 0
  native.command_sequence = 0
  native.handle = 1
  vars(native)['lib'] = NS(audio_command=lambda _h, *cmd: (commands.append(cmd) or len(commands)))

  native.publish_command()
  assert commands[-1][4] == 0.0
  daemon.comma_speaker_muted = False
  native.publish_command()
  assert commands[-1][4] > 0.0
  daemon.saved_volumes.update(AccEngageVolume=0, AolEngageVolume=65)
  native.publish_command()
  assert commands[-1][4] == 0.0
  daemon.current_sound_frame = len(daemon.loaded_sounds[soundd.AudibleAlert.engage])
  daemon.update_alert(soundd.AudibleAlert.none)
  daemon.update_alert(soundd.AudibleAlert.engage, chime_volume="AolEngageVolume")
  native.publish_command()
  assert commands[-1][4] == 0.65
  daemon.explicit_chime_volumes = frozenset(("AccEngageVolume", "AolEngageVolume"))
  daemon.saved_volumes["DisengageVolume"] = 45
  native.slots[soundd.AudibleAlert.disengage] = 1
  daemon.update_alert(soundd.AudibleAlert.disengage)
  native.publish_command()
  assert commands[-1][4] == 0.0
  daemon.update_alert(soundd.AudibleAlert.disengage, chime_volume=None)
  native.publish_command()
  assert commands[-1][4] == 0.45
  daemon.update_alert(soundd.AudibleAlert.engage, chime_volume="AolEngageVolume")
  daemon.update_alert(soundd.AudibleAlert.disengage, chime_volume="AolEngageVolume")
  native.publish_command()
  assert commands[-1][4] == 0.65

  class WarningState:
    updated = {"selfdriveState": True}
    logMonoTime = {}
    valid = {"selfdriveState": True}
    alive = {"selfdriveState": True}

    def __init__(self, alert, alert_type):
      self.state = NS(alertSound=NS(raw=alert), alertType=alert_type)

    def __getitem__(self, service):
      return self.state

  immediate = soundd.AudibleAlert.warningImmediate
  soft = soundd.AudibleAlert.warningSoft
  for alert, key in ((immediate, "WarningImmediateVolume"), (soft, "WarningSoftVolume")):
    daemon.saved_volumes[key] = 0
    daemon.get_audible_alert(WarningState(alert, "espActive/softDisable"))
    daemon.update_critical_sound(daemon.ramp_start_time + soundd.ALERT_MAX_TIME)
    assert daemon.current_volume == soundd.MAX_VOLUME
    assert not np.any(daemon.get_sound_data(2048))
    tap.cursor = 0
    sent.clear()
    with patch.object(tap, "sock", NS(send=sent.append)):
      tap.capture(daemon, muted=daemon.saved_volumes.get(daemon.alert_volume_key(alert)) == 0)
    assert not sent and tap.cursor == daemon.current_sound_frame
    native.publish_command()
    assert commands[-1][4] == 0.0

  with patch.object(soundd, "check_selfdrive_timeout_alert", return_value=True):
    daemon.get_audible_alert(NS(updated={"selfdriveState": False}))
  assert daemon.current_alert == immediate and daemon.alert_volume_key(immediate) is None
  assert np.any(daemon.get_sound_data(2048))
  native.publish_command()
  assert commands[-1][4] > 0.0

  for alert, alert_type in ((immediate, "controlsMismatch/immediateDisable"),
                            (immediate, "driverDistracted3/permanent"), (soft, "fcw/permanent")):
    daemon.get_audible_alert(WarningState(alert, alert_type))
    assert daemon.alert_volume_key(alert) is None
    assert np.any(daemon.get_sound_data(2048))

  daemon.get_audible_alert(WarningState(immediate, "espDisabled/softDisable"))
  assert not np.any(daemon.get_sound_data(2048))
