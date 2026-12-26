"""Accord 11G alpha long: when openpilot cannot take over from the radar, the next start uses the car's own ACC.

card watches CarState's CanfdRadarTracker.takeover_failure. On a failure it turns the driver's Alpha Longitudinal
setting off, so the setting shows what the car will do and stays off until the driver turns it on again, and leaves a
note with the reason. At the next start selfdrived reads the note once and tells the driver. The note is a file, not a
Params key: the device runs the prebuilt params library, which only knows upstream's keys.
"""
import json
import os
import time
from pathlib import Path

from openpilot.common.swaglog import cloudlog
from opendbc.car.honda.canfd_longitudinal import CANFD_LONG_CARS

ALPHA_LONG_KEY = "AlphaLongitudinalEnabled"
ALERT_TYPE = "hondaAccFallback/advisory"
EVENT_TYPE = "hondaAccFallback"
# The radar may wake up while the car is being switched off; card is stopped well within this time then
CONFIRM_S = 3.0
SHOW_NS = 10_000_000_000
CHIME_NS = 500_000_000


def note_path() -> Path:
  if os.environ.get("STARPILOT_HONDA_TAKEOVER_PATH"):  # tests and tools never touch the car's own file
    return Path(os.environ["STARPILOT_HONDA_TAKEOVER_PATH"])
  if os.path.isdir("/data"):
    return Path("/data/starpilot/honda_canfd_takeover_failed.json")
  return Path(os.path.expanduser("~/.comma/starpilot/honda_canfd_takeover_failed.json"))


class TakeoverFallback:
  """card side, polled from its settings thread: storage writes must never run in the control loop."""

  def __init__(self, params, path=None):
    self.params = params
    self.path = path if path is not None else note_path()
    self.done = False
    self.logged = False
    self.failed_since: float | None = None

  def update(self, CS, now: float | None = None):
    if self.done:
      return
    reason = getattr(getattr(CS, "canfd_radar", None), "takeover_failure", "")
    if not reason:
      return
    now = time.monotonic() if now is None else now
    if self.failed_since is None:
      self.failed_since = now
    if now - self.failed_since < CONFIRM_S:
      return
    try:
      self.params.put_bool(ALPHA_LONG_KEY, False, block=True)
    except Exception:
      if not self.logged:  # tried again on the next pass
        cloudlog.exception("Honda takeover fallback: cannot turn alpha longitudinal off")
        self.logged = True
      return
    self.done = True
    cloudlog.event("honda_takeover_fallback", reason=reason, error=True)
    try:
      self.path.parent.mkdir(parents=True, exist_ok=True)
      tmp = self.path.with_suffix(".tmp")
      tmp.write_text(json.dumps({"reason": reason}))
      os.replace(tmp, self.path)
    except OSError:
      cloudlog.exception("Honda takeover fallback: cannot save the note for the next start")


class FallbackNotice:
  """selfdrived side: built once at startup, shown once the car is running on stock ACC."""

  def __init__(self, CP, path=None):
    self.reason = ""
    self.started_ns = 0
    if CP.brand != "honda" or CP.carFingerprint not in CANFD_LONG_CARS:
      return
    path = path if path is not None else note_path()
    try:
      note = path.read_text()
      path.unlink()
    except FileNotFoundError:
      return
    except OSError:
      cloudlog.exception("Honda takeover fallback: cannot read the note")
      return
    # With alpha long on again the driver already knows; the note is only cleaned up
    if not CP.openpilotLongitudinalControl:
      try:
        self.reason = str(json.loads(note)["reason"])
      except (ValueError, KeyError, TypeError):
        self.reason = "unknown"

  def update(self, *, ready: bool, now_ns: int):
    if not self.reason:
      return None
    if not self.started_ns:
      if not ready:
        return None
      self.started_ns = now_ns
    elapsed = now_ns - self.started_ns
    if elapsed >= SHOW_NS:
      self.reason = ""
      return None
    from openpilot.selfdrive.selfdrived.events import Alert, AlertSize, AlertStatus, AudibleAlert, Priority, VisualAlert
    alert = Alert("Using Honda ACC", "Radar takeover failed last drive", AlertStatus.userPrompt, AlertSize.mid,
                  Priority.LOWER, VisualAlert.none, AudibleAlert.prompt if elapsed < CHIME_NS else AudibleAlert.none, 0.)
    alert.alert_type, alert.event_type = ALERT_TYPE, EVENT_TYPE
    return alert
