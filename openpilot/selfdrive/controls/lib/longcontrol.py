import math
from opendbc.car.structs import car
from openpilot.common.realtime import DT_CTRL
from openpilot.starpilot.longitudinal.lead_takeoff_preferences import MAX_ACCEL as TAKEOFF_ACCEL_MAX
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N
from openpilot.common.pid import PIDController
from openpilot.common.scalar_clip import clip_float64
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.longitudinal.extension import LongitudinalContext, create_extension
from openpilot.starpilot.longitudinal.takeoffs import TakeoffStart, eligible as takeoff_eligible

CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]

LongCtrlState = car.CarControl.Actuators.LongControlState


def long_control_state_trans(active, long_control_state, should_stop, brake_pressed, cruise_standstill):
  starting_condition = (not should_stop and
                        not cruise_standstill and
                        not brake_pressed)

  if not active:
    long_control_state = LongCtrlState.off

  else:
    if long_control_state == LongCtrlState.off:
      if not starting_condition:
        long_control_state = LongCtrlState.stopping
      else:
        long_control_state = LongCtrlState.pid

    elif long_control_state == LongCtrlState.stopping:
      if starting_condition:
        long_control_state = LongCtrlState.pid

    elif long_control_state == LongCtrlState.pid:
      if should_stop:
        long_control_state = LongCtrlState.stopping

  return long_control_state

class LongControl:
  def __init__(self, CP, startup_preferences=None, *, developer_tuning=None):
    self.CP = CP
    tuning = developer_tuning or {}
    self.max_accel_override = tuning.get("max_accel")
    self.start_accel_override = tuning.get("start_accel")
    self.start_speed = tuning.get("start_speed", .3)
    self.stop_accel = tuning.get("stop_accel", CP.stopAccel)
    self.long_control_state = LongCtrlState.off
    self.extension = create_extension(CP, startup_preferences)
    self.stopping_decel_rate = tuning.get("stopping_rate", self.extension.stopping_decel_rate if self.extension is not None else 1.0)
    self.pid = PIDController(self.extension.kp if self.extension is not None else 0.0,
                             (self.extension.ki if self.extension is not None and self.extension.ki is not None
                              else (CP.longitudinalTuning.kiBP, CP.longitudinalTuning.kiV)),
                             rate=1 / DT_CTRL)
    self.last_output_accel = 0.0
    self.takeoff_start = TakeoffStart() if takeoff_eligible(CP) else None
    self.takeoff_starting = False

  def reset(self, *, reset_start: bool = True):
    self.pid.reset()
    if self.extension is not None:
      self.extension.reset(reset_start=reset_start)

  def update(self, active, CS, a_target, should_stop, accel_limits, *, context=None, freeze_integrator=False):
    """Update longitudinal control. This updates the state machine and runs a PID loop"""
    context = context if context is not None else LongitudinalContext()
    if context.faster_takeoffs and takeoff_eligible(self.CP):
      upper = min(accel_limits[1], TAKEOFF_ACCEL_MAX)
      cap = context.profile_max_accel
      if cap is not None and type(cap) in (int, float) and math.isfinite(cap) and 0 <= cap <= TAKEOFF_ACCEL_MAX:
        upper = min(upper, cap)
      accel_limits = (accel_limits[0], upper)
    if self.max_accel_override is not None:
      accel_limits = (accel_limits[0], min(accel_limits[1], self.max_accel_override))
    if (self.start_accel_override is not None and active and not should_stop and not CS.brakePressed and
        not CS.gasPressed and 0 <= CS.vEgo < self.start_speed):
      accel_limits = (accel_limits[0], min(accel_limits[1], self.start_accel_override))
    self.pid.neg_limit = accel_limits[0]
    self.pid.pos_limit = accel_limits[1]

    planner_target = a_target
    previous_state = self.long_control_state
    enabled_takeoff = bool(context.faster_takeoffs and self.takeoff_start is not None)
    ioniq_start = self.extension is not None and self.extension.ioniq6_start is not None
    native_previous = (LongCtrlState.pid if previous_state == LongCtrlState.starting and
                       (self.takeoff_starting or enabled_takeoff and ioniq_start) else previous_state)
    native_state = long_control_state_trans(active, native_previous, should_stop,
                                           CS.brakePressed, CS.cruiseState.standstill and
                                           not (self.extension is not None and self.extension.ignore_cruise_standstill))
    owned_start = self.extension is not None and any((self.extension.gm_start, self.extension.vehicle_stop,
                                                     self.extension.stopping_policy))
    selected = bool(enabled_takeoff and not owned_start and self.takeoff_start.select(
      active=active, CS=CS, target=a_target, should_stop=should_stop, limits=accel_limits,
      evidence=context.start_evidence, stock_hold_allowed=ioniq_start))
    if selected:
      native_state = LongCtrlState.starting
    self.long_control_state = native_state
    if self.extension is not None:
      self.long_control_state = self.extension.transition(
        native_state, previous_state, active, CS, a_target, should_stop, accel_limits,
        context=context)
    self.takeoff_starting = selected and self.long_control_state == LongCtrlState.starting
    if self.long_control_state == LongCtrlState.off:
      self.reset()
      output_accel = 0.

    elif self.long_control_state == LongCtrlState.stopping:
      output_accel = self.last_output_accel
      if output_accel > self.stop_accel:
        output_accel = min(output_accel, 0.0)
        # TODO: can we just go straight to stopAccel?
        output_accel -= self.stopping_decel_rate * DT_CTRL  # m/s^2/s while trying to stop
      if self.extension is not None:
        output_accel = self.extension.stopping_output(output_accel, a_target, should_stop, CS)
      if (context.force_stop_braking and self.extension is not None and self.extension.force_stop_distance_braking and
          should_stop and not CS.standstill and CS.vEgo > .3 and math.isfinite(a_target)):
        output_accel = min(a_target, 0.0)
      self.reset(reset_start=False)

    elif self.long_control_state == LongCtrlState.starting and self.extension is not None and self.extension.starting:
      output_accel = self.extension.starting_output(self.pid, a_target, accel_limits, context)

    else:  # LongCtrlState.pid
      if self.extension is not None:
        a_target = self.extension.target(a_target, CS, should_stop, self.last_output_accel, context)
      error = a_target - CS.aEgo
      feedforward, extension_freeze, ford_freeze = a_target, False, False
      if getattr(self.CP, 'brand', '') == 'ford':
        if CS.standstill and a_target > 0.0:
          # Ford ABS Auto-Hold keeps VehStop=1 (aEgo=0) for ~0.6-0.8 s during launch release;
          # freezing pid.i prevents +0.4 m/s^2 integrator windup from catapulting the car at 1 mph.
          ford_freeze = True
          if self.pid.i > 0.0:
            self.pid.i = 0.0
        elif (CS.standstill or CS.vEgo < 0.5) and a_target <= 0.0:
          # At stop achievement, KF1D aEgo lags negative (-1.5..-0.8 m/s^2) while a_target eases to 0.0;
          # prevent positive PID integrator hangover from commanding forward push after stopping (Issue #27).
          if self.pid.i > 0.0:
            self.pid.i = 0.0
          if error > 0.0:
            ford_freeze = True
        elif not CS.standstill and a_target > 0.0:
          # Prevent Ford twin-turbo/10-speed spool lag and RPM shift lifts from winding pid.i
          # to +0.5..+0.86 m/s^2 (Route 4b Seg 1 & 2), which caused +1.85..+2.00 m/s^2 lunges
          # and 10R60 1st/2nd gear hangs. Ford PCM natively compensates road pitch on AccPrpl_A_Rq.
          if error > 0.55 and CS.aEgo < 0.4 * a_target and a_target > 0.45:
            ford_freeze = True
          i_pos_cap = 0.20 if a_target > 0.45 else 0.35
          if self.pid.i > i_pos_cap:
            self.pid.i = i_pos_cap
          if error > 0.0 and self.pid.i >= i_pos_cap:
            ford_freeze = True
          elif error < -0.10 and self.pid.i > 0.0:
            self.pid.i = max(0.0, self.pid.i - 1.5 * DT_CTRL)
            ford_freeze = True
        elif not CS.standstill and a_target < -0.5:
          # Prevent Ford hydraulic brake-booster / KF1D lag (~0.35 s) from winding pid.i to -0.45 m/s^2
          # and overshooting a_target on firm stops (Drive 3b Seg 9 & 42), while preserving full
          # emergency authority whenever real braking falls seriously short (CS.aEgo - a_target > 0.8 m/s^2).
          if self.pid.i > 0.0:
            self.pid.i = max(0.0, self.pid.i - 2.0 * DT_CTRL)
          if error < 0.0 and error > -0.8 and self.pid.i <= -0.20:
            ford_freeze = True
            self.pid.i = max(self.pid.i, -0.20)
          elif error > 0.15 and self.pid.i < 0.0:
            # Unwind negative brake integrator promptly as braking eases so brakes release cleanly.
            self.pid.i = min(0.0, self.pid.i + 1.2 * DT_CTRL)
        elif not CS.standstill and a_target <= -0.02 and self.pid.i > 0.0:
          # Dump positive acceleration integral promptly when planner eases off throttle.
          self.pid.i = max(0.0, self.pid.i - 2.0 * DT_CTRL)
          if error > 0.0:
            ford_freeze = True
      if self.extension is not None:
        feedforward, extension_freeze = self.extension.prepare_pid(
          self.pid, a_target, error, CS, self.last_output_accel, accel_limits, should_stop, context)
      # freeze_integrator: the caller's hold, e.g. a Tesla request carried on under the accelerator (controlsd)
      output_accel = self.pid.update(error, speed=CS.vEgo, feedforward=feedforward,
                                     freeze_integrator=freeze_integrator or ford_freeze or extension_freeze)
      if self.extension is not None:
        output_accel = self.extension.shape_output(output_accel, a_target, error, CS, self.last_output_accel,
                                                  previous_state, should_stop, context)

    if self.takeoff_starting:
      output_accel = min(output_accel, planner_target)
    self.last_output_accel = clip_float64(output_accel, accel_limits[0], accel_limits[1])
    return self.last_output_accel

