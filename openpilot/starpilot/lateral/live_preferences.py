"""Read live steering preferences without putting disk waits on the control loop."""

from dataclasses import dataclass
import threading

from openpilot.selfdrive.controls.lib.highway_correction_gain import read_gain
from openpilot.starpilot.lateral.pause import PauseSettings, read_settings as read_pause
from openpilot.starpilot.lateral.lane_runtime import read_settings
from openpilot.starpilot.lateral.lane_centering import LaneCenteringSettings
from openpilot.starpilot.lateral.lane_change_preferences import read_saved, SavedLaneChange
from openpilot.starpilot.lateral.lane_strength_autotune import KEY_LANE_STRENGTH
from openpilot.starpilot.saved_source import read_saved as read_saved_param


@dataclass(frozen=True)
class SteeringPreferences:
  highway_gain: float
  lane_centering: LaneCenteringSettings
  lane_change: SavedLaneChange
  pause: PauseSettings | None = None
  lane_strength_raw: bytes | None = None
  lane_strength_raw_readable: bool = False
  auto_tune_allowed: bool = False
  safe_mode: bool = False


class LiveSteeringPreferences:
  INTERVAL = 1.0

  def __init__(self, params, cp=None, *, fingerprint: str = ""):
    self.params = params
    self.cp = cp
    self._fingerprint = str(fingerprint or "")
    self.current = self._read()
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None

  def _read(self):
    lane_centering = read_settings(self.params)
    raw_str, raw_ok = read_saved_param(self.params, KEY_LANE_STRENGTH, 16)
    safe_raw, safe_ok = read_saved_param(self.params, "SafeMode", 8)
    off_raw, off_ok = read_saved_param(self.params, "ForceAutoTuneOff", 8)
    safe_mode = bool(not safe_ok or safe_raw not in (None, b"0"))
    auto_ok = bool(not safe_mode and off_ok and off_raw in (None, b"0"))
    return SteeringPreferences(
      read_gain(self.params, self.cp),
      lane_centering,
      read_saved(self.params),
      read_pause(self.params),
      lane_strength_raw=raw_str if raw_ok else None,
      lane_strength_raw_readable=raw_ok,
      auto_tune_allowed=auto_ok,
      safe_mode=safe_mode,
    )

  def start(self):
    if self._thread is None:
      self._thread = threading.Thread(target=self._run, name="steering-settings", daemon=True)
      self._thread.start()

  def _run(self):
    while not self._stop.wait(self.INTERVAL):
      current = self._read()
      if not self._stop.is_set():
        self.current = current

  def close(self):
    self._stop.set()
