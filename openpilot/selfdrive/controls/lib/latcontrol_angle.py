from collections import deque
import math

from openpilot.cereal import log
from opendbc.car.honda.values import CAR as HONDA_CAR, HondaFlags, accord_angle_at_own_ratio
from openpilot.selfdrive.controls.lib.latcontrol import LatControl
from openpilot.starpilot.car.subaru.angle_tune import _ascent_angle_tracking_target, _ascent_low_speed_angle_target

# TODO This is speed dependent
STEER_ANGLE_SATURATION_THRESHOLD = 2.5  # Degrees


class LatControlAngle(LatControl):
  def __init__(self, CP, CI, dt):
    super().__init__(CP, CI, dt)
    self.is_ascent = CP.brand == 'subaru' and CP.carFingerprint == 'SUBARU_ASCENT_2023'
    self.ascent_angle_target = None
    self.sat_check_min_speed = 5.
    # Accord on the angle-loop EPS: the EPS angle loop lags 0.3-0.6 s, so a raw angle-error rule flags ordinary turn
    # entries; its carcontroller limits the setpoint itself (lateral accel/jerk, error clip), so use carOutput instead
    self.is_accord_angle_loop = CP.brand == "honda" and bool(CP.flags & HondaFlags.EPS_ANGLE_LOOP_FW)
    self.use_steer_limited_by_safety = CP.brand in ("tesla", "hyundai") or self.is_accord_angle_loop
    self.is_accord = CP.carFingerprint == HONDA_CAR.HONDA_ACCORD
    # FOPDT delay-aligned expected steering angle tracker for non-safety-flagged angle EPS platforms
    # (prevents normal 0.15-0.5 s turn-entry lag from false-triggering saturation & freezing learning).
    self._des_history: deque[float] = deque(maxlen=max(10, int(round(1.0 / max(dt, 1e-3)))))
    self._expected_angle_deg: float | None = None

  def reset(self):
    super().reset()
    self.ascent_angle_target = None
    self._des_history.clear()
    self._expected_angle_deg = None

  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, curvature_limited, lat_delay):
    angle_log = log.ControlsState.LateralAngleState.new_message()

    if not active:
      angle_log.active = False
      angle_steers_des = float(CS.steeringAngleDeg)
      self.ascent_angle_target = angle_steers_des
      self._des_history.clear()
      self._expected_angle_deg = angle_steers_des
    else:
      angle_log.active = True
      angle_steers_des = math.degrees(VM.get_steer_from_curvature(-desired_curvature, CS.vEgo, params.roll))
      if self.is_accord:
        # controlsd took sR from the rack map at the MEASURED angle; re-evaluate it at the desired angle
        angle_steers_des = accord_angle_at_own_ratio(angle_steers_des, VM.sR)
      angle_steers_des += params.angleOffsetDeg
      if self.is_ascent:
        if self.ascent_angle_target is None:
          self.ascent_angle_target = float(CS.steeringAngleDeg)
        self.ascent_angle_target = _ascent_low_speed_angle_target(
          angle_steers_des, self.ascent_angle_target, CS.vEgo, bool(CS.steeringPressed), self.dt)
        angle_steers_des = _ascent_angle_tracking_target(
          self.ascent_angle_target, CS.steeringAngleDeg, CS.vEgo, bool(CS.steeringPressed))
      if math.isfinite(angle_steers_des):
        self._des_history.append(angle_steers_des)
        if math.isfinite(lat_delay) and lat_delay > 0.02 and len(self._des_history) > 0:
          d_clamped = min(max(float(lat_delay), 0.0), 0.65)
          tau = min(0.12, 0.45 * d_clamped)
          dead_time = max(0.0, d_clamped - tau)
          delay_ticks = min(len(self._des_history) - 1, int(round(dead_time / max(self.dt, 1e-3))))
          des_delayed = self._des_history[-1 - delay_ticks]
          alpha = 1.0 - math.exp(-self.dt / max(tau, 1e-3))
          if self._expected_angle_deg is None or not math.isfinite(self._expected_angle_deg):
            self._expected_angle_deg = float(CS.steeringAngleDeg) if math.isfinite(CS.steeringAngleDeg) else angle_steers_des
          self._expected_angle_deg += alpha * (des_delayed - self._expected_angle_deg)
        else:
          self._expected_angle_deg = angle_steers_des
      else:
        self._des_history.clear()
        self._expected_angle_deg = None

    if self.use_steer_limited_by_safety:
      # these cars' carcontrollers calculate max lateral accel and jerk, so we can rely on carOutput for saturation
      angle_control_saturated = steer_limited_by_safety
    else:
      # Require BOTH instantaneous and FOPDT delay-aligned expected angle errors to exceed threshold:
      # - Fast/responsive EPS already tracking angle_steers_des never false-triggers on lagged expected_deg.
      # - Lagged EPS smoothly tracking expected_deg never false-triggers on normal turn-entry lag.
      # - Genuine sustained torque/angle walls exceed BOTH cleanly.
      expected_deg = angle_steers_des if self._expected_angle_deg is None else self._expected_angle_deg
      angle_control_saturated = (
        math.isfinite(angle_steers_des)
        and math.isfinite(expected_deg)
        and math.isfinite(CS.steeringAngleDeg)
        and abs(angle_steers_des - CS.steeringAngleDeg) > STEER_ANGLE_SATURATION_THRESHOLD
        and abs(expected_deg - CS.steeringAngleDeg) > STEER_ANGLE_SATURATION_THRESHOLD
      )
    angle_log.saturated = bool(self._check_saturation(angle_control_saturated, CS, False, curvature_limited))
    angle_log.steeringAngleDeg = float(CS.steeringAngleDeg)
    angle_log.steeringAngleDesiredDeg = angle_steers_des
    return 0, float(angle_steers_des), angle_log
