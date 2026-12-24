"""Clarity with a pedal interceptor: keep the PCM in ACC while openpilot is engaged.

Out of ACC the hybrid's PCM creeps, and at walking speed that creep works against the brake. Stock ACC keeps
POWERTRAIN_DATA ACC_STATUS set the whole time, and with it set the PCM does not creep. openpilot used to cancel the
PCM's ACC as soon as it engaged.

openpilot still owns the brake (BRAKE_COMMAND) and the gas (interceptor). The PCM only sees ACC_HUD, sent as the stock
camera sends it while braking: PCM_SPEED 0, so no drive torque, and PCM_GAS at its value for the speed. When openpilot
disengages, the PCM's ACC is cancelled.
"""
import numpy as np

from opendbc.car import DT_CTRL
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.honda.clarity_brake import hybrid_brake
from opendbc.car.honda.nidec_interceptor import qualified as interceptor_qualified

# With the creep gone, all that held a stopped car was the low-speed creep term and what was left of the request.
# 0.33 is ~97 on COMPUTER_BRAKE_HYBRID after the wind term; stock ACC holds at ~102.
STANDSTILL_HOLD_BRAKE = 0.33
STOPPED_SPEED = 0.3  # m/s; a car creeping below this while stopping gets the hold too
STANDSTILL_HOLD_RAMP_S = 1.5  # fade the hold in, a step is felt as a lurch at the end of the stop

# stock ACC_HUD PCM_GAS while braking or coasting with PCM_SPEED 0, median by speed, made monotonic
PCM_GAS_BP = [v * CV.MPH_TO_MS for v in (0., 2., 4., 6.5, 10., 18., 22., 27., 35.)]
PCM_GAS_V = [38., 38., 48., 62., 66., 66., 74., 94., 98.]


def qualified(CP) -> bool:
  return hybrid_brake(CP) and bool(interceptor_qualified(CP))


class StandstillHold:
  """Minimum brake once the car has stopped while openpilot is stopping. It latches until openpilot leaves the stopping
  state, because carState.standstill flickers while the car is stopped."""
  def __init__(self):
    self.reset()

  def reset(self):
    self.latched = False
    self.floor = 0.0

  def update(self, brake: float, standstill: bool, stopping: bool, v_ego: float) -> float:
    self.latched = stopping and (self.latched or standstill or v_ego < STOPPED_SPEED)
    if not self.latched:
      self.reset()
      return brake
    self.floor = min(STANDSTILL_HOLD_BRAKE, self.floor + STANDSTILL_HOLD_BRAKE * DT_CTRL / STANDSTILL_HOLD_RAMP_S)
    return max(brake, self.floor)


def hud_gas(v_ego: float) -> int:
  return int(round(float(np.interp(v_ego, PCM_GAS_BP, PCM_GAS_V))))
