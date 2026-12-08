"""Guided pedal interceptor calibration for the pre-AP Model S: BogPilot's screens on the port's capture.

Port of BogPilot fix/preap-all 9ed906a openpilot/selfdrive/ui/bogpilot/preap_pedal_cal.py: the same intro dialog,
full-screen step screen, per-stage texts and buttons, 90 s UI limit and blocked alerts. What differs is only the
plumbing and the press wording:
  - the capture is the port's (starpilot/car/tesla/pedal_capture.py, run by card): the UI arms it with
    TeslaPreAPPedalCalibArmed and reads progress from TeslaPreAPPedalCalibStatus {"version": 1, "stage", "message"};
  - "the pedal is heard" is TeslaPreAPPedalSeenNow (pedal_presence) while the car is on: the capture runs inside card,
    so unlike BogPilot nothing can be calibrated with the car off;
  - the capture refuses a fast press (pedal_capture.TOO_FAST), so Step 2 asks for a very slow approach to the point
    where the car registers throttle, then the floor.

Pure part (no raylib): `read_snapshot`, `status_text`, `blocked_reason`, `car_moving`, `screen_for`, `PedalCalSession`.
The raylib widgets (`create_intro_dialog`, `create_calibration_screen`) are built lazily so this module imports
anywhere. Cancel, the UI timeout, the car moving and leaving the screen all disarm; the UI never writes a
calibration value (only the capture does, after its own checks).
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass

from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.car.tesla.pedal_capture import (ARMED, STATUS, STAGE_COAST_OK, STAGE_FAILED, STAGE_SAVED)
from openpilot.starpilot.car.tesla.pedal_preferences import check_calibration
from openpilot.starpilot.car.tesla.pedal_presence import SEEN_NOW

DONE, BUS, FACTOR, ZERO = "NAPPedalCalibDone", "NAPPedalCanBus", "NAPPedalCalibFactor", "NAPPedalCalibZero"

# Overall UI limit for one attempt (the capture has the same limit car-side).
TIMEOUT_S = 90.0
# A UI-side cancel is seen by the capture within ~0.1 s (it polls the armed flag every 10 CAN batches). A new attempt
# waits this long after a cancel, so the capture really restarts instead of carrying on with the old attempt.
REARM_GAP_S = 0.5

# Step markers
TODO, ACTIVE, DONE_STEP, FAILED = "todo", "active", "done", "failed"
# Phases
BLOCKED, COAST, PRESS, SAVED, FAIL, TIMED_OUT, PEDAL_LOST, MOVED = (
  "blocked", "coast", "press", "saved", "failed", "timeout", "pedal_lost", "moved")
TERMINAL = (SAVED, FAIL, TIMED_OUT, MOVED, BLOCKED)

STEP_LABELS = ("Feet off both pedals", "Press the accelerator fully", "Saved")

STATUS_TITLE = "Comma Pedal"
STATUS_DESCRIPTION = ("Not detected: the car has not heard the pedal. Needs calibration: pedal heard, run Calibrate before "
                      "longitudinal. Recalibrate: the saved pedal scale is out of range, calibrate again. Calibrated: detected "
                      "and calibrated.")
CALIBRATE_TITLE = "Calibrate Pedal"
CALIBRATE_BUTTON = "CALIBRATE"
CALIBRATE_DESCRIPTION = ("Guided calibration. Put the car in Park with the ignition on. Keep your foot off the accelerator and "
                         "brake pedals, then follow the screen. Cancel leaves the current calibration unchanged.")

INTRO_TITLE = "Calibrate Comma Pedal"
INTRO_PARAGRAPHS = (
  "Put the car in Park with the ignition on. Keep your foot off the accelerator and brake pedals. Keep the car stopped for "
  "the whole calibration.",
  "Step 1: Keep your foot off the accelerator and brake pedals. openpilot waits until the pedal reading is steady and the "
  "car sees no input. This takes about two seconds.",
  "Step 2: Press the accelerator very slowly until the car registers throttle, then press it all the way to the floor, hold "
  "it there for a second and let go. A fast press is refused; a small twitch is ignored.",
  "openpilot saves the new calibration only if the reading is sensible. If it is not, nothing is changed and you can try "
  "again.",
  "Cancel, running out of time (%d seconds), the car moving, or leaving the screen all leave your current calibration "
  "exactly as it was. Pedal longitudinal needs a calibrated pedal." % int(TIMEOUT_S),
)
INTRO_BUTTONS = ("Start", "Cancel")
POPUP_FONT_SIZE = 42   # BogPilot toggle_help.POPUP_FONT_SIZE

NOT_AVAILABLE = "Calibration is not available for this car."


def intro_html(translate=None) -> str:
  t = translate if translate is not None else (lambda s: s)
  return "".join(["<h2>" + t(INTRO_TITLE) + "</h2>"] + ["<p>" + t(p) + "</p>" for p in INTRO_PARAGRAPHS])


@dataclass(frozen=True)
class Snapshot:
  armed: bool = False
  stage: str = ""
  message: str = ""
  failed: bool = False        # the last attempt ended in a failure (the capture's "failed" stage)
  live: bool = False          # the car is on and has heard the pedal this start
  calibrated: bool = False    # a saved calibration that startup accepts
  out_of_range: bool = False  # a calibration is saved, but startup would refuse it (recalibrate; values untouched)
  factor: float = 1.0


def _status(raw):
  try:
    value = json.loads(raw) if raw is not None else None
    if isinstance(value, dict) and value.get("version") == 1 and isinstance(value.get("stage"), str):
      return value["stage"], str(value.get("message", ""))[:300]
  except (TypeError, ValueError, UnicodeDecodeError):
    pass
  return "", ""


def read_snapshot(params, started: bool) -> Snapshot:
  saved = {key: read_saved(params, key, 64) for key in (DONE, BUS, FACTOR, ZERO)}
  value = {key: raw if ok else None for key, (raw, ok) in saved.items()}
  try:
    calibration, _ = check_calibration(value[DONE], value[BUS], value[FACTOR], value[ZERO])
  except (TypeError, ValueError, OverflowError):
    calibration = None
  try:
    factor = float(value[FACTOR]) if value[FACTOR] is not None else 1.0
  except (TypeError, ValueError):
    factor = 1.0
  armed_raw, armed_ok = read_saved(params, ARMED, 8)
  status_raw, status_ok = read_saved(params, STATUS, 512)
  stage, message = _status(status_raw if status_ok else None)
  seen_raw, seen_ok = read_saved(params, SEEN_NOW, 8)
  return Snapshot(
    armed=armed_ok and armed_raw == b"1",
    stage=stage,
    message=message,
    failed=stage == STAGE_FAILED,
    live=bool(started) and seen_ok and seen_raw in (b"0", b"2"),
    calibrated=calibration is not None,
    out_of_range=calibration is None and value[DONE] == b"1",
    factor=factor,
  )


def status_text(s: Snapshot) -> str:
  """One short line for the Comma Pedal row."""
  if s.armed:
    return "Calibrating"
  if not s.live:
    return "Not detected (calibrated)" if s.calibrated else "Not detected"
  if s.calibrated:
    return "Calibrated"
  if s.out_of_range:
    return "Recalibrate: scale out of range"
  return "Needs calibration (last try failed)" if s.failed else "Needs calibration"


def blocked_reason(live: bool, moving: bool) -> str:
  """'' when a calibration may start: car on, in Park, stopped, pedal heard."""
  if moving:
    return "Put the car in Park first. Calibration only runs while the car is stopped."
  if not live:
    return ("The Comma Pedal is not being heard. Turn the car on in Park with the pedal connected, "
            "then try again. Pedal CAN bus 2 is the usual install.")
  return ""


# Below this speed (m/s) the car counts as stopped (the capture uses the same 0.1 m/s, pedal_capture.parked).
STOPPED_V_EGO = 0.1


def car_moving(started: bool, car_state) -> bool:
  """True when calibration must not start or must stop: onroad and rolling, not in Park, or no fresh carState.
  Offroad is never moving (BogPilot); the pedal is then not live, which blocks the start instead."""
  if not started:
    return False
  if car_state is None:
    return True
  try:
    speed = abs(float(car_state.vEgo))
  except (AttributeError, TypeError, ValueError):
    return True
  if not math.isfinite(speed) or speed >= STOPPED_V_EGO:
    return True
  try:
    from opendbc.car.structs import car
    return not bool(car_state.gearShifter == car.CarState.GearShifter.park)
  except Exception:
    return True


@dataclass(frozen=True)
class Screen:
  phase: str
  title: str
  instruction: str
  detail: str
  steps: tuple            # ((label, state), ...) for the three steps
  buttons: tuple          # button labels, left to right; the last one is the primary action
  terminal: bool
  factor: float | None = None


def _steps(a, b, c):
  return tuple(zip(STEP_LABELS, (a, b, c), strict=True))


def screen_for(snap: Snapshot, *, phase_hint: str = "", elapsed: float = 0.0, reason: str = "") -> Screen:
  """Map the calibration state to what the screen shows. `phase_hint` carries a latched outcome (timeout, moved,
  blocked, saved, failed); otherwise the live params decide."""
  remaining = max(0, int(TIMEOUT_S - elapsed + 0.999))
  if phase_hint == BLOCKED:
    return Screen(BLOCKED, "Cannot calibrate", "Not now", reason, _steps(TODO, TODO, TODO), ("Close",), True)
  if phase_hint == TIMED_OUT:
    return Screen(TIMED_OUT, "Timed out", "No complete calibration in %d seconds" % int(TIMEOUT_S),
                  "Nothing was changed. Your previous calibration is still in use.",
                  _steps(TODO, TODO, TODO), ("Close", "Try again"), True)
  if phase_hint == MOVED:
    return Screen(MOVED, "Stopped", "The car moved",
                  "Calibration was cancelled for safety and nothing was changed. Put the car in Park and try again.",
                  _steps(TODO, TODO, TODO), ("Close", "Try again"), True)
  if phase_hint == SAVED:
    return Screen(SAVED, "Saved", "Calibration saved",
                  "The Comma Pedal is ready for openpilot to control your speed.\nPedal scale: %.3f (1.000 = no adjustment)"
                  % snap.factor, _steps(DONE_STEP, DONE_STEP, DONE_STEP), ("Done",), True, factor=snap.factor)
  if phase_hint == FAIL:
    why = (snap.message or "The calibration check failed").strip().rstrip(".;, ")
    return Screen(FAIL, "Failed", "Calibration was not saved", why + ". Your previous calibration was not changed.",
                  _steps(DONE_STEP, FAILED, TODO), ("Close", "Try again"), True)
  if not snap.live:
    return Screen(PEDAL_LOST, "Calibrate Comma Pedal", "Waiting for the Comma Pedal",
                  "The pedal is not being heard right now. Check its connection. %d s left." % remaining,
                  _steps(ACTIVE, TODO, TODO), ("Cancel",), False)
  if snap.stage == STAGE_COAST_OK:
    return Screen(PRESS, "Step 2 of 2", "Press the accelerator very slowly, then fully",
                  "Press the accelerator very slowly until the car registers throttle, then all the way to the floor. "
                  "Hold it there for a second, then let go. A fast press is refused. %d s left." % remaining,
                  _steps(DONE_STEP, ACTIVE, TODO), ("Cancel",), False)
  return Screen(COAST, "Step 1 of 2", "Keep your foot off the accelerator and brake pedals",
                "Keep your foot off the accelerator and brake pedals until the check mark appears. %d s left." % remaining,
                _steps(ACTIVE, TODO, TODO), ("Cancel",), False)


class PedalCalSession:
  """One guided attempt. Every input is injectable so tests drive it without a car or a window."""

  def __init__(self, params, *, started=lambda: False, moving=lambda: False, monotonic=time.monotonic,
               timeout_s: float = TIMEOUT_S):
    self.params, self.started, self.moving, self.monotonic, self.timeout_s = params, started, moving, monotonic, timeout_s
    self.started_at: float | None = None
    self.latched = ""          # terminal outcome: saved / failed / timeout / moved / blocked
    self.reason = ""
    self.armed_by_me = False
    self.arm_pending = False   # waiting REARM_GAP_S after a cancel before arming
    self.cancelled_at: float | None = None
    self.snap = Snapshot()

  def _read(self) -> Snapshot:
    return read_snapshot(self.params, bool(self.started()))

  # -- control ---------------------------------------------------------------------------------------
  def begin(self) -> bool:
    snap = self._read()
    self.reason = blocked_reason(snap.live, bool(self.moving()))
    if self.reason:
      self.latched = BLOCKED
      self.armed_by_me = self.arm_pending = False
      return False
    self.latched = ""
    self.started_at = self.monotonic()
    if snap.armed:
      # Something else armed the capture: cancel it first so this attempt starts from step 1.
      self.params.put_bool(ARMED, False, block=True)
      self.cancelled_at = self.monotonic()
    self.armed_by_me = True
    self.arm_pending = True
    self._arm_when_ready()
    return True

  def _arm_when_ready(self) -> None:
    if not self.arm_pending or (self.cancelled_at is not None and self.monotonic() - self.cancelled_at < REARM_GAP_S):
      return
    # A fresh attempt: forget the last result so it cannot be read as this attempt's (BogPilot arm_calibration).
    self.params.remove(STATUS)
    self.params.put_bool(ARMED, True, block=True)
    self.arm_pending = False

  def cancel(self) -> None:
    """Disarm. Never touches a stored calibration value."""
    if self.armed_by_me:
      if not self.arm_pending:
        self.params.put_bool(ARMED, False, block=True)
        self.cancelled_at = self.monotonic()
    self.armed_by_me = self.arm_pending = False

  close = cancel   # leaving the screen for any reason

  def retry(self) -> bool:
    self.cancel()
    return self.begin()

  def elapsed(self) -> float:
    return 0.0 if self.started_at is None else self.monotonic() - self.started_at

  # -- state -----------------------------------------------------------------------------------------
  def tick(self) -> Screen:
    self._arm_when_ready()
    self.snap = self._read()
    if not self.latched and self.armed_by_me:
      if self.arm_pending:
        # Not armed yet: show step 1, but a stale result from before must not count.
        self.snap = Snapshot(live=self.snap.live, factor=self.snap.factor)
      if not self.arm_pending and self.snap.stage == STAGE_SAVED and not self.snap.armed and self.snap.calibrated:
        self.latched = SAVED
        self.armed_by_me = False
      elif not self.arm_pending and self.snap.stage == STAGE_FAILED and not self.snap.armed:
        self.latched = FAIL
        self.armed_by_me = False
      elif self.moving():
        self.cancel()
        self.latched = MOVED
      elif self.elapsed() >= self.timeout_s:
        self.cancel()
        self.latched = TIMED_OUT
    return screen_for(self.snap, phase_hint=self.latched, elapsed=self.elapsed(), reason=self.reason)


# ----------------------------------------------------------------------------------------------------------
# raylib widgets (lazy)
# ----------------------------------------------------------------------------------------------------------
def create_intro_dialog(callback):
  """Scrollable intro with the full text and Start / Cancel. Callback gets DialogResult.CONFIRM for Start."""
  from openpilot.system.ui.lib.multilang import tr
  from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
  from openpilot.system.ui.widgets.html_render import ElementType, HtmlRenderer
  from openpilot.system.ui.widgets.scroller_tici import Scroller

  html = intro_html(tr)

  class PedalCalIntro(ConfirmDialog):
    def __init__(self):
      super().__init__(html, tr(INTRO_BUTTONS[0]), cancel_text=tr(INTRO_BUTTONS[1]), rich=True, callback=callback)
      self.html = html
      self._html_renderer = HtmlRenderer(text=html, text_size={ElementType.P: POPUP_FONT_SIZE})
      self._scroller = Scroller([self._html_renderer], line_separator=False, spacing=0)

  return PedalCalIntro()


def create_calibration_screen(session: PedalCalSession, on_done=None):
  from openpilot.starpilot.ui.raylib import rl
  from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical, gui_app
  from openpilot.system.ui.lib.multilang import tr
  from openpilot.system.ui.lib.wrap_text import wrap_text
  from openpilot.system.ui.widgets import Widget
  from openpilot.system.ui.widgets.button import Button, ButtonStyle
  from openpilot.system.ui.widgets.label import gui_label

  BG = rl.Color(27, 27, 27, 255)
  WHITE = rl.Color(235, 235, 235, 255)
  GREY = rl.Color(150, 150, 150, 255)
  GREEN = rl.Color(70, 190, 100, 255)
  RED = rl.Color(220, 80, 70, 255)
  AMBER = rl.Color(235, 180, 60, 255)
  MARGIN, BUTTON_H = 100, 150

  class PedalCalibrationScreen(Widget):
    def __init__(self):
      super().__init__()
      self.session = session
      self.screen: Screen | None = None
      self._buttons = [Button("", self._press_left), Button("", self._press_right, button_style=ButtonStyle.PRIMARY)]

    def show_event(self):
      super().show_event()
      self.session.begin()

    def hide_event(self):
      self.session.close()   # leaving the screen always disarms
      super().hide_event()

    # button handlers act on the labels last drawn
    def _press(self, label):
      if label in ("Cancel", "Close", "Done"):
        if label == "Cancel":
          self.session.cancel()
        gui_app.pop_widget()
        if on_done:
          on_done(label)
      elif label == "Try again":
        self.session.retry()

    def _press_left(self):
      if self.screen:
        self._press(self.screen.buttons[0])

    def _press_right(self):
      if self.screen and len(self.screen.buttons) == 2:
        self._press(self.screen.buttons[1])

    def _text(self, rect, text, size, color, weight=FontWeight.NORMAL, align=None):
      gui_label(rect, text, font_size=size, color=color, font_weight=weight,
                alignment=align if align is not None else TextAlignment.LEFT, alignment_vertical=TextAlignmentVertical.TOP,
                elide_right=False)

    def _marker(self, cx, cy, state):
      r = 34
      if state == DONE_STEP:
        rl.draw_circle(int(cx), int(cy), r, GREEN)
        rl.draw_line_ex(rl.Vector2(cx - 15, cy + 2), rl.Vector2(cx - 4, cy + 14), 7, BG)
        rl.draw_line_ex(rl.Vector2(cx - 4, cy + 14), rl.Vector2(cx + 17, cy - 12), 7, BG)
      elif state == FAILED:
        rl.draw_circle(int(cx), int(cy), r, RED)
        rl.draw_line_ex(rl.Vector2(cx - 13, cy - 13), rl.Vector2(cx + 13, cy + 13), 7, BG)
        rl.draw_line_ex(rl.Vector2(cx + 13, cy - 13), rl.Vector2(cx - 13, cy + 13), 7, BG)
      elif state == ACTIVE:
        rl.draw_circle(int(cx), int(cy), r, AMBER)
        rl.draw_circle(int(cx), int(cy), 12, BG)
      else:
        rl.draw_circle(int(cx), int(cy), r, rl.Color(70, 70, 70, 255))

    def _fit(self, text, width, height, start=46, floor=30):
      """Wrap `text` to fit width x height with no elision, shrinking the font until it does."""
      font = gui_app.font(FontWeight.NORMAL)
      size = start
      while True:
        lines = []
        for para in text.split("\n"):
          lines.extend(wrap_text(font, para, size, int(width)) or [""])
        if len(lines) * int(size * 1.25) <= height or size <= floor:
          return size, lines
        size -= 2

    def _render(self, rect):
      scr = self.session.tick()
      self.screen = scr
      rl.draw_rectangle_rec(rl.Rectangle(0, 0, gui_app.width, gui_app.height), BG)
      x, w = MARGIN, gui_app.width - 2 * MARGIN
      y = 70
      self._text(rl.Rectangle(x, y, w, 80), tr(scr.title), 64, GREY, FontWeight.BOLD)
      y += 110
      for i, (label, state) in enumerate(scr.steps):
        cy = y + 40 + i * 100
        self._marker(x + 40, cy, state)
        color = WHITE if state in (ACTIVE, DONE_STEP) else (RED if state == FAILED else GREY)
        self._text(rl.Rectangle(x + 110, cy - 28, w - 110, 60), tr(label), 50, color,
                   FontWeight.BOLD if state == ACTIVE else FontWeight.NORMAL)
      y += 3 * 100 + 40
      head_color = {SAVED: GREEN, FAIL: RED, TIMED_OUT: RED, MOVED: RED, BLOCKED: RED, PEDAL_LOST: AMBER}.get(scr.phase, WHITE)
      self._text(rl.Rectangle(x, y, w, 90), tr(scr.instruction), 72, head_color, FontWeight.BOLD)
      y += 100
      bottom = gui_app.height - BUTTON_H - 2 * 50
      size, lines = self._fit(tr(scr.detail), w, bottom - y)
      for i, line in enumerate(lines):
        self._text(rl.Rectangle(x, y + i * int(size * 1.25), w, size * 1.3), line, size, WHITE)
      by = gui_app.height - BUTTON_H - 50
      n = len(scr.buttons)
      bw = (w - (n - 1) * 50) // n if n > 1 else 700
      for i, label in enumerate(scr.buttons):
        b = self._buttons[0] if n == 1 else self._buttons[i]
        b.set_text(tr(label))
        b.set_button_style(ButtonStyle.PRIMARY if (i == n - 1 and label != "Cancel") else ButtonStyle.NORMAL)
        bx = x + i * (bw + 50) if n > 1 else x + (w - bw) // 2
        b.render(rl.Rectangle(bx, by, bw, BUTTON_H))
      return None

  return PedalCalibrationScreen()
