import math
import numpy as np
from opendbc.car import ACCEL_MAX_TAKEOFF
from opendbc.can import CANPacker
from opendbc.bluepilot_lateral.hosts.starpilot.lateral import BluePilotLateral, FrameInputs  # BluePilot
from opendbc.car import ACCELERATION_DUE_TO_GRAVITY, Bus, DT_CTRL, apply_hysteresis, structs
from opendbc.car.ford import fordcan
from opendbc.car.ford.aol import qualified as qualified_aol
from opendbc.car.ford.stock_cruise import FordStockCruiseButton, qualified as stock_switch_qualified
from opendbc.car.ford.aol import profile_word
from opendbc.car.ford.values import (
  CarControllerParams, FordFlags, CAR, FORD_ANGLE_CARS, FORD_CD6_CARS, FORD_EV_CARS,
)

FORD_10SPEED_ICE_CARS = FORD_CD6_CARS | frozenset({
  CAR.FORD_F_150_MK14,
  CAR.FORD_EXPEDITION_MK4,
  CAR.FORD_RANGER_MK2,
})
from opendbc.car.interfaces import CarControllerBase, V_CRUISE_MAX

LongCtrlState = structs.CarControl.Actuators.LongControlState
VisualAlert = structs.CarControl.HUDControl.VisualAlert

def anti_overshoot(apply_curvature, apply_curvature_last, v_ego):
  diff = 0.1
  tau = 5  # 5s smooths over the overshoot
  dt = DT_CTRL * CarControllerParams.STEER_STEP
  alpha = 1 - np.exp(-dt / tau)

  lataccel = apply_curvature * (v_ego ** 2)
  last_lataccel = apply_curvature_last * (v_ego ** 2)
  last_lataccel = apply_hysteresis(lataccel, last_lataccel, diff)
  last_lataccel = alpha * lataccel + (1 - alpha) * last_lataccel

  output_curvature = last_lataccel / (max(v_ego, 1) ** 2)

  return float(np.interp(v_ego, [5, 10], [apply_curvature, output_curvature]))


# The brake bits light the stop lamps even when regen does the braking; stock ACC coasts on AccPrpl_A_Rq down to ~-0.12.
BRAKE_HYSTERESIS_MIN_SPEED = 5.  # m/s
BRAKE_ACTUATE_ON = -.14  # m/s^2, pitch compensated
BRAKE_ACTUATE_OFF = -.06
BRAKE_HOLD_ON = 0.
BRAKE_HOLD_OFF = .3

LIGHTNING_STOP_BUDGET_M = 5.8  # of Enhanced Stop's 6 m handoff
LIGHTNING_STOP_ENTRY_SPEED = .5  # m/s
LIGHTNING_STOP_RELEASE_JERK = 1.5  # m/s^3
LIGHTNING_STOP_APPLY_JERK = 3.  # m/s^3
# Entering below handover speed with an eased request, 3 m/s^3 back to the floor re-bit the friction brakes (drives 164, 166)
LIGHTNING_STOP_REAPPLY_JERK = 1.
# Below ~4 mph regen hands over to friction; easing the request there makes friction let go as creep torque comes in.
LIGHTNING_STOP_HANDOVER_SPEED = 1.8  # m/s
# friction blends in from ~2.3 m/s; easing below this re-bites
LIGHTNING_STOP_SETTLE_SPEED = 2.4  # m/s
# Minimum decel by speed. Friction takes over below ~4.5 mph (stock ACC too, finishing at 0.3-0.5)
LIGHTNING_STOP_FINISH = ((0., .45, .9, LIGHTNING_STOP_HANDOVER_SPEED), (.7, .9, 1., 1.))
LIGHTNING_STOP_TAPER_SPEED = .45  # m/s
# Stopping entered below ENTRY_SPEED: stock ACC holds ~0.3 against creep torque until standstill (drive 175)
LIGHTNING_STOP_CREEP_DECEL = .3
LIGHTNING_STOP_CREEP_RELEASE_JERK = .6  # m/s^3
LIGHTNING_STOP_CREEP_MAX_S = 4.
LIGHTNING_STOP_CREEP_MAX_M = 1.
# At 1 mph, decel of 1.73 or less never tripped the ABS soft-stop release; 2.4 always did
LIGHTNING_STOP_HANDOVER_MAX_DECEL = 1.3
LIGHTNING_STOP_MAX_DECEL = 2.
EV_PRPL_MIN = -2.  # panda min_gas


def _handover_distance() -> float:
  speeds, decels = LIGHTNING_STOP_FINISH
  grid = np.linspace(0., LIGHTNING_STOP_HANDOVER_SPEED, 201)
  return float(np.sum(grid / np.interp(grid, speeds, decels)) * (grid[1] - grid[0]))


LIGHTNING_STOP_HANDOVER_M = _handover_distance()


class LightningStopProfile:
  """Replaces longcontrol's ramp to stopAccel on a rolling stopping handoff."""

  def __init__(self):
    self.reset()

  def reset(self):
    self.distance: float | None = None
    self.last = 0.
    self.reapply = False
    self.creep: float | None = None
    self.creep_m = 0.

  def update(self, accel: float, v_ego: float, *, stopping: bool, standstill: bool, dt: float) -> float:
    if not stopping:
      self.reset()
      return accel
    if self.distance is None and self.creep is None:
      if standstill or v_ego < .05:
        return accel
      if v_ego <= LIGHTNING_STOP_ENTRY_SPEED:
        self.creep, self.creep_m, self.last = 0., 0., min(accel, 0.)
    if self.creep is not None:
      self.creep += dt
      self.creep_m += max(v_ego, 0.) * dt
      rolling = (not standstill and v_ego >= .05 and self.creep <= LIGHTNING_STOP_CREEP_MAX_S and
                 self.creep_m <= LIGHTNING_STOP_CREEP_MAX_M)
      target = -LIGHTNING_STOP_CREEP_DECEL if rolling else accel
      self.last = float(np.clip(target, self.last - LIGHTNING_STOP_APPLY_JERK * dt, self.last + LIGHTNING_STOP_CREEP_RELEASE_JERK * dt))
      return self.last
    if self.distance is None:
      self.distance, self.last = 0., min(accel, 0.)
      self.reapply = v_ego <= LIGHTNING_STOP_HANDOVER_SPEED
    self.distance += max(v_ego, 0.) * dt
    remaining = LIGHTNING_STOP_BUDGET_M - self.distance
    a_start = LIGHTNING_STOP_FINISH[1][-1]
    upper = self.last + LIGHTNING_STOP_RELEASE_JERK * dt
    if standstill or v_ego < .05:
      target = accel
    elif v_ego > LIGHTNING_STOP_HANDOVER_SPEED:
      decel = (v_ego ** 2 - LIGHTNING_STOP_HANDOVER_SPEED ** 2) / (2 * max(remaining - LIGHTNING_STOP_HANDOVER_M, .5))
      release_cap = math.sqrt(LIGHTNING_STOP_HANDOVER_MAX_DECEL ** 2 +
                              2 * LIGHTNING_STOP_RELEASE_JERK * max(v_ego - LIGHTNING_STOP_SETTLE_SPEED, 0.))
      target = -min(max(decel, a_start), release_cap, LIGHTNING_STOP_MAX_DECEL)
    else:
      scheduled = float(np.interp(v_ego, *LIGHTNING_STOP_FINISH))
      target = -min(max(scheduled, v_ego ** 2 / (2 * max(remaining, .3))), LIGHTNING_STOP_HANDOVER_MAX_DECEL)
    if LIGHTNING_STOP_TAPER_SPEED < v_ego <= LIGHTNING_STOP_SETTLE_SPEED:
      upper = min(upper, max(self.last, -LIGHTNING_STOP_HANDOVER_MAX_DECEL))
    apply_jerk = LIGHTNING_STOP_REAPPLY_JERK if self.reapply else LIGHTNING_STOP_APPLY_JERK
    self.last = float(np.clip(target, self.last - apply_jerk * dt, upper))
    self.reapply = self.reapply and self.last > target
    return self.last


# Lightning stock ACC: on near -0.44, off near -0.36
EV_DECEL_ON, EV_DECEL_OFF = -.45, -.35


class EvDecelRequest:
  def __init__(self):
    self.active = False

  def update(
    self,
    accel_pitch_compensated: float,
    *,
    coast_allowed: bool,
    brake_request: bool,
    long_active: bool,
    accel: float | None = None,
  ) -> bool:
    # Include raw accel when provided so an uphill stop commanding strong braking (accel < EV_DECEL_ON)
    # still asserts AccBrkDecel_B_Rq instead of leaving decel=0 while driving deep negative AccPrpl_A_Rq.
    effective = min(accel_pitch_compensated, accel) if accel is not None else accel_pitch_compensated
    if not long_active:
      self.active = False
    elif not coast_allowed:
      self.active = brake_request
    elif effective > EV_DECEL_OFF:
      self.active = False
    elif effective < EV_DECEL_ON:
      self.active = True
    return self.active


# Lightning stock ACC sets it at 0.31-0.38 m/s
STOP_BIT_SPEED = .4


class StopBit:
  def __init__(self):
    self.active = False

  def update(self, stopping: bool, v_ego: float, standstill: bool) -> bool:
    self.active = stopping and (self.active or standstill or v_ego < STOP_BIT_SPEED)
    return self.active


def apply_creep_compensation(accel: float, v_ego: float, car_fingerprint: str, *, standstill: bool, stopping: bool) -> float:
  if car_fingerprint in (CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_LIGHTNING_MK1) and not (standstill and stopping):
    return accel
  if car_fingerprint in FORD_10SPEED_ICE_CARS:
    # Drive 3-5 telemetry: Ford 10R60/10R80 rolling creep is ~0.20 m/s^2 below 4.5 mph (not 0.60 below 6.7 mph).
    # Smoothly ramp rolling compensation (0.20 @ 0.50 m/s) up to full standstill uphill hold (0.60 @ <= 0.20 m/s)
    # during stopping instead of stepping discontinuously by -0.40 m/s^2 at 0.30 m/s (0.67 mph).
    if stopping:
      creep_accel = 0.60 if standstill else float(np.interp(v_ego, [0.20, 0.50, 2.0], [0.60, 0.20, 0.0]))
      fade_hi = 0.20 if (standstill or v_ego <= 0.20) else 0.10
      creep_accel = float(np.interp(accel, [0.0, fade_hi], [creep_accel, 0.0]))
      return float(accel - creep_accel)
    # While braking below 0.50 m/s (1.1 mph) behind a stopped queue before `stopping` latches,
    # ramp smoothly from 0.20 up to 0.45 m/s^2 for gentle rolling stops, tapering the extra +0.25
    # away when active braking (accel <= -0.80) already overpowers idle creep (avoids 0.1 mph head-nod).
    brake_fade = float(np.interp(accel, [-0.80, -0.30], [0.0, 1.0]))
    creep_accel = float(np.interp(v_ego, [0.0, 0.50, 2.0], [0.20 + 0.25 * brake_fade, 0.20, 0.0]))
    creep_accel = float(np.interp(accel, [0.0, 0.10], [creep_accel, 0.0]))
    return float(accel - creep_accel)
  creep_accel = np.interp(v_ego, [1., 3.], [0.6, 0.])
  creep_accel = np.interp(accel, [0., 0.2], [creep_accel, 0.])
  accel -= creep_accel
  return float(accel)


def apply_ford_standstill_breakaway_gas(
  gas: float,
  accel: float,
  raw_accel: float,
  car_fingerprint: str,
  *,
  long_active: bool,
  stopping: bool,
  standstill: bool,
  brake_pressed: bool,
  gas_pressed: bool,
  fcw_active: bool,
  lead_one=None,
  lead_two=None,
  radar_valid: bool = True,
  accel_max: float = CarControllerParams.ACCEL_MAX,
) -> tuple[float, float]:
  """Break Ford 10-speed ICE ABS standstill Auto-Hold promptly once launch is decisively commanded.

  On Ford CD6 / 10-speed ICE platforms, ABS holds VehStop_D_Stat == 1 at 0.0 mph for ~1.0-1.2 s
  while AccPrpl_A_Rq ramps slowly across +0.4..+1.8 m/s^2. Applying a bounded standstill-only
  breakaway floor releases the hydraulic hold promptly and immediately hands back to native
  actuators.accel the tick VehStop_D_Stat clears. Fails closed if radarState is stale/unavailable
  or a close/stopped lead is detected.
  """
  is_ford_ev = car_fingerprint in FORD_EV_CARS
  if ((car_fingerprint not in FORD_10SPEED_ICE_CARS and not is_ford_ev) or not long_active or stopping or not standstill or
      brake_pressed or gas_pressed or fcw_active or not radar_valid or
      not math.isfinite(raw_accel) or raw_accel < 0.30):
    return float(gas), float(accel)
  if lead_one is not None:
    d_rel = float(lead_one[0])
    v_lead = float(lead_one[2]) if len(lead_one) >= 3 else 0.0
    if not math.isfinite(d_rel) or not math.isfinite(v_lead) or d_rel < 3.5 or (v_lead < 0.45 and d_rel < 8.0):
      return float(gas), float(accel)
  if lead_two is not None:
    d_rel2 = float(lead_two[0])
    v_lead2 = float(lead_two[2]) if len(lead_two) >= 3 else 0.0
    if not math.isfinite(d_rel2) or not math.isfinite(v_lead2) or d_rel2 < 3.5 or (v_lead2 < 0.45 and d_rel2 < 8.0):
      return float(gas), float(accel)
  # Gentle standstill-only nudge releases ABS/BECM Auto-Hold without pre-loading 10-speed ICE torque
  # converter or lunging Ford EVs when VehStop_D_Stat / AccStopMde_D_Rq clears (Route 4b Seg 3).
  if is_ford_ev:
    breakaway = min(float(accel_max), float(np.interp(raw_accel, [0.30, 1.20], [0.45, 0.72])))
  else:
    breakaway = min(float(accel_max), float(np.interp(raw_accel, [0.30, 1.20], [0.55, 0.85])))
    if lead_one is not None and float(lead_one[0]) < 8.0 and (len(lead_one) < 3 or float(lead_one[2]) < 2.0):
      breakaway = min(breakaway, 0.55)
  # Lift gas to breakaway while keeping accel just above zero (+0.05) to release ABS hold cleanly
  # without poisoning self.accel if immediate braking follows on the next frame.
  return float(max(gas, breakaway)), float(max(accel, 0.05))


def apply_ford_ice_launch_slew(
  gas: float,
  gas_last: float,
  v_ego: float,
  car_fingerprint: str,
  *,
  long_active: bool,
  stopping: bool,
  standstill: bool,
  gas_pressed: bool,
  brake_pressed: bool,
  dt: float = CarControllerParams.ACC_CONTROL_STEP * DT_CTRL,
) -> tuple[float, float]:
  """Smoothly slew-limit positive propulsion onset from standstill on Ford 10-speed ICE platforms.

  Prevents 1st-gear torque-multiplication jolts when ABS Auto-Hold releases or a red light turns
  green, while passing coasting/braking (gas <= 0) and speeds >= 6.0 m/s (~13.4 mph) untouched.
  """
  if (car_fingerprint not in FORD_10SPEED_ICE_CARS or not long_active or stopping or
      gas_pressed or brake_pressed or not math.isfinite(gas) or not math.isfinite(v_ego)):
    return float(gas), 0.0
  if standstill:
    # Cap standstill propulsion request at 0.95 m/s^2 and seed at 0.60 m/s^2 so a launch request
    # releases ABS Auto-Hold smoothly without a +1.9 m/s^2 torque-converter lurch (Route 4b Seg 3).
    capped = min(float(gas), 0.95) if gas > 0.0 else float(gas)
    seed = min(max(capped, 0.0), 0.60)
    return capped, seed
  if gas <= 0.0:
    return float(gas), 0.0
  if v_ego >= 6.0:
    return float(gas), float(gas)
  max_jerk = float(np.interp(v_ego, [0.0, 3.5, 6.0], [1.8, 2.4, 3.2]))
  base = max(0.0, float(gas_last)) if math.isfinite(gas_last) else 0.0
  slewed = min(float(gas), base + max_jerk * max(dt, 1e-3))
  return slewed, slewed


def apply_ford_ev_standstill_launch_slew(
  gas: float,
  gas_last: float,
  v_ego: float,
  car_fingerprint: str,
  *,
  long_active: bool,
  stopping: bool,
  standstill: bool,
  gas_pressed: bool,
  brake_pressed: bool,
  dt: float = CarControllerParams.ACC_CONTROL_STEP * DT_CTRL,
) -> tuple[float, float]:
  """Cap & smoothly slew positive propulsion onset from standstill on Ford EVs (Lightning, Mach-E; Issue #27).

  Prevents instant-torque dual-motor EV lunges from sudden +2.0..+3.5 m/s^2 takeoff spikes right at
  standstill while keeping crisp acceleration above 3.5 m/s (~8 mph) and zero lag on braking/coasting.
  """
  if (car_fingerprint not in FORD_EV_CARS or not long_active or stopping or
      gas_pressed or brake_pressed or not math.isfinite(gas) or not math.isfinite(v_ego)):
    return float(gas), 0.0
  if standstill:
    capped = min(float(gas), 1.00) if gas > 0.0 else float(gas)
    seed = min(max(capped, 0.0), 0.72)
    return capped, seed
  if gas <= 0.0:
    return float(gas), 0.0
  if v_ego >= 3.5:
    return float(gas), float(gas)
  max_jerk = float(np.interp(v_ego, [0.0, 2.0, 3.5], [3.2, 4.0, 5.0]))
  base = max(0.0, float(gas_last)) if math.isfinite(gas_last) else 0.0
  slewed = min(float(gas), base + max_jerk * max(dt, 1e-3))
  return slewed, slewed


def apply_ford_ice_rpm_shift_guard(gas: float, engine_rpm: float, v_ego: float, car_fingerprint: str) -> float:
  """Prevent Ford 10-speed ICE automatic transmissions from hanging in a low gear near redline under OP long.

  Below ~49 mph (22 m/s), normal shifts complete well below 3,200 RPM. If engine RPM climbs past
  3,500 RPM under positive ACC propulsion demand, smoothly taper AccPrpl_A_Rq toward 0.25 m/s^2 by
  4,200 RPM so the PCM/TCM always receives a clean torque-lift upshift opportunity.
  Ignores > 8,500 RPM DBC fault sentinels (0x1FFF = 16,382 RPM) and non-10-speed/hybrid/EV platforms.
  """
  if (car_fingerprint not in FORD_10SPEED_ICE_CARS or gas <= 0.25 or v_ego >= 22.0 or
      not math.isfinite(engine_rpm) or engine_rpm > 8500.0):
    return float(gas)
  if engine_rpm <= 3500.0:
    return float(gas)
  rpm_cap = float(np.interp(engine_rpm, [3500.0, 4200.0], [CarControllerParams.ACCEL_MAX, 0.25]))
  return float(min(gas, rpm_cap))


class FordIceRpmShiftGuard:
  """Stateful zero-torque lift-off upshift guard for Ford 10R60/10R80 ICE transmissions under OP long.

  Route 2d telemetry (Seg 40/46 1st-gear 4,208 RPM hangs + Seg 15 2nd-gear 3,440 RPM hang) proved:
  1. Sending full +2.00 m/s^2 AccPrpl_A_Rq in 1st gear (> 2,550 RPM) trips the 10R60's WOT/sport
     1->2 hold threshold (~4,200 RPM), while <= +1.85 m/s^2 shifts cleanly at ~2,630 RPM.
  2. A 0.45 s lift is too short for 3.0L EcoBoost boost/PCM torque decay (~0.40-0.45 s to reach
     aEgo <= 0) plus TCM clutch swap (~0.25-0.40 s). Holding INACTIVE_GAS up to 0.95 s (while still
     exiting IMMEDIATELY the instant RPM drops >= 400 RPM) gives the TCM a complete upshift window.
  3. Moderate-load 2nd/3rd-gear hangs (Seg 15 @ 28 mph / 3,440 RPM under +0.74 m/s^2) need a lower
     trigger (~2,950-3,150 RPM) than brisk full-throttle 1st-gear launches (3,300 RPM).
  4. Never throttle AccPrpl_A_Rq into the +0.25..+1.10 m/s^2 hang trap below 4,300 RPM between lifts.
  """

  HANG_CONFIRM_HI_S = 0.32
  HANG_CONFIRM_MOD_S = 0.55
  LIFT_MAX_S = 1.25
  RAMP_BACK_S = 0.50
  POST_LIFT_CAP_S = 1.50
  POST_LIFT_GAS_CAP = 1.15
  COOLDOWN_S = 0.85
  RPM_SHIFT_DROP = 400.0
  MAX_SPEED_MPS = 28.0
  FIRST_GEAR_WOT_CAP = 1.75
  FIRST_GEAR_WOT_MAX_V = 14.5
  FIRST_GEAR_WOT_RPM = 2450.0

  def __init__(self) -> None:
    self.reset()

  def reset(self) -> None:
    self._hang_s = 0.0
    self._lift_s = 0.0
    self._lift_peak_rpm = 0.0
    self._lift_rpm_target = 0.0
    self._ramp_s = 0.0
    self._post_lift_cap_s = 0.0
    self._cooldown_s = 0.0

  @property
  def lifting(self) -> bool:
    return self._lift_s > 0.0

  def update(
    self,
    gas: float,
    engine_rpm: float,
    v_ego: float,
    car_fingerprint: str,
    *,
    long_active: bool,
    stopping: bool,
    gas_pressed: bool,
    brake_pressed: bool,
    dt: float = CarControllerParams.ACC_CONTROL_STEP * DT_CTRL,
  ) -> float:
    if (car_fingerprint not in FORD_10SPEED_ICE_CARS or not long_active or stopping or
        gas_pressed or brake_pressed or not math.isfinite(gas) or not math.isfinite(v_ego)):
      self.reset()
      return float(gas)

    if not math.isfinite(engine_rpm) or engine_rpm <= 300.0 or engine_rpm > 8500.0:
      self._hang_s = 0.0
      self._lift_s = 0.0
      return float(gas)

    if self._cooldown_s > 0.0:
      self._cooldown_s = max(0.0, self._cooldown_s - dt)
    if self._post_lift_cap_s > 0.0:
      self._post_lift_cap_s = max(0.0, self._post_lift_cap_s - dt)

    # Active zero-torque lift-off pulse: drop AccPrpl_A_Rq to INACTIVE_GAS (zero braking) until
    # the TCM completes the upshift (RPM drops >= 400 below peak/trigger) or LIFT_MAX_S elapses.
    if self._lift_s > 0.0:
      if gas <= 0.0:
        self._lift_s = 0.0
        self._hang_s = 0.0
        return float(gas)
      self._lift_s = max(0.0, self._lift_s - dt)
      if engine_rpm > self._lift_peak_rpm:
        self._lift_peak_rpm = float(engine_rpm)
        self._lift_rpm_target = max(self._lift_rpm_target, self._lift_peak_rpm - self.RPM_SHIFT_DROP)
      if engine_rpm <= self._lift_rpm_target or self._lift_s <= 0.0:
        self._lift_s = 0.0
        self._hang_s = 0.0
        self._ramp_s = self.RAMP_BACK_S
        self._post_lift_cap_s = self.POST_LIFT_CAP_S
        self._cooldown_s = self.COOLDOWN_S
      else:
        return float(CarControllerParams.INACTIVE_GAS)

    # Post-shift torque cap prevents slamming +1.5..+1.85 m/s^2 right back into the same hung gear
    # after a lift-off (Route 4b Seg 1 double-lift bucking fix).
    if self._post_lift_cap_s > 0.0 and gas > self.POST_LIFT_GAS_CAP:
      gas = self.POST_LIFT_GAS_CAP

    # Smooth post-shift torque re-application so there is no driveline clunk after upshift.
    if self._ramp_s > 0.0:
      self._ramp_s = max(0.0, self._ramp_s - dt)
      if gas > 0.0:
        frac = 1.0 - (self._ramp_s / self.RAMP_BACK_S)
        gas = float(gas) * max(0.0, min(1.0, frac))

    if gas <= 0.0 or v_ego >= self.MAX_SPEED_MPS:
      self._hang_s = 0.0
      return float(gas)

    # Preventative 1st-gear WOT cap (speed-based, active even below 2,450 RPM):
    # Route 4b Seg 1 showed +1.95..+2.00 m/s^2 at 6-12 mph (1,500-2,300 RPM) trips 10R60's WOT
    # shift-hold map and locks 1st gear all the way to 19 mph / 3,620 RPM. Keeping 1st gear <= 1.55-1.65
    # delivers a crisp launch with clean ~2,500 RPM 1->2 upshift and zero gear hang.
    if v_ego < 8.0:
      low_gear_cap = float(np.interp(max(0.0, v_ego), [3.0, 6.0, 8.0], [1.55, 1.60, 1.70]))
      if gas > low_gear_cap:
        gas = low_gear_cap
    elif v_ego < self.FIRST_GEAR_WOT_MAX_V and engine_rpm >= self.FIRST_GEAR_WOT_RPM and gas > self.FIRST_GEAR_WOT_CAP:
      gas = self.FIRST_GEAR_WOT_CAP

    # Dual-regime RPM trigger: brisk full-load launches use 3,150+ RPM; moderate-load 2nd/3rd-gear
    # acceleration (gas <= 1.25 m/s^2) triggers earlier at 2,850-3,050 RPM (Route 4b / Seg 15 fix).
    hi_load_frac = float(np.clip((gas - 1.20) / (1.45 - 1.20), 0.0, 1.0))
    rpm_hi = float(np.interp(v_ego, [14.0, 20.0, self.MAX_SPEED_MPS], [3150.0, 3300.0, 3800.0]))
    rpm_mod = float(np.interp(v_ego, [14.0, 20.0, 23.0, self.MAX_SPEED_MPS], [2850.0, 3050.0, 3350.0, 3800.0]))
    rpm_trigger = rpm_mod + hi_load_frac * (rpm_hi - rpm_mod)
    confirm_s = self.HANG_CONFIRM_MOD_S + hi_load_frac * (self.HANG_CONFIRM_HI_S - self.HANG_CONFIRM_MOD_S)

    if engine_rpm >= rpm_trigger and self._cooldown_s <= 0.0:
      self._hang_s += dt
      if self._hang_s >= confirm_s:
        self._lift_s = self.LIFT_MAX_S
        self._lift_peak_rpm = float(engine_rpm)
        self._lift_rpm_target = min(rpm_trigger, float(engine_rpm)) - self.RPM_SHIFT_DROP
        self._hang_s = 0.0
        return float(CarControllerParams.INACTIVE_GAS)
    else:
      self._hang_s = max(0.0, self._hang_s - 2.0 * dt)

    # Emergency redline protection only (> 4,300 RPM); do NOT throttle into the +0.5..+1.1 m/s^2
    # death-trap between lifts at 3,500-4,200 RPM (Route 2d Seg 40/46).
    if engine_rpm > 4300.0:
      return apply_ford_ice_rpm_shift_guard(gas, engine_rpm, v_ego, car_fingerprint)
    return float(gas)


class FordEpsTurnCoastGuard:
  """Zero-braking propulsion coast guard when Ford's EPS reports approaching/reached turning limit.

  Route 2d telemetry (Seg 7, 9, 10, 39, 44) showed the car applying +0.20..+1.65 m/s^2 AccPrpl_A_Rq
  right through corners while 0x417 LatCtlLim_D_Stat reported 1 (ApproachingLimit) or 2 (LimitReached).
  Dropping propulsion to INACTIVE_GAS (pure coast, zero braking) on genuine hands-free EPS limits
  lets speed bleed slightly so lateral demand (kappa * v^2) falls back inside EPS authority.
  """

  APPROACH_CONFIRM_S = 0.12
  RAMP_OUT_S = 0.22
  HOLD_RELEASE_S = 0.40
  RAMP_BACK_S = 0.25
  MIN_SPEED_MPS = 7.0
  MIN_CURVATURE = 0.0020

  def __init__(self) -> None:
    self.reset()

  def reset(self) -> None:
    self._approach_s = 0.0
    self._hold_s = 0.0
    self._ramp_out_s = 0.0
    self._ramp_s = 0.0

  @property
  def coasting(self) -> bool:
    return self._hold_s > 0.0

  def update(
    self,
    gas: float,
    v_ego: float,
    desired_curvature: float,
    lat_ctl_lim_stat: int,
    car_fingerprint: str,
    *,
    lat_active: bool,
    long_active: bool,
    stopping: bool,
    gas_pressed: bool,
    brake_pressed: bool,
    steering_pressed: bool,
    dt: float = CarControllerParams.ACC_CONTROL_STEP * DT_CTRL,
  ) -> float:
    if (car_fingerprint not in FORD_ANGLE_CARS or not lat_active or not long_active or stopping or
        gas_pressed or brake_pressed or steering_pressed or not math.isfinite(gas) or
        not math.isfinite(v_ego) or not math.isfinite(desired_curvature)):
      self.reset()
      return float(gas)

    # Ignore 0 (None) and 3 (LimitWithDriverActive); only act on genuine EPS torque/angle limits
    # during real turns (>= 2.0 /km, >= 15.7 mph).
    in_turn = v_ego >= self.MIN_SPEED_MPS and abs(desired_curvature) >= self.MIN_CURVATURE
    was_coasting = self._hold_s > 0.0
    if in_turn and lat_ctl_lim_stat == 2:
      self._approach_s = self.APPROACH_CONFIRM_S
      self._hold_s = self.HOLD_RELEASE_S
      self._ramp_out_s = 0.0
      self._ramp_s = 0.0
    elif in_turn and lat_ctl_lim_stat == 1:
      self._approach_s += dt
      if self._approach_s >= self.APPROACH_CONFIRM_S:
        if not was_coasting:
          # Smooth throttle feather-out on instant-torque EVs (Mach-E / Lightning) & all Fords
          # when EPS reports ApproachingLimit (lim=1) so torque cut never clunks mid-sweeper.
          self._ramp_out_s = self.RAMP_OUT_S if car_fingerprint in FORD_EV_CARS else 0.0
        self._hold_s = self.HOLD_RELEASE_S
        self._ramp_s = 0.0
    else:
      self._approach_s = max(0.0, self._approach_s - 2.0 * dt)
      if self._hold_s > 0.0:
        # On instant-torque EVs still inside a sharp curve, hold coast hysteresis 2x longer so
        # lim=1<->0 boundary chatter never pulses propulsion on/off mid-sweeper (still releases
        # immediately at full speed once the curve straightens out or driver touches gas).
        decay_dt = (0.5 * dt) if (in_turn and car_fingerprint in FORD_EV_CARS) else dt
        self._hold_s = max(0.0, self._hold_s - decay_dt)
        if self._hold_s <= 0.0 and was_coasting:
          self._ramp_out_s = 0.0
          self._ramp_s = self.RAMP_BACK_S

    if self._hold_s > 0.0 and gas > 0.0:
      if self._ramp_out_s > 0.0:
        self._ramp_out_s = max(0.0, self._ramp_out_s - dt)
        frac = max(0.0, min(1.0, self._ramp_out_s / self.RAMP_OUT_S))
        if frac > 0.05:
          return float(gas) * frac
      return float(CarControllerParams.INACTIVE_GAS)
    if self._ramp_s > 0.0:
      self._ramp_s = max(0.0, self._ramp_s - dt)
      if gas > 0.0:
        frac = 1.0 - (self._ramp_s / self.RAMP_BACK_S)
        return float(gas) * max(0.0, min(1.0, frac))
    return float(gas)


class FordManualTurnCoastGuard:
  """Zero-brake, foot-off-gas coast guard during hard manual intersection/driveway turns.

  When the driver takes over a sharp turn (>= 35 deg below 40 mph with active steering/blinker or
  >= 55 deg, e.g., 90-deg turns past Ford EPS's 0.02 /m ceiling), drop propulsion smoothly to
  INACTIVE_GAS (literal foot off the gas) and suppress hydraulic brake pre-charge/drag on neutral
  coast commands (actuators.accel > -0.25), while preserving 100% hydraulic braking on real lead,
  stop, or FCW commands and smoothly ramping propulsion back in over 0.35 s as the wheel unwinds.
  """

  ENGAGE_ANGLE_DEG = 35.0
  RELEASE_ANGLE_DEG = 25.0
  AUTO_ANGLE_DEG = 55.0
  MAX_SPEED_MPS = 18.0
  RELEASE_SPEED_MPS = 19.0
  RAMP_OUT_S = 0.14
  RAMP_BACK_S = 0.35

  def __init__(self) -> None:
    self.reset()

  def reset(self) -> None:
    self._active = False
    self._ramp_out_s = 0.0
    self._ramp_back_s = 0.0

  @property
  def coasting(self) -> bool:
    return self._active

  def update(
    self,
    gas: float,
    v_ego: float,
    steering_angle_deg: float,
    car_fingerprint: str,
    *,
    long_active: bool,
    stopping: bool,
    fcw: bool,
    gas_pressed: bool,
    brake_pressed: bool,
    steering_pressed: bool,
    blinker: bool,
    dt: float = CarControllerParams.ACC_CONTROL_STEP * DT_CTRL,
  ) -> tuple[float, bool]:
    if (car_fingerprint not in FORD_ANGLE_CARS or not long_active or stopping or fcw or
        gas_pressed or brake_pressed or not math.isfinite(gas) or not math.isfinite(v_ego) or
        not math.isfinite(steering_angle_deg)):
      self.reset()
      return float(gas), False

    abs_ang = abs(float(steering_angle_deg))
    was_active = self._active
    if not self._active:
      if (0.0 <= v_ego < self.MAX_SPEED_MPS and abs_ang >= self.ENGAGE_ANGLE_DEG and
          (steering_pressed or blinker or abs_ang >= self.AUTO_ANGLE_DEG)):
        self._active = True
        self._ramp_out_s = self.RAMP_OUT_S if gas > 0.0 else 0.0
        self._ramp_back_s = 0.0
    else:
      if abs_ang < self.RELEASE_ANGLE_DEG or v_ego >= self.RELEASE_SPEED_MPS:
        self._active = False
        self._ramp_out_s = 0.0
        self._ramp_back_s = self.RAMP_BACK_S

    if self._active:
      if gas > 0.0 and self._ramp_out_s > 0.0:
        self._ramp_out_s = max(0.0, self._ramp_out_s - dt)
        frac = max(0.0, min(1.0, self._ramp_out_s / self.RAMP_OUT_S))
        if frac > 0.05:
          return float(gas) * frac, True
      return float(CarControllerParams.INACTIVE_GAS), True

    if was_active:
      self._ramp_back_s = self.RAMP_BACK_S
    if self._ramp_back_s > 0.0:
      self._ramp_back_s = max(0.0, self._ramp_back_s - dt)
      if gas > 0.0:
        frac = 1.0 - (self._ramp_back_s / self.RAMP_BACK_S)
        return float(gas) * max(0.0, min(1.0, frac)), False
    return float(gas), False


def apply_brake_rate_limit(accel: float, gas: float, accel_last: float, v_ego: float, car_fingerprint: str,
                          *, stopping: bool, standstill: bool, fcw: bool) -> tuple[float, float]:
  # Instant bypass for real-speed FCW (>= 4.5 mph) or urgent braking (<= -1.8 m/s^2),
  # while keeping smooth -3.5 m/s^3 feathering during walking-pace (< 4.5 mph) queue pull-ups.
  if fcw and (v_ego >= 2.0 or accel <= -1.8):
    return float(accel), float(gas)
  dt = CarControllerParams.ACC_CONTROL_STEP * DT_CTRL
  mild_braking = (
    -1.0 < gas < 0.0 and v_ego >= 5.0 and not (stopping or standstill)
  )
  # On Ford EVs (Lightning, Mach-E; Issues #32 & #35), ease everyday non-FCW brake entry smoothly
  # through pure motor regen (0.0 -> -0.50 m/s^2 at -1.8 m/s^3) and blend progressively into hydraulic
  # eBooster friction braking (-0.50 -> -1.85 m/s^2 at 2.2..3.0 m/s^3 instead of jumping straight to
  # 5.8 m/s^3 at -0.50); urgent/emergency stops (<= -1.85 m/s^2 or FCW) retain full 6..14 m/s^3 speed.
  is_ev = car_fingerprint in FORD_EV_CARS
  ev_regen_entry = (
    is_ev and
    -1.85 < accel < 0.0 and
    accel_last > CarControllerParams.MIN_GAS and
    v_ego >= 3.5 and
    not (stopping or standstill)
  )
  if ev_regen_entry:
    accel = max(accel, min(accel_last, 0.0) - 1.8 * dt)
    gas = accel
  elif mild_braking:
    accel = max(accel, min(accel_last, 0.0) - 2.0 * dt)
    gas = accel
  elif accel < 0.0:
    if is_ev and not (stopping or standstill):
      jerk_limit = float(np.interp(-accel, [0.5, 1.5, 1.85, 2.5], [2.0, 2.6, 3.2, 14.0]))
    else:
      # Keep everyday moderate braking (up to -1.2 m/s^2) smooth at -3.5 m/s^3 while progressively
      # opening urgent braking (-1.8..-2.5 m/s^2 -> 6.0..14.0 m/s^3) so sudden stopped-lead
      # and highway cut-in stops do not lose 3.5-4.0 m of stopping clearance waiting 1.0 s to ramp.
      jerk_limit = float(np.interp(-accel, [1.2, 1.8, 2.5], [3.5, 6.0, 14.0]))
    accel = max(accel, min(accel_last, 0.0) - jerk_limit * dt)
    if car_fingerprint in FORD_EV_CARS and stopping and not standstill and accel_last < 0.0 and accel > accel_last:
      # Bidirectional stopping-state release jerk limit (1.5 m/s^3) prevents Ford EV eBooster
      # brake-pressure pumping on upward target wobble during stop-sign / red-light final roll (Issue #24a).
      accel = min(accel, accel_last + 1.5 * dt)
  else:
    accel = max(accel, accel_last - 3.5 * dt)
  return float(accel), float(gas)


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.packer = CANPacker(dbc_names[Bus.pt])
    self.CAN = fordcan.CanBus(CP)

    self.bp = BluePilotLateral(CP, self.packer, self.CAN)  # BluePilot
    # StarPilot's openpilot side attaches the per-frame BluePilot inputs and settings (controller_extensions.py)
    self.bluepilot_inputs = None
    self.stock_cruise_button = FordStockCruiseButton()
    self.lat_ui_owned = False
    self.hands_free_cluster_input = None
    self.cluster_extended_announced = False
    self.apply_curvature_last = 0
    self.anti_overshoot_curvature_last = 0
    self.accel = 0.0
    self.gas = 0.0
    self.launch_gas_last = 0.0
    self.rpm_shift_guard = FordIceRpmShiftGuard()
    self.eps_turn_coast_guard = FordEpsTurnCoastGuard()
    self.manual_turn_coast_guard = FordManualTurnCoastGuard()
    self.bp_speed_allow = False
    self.bp_accel_last = 0.0
    self.brake_request = False
    self.precharge_request = False
    self.brake_release_inputs = None
    self.main_on_last = False
    self.lkas_enabled_last = False
    self.steer_alert_last = False
    self.lead_distance_bars_last = None
    self.distance_bar_frame = 0
    self.apply_lka_angle_last = 0.
    self.apply_lka_curvature_last = 0.
    self.stop_profile = LightningStopProfile() if CP.carFingerprint == CAR.FORD_F_150_LIGHTNING_MK1 else None
    # Restrict split EvDecelRequest (AccBrkPrchg_B_Rq=1 / AccBrkDecel_B_Rq=0 + deep negative AccPrpl_A_Rq)
    # strictly to F-150 Lightning where it was validated; 2021 Mustang Mach-E ABS/IPMA triggers yellow
    # Pre-Collision Assist Not Available when coming to a stop under split bits (Issue #41).
    self.decel_request = EvDecelRequest() if CP.carFingerprint == CAR.FORD_F_150_LIGHTNING_MK1 else None
    self.stop_bit = StopBit()

  def update(self, CC, CS, now_nanos):
    can_sends = []
    frame_inputs = self.bluepilot_inputs.update() if self.bluepilot_inputs is not None else FrameInputs()
    bp_active = self.bp.update(frame_inputs, self.frame)  # BluePilot
    if self.hands_free_cluster_input is not None:
      self.hands_free_cluster_input.update()
    if not CC.latActive:
      self.lat_ui_owned = False

    actuators = CC.actuators
    hud_control = CC.hudControl

    main_on = CS.out.cruiseState.available
    steer_alert = hud_control.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw)
    fcw_alert = hud_control.visualAlert == VisualAlert.fcw

    ### acc buttons ###
    stock_cancel = False
    stock_resume = False
    if stock_switch_qualified(self.CP):
      stock_cancel, stock_resume = self.stock_cruise_button.update(
        bool(CS.buttons_stock_values["CcAslButtnCnclResPress"]),
        CS.out.cruiseState.available, CS.out.cruiseState.enabled)

    if CC.cruiseControl.cancel:
      can_sends.append(fordcan.create_button_msg(self.packer, self.CAN.camera, CS.buttons_stock_values, cancel=True))
      can_sends.append(fordcan.create_button_msg(self.packer, self.CAN.main, CS.buttons_stock_values, cancel=True))
    elif (stock_cancel or stock_resume) and (self.frame % CarControllerParams.BUTTONS_STEP) == 0:
      can_sends.append(fordcan.create_button_msg(
        self.packer, self.CAN.camera, CS.buttons_stock_values, cancel=stock_cancel, resume=stock_resume))
      can_sends.append(fordcan.create_button_msg(
        self.packer, self.CAN.main, CS.buttons_stock_values, cancel=stock_cancel, resume=stock_resume))
    elif (CC.cruiseControl.resume and (not self.CP.openpilotLongitudinalControl or CC.longActive) and
          (self.frame % CarControllerParams.BUTTONS_STEP) == 0):
      can_sends.append(fordcan.create_button_msg(self.packer, self.CAN.camera, CS.buttons_stock_values, resume=True))
      can_sends.append(fordcan.create_button_msg(self.packer, self.CAN.main, CS.buttons_stock_values, resume=True))
    # if stock lane centering isn't off, send a button press to toggle it off
    # the stock system checks for steering pressed, and eventually disengages cruise control
    elif CS.acc_tja_status_stock_values["Tja_D_Stat"] != 0 and (self.frame % CarControllerParams.ACC_UI_STEP) == 0:
      can_sends.append(fordcan.create_button_msg(self.packer, self.CAN.camera, CS.buttons_stock_values, tja_toggle=True))

    ### lateral control ###
    # send steer msg at 20Hz
    bp_steer_step = CarControllerParams.STEER_STEP
    if (self.frame % CarControllerParams.STEER_STEP) == 0 and self.CP.flags & FordFlags.LKA_STEERING:
      # Preserve the stock LMC heartbeat without requesting lateral action.
      can_sends.append(fordcan.create_lat_ctl_msg(self.packer, self.CAN, False, 0., 0., 0., 0.,
                                                  stock_lmc=CS.lateral_motion_control))
    elif bp_active and (self.frame % bp_steer_step) == 0:  # BluePilot
      lat_sends, self.apply_curvature_last = self.bp.step_lateral(CC, CS, actuators, self.apply_curvature_last)
      can_sends.extend(lat_sends)
      self.lat_ui_owned |= CC.latActive
    elif (self.frame % CarControllerParams.STEER_STEP) == 0:
      # Bronco and some other cars consistently overshoot curv requests
      # Apply some deadzone + smoothing convergence to avoid oscillations
      if self.CP.carFingerprint in (CAR.FORD_BRONCO_SPORT_MK1, CAR.FORD_F_150_MK14):
        self.anti_overshoot_curvature_last = anti_overshoot(actuators.curvature, self.anti_overshoot_curvature_last, CS.out.vEgoRaw)
        apply_curvature = self.anti_overshoot_curvature_last
      else:
        apply_curvature = actuators.curvature

      # apply rate limits, curvature error limit, and clip to signal range
      current_curvature = -CS.out.yawRate / max(CS.out.vEgoRaw, 0.1)
      # No blending at low speed due to lack of torque wind-up and inaccurate current curvature
      if CS.out.vEgoRaw > 9:
        apply_curvature = float(np.clip(apply_curvature, current_curvature - CarControllerParams.CURVATURE_ERROR,
                                        current_curvature + CarControllerParams.CURVATURE_ERROR))
      apply_curvature = CarControllerParams.CURVATURE_LIMITS.apply_limits(apply_curvature, self.apply_curvature_last, CS.out.vEgoRaw,
                                                                          0., CC.latActive, CarControllerParams.STEER_STEP)
      self.apply_curvature_last = apply_curvature
      self.lat_ui_owned |= CC.latActive

      if self.CP.flags & FordFlags.CANFD:
        # TODO: extended mode
        # Ford uses four individual signals to dictate how to drive to the car. Curvature alone (limited to 0.02 m^-1)
        # can actuate the steering for a large portion of any lateral movements. However, in order to get further control on
        # steer actuation, the other three signals are necessary. Ford controls vehicles differently than most other makes.
        # A detailed explanation on ford control can be found here:
        # https://www.f150gen14.com/forum/threads/introducing-bluepilot-a-ford-specific-fork-for-comma3x-openpilot.24241/#post-457706
        mode = 1 if CC.latActive else 0
        counter = (self.frame // CarControllerParams.STEER_STEP) % 0x10
        can_sends.append(fordcan.create_lat_ctl2_msg(self.packer, self.CAN, mode, 0., 0., -self.apply_curvature_last, 0., counter))
      else:
        can_sends.append(fordcan.create_lat_ctl_msg(self.packer, self.CAN, CC.latActive, 0., 0., -self.apply_curvature_last, 0.))

    # send lka msg at 33Hz
    if (self.frame % CarControllerParams.LKA_STEP) == 0:
      if self.CP.flags & FordFlags.LKA_STEERING:
        source_age_ns = now_nanos - CS.lkas_available_ts_nanos
        lka_active = (CC.latActive and CS.lkas_available and 0 <= source_age_ns <= 100_000_000 and
                      (CS.out.cruiseState.enabled or qualified_aol(self.CP, marked_only=True)) and
                      not CS.out.steerFaultTemporary and
                      not CS.out.vehicleSensorsInvalid)
        if lka_active:
          desired_angle = float(np.clip(actuators.steeringAngleDeg - CS.out.steeringAngleDeg, -5.8, 5.8))
          self.apply_lka_angle_last = float(np.clip(desired_angle, self.apply_lka_angle_last - 1.,
                                                    self.apply_lka_angle_last + 1.))
          desired_curvature = -actuators.curvature
          current_curvature = CS.out.yawRate / max(CS.out.vEgoRaw, 0.1)
          if CS.out.vEgoRaw > 9.:
            desired_curvature = float(np.clip(desired_curvature, current_curvature - CarControllerParams.CURVATURE_ERROR,
                                              current_curvature + CarControllerParams.CURVATURE_ERROR))
          self.apply_lka_curvature_last = CarControllerParams.LKA_CURVATURE_LIMITS.apply_limits(
            desired_curvature, self.apply_lka_curvature_last, CS.out.vEgoRaw, 0., True, CarControllerParams.LKA_STEP)
        else:
          self.apply_lka_angle_last = 0.
          self.apply_lka_curvature_last = 0.
        self.apply_curvature_last = -self.apply_lka_curvature_last
        direction = 2 if self.apply_lka_angle_last >= 0. else 4
        can_sends.append(fordcan.create_lka_msg(self.packer, self.CAN, lka_active, self.apply_lka_angle_last,
                                                direction, self.apply_lka_curvature_last, transit=True))
      elif bp_active:  # BluePilot
        can_sends.append(self.bp.step_lka(CC, hud_control))
      else:
        can_sends.append(fordcan.create_lka_msg(self.packer, self.CAN))

    ### longitudinal control ###
    # send acc msg at 50Hz
    if self.CP.openpilotLongitudinalControl and (self.frame % CarControllerParams.ACC_CONTROL_STEP) == 0:
      accel = actuators.accel
      stopping = actuators.longControlState == LongCtrlState.stopping
      if self.stop_profile is not None:
        if CC.longActive:
          accel = self.stop_profile.update(accel, CS.out.vEgo, stopping=stopping, standstill=CS.out.standstill,
                                           dt=CarControllerParams.ACC_CONTROL_STEP * DT_CTRL)
        else:
          self.stop_profile.reset()
      gas = accel

      if CC.longActive:
        accel = apply_creep_compensation(accel, CS.out.vEgo, self.CP.carFingerprint,
                                         standstill=CS.out.standstill, stopping=stopping)

        accel, gas = apply_brake_rate_limit(
          accel, gas, self.accel, CS.out.vEgo, self.CP.carFingerprint,
          stopping=stopping, standstill=CS.out.standstill,
          fcw=fcw_alert or CS.out.stockFcw or CS.out.stockAeb,
        )

      accel = float(np.clip(accel, CarControllerParams.ACCEL_MIN, ACCEL_MAX_TAKEOFF))
      gas = float(np.clip(gas, CarControllerParams.ACCEL_MIN, ACCEL_MAX_TAKEOFF))
      manual_turn_coast = False
      if CC.longActive:
        gas = self.rpm_shift_guard.update(
          gas, getattr(CS, "engine_rpm", 0.0), CS.out.vEgo, self.CP.carFingerprint,
          long_active=bool(CC.longActive), stopping=stopping,
          gas_pressed=bool(CS.out.gasPressed), brake_pressed=bool(CS.out.brakePressed),
        )
        gas = self.eps_turn_coast_guard.update(
          gas, CS.out.vEgo, float(actuators.curvature), int(getattr(CS, "lat_ctl_lim_stat", 0)),
          self.CP.carFingerprint,
          lat_active=bool(CC.latActive), long_active=bool(CC.longActive), stopping=stopping,
          gas_pressed=bool(CS.out.gasPressed), brake_pressed=bool(CS.out.brakePressed),
          steering_pressed=bool(CS.out.steeringPressed),
        )
        gas, manual_turn_coast = self.manual_turn_coast_guard.update(
          gas, CS.out.vEgo, float(CS.out.steeringAngleDeg), self.CP.carFingerprint,
          long_active=bool(CC.longActive), stopping=stopping,
          fcw=bool(fcw_alert or CS.out.stockFcw or CS.out.stockAeb),
          gas_pressed=bool(CS.out.gasPressed), brake_pressed=bool(CS.out.brakePressed),
          steering_pressed=bool(CS.out.steeringPressed),
          blinker=bool(CS.out.leftBlinker or CS.out.rightBlinker),
        )
        if self.CP.carFingerprint in FORD_EV_CARS:
          gas, self.launch_gas_last = apply_ford_ev_standstill_launch_slew(
            gas, self.launch_gas_last, CS.out.vEgo, self.CP.carFingerprint,
            long_active=bool(CC.longActive), stopping=stopping, standstill=bool(CS.out.standstill),
            gas_pressed=bool(CS.out.gasPressed), brake_pressed=bool(CS.out.brakePressed),
          )
        else:
          gas, self.launch_gas_last = apply_ford_ice_launch_slew(
            gas, self.launch_gas_last, CS.out.vEgo, self.CP.carFingerprint,
            long_active=bool(CC.longActive), stopping=stopping, standstill=bool(CS.out.standstill),
            gas_pressed=bool(CS.out.gasPressed), brake_pressed=bool(CS.out.brakePressed),
          )
        if not manual_turn_coast:
          radar_valid = bool(getattr(self.bluepilot_inputs, "radar_valid", False)) if self.bluepilot_inputs is not None else False
          lead_one = getattr(self.bluepilot_inputs, "lead_one", None) if radar_valid else None
          lead_two = getattr(self.bluepilot_inputs, "lead_two", None) if radar_valid else None
          gas, accel = apply_ford_standstill_breakaway_gas(
            gas, accel, float(actuators.accel), self.CP.carFingerprint,
            long_active=bool(CC.longActive), stopping=stopping, standstill=bool(CS.out.standstill),
            brake_pressed=bool(CS.out.brakePressed), gas_pressed=bool(CS.out.gasPressed),
            fcw_active=bool(fcw_alert or CS.out.stockFcw or CS.out.stockAeb),
            lead_one=lead_one, lead_two=lead_two, radar_valid=radar_valid, accel_max=ACCEL_MAX_TAKEOFF,
          )

      else:
        self.rpm_shift_guard.reset()
        self.eps_turn_coast_guard.reset()
        self.manual_turn_coast_guard.reset()
        self.launch_gas_last = 0.0

      # Both gas and accel are in m/s^2, accel is used solely for braking
      if not CC.longActive or gas < CarControllerParams.MIN_GAS:
        gas = CarControllerParams.INACTIVE_GAS

      # PCM applies pitch compensation to gas/accel, but we need to compensate for the brake/pre-charge bits
      accel_due_to_pitch = 0.0
      if len(CC.orientationNED) == 3 and math.isfinite(CC.orientationNED[1]):
        accel_due_to_pitch = math.sin(CC.orientationNED[1]) * ACCELERATION_DUE_TO_GRAVITY

      accel_pitch_compensated = accel + accel_due_to_pitch
      if self.CP.carFingerprint in FORD_ANGLE_CARS:
        # BluePilot 7.1 + AviatorPilot following smoother (28 mph engage / 24 mph release):
        # Eliminates gas-brake rubber-banding behind suburban and highway traffic across all OP-long
        # Ford/Lincoln models (F-150, F-150 Lightning, Mustang Mach-E, Explorer, Aviator) including
        # Aggressive Bar-1 headway (~0.80-0.85 s), while preserving immediate throttle/brake release.
        v_mph = CS.out.vEgo * 2.23694
        if v_mph > 28.0:
          self.bp_speed_allow = True
        elif v_mph < 24.0:
          self.bp_speed_allow = False
        lead = (getattr(self.bluepilot_inputs, "lead_one", None)
                if self.bluepilot_inputs is not None and getattr(self.bluepilot_inputs, "radar_valid", False) else None)
        fcw_active = bool(fcw_alert or CS.out.stockFcw or CS.out.stockAeb)
        if (not CC.longActive or CS.out.gasPressed or CS.out.brakePressed or
            CS.out.leftBlinker or CS.out.rightBlinker or stopping or fcw_active):
          self.bp_accel_last = accel
        elif self.bp_speed_allow and lead is not None:
          d_rel, v_rel, v_lead = lead
          if (math.isfinite(d_rel) and math.isfinite(v_rel) and math.isfinite(v_lead) and
              v_lead * 2.23694 > 20.0 and d_rel > 0.0):
            headway_s = d_rel / max(CS.out.vEgo, 0.5)
            ttc_s = (d_rel / -v_rel) if v_rel < 0.0 else 60.0
            if v_rel < -0.1 and headway_s < 1.5 and gas > 0.0:
              gas = 0.0
            elif (-0.1 <= v_rel <= 0.1 and headway_s < 2.0 and
                  actuators.accel < 0.8 and gas > 0.0):
              # Only cap mild pacing throttle during close car-following (<2.0 s headway);
              # never choke set-speed acceleration when a distant car happens to match current speed (Issue #16).
              gas = min(gas, 0.2 + max(0.0, accel_due_to_pitch))
            if ttc_s > 7.5 and headway_s > 0.95 and -0.8 < actuators.accel < 0.0 and accel < 0.0:
              # Feather mild unhurried brake onset (-0.8 m/s^3 @ 50 Hz) without ever
              # delaying throttle release from positive accel or starving strong braking requests.
              floor = min(self.bp_accel_last, 0.0) - 0.016
              if accel < floor:
                accel = floor
                if gas != CarControllerParams.INACTIVE_GAS:
                  # Feather propulsion/EV-regen channel alongside accel (floor is strictly <= -0.016 < 0.0).
                  gas = accel
            accel_pitch_compensated = accel + accel_due_to_pitch
          self.bp_accel_last = accel
        else:
          self.bp_accel_last = accel

      stop_bit = self.stop_bit.update(stopping, CS.out.vEgo, CS.out.standstill)
      coast_allowed = (
        actuators.longControlState == LongCtrlState.pid and len(CC.orientationNED) == 3 and
        CS.out.vEgo >= BRAKE_HYSTERESIS_MIN_SPEED and not (CS.out.standstill or CS.out.cruiseState.standstill) and
        CS.out.canValid and not (CS.out.canTimeout or CS.out.accFaulted or CS.out.brakePressed or CS.out.gasPressed) and
        not (fcw_alert or CS.out.stockFcw or CS.out.stockAeb or CC.driverMonitoringEscalation)
      )
      standstill_hold = stop_bit
      standstill_launch_safe = (
        not standstill_hold and not stopping and CS.out.standstill and
        not CS.out.brakePressed and
        not (fcw_alert or CS.out.stockFcw or CS.out.stockAeb or CC.driverMonitoringEscalation) and
        CS.out.canValid and not (CS.out.canTimeout or CS.out.accFaulted)
      )
      downhill_launch_release = (
        standstill_launch_safe and
        ((accel > 0.15 and gas > 0.15) or (accel >= 0.05 and gas >= 0.40 and CS.out.vEgo < 0.5))
      )
      clear_road_release = (
        self.brake_release_inputs is not None and
        actuators.longControlState == LongCtrlState.pid and accel >= 0.02 and gas >= 0.02 and
        len(CC.orientationNED) == 3 and accel_pitch_compensated >= 0.08 and
        CS.out.vEgo >= 5. and not (CS.out.standstill or CS.out.cruiseState.standstill) and
        CS.out.canValid and not (CS.out.canTimeout or CS.out.accFaulted or CS.out.brakePressed or CS.out.gasPressed) and
        not (fcw_alert or CS.out.stockFcw or CS.out.stockAeb or CC.driverMonitoringEscalation) and
        self.brake_release_inputs.clear_road(now_nanos, CS.out.vEgo)
      )
      manual_turn_coast_release = (
        manual_turn_coast and not standstill_hold and not stopping and actuators.accel > -0.25
      )
      decel_request = self.brake_request
      if self.decel_request is not None:
        # Ford EVs (Mach-E, F-150 Lightning): StarPilot 7.1.3 EvDecelRequest keeps AccBrkDecel_B_Rq=0
        # down to -0.45 m/s^2 so smooth motor regen via AccPrpl_A_Rq (down to -2.0 m/s^2) handles
        # everyday slowing without friction-brake drag, while coast_allowed suppresses pre-charge
        # and brake lights on light coasting above -0.14 m/s^2 and downhill_launch_release frees
        # standstill brake hold cleanly on slight downhill launches (Issue #33).
        brake_on, brake_off = (BRAKE_ACTUATE_ON, BRAKE_ACTUATE_OFF) if coast_allowed else (BRAKE_HOLD_ON, BRAKE_HOLD_OFF)
        if not CC.longActive or manual_turn_coast_release or downhill_launch_release or clear_road_release:
          self.brake_request = False
        elif standstill_hold:
          self.brake_request = True
        elif accel_pitch_compensated > brake_off:
          self.brake_request = False
        elif accel_pitch_compensated < brake_on:
          self.brake_request = True
        decel_request = self.decel_request.update(
          accel_pitch_compensated, coast_allowed=coast_allowed,
          brake_request=self.brake_request, long_active=CC.longActive, accel=accel,
        )
        if manual_turn_coast_release or downhill_launch_release:
          decel_request = False
        if CC.longActive and coast_allowed:
          gas = CarControllerParams.INACTIVE_GAS if decel_request else float(np.clip(accel, EV_PRPL_MIN, ACCEL_MAX_TAKEOFF))
        if standstill_hold:
          gas = CarControllerParams.INACTIVE_GAS
        self.precharge_request = self.brake_request
        acc_stopping = standstill_hold
      elif self.CP.carFingerprint in FORD_ANGLE_CARS:
        # ICE / Hybrid / Mustang Mach-E angle-steering Ford/Lincoln platforms: gate coast hysteresis
        # strictly on coast_allowed so low-speed/FCW/AEB/invalid-CAN/no-pitch always retain full brake hold.
        # Mustang Mach-E uses the stock-safe -0.50 m/s^2 AccPrpl_A_Rq motor-regen band before asserting
        # hydraulic precharge (-0.42) and brake decel (-0.50) without split EvDecelRequest / -2.0 m/s^2
        # AccPrpl_A_Rq requests that trigger yellow Pre-Collision Assist faults on 2021 ABS/SOBDMC (Issue #41).
        is_mache = self.CP.carFingerprint == CAR.FORD_MUSTANG_MACH_E_MK1
        if coast_allowed:
          is_cd6 = self.CP.carFingerprint in FORD_CD6_CARS
          if is_mache:
            precharge_on = -0.42
            brake_on = -0.50
            brake_off = -0.15
          else:
            precharge_on = -0.18 if is_cd6 else BRAKE_ACTUATE_ON
            brake_on = -0.22 if is_cd6 else -0.18
            brake_off = -0.08 if is_cd6 else BRAKE_ACTUATE_OFF
        else:
          precharge_on = brake_on = BRAKE_HOLD_ON
          brake_off = BRAKE_HOLD_OFF
        eff_brake_accel = min(accel, accel_pitch_compensated) if is_mache else accel_pitch_compensated
        if self.brake_request:
          self.precharge_request = True
        if not CC.longActive or manual_turn_coast_release or downhill_launch_release or clear_road_release:
          self.precharge_request = False
          self.brake_request = False
        elif standstill_hold:
          self.precharge_request = True
          self.brake_request = True
        elif accel_pitch_compensated > brake_off and (not is_mache or accel > brake_off):
          self.precharge_request = False
          self.brake_request = False
        else:
          if eff_brake_accel < precharge_on:
            self.precharge_request = True
          if eff_brake_accel < brake_on:
            self.brake_request = True
        if standstill_hold:
          gas = CarControllerParams.INACTIVE_GAS
        decel_request = self.brake_request
        acc_stopping = standstill_hold
      else:
        brake_on, brake_off = (BRAKE_ACTUATE_ON, BRAKE_ACTUATE_OFF) if coast_allowed else (BRAKE_HOLD_ON, BRAKE_HOLD_OFF)
        if not CC.longActive or clear_road_release:
          self.brake_request = False
        elif accel_pitch_compensated > brake_off:
          self.brake_request = False
        elif accel_pitch_compensated < brake_on:
          self.brake_request = True
        self.precharge_request = self.brake_request
        decel_request = self.brake_request
        acc_stopping = stop_bit

      # TODO: look into using the actuators packet to send the desired speed
      can_sends.append(fordcan.create_acc_msg(
        self.packer, self.CAN, CC.longActive, gas, accel, acc_stopping, self.brake_request,
        v_ego_kph=V_CRUISE_MAX, precharge_request=self.precharge_request, decel_request=decel_request,
      ))

      self.accel = accel
      self.gas = gas

    # Track the actual outgoing LKA announcement for every CAN-FD display owner.
    if any(address == 0x3CA for address, _, _ in can_sends):
      self.cluster_extended_announced = True

    ### ui ###
    # Acquire the display after the first active replacement, then retain it while
    # AOL stays active, including a manual-turn steering handoff (as on Dom).
    aol_owned_ui = qualified_aol(self.CP, marked_only=True) and any(
      s.safetyModel == structs.CarParams.SafetyModel.ford and (profile_word(s.safetyParam) & ~(1 | 256)) == 2
      for s in self.CP.safetyConfigs)
    ui_enabled = CC.latActive and (not aol_owned_ui or self.lat_ui_owned)
    neutral_ui = (aol_owned_ui and self.CP.openpilotLongitudinalControl and not CC.latActive and not steer_alert and
                  CS.out.canValid and not CS.out.canTimeout and not CS.out.vehicleSensorsInvalid and
                  not CS.out.steerFaultTemporary and not CS.out.steerFaultPermanent and not CS.out.accFaulted and
                  not CS.out.doorOpen and not CS.out.seatbeltUnlatched and CS.out.gearShifter in
                  (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport, structs.CarState.GearShifter.low))
    # Native standby-display proof starts with an accepted inactive steering packet.
    neutral_ui = neutral_ui and any(address == 0x3D6 for address, _, _ in can_sends)
    if not aol_owned_ui or ui_enabled or neutral_ui:
      send_ui = (self.main_on_last != main_on) or (self.lkas_enabled_last != ui_enabled) or (self.steer_alert_last != steer_alert)
      # send lkas ui msg at 1Hz or if ui state changes
      if (self.frame % CarControllerParams.LKAS_UI_STEP) == 0 or send_ui:
        can_sends.append(fordcan.create_lkas_ui_msg(
          self.packer, self.CAN, main_on, ui_enabled, steer_alert, hud_control, CS.lkas_status_stock_values,
          bp_per_line=(self.CP.carFingerprint in FORD_ANGLE_CARS),
        ))

      # send acc ui msg at 5Hz or if ui state changes
      if hud_control.leadDistanceBars != self.lead_distance_bars_last:
        send_ui = True
        self.distance_bar_frame = self.frame

      acc_ui_step = CarControllerParams.ACC_UI_STEP // 2 if neutral_ui else CarControllerParams.ACC_UI_STEP
      if (self.frame % acc_ui_step) == 0 or send_ui:
        show_distance_bars = self.frame - self.distance_bar_frame < 400
        hands_free_cluster = bool(self.cluster_extended_announced and
                                  self.hands_free_cluster_input is not None and self.hands_free_cluster_input.enabled)
        can_sends.append(fordcan.create_acc_ui_msg(self.packer, self.CAN, self.CP, main_on, ui_enabled,
                                                   fcw_alert, CS.out.cruiseState.standstill, show_distance_bars,
                                                   hud_control, CS.acc_tja_status_stock_values, hands_free_cluster))

    self.main_on_last = main_on
    self.lkas_enabled_last = ui_enabled
    self.steer_alert_last = steer_alert
    self.lead_distance_bars_last = hud_control.leadDistanceBars

    new_actuators = actuators.as_builder()
    new_actuators.curvature = self.apply_curvature_last
    if self.CP.flags & FordFlags.LKA_STEERING:
      new_actuators.steeringAngleDeg = CS.out.steeringAngleDeg + self.apply_lka_angle_last
    new_actuators.accel = self.accel
    new_actuators.gas = self.gas

    self.frame += 1
    return new_actuators, can_sends
