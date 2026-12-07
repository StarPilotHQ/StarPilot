"""Optional Pacifica Hybrid stock-ACC gradual setpoint pacing (jvePilot-style)."""

from opendbc.car.common.conversions import Conversions as CV

PACIFICA_HYBRID_ECO_MIN_MPH = 2
PACIFICA_HYBRID_ECO_MAX_MPH = 7
PACIFICA_HYBRID_ECO_MIN_SET_MPH = 20
PACIFICA_HYBRID_ECO_FLAG_SHIFT = 4
PACIFICA_HYBRID_ECO_FLAG_MASK = 0x7 << PACIFICA_HYBRID_ECO_FLAG_SHIFT

ECO_BUTTON_COOLDOWN_S = 0.2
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
    self.prev_acc_speed_mph: int | None = None
    self.was_enabled = False
    self.last_eco_cmd_frame = -1000
    self.last_driver_btn_frame = -1000

  def reset(self) -> None:
    self.max_speed_mph = None
    self.prev_acc_speed_mph = None
    self.was_enabled = False

  def update(self, frame: int, dt: float, *, enabled: bool, can_valid: bool,
             v_ego_ms: float, acc_speed_ms: float, gas_pressed: bool, brake_pressed: bool,
             pause_stock_acc: bool, can_send_button: bool,
             driver_accel: bool = False, driver_decel: bool = False,
             driver_resume: bool = False, driver_cancel: bool = False) -> str | None:
    if self.max_future_speed_mph <= 0:
      return None

    if not enabled or not can_valid or pause_stock_acc or driver_cancel:
      self.reset()
      return None

    acc_speed_mph = round(acc_speed_ms * CV.MS_TO_MPH)
    v_ego_mph = v_ego_ms * CV.MS_TO_MPH

    if not self.was_enabled or self.max_speed_mph is None:
      self.max_speed_mph = max(PACIFICA_HYBRID_ECO_MIN_SET_MPH, acc_speed_mph)
      self.prev_acc_speed_mph = acc_speed_mph
      self.was_enabled = True

    if driver_accel or driver_decel or driver_resume:
      self.last_driver_btn_frame = frame

    in_driver_window = (frame - self.last_driver_btn_frame) * dt <= DRIVER_BUTTON_HOLD_OFF_S

    delta_mph = acc_speed_mph - self.prev_acc_speed_mph if self.prev_acc_speed_mph is not None else 0
    self.prev_acc_speed_mph = acc_speed_mph

    if delta_mph != 0 and in_driver_window:
      if driver_resume and acc_speed_mph > self.max_speed_mph:
        self.max_speed_mph = acc_speed_mph
      else:
        self.max_speed_mph = max(PACIFICA_HYBRID_ECO_MIN_SET_MPH, self.max_speed_mph + delta_mph)

    if not can_send_button or in_driver_window or gas_pressed or brake_pressed:
      return None
    if (frame - self.last_eco_cmd_frame) * dt < ECO_BUTTON_COOLDOWN_S:
      return None

    eco_cap_mph = max(PACIFICA_HYBRID_ECO_MIN_SET_MPH, v_ego_mph + self.max_future_speed_mph)
    target_mph = round(min(self.max_speed_mph, eco_cap_mph))

    if target_mph < acc_speed_mph and acc_speed_mph > PACIFICA_HYBRID_ECO_MIN_SET_MPH:
      self.last_eco_cmd_frame = frame
      return "decel"
    if target_mph > acc_speed_mph:
      self.last_eco_cmd_frame = frame
      return "accel"
    return None
