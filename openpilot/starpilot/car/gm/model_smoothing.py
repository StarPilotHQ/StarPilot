from opendbc.car.gm.values import CAR, PEDAL_BOLT_CAR

BOLT_CARS = PEDAL_BOLT_CAR | {CAR.CHEVROLET_BOLT_ACC_2022_2023, CAR.CHEVROLET_BOLT_EUV}


def seconds(cp):
  if cp.brand == 'gm' and cp.carFingerprint in BOLT_CARS and not (cp.passive or cp.dashcamOnly or cp.notCar):
    return .1
  return 0.
