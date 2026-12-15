import math

from opendbc.car.common.filter_simple import FirstOrderFilter
from openpilot.starpilot.conditional_mode.ui_action import fresh_service


class CrosstrekGrade:
  """Trim 2018–19 Crosstrek Alpha Long commands on grades while moving."""

  def __init__(self, dt):
    self.pitch = FirstOrderFilter(0.0, 0.50, dt)

  def apply(self, accel, limits, cs, plan, sm, pose, calibrated, now_ns, *, active):
    if (not active or not cs.canValid or cs.canTimeout or cs.accFaulted or
        cs.gasPressed or cs.brakePressed or cs.standstill or cs.cruiseState.standstill or
        not math.isfinite(cs.vEgo) or cs.vEgo <= 3.0 or plan.shouldStop or
        not math.isfinite(accel) or not math.isfinite(plan.aTarget) or not calibrated or pose is None):
      self.pitch.x = 0.0
      return accel

    device = sm['deviceState']
    drive = int(device.startedMonoTime)
    motion = sm['deviceMotion']
    pitch = float(pose.orientation.xyz[1])
    if (not device.started or not 0 < drive < now_ns or
        not fresh_service(sm, 'deviceState', drive, now_ns, 1_000_000_000) or
        not fresh_service(sm, 'deviceMotion', drive, now_ns, 150_000_000) or
        not fresh_service(sm, 'longitudinalPlan', drive, now_ns, 250_000_000) or
        not (motion.inputsOK and motion.sensorsOK and motion.orientationNED.valid) or
        not math.isfinite(pitch) or abs(pitch) > 0.15):
      self.pitch.x = 0.0
      return accel

    filtered = self.pitch.update(pitch)
    grade = math.copysign(max(0.0, abs(filtered) - 0.015), filtered)
    correction = min(0.40, 0.65 * 9.81 * abs(math.sin(grade))) * min(1.0, (cs.vEgo - 3.0) / 2.0)
    if (pitch > 0.015 and grade > 0 and accel > 0.15 and plan.aTarget > 0.15 and
        not plan.hasLead and plan.longitudinalPlanSource == 'cruise'):
      return min(accel + correction, limits[1])
    if pitch < -0.015 and grade < 0 and accel < -0.15 and plan.aTarget < -0.15:
      return max(accel - correction, limits[0])
    return accel
