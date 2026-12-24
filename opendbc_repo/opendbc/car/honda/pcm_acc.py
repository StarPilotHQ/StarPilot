"""Clarity with a pedal interceptor: keep the PCM in ACC while openpilot is engaged.

Out of ACC the hybrid's PCM creeps, and at walking speed that creep works against the brake. Stock ACC keeps
POWERTRAIN_DATA ACC_STATUS set the whole time, and with it set the PCM does not creep. openpilot used to cancel the
PCM's ACC as soon as it engaged.

openpilot still owns the brake (BRAKE_COMMAND) and the gas (interceptor). The PCM only sees ACC_HUD, sent as the stock
camera sends it while braking: PCM_SPEED 0, so no drive torque, and PCM_GAS at its value for the speed. When openpilot
disengages, the PCM's ACC is cancelled.
"""
import numpy as np

from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.honda.clarity_brake import hybrid_brake
from opendbc.car.honda.nidec_interceptor import qualified as interceptor_qualified

# stock ACC_HUD PCM_GAS while braking or coasting with PCM_SPEED 0, median by speed, made monotonic
PCM_GAS_BP = [v * CV.MPH_TO_MS for v in (0., 2., 4., 6.5, 10., 18., 22., 27., 35.)]
PCM_GAS_V = [38., 38., 48., 62., 66., 66., 74., 94., 98.]


def qualified(CP) -> bool:
  return hybrid_brake(CP) and bool(interceptor_qualified(CP))


def hud_gas(v_ego: float) -> int:
  return int(round(float(np.interp(v_ego, PCM_GAS_BP, PCM_GAS_V))))
