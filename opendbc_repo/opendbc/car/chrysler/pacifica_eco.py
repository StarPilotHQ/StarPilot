"""Optional Pacifica Hybrid stock-ACC gradual setpoint pacing (jvePilot-style)."""

from opendbc.car.common.conversions import Conversions as CV

PACIFICA_HYBRID_ECO_MIN_MPH = 2
PACIFICA_HYBRID_ECO_MAX_MPH = 7
PACIFICA_HYBRID_ECO_MIN_SET_MPH = 20
PACIFICA_HYBRID_ECO_FLAG_SHIFT = 4
PACIFICA_HYBRID_ECO_FLAG_MASK = 0x7 << PACIFICA_HYBRID_ECO_FLAG_SHIFT

# Matches jvePilot wheel_button_control: 3-frame button burst followed by 1 neutral frame
ECO_BUTTON_OFFSETS = (1, 1, 0, None)
DRIVER_BUTTON_HOLD_OFF_S = 0.35


def clip_pacifica_hybrid_eco_mph(raw) -> int:
  """Return 0 (disabled) or an integer cap clamped to [2, 7] mph."""
  try:
    value = int(raw)
  except (TypeError, ValueError):
    return 0
  if value <= 0:
    return 0
  return max(PACIFICA_HYBRID_ECO_MIN_MPH, min(PACIFICA_HYBRID_ECO_MAX_MPH, value))


def pacifica_hybrid_eco_supported(cp) -> bool:
  from opendbc.car import structs
  from opendbc.car.chrysler.values import PACIFICA_HYBRID_ECO_CARS, ChryslerSafetyFlags
  if (cp is None or cp.brand != "chrysler" or cp.carFingerprint not in PACIFICA_HYBRID_ECO_CARS or
      not cp.pcmCruise or cp.openpilotLongitudinalControl or cp.passive or cp.dashcamOnly or cp.notCar or
      len(cp.safetyConfigs) != 1 or cp.safetyConfigs[0].safetyModel != structs.CarParams.SafetyModel.chrysler):
    return False
  allowed_bits = int(ChryslerSafetyFlags.AOL_PACIFICA_HYBRID_SET_GUARD | ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
  return (int(cp.safetyConfigs[0].safetyParam) & ~allowed_bits) == 0


def apply_pacifica_hybrid_eco(cp, max_future_speed_mph: int) -> None:
  from opendbc.car.chrysler.values import ChryslerSafetyFlags
  if not pacifica_hybrid_eco_supported(cp):
    return
  mph = clip_pacifica_hybrid_eco_mph(max_future_speed_mph)
  cp.flags = (int(cp.flags) & ~PACIFICA_HYBRID_ECO_FLAG_MASK) | (mph << PACIFICA_HYBRID_ECO_FLAG_SHIFT)
  if mph > 0:
    cp.safetyConfigs[0].safetyParam |= int(ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
  else:
    cp.safetyConfigs[0].safetyParam &= ~int(ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)


def pacifica_hybrid_eco_mph(cp) -> int:
  from opendbc.car.chrysler.values import ChryslerSafetyFlags
  if not pacifica_hybrid_eco_supported(cp):
    return 0
  if not (int(cp.safetyConfigs[0].safetyParam) & int(ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)):
    return 0
  raw = (int(cp.flags) & PACIFICA_HYBRID_ECO_FLAG_MASK) >> PACIFICA_HYBRID_ECO_FLAG_SHIFT
  return raw if PACIFICA_HYBRID_ECO_MIN_MPH <= raw <= PACIFICA_HYBRID_ECO_MAX_MPH else 0


class PacificaHybridEcoPacer:
  """Track the driver's desired max cruise speed and pace stock ACC via ACC_Decel / ACC_Accel."""

  def __init__(self, max_future_speed_mph: int):
    self.max_future_speed_mph = clip_pacifica_hybrid_eco_mph(max_future_speed_mph)
    self.max_speed_mph: int | None = None
    self.last_max_speed_mph: int | None = None
    self.last_paced_speed_mph: int | None = None
    self.prev_acc_speed_mph: int | None = None
    self.was_enabled = False
    self.last_button_counter = -1
    self.button_frame = -1
    self.last_driver_btn_frame = -1000

  def _disengage(self) -> None:
    if self.was_enabled and self.max_speed_mph is not None:
      self.last_max_speed_mph = self.max_speed_mph
      self.last_paced_speed_mph = self.prev_acc_speed_mph
    self.max_speed_mph = None
    self.prev_acc_speed_mph = None
    self.was_enabled = False
    self.button_frame = -1

  def update(self, frame: int, dt: float, *, enabled: bool, can_valid: bool, button_counter: int,
             v_ego_ms: float, acc_speed_ms: float, gas_pressed: bool, brake_pressed: bool,
             pause_stock_acc: bool, can_send_button: bool,
             driver_accel: bool = False, driver_decel: bool = False,
             driver_resume: bool = False, driver_cancel: bool = False) -> tuple[str | None, int]:
    if self.max_future_speed_mph <= 0:
      return None, 0

    if not can_valid:
      return None, 0

    if not enabled or pause_stock_acc or driver_cancel:
      self._disengage()
      return None, 0

    acc_speed_mph = round(acc_speed_ms * CV.MS_TO_MPH)
    v_ego_mph = v_ego_ms * CV.MS_TO_MPH

    if driver_accel or driver_decel or driver_resume:
      self.last_driver_btn_frame = frame

    if not self.was_enabled or self.max_speed_mph is None:
      restore_prev = (
        self.last_max_speed_mph is not None and
        not (driver_accel or driver_decel) and
        (driver_resume or (self.last_paced_speed_mph is not None and acc_speed_mph <= self.last_paced_speed_mph + 1))
      )
      if restore_prev:
        self.max_speed_mph = max(self.last_max_speed_mph, acc_speed_mph)
      else:
        self.max_speed_mph = max(PACIFICA_HYBRID_ECO_MIN_SET_MPH, acc_speed_mph)
      self.prev_acc_speed_mph = acc_speed_mph
      self.was_enabled = True

    in_driver_window = (frame - self.last_driver_btn_frame) * dt <= DRIVER_BUTTON_HOLD_OFF_S

    delta_mph = acc_speed_mph - self.prev_acc_speed_mph if self.prev_acc_speed_mph is not None else 0
    self.prev_acc_speed_mph = acc_speed_mph

    if delta_mph != 0 and in_driver_window:
      if driver_resume and acc_speed_mph > self.max_speed_mph:
        self.max_speed_mph = acc_speed_mph
      else:
        self.max_speed_mph = max(PACIFICA_HYBRID_ECO_MIN_SET_MPH, self.max_speed_mph + delta_mph)

    if button_counter == self.last_button_counter:
      return None, 0
    self.last_button_counter = button_counter
    self.button_frame += 1

    if not can_send_button or in_driver_window or gas_pressed or brake_pressed:
      return None, 0

    offset = ECO_BUTTON_OFFSETS[self.button_frame % len(ECO_BUTTON_OFFSETS)]
    if offset is None:
      return None, 0

    eco_cap_mph = max(PACIFICA_HYBRID_ECO_MIN_SET_MPH, v_ego_mph + self.max_future_speed_mph)
    target_mph = round(min(self.max_speed_mph, eco_cap_mph))

    if target_mph < acc_speed_mph and acc_speed_mph > PACIFICA_HYBRID_ECO_MIN_SET_MPH:
      return "decel", offset
    if target_mph > acc_speed_mph:
      return "accel", offset
    return None, 0
