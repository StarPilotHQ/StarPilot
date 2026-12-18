#!/usr/bin/env python3
import math
import time
from collections.abc import Callable
from dataclasses import replace
import numpy as np

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from opendbc.car.ford.values import FORD_EV_CARS
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX
from opendbc.car.gm.values import NO_ACC_BOLT_CAR, bolt_pedal_regen_gear, is_bolt_pedal_profile
from openpilot.starpilot.longitudinal.lead_takeoff_preferences import MAX_ACCEL as TAKEOFF_ACCEL_MAX
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.selfdrive.controls.lib.curve_speed import CurveSpeed, lat_accel_limit_for_mass
from openpilot.selfdrive.controls.lib.personality_accel_boost import PersonalityAccelBoost
from openpilot.starpilot.longitudinal.encouragement import Encouragement
from openpilot.starpilot.longitudinal.traffic_coast import TrafficCoast, supported as traffic_coast_supported
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import (LongitudinalMpc, LongitudinalPlanSource, get_T_FOLLOW, get_jerk_factor,
                                                                                      qualified_model_leads, ModelLeadHistory, should_trigger_planner_fcw)
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N, get_accel_from_plan, should_stop, smooth_value
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.navigation.intent import NAVIGATION_BRAKE_MAGNITUDE, cruise_ceiling as navigation_ceiling
from openpilot.starpilot.navigation.slowdown import DEFAULT_SLOWDOWN_PERCENT
from openpilot.starpilot.car.tesla.preap_adaptive import startup_owner as preap_adaptive_owner
from openpilot.starpilot.car.tesla.follow_dial import planner_follow as planner_dial_follow
from openpilot.starpilot.longitudinal.vehicle_policy import forecast_should_stop, planner_cost_owner, far_follow_owner
from openpilot.starpilot.longitudinal.cruise_ceiling import CruiseCeiling, CurveCeiling, select_cruise_ceiling, select_curve_ceiling
from openpilot.starpilot.longitudinal.profile_runtime import (AppliedProfile, ProfileSmoother, ProfileTuning, SelectedProfileTuning,
                                                             TRAFFIC_CRUISE_BRAKE_MAGNITUDE)
from openpilot.starpilot.longitudinal.slc_coast import braking_lead_relevant
from openpilot.starpilot.longitudinal.downhill_coast import speed_error as downhill_speed_error
from openpilot.starpilot.conditional_mode.ui_action import current_authority, fresh_service
from openpilot.starpilot.longitudinal.throttle_gate import ModelThrottleGate
from openpilot.starpilot.longitudinal.ioniq6_start import eligible as ioniq6_long_eligible
from openpilot.starpilot.longitudinal.lane_change_gap import LaneChangeGap, project as project_lane_gap
from openpilot.starpilot.longitudinal.experimental_release import ConditionalHandoff, ExperimentalRelease, project as project_release
from openpilot.starpilot.longitudinal.enhanced_stop import StopPlan
from openpilot.starpilot.longitudinal.enhanced_stop_braking import (
  distance_target, eligible as distance_braking_eligible, kona_eligible, model_approach_target, smooth_handoff_target,
)
from openpilot.starpilot.longitudinal.follow_jerk import FollowJerk
from openpilot.starpilot.longitudinal.highlander_cruise import owner_for as highlander_cruise_owner
from openpilot.starpilot.longitudinal.lead_takeoff import LeadTakeoff, project as project_takeoff
from openpilot.starpilot.longitudinal.lead_behavior import adjust as adjust_lead_behavior
from openpilot.starpilot.longitudinal.lead_coast import (
  CloseStoppedLeadGuard, feather_mild_lead_decel, personality_stopped_gap_trim_m, smooth_decel_jerk_override,
)
from openpilot.starpilot.longitudinal.hkg_vision_stop import owner_for as vision_stop_owner
from openpilot.starpilot.car.ford.stopped_lead import owner_for as ford_stop_owner
from openpilot.starpilot.car.volkswagen.stopped_lead import owner_for as vw_stop_owner
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import STOP_DISTANCE
from openpilot.starpilot.longitudinal.lead_approach import LeadApproach, LeadApproachKey, project as project_approach
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy
from openpilot.starpilot.car.tesla import dash_speed as tesla_dash_speed

A_CRUISE_MAX_VALS = [1.6, 1.2, 0.8, 0.6]
A_CRUISE_MAX_BP = [0., 10.0, 25., 40.]
J_CRUISE_VALS = [1.6, 1.2, 0.8, 0.6]
A_CRUISE_MIN = -0.5
A_FORCE_DECEL_MIN = -1.2  # unresponsive driver, soft disable
CRUISE_ACCEL_RESPONSE_TIME = 2.0
MODEL_Y_SPEED_STEP_JERK = 0.25
MODEL_Y_SPEED_STEP_LIFT_ACCEL = 0.15
MODEL_Y_SPEED_STEP_DURATION_NS = 4_000_000_000
SLC_BRAKE_ONSET_JERK = 0.15  # m/s^3: how fast braking may build after an SLC overshoot
SLC_BRAKE_ONSET_ACCEL = -0.3  # m/s^2: past this the brakes are engaged and normal jerk resumes
CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]
MIN_ALLOW_THROTTLE_SPEED = 2.5
NATIVE_ALLOW_THROTTLE_PROBABILITY = 0.4
NATIVE_PLAN_INPUTS = ('carControl', 'carState', 'controlsState', 'vehicleParameters',
                      'radarState', 'modelV2', 'selfdriveState')

# Lookup table for turns
_A_TOTAL_MAX_V = [1.7, 3.2]
_A_TOTAL_MAX_BP = [20., 40.]
_TAKEOFF_TOTAL_BP = [0., 5., 10., 20., 40.]
_TAKEOFF_TOTAL_MAX = [3.5, 3.5, 3.5, 1.7, 3.2]

def get_max_accel(v_ego, faster_takeoffs=False, takeoff_max=TAKEOFF_ACCEL_MAX, *, takeoff_bp=(5., 10.)):
  max_accel = np.interp(v_ego, A_CRUISE_MAX_BP, A_CRUISE_MAX_VALS)
  return np.interp(v_ego, takeoff_bp, [takeoff_max, max_accel]) if faster_takeoffs else max_accel

def get_coast_accel(pitch):
  return np.sin(pitch) * -5.65 - 0.3  # fitted from data using xx/projects/allow_throttle/compute_coast_accel.py

def get_cruise_accel(e2e, v_cruise, v_ego, a_cruise_prev, angle_steers, CP, dt, accel_coast, allow_throttle,
                     profile: AppliedProfile | None = None,
                     base_brake_floor: float = A_CRUISE_MIN, selected_acceleration_max: float | None = None, faster_takeoffs: bool = False,
                     *, a_target_prev: float | None = None, ease_slc_braking: bool = False,
                     speed_step: bool = False, downhill_error: float | None = None, gentle_settle: bool = False,
                     predicted_speed: float | None = None,
                     takeoff_max: float = TAKEOFF_ACCEL_MAX, takeoff_bp: tuple[float, float] = (5., 10.)):
  ceiling = takeoff_max if faster_takeoffs else min(ACCEL_MAX, takeoff_max)
  max_accel = ceiling if e2e else min(ceiling, get_max_accel(v_ego, faster_takeoffs, takeoff_max=takeoff_max, takeoff_bp=takeoff_bp))
  if selected_acceleration_max is not None and not e2e:
    max_accel = selected_acceleration_max
  if profile is not None:
    max_accel = min(max_accel, profile.acceleration_max, ceiling)

  if selected_acceleration_max is not None:
    max_accel = min(max_accel, selected_acceleration_max, ceiling)

  if not e2e:
    a_total_max = np.interp(v_ego, _TAKEOFF_TOTAL_BP, _TAKEOFF_TOTAL_MAX) if faster_takeoffs else np.interp(v_ego, _A_TOTAL_MAX_BP, _A_TOTAL_MAX_V)
    a_y = v_ego ** 2 * angle_steers * CV.DEG_TO_RAD / (CP.steerRatio * CP.wheelbase)
    a_x_allowed = math.sqrt(max(a_total_max ** 2 - a_y ** 2, 0.))
    max_accel = min(max_accel, a_x_allowed)
    # Low-to-mid-speed sharp manual turn guard (Route 2a Seg 9): a_y = v^2*k stays small at 5-15 mph even at
    # 35-150 deg of wheel lock, letting cruise surge mid-turn. Taper positive accel smoothly with steering angle.
    abs_steer = abs(angle_steers) if math.isfinite(angle_steers) else 0.0
    if abs_steer > 20.0:
      turn_accel_cap = float(np.interp(abs_steer, [20.0, 45.0, 90.0, 150.0], [max_accel, 1.05, 0.65, 0.35]))
      max_accel = min(max_accel, turn_accel_cap)
    if not allow_throttle:
      clipped_accel_coast = max(accel_coast, ACCEL_MIN)
      coast_limit = np.interp(v_ego, [MIN_ALLOW_THROTTLE_SPEED, MIN_ALLOW_THROTTLE_SPEED*2], [max_accel, clipped_accel_coast])
      max_accel = min(max_accel, coast_limit)

  cruise_min = max(ACCEL_MIN, -profile.cruise_brake_magnitude) if profile is not None else max(ACCEL_MIN, base_brake_floor)
  speed_error = v_cruise - (v_ego if predicted_speed is None else predicted_speed)
  if downhill_error is not None:
    speed_error = downhill_error
    max_accel = min(max_accel, 0.)
  if not e2e and not faster_takeoffs and v_ego >= MIN_ALLOW_THROTTLE_SPEED and speed_error > 0.:
    speed_error /= CRUISE_ACCEL_RESPONSE_TIME
  elif gentle_settle and speed_error > 0.:
    # The Elantra's delayed response can overshoot when Fast Takeoffs doubles a small speed correction.
    speed_error /= np.interp(speed_error, [.5, 1.5], [CRUISE_ACCEL_RESPONSE_TIME, 1.0])
  elif ease_slc_braking and speed_error < 0.:
    speed_error /= CRUISE_ACCEL_RESPONSE_TIME  # correct an SLC overshoot as gradually as an approach
  if (predicted_speed is None and e2e and speed_error > 0. and
      not (faster_takeoffs or speed_step or ease_slc_braking or gentle_settle or downhill_error is not None)):
    speed_error = smooth_value(speed_error, a_cruise_prev, tau=1.0, dt=dt)
  target_accel = np.clip(speed_error, cruise_min, max_accel)
  j_cruise = np.interp(v_ego, A_CRUISE_MAX_BP, J_CRUISE_VALS)
  if speed_step and (v_cruise > v_ego or a_cruise_prev <= MODEL_Y_SPEED_STEP_LIFT_ACCEL):
    j_cruise = min(j_cruise, MODEL_Y_SPEED_STEP_JERK)
  decel_start = a_cruise_prev if a_target_prev is None else min(a_cruise_prev, a_target_prev)
  lower = decel_start - j_cruise * dt
  if ease_slc_braking and decel_start > SLC_BRAKE_ONSET_ACCEL:
    # Ease braking in from zero so friction brakes engage without a jolt; lifting off the throttle keeps normal jerk.
    lower = max(lower, min(decel_start, 0.) - SLC_BRAKE_ONSET_JERK * dt)
  target_accel = float(np.clip(target_accel, lower, a_cruise_prev + j_cruise * dt))

  return float(min(target_accel, max_accel)) if speed_step or downhill_error is not None else target_accel


class LongitudinalPlanner:
  def __init__(self, CP, init_v=0.0, init_a=0.0, dt=DT_MDL, clock_ns: Callable[[], int] = time.monotonic_ns, *,
               developer_tuning=None, navigation_slowdown_percent: int = DEFAULT_SLOWDOWN_PERCENT, downhill_surplus_mps: float = 0.):
    self.CP = CP
    # Tesla: hold the true speed at which the car's own dash shows the set speed, learned per car (dash_speed.py)
    self.dash_speed = (tesla_dash_speed.DashSpeed(tesla_dash_speed.car_key(CP), now_s=clock_ns() * 1e-9)
                       if tesla_dash_speed.enabled(CP) else None)
    tuning = developer_tuning or {}
    self.navigation_slowdown_percent = navigation_slowdown_percent
    self.downhill_surplus_mps = downhill_surplus_mps
    self.action_delay_override = tuning.get("delay")
    self.stop_speed = tuning.get("stop_speed", .3)
    self.max_accel_override = tuning.get("max_accel")
    self.mpc = LongitudinalMpc(dt=dt)
    self.model_lead_history = ModelLeadHistory()
    self.fcw = False
    self.dt = dt
    self.clock_ns = clock_ns
    self.allow_throttle = True
    self.accel_boost = AccelBoost()
    self.curve_speed = CurveSpeed(dt, max_lat_accel=lat_accel_limit_for_mass(float(CP.mass)))
    self.gentle_curve_slowdown = True
    self._curve_gas_override = False
    self._was_curve_slowdown_active = False
    self._was_gas_pressed = False
    self._curve_override_clear_s = 0.0
    self.personality_accel_boost = PersonalityAccelBoost(dt)
    self.personality_boost_scale = 1.0
    self.encouragement = Encouragement()
    self.plan_drive_id = 0
    self.throttle_gate = ModelThrottleGate()
    self.ioniq6_throttle_gate_enabled = ioniq6_long_eligible(CP)
    self.bolt_regen_preview = CP.carFingerprint in NO_ACC_BOLT_CAR and is_bolt_pedal_profile(CP)
    self.force_stop_distance_braking = distance_braking_eligible(CP)
    self.kona_distance_handoff = self.force_stop_distance_braking and kona_eligible(CP)
    self.distance_handoff_only = (self.force_stop_distance_braking and
                                  str(CP.carFingerprint) not in ('HYUNDAI_IONIQ_6', 'HYUNDAI_IONIQ_5_PE'))
    self.cd6_distance_braking = (self.force_stop_distance_braking and
                                 str(CP.carFingerprint) in ('LINCOLN_AVIATOR_MK2', 'FORD_EXPLORER_MK6'))
    self.ford_ice_accel_cap = (getattr(CP, 'brand', '') == 'ford' and
                               str(CP.carFingerprint) not in FORD_EV_CARS)
    self.lane_change_gap = LaneChangeGap()
    self.experimental_release = ExperimentalRelease()
    self.lead_approach = LeadApproach(dt, CP.longitudinalActuatorDelay)

    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, self.dt)
    self.a_cruise = init_a
    self.previous_manual_cruise_kph: float | None = None
    self.manual_cruise_step_until_ns = 0
    self.output_a_target = init_a
    self.extra_boost_mps2 = 0.
    self.output_should_stop = False

    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)
    self.last_cruise_ceiling_status = "absent"
    self.last_curve_ceiling_status = "absent"
    self.last_curve_ceiling_applied = False
    self.profile_smoother = ProfileSmoother()
    self.last_profile: AppliedProfile | None = None
    self.force_stop_plan = StopPlan()
    from openpilot.starpilot.audio.departure_alert import DepartureNotifications
    self.departure_notifications = DepartureNotifications()
    self.follow_jerk = FollowJerk(CP)
    self.vehicle_cost_owner = planner_cost_owner(CP)
    self.lead_takeoff = LeadTakeoff()
    self.traffic_coast = TrafficCoast(self.dt) if traffic_coast_supported(CP) else None
    self.button_cruise = highlander_cruise_owner(CP, dt)
    self.vehicle_far_follow = far_follow_owner(CP, dt)
    self.vision_stop_buffer = vision_stop_owner(CP)
    self.ford_stop_approach = ford_stop_owner(CP, STOP_DISTANCE - .5) or vw_stop_owner(CP, STOP_DISTANCE - .5)
    self.preap_adaptive = preap_adaptive_owner(CP)
    self.close_stopped_lead_guard = CloseStoppedLeadGuard(dt)

  def update(self, sm, *, cruise_ceiling: CruiseCeiling | None = None,
             profile_tuning: ProfileTuning | None = None, curve_ceiling: CurveCeiling | None = None,
             curve_provider: Callable[[float | None], CurveCeiling | None] | None = None,
             traffic_mode: bool | None = False, lane_change_policy: LaneChangePolicy | None = None,
             global_braking_response: str | None = None, selected_profiles: SelectedProfileTuning | None = None,
             conditional_handoff: ConditionalHandoff | None = None,
             lead_approach_key: LeadApproachKey | None = None,
             force_stop_provider: Callable[[float], StopPlan] | None = None,
             faster_lead_takeoff: bool = False, takeoff_drive_id: int = 0,
             now_ns: int | None = None, drive_id: int = 0, wheel_coast=None, experimental_speed_nudge: bool = False):
    if curve_ceiling is not None and curve_provider is not None:
      raise ValueError('choose explicit Curve ceiling or same-cycle provider')
    if self.plan_drive_id != drive_id:
      self.previous_manual_cruise_kph = None
      self.manual_cruise_step_until_ns = 0
      self.model_lead_history.clear()
      self.curve_speed.reset()
    self.plan_drive_id = drive_id
    v_ego = sm['carState'].vEgo
    steer_angle_without_offset = sm['carState'].steeringAngleDeg - sm['vehicleParameters'].angleOffsetDeg
    abs_steer_deg = abs(steer_angle_without_offset) if math.isfinite(steer_angle_without_offset) else 0.0
    blinker_active = bool(sm['carState'].leftBlinker or sm['carState'].rightBlinker)
    low_speed_turn_signal = bool(blinker_active and v_ego < 12.0)
    manual_turn_active = bool(abs_steer_deg >= 25.0 or (sm['carState'].steeringPressed and abs_steer_deg >= 15.0))
    # Hard manual intersection/driveway turn (e.g., 90-deg turn beyond Ford EPS 0.02 /m ceiling):
    # driver is actively cranking the wheel >= 35 deg below 40 mph -> let off gas (zero-brake coast)
    # instead of fighting driver with curve/E2E braking, while keeping 100% lead/stop/FCW braking safety.
    hard_manual_turn = bool(
      not sm['carState'].standstill and not sm['carState'].brakePressed and not sm['carState'].gasPressed and
      0.0 <= v_ego < 18.0 and abs_steer_deg >= 35.0 and
      (sm['carState'].steeringPressed or blinker_active or abs_steer_deg >= 55.0)
    )
    model_y_no_lead_takeoff = (faster_lead_takeoff and self.CP.carFingerprint == 'TESLA_MODEL_Y' and
                               not any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo)))
    model_y_turn_takeoff = self.CP.carFingerprint == 'TESLA_MODEL_Y' and blinker_active
    faster_takeoffs = bool(faster_lead_takeoff and not model_y_no_lead_takeoff and not model_y_turn_takeoff and
                           not low_speed_turn_signal and not manual_turn_active)
    accel_ceiling = (ACCEL_MAX if self.ford_ice_accel_cap else TAKEOFF_ACCEL_MAX) if faster_takeoffs else ACCEL_MAX
    ford_takeoff_bp = (8.0, 11.5) if (self.ford_ice_accel_cap and faster_takeoffs) else (5., 10.)
    if low_speed_turn_signal:
      # Calm low-speed intersection turn launch (Route 2a Seg 9/13): never floor throttle into a signaled turn.
      accel_ceiling = min(accel_ceiling, 1.10)
    if self.ford_ice_accel_cap and v_ego < 6.2:
      # Progressive 1st-gear launch ceiling for Ford ICE transmissions: eliminates violent
      # +2.4 m/s^2 torque-converter lunges while keeping 0-10 mph launches crisp (~2.1-2.2 s)
      # and releasing full ACCEL_MAX (2.0 m/s^2) as 2nd gear engages (~13.5 mph).
      ford_launch_cap = float(np.interp(max(0.0, v_ego), [0.0, 2.5, 4.5, 6.2], [1.45, 1.75, 1.95, ACCEL_MAX]))
      accel_ceiling = min(accel_ceiling, ford_launch_cap)
    cruise_takeoff_max = accel_ceiling
    if self.max_accel_override is not None:
      accel_ceiling = min(accel_ceiling, self.max_accel_override)
    sample_now_ns = self.clock_ns() if now_ns is None else now_ns
    if len(sm['carControl'].orientationNED) == 3:
      accel_coast = get_coast_accel(sm['carControl'].orientationNED[1])
    else:
      accel_coast = ACCEL_MAX

    v_cruise_kph = min(sm['carState'].vCruise, V_CRUISE_MAX)
    v_cruise = v_cruise_kph * CV.KPH_TO_MS
    if self.dash_speed is not None:
      car_state = sm['carState']
      self.dash_speed.observe(car_state.vEgo, car_state.vEgoCluster, car_state.aEgo, standstill=car_state.standstill)
      self.dash_speed.maybe_save(sample_now_ns * 1e-9)
      if car_state.vCruise != V_CRUISE_UNSET:
        # Only the selected speed; curve, navigation and the other ceilings below stay in true speed
        v_cruise = self.dash_speed.planner_target(v_cruise)
    # The selected speed before any ceiling (on a Tesla, the dash-corrected one): the checks below that ask "is the
    # target the driver's own speed?" compare against this, so the dash correction doesn't switch them off
    selected_mps = v_cruise
    ceiling = select_cruise_ceiling(
      cruise_ceiling, driver_v_cruise_kph=sm['carState'].vCruise, driver_cruise_mps=v_cruise,
      system_long_available=self.CP.openpilotLongitudinalControl,
      long_control_active=sm['controlsState'].longControlState != LongCtrlState.off,
      selfdrive_enabled=sm['selfdriveState'].enabled, force_decel=sm['controlsState'].forceDecel,
    )
    self.last_cruise_ceiling_status = ceiling.status
    if ceiling.effective_mps is not None:
      v_cruise = ceiling.effective_mps
    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off
    profile_eligible = (self.CP.openpilotLongitudinalControl and
                        sm['selfdriveState'].enabled and not long_control_off and sm['carControl'].longActive)
    if profile_eligible:
      self.last_profile = self.profile_smoother.sample(profile_tuning, sm['selfdriveState'].personality, self.dt,
                                                       traffic_mode=traffic_mode)
    else:
      self.profile_smoother.applied = None
      self.last_profile = None

    # Reset current state when not engaged, or user is controlling the speed
    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['selfdriveState'].enabled
    # PCM cruise speed may be updated a few cycles later, check if initialized
    v_cruise_initialized = sm['carState'].vCruise != V_CRUISE_UNSET
    reset_state = reset_state or not v_cruise_initialized

    throttle_probs = sm['modelV2'].meta.disengagePredictions.gasPressProbs
    throttle_prob = throttle_probs[1] if len(throttle_probs) > 1 else 1.0
    if self.ioniq6_throttle_gate_enabled and sm['carControl'].longActive and not reset_state:
      model_ns = getattr(sm, 'logMonoTime', {}).get('modelV2', 0)
      self.allow_throttle = self.throttle_gate.step(throttle_prob if len(throttle_probs) > 1 else float('nan'),
                                                    v_ego, low_speed_mps=MIN_ALLOW_THROTTLE_SPEED, model_ns=model_ns,
                                                    now_ns=sample_now_ns,
                                                    model_valid=(getattr(sm, 'valid', {}).get('modelV2', False) is True and
                                                                 getattr(sm, 'alive', {}).get('modelV2', False) is True))
    else:
      self.throttle_gate.reset()
      self.allow_throttle = throttle_prob > NATIVE_ALLOW_THROTTLE_PROBABILITY or v_ego <= MIN_ALLOW_THROTTLE_SPEED

    if reset_state:
      self.v_desired_filter.x = v_ego
      self.output_a_target = np.clip(sm['carState'].aEgo, ACCEL_MIN, ACCEL_MAX)
      self.a_cruise = self.output_a_target

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))

    # No change cost when user is controlling the speed, or when standstill
    prev_accel_constraint = not (reset_state or sm['carState'].standstill)

    if self.CP.openpilotLongitudinalControl:
      self.mpc.set_cur_state(self.v_desired_filter.x, self.output_a_target)
    else:
      self.mpc.set_cur_state(v_ego, sm['carState'].aEgo)
    radar_unavailable = bool(getattr(self.CP, 'radarUnavailable', False))
    dial_follow = planner_dial_follow(self.CP, sm, sample_now_ns)
    profile_follow = dial_follow if dial_follow is not None else (self.last_profile.follow_seconds if self.last_profile is not None else None)
    base_follow = (profile_follow if profile_follow is not None else
                   get_T_FOLLOW(sm['selfdriveState'].personality, v_ego=v_ego, radar_unavailable=radar_unavailable))
    approach_follow = self.lead_approach.step(
      lead_approach_key, project_approach(sm, self.CP, sample_now_ns, lead_approach_key) if lead_approach_key is not None else None,
      base_follow, blocked=reset_state)
    gap_follow = self.lane_change_gap.step(
      lane_change_policy, project_lane_gap(sm, sample_now_ns) if lane_change_policy is not None else None,
      base_follow=base_follow, long_active=bool(self.CP.openpilotLongitudinalControl and sm['carControl'].longActive and
                                                not reset_state and sm['selfdriveState'].enabled and approach_follow is None))
    follow = approach_follow if approach_follow is not None else gap_follow
    selected_follow = follow if follow is not None else base_follow
    self.force_stop_plan = force_stop_provider(selected_follow) if force_stop_provider is not None else StopPlan()
    if (reset_state or not profile_eligible or self.force_stop_plan.model_ns != getattr(sm, 'logMonoTime', {}).get('modelV2') or
        sm['carState'].gasPressed or sm['carState'].brakePressed or sm['controlsState'].forceDecel):
      self.force_stop_plan = StopPlan()
    if self.force_stop_plan.speed_ceiling_mps is not None:
      v_cruise = min(v_cruise, self.force_stop_plan.speed_ceiling_mps)
    follow_scale = self.follow_jerk.sample(sm, self.CP, sample_now_ns, selected_follow, self.force_stop_plan,
                                           active=profile_eligible and not reset_state, drive_id=drive_id)
    accelerating = sm['carState'].aEgo >= 0
    smooth_accel_jerk, smooth_speed_jerk = smooth_decel_jerk_override(
      sm['selfdriveState'].personality, sm['radarState'], v_ego, selected_follow,
      has_custom_profile=self.last_profile is not None)
    weights = None
    if self.vehicle_cost_owner is not None:
      # Current mode arbitration is retained; do not recreate old one-cycle delay.
      weights = self.vehicle_cost_owner.sample(
        sm, sample_now_ns, active=profile_eligible and not reset_state, drive_id=drive_id,
        mode='blended' if sm['selfdriveState'].experimentalMode else 'acc',
        acceleration_factor=(self.last_profile.acceleration_jerk if accelerating else self.last_profile.deceleration_jerk)
        if self.last_profile is not None else (smooth_accel_jerk if smooth_accel_jerk is not None else get_jerk_factor(sm['selfdriveState'].personality)),
        speed_factor=(self.last_profile.speed_jerk if accelerating else self.last_profile.speed_decrease_jerk)
        if self.last_profile is not None else (smooth_speed_jerk if smooth_speed_jerk is not None else get_jerk_factor(sm['selfdriveState'].personality)),
        danger_factor=self.last_profile.danger_jerk if self.last_profile is not None else get_jerk_factor(sm['selfdriveState'].personality),
        stop_plan=self.force_stop_plan, follow_scale=follow_scale, prev_accel_constraint=prev_accel_constraint)
    if weights is not None:
      self.mpc.set_cost_weights(weights.stage, weights.constraints)
    else:
      self.mpc.set_weights(prev_accel_constraint, personality=sm['selfdriveState'].personality,
                           acceleration_jerk=(self.last_profile.acceleration_jerk if accelerating else self.last_profile.deceleration_jerk)
                           if self.last_profile is not None else smooth_accel_jerk,
                           speed_jerk=(self.last_profile.speed_jerk if accelerating else self.last_profile.speed_decrease_jerk)
                           if self.last_profile is not None else smooth_speed_jerk,
                           danger_jerk=self.last_profile.danger_jerk if self.last_profile is not None else None,
                           stop_jerk_scale=self.force_stop_plan.jerk_scale, acceleration_change_scale=follow_scale)
    selected_acceleration = selected_profiles.acceleration_max if profile_eligible and selected_profiles is not None else None
    acceleration_cap = self.last_profile.acceleration_max if self.last_profile is not None else None
    if selected_acceleration is not None:
      acceleration_cap = selected_acceleration
    preap_acceleration_cap = None
    if self.preap_adaptive is not None:
      preap_acceleration_cap = self.preap_adaptive.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, upper=accel_ceiling if acceleration_cap is None else min(accel_ceiling, acceleration_cap),
        follow_seconds=selected_follow, active=profile_eligible and not reset_state)
      if preap_acceleration_cap is not None:
        acceleration_cap = preap_acceleration_cap
    extra_stopped_gap_m = selected_profiles.extra_stopped_gap_m if profile_eligible and selected_profiles is not None else 0.0
    stopped_gap_trim_m = personality_stopped_gap_trim_m(
      sm['selfdriveState'].personality, radar_unavailable=radar_unavailable,
      extra_stopped_gap_m=extra_stopped_gap_m, follow_seconds=selected_follow)
    mpc_accel_max = cruise_takeoff_max if acceleration_cap is None else min(cruise_takeoff_max, acceleration_cap)
    self.mpc.update(sm['radarState'], personality=sm['selfdriveState'].personality,
                    follow_seconds=selected_follow,
                    acceleration_max=mpc_accel_max, faster_takeoffs=faster_takeoffs,
                    extra_stopped_gap_m=extra_stopped_gap_m, stopped_gap_trim_m=stopped_gap_trim_m,
                    stop_line_m=self.force_stop_plan.obstacle_m, modelV2=qualified_model_leads(sm, sample_now_ns, self.model_lead_history))

    # MPC has selected the actual follow time for this model cycle. Its solve
    # does not use the Curve cruise cap, so a provider may now evaluate the
    # filtered lead condition without reading a stale saved preference.
    if curve_provider is not None:
      try:
        selected_follow = float(self.mpc.params[0, 4])
        if not math.isfinite(selected_follow) or not 0.5 <= selected_follow <= 3.0:
          selected_follow = None
      except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
        selected_follow = None
      curve_ceiling = curve_provider(selected_follow)
    curve = select_curve_ceiling(
      curve_ceiling, model_ns=getattr(sm, 'logMonoTime', {}).get('modelV2', 0),
      driver_v_cruise_kph=sm['carState'].vCruise, effective_cruise_mps=v_cruise,
      system_long_available=self.CP.openpilotLongitudinalControl,
      long_control_active=sm['controlsState'].longControlState != LongCtrlState.off,
      car_long_active=sm['carControl'].longActive, selfdrive_enabled=sm['selfdriveState'].enabled,
      force_decel=sm['controlsState'].forceDecel, driver_override=sm['carState'].gasPressed or sm['carState'].brakePressed,
    )
    self.last_curve_ceiling_status = curve.status
    self.last_curve_ceiling_applied = False
    if curve.effective_mps is not None:
      v_cruise = curve.effective_mps
    navigation_target = (navigation_ceiling(sm, self.CP, sample_now_ns, v_cruise, slowdown_percent=self.navigation_slowdown_percent)
                         if profile_eligible else None)
    if navigation_target is not None:
      v_cruise = min(v_cruise, navigation_target)
    coast_plan = None
    if wheel_coast is not None:
      owner, wheel_params = wheel_coast
      pulse_lead = any(lead.present and (v_ego - lead.vLead > 0.5 or lead.aLeadK < -0.4 or
                                        lead.dRel < max(18.0, 2.0 * v_ego))
                       for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))
      coast_plan = owner.sample(wheel_params, self.CP, sm, now_ns=sample_now_ns, target_mps=v_cruise,
        lead_relevant=bool(pulse_lead), stop_context=bool(sm['carState'].standstill or sm['controlsState'].forceDecel or
        self.force_stop_plan.forcing or sm['modelV2'].action.shouldStop or not self.allow_throttle))
      if coast_plan.speed_ceiling_mps is not None:
        v_cruise = min(v_cruise, coast_plan.speed_ceiling_mps)
    if sm['controlsState'].forceDecel or coast_plan is not None and coast_plan.force_decel:
      v_cruise = 0.0

    self.v_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.a_solution)
    self.j_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC[:-1], self.mpc.j_solution)

    # TODO counter is only needed because radar is glitchy, remove once radar is gone
    self.fcw = self.mpc.crash_cnt > 2 and not sm['carState'].standstill
    if self.CP.carFingerprint in ('SUBARU_CROSSTREK_2025', 'SUBARU_IMPREZA_2025'):
      self.fcw = self.fcw and should_trigger_planner_fcw(sm['radarState'].leadOne, float(v_ego))
    if self.fcw:
      cloudlog.info("FCW triggered")

    # Save starting point for next iteration
    a_prev = self.output_a_target

    action_delay = self.CP.longitudinalActuatorDelay if self.action_delay_override is None else self.action_delay_override
    action_t = action_delay + DT_MDL
    output_a_target_mpc = get_accel_from_plan(self.v_desired_trajectory, self.a_desired_trajectory, CONTROL_N_T_IDX,
                                              action_t=action_t)
    # Prevent get_accel_from_plan sign-inversion artifact at stop achievement (Issue #27):
    # when v_desired_filter clamps to 0.0 while self.output_a_target is still negative (a_prev < -0.05),
    # 2*(v_target - v_now)/action_t - a_now flips strictly positive (+1.20) even when the MPC trajectory
    # stays at rest (v <= 0.08 m/s), falsely dropping output_should_stop_mpc right after achieving a stop.
    # Guard strictly on a_prev < -0.05 so gentle standstill crawl/takeoff plans from rest (a_prev >= 0,
    # Drive 3b Seg 48) are never zeroed into a standstill deadlock.
    if (a_prev < -0.05 and
        len(self.v_desired_trajectory) == len(CONTROL_N_T_IDX) and
        self.v_desired_trajectory[0] < 0.15 and
        output_a_target_mpc > 0.0 and
        float(np.interp(action_t, CONTROL_N_T_IDX, self.v_desired_trajectory)) <= 0.08 and
        float(np.interp(min(action_t + 0.5, float(CONTROL_N_T_IDX[-1])), CONTROL_N_T_IDX, self.v_desired_trajectory)) <= 0.15):
      output_a_target_mpc = 0.0
    output_should_stop_mpc = forecast_should_stop(
      self.CP, self.v_desired_trajectory, CONTROL_N_T_IDX, action_t,
      fallback=should_stop(v_ego, output_a_target_mpc, self.stop_speed))
    output_a_target_e2e = sm['modelV2'].action.desiredAcceleration
    output_should_stop_e2e = sm['modelV2'].action.shouldStop
    if (self.force_stop_plan.resume_override and not self.force_stop_plan.forcing and
        not self.force_stop_plan.should_stop and not reset_state and not self.fcw and self.allow_throttle and
        abs(v_ego) < 2.0 and v_cruise > 0.3 and self.mpc.solution_status == 0 and
        not any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))):
      output_a_target_e2e = max(output_a_target_e2e, 0.2)
      output_should_stop_e2e = False

    relevant_lead = any(braking_lead_relevant(lead, v_ego) for lead in
                        (sm['radarState'].leadOne, sm['radarState'].leadTwo))
    global_magnitude = ({'standard': 1.2, 'eco': 0.6, 'sport': 2.4}.get(global_braking_response)
                        if type(global_braking_response) is str else None)
    selected_braking = (selected_profiles.cruise_brake_magnitude
                        if profile_eligible and selected_profiles is not None else None)
    if selected_braking is not None and selected_profiles is not None:
      global_magnitude = selected_braking  # One resolved response, never multiplied or stacked.
      global_braking_response = selected_profiles.braking_style
    global_selected = (global_magnitude is not None and profile_eligible and (traffic_mode is False or selected_braking is not None) and
                       not sm['controlsState'].forceDecel and not sm['carState'].standstill and
                       not sm['carState'].brakePressed and not sm['carState'].gasPressed and
                       not relevant_lead and not self.force_stop_plan.forcing and not sm['modelV2'].action.shouldStop and
                       not output_should_stop_mpc and
                       (selected_braking is not None or self.last_profile is None or profile_tuning is None or
                        profile_tuning.cruise_brake_magnitude is None))
    global_floor = -global_magnitude if global_selected else A_CRUISE_MIN
    cruise_profile = self.last_profile
    custom_traffic_braking = (traffic_mode is True and profile_eligible and cruise_profile is not None and
                              profile_tuning is not None and profile_tuning.traffic_braking_custom is True and
                              not sm['controlsState'].forceDecel)
    if custom_traffic_braking and (sm['carState'].standstill or sm['radarState'].leadOne.present or
                                   sm['radarState'].leadTwo.present):
      cruise_profile = replace(cruise_profile, cruise_brake_magnitude=TRAFFIC_CRUISE_BRAKE_MAGNITUDE)
      self.profile_smoother.applied = cruise_profile
      self.last_profile = cruise_profile
    if global_selected and cruise_profile is not None:
      cruise_profile = replace(cruise_profile, cruise_brake_magnitude=global_magnitude)
    if sm['controlsState'].forceDecel:
      v_cruise = 0.0
      global_floor = A_FORCE_DECEL_MIN
      cruise_profile = None
    elif curve.effective_mps is not None:
      # Mild curve overspeed coasts smoothly (-0.5 m/s^2); harsher curve overspeed ramps braking up to -1.35 m/s^2.
      # When CSC is the sole binding cap (not driver lowering SET or SLC), cap curve deceleration at curve_brake_mag
      # so Sport/Aggressive global decel (2.4 m/s^2) cannot slam -2.2 m/s^2 on curves (Issue #31).
      curve_overspeed = max(0.0, v_ego - curve.effective_mps)
      curve_brake_mag = float(np.interp(curve_overspeed, [1.5, 4.5, 8.5], [abs(A_CRUISE_MIN), 0.95, 1.35]))
      csc_owns_decel = (
        ceiling.effective_mps is None and navigation_target is None and
        v_cruise == curve.effective_mps and v_ego <= v_cruise_kph * CV.KPH_TO_MS + 0.5
      )
      if csc_owns_decel:
        global_floor = -curve_brake_mag
        if cruise_profile is not None:
          cruise_profile = replace(cruise_profile, cruise_brake_magnitude=curve_brake_mag)
      else:
        global_floor = min(global_floor, -curve_brake_mag)
        if cruise_profile is not None:
          cruise_profile = replace(cruise_profile, cruise_brake_magnitude=max(cruise_profile.cruise_brake_magnitude,
                                                                              curve_brake_mag))
    if navigation_target is not None and not sm['controlsState'].forceDecel:
      # A later turn approach must remain reachable with a soft cruise profile.
      global_floor = min(global_floor, -NAVIGATION_BRAKE_MAGNITUDE)
      if cruise_profile is not None:
        cruise_profile = replace(cruise_profile, cruise_brake_magnitude=max(cruise_profile.cruise_brake_magnitude,
                                                                          NAVIGATION_BRAKE_MAGNITUDE))
    if selected_acceleration is not None and cruise_profile is not None:
      # The selected curve owns acceleration; following/jerks retain their owner.
      cruise_profile = replace(cruise_profile, acceleration_max=selected_acceleration)
    if coast_plan is not None and coast_plan.brake_floor is not None and not sm['controlsState'].forceDecel:
      global_floor = coast_plan.brake_floor
      cruise_profile = None
    if sm['controlsState'].forceDecel:
      global_floor = min(global_floor, A_FORCE_DECEL_MIN)
    if preap_acceleration_cap is not None:
      selected_acceleration = (preap_acceleration_cap if selected_acceleration is None else
                               min(selected_acceleration, preap_acceleration_cap))
    downhill_error = None
    if (self.downhill_surplus_mps > 0. and profile_eligible and not reset_state and self.allow_throttle and
        v_cruise == selected_mps and v_ego >= v_cruise >= 5. and traffic_mode is False and
        cruise_ceiling is None and curve_ceiling is None and navigation_target is None and
        (coast_plan is None or not (coast_plan.force_decel or coast_plan.pulse_coasting)) and
        (wheel_coast is None or not wheel_coast[0].conditional_stop) and
        not self.fcw and not self.force_stop_plan.forcing and not self.force_stop_plan.should_stop and
        self.force_stop_plan.approach_distance_m == 0. and not output_should_stop_mpc and not output_should_stop_e2e and
        self.mpc.solution_status == 0 and not any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))):
      cs, orientation = sm['carState'], sm['carControl'].orientationNED
      if (len(orientation) == 3 and not (cs.standstill or cs.gasPressed or cs.brakePressed) and
          current_authority(sm, self.CP, drive_id, sample_now_ns) and
          all(fresh_service(sm, name, drive_id, sample_now_ns) for name in ('radarState', 'modelV2', 'controlsState', 'deviceMotion'))):
        limit = min(v_cruise + self.downhill_surplus_mps, V_CRUISE_MAX * CV.KPH_TO_MS)
        downhill_error = downhill_speed_error(v_cruise, v_ego, cs.aEgo, orientation[1], limit=limit, delay=action_t)
        if downhill_error is not None and navigation_ceiling(
            sm, self.CP, sample_now_ns, limit + .25, slowdown_percent=self.navigation_slowdown_percent) is not None:
          downhill_error = None
    cruise_seed = self.a_cruise
    speed_step = False
    if self.CP.carFingerprint == 'TESLA_MODEL_Y':
      cs = sm['carState']
      leads = (sm['radarState'].leadOne, sm['radarState'].leadTwo)
      # No pedal hand-off preview here: under the accelerator the longitudinal controller keeps running (controlsd,
      # tesla_pedal_commands), so the planner doesn't reset and its request is already in place at the hand-off.
      manual_cruise = (
        profile_eligible and not reset_state and v_ego > MIN_ALLOW_THROTTLE_SPEED and
        cs.canValid and not cs.canTimeout and not cs.gasPressed and not cs.brakePressed and not cs.standstill and
        not sm['controlsState'].forceDecel and self.allow_throttle and not self.fcw and
        not self.force_stop_plan.forcing and not self.force_stop_plan.should_stop and
        not output_should_stop_mpc and not sm['modelV2'].action.shouldStop and
        not any(lead.present for lead in leads) and
        ceiling.effective_mps is None and curve.effective_mps is None and navigation_target is None and
        (coast_plan is None or not (coast_plan.force_decel or coast_plan.pulse_coasting or
                                    coast_plan.brake_floor is not None)) and self.mpc.solution_status == 0 and
        math.isfinite(v_cruise_kph) and 0 < v_cruise_kph < V_CRUISE_UNSET and
        v_cruise == selected_mps
      )
      if manual_cruise:
        previous = self.previous_manual_cruise_kph
        if previous is not None and abs(v_cruise_kph - previous) >= 0.5:
          self.manual_cruise_step_until_ns = sample_now_ns + MODEL_Y_SPEED_STEP_DURATION_NS
        self.previous_manual_cruise_kph = v_cruise_kph
        speed_step = sample_now_ns < self.manual_cruise_step_until_ns
      else:
        self.previous_manual_cruise_kph = None
        self.manual_cruise_step_until_ns = 0
    cs = sm['carState']
    gentle_settle = (
      self.CP.carFingerprint == 'HYUNDAI_ELANTRA_2021' and faster_takeoffs and
      profile_eligible and not reset_state and v_ego >= 10. and self.allow_throttle and
      cs.canValid and not (cs.canTimeout or cs.gasPressed or cs.brakePressed or cs.standstill) and
      not sm['selfdriveState'].experimentalMode and not sm['controlsState'].forceDecel and traffic_mode is not True and
      not any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo)) and
      not (self.fcw or self.force_stop_plan.forcing or self.force_stop_plan.should_stop or self.force_stop_plan.approach_distance_m or
           output_should_stop_mpc or output_should_stop_e2e) and self.mpc.solution_status == 0 and
      ceiling.effective_mps is None and curve.effective_mps is None and navigation_target is None and downhill_error is None and
      (coast_plan is None or not (coast_plan.force_decel or coast_plan.pulse_coasting or coast_plan.brake_floor is not None)) and
      v_cruise == selected_mps
    )
    predicted_speed = None
    if (not reset_state and v_cruise == selected_mps and
        not (ceiling.effective_mps is not None or curve.effective_mps is not None or navigation_target is not None or
             speed_step or gentle_settle or downhill_error is not None or (faster_takeoffs and v_ego < 10.) or
             cs.standstill or cs.gasPressed or cs.brakePressed or sm['controlsState'].forceDecel or
             self.force_stop_plan.forcing or self.force_stop_plan.should_stop or
             (coast_plan is not None and (coast_plan.force_decel or coast_plan.pulse_coasting)))):
      predicted_speed = self.v_desired_filter.x
    self.a_cruise = get_cruise_accel(sm['selfdriveState'].experimentalMode, v_cruise, v_ego,
                                     cruise_seed, steer_angle_without_offset, self.CP, self.dt,
                                     accel_coast, self.allow_throttle, cruise_profile,
                                     base_brake_floor=global_floor, selected_acceleration_max=selected_acceleration,
                                     faster_takeoffs=faster_takeoffs,
                                     a_target_prev=self.output_a_target,
                                     ease_slc_braking=v_cruise == ceiling.effective_mps and not relevant_lead, speed_step=speed_step,
                                     downhill_error=downhill_error, gentle_settle=gentle_settle,
                                     predicted_speed=predicted_speed,
                                     takeoff_max=cruise_takeoff_max, takeoff_bp=ford_takeoff_bp)
    if self.button_cruise is not None:
      button_target = self.button_cruise.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, target_speed=v_cruise,
        brake_floor=max(ACCEL_MIN, -cruise_profile.cruise_brake_magnitude if cruise_profile is not None else global_floor),
        speed=self.v_desired_filter.x, previous_accel=self.output_a_target, reference=self.mpc,
        blocked=bool(reset_state or not profile_eligible or not self.allow_throttle or traffic_mode is not False or self.fcw or
                     self.force_stop_plan.forcing or self.force_stop_plan.should_stop or output_should_stop_mpc or
                     sm['modelV2'].action.shouldStop or wheel_coast is not None or downhill_error is not None or
                     any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))))
      if button_target is not None:
        self.a_cruise = button_target
    cruise_should_stop = should_stop(v_ego, self.a_cruise, self.stop_speed)

    e2e_active = sm['selfdriveState'].experimentalMode
    personality = sm['selfdriveState'].personality
    relaxed = personality == log.LongitudinalPersonality.relaxed
    curve_offset = 0.0
    roll = sm['vehicleParameters'].roll
    curve_slowdown_eligible = (
      self.gentle_curve_slowdown and self.CP.openpilotLongitudinalControl and not reset_state and
      sm['selfdriveState'].enabled and sm['carControl'].longActive and not sm['controlsState'].forceDecel and
      not self.force_stop_plan.forcing and not self.force_stop_plan.should_stop and
      not (output_should_stop_mpc or output_should_stop_e2e or cruise_should_stop) and
      cs.canValid and not cs.canTimeout and not cs.gasPressed and not cs.brakePressed and math.isfinite(roll) and
      all(fresh_service(sm, name, drive_id, sample_now_ns) for name in ('modelV2', 'vehicleParameters'))
    )
    if curve_slowdown_eligible:
      vert_accel = None
      if fresh_service(sm, 'deviceMotion', drive_id, sample_now_ns):
        try:
          acc_dev = sm['deviceMotion'].accelerationDevice
          if getattr(acc_dev, 'valid', False):
            z_val = float(acc_dev.z)
            if math.isfinite(z_val):
              vert_accel = z_val
        except (AttributeError, KeyError, TypeError, ValueError):
          vert_accel = None
      self.curve_speed.observe_vertical_accel(vert_accel)
    # Track driver gas-pedal override of active curve slowdowns (Drive 41 Bookmark #3):
    # tapping gas while CSC or CurveSpeed is slowing suppresses CurveSpeed's comfort braking until
    # the curve clears (still keeping tight >=11.2 /km hairpin and EPS-saturation safety active!).
    gas_rising = bool(cs.gasPressed and not self._was_gas_pressed)
    if reset_state or not sm['carControl'].longActive or cs.brakePressed or cs.standstill or sm['controlsState'].forceDecel:
      self._curve_gas_override = False
      self._curve_override_clear_s = 0.0
    elif gas_rising and self._was_curve_slowdown_active:
      self._curve_gas_override = True
      self._curve_override_clear_s = 0.0
    if curve_slowdown_eligible:
      ctrl_st = sm['controlsState']
      des_curv = float(getattr(ctrl_st, 'desiredCurvature', 0.0))
      meas_curv = float(getattr(ctrl_st, 'curvature', 0.0))
      steer_lim = False
      if not cs.steeringPressed:
        lat_state = getattr(ctrl_st, 'lateralControlState', None)
        if lat_state is not None:
          try:
            which = lat_state.which() if callable(getattr(lat_state, 'which', None)) else None
            sub = getattr(lat_state, which, None) if which else None
            steer_lim = bool(getattr(sub, 'saturated', False))
          except (AttributeError, TypeError, ValueError):
            steer_lim = False
      if e2e_active and curve.effective_mps is None and not hard_manual_turn and not self._curve_gas_override:
        curve_offset = self.curve_speed.update(sm['modelV2'], roll)
      else:
        self.curve_speed.accel_offset = 0.0
      # Keep tight-turn & steering-limit coasting active even when CurveSpeedController has an
      # active ceiling or Experimental Mode is active (Route 2d Seg 9/10/39/44: CSC's 25 mph floor
      # or E2E optimism must never disable apex throttle-lift / EPS-shortfall coasting!).
      cruise_curve_cap = self.curve_speed.cruise_accel_cap(
        sm['modelV2'], roll, v_ego, self.a_cruise,
        desired_curvature=des_curv, measured_curvature=meas_curv,
        steer_limited=steer_lim, steering_pressed=bool(cs.steeringPressed),
        manual_turn_coast=hard_manual_turn,
        gas_override=self._curve_gas_override,
      )
      if cruise_curve_cap is not None and cruise_curve_cap < self.a_cruise:
        self.a_cruise = cruise_curve_cap
      if self._curve_gas_override:
        meas_lat = abs(meas_curv) * v_ego * v_ego if math.isfinite(meas_curv) else 0.0
        if curve.effective_mps is None and meas_lat < 1.0 and self.curve_speed.last_max_lat_demand < 1.5:
          self._curve_override_clear_s += self.dt
          if self._curve_override_clear_s >= 0.5:
            self._curve_gas_override = False
            self._curve_override_clear_s = 0.0
        else:
          self._curve_override_clear_s = 0.0
    else:
      self.curve_speed.reset()
    self._was_curve_slowdown_active = bool(
      curve.effective_mps is not None or
      self.curve_speed.accel_offset < -0.05 or
      (self.curve_speed.cruise_cap is not None and self.curve_speed.cruise_cap < -0.05)
    )
    self._was_gas_pressed = bool(cs.gasPressed)

    boost_blocked = (
      not e2e_active or not profile_eligible or reset_state or self.fcw or not self.allow_throttle or self.force_stop_plan.forcing or
      output_should_stop_mpc or output_should_stop_e2e or cruise_should_stop or self.mpc.solution_status != 0 or
      curve.effective_mps is not None or curve_offset < 0.0 or traffic_mode is None or sm['controlsState'].forceDecel or
      not cs.canValid or cs.canTimeout or cs.gasPressed or cs.brakePressed or
      not all(getattr(sm, health, {}).get(service, False)
              for health in ('alive', 'valid', 'freq_ok') for service in ('modelV2', 'carState', 'radarState'))
    )
    converge = experimental_speed_nudge is True
    convergence_blocked = converge and (self.force_stop_plan.should_stop or
                                        self.force_stop_plan.approach_distance_m > 0.0 or
                                        downhill_error is not None or
                                        (coast_plan is not None and (coast_plan.force_decel or coast_plan.pulse_coasting or
                                                                     coast_plan.brake_floor is not None)))
    encouraged_model = self.encouragement.update(
      sm, self.CP, now_ns=sample_now_ns, drive_id=drive_id, dt=self.dt, target_speed=v_cruise,
      model_accel=output_a_target_e2e, mpc_accel=output_a_target_mpc, cruise_accel=self.a_cruise,
      lateral_accel=(v_ego ** 2 * steer_angle_without_offset * CV.DEG_TO_RAD / (self.CP.steerRatio * self.CP.wheelbase)
                     if self.CP.steerRatio > 0 and self.CP.wheelbase > 0 else math.inf),
      blocked=bool(boost_blocked or convergence_blocked or
                   not (converge or traffic_mode is True) or self.personality_boost_scale == 0.0),
      scale=self.personality_boost_scale, converge=converge,
      follow_seconds=float(self.mpc.params[0, 4]) if converge else None,
      uncapped=ceiling.effective_mps is None and navigation_target is None,
      slc_limited=ceiling.effective_mps is not None and navigation_target is None)
    extra_boost_model = encouraged_model
    personality_model = output_a_target_e2e
    if boost_blocked or relaxed or traffic_mode is True or self.personality_boost_scale == 0.0 or cs.standstill or v_ego < 0.3:
      self.personality_accel_boost.reset()
    else:
      boosted_model = self.personality_accel_boost.update(sm, output_a_target_e2e, 0.0)
      scale = self.personality_boost_scale if output_a_target_e2e > 0.0 else min(self.personality_boost_scale, 1.0)
      personality_model = output_a_target_e2e + scale * (boosted_model - output_a_target_e2e)
      encouraged_model = max(personality_model, encouraged_model)
    manual_model = self.accel_boost.update(sm, output_a_target_e2e, output_a_target_mpc, self.a_cruise)
    if curve_offset < 0.0:
      # Taper E2E curve offset to 0 once E2E is already braking firmly (prevents double-stacking -0.5 on -1.5 m/s^2).
      e2e_curve_scale = float(np.interp(output_a_target_e2e, [-1.2, -0.4], [0.0, 1.0]))
      output_a_target_e2e = output_a_target_e2e + curve_offset * e2e_curve_scale
    else:
      output_a_target_e2e = max(manual_model, encouraged_model)

    # Start using regen while the model still has room in its slowing trajectory.
    if (self.bolt_regen_preview and e2e_active and profile_eligible and not reset_state and
        not self.force_stop_plan.forcing and not self.force_stop_plan.approach_distance_m and
        not (self.fcw or sm['controlsState'].forceDecel or output_should_stop_e2e or output_should_stop_mpc or cruise_should_stop) and
        bolt_pedal_regen_gear(self.CP, cs.gearShifter) and cs.canValid and
        not (cs.canTimeout or cs.standstill or cs.gasPressed or cs.brakePressed or cs.regenBraking) and
        math.isfinite(v_ego) and v_ego >= 8. and -1.7 < personality_model <= -.45 and
        all(fresh_service(sm, service, drive_id, sample_now_ns) for service in ('carState', 'modelV2'))):
      speeds = sm['modelV2'].velocity.x
      if len(speeds) == ModelConstants.IDX_N:
        preview_index = 18  # 3.2 seconds
        initial_speed, preview_speed, terminal_speed = speeds[0], speeds[preview_index], speeds[-1]
        if abs(initial_speed - v_ego) < 2. and 0. <= terminal_speed <= .35 * v_ego and terminal_speed < preview_speed < initial_speed:
          preview_accel = (preview_speed - initial_speed) / ModelConstants.T_IDXS[preview_index]
          regen_target = max(-1.7, personality_model - .4, a_prev - .7 * self.dt, preview_accel)
          output_a_target_e2e = min(output_a_target_e2e, regen_target)
    elif (not self.bolt_regen_preview and e2e_active and self.CP.openpilotLongitudinalControl and
          not reset_state and not self.force_stop_plan.forcing and not self.force_stop_plan.approach_distance_m and
          not (self.fcw or sm['controlsState'].forceDecel or output_should_stop_e2e or output_should_stop_mpc or cruise_should_stop) and
          not (sm['radarState'].leadOne.present and sm['radarState'].leadOne.radar) and
          cs.canValid and not (cs.canTimeout or cs.standstill or cs.gasPressed or cs.brakePressed) and
          math.isfinite(v_ego) and v_ego >= 8. and -2.2 < output_a_target_e2e <= -0.35 and
          all(fresh_service(sm, service, drive_id, sample_now_ns) for service in ('carState', 'modelV2'))):
      # Universal E2E full-stop braking preview (Route 2f Seg 34 red-light bookmark fix):
      # Only for lead-less stops where the 3.24 s horizon demands firm braking (<= -1.25 m/s^2 and
      # >= 0.45 m/s^2 deeper than current a_e2e), avoiding piling early braking onto conservative
      # models (e.g., Chronos) or radar-tracked lead approaches (Drive 39 Seg 35/36).
      speeds = sm['modelV2'].velocity.x
      if len(speeds) == ModelConstants.IDX_N:
        preview_index = 18  # 3.24 seconds
        initial_speed, preview_speed, terminal_speed = speeds[0], speeds[preview_index], speeds[-1]
        if (all(math.isfinite(x) for x in (initial_speed, preview_speed, terminal_speed)) and
            abs(initial_speed - v_ego) < 2.5 and 0. <= terminal_speed <= 0.25 * v_ego and
            terminal_speed < preview_speed < 0.85 * initial_speed):
          preview_accel = (preview_speed - initial_speed) / ModelConstants.T_IDXS[preview_index]
          if preview_accel <= -1.25 and preview_accel < output_a_target_e2e - 0.45:
            e2e_stop_target = max(-2.4, output_a_target_e2e - 0.55, a_prev - 1.8 * self.dt, preview_accel)
            output_a_target_e2e = min(output_a_target_e2e, e2e_stop_target)

    candidates = [(output_a_target_mpc, self.mpc.source, output_should_stop_mpc),
                  (self.a_cruise, LongitudinalPlanSource.cruise, cruise_should_stop)]
    if self.force_stop_distance_braking and self.force_stop_plan.forcing and self.force_stop_plan.obstacle_m is not None:
      if self.distance_handoff_only:
        stop_target = smooth_handoff_target(
          v_ego, sm['carState'].aEgo, self.force_stop_plan.obstacle_m, action_t, a_prev, self.dt,
          should_stop=bool(self.force_stop_plan.should_stop), fcw=bool(self.fcw),
          approach_decel=self.force_stop_plan.sign_approach_decel,
        )
      else:
        use_existing_brake = not self.ioniq6_throttle_gate_enabled and str(self.CP.carFingerprint) != 'HYUNDAI_IONIQ_5_PE'
        stop_target = distance_target(max(0.0, v_ego), sm['carState'].aEgo, self.force_stop_plan.obstacle_m, action_t,
                                      existing_brake=use_existing_brake,
                                      approach_decel=self.force_stop_plan.sign_approach_decel)
      if stop_target is not None:
        if (self.force_stop_plan.model_approach_age_s is not None and sm['selfdriveState'].experimentalMode and
            not sm['controlsState'].forceDecel and not self.fcw and
            not output_should_stop_mpc and not output_should_stop_e2e and output_a_target_e2e < 0. and not relevant_lead and
            not sm['radarState'].leadTwo.present):
          stop_target = model_approach_target(stop_target, a_prev, v_ego, sm['carState'].aEgo,
                                              self.force_stop_plan.obstacle_m, action_t,
                                              self.force_stop_plan.model_approach_age_s, self.dt)
        candidates.append((stop_target, LongitudinalPlanSource.cruise, False))
    if sm['selfdriveState'].experimentalMode:
      # Universal radar queue pull-up: when slowly closing right behind a vision+radar confirmed
      # in-lane stopped car (4.8-12 m), vision-only E2E frequently hits shouldStop at 6-10 m back while
      # radar MPC brings the car cleanly to ~3.8-4.4 m. Let radar lead0 own the gentle pull-up while
      # preserving hard E2E emergency braking (<= -1.8 m/s^2), ForceStop authority, closer leadTwo,
      # and full E2E authority once <= 4.8 m.
      radar_state = sm['radarState']
      radar_reader = radar_state.as_reader() if hasattr(radar_state, 'as_reader') else radar_state
      lead_one = radar_reader.leadOne
      lead_two = radar_reader.leadTwo
      radar_errors = getattr(radar_reader, 'radarErrors', None)
      radar_temp_unavail = bool(getattr(radar_errors, 'radarUnavailableTemporary', False)) if radar_errors is not None else False
      closer_lead_two = bool(
        lead_two.present and math.isfinite(float(lead_two.dRel)) and
        math.isfinite(float(lead_one.dRel)) and float(lead_two.dRel) < float(lead_one.dRel)
      )
      # Rolling pull-up (0.15..5.0 m/s, 4.8..12 m) keeps the car closing smoothly down to ~4 m
      # instead of stopping 8-9 m back when E2E hits shouldStop early; standstill queue-crawl release
      # (Drive 3b Seg 48) also unlocks standstill only once a wide gap opens (>= 5.8 m with lead moving
      # forward >= 0.45 m/s, or >= 7.2 m while E2E is mild > -0.35 and MPC itself commands >= 0.12 m/s^2),
      # preserving Route 38 Seg 3 standstill hold at 4.8-5.5 m (zero ABS brake pumping).
      lead_d_f = float(lead_one.dRel) if (lead_one.present and math.isfinite(float(lead_one.dRel))) else float('nan')
      lead_v_f = float(lead_one.vLead) if (lead_one.present and math.isfinite(float(lead_one.vLead))) else float('nan')
      rolling_pullup_ok = (
        not cs.standstill and
        0.15 <= v_ego < 5.0 and
        4.8 < lead_d_f < 12.0 and
        lead_v_f < 1.0 and
        output_a_target_e2e > -1.8
      )
      standstill_queue_crawl_ok = (
        cs.standstill and
        output_a_target_mpc >= 0.12 and
        not output_should_stop_mpc and
        (
          (5.8 <= lead_d_f < 14.0 and 0.45 <= lead_v_f < 4.0 and output_a_target_e2e > -0.5) or
          (7.2 <= lead_d_f < 14.0 and lead_v_f < 1.0 and output_a_target_e2e > -0.35)
        )
      )
      radar_queue_pullup = (
        self.CP.openpilotLongitudinalControl and
        not getattr(self.CP, 'radarUnavailable', False) and
        not radar_temp_unavail and
        self.mpc.solution_status == 0 and
        self.mpc.source == LongitudinalPlanSource.lead0 and
        not self.fcw and
        not self.force_stop_plan.manual_hold and
        not self.force_stop_plan.forcing and
        not self.force_stop_plan.should_stop and
        lead_one.present and lead_one.radar and
        math.isfinite(float(lead_one.modelProb)) and float(lead_one.modelProb) >= 0.5 and
        math.isfinite(lead_d_f) and math.isfinite(lead_v_f) and math.isfinite(float(lead_one.yRel)) and
        not closer_lead_two and
        abs(float(lead_one.yRel)) < 1.3 and
        (rolling_pullup_ok or standstill_queue_crawl_ok)
      )
      if not radar_queue_pullup:
        # Radar-confirmed moving-lead personality headway floor (Drive 39 Chronos fix):
        # Behind a healthy radar+vision fused in-lane moving lead on a straight road whose model
        # horizon extends well PAST the lead car (proving no red light / stop sign / obstacle between
        # ego and the lead), smoothly blend overly-conservative E2E acceleration up toward
        # min(output_a_target_mpc, self.a_cruise) once headway exceeds 1.10x selected T_FOLLOW gap.
        # Radar MPC and cruise still strictly cap output_a_target for full collision & speed safety.
        e2e_candidate_accel = output_a_target_e2e
        radar_any_err = (bool(any(radar_errors.to_dict().values()))
                         if (radar_errors is not None and hasattr(radar_errors, 'to_dict')) else radar_temp_unavail)
        model_reader = sm['modelV2'].as_reader() if hasattr(sm['modelV2'], 'as_reader') else sm['modelV2']
        pos_x = model_reader.position.x
        yaw_z = model_reader.orientationRate.z
        model_horizon_m = float(pos_x[-1]) if len(pos_x) > 0 and math.isfinite(float(pos_x[-1])) else 0.0
        future_straight = (
          len(yaw_z) >= 21 and
          all(math.isfinite(float(yaw_z[i])) and abs(float(yaw_z[i])) * max(v_ego, 1.0) < 1.0 for i in range(21))
        )
        # Note: openpilot's radard populates leadTwo with the SAME radar track as leadOne
        # (d2 == d1) whenever only a single car is ahead. Only veto for a distinct closer cut-in
        # lead (d2 < d1 - 0.5), matching radar_queue_pullup's closer_lead_two semantics.
        closer_lead_two_cutin = bool(
          lead_two.present and math.isfinite(float(lead_two.dRel)) and
          math.isfinite(float(lead_one.dRel)) and float(lead_two.dRel) < float(lead_one.dRel) - 0.5
        )
        lead_y_limit = (
          min(3.0, max(1.75, 0.04 * float(lead_one.dRel)))
          if (lead_one.present and math.isfinite(float(lead_one.dRel)) and
              math.isfinite(float(lead_one.modelProb)) and float(lead_one.modelProb) >= 0.85)
          else 1.75
        )
        a_lat_cur = (abs(v_ego ** 2 * steer_angle_without_offset * CV.DEG_TO_RAD / (self.CP.steerRatio * self.CP.wheelbase))
                     if self.CP.steerRatio > 0 and self.CP.wheelbase > 0 and math.isfinite(steer_angle_without_offset) else math.inf)
        if (self.CP.openpilotLongitudinalControl and
            not getattr(self.CP, 'radarUnavailable', False) and
            not radar_any_err and
            not relaxed and traffic_mode is False and
            not reset_state and self.mpc.solution_status == 0 and
            not self.fcw and not sm['controlsState'].forceDecel and
            not self.force_stop_plan.manual_hold and
            not self.force_stop_plan.forcing and
            not self.force_stop_plan.should_stop and
            self.force_stop_plan.approach_distance_m == 0.0 and
            not output_should_stop_e2e and not output_should_stop_mpc and not cruise_should_stop and
            curve.effective_mps is None and curve_offset >= 0.0 and
            not blinker_active and not manual_turn_active and
            cs.canValid and not cs.canTimeout and not cs.standstill and not cs.gasPressed and not cs.brakePressed and
            v_ego >= 4.5 and a_lat_cur < 1.0 and future_straight and
            lead_one.present and lead_one.radar and
            math.isfinite(float(lead_one.modelProb)) and float(lead_one.modelProb) >= 0.5 and
            math.isfinite(float(lead_one.dRel)) and math.isfinite(float(lead_one.vLead)) and math.isfinite(float(lead_one.yRel)) and
            not closer_lead_two_cutin and
            float(lead_one.dRel) <= 125.0 and
            float(lead_one.vLead) >= 3.0 and
            v_ego - float(lead_one.vLead) <= 3.5 and
            abs(float(lead_one.yRel)) <= lead_y_limit and
            output_a_target_e2e > -1.8 and
            model_horizon_m > float(lead_one.dRel) + max(20.0, 1.2 * v_ego)):
          follow_s = float(self.mpc.params[0, 4])
          if math.isfinite(follow_s) and 0.5 <= follow_s <= 2.5:
            v_lead_f = max(0.0, float(lead_one.vLead))
            closing_margin = max(0.0, (v_ego ** 2 - v_lead_f ** 2) / 4.0)
            desired_gap = STOP_DISTANCE + v_ego * follow_s + closing_margin
            gap_ratio = float(lead_one.dRel) / max(desired_gap, 1.0)
            if gap_ratio > 1.05:
              radar_cap = min(output_a_target_mpc, self.a_cruise)
              if not self.allow_throttle:
                radar_cap = min(radar_cap, 0.0)
              # Cap positive lift when raw E2E is mildly negative and slew-limit upward transitions
              # (1.4 m/s^3) so fresh radar lock never steps -0.19 -> +1.31 m/s^2 in 50 ms (Drive 3b Seg 38).
              if output_a_target_e2e < -0.05:
                radar_cap = min(radar_cap, 0.65)
              if radar_cap > output_a_target_e2e:
                blend = float(np.interp(gap_ratio, [1.05, 1.25], [0.0, 1.0]))
                target_lifted = output_a_target_e2e + blend * (radar_cap - output_a_target_e2e)
                slew_max = max(a_prev, output_a_target_e2e) + 1.4 * self.dt
                e2e_candidate_accel = min(target_lifted, slew_max)
        candidates.append((e2e_candidate_accel, LongitudinalPlanSource.e2e, output_should_stop_e2e))

    mpc_source = self.mpc.source
    output_a_target, self.mpc.source, _ = min(candidates, key=lambda c: c[0])
    extra_boost_ceiling = min(extra_boost_model, output_a_target)
    without_extra_boost = max(manual_model, personality_model)
    # A curve candidate alone cannot own driver feedback. Lead/e2e braking and
    # an equal or lower SLC ceiling retain their own attribution.
    self.last_curve_ceiling_applied = (curve.effective_mps is not None and self.a_cruise < output_a_target_mpc and
                                      (not sm['selfdriveState'].experimentalMode or self.a_cruise < output_a_target_e2e))
    self.output_should_stop = self.force_stop_plan.should_stop or any(should_stop for _, _, should_stop in candidates)
    feathered_lead = feather_mild_lead_decel(
      output_a_target, a_prev, radar_state=sm['radarState'], mpc_source=self.mpc.source,
      v_ego=v_ego, follow_seconds=float(self.mpc.params[0, 4]), accel_coast=accel_coast,
      dt=self.dt, active=bool(profile_eligible and not reset_state and not sm['controlsState'].forceDecel and
                              not sm['carState'].gasPressed and not sm['carState'].brakePressed and
                              self.mpc.solution_status == 0),
      stopping=self.output_should_stop, force_stop=self.force_stop_plan.forcing, fcw=self.fcw)
    if feathered_lead > output_a_target:
      non_lead_floor = min((c[0] for c in candidates if c[1] not in (LongitudinalPlanSource.lead0, LongitudinalPlanSource.lead1)),
                           default=feathered_lead)
      output_a_target = min(feathered_lead, non_lead_floor)
    # Hard manual turn zero-brake coast (Drive 39 Seg 6/11): when the driver manually takes over a
    # tight turn (>= 35 deg below 40 mph) with zero stop/FCW/emergency-obstacle hazards, glide off
    # the gas to -0.10 m/s^2 coast (smoothly releasing prior turn-entry braking at 4.5 m/s^3) instead
    # of slamming curve/E2E brakes mid-turn. Radar MPC (output_a_target_mpc) still strictly caps
    # output_a_target so any slower/stopped lead car ahead retains 100% full braking authority.
    if (hard_manual_turn and self.CP.openpilotLongitudinalControl and not reset_state and
        self.mpc.solution_status == 0 and not self.fcw and not sm['controlsState'].forceDecel and
        not self.force_stop_plan.manual_hold and not self.force_stop_plan.forcing and
        not self.force_stop_plan.should_stop and not self.output_should_stop and
        output_a_target_e2e > -3.0):
      turn_pos_x = sm['modelV2'].position.x
      turn_horizon_ok = (
        not len(turn_pos_x) or not math.isfinite(float(turn_pos_x[-1])) or float(turn_pos_x[-1]) >= 12.0
      )
      if turn_horizon_ok:
        turn_coast_target = min(float(output_a_target_mpc), -0.10)
        if output_a_target < turn_coast_target:
          output_a_target = min(turn_coast_target, a_prev + 4.5 * self.dt)
        elif output_a_target > -0.10:
          output_a_target = -0.10
    # Finish committed stop-line stops cleanly to 0.0 mph instead of creeping past at 2-3 mph,
    # slewed smoothly at 1.5 m/s^3 so final-4 m entry never injects an abrupt hydraulic brake step.
    if (self.force_stop_plan.forcing and self.output_should_stop and not reset_state and not self.fcw and
        0.05 < v_ego < 1.5 and self.force_stop_plan.tracked_distance_m <= 4.0 and
        not any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))):
      crawl_cmd = max(-0.90, min(a_prev, 0.0) - 1.5 * self.dt)
      output_a_target = min(output_a_target, crawl_cmd)
    if conditional_handoff is None:
      self.experimental_release.reset()
    else:
      mpc_lead_index = {LongitudinalPlanSource.lead0: 0, LongitudinalPlanSource.lead1: 1}.get(mpc_source)
      release_cap = self.experimental_release.step(
        conditional_handoff, project_release(sm, self.CP, sample_now_ns, lead_index=mpc_lead_index,
                                             conditional_handoff=conditional_handoff),
        previous_target=a_prev, target=output_a_target, follow_seconds=float(self.mpc.params[0, 4]),
        blocked=bool(reset_state or self.output_should_stop or self.fcw))
      if release_cap is not None:
        output_a_target = min(output_a_target, release_cap)
    output_a_target = adjust_lead_behavior(
      target=output_a_target, sm=sm, cp=self.CP, now_ns=sample_now_ns, key=conditional_handoff,
      follow_seconds=float(self.mpc.params[0, 4]), mpc_target=output_a_target_mpc,
      cruise_target=self.a_cruise, model_target=output_a_target_e2e, stopping=self.output_should_stop,
      force_stop=self.force_stop_plan.forcing, traffic_mode=traffic_mode, accel_min=ACCEL_MIN,
      stopped_gap_trim_m=stopped_gap_trim_m)
    if faster_lead_takeoff:
      # Dom takeoff bypasses the standstill cruise slew, never its final bounds.
      takeoff_max = accel_ceiling if sm['selfdriveState'].experimentalMode else get_max_accel(
        v_ego, faster_takeoffs, takeoff_max=accel_ceiling, takeoff_bp=ford_takeoff_bp)
      if selected_acceleration is not None and not sm['selfdriveState'].experimentalMode:
        takeoff_max = selected_acceleration
      if cruise_profile is not None:
        takeoff_max = min(takeoff_max, cruise_profile.acceleration_max)
      if selected_acceleration is not None:
        takeoff_max = min(takeoff_max, selected_acceleration)
      a_total_max = np.interp(v_ego, _TAKEOFF_TOTAL_BP, _TAKEOFF_TOTAL_MAX) if faster_takeoffs else np.interp(v_ego, _A_TOTAL_MAX_BP, _A_TOTAL_MAX_V)
      a_y = v_ego ** 2 * steer_angle_without_offset * CV.DEG_TO_RAD / (self.CP.steerRatio * self.CP.wheelbase)
      takeoff_max = min(takeoff_max, math.sqrt(max(a_total_max ** 2 - a_y ** 2, 0.)), max(0., v_cruise - v_ego))
      takeoff_frame = project_takeoff(
        sm, self.CP, now_ns=sample_now_ns, drive_id=takeoff_drive_id, stop_plan=self.force_stop_plan,
        acceleration_max=takeoff_max, mpc_accel=output_a_target_mpc, follow_seconds=float(self.mpc.params[0, 4]),
        blocked=bool(reset_state or self.fcw or not self.allow_throttle or traffic_mode is not False or curve_offset < 0.0 or
                     low_speed_turn_signal or manual_turn_active or self.mpc.solution_status != 0))
      output_a_target, self.output_should_stop = self.lead_takeoff.step(
        True, takeoff_frame, output_a_target, self.output_should_stop)
    else:
      self.lead_takeoff.reset()
    if self.vehicle_far_follow is not None:
      output_a_target = self.vehicle_far_follow.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, active=profile_eligible and not reset_state,
        target=float(output_a_target), previous_target=float(a_prev), follow_seconds=float(self.mpc.params[0, 4]),
        blocked=bool(self.output_should_stop or self.fcw or self.force_stop_plan.forcing or
                     self.force_stop_plan.approach_distance_m > 0 or self.mpc.solution_status != 0))
    if self.vision_stop_buffer is not None:
      output_a_target, self.output_should_stop = self.vision_stop_buffer.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, target=float(output_a_target),
        stopping=self.output_should_stop, accel_min=ACCEL_MIN,
        active=profile_eligible and not reset_state and self.mpc.solution_status == 0)
    if preap_acceleration_cap is not None:
      output_a_target = min(output_a_target, preap_acceleration_cap)
    if self.traffic_coast is not None:
      output_a_target = self.traffic_coast.update(
        float(output_a_target),
        active=bool(traffic_mode is True and profile_eligible and not reset_state and not self.fcw and not self.output_should_stop and
                    not self.force_stop_plan.forcing and not self.force_stop_plan.should_stop and
                    self.force_stop_plan.approach_distance_m == 0. and not sm['controlsState'].forceDecel and
                    not cs.gasPressed and not cs.brakePressed and not cs.standstill and self.mpc.solution_status == 0 and
                    curve_offset == 0. and not sm['modelV2'].action.shouldStop),
        leads=tuple((bool(lead.present), float(lead.dRel), float(lead.vLead), float(lead.aLeadK))
                    for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo)),
        v_ego=float(v_ego), mpc_target=float(output_a_target_mpc),
        model_target=float(output_a_target_e2e) if sm['selfdriveState'].experimentalMode else None,
        cruise_target=float(self.a_cruise))
    if self.ford_stop_approach is not None:
      output_a_target, self.output_should_stop = self.ford_stop_approach.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, target=float(output_a_target),
        stopping=self.output_should_stop, accel_min=ACCEL_MIN, active=profile_eligible and not reset_state)
    output_a_target, self.output_should_stop = self.close_stopped_lead_guard.update(
      sm['radarState'], v_ego, float(output_a_target), self.output_should_stop,
      active=bool(self.CP.openpilotLongitudinalControl and not reset_state and
                  not sm['carState'].gasPressed and not sm['carState'].brakePressed),
      dt=self.dt,
    )
    if model_y_no_lead_takeoff and not reset_state and not self.output_should_stop and abs(v_ego) <= MIN_ALLOW_THROTTLE_SPEED:
      # Cruise can be preloaded while CEM holds the brakes. Ramp from the published target when it releases.
      output_a_target = min(output_a_target, max(0., a_prev) + J_CRUISE_VALS[0] * self.dt)
    self.output_a_target = np.clip(output_a_target, ACCEL_MIN, 0. if downhill_error is not None else accel_ceiling)

    self.extra_boost_mps2 = 0.
    if (converge and traffic_mode is False and not boost_blocked and not self.output_should_stop and self.output_a_target > 0.):
      self.extra_boost_mps2 = max(0., min(self.output_a_target, extra_boost_ceiling) - without_extra_boost)

    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.output_a_target + a_prev) / 2.0

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    plan_send.valid = sm.all_checks(NATIVE_PLAN_INPUTS)

    longitudinalPlan = plan_send.longitudinalPlan
    longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    longitudinalPlan.processingDelay = (plan_send.logMonoTime - sm.logMonoTime['modelV2']) / 1e9
    longitudinalPlan.solverExecutionTime = self.mpc.solve_time

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.present
    longitudinalPlan.longitudinalPlanSource = self.mpc.source
    longitudinalPlan.fcw = self.fcw

    longitudinalPlan.aTarget = float(self.output_a_target)
    longitudinalPlan.accelBoost = float(self.accel_boost.total_boost)
    longitudinalPlan.shouldStop = bool(self.output_should_stop)
    longitudinalPlan.allowBrake = True
    longitudinalPlan.allowThrottle = bool(self.allow_throttle)

    companion = messaging.new_message('starpilotLongitudinalPlan')
    companion.logMonoTime = plan_send.logMonoTime
    companion.valid = bool(plan_send.valid and 0 < self.plan_drive_id < longitudinalPlan.modelMonoTime <= plan_send.logMonoTime)
    hold = companion.starpilotLongitudinalPlan
    hold.version = 1
    hold.sourcePlanMonoTime = plan_send.logMonoTime
    hold.modelMonoTime = longitudinalPlan.modelMonoTime
    hold.driveStartMonoTime = self.plan_drive_id
    hold.forceStopHolding = bool(self.force_stop_plan.manual_hold)
    hold.forceStopBraking = bool(self.force_stop_distance_braking and self.force_stop_plan.forcing and
                                self.force_stop_plan.should_stop)
    hold.forceStopEpisodeMonoTime = self.force_stop_plan.episode_ns
    hold.departureAlertKind, hold.departureAlertMonoTime = self.departure_notifications.sample(sm, self.CP, self)
    hold.extraBoostMps2 = float(self.extra_boost_mps2)
    pm.send('longitudinalPlan', plan_send)
    pm.send('starpilotLongitudinalPlan', companion)

