"""Bounded feedback damping and feedforward lead for the manual MQB Golf."""
import math

from opendbc.car import structs
from opendbc.car.volkswagen.long_aol import qualified
from opendbc.car.volkswagen.values import CAR
from openpilot.common.scalar_clip import clip_float64


def supported(cp):
  return (cp.carFingerprint == CAR.VOLKSWAGEN_GOLF_MK7 and
          cp.transmissionType == structs.CarParams.TransmissionType.manual and
          cp.steerControlType == structs.CarParams.SteerControlType.torque and
          cp.lateralTuning.which() == 'torque' and cp.lateralTuning.torque.steeringAngleDeadzoneDeg == 0. and
          qualified(cp, marked_only=True))


class ChronosTorqueResponse:
  def __init__(self, dt):
    self.dt = dt
    # The feedback resonance is above the driver's slow weave band. This
    # filter acts on tracking error and has unity gain at steady state.
    self.cosine = math.cos(2. * math.pi * .8 * dt)
    self.radius = math.exp(-math.pi * .81 * dt)
    self.norm = (1. - 2. * self.radius * self.cosine + self.radius**2) / (2. - 2. * self.cosine)
    self.error_alpha = 1. - math.exp(-dt / .32)
    self.rate_alpha = 1. - math.exp(-dt / .12)
    self.taper_alpha = dt / (.12 + dt)
    self.reset()

  def reset(self):
    self.previous_target = None
    self.rate = self.weight = 0.

  def correction(self, speed, target, error, gain, friction, friction_jerk):
    if self.previous_target is None:
      self.previous_target = target
      self.error = self.x1 = self.x2 = self.y1 = self.y2 = error
      return 0.

    self.rate += self.rate_alpha * ((target - self.previous_target) / self.dt - self.rate)
    self.previous_target = target
    self.error += self.error_alpha * (error - self.error)
    filtered = (self.norm * (error - 2. * self.cosine * self.x1 + self.x2) +
                2. * self.radius * self.cosine * self.y1 - self.radius**2 * self.y2)
    self.x1, self.x2, self.y1, self.y2 = error, self.x1, filtered, self.y1
    speed_weight = clip_float64((speed - 12.) / 3., 0., 1.) * clip_float64((23. - speed) / 3., 0., 1.)
    demand = abs(target)
    curve_weight = clip_float64((demand - .27) / .28, 0., 1.) * clip_float64((1.8 - demand) / .45, 0., 1.)
    self.weight += self.taper_alpha * (speed_weight * curve_weight - self.weight)
    weight = min(speed_weight, self.weight)

    original = clip_float64((error + friction_jerk) / .2, -1., 1.)
    tapered = clip_float64((.83 * error + friction_jerk) / .2, -1., 1.)
    notched = clip_float64((filtered + friction_jerk) / .2, -1., 1.)
    lead = clip_float64(.17 * self.rate, -.11, .11)
    feedback = clip_float64(.5 * gain * (self.error - error), -.35, .35) * max(1. - .5 * abs(error), .05)
    feedback_notch = .65 * speed_weight * (gain * (filtered - error) + friction * (notched - original))
    return clip_float64(weight * (lead + feedback + friction * (tapered - original)) + feedback_notch, -.45, .45)
