#!/usr/bin/env python3
import json
import math
import importlib
import os
import time
from numbers import Number

from openpilot.cereal import log
from opendbc.car.structs import car
import openpilot.cereal.messaging as messaging
from openpilot.common.constants import CV
from openpilot.common.hardware import HARDWARE
from openpilot.common.params import Params
from openpilot.common.realtime import config_realtime_process, DT_CTRL, Priority, Ratekeeper, set_core_affinity
from openpilot.selfdrive.controls.lib.cycle_timing import ControlCycleTiming, PUBLISH_PHASES
from openpilot.common.swaglog import cloudlog

from opendbc.car.car_helpers import interfaces
from opendbc.car.honda.values import CAR as HONDA_CAR, accord_angle_steer_ratio
from opendbc.car.hyundai.values import CAR as HYUNDAI_CAR, HyundaiFlags
from opendbc.car.toyota import radar_filter
from opendbc.car.toyota.values import CAR as TOYOTA_CAR, ToyotaFlags
from opendbc.car.subaru.values import CAR as SUBARU_CAR, FROGGER_ANGLE_SIBLINGS
from opendbc.car.tesla.values import TeslaSafetyFlags
from opendbc.car.vehicle_model import VehicleModel
from opendbc.car.volvo.values import CAR as VOLVO_CAR, volvo_c1_stock_acc_owns_cruise
from openpilot.selfdrive.controls.lib.drive_helpers import clip_curvature
from openpilot.selfdrive.controls.lib.highway_correction_gain import HighwayCorrectionGain, read_gain
from openpilot.selfdrive.controls.lib.latcontrol import LatControl
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.selfdrive.controls.lib.lateral_controller_factory import create_lateral_controller
from openpilot.selfdrive.controls.lib.longcontrol import LongControl
from openpilot.selfdrive.controls.lib.volvo_resume_shadow import RESUME_ASSIST_ENABLED, ResumeAssistFlag, VolvoResumeShadow
from openpilot.selfdrive.controls.lib.volvo_pullaway_shadow import GreenResumeFile, StopSignGuard, VolvoPullawayShadow, driver_attentive
from openpilot.selfdrive.controls.lib.volvo_stop_shadow import VolvoStopShadow
from openpilot.selfdrive.controls.lib import volvo_stop_sign_shadow as ss2s
from openpilot.selfdrive.controls.lib import volvo_stop_braking, volvo_signals
from openpilot.starpilot.model_geometry import standstill_clear_horizon
from openpilot.selfdrive.modeld.constants import LAT_SMOOTH_SECONDS, ModelConstants
from openpilot.selfdrive.locationd.helpers import CalibratedAttitude, PoseCalibrator
from openpilot.starpilot.car.hyundai.lateral_fault import LateralFaultLatch
from openpilot.starpilot.feature_runtime import enabled as feature_enabled
from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences
from openpilot.starpilot.lateral.pause import LateralPause, read_settings as read_lateral_pause
from openpilot.starpilot.lateral.model_turn_assist import (
  CURVATURE_HOLD_CONFIRM_MIN,
  ModelTurnAssist,
  limit_curvature_to_plan,
  update_twitch_guard,
)
from openpilot.starpilot.lateral.turn_unlock import TurnUnlock
from openpilot.starpilot.lateral.turn_initiation_preferences import TurnInitiationPreference
from openpilot.starpilot.aol.runtime import (
  current_axis,
  current_native,
  ordinary_lateral_requested,
  ordinary_axis_acknowledged,
  refresh_expired_lateral_snapshot,
)
from openpilot.starpilot.aol.transition_diagnostic import TransitionDiagnostic
from openpilot.starpilot.aol.vehicle import policy_for as axis_policy_for, ordinary_axis_request_allowed, allow_lateral_onset
from openpilot.starpilot.lateral.lane_centering import (
  LaneCenteringController,
  LaneCenteringInput,
  LaneCenteringRequest,
  LaneCenteringResult,
)
from openpilot.starpilot.car.toyota.prius_path import reconcile_prius_path
from openpilot.starpilot.lateral.lane_feedback import feedback_message
from openpilot.starpilot.lateral.lane_clearance import current_delay, interface_dimensions
from openpilot.starpilot.lateral.lane_change_preferences import LiveLaneChangePolicy
from openpilot.starpilot.lateral.lane_change_smoothing import LaneChangeSmoother, limit_rate
from openpilot.starpilot.lateral.auto_lane_change import paired_clocks_ns
from openpilot.starpilot.lateral.lane_runtime import LaneCenteringHost, runtime_supported as lane_runtime_supported
from openpilot.starpilot.lateral.live_preferences import LiveSteeringPreferences
from openpilot.starpilot.lateral.torque_runtime import TorqueHost, runtime_enabled as torque_runtime_enabled
from openpilot.starpilot.feature_capabilities import lateral_supported
from openpilot.starpilot.lateral.controller_selection import ControllerMode, learning_allowed, read_selection
from openpilot.starpilot.lateral.gain_runtime import create_gain_owner
from openpilot.starpilot.flm.global_runtime import GlobalRuntime
from openpilot.starpilot.flm.evidence_hooks import control_message
from openpilot.starpilot.flm.application_wire import write_application
from openpilot.starpilot.longitudinal.inputs import LongitudinalInputs
from openpilot.starpilot.longitudinal.output_max import final_output

State = log.SelfdriveState.OpenpilotState
LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection
LongitudinalPlanSource = log.LongitudinalPlan.LongitudinalPlanSource
LEAD_PLAN_SOURCES = (LongitudinalPlanSource.lead0, LongitudinalPlanSource.lead1, LongitudinalPlanSource.lead2)

SUBARU_2025_LINE_CARS = FROGGER_ANGLE_SIBLINGS | {SUBARU_CAR.SUBARU_LEGACY_2025}
ACTUATOR_FIELDS = tuple(car.CarControl.Actuators.schema.fields.keys())


def _update_subaru_line_visibility(prev_vis: bool | None, timer: float, prob: float | bool, dt: float) -> tuple[bool, float]:
  """Apply confidence hysteresis and asymmetric debounce to Subaru dash lane line visibility."""
  val = (1.0 if prob else 0.0) if isinstance(prob, bool) else float(prob)
  if prev_vis is None:
    return val >= 0.55, 0.0
  if prev_vis:
    if val < 0.40:
      timer += max(0.0, dt)
      if timer >= 0.25 - 1e-6:
        return False, 0.0
      return True, timer
    return True, 0.0
  if val >= 0.55:
    timer += max(0.0, dt)
    if timer >= 1.0 - 1e-6:
      return True, 0.0
    return False, timer
  return False, 0.0


TESLA_PEDAL_HANDOFF_NS = 30_000_000


def tesla_pedal_long_active(pedal_commands: bool, enabled: bool, long_active: bool, gas_pressed: bool, brake_pressed: bool,
                            selfdrive_enabled: bool, events, was_active: bool = False) -> bool:
  """Only a gas override may carry a longitudinal request under the pedal."""
  if not (pedal_commands and enabled and not long_active and (gas_pressed or was_active) and not brake_pressed and
          selfdrive_enabled):
    return False
  overrides = []
  for event in events:
    if event.userDisable or event.softDisable or event.immediateDisable:
      return False
    if event.overrideLongitudinal:
      overrides.append(event.name)
  return bool(overrides) and all(name == 'gasPressedOverride' for name in overrides)


def tesla_pedal_sources_current(sm, now_ns: int) -> bool:
  limits = (('carState', TESLA_PEDAL_HANDOFF_NS), ('selfdriveState', 150_000_000),
            ('longitudinalPlan', 150_000_000), ('onroadEvents', 1_500_000_000))
  return all(sm.seen[name] and sm.valid[name] and sm.alive[name] and
             0 < sm.logMonoTime[name] <= now_ns <= sm.logMonoTime[name] + age for name, age in limits)


def _ioniq6_highway_damping(cp, mode: ControllerMode) -> bool:
  return (cp.carFingerprint == HYUNDAI_CAR.HYUNDAI_IONIQ_6 and mode == ControllerMode.STARPILOT and
          cp.openpilotLongitudinalControl and not cp.pcmCruise and cp.steerControlType == car.CarParams.SteerControlType.torque and
          bool(cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG))


class Controls:
  def __init__(self, *, predict_lane_clearance: bool = False) -> None:
    if type(predict_lane_clearance) is not bool:
      raise TypeError("Invalid lane-clearance selection")
    self.params = Params()
    cloudlog.info("controlsd is waiting for CarParams")
    self.CP = messaging.log_from_bytes(self.params.get("CarParams", block=True), car.CarParams)
    cloudlog.info("controlsd got CarParams")
    from openpilot.starpilot.car.subaru.smoothing import read_frozen

    self.subaru_smoothing = read_frozen(self.CP, self.params)
    from openpilot.starpilot.car.volkswagen.model_smoothing import ControlSmoothing
    self.volkswagen_smoothing = ControlSmoothing(self.CP)
    from openpilot.starpilot.car.hyundai.model_smoothing import seconds as kona_smoothing
    from openpilot.starpilot.car.gm.model_smoothing import seconds as bolt_smoothing
    self.kona_smoothing = kona_smoothing(self.CP)
    self.bolt_smoothing = bolt_smoothing(self.CP)

    self.CI = interfaces[self.CP.carFingerprint](self.CP)
    self.hyundai_lateral_fault = LateralFaultLatch(self.CP.carFingerprint)
    self.lateral_controller_selection = read_selection(self.params, self.CP)
    self.vehicle_startup_preferences = VehicleStartupPreferences.read(self.params, enabled=self.params.get_bool("OpenpilotEnabledToggle"))
    manual_effects, manual_status = self._configure_manual_tune()
    self.aol_replay = feature_enabled(self.params, self.CP, 'aol', os.environ)
    self.aol_transition_diagnostic = TransitionDiagnostic() if self.aol_replay and self.CP.brand == 'gm' else None
    self.ordinary_axis_ack_required = axis_policy_for(self.CP).ordinary_axis_ack_required
    # Model 3, Y and X keep the longitudinal request going under the accelerator (see state_control). Pre-AP has its
    # own panda mode, and HW1 uses the Tesla mode's HW1 hooks, which still block it, so both are left out.
    self.tesla_pedal_commands = bool(self.CP.brand == 'tesla' and self.CP.openpilotLongitudinalControl and
                                     any(c.safetyModel == car.CarParams.SafetyModel.tesla and
                                         not c.safetyParam & TeslaSafetyFlags.HW1 for c in self.CP.safetyConfigs))
    self.tesla_pedal_last_gas_ns = 0
    self.longitudinal_inputs = LongitudinalInputs(self.CP, self.params, lambda: self.sm)
    from opendbc.car.hyundai.software_cruise import selected as software_cruise_selected
    self.hyundai_software_cruise = software_cruise_selected(self.CP)
    # Volvo V40 stop-and-go Resume (see volvo_resume_shadow.py). The radar lead is optional: the shadow only logs
    # and requests a Resume when it is there.
    volvo_v40 = self.CP.carFingerprint == VOLVO_CAR.VOLVO_V40 and self.CP.pcmCruise
    self.volvo_v40 = volvo_v40
    self.volvo_stop_decel = volvo_stop_braking.StopDecel()
    self.volvo_signals = volvo_signals.SignalLocator()
    self.volvo_resume_shadow = VolvoResumeShadow() if volvo_v40 else None
    from opendbc.car.volvo.values import CarControllerParams as VolvoCCP
    self.volvo_resume_assist_flag = ResumeAssistFlag(VolvoCCP.C1_RESUME_ASSIST_FLAG,
                                                     alpha_long=volvo_v40 and self.CP.openpilotLongitudinalControl)
    self.volvo_full_stop_flag = ResumeAssistFlag(VolvoCCP.C1_OP_FULLSTOP_FLAG, alpha_long=volvo_v40 and self.CP.openpilotLongitudinalControl)
    # Step 5 shadow (see volvo_stop_shadow.py): where the model would stop for a light or a sign, logged only
    self.volvo_stop_shadow = VolvoStopShadow() if volvo_v40 else None
    # Green-light pull-away shadow (see volvo_pullaway_shadow.py): when an automatic pull-away would go, logged only
    self.volvo_pullaway_shadow = VolvoPullawayShadow() if volvo_v40 else None
    # Green-light virtual Resume (C1_GREEN_RESUME_FLAG: Alpha Longitudinal core, handoff 0.61): the shadow's planner_would_go with nothing blocking
    # and no lead becomes Resume Assist's Resume request; the car side sends it only in the pull-away's PREP
    self.volvo_green_resume_flag = ResumeAssistFlag(VolvoCCP.C1_GREEN_RESUME_FLAG, alpha_long=volvo_v40 and self.CP.openpilotLongitudinalControl)
    self.volvo_green_resume_file = GreenResumeFile(VolvoCCP.C1_GREEN_RESUME_FILE)
    self.volvo_green_sign_guard = StopSignGuard()
    # Stop-sign 2 s auto-resume shadow (volvo_stop_sign_shadow.py, C1_SS2S_FLAG): logs only, nothing is sent
    self.volvo_ss2s = ss2s.StopSign2sShadow() if volvo_v40 else None
    self.volvo_ss2s_flag = ResumeAssistFlag(VolvoCCP.C1_SS2S_FLAG)
    self.volvo_ss2s_actuate_flag = ResumeAssistFlag(VolvoCCP.C1_SS2S_ACTUATE_FLAG)
    self.volvo_ss2s_status = ss2s.StatusFile(VolvoCCP.C1_PA_STATUS_FILE)
    self.volvo_ss2s_t = None  # the last cycle, for the odometer
    self.volvo_ss2s_odo = 0.  # m driven this drive
    self.volvo_ss2s_sign = None  # (time, odometer) of the last stop-sign sighting
    self.volvo_ss2s_cem_t = None  # the last time OP's stop signal (cem_stop or Force Stop) was on

    services = [
      'lateralDelay',
      'vehicleParameters',
      'lateralTorqueParameters',
      'modelV2',
      'selfdriveState',
      'extrinsicsCalibration',
      'deviceMotion',
      'longitudinalPlan',
      'lateralManeuverPlan',
      'carState',
      'carOutput',
      'driverMonitoringState',
      'onroadEvents',
      'driverAssistance',
    ] + (['aolAxisState', 'aolSafetyWire'] if self.aol_replay or self.ordinary_axis_ack_required else [])
    optional = list(
      dict.fromkeys(
        self.longitudinal_inputs.optional_services + ['starpilotCarState', 'deviceState', 'autoSteeringLearning', 'starpilotSteeringTracking', 'pandaStates'] +
        (['radarState', 'slcState', 'starpilotLongitudinalPlan', 'gpsLocationExternal', 'radarTracks', 'slcVisionObservation']
         if volvo_v40 else [])
      )
    )
    if optional:
      ignore = set(optional)
      self.sm = messaging.SubMaster(services + optional, poll='selfdriveState', ignore_alive=ignore, ignore_valid=ignore, ignore_avg_freq=ignore)
    else:
      self.sm = messaging.SubMaster(services, poll='selfdriveState')
    self.pm = messaging.PubMaster(['carControl', 'controlsState', 'starpilotLateralState'])

    self.steer_limited_by_safety = False
    self.curvature = 0.0
    self.desired_curvature = 0.0
    self.model_turn_assist = ModelTurnAssist()
    self.turn_unlock = TurnUnlock()
    self.turn_initiation_preferences = TurnInitiationPreference(self.params)
    self.subaru_twitch_guard_armed = False
    self.aol_enabled_setting = True
    self.lateral_off = False
    self._aol_left_line_vis: bool | None = None
    self._aol_left_line_timer: float = 0.0
    self._aol_right_line_vis: bool | None = None
    self._aol_right_line_timer: float = 0.0
    self._subaru_aol_last_read_ns = 0
    self._prev_cruise_available = False
    self._prev_aol_enabled: bool | None = None
    self._prev_lkas_button_pressed = False
    if self.CP.carFingerprint in SUBARU_2025_LINE_CARS:
      self._refresh_subaru_aol_setting(0, force=True)
    camry_highway_damping = (self.CP.carFingerprint == TOYOTA_CAR.TOYOTA_CAMRY and bool(self.CP.flags & ToyotaFlags.HYBRID) and
                             self.CP.openpilotLongitudinalControl and radar_filter.configured(self.CP) and
                             self.lateral_controller_selection.mode == ControllerMode.STARPILOT)
    self.lane_centering_controller = LaneCenteringController(
      body=interface_dimensions(self.CI, self.CP) if predict_lane_clearance else None,
      body_required=predict_lane_clearance,
      damp_centered_highway=camry_highway_damping or _ioniq6_highway_damping(self.CP, self.lateral_controller_selection.mode),
    )
    self.highway_correction_gain = HighwayCorrectionGain()
    self.highway_smoothing_supported = lateral_supported(self.CP)
    self.live_steering_preferences = (
      LiveSteeringPreferences(self.params, self.CP) if self.highway_smoothing_supported and os.getenv("REPLAY") != "1" else None)
    preferences = self.live_steering_preferences
    self.highway_gain = 1.0
    if self.highway_smoothing_supported:
      self.highway_gain = preferences.current.highway_gain if preferences is not None else read_gain(self.params, self.CP)
    self.lateral_pause = (LateralPause(preferences.current.pause) if preferences is not None else
                          LateralPause(read_lateral_pause(self.params), self.params))
    self.lane_change_preferences = LiveLaneChangePolicy(
      self.params, now_ns=0 if os.getenv('REPLAY') == '1' else time.monotonic_ns(),
      settings_reader=(lambda: preferences.current.lane_change) if preferences is not None else None)
    self.lane_change_policy = self.lane_change_preferences.applied
    self.lane_change_smoother = LaneChangeSmoother()
    self.lane_centering_host = LaneCenteringHost(
      self.params, settings_reader=(lambda: preferences.current.lane_centering) if preferences is not None else None,
    ) if lane_runtime_supported(self.CP) else None
    self.torque_host = (
      TorqueHost(self.params, self.CP, allow_learning=(self.torque_learning_allowed if self.lateral_controller_selection.policy is not None else None))
      if torque_runtime_enabled(self.CP, self.params)
      else None
    )
    self.last_lane_centering_result: LaneCenteringResult | None = None
    self.lane_centering_applied = 0.0
    self.lane_centering_inactive_reason = 'inactive'

    self.pose_calibrator = PoseCalibrator()
    self.crosstrek_grade = None
    if self.CP.carFingerprint == SUBARU_CAR.SUBARU_CROSSTREK_2018 and self.CP.openpilotLongitudinalControl:
      from openpilot.starpilot.car.subaru.crosstrek_grade import CrosstrekGrade
      self.crosstrek_grade = CrosstrekGrade(DT_CTRL)
    self.calibrated_pose: CalibratedAttitude | None = None

    from openpilot.starpilot.longitudinal.developer_tuning import read_tuning
    self.LoC = LongControl(self.CP, startup_preferences=self.vehicle_startup_preferences,
                           developer_tuning=read_tuning(self.params, self.CP))
    self.VM = VehicleModel(self.CP)
    self.LaC: LatControl
    self.LaC = create_lateral_controller(
      self.CP, self.CI, DT_CTRL, mode=self.lateral_controller_selection.mode, turn_assist=self.vehicle_startup_preferences.turn_assist
    )
    self.lateral_gain_owner = create_gain_owner(self.params, self.CP, self.LaC)
    if isinstance(self.LaC, LatControlTorque):
      # Only the actual startup owner reads configuration; replay clones stay pure.
      if manual_effects is not None and (manual_effects.profile.context[1] != str(self.LaC.controller_mode) or
                                         not manual_effects.compatible(self.CP, self.CI, self.LaC, self.params)):
        manual_effects, manual_status = None, 'context_changed'
      self.LaC.manual_flm_effects, self.LaC.manual_flm_status = manual_effects, manual_status
      cloudlog.info(
        {
          "event": "torque controller selected",
          "controller": self.LaC.controller_mode.value,
          "source": self.lateral_controller_selection.source,
          "vehicle": self.CP.carFingerprint,
          "policy": self.LaC.controller_policy,
          "automaticLearning": self.torque_learning_allowed,
          "startupParameterSource": "vehicle",
          "manualCoordinateStatus": self.LaC.manual_flm_status,
          "startupTorque": {
            "factor": self.LaC.torque_params.latAccelFactor,
            "offset": self.LaC.torque_params.latAccelOffset,
            "friction": self.LaC.torque_params.friction,
          },
          "startupPidGain": [list(row) for row in self.LaC.pid._k_p],
          "startupPidLimits": [self.LaC.pid.neg_limit, self.LaC.pid.pos_limit],
        }
      )

    from openpilot.starpilot.flm.live_trial_store import load_confirmed_history
    from openpilot.starpilot.lateral.learning_preferences import read_preference

    preference = read_preference(self.params, self.CP)
    _, self.route_flm_status = self._configure_route_tune(manual_status)
    self.global_learning = (
      GlobalRuntime(self.CP, self.CI, self.LaC, confirmed_live_history=load_confirmed_history(self.params))
      if preference.valid and preference.enabled else None
    )
    # Load optional capture and live-trial code before the first control command.
    # Engagement must not compile/import replay and feedback modules in the loop.
    if self.global_learning is not None and self.global_learning.descriptor is not None:
      try:
        for module in ('controller_replay', 'physical_input_observation', 'feedback_wire', 'live_trial_wire', 'live_tracking_response', 'route_recording'):
          importlib.import_module('openpilot.starpilot.flm.' + module)
      except Exception:
        self._discard_global_learning()

    from openpilot.starpilot.lateral.controller_selection import model_turn_assist_supported

    assist_enabled = self.vehicle_startup_preferences.turn_assist and model_turn_assist_supported(self.CP)
    self.turn_assist_enabled = lambda: assist_enabled

  def _refresh_subaru_aol_setting(self, now_ns: int, *, force: bool = False) -> None:
    if not force and (now_ns - self._subaru_aol_last_read_ns) < 500_000_000:
      return
    self._subaru_aol_last_read_ns = now_ns
    self.aol_enabled_setting = self.params.get_bool("AlwaysOnLateral")

  def _configure_route_tune(self, manual_status):
    from openpilot.starpilot.flm.offroad_runtime import configure

    owner, status = configure(self.CP, self.CI, self.LaC, self.params, manual_status=manual_status)
    self.LaC.route_flm_effects = owner
    if owner is not None and owner.scope.controller_domain == 'torque_pid':
      from openpilot.starpilot.flm.pid_stages import PidObservation

      self.LaC.route_flm_observation = PidObservation()
    # Route configuration is separate from live admission/ACK/lease history.
    # A configured route map cannot be overlaid with a concurrent live trial.
    return owner, status

  def _configure_manual_tune(self):
    manual_effects, manual_status = None, 'not_configured'
    if self.CP.lateralTuning.which() == 'torque' and str(self.CP.steerControlType) == 'torque':
      from openpilot.starpilot.flm.manual_coordinates import load as load_manual_coordinates

      manual_effects, manual_status = load_manual_coordinates(self.CP, self.lateral_controller_selection.mode, self.params)
    self.torque_learning_allowed = bool(
      manual_status in ('not_configured', 'configured') and learning_allowed(self.params, self.CP, selection=self.lateral_controller_selection)
    )
    return manual_effects, manual_status

  def update(self, timeout: int = 15):
    self.sm.update(timeout)
    if self.sm.updated["extrinsicsCalibration"]:
      self.pose_calibrator.feed_extrinsics_calibration(self.sm['extrinsicsCalibration'])
    if self.sm.updated["deviceMotion"]:
      self.calibrated_pose = self.pose_calibrator.calibrated_attitude(self.sm['deviceMotion'])

  def refresh_lane_change_policy(self, carstate, model_v2, now_ns):
    self.lane_change_policy = self.lane_change_preferences.sample(
      now_ns, signaling=bool(carstate.leftBlinker or carstate.rightBlinker), maneuver_active=model_v2.meta.laneChangeState != LaneChangeState.off
    )
    return self.lane_change_policy

  def _discard_global_learning(self):
    route = getattr(self.LaC, 'route_flm_effects', None)
    if route is not None:
      route.admitted_ns = 0
      route.frame_allowed = False
    automatic = getattr(self, 'global_learning', None)
    self.global_learning = None
    if automatic is not None:
      try:
        automatic._neutral('optional_metadata_failed')
      except Exception:
        pass  # Hooks are detached below even if optional cleanup failed.
      # These are optional metadata fields on the real GlobalRuntime object.
      automatic.outcome = automatic.frame = automatic.profile = automatic.validation = None
      automatic.eligible = False
    # Detach only optional hooks. Native gains/PID/filter state and every core
    # controller/authority gate remain owned by their existing callers.
    for name in ('automatic_flm_stages', 'automatic_flm_centre', 'automatic_flm_observation', 'automatic_flm_adapter'):
      self.LaC.__dict__.pop(name, None)

  def _crosstrek_longitudinal_output(self, accel, CS, plan, active, now_ns):
    if (grade := self.crosstrek_grade) is None:
      return accel
    limits = (self.LoC.pid.neg_limit, self.LoC.pid.pos_limit)
    return grade.apply(
      accel, limits, CS, plan, self.sm, self.calibrated_pose, self.pose_calibrator.calib_valid, now_ns,
      active=active and self.LoC.long_control_state == car.CarControl.Actuators.LongControlState.pid,
    )

  def state_control(self, *, lane_centering: LaneCenteringRequest | None = None):
    cycle_timing = getattr(self, 'control_cycle_timing', None)
    if cycle_timing is not None:
      cycle_timing.start()
    diagnostic_observer = getattr(self, 'aol_transition_diagnostic', None)
    diagnostic_entry = diagnostic_gate = diagnostic_native = None
    diagnostic_reason = ''
    diagnostic_initial_lateral = diagnostic_onset = True
    lateral_inputs_refreshed = False
    replay = os.getenv('REPLAY') == '1'
    late_gm_refresh = False
    refresh_combined_long = False
    if self.aol_replay and not replay and getattr(self, 'aol_previous_lateral_active', False):
      refresh_now_ns = time.monotonic_ns()
      if diagnostic_observer is not None:
        diagnostic_entry = diagnostic_observer.capture(self.sm, refresh_now_ns)
      late_gm_refresh = self.CP.brand == 'gm'
      if not late_gm_refresh:
        lateral_inputs_refreshed = refresh_expired_lateral_snapshot(self.sm, now_ns=refresh_now_ns)
    if (
      self.lane_centering_host is not None and not replay and self.lane_centering_host.inputs_need_refresh(self.sm, now_ns=time.monotonic_ns())
    ):
      self.update(0)
    CS = self.sm['carState']
    self.flm_native_witness = None
    if self.lateral_gain_owner is not None:
      self.lateral_gain_owner.refresh()

    # Update VehicleModel
    lp = self.sm['vehicleParameters']
    x = max(lp.stiffnessFactor, 0.1)
    sr = max(lp.steerRatio, 0.1)
    torque_extension = getattr(self.LaC, 'starpilot_extension', None)
    if torque_extension is not None:
      sr = torque_extension.vehicle_model_ratio(sr, CS.vEgo)
    if self.CP.carFingerprint == HONDA_CAR.HONDA_ACCORD and self.CP.steerControlType == car.CarParams.SteerControlType.angle:
      # angle-loop EPS: the variable-ratio rack map at the measured angle replaces the learner
      sr = accord_angle_steer_ratio(CS.steeringAngleDeg - lp.angleOffsetDeg)
    self.VM.update_params(x, sr)

    steer_angle_without_offset = math.radians(CS.steeringAngleDeg - lp.angleOffsetDeg)
    self.curvature = -self.VM.calc_curvature(steer_angle_without_offset, CS.vEgo, lp.roll)

    # Update Torque Params
    if isinstance(self.LaC, LatControlTorque) and self.torque_host is None and self.torque_learning_allowed:
      torque_params = self.sm['lateralTorqueParameters']
      if self.sm.all_checks(['lateralTorqueParameters']) and torque_params.useParams:
        from openpilot.starpilot.flm.native_baseline import apply_native_refinement

        apply_native_refinement(
          self.LaC,
          self.CP,
          self.sm,
          now_ns=int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns(),
          apply=lambda: self.LaC.update_torque_parameters(
            torque_params.latAccelFactorFiltered, torque_params.latAccelOffsetFiltered, torque_params.frictionCoefficientFiltered
          ),
        )

    long_plan = self.sm['longitudinalPlan']
    model_v2 = self.sm['modelV2']

    CC = car.CarControl.new_message()
    CC.enabled = self.sm['selfdriveState'].enabled

    # Check which actuators can be enabled
    standstill = abs(CS.vEgo) <= max(self.CP.minSteerSpeed, 0.3) or CS.standstill
    lateral_requested = self.sm['selfdriveState'].enabled and self.sm['selfdriveState'].active
    CC.latActive = ordinary_lateral_requested(self.sm['selfdriveState'].active, CS, self.CP)
    CC.longActive = CC.enabled and not any(e.overrideLongitudinal for e in self.sm['onroadEvents']) and self.CP.openpilotLongitudinalControl
    CC.longActive = self.longitudinal_inputs.qualify_active(CC.longActive)
    if self.aol_replay:
      now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
      if late_gm_refresh:
        # Use the authority check's clock sample: a proof can expire after the
        # earlier preparation/qualification work, even when it was fresh on entry.
        previous_axis = self.sm['aolAxisState']
        refresh_combined_long = bool(CC.longActive and previous_axis.longitudinalActive and previous_axis.desiredLongitudinal)
        lateral_inputs_refreshed = refresh_expired_lateral_snapshot(self.sm, now_ns=now_ns, allow_combined=True)
        if lateral_inputs_refreshed:
          CS = self.sm['carState']
          CC.enabled = self.sm['selfdriveState'].enabled
          standstill = abs(CS.vEgo) <= max(self.CP.minSteerSpeed, 0.3) or CS.standstill
          steer_angle_without_offset = math.radians(CS.steeringAngleDeg - lp.angleOffsetDeg)
          self.curvature = -self.VM.calc_curvature(steer_angle_without_offset, CS.vEgo, lp.roll)
          now_ns = time.monotonic_ns()
      axis = current_axis(self.sm, now_ns=now_ns)
      native = current_native(self.sm, self.CP, now_ns=now_ns, axis_session_id=str(axis.sessionId) if axis is not None else None)
      self.flm_native_witness = native
      acknowledged = axis is not None and native is not None and axis.nativeAcknowledged
      lateral_requested = bool(axis.desiredLateral) if axis is not None else None
      CC.latActive = bool(
        acknowledged
        and axis.lateralActive
        and bool(axis.desiredLateral) == bool(native.requestedLateral)
        and native.lateralAllowed
        and not CS.steerFaultTemporary
        and not CS.steerFaultPermanent
        and (not standstill or self.CP.steerAtStandstill)
      )
      CC.longActive = bool(
        acknowledged
        and axis.longitudinalActive
        and bool(axis.desiredLongitudinal) == bool(native.requestedLongitudinal)
        and native.longitudinalAllowed
        and self.CP.openpilotLongitudinalControl
        and not any(e.overrideLongitudinal for e in self.sm['onroadEvents'])
      )

      if diagnostic_entry is not None and diagnostic_observer is not None:
        diagnostic_gate = diagnostic_observer.capture(self.sm, now_ns)
        diagnostic_native = native
        diagnostic_initial_lateral = bool(CC.latActive)
        if not diagnostic_initial_lateral:
          diagnostic_reason = 'lateral_gate'

    elif getattr(self, 'ordinary_axis_ack_required', False):
      now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
      CC.latActive = bool(
        CC.latActive
        and CS.canValid
        and not CS.canTimeout
        and ordinary_axis_request_allowed(self.CP, CS)
        and ordinary_axis_acknowledged(self.sm, self.CP, now_ns=now_ns, on_validated_native=lambda native: setattr(self, 'flm_native_witness', native))
      )

    if lateral_inputs_refreshed:
      # Fresh receipts can continue a requested GM LONG axis. A LAT-only refresh
      # cannot start LONG, and a newly received physical veto still wins.
      CC.latActive = bool(CC.latActive and CS.canValid and not CS.canTimeout)
      CC.longActive = bool(refresh_combined_long and CC.enabled and CC.longActive and CS.canValid and not CS.canTimeout)

    fault_latch = getattr(self, 'hyundai_lateral_fault', None)
    if fault_latch is not None:
      latched = fault_latch.update(requested=lateral_requested, temporary_fault=bool(CS.steerFaultTemporary), cruise_enabled=bool(CS.cruiseState.enabled))
      CC.latActive = bool(CC.latActive and not latched)

    CC.latActive = allow_lateral_onset(
      self.CP,
      requested=bool(CC.latActive),
      normal_enabled=bool(CC.enabled),
      steering_pressed=bool(CS.steeringPressed),
      previous_active=bool(getattr(self, 'aol_previous_lateral_active', False)),
    )

    if diagnostic_entry is not None:
      diagnostic_onset = bool(CC.latActive)

    pause_now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
    preferences = getattr(self, "live_steering_preferences", None)
    if preferences is not None:
      self.lateral_pause.apply_settings(preferences.current.pause)
    else:
      self.lateral_pause.refresh(pause_now_ns)
    pause_allowed = True
    if self.lateral_pause.settings.speed_mps > 0:
      device = self.sm['deviceState']
      device_ns = int(self.sm.logMonoTime['deviceState'])
      pause_drive = (
        int(device.startedMonoTime)
        if (
          self.sm.seen['deviceState']
          and self.sm.alive['deviceState']
          and self.sm.valid['deviceState']
          and device.started
          and 0 < int(device.startedMonoTime) < device_ns <= pause_now_ns
          and pause_now_ns - device_ns <= 2_000_000_000
        )
        else 0
      )
      pause_source = int(self.sm.logMonoTime['carState']) if (self.sm.seen['carState'] and self.sm.alive['carState'] and self.sm.valid['carState']) else 0
      pause_allowed = self.lateral_pause.allowed(CS, now_ns=pause_now_ns, source_ns=pause_source, drive_id=pause_drive)

    CC.latActive = bool(CC.latActive and pause_allowed)

    torque_host = self.torque_host
    if torque_host is not None:
      # The optional source must not keep an active torque request through lost car state.
      CC.latActive = bool(CC.latActive and CS.canValid and not CS.canTimeout)
      now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
      tune = torque_host.sample(self.sm, now_ns=now_ns, lat_active=bool(CC.latActive))
      from openpilot.starpilot.flm.native_baseline import apply_native_refinement
      from openpilot.starpilot.lateral.torque_tuning import TorqueSource

      native_applied = bool(
        self.torque_learning_allowed
        and tune.source == TorqueSource.LEARNED
        and torque_host.settings.user_factor is None
        and torque_host.settings.user_friction is None
        and apply_native_refinement(self.LaC, self.CP, self.sm, now_ns=now_ns, host=True, apply=lambda: torque_host.apply(self.LaC, tune))
      )
      if not native_applied:
        torque_host.apply(self.LaC, tune)
      if not CC.latActive:
        self.LaC.pid.reset()

    if cycle_timing is not None:
      cycle_timing.mark()
    legacy_2025 = self.CP.carFingerprint in SUBARU_2025_LINE_CARS
    if legacy_2025:
      mode_now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
      self._refresh_subaru_aol_setting(mode_now_ns)
      aol = bool(self.aol_enabled_setting)
      raw_lkas_pressed = any(be.type == car.CarState.ButtonEvent.Type.lkas and be.pressed for be in CS.buttonEvents)
      if not CS.cruiseState.available:
        self._prev_lkas_button_pressed = False
      lkas_pressed = raw_lkas_pressed and not self._prev_lkas_button_pressed
      self._prev_lkas_button_pressed = raw_lkas_pressed
      if not CS.cruiseState.available:
        self.lateral_off = not aol
      else:
        entered_mode = (not self._prev_cruise_available) or (aol != self._prev_aol_enabled)
        if entered_mode:
          self.lateral_off = not aol
        elif lkas_pressed and aol:
          self.lateral_off = not self.lateral_off
      self._prev_cruise_available = bool(CS.cruiseState.available)
      self._prev_aol_enabled = aol
    else:
      self.lateral_off = False

    if legacy_2025 and ((self.aol_enabled_setting and self.lateral_off) or (not self.aol_enabled_setting and not CC.enabled)):
      CC.latActive = False

    actuators = CC.actuators
    actuators.longControlState = self.LoC.long_control_state

    # Enable blinkers while lane changing
    model_meta = model_v2.meta
    lane_change_state = model_meta.laneChangeState
    lane_change_active = lane_change_state != LaneChangeState.off
    if lane_change_active:
      CC.leftBlinker = model_meta.laneChangeDirection == LaneChangeDirection.left
      CC.rightBlinker = model_meta.laneChangeDirection == LaneChangeDirection.right

    if not CC.latActive:
      self.LaC.reset()
    software_cruise_active = False
    if getattr(self, "hyundai_software_cruise", False):
      from openpilot.starpilot.car.hyundai.redneck_cruise import current, ready
      now_ns = int(self.sm.logMonoTime["carState"]) if replay else time.monotonic_ns()
      software_cruise_active = (ready(CS, CC) and self.sm["selfdriveState"].active and
                                current(self.sm, "longitudinalPlan", now_ns) and
                                math.isfinite(long_plan.aTarget) and
                                not any(e.overrideLongitudinal for e in self.sm["onroadEvents"]))
    tesla_pedal_long = False
    if getattr(self, 'tesla_pedal_commands', False):
      pedal_now = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
      last_gas = self.tesla_pedal_last_gas_ns
      tesla_pedal_long = bool(tesla_pedal_sources_current(self.sm, pedal_now) and CS.canValid and not CS.canTimeout and
        CS.cruiseState.enabled and not CS.accFaulted and CS.gearShifter == car.CarState.GearShifter.drive and
        math.isfinite(long_plan.aTarget) and tesla_pedal_long_active(
          True, CC.enabled, CC.longActive, CS.gasPressed, CS.brakePressed, self.sm['selfdriveState'].enabled,
          self.sm['onroadEvents'], was_active=0 < last_gas <= pedal_now <= last_gas + TESLA_PEDAL_HANDOFF_NS))
      if not tesla_pedal_long:
        self.tesla_pedal_last_gas_ns = 0
      elif CS.gasPressed:
        self.tesla_pedal_last_gas_ns = int(self.sm.logMonoTime['carState'])
    if not (CC.longActive or software_cruise_active or tesla_pedal_long):
      self.LoC.reset()

    # accel PID loop
    publish_takeoff_state = getattr(self.LoC, 'takeoff_starting', False)
    longitudinal_context = self.longitudinal_inputs.context(CC.longActive)
    v_ego = CS.vEgo
    pid_accel_limits = self.CI.get_pid_accel_limits(
      self.CP, v_ego, CS.vCruise * CV.KPH_TO_MS, faster_takeoffs=longitudinal_context.faster_takeoffs)
    if self.CP.brand == 'tesla':
      from opendbc.car.tesla.preap.pedal_profile import accel_limits as preap_pedal_limits
      pid_accel_limits = preap_pedal_limits(self.CP, v_ego, getattr(self.sm['selfdriveState'].personality, 'raw', 1), pid_accel_limits)
    longitudinal_output = self.LoC.update(
      CC.longActive or software_cruise_active or tesla_pedal_long, CS, long_plan.aTarget, long_plan.shouldStop, pid_accel_limits,
      context=longitudinal_context, freeze_integrator=tesla_pedal_long
    )
    if getattr(self, 'crosstrek_grade', None) is not None:
      longitudinal_output = self._crosstrek_longitudinal_output(
        longitudinal_output, CS, long_plan, CC.longActive, pause_now_ns,
      )
    actuators.accel = final_output(longitudinal_output)
    if self.longitudinal_inputs.publish_state or publish_takeoff_state:
      # Publish the selected launch state to the vehicle controller in this same frame.
      actuators.longControlState = self.LoC.long_control_state

    if cycle_timing is not None:
      cycle_timing.mark()
    # Steering PID loop and lateral MPC
    model_action = model_v2.action
    model_checks_ok = self.sm.all_checks(['modelV2'])
    # Reset desired curvature to current to avoid violating the limits on engage
    if self.sm.valid['lateralManeuverPlan']:
      new_desired_curvature = self.sm['lateralManeuverPlan'].desiredCurvature if CC.latActive else self.curvature
    else:
      new_desired_curvature = model_action.desiredCurvature if CC.latActive else self.curvature
      if (CC.latActive and self.CP.carFingerprint == TOYOTA_CAR.TOYOTA_PRIUS_TSS2 and
          self.lateral_controller_selection.mode == ControllerMode.STARPILOT and model_checks_ok and
          CS.canValid and not (CS.canTimeout or CS.steeringPressed or CS.steeringDisengage or CS.steerFaultTemporary or
                               CS.steerFaultPermanent or CS.leftBlinker or CS.rightBlinker or CS.brakePressed)):
        new_desired_curvature = reconcile_prius_path(model_v2, new_desired_curvature, v_ego)
    assist = self.turn_assist_enabled()
    lane_policy_now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
    self.refresh_lane_change_policy(CS, model_v2, lane_policy_now_ns)
    direction = int(CS.rightBlinker) - int(CS.leftBlinker)
    turn_valid = bool(CS.canValid and not CS.canTimeout and self.sm.all_checks(['carState']) and
                      not CS.steerFaultTemporary and not CS.steerFaultPermanent and
                      CS.gearShifter in (car.CarState.GearShifter.drive, car.CarState.GearShifter.low))
    if not turn_valid:
      self.turn_unlock.reset()
    if direction != self.turn_unlock.direction:
      self.model_turn_assist.reset_turn()
    unlocked = self.turn_unlock.sample(CS, valid=turn_valid,
      driver_confirmed=bool(direction and not CS.standstill and CS.steeringPressed and
                            CS.steeringTorque * direction < 0 and self.curvature * direction > CURVATURE_HOLD_CONFIRM_MIN),
      lateral_active=CC.latActive, curvature=self.curvature)
    automatic_turn = self.turn_initiation_preferences.sample(lane_policy_now_ns,
      signaling=bool(CS.leftBlinker or CS.rightBlinker), maneuver_active=lane_change_active)
    turn_ready = self.turn_unlock.permits(unlocked=unlocked or self.turn_unlock.slow_turn, automatic=automatic_turn,
      lateral_ready=CC.latActive and not CS.steeringPressed and self.sm.all_checks(['modelV2', 'longitudinalPlan']),
      stopping=model_action.shouldStop or long_plan.shouldStop, driver_braking=CS.brakePressed,
      blindspot=CS.leftBlindspot if direction < 0 else CS.rightBlindspot)
    rolling = math.isfinite(v_ego) and v_ego > max(0.1 * CV.MPH_TO_MS, self.CP.minSteerSpeed)
    assist_ready = (
      assist
      and model_checks_ok
      and CC.latActive
      and not CS.steerFaultTemporary
      and not CS.steerFaultPermanent
      and CS.gearShifter in (car.CarState.GearShifter.drive, car.CarState.GearShifter.low)
    )
    turn_admitted = turn_ready and unlocked
    if self.turn_unlock.departure and (not assist or self.turn_unlock.rolling_turn):
      new_desired_curvature = self.turn_unlock.departure_curvature(
        CS, model_v2, new_desired_curvature,
        admitted=bool(turn_admitted and automatic_turn and self.vehicle_startup_preferences.turn_assist and
                      rolling and not self.sm.valid['lateralManeuverPlan']))
    # Keep the dedicated crawl hold separate from the shared rolling ramp.
    turn_admitted = turn_admitted and not self.turn_unlock.rolling_turn
    if self.turn_unlock.slow_turn or self.turn_unlock.resume_count:
      new_desired_curvature = self.turn_unlock.resume_curvature(
        CS, model_v2, new_desired_curvature,
        admitted=bool(turn_ready and automatic_turn and self.vehicle_startup_preferences.turn_assist and
                      rolling and not self.sm.valid['lateralManeuverPlan'] and not (assist and turn_admitted) and
                      new_desired_curvature == model_action.desiredCurvature))
    if assist_ready and rolling and not CS.standstill:
      self.model_turn_assist.curvature = self.curvature
      self.model_turn_assist.twitch_guard_armed = update_twitch_guard(self.model_turn_assist.twitch_guard_armed, v_ego, CS.standstill)
      new_desired_curvature = self.model_turn_assist.update(CS, model_v2, CC, new_desired_curvature,
                                                           turn_admitted=turn_admitted, anticipate=automatic_turn)
    elif assist_ready:
      self.model_turn_assist.curvature = self.curvature
      new_desired_curvature = self.model_turn_assist.update_stopped(CS, new_desired_curvature)
      self.model_turn_assist.twitch_guard_armed = update_twitch_guard(self.model_turn_assist.twitch_guard_armed, v_ego, CS.standstill)
    elif getattr(self, 'model_turn_assist', None) is not None:
      self.model_turn_assist.reset()
      self.model_turn_assist.twitch_guard_armed = update_twitch_guard(False, v_ego, CS.standstill)
    if not assist_ready and legacy_2025:
      subaru_gear_ok = CS.gearShifter in (car.CarState.GearShifter.drive, car.CarState.GearShifter.low, car.CarState.GearShifter.manumatic)
      if model_checks_ok and not CS.steerFaultTemporary and not CS.steerFaultPermanent and subaru_gear_ok:
        self.subaru_twitch_guard_armed = update_twitch_guard(self.subaru_twitch_guard_armed, v_ego, CS.standstill)
        if CC.latActive and not CS.leftBlinker and not CS.rightBlinker and self.subaru_twitch_guard_armed:
          new_desired_curvature = limit_curvature_to_plan(model_v2, new_desired_curvature, v_ego, min_reach=4.0)
      else:
        self.subaru_twitch_guard_armed = update_twitch_guard(False, v_ego, CS.standstill)
    kona_tau = getattr(self, "kona_smoothing", 0.)
    from openpilot.starpilot.car.subaru.smoothing import seconds as subaru_smooth_seconds, control_maximum

    lat_delay = (self.sm["lateralDelay"].lateralDelay + LAT_SMOOTH_SECONDS + subaru_smooth_seconds(v_ego, control_maximum(self)) +
                 kona_tau + getattr(self, "bolt_smoothing", 0.))
    if getattr(self, "volkswagen_smoothing", None) is not None:
      lat_delay += self.volkswagen_smoothing.seconds(int(self.sm.logMonoTime["modelV2"]), time.monotonic_ns())
      if isinstance(self.LaC, LatControlTorque) and self.LaC.chronos_response is not None:
        self.LaC.chronos_active = (self.volkswagen_smoothing.chronos_active and not model_v2.big and
                                           model_checks_ok)

    if self.highway_smoothing_supported:
      preferences = getattr(self, "live_steering_preferences", None)
      if preferences is not None:
        self.highway_gain = preferences.current.highway_gain
      elif self.sm.frame % 100 == 0:
        self.highway_gain = read_gain(self.params, self.CP)
      predicted = None
      if model_checks_ok:
        predicted = self.highway_correction_gain.predict(model_v2)
      # before lane centering so its guard measures only its own correction against the smoothed base
      new_desired_curvature = self.highway_correction_gain.update(
        new_desired_curvature,
        v_ego,
        CC.latActive,
        self.highway_gain,
        bypass=bool(
          CS.leftBlinker
          or CS.rightBlinker
          or CS.steeringPressed
          or lane_change_active
          or self.sm.valid['lateralManeuverPlan']
        ),
        predicted=predicted,
        steering_limited=self.steer_limited_by_safety,
        actuator_delay_s=lat_delay,
      )
    lane_base_curvature = new_desired_curvature
    self.lane_centering_applied = 0.0
    self.lane_centering_inactive_reason = 'inactive'
    self.last_lane_centering_result = None
    lane_delay = None
    if lane_centering is None and self.lane_centering_host is not None:
      now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
      lane_centering = self.lane_centering_host.sample(self.sm, now_ns=now_ns, lateral_active=CC.latActive, longitudinal_active=CC.longActive)
      if lane_centering is None:
        self.lane_centering_inactive_reason = self.lane_centering_host.last_refusal
    if lane_centering is None:
      self.lane_centering_controller.reset()
    elif not isinstance(lane_centering, LaneCenteringRequest):
      self.lane_centering_controller.reset()
      self.last_lane_centering_result = LaneCenteringResult(None, 0.0, 0, "invalid_request")
    else:
      lane_now_ns = int(self.sm.logMonoTime['carState']) if replay else time.monotonic_ns()
      lane_delay = current_delay(self.sm, lane_now_ns)
      if lane_delay is not None:
        lane_delay += kona_tau
      result = self.lane_centering_controller.update(
        LaneCenteringInput(
          model=model_v2,
          model_sample_id=self.sm.logMonoTime['modelV2'],
          model_valid=model_checks_ok,
          base_curvature=new_desired_curvature,
          speed_mps=v_ego,
          mode=lane_centering.mode,
          lateral_active=CC.latActive,
          settings=lane_centering.settings,
          elapsed_seconds=lane_centering.elapsed_seconds,
          turn_signal_active=bool(CS.leftBlinker or CS.rightBlinker),
          driver_override=bool(CS.steeringPressed),
          time_discontinuity=lane_centering.time_discontinuity,
          measured_curvature=self.curvature,
          lateral_delay_s=lane_delay,
        )
      )
      self.last_lane_centering_result = result
      if result.candidate_curvature is not None:
        new_desired_curvature = result.candidate_curvature
    previous_curvature = self.desired_curvature
    turn_now_ns, turn_boot_ns, turn_skew_ns = paired_clocks_ns()
    intersection_turn = self.lane_change_smoother.turn_evidence.observe(
      self.sm, model_v2, model_ns=int(self.sm.logMonoTime["modelV2"]), now_ns=turn_now_ns, now_boot_ns=turn_boot_ns,
      valid=model_checks_ok, enabled=assist_ready and turn_admitted, clock_skew_ns=turn_skew_ns)
    factor = self.lane_change_smoother.factor(
      active=bool(CC.latActive and CS.canValid and not CS.canTimeout and model_checks_ok and self.lane_change_policy.enabled),
      lane_change_state=lane_change_state,
      speed=v_ego,
      minimum_speed=self.lane_change_policy.minimum_speed_mps,
      duration=self.lane_change_policy.duration_s,
      previous=previous_curvature,
      desired=new_desired_curvature,
      turn_assist=assist, intersection_turn=intersection_turn,
    )
    new_desired_curvature = limit_rate(v_ego, previous_curvature, new_desired_curvature, factor)
    accel_limit = 4.0 if self.CP.carFingerprint == HYUNDAI_CAR.HYUNDAI_I30_2026 else None
    self.desired_curvature, curvature_limited = clip_curvature(v_ego, previous_curvature, new_desired_curvature, lp.roll,
                                                               absolute_lat_accel_limit=accel_limit)
    if self.last_lane_centering_result is not None and self.last_lane_centering_result.correction != 0.0:
      baseline_curvature, _ = clip_curvature(v_ego, previous_curvature, limit_rate(v_ego, previous_curvature, lane_base_curvature, factor),
                                            lp.roll, absolute_lat_accel_limit=accel_limit)
      guarded = self.lane_centering_controller.guard_applied(model_v2, baseline_curvature, self.desired_curvature, self.curvature, v_ego, lane_delay)
      if guarded != self.desired_curvature:
        self.desired_curvature = guarded
        curvature_limited = True
      self.lane_centering_applied = self.desired_curvature - baseline_curvature
    actuators.curvature = self.desired_curvature
    if cycle_timing is not None:
      cycle_timing.mark()
    automatic = getattr(self, 'global_learning', None)
    if automatic is not None:
      try:
        automatic.prepare(
          self.sm,
          now_ns=time.monotonic_ns(),
          active=bool(CC.latActive),
          healthy=bool(
            CS.canValid
            and not CS.canTimeout
            and not CS.steerFaultTemporary
            and not CS.steerFaultPermanent
            and not CS.accFaulted
            and not CS.steeringPressed
            and not CS.brakePressed
            and not CS.regenBraking
            and not any(str(button.type) == 'cancel' for button in CS.buttonEvents)
            and not any(event.softDisable or event.immediateDisable for event in self.sm['onroadEvents'])
            and not self.sm['driverMonitoringState'].noResponseForceDecel
          ),
          controller=self.LaC,
          native_required=bool(self.aol_replay or getattr(self, 'ordinary_axis_ack_required', False)),
          native_witness=getattr(self, 'flm_native_witness', None),
        )
        automatic.begin_frame(
          CS,
          self.VM,
          lp,
          active=bool(CC.latActive),
          safety_limited=self.steer_limited_by_safety,
          desired_curvature=self.desired_curvature,
          curvature_limited=curvature_limited,
          lat_delay=lat_delay,
          raw_model_curvature=model_action.desiredCurvature,
          model_source_ns=int(self.sm.logMonoTime['modelV2']),
        )
      except Exception:
        self._discard_global_learning()
        automatic = None
    if cycle_timing is not None:
      cycle_timing.mark()
    self.LaC.turn_assist_maneuver = turn_admitted and direction * self.desired_curvature > 0.0
    steer, lateral_output, lac_log = self.LaC.update(
      CC.latActive, CS, self.VM, lp, self.steer_limited_by_safety, self.desired_curvature, curvature_limited, lat_delay
    )
    actuators.torque = float(steer)
    if self.CP.steerControlType == car.CarParams.SteerControlType.curvature:
      actuators.curvature = float(lateral_output)
    else:
      actuators.steeringAngleDeg = float(lateral_output)
    # Ensure no NaNs/Infs
    for p in ACTUATOR_FIELDS:
      attr = getattr(actuators, p)
      if not isinstance(attr, Number):
        continue

      if not math.isfinite(attr):
        cloudlog.error(f"actuators.{p} not finite {actuators.to_dict()}")
        setattr(actuators, p, 0.0)

    if automatic is not None:
      try:
        requested = (
          actuators.curvature
          if self.CP.steerControlType == car.CarParams.SteerControlType.curvature
          else actuators.steeringAngleDeg
          if self.CP.steerControlType == car.CarParams.SteerControlType.angle
          else actuators.torque
        )
        automatic.finish_frame(
          CS,
          self.VM,
          lp,
          lac_log,
          desired_curvature=self.desired_curvature,
          curvature_limited=curvature_limited,
          lat_delay=lat_delay,
          requested=requested,
          selected_command=(
            lateral_output if self.CP.steerControlType in (car.CarParams.SteerControlType.angle, car.CarParams.SteerControlType.curvature) else steer
          ),
        )
      except Exception:
        self._discard_global_learning()
    if diagnostic_entry is not None and diagnostic_observer is not None and not CC.latActive:
      try:
        if not diagnostic_reason:
          diagnostic_reason = (
            'refreshed_source_invalid'
            if lateral_inputs_refreshed and (not CS.canValid or CS.canTimeout)
            else 'lateral_fault_latch'
            if fault_latch is not None and latched
            else 'vehicle_onset_denied'
            if not diagnostic_onset
            else 'lateral_pause'
            if not pause_allowed
            else 'car_state_invalid'
          )
        diagnostic_observer.finish(
          diagnostic_entry,
          diagnostic_gate,
          now_ns=time.monotonic_ns(),
          refreshed=lateral_inputs_refreshed,
          native=diagnostic_native,
          native_header_ns=self.sm.logMonoTime['aolSafetyWire'],
          native_flags=(self.sm.seen['aolSafetyWire'], self.sm.valid['aolSafetyWire'], self.sm.alive['aolSafetyWire']),
          native_raw=self.sm['aolSafetyWire'] if diagnostic_native is None else b'',
          reason=diagnostic_reason,
          cs=CS,
          enabled=CC.enabled,
          long_active=CC.longActive,
          axis=axis,
          standstill=standstill,
          steer_at_standstill=self.CP.steerAtStandstill,
        )
      except Exception:
        diagnostic_observer.disabled = True
        diagnostic_observer.pending = None
    self.aol_previous_lateral_active = bool(CC.latActive)
    if cycle_timing is not None:
      cycle_timing.mark()
    return CC, lac_log

  def update_volvo_stop_shadow(self, CS):
    try:
      if not self.sm.all_checks(['modelV2']):
        return
      model = self.sm['modelV2']
      lead = self.sm['radarState'].leadOne if self.sm.seen['radarState'] else None
      for event in self.volvo_stop_shadow.update(time.monotonic(), float(CS.vEgo), CS.gearShifter == car.CarState.GearShifter.drive,
                                                 bool(CS.cruiseState.enabled), bool(CS.brakePressed), ModelConstants.T_IDXS,
                                                 list(model.velocity.x), list(model.position.x), bool(model.action.shouldStop),
                                                 bool(lead is not None and lead.present), float(lead.dRel if lead else 0.)):
        cloudlog.info("volvo_stop_shadow " + json.dumps(event))
    except Exception:
      # logging only: a bug here must never disturb the controls loop
      cloudlog.exception("volvo_stop_shadow failed, disabled")
      self.volvo_stop_shadow = None

  def update_volvo_pullaway_shadow(self, CS):
    try:
      name = 'starpilotLongitudinalPlan'
      fresh = self.sm.seen[name] and time.monotonic() - self.sm.recv_time[name] < 0.25
      lead = self.sm['radarState'].leadOne if self.sm.seen['radarState'] else None
      lead_present = bool(lead is not None and lead.present)
      dms = self.sm['driverMonitoringState']
      resume_pressed = any(be.type == car.CarState.ButtonEvent.Type.resumeCruise and be.pressed for be in CS.buttonEvents)
      for event in self.volvo_pullaway_shadow.update(time.monotonic(), bool(CS.standstill and CS.cruiseState.enabled),
                                                     bool(fresh and self.sm[name].departureAlertKind == 1), lead_present,
                                                     float(lead.dRel) if lead_present else 0., bool(CS.brakePressed),
                                                     bool(CS.gasPressed), driver_attentive(dms), resume_pressed,
                                                     bool(CS.cruiseState.enabled),
                                                     model_stop=bool(self.sm.seen['modelV2'] and self.sm['modelV2'].action.shouldStop),
                                                     planner_stop=bool(self.sm.seen['longitudinalPlan'] and
                                                                       self.sm['longitudinalPlan'].shouldStop)):
        event['radar'] = bool(lead_present and lead.radar)
        cloudlog.info("volvo_pullaway_shadow " + json.dumps(event))
    except Exception:
      # logging only: a bug here must never disturb the controls loop
      cloudlog.exception("volvo_pullaway_shadow failed, disabled")
      self.volvo_pullaway_shadow = None

  def update_volvo_stop_sign_guard(self, CS):
    """Every cycle, before Resume Assist and the green light read it (fail-closed: no valid stop-sign vision = blocks)."""
    try:
      now = time.monotonic()
      if self.sm.updated['slcVisionObservation']:
        signs = self.sm['slcVisionObservation'].vision.stopSigns
        self.volvo_green_sign_guard.update(now, float(CS.vEgo), str(signs.status), [d.confidence for d in signs.detections])
      else:
        self.volvo_green_sign_guard.update(now, float(CS.vEgo))
    except Exception:
      cloudlog.exception("volvo_stop_sign_guard failed")  # never updated again = always blocks (fail-closed)

  def update_volvo_green_resume(self, CC, CS):
    # Alpha Longitudinal core (handoff 0.61): Resume Assist and the stop-sign 2 s shadow never turn it on. A request that is the
    # green light's alone is marked in C1_GREEN_RESUME_FILE first; without the mark nothing is requested
    try:
      now = time.monotonic()
      if self.volvo_green_resume_flag is None or not self.volvo_green_resume_flag.enabled(now):
        return
      guard = self.volvo_green_sign_guard
      lead = self.sm['radarState'].leadOne if self.sm.seen['radarState'] else None
      go, events = self.volvo_pullaway_shadow.green_resume(now, bool(lead is not None and lead.present), bool(CS.brakePressed),
                                                           bool(CS.gasPressed),
                                                           driver_attentive(self.sm['driverMonitoringState']),
                                                           guard.blocks(now))
      for event in events:
        cloudlog.info("volvo_pullaway_shadow " + json.dumps(event))
      if go and not CC.cruiseControl.resume and self.volvo_green_resume_file.mark(now):
        CC.cruiseControl.resume = True
    except Exception:
      cloudlog.exception("volvo_green_resume failed, disabled")
      self.volvo_green_resume_flag = None  # off for the rest of the drive

  def update_volvo_ss2s(self, CS):
    try:
      now = time.monotonic()
      if not self.volvo_ss2s_flag.enabled(now):
        self.volvo_ss2s.hold, self.volvo_ss2s_t = None, None
        return
      if self.volvo_ss2s_t is not None:
        self.volvo_ss2s_odo += max(float(CS.vEgo), 0.) * min(now - self.volvo_ss2s_t, 0.1)
      self.volvo_ss2s_t = now
      if self.sm.updated['slcVisionObservation']:
        signs = self.sm['slcVisionObservation'].vision.stopSigns
        if str(signs.status) == 'valid' and any(d.confidence >= ss2s.SIGN_MIN_CONF for d in signs.detections):
          self.volvo_ss2s_sign = (now, self.volvo_ss2s_odo)
      if volvo_stop_braking.from_sm(self.sm, time.monotonic_ns()):
        self.volvo_ss2s_cem_t = now
      sign = self.volvo_ss2s_sign
      tracks = ([(float(p.dRel), float(p.yRel), float(p.vRel)) for p in self.sm['radarTracks'].points]
                if self.sm.seen['radarTracks'] and now - self.sm.recv_time['radarTracks'] < 0.5 else [])
      leads = self.sm['modelV2'].leadsV3
      vision_d = (float(leads[0].x[0]) if self.sm.seen['modelV2'] and len(leads) and len(leads[0].x) and
                  leads[0].prob >= ss2s.VISION_MIN_PROB else None)
      lead = self.sm['radarState'].leadOne if self.sm.seen['radarState'] else None
      if lead is not None and lead.present:
        vision_d = float(lead.dRel) if vision_d is None else min(vision_d, float(lead.dRel))
      Button = car.CarState.ButtonEvent.Type
      pressed = {be.type for be in CS.buttonEvents if be.pressed}
      for event in self.volvo_ss2s.update(
          now, holding=bool(CS.standstill and CS.cruiseState.enabled), acc_enabled=bool(CS.cruiseState.enabled),
          status=self.volvo_ss2s_status.read(now), sign_age_s=None if sign is None else now - sign[0],
          sign_dist_m=None if sign is None else self.volvo_ss2s_odo - sign[1],
          cem_stop_recent=self.volvo_ss2s_cem_t is not None and now - self.volvo_ss2s_cem_t <= ss2s.SIGN_MAX_AGE_S,
          tracks=tracks, vision_lead_d=vision_d, attentive=driver_attentive(self.sm['driverMonitoringState']),
          brake=bool(CS.brakePressed), gas=bool(CS.gasPressed), resume_pressed=Button.resumeCruise in pressed,
          cancel_pressed=Button.cancel in pressed, actuate_flag=self.volvo_ss2s_actuate_flag.enabled(now)):
        cloudlog.info(f"volvo_stop_sign_2s_{event.pop('ev')} " + json.dumps(event))
    except Exception:
      # logging only: a bug here must never disturb the controls loop
      cloudlog.exception("volvo_stop_sign_2s failed, disabled")
      self.volvo_ss2s = None

  def update_volvo_resume(self, CC, CS):
    # V40 Resume Assist: the radar-based request (the same ESR track that was stopped ahead, handoff 0.49 F1) with the E4
    # gates (handoff 0.62). The car side and volvo_c1.h gate it again.
    try:
      lead = self.sm['radarState'].leadOne if self.sm.seen['radarState'] else None
      resume_pressed = any(be.type == car.CarState.ButtonEvent.Type.resumeCruise and be.pressed for be in CS.buttonEvents)
      now = time.monotonic()
      # E4 (handoff 0.62): a Resume only with the path clear (no planner or model stop = no red light / stop line ahead, no
      # stop sign) and the driver attentive; the shadow also needs the same in-lane track < 15 m tracked into the stop
      path_block = ("planner_stop" if self.sm['longitudinalPlan'].shouldStop else
                    "model_stop" if self.sm['modelV2'].action.shouldStop else
                    self.volvo_green_sign_guard.blocks(now))
      for event in self.volvo_resume_shadow.update(now, bool(CS.standstill), bool(CS.cruiseState.enabled),
                                                   bool(lead is not None and lead.present), float(lead.dRel if lead else 0.),
                                                   float(lead.vLead if lead else 0.), resume_pressed,
                                                   float(CS.vEgo), bool(CS.gasPressed),
                                                   int(lead.radarTrackId) if lead is not None and lead.present and lead.radar
                                                   else -1,
                                                   y_rel=float(lead.yRel) if lead is not None and lead.present else None,
                                                   attentive=driver_attentive(self.sm['driverMonitoringState']),
                                                   path_block=path_block):
        # Which sensor the lead came from: an ESR track (radar, with its id) or the camera alone
        event['radar'] = bool(lead is not None and lead.present and lead.radar)
        event['track'] = int(lead.radarTrackId) if lead is not None and lead.present and lead.radar else -1
        cloudlog.info("volvo_resume_shadow " + json.dumps(event))
    except Exception:
      # A bug here must never disturb the controls loop
      cloudlog.exception("volvo_resume_shadow failed, disabled")
      self.volvo_resume_shadow = None
      CC.cruiseControl.resume = False
      return
    # E4 Resume Assist (handoff 0.62): part of the Alpha Longitudinal core; the car side adds the camera's lock (0x30 8f +
    # 0x270 lead all hold) and volvo_c1.h its own Resume gate
    CC.cruiseControl.resume = bool(RESUME_ASSIST_ENABLED and self.volvo_resume_shadow.resume_requested and
                                   self.volvo_resume_assist_flag.enabled(time.monotonic()))

  def publish(self, CC, lac_log):
    publish_timing = getattr(self, 'publish_cycle_timing', None)
    if publish_timing is not None:
      publish_timing.start()
    CS = self.sm['carState']

    # Orientation and angle rates can be useful for carcontroller
    # Only calibrated (car) frame is relevant for the carcontroller
    CC.currentCurvature = self.curvature
    if self.calibrated_pose is not None:
      CC.orientationNED = self.calibrated_pose.orientation.xyz.tolist()
      CC.angularVelocity = self.calibrated_pose.angular_velocity.xyz.tolist()

    cruise = CC.cruiseControl
    cruise_state = CS.cruiseState
    cruise.override = CC.enabled and not CC.longActive and self.CP.openpilotLongitudinalControl
    cruise.cancel = (cruise_state.enabled and (not CC.enabled or not self.CP.pcmCruise) and
                     not volvo_c1_stock_acc_owns_cruise(self.CP.carFingerprint, self.CP.pcmCruise, CC.enabled))
    cruise.resume = CC.enabled and cruise_state.standstill and not self.sm['longitudinalPlan'].shouldStop
    if self.LoC.extension is not None:
      cruise.resume = self.LoC.extension.qualify_resume(
        cruise.resume, preferences=self.vehicle_startup_preferences, inputs=self.longitudinal_inputs
      )
    if getattr(self, 'volvo_v40', False):
      self.update_volvo_stop_sign_guard(CS)  # Resume Assist's and the green light's path gate, fed every cycle
    if getattr(self, 'volvo_resume_shadow', None) is not None:
      self.update_volvo_resume(CC, CS)
    if getattr(self, 'volvo_stop_shadow', None) is not None:
      self.update_volvo_stop_shadow(CS)
    if getattr(self, 'volvo_pullaway_shadow', None) is not None:
      self.update_volvo_pullaway_shadow(CS)
      if getattr(self, 'volvo_pullaway_shadow', None) is not None:
        self.update_volvo_green_resume(CC, CS)
    if getattr(self, 'volvo_ss2s', None) is not None:
      self.update_volvo_ss2s(CS)

    hudControl = CC.hudControl
    hudControl.setSpeed = float(CS.vCruiseCluster * CV.KPH_TO_MS)
    hudControl.speedVisible = CC.enabled
    hudControl.lanesVisible = CC.enabled
    hudControl.leadVisible = self.longitudinal_inputs.lead_visible(self.sm['longitudinalPlan'].hasLead)
    hudControl.leadDistanceBars = self.sm['selfdriveState'].personality.raw + 1
    hudControl.leadBraking = self.sm['longitudinalPlan'].longitudinalPlanSource in LEAD_PLAN_SOURCES
    if getattr(self, 'volvo_v40', False) and not hudControl.leadBraking and self.sm.seen['radarState']:
      lead_one = self.sm['radarState'].leadOne
      hudControl.leadBraking = volvo_stop_braking.closing_lead(bool(lead_one.present), float(lead_one.vRel),
                                                               float(CC.actuators.accel))
    if getattr(self, 'volvo_v40', False):
      now_ns = time.monotonic_ns()
      hudControl.stopBraking = volvo_stop_braking.from_sm(self.sm, now_ns)
      horizon = standstill_clear_horizon(self.sm['modelV2']) if self.sm.valid['modelV2'] else None
      if self.sm.updated['gpsLocationExternal']:
        gps = self.sm['gpsLocationExternal']
        self.volvo_signals.update(bool(gps.hasFix), float(gps.latitude), float(gps.longitude), float(gps.bearingDeg),
                                  float(gps.speed), float(gps.horizontalAccuracy))
      elif not self.sm.alive['gpsLocationExternal']:
        self.volvo_signals.value = 0.
      hudControl.signalAhead = float(self.volvo_signals.value)
      hudControl.stopDecel = float(self.volvo_stop_decel.update(now_ns, hudControl.stopBraking, CS.vEgo, horizon,
                                                                self.volvo_signals.value,
                                                                self.volvo_full_stop_flag.enabled(time.monotonic())))
      hudControl.planAccelAhead = volvo_stop_braking.plan_accel_ahead(self.sm['longitudinalPlan'].accels, ModelConstants.T_IDXS)
      hudControl.planAccel = float(self.sm['longitudinalPlan'].aTarget)
      if self.sm.seen['radarState']:
        lead_one = self.sm['radarState'].leadOne
        hudControl.stoppedLeadDecel = float(volvo_stop_braking.stopped_lead_decel(bool(lead_one.present), float(lead_one.dRel),
                                                                                  float(CS.vEgo), float(lead_one.vRel)))
    hudControl.visualAlert = self.sm['selfdriveState'].alertHudVisual

    if self.CP.carFingerprint in SUBARU_2025_LINE_CARS:
      lines_allowed = bool(
        cruise_state.available and (
          (self.aol_enabled_setting and not self.lateral_off) or
          (not self.aol_enabled_setting and CC.enabled)
        )
      )
      if not lines_allowed:
        self._aol_left_line_vis = None
        self._aol_left_line_timer = 0.0
        self._aol_right_line_vis = None
        self._aol_right_line_timer = 0.0
        hudControl.lanesVisible = False
        hudControl.leftLaneVisible = False
        hudControl.rightLaneVisible = False
        hudControl.leftLaneDepart = False
        hudControl.rightLaneDepart = False
      else:
        hudControl.lanesVisible = True
        lane_probs = self.sm['modelV2'].laneLineProbs if self.sm.valid['modelV2'] and len(self.sm['modelV2'].laneLineProbs) >= 3 else None
        if lane_probs is not None:
          left_prob = float(lane_probs[1])
          right_prob = float(lane_probs[2])
          self._aol_left_line_vis, self._aol_left_line_timer = _update_subaru_line_visibility(
            self._aol_left_line_vis, self._aol_left_line_timer, left_prob, DT_CTRL
          )
          self._aol_right_line_vis, self._aol_right_line_timer = _update_subaru_line_visibility(
            self._aol_right_line_vis, self._aol_right_line_timer, right_prob, DT_CTRL
          )
          hudControl.leftLaneVisible = bool(self._aol_left_line_vis)
          hudControl.rightLaneVisible = bool(self._aol_right_line_vis)
        else:
          hudControl.leftLaneVisible = True
          hudControl.rightLaneVisible = True
        if self.sm.valid['driverAssistance']:
          hudControl.leftLaneDepart = self.sm['driverAssistance'].leftLaneDeparture
          hudControl.rightLaneDepart = self.sm['driverAssistance'].rightLaneDeparture
    else:
      hudControl.rightLaneVisible = True
      hudControl.leftLaneVisible = True
      if self.sm.valid['driverAssistance']:
        hudControl.leftLaneDepart = self.sm['driverAssistance'].leftLaneDeparture
        hudControl.rightLaneDepart = self.sm['driverAssistance'].rightLaneDeparture

    feedback_input_limited = self.steer_limited_by_safety
    if CC.latActive:
      CO = self.sm['carOutput']
      if self.CP.steerControlType == car.CarParams.SteerControlType.angle:
        from openpilot.starpilot.car.tesla.coop_saturation import is_angle_steering_limited

        self.steer_limited_by_safety = is_angle_steering_limited(
          self.CP,
          CC.actuators.steeringAngleDeg,
          CO,
          self.sm['starpilotCarState'],
          bool(self.sm.valid['starpilotCarState'] and self.sm.valid['carOutput'] and self.sm.alive['carOutput']),
          int(self.sm.logMonoTime['carState']),
        )
      else:
        self.steer_limited_by_safety = abs(CC.actuators.torque - CO.actuatorsOutput.torque) > 1e-2

    else:
      self.steer_limited_by_safety = False

    # TODO: both controlsState and carControl valids should be set by
    #       sm.all_checks(), but this creates a circular dependency

    # controlsState
    dat = messaging.new_message('controlsState')
    dat.valid = CS.canValid
    cs = dat.controlsState

    cs.curvature = self.curvature
    cs.longitudinalPlanMonoTime = self.sm.logMonoTime['longitudinalPlan']
    cs.lateralPlanMonoTime = self.sm.logMonoTime['modelV2']
    cs.desiredCurvature = self.desired_curvature
    cs.longControlState = self.LoC.long_control_state
    cs.upAccelCmd = float(self.LoC.pid.p)
    cs.uiAccelCmd = float(self.LoC.pid.i)
    cs.ufAccelCmd = float(self.LoC.pid.f)
    cs.forceDecel = bool(self.sm['driverMonitoringState'].noResponseForceDecel or (self.sm['selfdriveState'].state == State.softDisabling))

    # trigger the car's stock driver monitoring escalation
    CC.driverMonitoringEscalation = cs.forceDecel

    lat_tuning = self.CP.lateralTuning.which()
    if self.CP.steerControlType == car.CarParams.SteerControlType.angle:
      cs.lateralControlState.angleState = lac_log
    elif self.CP.steerControlType == car.CarParams.SteerControlType.curvature:
      cs.lateralControlState.curvatureState = lac_log
    elif lat_tuning == 'pid':
      cs.lateralControlState.pidState = lac_log
    elif lat_tuning == 'torque':
      cs.lateralControlState.torqueState = lac_log

    if publish_timing is not None:
      publish_timing.mark()
    self.pm.send('controlsState', dat)
    if publish_timing is not None:
      publish_timing.mark()

    # carControl
    cc_send = messaging.new_message('carControl')
    cc_send.valid = CS.canValid
    cc_send.carControl = CC
    self.pm.send('carControl', cc_send)
    if publish_timing is not None:
      publish_timing.mark()
    feedback = feedback_message(
      self.last_lane_centering_result,
      self.lane_centering_applied,
      CC.latActive,
      model_mono_time=self.sm.logMonoTime['modelV2'],
      car_control_mono_time=cc_send.logMonoTime,
      valid=bool(CS.canValid and self.sm.all_checks(['modelV2'])),
      inactive_reason=getattr(self, 'lane_centering_inactive_reason', 'inactive'),
    )
    from openpilot.starpilot.lateral.applied_tuning import write_applied_tuning
    write_applied_tuning(feedback.starpilotLateralState, self.LaC, getattr(self, 'torque_host', None))
    automatic = getattr(self, 'global_learning', None)
    if automatic is not None:
      try:
        learning_feedback = feedback.as_reader().as_builder()
        written = control_message(
          learning_feedback, self.LaC, CC, control_ns=cc_send.logMonoTime, state_ns=self.sm.logMonoTime['carState'], limited=self.steer_limited_by_safety
        )
        if written is False:
          raise ValueError('optional control evidence write failed')
        if automatic.outcome is not None:
          write_application(learning_feedback.starpilotLateralState, automatic.outcome)
        feedback = learning_feedback
      except Exception:
        self._discard_global_learning()
    if (
      automatic is not None
      and automatic.eligible
      and automatic.source is not None
      and automatic.source.enabled
      and not automatic.source.manual
      and self.CP.steerControlType == car.CarParams.SteerControlType.torque
    ):
      try:
        from openpilot.starpilot.flm.feedback_observation import capture_controls
        from openpilot.starpilot.flm.feedback_wire import write_consumption

        observation = capture_controls(self, CC, control_ns=int(cc_send.logMonoTime), input_limited=feedback_input_limited)
        if observation is not None:
          feedback_copy = feedback.as_reader().as_builder()
          write_consumption(feedback_copy.starpilotLateralState, observation)
          feedback = feedback_copy
      except Exception:
        self.learning_feedback_prior_publish_ns = 0
    else:
      self.learning_feedback_prior_publish_ns = 0
    if publish_timing is not None:
      publish_timing.mark()
    self.pm.send('starpilotLateralState', feedback)
    diagnostic_observer = getattr(self, 'aol_transition_diagnostic', None)
    if diagnostic_observer is not None:
      diagnostic_observer.emit(cloudlog.event, cc_send)
    if publish_timing is not None:
      publish_timing.mark()

  def run(self):
    rk = Ratekeeper(100, print_delay_threshold=None)
    next_overrun_log_ns = 0
    self.control_cycle_timing = ControlCycleTiming()
    self.publish_cycle_timing = ControlCycleTiming(phases=PUBLISH_PHASES)
    while True:
      started, cpu_started = time.monotonic_ns(), time.thread_time_ns()
      self.update()
      updated = time.monotonic_ns()
      CC, lac_log = self.state_control()
      controlled = time.monotonic_ns()
      self.publish(CC, lac_log)
      published = time.monotonic_ns()
      # Report real blocking/scheduling costs after output; never alter authority.
      if published - started > 50_000_000 and published >= next_overrun_log_ns:
        next_overrun_log_ns = published + 5_000_000_000
        cloudlog.event(
          'controls_cycle_overrun',
          update_ms=(updated - started) / 1e6,
          control_ms=(controlled - updated) / 1e6,
          publish_ms=(published - controlled) / 1e6,
          wall_ms=(published - started) / 1e6,
          cpu_ms=(time.thread_time_ns() - cpu_started) / 1e6,
          control_phases=self.control_cycle_timing.snapshot(),
          control_phases_complete=self.control_cycle_timing.complete,
          publish_phases=self.publish_cycle_timing.snapshot(),
          publish_phases_complete=self.publish_cycle_timing.complete,
          error=True,
        )
      rk.monitor_time()


def main():
  config_realtime_process(4, Priority.CTRL_HIGH)
  controls = Controls()
  if HARDWARE.get_device_type() in ("tici", "tizi", "mici"):
    set_core_affinity([6])
    os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    try:
      os.setpriority(os.PRIO_PROCESS, 0, -5)
    except OSError:
      cloudlog.warning("Controls normal scheduling preference unavailable")
  else:
    set_core_affinity([4, 5])
  preferences = controls.live_steering_preferences
  if preferences is not None:
    preferences.start()
  try:
    controls.run()
  finally:
    if preferences is not None:
      preferences.close()


if __name__ == "__main__":
  main()
