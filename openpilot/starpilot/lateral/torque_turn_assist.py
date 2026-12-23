import math

from opendbc.car import structs
from opendbc.car.toyota.values import STEER_THRESHOLD as TOYOTA_STEER_THRESHOLD
from openpilot.common.scalar_clip import clip_scalar
from openpilot.starpilot.lateral.model_turn_assist import CURVATURE_HOLD_CONFIRM_MIN, CURVATURE_HOLD_RELEASE_SPEED
from openpilot.starpilot.lateral.ioniq6_policy import get_ioniq_6_low_speed_angle_assist_torque


class TorqueTurnAssist:
  def __init__(self, cp):
    minimum = float(cp.minSteerSpeed)
    self.minimum_speed = max(0.044704, minimum) if math.isfinite(minimum) else math.inf
    self.toyota = cp.brand == 'toyota'
    self.last_angle = None
    self.winding = False

  def driver_limit(self, active, cs, vm, params, curvature, torque):
    if not (active and cs.steeringPressed and self.minimum_speed <= cs.vEgo and 1.5 < cs.vEgo < CURVATURE_HOLD_RELEASE_SPEED and
            math.isfinite(cs.aEgo) and cs.aEgo > 0. and cs.gearShifter == structs.CarState.GearShifter.drive and cs.canValid and
            not (cs.canTimeout or cs.standstill or cs.brakePressed or cs.steeringDisengage or cs.steerFaultTemporary or
                 cs.steerFaultPermanent or cs.leftBlindspot or cs.rightBlindspot)):
      self.last_angle = None
      self.winding = False
      return torque

    direction = int(cs.leftBlinker) - int(cs.rightBlinker)
    driver = cs.steeringTorque * direction
    actual = (cs.steeringAngleDeg - params.angleOffsetDeg) * direction
    if not (math.isfinite(driver) and driver > 0. and math.isfinite(actual) and actual > 0. and
            math.isfinite(curvature) and curvature * direction < -CURVATURE_HOLD_CONFIRM_MIN):
      self.last_angle = None
      self.winding = False
      return torque

    if self.toyota:
      if not (driver > TOYOTA_STEER_THRESHOLD and cs.steeringRateDeg * direction >= 0. and torque * direction < 0.):
        return torque
      ratio = TOYOTA_STEER_THRESHOLD / driver
    else:
      # Some steering speed signals are unsigned. Preserve unwind across repeated sensor samples.
      if self.last_angle is None or (self.last_angle - params.angleOffsetDeg) * direction <= 0.:
        self.winding = False
      elif cs.steeringAngleDeg != self.last_angle:
        self.winding = (cs.steeringAngleDeg - self.last_angle) * direction > 0.
      self.last_angle = cs.steeringAngleDeg
      if not self.winding or torque * direction >= 0.:
        return torque
      # steeringPressed already uses the vehicle's own effort threshold. Measure overtravel in wheel degrees.
      desired = math.degrees(vm.get_steer_from_curvature(-curvature, cs.vEgo, params.roll)) * direction
      if not 0. < desired < actual:
        return torque
      ratio = desired / actual

    weight = min(1., cs.vEgo - 1.5, CURVATURE_HOLD_RELEASE_SPEED - cs.vEgo)
    limit = 1. - weight * (1. - ratio ** 2)
    return clip_scalar(torque, -limit, limit)

  def apply(self, cs, vm, params, curvature, output, limit):
    if (not math.isfinite(cs.vEgo) or cs.vEgo < self.minimum_speed or cs.standstill or cs.steeringPressed or
        cs.steerFaultTemporary or cs.steerFaultPermanent or cs.gearShifter not in (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.low)):
      return output
    desired = math.degrees(vm.get_steer_from_curvature(-curvature, cs.vEgo, params.roll))
    actual = cs.steeringAngleDeg - params.angleOffsetDeg
    if not all(math.isfinite(value) for value in (desired, actual, output, limit)) or limit < 0:
      return output
    adjusted = get_ioniq_6_low_speed_angle_assist_torque(desired, actual, output, cs.vEgo)
    return max(-limit, min(limit, adjusted))
