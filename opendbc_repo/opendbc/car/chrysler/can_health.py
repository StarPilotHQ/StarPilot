"""WK2 alpha long: bus-0 CAN health watchdog (userspace side of the panda safety containment).

Our DAS_3 (0x1F4) is a second transmitter next to the radar's. When it drives bus 0 into error-passive or
bus-off, panda safety (chrysler.h, `can_bus0_degraded`) stops our DAS_3 at the first error interrupt. This
watchdog follows the same condition from `pandaStates.canState0`, so the host also stops sending, drops
longitudinal and raises the right alert. It is secondary: the panda block does not depend on it.

There is no kill switch and no un-latch of the longitudinal yield. Once tripped it stays tripped until the
process restarts, and a restart never re-engages alpha long by itself. Whether the bus is lost right now is
live, so lateral can come back after a recovered bus-off.
"""

from dataclasses import dataclass
from enum import IntEnum

# Must match CAN_HEALTH_TEC_TRIP in opendbc/safety/declarations.h (CAN error-warning level).
TEC_TRIP = 96

# Yielding is urgent when the driver is already being asked to brake: the planner wants hard braking, or a lead is close.
URGENT_DECEL = -1.5       # m/s^2, planner aTarget or measured aEgo at or below this
URGENT_HEADWAY_S = 1.5    # lead distance / own speed
URGENT_TTC_S = 5.0        # lead distance / closing speed


class CanHealth(IntEnum):
  OK = 0
  LONG_YIELD = 1  # bus errors, RX alive: longitudinal latched off, lateral may continue
  BUS_LOST = 2    # bus-off or RX frozen after an error storm: immediate disable


@dataclass(frozen=True)
class CanSample:
  tec: int = 0
  error_passive: bool = False
  bus_off: bool = False
  bus_off_cnt: int = 0
  core_reset_cnt: int = 0


def sample_from_panda_state(panda_state) -> CanSample:
  """Read `pandaStates[i].canState0`."""
  state = panda_state.canState0
  return CanSample(tec=int(state.transmitErrorCnt), error_passive=bool(state.errorPassive), bus_off=bool(state.busOff),
                   bus_off_cnt=int(state.busOffCnt), core_reset_cnt=int(state.canCoreResetCnt))


class Wk2CanHealthWatchdog:
  def __init__(self):
    self.long_latched = False
    self._bus_off_cnt = None
    self._core_reset_cnt = None

  def update(self, sample: CanSample, *, rx_alive: bool) -> CanHealth:
    """Feed one `canState0` sample. `rx_alive` is false when bus-0 RX is frozen or invalid."""
    # Counters are cumulative since panda boot: the first sample is only a baseline, a decrease is a panda reset.
    bus_off_delta = 0 if self._bus_off_cnt is None else max(0, sample.bus_off_cnt - self._bus_off_cnt)
    reset_delta = 0 if self._core_reset_cnt is None else max(0, sample.core_reset_cnt - self._core_reset_cnt)
    self._bus_off_cnt = sample.bus_off_cnt
    self._core_reset_cnt = sample.core_reset_cnt

    if sample.tec >= TEC_TRIP or sample.error_passive or sample.bus_off or bus_off_delta > 0 or reset_delta > 0:
      self.long_latched = True
    if not self.long_latched:
      return CanHealth.OK
    return CanHealth.BUS_LOST if (sample.bus_off or not rx_alive) else CanHealth.LONG_YIELD


def for_car_params(cp):
  """The watchdog for WK2 alpha long, None for every other car."""
  from opendbc.car.chrysler.wk2 import applies
  return Wk2CanHealthWatchdog() if cp.openpilotLongitudinalControl and applies(cp) else None


def yield_urgent(v_ego: float, a_ego: float, a_target: float, lead_dist: float | None, lead_vrel: float = 0.0) -> bool:
  """True when yielding longitudinal to stock needs the driver on the brake now, not just back in control.

  `lead_dist` is None without a lead; `lead_vrel` is lead speed minus own speed (negative while closing).
  """
  if a_target <= URGENT_DECEL or a_ego <= URGENT_DECEL:
    return True
  if lead_dist is None:
    return False
  if lead_dist < URGENT_HEADWAY_S * max(v_ego, 0.0):
    return True
  return lead_vrel < 0.0 and lead_dist < URGENT_TTC_S * -lead_vrel
