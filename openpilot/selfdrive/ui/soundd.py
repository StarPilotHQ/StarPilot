import math
import numpy as np
import time
from pathlib import Path


from openpilot.cereal import log, messaging
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import Ratekeeper
from openpilot.common.utils import retry
from openpilot.common.swaglog import cloudlog

from openpilot.system import micd
from openpilot.common.hardware import HARDWARE, PC
from openpilot.common.params import Params
from openpilot.starpilot.aol.wire import INTENT_SERVICE
from openpilot.starpilot.audio.alert_volume import ACC_ENGAGE_VOLUME, AOL_ENGAGE_VOLUME, AUTO, VOLUMES, effective_volume, read_volume
from openpilot.starpilot.audio.axis_alerts import AxisAlerts
from openpilot.starpilot.audio.navigation_chime import NavigationChimes
from openpilot.starpilot.navigation import nav_log
from openpilot.starpilot.audio.sound_pack import PACK_ROOT, SoundPackLoader, migrate_removed_selection
from openpilot.starpilot.speed_limits.physical_actions import pending_confirmation

SAMPLE_RATE = 48000
SAMPLE_BUFFER = 4096 # (approx 100ms)
MAX_VOLUME = 1.0
MIN_VOLUME = 0.1
STARPILOT_AUTO_MIN = 0.50
ALERT_RAMP_TIME = 4 # seconds to ramp critical alerts to max volume
ALERT_MAX_TIME = 8 # seconds before critical alerts switch to the max sound
SELFDRIVE_STATE_TIMEOUT = 5 # 5 seconds
STREAM_REPORT_INTERVAL = 5.0
FILTER_DT = 1. / (micd.SAMPLE_RATE / micd.FFT_SAMPLES)

AMBIENT_DB = 22 # DB where MIN_VOLUME is applied
DB_SCALE = 30 # AMBIENT_DB + DB_SCALE is where MAX_VOLUME is applied

VOLUME_BASE = 20
if HARDWARE.get_device_type() in ("tici", "tizi"):
  AMBIENT_DB = 30
  VOLUME_BASE = 10

AudibleAlert = log.SelfdriveState.AudibleAlert
CRITICAL_MAX = -1 # internal sound key, not an AudibleAlert


sound_list: dict[int, tuple[str, int | None, float]] = {
  # AudibleAlert, file name, play count (none for infinite)
  AudibleAlert.engage: ("engage.wav", 1, MAX_VOLUME),
  AudibleAlert.disengage: ("disengage.wav", 1, MAX_VOLUME),
  AudibleAlert.refuse: ("refuse.wav", 1, MAX_VOLUME),

  AudibleAlert.prompt: ("warning.wav", 1, MAX_VOLUME),
  AudibleAlert.promptRepeat: ("warning.wav", None, MAX_VOLUME),
  AudibleAlert.promptDistracted: ("dm_warning.wav", None, MAX_VOLUME),

  AudibleAlert.preAlert: ("pre_alert.wav", 1, MAX_VOLUME),

  AudibleAlert.warningSoft: ("critical.wav", None, MAX_VOLUME),
  AudibleAlert.warningImmediate: ("dm_critical.wav", None, MAX_VOLUME),
  CRITICAL_MAX: ("dm_critical_max.wav", None, MAX_VOLUME),
}

ALERT_VOLUME_KEYS = {
  AudibleAlert.engage: ACC_ENGAGE_VOLUME,
  AudibleAlert.disengage: "DisengageVolume",
  AudibleAlert.refuse: "RefuseVolume",
  AudibleAlert.prompt: "PromptVolume",
  AudibleAlert.promptRepeat: "PromptVolume",
  AudibleAlert.preAlert: "PromptDistractedVolume",
  AudibleAlert.promptDistracted: "PromptDistractedVolume",
  AudibleAlert.warningSoft: "WarningSoftVolume",
  AudibleAlert.warningImmediate: "WarningImmediateVolume",
}

def check_selfdrive_timeout_alert(sm):
  ss_missing = time.monotonic() - sm.recv_time['selfdriveState']

  if ss_missing > SELFDRIVE_STATE_TIMEOUT:
    if sm['selfdriveState'].enabled and (ss_missing - SELFDRIVE_STATE_TIMEOUT) < 10:
      return True

  return False


class Soundd:
  slc_chime_enabled = False
  last_slc_prompt: tuple[str, int] | None = None
  chime_volume: str | None = ACC_ENGAGE_VOLUME
  explicit_chime_volumes = frozenset()

  comma_speaker_muted = False
  _corolla = False
  navigation_chimes: NavigationChimes | None = None

  def __init__(self, params=None, pack_root=PACK_ROOT):
    self.volume_params = params if params is not None else Params()
    migrate_removed_selection(self.volume_params, pack_root)
    self.pack_loader = SoundPackLoader(self.volume_params, Path(__file__).resolve().parents[1] / "assets/sounds", pack_root,
                                       device_type=HARDWARE.get_device_type())
    self.load_sounds()
    self.saved_volumes = {key: AUTO for key, _, _ in VOLUMES}
    self.volume_read_at = 0.0

    self.current_alert = AudibleAlert.none
    self.current_sound = AudibleAlert.none
    self.current_volume = MIN_VOLUME
    self.current_sound_frame = 0

    self.ramp_start_volume = MIN_VOLUME
    self.ramp_start_time = 0.

    self.selfdrive_timeout_alert = False
    self.warning_mute_allowed = False
    self.pending_stop = False
    self.pending_stream_status = None
    self.stream_status_count = 0
    self.output_underflow_count = 0
    self.reported_output_underflows = 0
    self.stream_report_at = None
    self.native_audio = None
    self.mute_read_at = 0.0
    self.axis_alerts = AxisAlerts()
    self._cp_checked = False
    self._refresh_car_fingerprint()

    self.spl_filter_weighted = FirstOrderFilter(0, 2.5, FILTER_DT, initialized=False)

  def load_sounds(self):
    loaded = self.pack_loader.refresh(tuple(dict.fromkeys(spec[0] for spec in sound_list.values())), time.monotonic())
    if loaded is not None:
      self.loaded_sounds = {sound: loaded[spec[0]] for sound, spec in sound_list.items()}

  def get_sound_data(self, frames): # get "frames" worth of data from the current alert sound, looping when required

    ret = np.zeros(frames, dtype=np.float32)
    producing_alert = self.current_alert
    loaded_sounds = self.loaded_sounds
    sound_data = None

    if self.current_alert != AudibleAlert.none:
      num_loops = sound_list[self.current_alert][1]
      sound_data = loaded_sounds[self.current_sound]
      written_frames = 0

      current_sound_frame = self.current_sound_frame % len(sound_data)
      loops = self.current_sound_frame // len(sound_data)

      while written_frames < frames and (num_loops is None or loops < num_loops):
        available_frames = sound_data.shape[0] - current_sound_frame
        frames_to_write = min(available_frames, frames - written_frames)
        ret[written_frames:written_frames+frames_to_write] = sound_data[current_sound_frame:current_sound_frame+frames_to_write]
        written_frames += frames_to_write
        self.current_sound_frame += frames_to_write
        current_sound_frame = self.current_sound_frame % len(sound_data)
        loops = self.current_sound_frame // len(sound_data)
        if self.pending_stop and current_sound_frame == 0:
          self.current_alert = AudibleAlert.none
          self.pending_stop = False
          break

    key = self.alert_volume_key(producing_alert)
    ambient = self.current_volume
    if sound_data is not None and self.pack_loader.is_builtin(sound_data):
      ambient = max(ambient, STARPILOT_AUTO_MIN)
    gain = ambient if key is None else effective_volume(
      key, self.saved_volumes.get(key), ambient,
      immediate_ramp=self.current_volume if producing_alert in (AudibleAlert.warningSoft, AudibleAlert.warningImmediate) else None)
    if self.comma_speaker_muted:
      gain = 0.0
    return ret * gain

  def alert_volume_key(self, alert):
    if alert == AudibleAlert.engage or (alert == AudibleAlert.disengage and self.chime_volume in self.explicit_chime_volumes):
      return self.chime_volume
    key = ALERT_VOLUME_KEYS.get(alert)
    if (alert in (AudibleAlert.warningSoft, AudibleAlert.warningImmediate) and key is not None and
        self.saved_volumes.get(key) == 0 and not self.warning_mute_allowed):
      return None
    return key

  def _refresh_car_fingerprint(self) -> None:
    if getattr(self, "_cp_checked", False) or not hasattr(self, "axis_alerts"):
      return
    try:
      cp_bytes = self.volume_params.get("CarParams")
    except Exception:
      cp_bytes = None
    if cp_bytes:
      from opendbc.car.structs import car
      from opendbc.car.subaru.values import CAR, FROGGER_ANGLE_SIBLINGS
      with car.CarParams.from_bytes(cp_bytes) as cp:
        self.axis_alerts.suppress_lateral = cp.carFingerprint in FROGGER_ANGLE_SIBLINGS | {CAR.SUBARU_LEGACY_2025}
        if cp.brand == 'toyota':
          from openpilot.starpilot.navigation.intent import corolla_routing
          self._corolla = corolla_routing(cp)
      self._cp_checked = True

  def refresh_saved_volumes(self, now: float) -> None:
    """Read slow Params state from the service loop, never the audio callback."""
    if now - self.volume_read_at < 0.25:
      return
    self.volume_read_at = now
    self.slc_chime_enabled = self.volume_params.get_bool("SLCConfirmationChime")
    self._refresh_car_fingerprint()
    if self._corolla:
      if not self.volume_params.get_bool('NavAutoDrive'):
        self.navigation_chimes = None
      elif self.navigation_chimes is None:
        try:
          self.navigation_chimes = NavigationChimes()
        except messaging.IpcError:
          pass  # Optional chimes must never prevent the normal alerts from playing.
    saved = {key: read_volume(self.volume_params, key) for key, _, _ in VOLUMES}
    saved["DisengageVolume"] = read_volume(self.volume_params, "DisengageVolume")
    self.saved_volumes = {key: volume.value for key, volume in saved.items()}
    self.explicit_chime_volumes = frozenset(key for key in (AOL_ENGAGE_VOLUME, ACC_ENGAGE_VOLUME) if saved[key].raw is not None)

  def refresh_comma_speaker_mute(self, now: float, alert_tap) -> None:
    """Check StarPort speaker-mute state from the service loop, never the audio callback."""
    if now - self.mute_read_at < 0.25:
      return
    self.mute_read_at = now
    from openpilot.starpilot.audio.starport_alerts import should_mute_comma_speaker
    self.comma_speaker_muted = should_mute_comma_speaker(alert_tap)

  def callback(self, data_out: np.ndarray, frames: int, time, status) -> None:
    data_out[:frames, 0] = self.get_sound_data(frames)
    if status:
      self.pending_stream_status = status
      self.stream_status_count += 1
      self.output_underflow_count += int(bool(getattr(status, "output_underflow", False)))

  def log_pending_stream_status(self, stream=None) -> None:
    status = self.pending_stream_status
    if status is None and self.output_underflow_count == self.reported_output_underflows:
      return
    now = time.monotonic()
    if self.stream_report_at is not None and now - self.stream_report_at < STREAM_REPORT_INTERVAL:
      return
    self.pending_stream_status = None
    self.stream_report_at = now
    underflows = self.output_underflow_count
    message = (f"soundd stream diagnostics: status={status} status_callbacks={self.stream_status_count} "
               + f"output_underflows={underflows}")
    # Output dropouts must reach errorLogMessage, which is retained in qlog.
    if underflows > self.reported_output_underflows:
      cloudlog.error(message)
    else:
      cloudlog.warning(message)
    self.reported_output_underflows = underflows

  def update_alert(self, new_alert, *, chime_volume=ACC_ENGAGE_VOLUME):
    if new_alert == self.current_alert == AudibleAlert.disengage and chime_volume is None:
      self.chime_volume = None
    current_alert_played_once = self.current_alert == AudibleAlert.none or self.current_sound_frame >= len(self.loaded_sounds[self.current_sound])
    # let looping sounds finish the current loop instead of cutting off mid tone
    if new_alert == AudibleAlert.none and self.current_alert != AudibleAlert.none and sound_list[self.current_alert][1] is None:
      # Complete the current loop even when dismissal arrives during the first
      # pass. Cutting that pass early creates a step from its current sample to
      # silence. get_sound_data stops at the next loop endpoint; repeated None
      # updates leave that endpoint pending rather than restarting playback.
      completed_boundary = self.current_sound_frame % len(self.loaded_sounds[self.current_sound]) == 0
      if completed_boundary:
        self.current_alert = AudibleAlert.none
        self.pending_stop = False
      else:
        self.pending_stop = True
      return
    self.pending_stop = False
    if self.current_alert != new_alert and (new_alert != AudibleAlert.none or current_alert_played_once):
      if new_alert in (AudibleAlert.warningSoft, AudibleAlert.warningImmediate):
        self.ramp_start_volume = self.current_volume
        self.ramp_start_time = time.monotonic()
      if new_alert in (AudibleAlert.engage, AudibleAlert.disengage):
        self.chime_volume = chime_volume
      self.current_alert = new_alert
      self.current_sound = new_alert
      self.current_sound_frame = 0

  def get_audible_alert(self, sm):
    if sm.updated['selfdriveState']:
      self.selfdrive_timeout_alert = False
      state = sm['selfdriveState']
      new_alert = state.alertSound.raw
      if new_alert in (AudibleAlert.warningSoft, AudibleAlert.warningImmediate):
        self.warning_mute_allowed = state.alertType.endswith('/softDisable')
      now_ns = time.monotonic_ns()
      new_alert = self.axis_alerts.update(sm, new_alert, now_ns)
      if self.slc_chime_enabled and sm.valid['selfdriveState'] and sm.alive['selfdriveState']:
        pending = pending_confirmation(sm, now_ns, long_active=state.enabled)
        if pending and self.last_slc_prompt != (pending.session_id, pending.decision_id):
          # Consume even when another alert takes priority; never queue a late chime.
          self.last_slc_prompt = (pending.session_id, pending.decision_id)
          if new_alert == self.current_alert == AudibleAlert.none:
            new_alert = AudibleAlert.prompt
      if self.axis_alerts.chime_volume != ACC_ENGAGE_VOLUME:
        self.update_alert(new_alert, chime_volume=self.axis_alerts.chime_volume)
      else:
        self.update_alert(new_alert)
      # Never interrupt native alerts, axis chimes or their waveform tails.
      if self.navigation_chimes is not None and self.current_alert == AudibleAlert.none:
        chime = self.navigation_chimes.poll(now_ns)
        if chime != AudibleAlert.none:
          self.update_alert(chime, chime_volume="PromptVolume")
          nav_log.post("soundd", "chime", gated=True, sound=str(chime))
    elif check_selfdrive_timeout_alert(sm):
      self.warning_mute_allowed = False
      self.update_alert(AudibleAlert.warningImmediate)
      self.selfdrive_timeout_alert = True
    elif self.selfdrive_timeout_alert:
      self.update_alert(AudibleAlert.none)
      self.selfdrive_timeout_alert = False

  def update_critical_sound(self, now: float) -> None:
    if self.current_alert in (AudibleAlert.warningSoft, AudibleAlert.warningImmediate):
      elapsed = now - self.ramp_start_time
      ramp_vol = float(np.interp(elapsed, [0, ALERT_RAMP_TIME], [self.ramp_start_volume, MAX_VOLUME]))
      self.current_volume = max(self.current_volume, ramp_vol)
      # Dismissal owns the current waveform's remaining tail. Escalating here
      # would reset its cursor and start an additional critical-max loop.
      if elapsed >= ALERT_MAX_TIME and self.current_sound != CRITICAL_MAX and not self.pending_stop:
        self.current_sound = CRITICAL_MAX
        self.current_sound_frame = 0

  def calculate_volume(self, weighted_db):
    volume = ((weighted_db - AMBIENT_DB) / DB_SCALE) * (MAX_VOLUME - MIN_VOLUME) + MIN_VOLUME
    return math.pow(VOLUME_BASE, (np.clip(volume, MIN_VOLUME, MAX_VOLUME) - 1))

  @retry(attempts=10, delay=3)
  def get_stream(self, sd):
    self.audio_backend = "python"
    self.audio_fallback_reason = "host" if PC else None
    # reload sounddevice to reinitialize portaudio
    sd._terminate()
    sd._initialize()
    if not PC:
      from openpilot.starpilot.audio.native_playback import NativePlayback
      try:
        playback = NativePlayback(self, sd)
      except (OSError, AttributeError, ValueError, MemoryError) as error:
        self.audio_fallback_reason = "initialization:" + type(error).__name__
      else:
        try:
          stream = playback.stream()
        except (AttributeError, TypeError, ValueError) as error:
          self.audio_fallback_reason = "stream:" + type(error).__name__
          playback.close()
        except BaseException:
          playback.close()
          raise
        else:
          self.native_audio = playback
          self.audio_backend = "native"
          return stream
    return sd.OutputStream(channels=1, samplerate=SAMPLE_RATE, callback=self.callback, blocksize=SAMPLE_BUFFER)

  def soundd_thread(self):
    # sounddevice must be imported after forking processes
    import sounddevice as sd
    micd.patch_sounddevice(sd)

    sm = messaging.SubMaster(['selfdriveState', 'soundPressure', 'aolAxisState', INTENT_SERVICE, 'slcState'])

    from openpilot.starpilot.audio.starport_alerts import AlertTap
    alert_tap = AlertTap()
    with self.get_stream(sd) as stream:
      rk = Ratekeeper(20)

      cloudlog.info(f"soundd stream started: {stream.samplerate=} {stream.channels=} {stream.dtype=} {stream.device=}, " +
                   f"{stream.blocksize=}, {stream.latency=}, backend={self.audio_backend}, fallback={self.audio_fallback_reason}")
      while True:
        sm.update(0)
        if self.native_audio is not None:
          self.native_audio.sync_owner()
          self.native_audio.report_underflow_timing()
        warning_key = (self.alert_volume_key(self.current_alert)
                       if self.current_alert in (AudibleAlert.warningSoft, AudibleAlert.warningImmediate) else None)
        alert_tap.capture(self, muted=warning_key is not None and self.saved_volumes.get(warning_key) == 0)
        self.log_pending_stream_status(stream)
        self.refresh_saved_volumes(time.monotonic())
        self.refresh_comma_speaker_mute(time.monotonic(), alert_tap)
        self.load_sounds()

        # freeze volume during alerts to avoid mic feedback increasing volume
        if sm.updated['soundPressure']:
          self.spl_filter_weighted.update(sm["soundPressure"].soundPressureWeightedDb)
          if self.current_alert == AudibleAlert.none:
            self.current_volume = self.calculate_volume(float(self.spl_filter_weighted.x))

        self.get_audible_alert(sm)

        self.update_critical_sound(time.monotonic())
        if self.current_sound_frame == 0:
          alert_tap.cursor = 0
        if self.native_audio is not None:
          self.native_audio.publish()

        rk.keep_time()

        active = stream.active
        if not active and self.native_audio is not None:
          self.native_audio.report_underflow_timing(closing=True)
        assert active


def main():
  s = Soundd()
  s.soundd_thread()


if __name__ == "__main__":
  main()
