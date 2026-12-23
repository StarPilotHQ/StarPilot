import math
from time import monotonic_ns
from dataclasses import dataclass
import numpy as np

from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.starpilot.longitudinal.cruise_intervals import CruiseIntervals


# WARNING: this value was determined based on the model's training distribution,
#          model predictions above this speed can be unpredictable
# V_CRUISE's are in kph
V_CRUISE_MIN = 8
V_CRUISE_MAX = 145
V_CRUISE_UNSET = 255
V_CRUISE_INITIAL = 40
LOW_SPEED_CRUISE_ON_SET = "LowSpeedCruiseOnSet"
IMPERIAL_INCREMENT = round(CV.MPH_TO_KPH, 1)  # round here to avoid rounding errors incrementing set speed

ButtonEvent = car.CarState.ButtonEvent
ButtonType = car.CarState.ButtonEvent.Type
CRUISE_LONG_PRESS = 50
CRUISE_NEAREST_FUNC = {
  ButtonType.accelCruise: math.ceil,
  ButtonType.decelCruise: math.floor,
}
CRUISE_INTERVAL_SIGN = {
  ButtonType.accelCruise: +1,
  ButtonType.decelCruise: -1,
}


@dataclass(frozen=True)
class SlcPendingConfirmation:
  session_id: str
  decision_id: int
  presentation_id: int


@dataclass(frozen=True)
class SlcConsumedButton:
  pending: SlcPendingConfirmation
  button: str


SlcWheelContext = tuple[str, int]


def validated_initial_cruise_speed(value: object) -> int:
  if type(value) is int and V_CRUISE_INITIAL <= value <= V_CRUISE_MAX:
    return value
  return V_CRUISE_INITIAL


def slc_target_kph(target_mps: float, is_metric: bool) -> float:
  target = round(target_mps * CV.MS_TO_KPH) if is_metric else round(target_mps * CV.MS_TO_MPH) * CV.MPH_TO_KPH
  return float(np.clip(round(target, 1), V_CRUISE_MIN, V_CRUISE_MAX))


class VCruiseHelper:
  def __init__(self, CP):
    self.CP = CP
    from opendbc.car.hyundai.software_cruise import selected as hyundai_software_selected
    self.hyundai_software_cruise = hyundai_software_selected(CP)
    # Tesla Model 3/Y with Comma can set speed on Tesla dashboard on: the comma owns SET and the car's is scrolled to
    # match. Card keeps this current from the saved switch (speed_limits/tesla_set_speed_card.py).
    self.tesla_set_speed = False
    self.tesla_pedal_hold = False  # After an accelerator override: Hold the speed you reached, applied by card there
    self.slc_pcm = False  # live Speed Limit Controller writes SET on that Tesla
    self.intervals = CruiseIntervals()
    self.low_speed_on_set = False
    self.v_cruise_kph = V_CRUISE_UNSET
    self.v_cruise_cluster_kph = V_CRUISE_UNSET
    self.v_cruise_kph_last = 0
    self.cluster_delta_kph = 0.
    self.pending_resume_ns = 0
    self.button_timers = {ButtonType.decelCruise: 0, ButtonType.accelCruise: 0}
    self.button_change_states = {btn: {"standstill": False, "enabled": False} for btn in self.button_timers}
    self.pcm_slc_sample: tuple[float, int] | None = None
    self.pcm_slc_button = ButtonType.unknown
    self.slc_cruise_change: tuple[float, float, str, bool] | None = None
    self.slc_consumed_button: SlcConsumedButton | None = None
    self.slc_suppressed_buttons: set[ButtonType] = set()
    self.slc_released_suppressed = False
    self.slc_wheel_press: SlcWheelContext | None = None
    self.slc_wheel_tap: SlcWheelContext | None = None
    self.slc_stop_kph: float | None = None  # SLC's limit plus offset; a step never skips over it

  @property
  def v_cruise_initialized(self):
    return self.v_cruise_kph != V_CRUISE_UNSET

  def update_v_cruise(self, CS, enabled, is_metric, slc_pending: SlcPendingConfirmation | None = None, *,
                      slc_enabled: bool = False, wheel_context: SlcWheelContext | None = None):
    from opendbc.car.subaru.software_cruise import selected as subaru_software_selected
    stock_software = subaru_software_selected(self.CP) or self.hyundai_software_cruise or self.tesla_set_speed
    pcm_cruise = self.CP.pcmCruise
    software_cruise = not pcm_cruise or stock_software
    self.slc_pcm = bool(slc_enabled and self.tesla_set_speed)
    self.slc_cruise_change = None
    self.slc_consumed_button = None
    self.slc_released_suppressed = False
    self.slc_wheel_tap = None
    self.v_cruise_kph_last = self.v_cruise_kph
    now_ns = monotonic_ns()
    cruise = CS.cruiseState
    available = cruise.available
    if not available or now_ns - self.pending_resume_ns > 500_000_000:
      self.pending_resume_ns = 0
    if not pcm_cruise:
      for button in CS.buttonEvents:
        self.pending_resume_ns = 0
        resume_edge = not button.pressed or self.CP.brand == 'gm' and CS.buttonEnable
        if (not enabled and available and resume_edge and
            button.type in (ButtonType.accelCruise, ButtonType.resumeCruise) and self.v_cruise_initialized):
          self.pending_resume_ns = now_ns

    if software_cruise or slc_enabled and self.CP.openpilotLongitudinalControl or self.slc_suppressed_buttons:
      self._update_slc_button_latches(CS, enabled, slc_pending)

    if (not slc_enabled or not enabled or pcm_cruise or slc_pending is not None or
        not available or ButtonType.accelCruise in self.slc_suppressed_buttons):
      wheel_context = None
    if wheel_context != self.slc_wheel_press:
      self.slc_wheel_press = None
    if wheel_context is not None and self.button_timers[ButtonType.accelCruise] == 0:
      pressed = {b.type.raw for b in CS.buttonEvents if b.pressed}
      if ButtonType.accelCruise in pressed and ButtonType.resumeCruise not in pressed:
        self.slc_wheel_press = wheel_context

    if available:
      if software_cruise:
        if stock_software and (not enabled or not self.v_cruise_initialized):
          stock_kph = cruise.speed * CV.MS_TO_KPH
          self.v_cruise_kph = stock_kph if 0 < stock_kph < V_CRUISE_UNSET else V_CRUISE_UNSET
        self._update_v_cruise_non_pcm(CS, enabled, is_metric)
        self._sync_cluster_set()
        self.update_button_timers(CS, enabled)
      else:
        speed = cruise.speed
        self.v_cruise_kph = speed * CV.MS_TO_KPH
        self.v_cruise_cluster_kph = cruise.speedCluster * CV.MS_TO_KPH
        self._update_toyota_pcm_slc_change(CS, enabled, now_ns)
        if speed == 0:
          self.v_cruise_kph = V_CRUISE_UNSET
          self.v_cruise_cluster_kph = V_CRUISE_UNSET
        elif speed == -1:
          self.v_cruise_kph = -1
          self.v_cruise_cluster_kph = -1
    else:
      self.v_cruise_kph = V_CRUISE_UNSET
      self.v_cruise_cluster_kph = V_CRUISE_UNSET
      self.pcm_slc_sample = None
      self.pcm_slc_button = ButtonType.unknown
      if software_cruise:
        self.update_button_timers(CS, enabled)
    if self.button_timers[ButtonType.accelCruise] == 0:
      self.slc_wheel_press = None

  def _update_toyota_pcm_slc_change(self, CS, enabled: bool, now_ns: int) -> None:
    """Observe a physical PCM speed change without writing stock selected speed."""
    previous = self.pcm_slc_sample
    button = self.pcm_slc_button
    self.pcm_slc_sample = None
    self.pcm_slc_button = ButtonType.unknown
    if (self.CP.brand != 'toyota' or not self.CP.openpilotLongitudinalControl or
        not enabled or not CS.canValid or CS.canTimeout or not CS.cruiseState.enabled or
        CS.standstill or CS.cruiseState.standstill or
        not math.isfinite(self.v_cruise_kph) or not V_CRUISE_MIN <= self.v_cruise_kph <= V_CRUISE_MAX):
      return
    continuous = previous is not None and 0 < now_ns - previous[1] <= 150_000_000
    if not continuous:
      button = ButtonType.unknown
    # A held stalk can generate multiple PCM steps. On release, the previous
    # held direction remains eligible for this frame only; no guessed time window.
    held = button
    for edge in CS.buttonEvents:
      if edge.type in (ButtonType.accelCruise, ButtonType.decelCruise):
        if edge.pressed:
          button = held = edge.type
        elif edge.type == held:
          held = ButtonType.unknown
    if continuous:
      delta = self.v_cruise_kph - previous[0]
      if (not self.slc_suppressed_buttons and not self.slc_released_suppressed and
          ((button == ButtonType.accelCruise and delta > 0.) or
           (button == ButtonType.decelCruise and delta < 0.))):
        self.slc_cruise_change = (previous[0] / 3.6, self.v_cruise_kph / 3.6,
                                  'accel' if delta > 0. else 'decel', False)
    self.pcm_slc_button = held
    self.pcm_slc_sample = (float(self.v_cruise_kph), now_ns)

  def _update_slc_button_latches(self, CS, enabled, slc_pending: SlcPendingConfirmation | None) -> None:
    for b in CS.buttonEvents:
      button = b.type.raw
      if button not in self.button_timers:
        continue
      if not b.pressed and button in self.slc_suppressed_buttons:
        self.slc_suppressed_buttons.remove(button)
        self.slc_released_suppressed = True
        self.button_timers[button] = 0
      elif (b.pressed and enabled and CS.cruiseState.available and slc_pending is not None and
            not (self.CP.pcmCruise and button == ButtonType.accelCruise and
                 (CS.standstill or CS.cruiseState.standstill or not CS.cruiseState.enabled)) and
            button not in self.slc_suppressed_buttons):
        self.slc_suppressed_buttons.add(button)
        self.slc_consumed_button = SlcConsumedButton(slc_pending, 'accel' if button == ButtonType.accelCruise else 'decel')

  def _update_v_cruise_non_pcm(self, CS, enabled, is_metric):
    # handle button presses. TODO: this should be in state_control, but a decelCruise press
    # would have the effect of both enabling and changing speed is checked after the state transition
    if not enabled:
      return
    if self.slc_released_suppressed:
      return

    long_press = False
    button_type = None

    for b in CS.buttonEvents:
      if b.type.raw in self.button_timers and not b.pressed:
        if self.button_timers[b.type.raw] > CRUISE_LONG_PRESS:
          return  # end long press
        button_type = b.type.raw
        break
    else:
      for k, timer in self.button_timers.items():
        if timer and timer % CRUISE_LONG_PRESS == 0:
          button_type = k
          long_press = True
          break

    if button_type is None:
      return

    if button_type in self.slc_suppressed_buttons:
      return

    # Don't adjust speed when pressing resume to exit standstill
    cruise_standstill = self.button_change_states[button_type]["standstill"] or CS.cruiseState.standstill
    if button_type == ButtonType.accelCruise and cruise_standstill:
      return

    # Don't adjust speed if we've enabled since the button was depressed (some ports enable on rising edge)
    if not self.button_change_states[button_type]["enabled"]:
      return

    changed = self.adjust_v_cruise(button_type, CS, is_metric, long_press=long_press)
    if changed and button_type == ButtonType.accelCruise and not long_press and self.button_timers[button_type] > 0:
      self.slc_wheel_tap = self.slc_wheel_press

  def _sync_cluster_set(self):
    self.v_cruise_cluster_kph = self.v_cruise_kph
    if self.cluster_delta_kph and V_CRUISE_MIN <= self.v_cruise_kph < V_CRUISE_MAX:
      self.v_cruise_cluster_kph = min(V_CRUISE_MAX, self.v_cruise_kph + self.cluster_delta_kph)

  def adjust_v_cruise(self, button_type, CS, is_metric: bool, *, long_press: bool = False) -> bool:
    """Apply the normal software cruise step without synthesizing button events."""
    from opendbc.car.subaru.software_cruise import selected as subaru_software_selected
    stock_software = subaru_software_selected(self.CP) or self.hyundai_software_cruise or self.tesla_set_speed
    if ((self.CP.pcmCruise and not stock_software) or button_type not in (ButtonType.accelCruise, ButtonType.decelCruise) or
        not 0 < self.v_cruise_kph < V_CRUISE_UNSET or
        (button_type == ButtonType.accelCruise and CS.cruiseState.standstill)):
      return False
    v_cruise_delta = 1. if is_metric else IMPERIAL_INCREMENT
    previous_kph = self.v_cruise_kph
    interval = self.intervals.held if long_press else self.intervals.short
    v_cruise_delta = v_cruise_delta * interval
    selected = self.v_cruise_kph + self.cluster_delta_kph
    display_speed = round(selected if is_metric else selected * CV.KPH_TO_MPH)
    if interval % 5 == 0 and display_speed % interval != 0:
      # partial interval
      step = CRUISE_NEAREST_FUNC[button_type](display_speed / interval) * interval
      self.v_cruise_kph = step * (1. if is_metric else CV.MPH_TO_KPH) - self.cluster_delta_kph
    else:
      self.v_cruise_kph += v_cruise_delta * CRUISE_INTERVAL_SIGN[button_type]
    stop = self.slc_stop_kph
    if stop is not None:
      stop -= self.cluster_delta_kph
    if stop is not None and min(previous_kph, self.v_cruise_kph) < stop < max(previous_kph, self.v_cruise_kph):
      self.v_cruise_kph = stop

    # If set is pressed while overriding, clip cruise speed to minimum of vEgo
    if CS.gasPressed and button_type in (ButtonType.decelCruise, ButtonType.setCruise):
      self.v_cruise_kph = max(self.v_cruise_kph, CS.vEgo * CV.MS_TO_KPH)

    self.v_cruise_kph = np.clip(round(self.v_cruise_kph, 1), V_CRUISE_MIN, V_CRUISE_MAX)
    self._sync_cluster_set()
    if 0 < previous_kph < V_CRUISE_UNSET and self.v_cruise_kph != previous_kph:
      button = "accel" if button_type == ButtonType.accelCruise else "decel"
      self.slc_cruise_change = (float(previous_kph / 3.6), float(self.v_cruise_kph / 3.6), button, long_press)

    return self.v_cruise_kph != previous_kph

  def update_button_timers(self, CS, enabled):
    # increment timer for buttons still pressed
    for k in self.button_timers:
      if self.button_timers[k] > 0:
        self.button_timers[k] += 1

    for b in CS.buttonEvents:
      if b.type.raw in self.button_timers:
        # Start/end timer and store current state on change of button pressed
        self.button_timers[b.type.raw] = 1 if b.pressed else 0
        self.button_change_states[b.type.raw] = {"standstill": CS.cruiseState.standstill, "enabled": enabled}

  def apply_slc_target(self, target_mps: float, is_metric: bool) -> None:
    """Set the software cruise ceiling for engagement or a qualified driver request."""
    # Match ordinary button precision so stepping away and back restores this target.
    self.cluster_delta_kph = 0.
    self.v_cruise_kph = slc_target_kph(target_mps, is_metric)
    self.v_cruise_cluster_kph = self.v_cruise_kph

  def initialize_v_cruise(self, CS, experimental_mode: bool, *, resume: bool | None = None,
                          initial_speed: object = V_CRUISE_INITIAL, slc_target_mps: float | None = None, is_metric: bool = False) -> bool:
    """Return whether engagement used the supplied SLC target."""
    if (not self.CP.openpilotLongitudinalControl or slc_target_mps is None or type(slc_target_mps) not in (int, float) or
        not math.isfinite(slc_target_mps) or not V_CRUISE_MIN / 3.6 - 1e-5 <= slc_target_mps <= V_CRUISE_MAX / 3.6 + 1e-5):
      slc_target_mps = None
    # Native cruise owns PCM SET, including when SLC supplies a planner cap. On a Tesla where SLC writes SET (slc_pcm),
    # engaging starts SET at the current limit.
    if self.CP.pcmCruise and (not self.slc_pcm or slc_target_mps is None):
      return False
    # A car-owned acknowledgment can outlive the physical button event.
    if resume is None:
      age = monotonic_ns() - self.pending_resume_ns
      resume = (0 < self.pending_resume_ns and 0 <= age <= 500_000_000) or any(
        b.type in (ButtonType.accelCruise, ButtonType.resumeCruise) for b in CS.buttonEvents)
    self.pending_resume_ns = 0
    if resume and self.v_cruise_initialized and not (self.slc_pcm and slc_target_mps is not None):
      self.v_cruise_kph = self.v_cruise_kph_last
      self._sync_cluster_set()
      return False
    elif slc_target_mps is not None:
      self.apply_slc_target(slc_target_mps, is_metric)
      return True
    else:
      floor = validated_initial_cruise_speed(initial_speed)
      if self.low_speed_on_set and math.isfinite(self.CP.minEnableSpeed):
        floor = max(V_CRUISE_MIN, math.ceil(self.CP.minEnableSpeed * CV.MS_TO_KPH))
      self.v_cruise_kph = int(round(np.clip(CS.vEgo * CV.MS_TO_KPH, floor, V_CRUISE_MAX)))

      self.cluster_delta_kph = 0.
      if (self.CP.carFingerprint == 'GENESIS_GV70_ELECTRIFIED_1ST_GEN' and self.CP.openpilotLongitudinalControl and
          CS.vEgo * CV.MS_TO_KPH >= floor and CS.vEgoCluster > CS.vEgo):
        # Keep the physical SET in wheel-speed coordinates. Step the displayed SET in cluster coordinates.
        delta = (CS.vEgoCluster - CS.vEgo) * CV.MS_TO_KPH
        if 0. < delta <= 3.:
          self.v_cruise_kph = min(round(CS.vEgo * CV.MS_TO_KPH, 1), V_CRUISE_MAX)
          self.cluster_delta_kph = round(delta, 1)
    self._sync_cluster_set()
    return False
