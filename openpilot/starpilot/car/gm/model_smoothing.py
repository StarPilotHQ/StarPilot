from opendbc.car.gm.values import CAR, is_bolt_pedal_profile


def seconds(cp):
  if cp.carFingerprint == CAR.CHEVROLET_BOLT_CC_2018_2021 and is_bolt_pedal_profile(cp):
    return .1
  return 0.
