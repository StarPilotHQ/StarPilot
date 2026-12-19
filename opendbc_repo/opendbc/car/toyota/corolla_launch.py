from opendbc.car.toyota.values import CAR, ToyotaFlags

COROLLA_FLAT_HOLD_ACCEL = -0.8
COROLLA_FLAT_HOLD_PITCH = 0.025
COROLLA_FLAT_HOLD_SETTLE_FRAMES = 100
COROLLA_LAUNCH_STEP_ACCEL = 2.0


def enabled(cp):
  return bool(cp is not None and cp.brand == 'toyota' and cp.carFingerprint == CAR.TOYOTA_COROLLA_TSS2 and
              cp.openpilotLongitudinalControl and not cp.dashcamOnly and not cp.passive and not cp.notCar and
              not cp.flags & (ToyotaFlags.HYBRID | ToyotaFlags.GAS_INTERCEPTOR))
