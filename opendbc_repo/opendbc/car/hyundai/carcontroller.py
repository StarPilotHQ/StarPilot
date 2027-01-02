from opendbc.car.hyundai import escc
from opendbc.car.hyundai.ioniq5pe_long_profile import qualified as pe_long_qualified
from opendbc.car.hyundai.ioniq5pe_longitudinal import PELongitudinalPolicy
from opendbc.car.hyundai import ioniq5pe_long_sender
from opendbc.car.hyundai.angle_steering_reference import AngleSteeringReference
from opendbc.car.hyundai.canfd_angle_aol import qualified as qualified_angle_aol, command_allowed as angle_aol_command_allowed
from opendbc.car.hyundai.ev9_longitudinal import (
  EV9LongitudinalPolicy,
  LegacyAngleEnvelope,
  lateral_request_allowed,
  qualified as ev9_long_qualified,
  update_blindspot_warning,
  BlindspotWarningOutput,
)
from opendbc.car.hyundai import ev9_long_sender
from opendbc.car.hyundai.ev9_long_aol import qualified as ev9_long_aol_qualified
from opendbc.car.hyundai.pe_long_aol import qualified as pe_long_aol_qualified
from opendbc.car.common.filter_simple import FirstOrderFilter
from opendbc.car.lateral import get_max_angle_vm, get_max_angle_delta_vm
import numpy as np
from opendbc.car import ACCEL_MAX_TAKEOFF
from opendbc.can import CANPacker
from opendbc.car import Bus, DT_CTRL, make_tester_present_msg, rate_limit, structs
from opendbc.car.lateral import apply_driver_steer_torque_limits, apply_steer_angle_limits_vm, common_fault_avoidance
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai import hyundaicanfd, hyundaican
from opendbc.car.hyundai.carnival_adrv import create_carnival_adrv_messages
from opendbc.car.hyundai.generic_hda2_startup import carnival_replaces_adas
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.ray_pedal import create_ray_pedal_command, ray_pedal_gas, ray_pedal_enabled
from opendbc.car.hyundai.ioniq6_longitudinal import Ioniq6LongitudinalPolicy
from opendbc.car.hyundai.ioniq6_bsm import BlindspotStatus
from opendbc.car.hyundai.canfd_dash_icons import CanFDDashIcons
from opendbc.car.hyundai.canfd_lfa_status import preserves_stock_lfa
from opendbc.car.hyundai.blended_stock_aol import qualified as qualified_blended_stock_aol
from opendbc.car.hyundai.blended_stock_aol import qualified_alpha as qualified_blended_alpha
from opendbc.car.hyundai.classic_scc_aol import qualified as qualified_classic_stock_aol
from opendbc.car.hyundai.classic_long_aol import AOL_EXPERIENCE, qualified as qualified_classic_long_aol
from opendbc.car.hyundai.canfd_stock_aol import qualified as qualified_canfd_stock_aol, qualified_long as qualified_canfd_long_aol
from opendbc.car.hyundai.canfd_stock_aol import KONA_IDLE_AOL_WORD
from opendbc.car.hyundai.g90_longitudinal import G90LongitudinalPolicy
from opendbc.car.hyundai.gv70_longitudinal import is_gv70, scc_request, suppress_stock_cancel
from opendbc.car.hyundai.g90_lead import G90LeadState, eligible as g90_lead_eligible
from opendbc.car.hyundai.gv70_camera_lead import eligible as gv70_lead_eligible
from opendbc.car.hyundai.canfd_lead import select_lead, ABSENT
from opendbc.car.hyundai.torque_ev_scc import eligible as torque_ev_scc_eligible, options as torque_ev_scc_options, clock_boot_ns, fallback_lead
from opendbc.car.hyundai.ccnc_ev_stock import replacement_requested, qualified as qualified_ccnc_ev_stock, ev6_hda2_profile
from opendbc.car.hyundai.angle_tx_recovery import AngleTxRecovery
from opendbc.car.hyundai.values import is_blended, HyundaiFlags, HyundaiSafetyFlags, Buttons, CarControllerParams, CAR
from opendbc.car.interfaces import CarControllerBase, V_CRUISE_MAX
from opendbc.car.vehicle_model import VehicleModel

EV9_OP_LONG_ANGLE_TARGET_MAX = 140.0
PE_OP_LONG_ANGLE_TARGET_MAX = 175.0
DIRECT_ANGLE_MAX_RATE = 2.2

VisualAlert = structs.CarControl.HUDControl.VisualAlert
LongCtrlState = structs.CarControl.Actuators.LongControlState
ButtonType = structs.CarState.ButtonEvent.Type

# EPS faults if you apply torque while the steering angle is above 90 degrees for more than 1 second
# All slightly below EPS thresholds to avoid fault
MAX_ANGLE = 85
MAX_ANGLE_FRAMES = 89
MAX_ANGLE_CONSECUTIVE_FRAMES = 2

# On some HKG CAN and CAN FD non-CANFD_ALT_BUTTONS, the cancel button (CF_Clu_CruiseSwState / CRUISE_BUTTONS = 4) is
# a pause/resume toggle, not a dedicated cancel. Firing it mid-brake inadvertently can cause a re-enable attempt
# and triggers the "SCC Conditions Not Met" alert. Delaying the button send lets factory SCC disengage
# naturally on brake press. We send ~100 ms later if it fails to do so, or if we want to cancel for another reason.
CANCEL_BUTTON_DELAY_FRAMES = 10


def angle_torque_reduction_gain(steering_torque, v_ego, lat_active, last_gain):
  # The frozen ADAS angle protocol scales driver torque into a reduction gain.
  if lat_active:
    ceiling = np.interp(v_ego, [0.5, 1.5], [1.0, 0.85])
    shelf = np.interp(v_ego, [2.0, 11.0], [0.45, 0.6])
    floor = np.interp(v_ego, [2.0, 22.0], [0.1, 0.3])
    bp1 = np.interp(v_ego, [2.0, 11.0], [75.0, 125.0])
    bp2 = np.interp(v_ego, [2.0, 11.0], [125.0, 150.0])
    bp3 = np.interp(v_ego, [2.0, 11.0], [175.0, 275.0])
    bp4 = np.interp(v_ego, [2.0, 22.0], [400.0, 700.0])
    target = np.interp(abs(steering_torque), [bp1, bp2, bp3, bp4], [ceiling, shelf, shelf, floor])
  else:
    return 0.0
  return round(rate_limit(target, last_gain, -0.014, 0.004) / 0.004) * 0.004


def classic_aol_dash_enabled(cp):
  return bool(cp.carFingerprint != CAR.KIA_RAY_EV and (qualified_classic_stock_aol(cp, marked_only=True) or
    cp.alternativeExperience == AOL_EXPERIENCE and qualified_classic_long_aol(cp, marked_only=True)))


def process_hud_alert(enabled, fingerprint, hud_control):
  sys_warning = (hud_control.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw))

  # initialize to no line visible
  # TODO: this is not accurate for all cars
  sys_state = 1
  if hud_control.leftLaneVisible and hud_control.rightLaneVisible or sys_warning:
    # HUD alert only display when LKAS status is active
    sys_state = 3 if enabled or sys_warning else 4
  elif hud_control.leftLaneVisible:
    sys_state = 5
  elif hud_control.rightLaneVisible:
    sys_state = 6

  # initialize to no warnings
  left_lane_warning = 0
  right_lane_warning = 0
  if hud_control.leftLaneDepart:
    left_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2
  if hud_control.rightLaneDepart:
    right_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2

  return sys_warning, sys_state, left_lane_warning, right_lane_warning


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    from opendbc.car.hyundai.gv60_startup import qualified as gv60_long_qualified
    self.gv60_longitudinal = gv60_long_qualified(CP)
    self.CAN = CanBus(CP)
    self.params = CarControllerParams(CP)
    self.packer = CANPacker(dbc_names[Bus.pt])
    self.cluster_loss_ticks = 0
    self.use_escc = escc.selected(CP)
    self.legacy_fca11 = hyundaican.uses_legacy_fca11(CP)
    self.angle_limit_counter = 0
    self.ioniq6_angle_start_ns = 0
    self.ioniq6_last_tick_ns = 0
    self.ioniq6_short_tick = False
    self.ioniq6_shift_pause = False
    self.ioniq6_neutral_pause = False
    self.ioniq6_stop_sent = False
    self.angle_vm = VehicleModel(CP) if CP.flags & HyundaiFlags.CANFD_ANGLE_STEERING else None
    self.apply_angle_last = 0.0
    self.angle_gain_last = 0.0
    self.angle_fault_driver_override = False
    self.stock_angle_lka_active = False
    self.angle_tx_recovery = (AngleTxRecovery(0xCB, self.CAN.ECAN)
      if pe_long_qualified(CP) or ev9_long_qualified(CP) else AngleTxRecovery(0x110, self.CAN.ACAN)
      if CP.carFingerprint in (CAR.HYUNDAI_IONIQ_5_PE, CAR.KIA_EV9) and
      (qualified_angle_aol(CP, marked_only=True) or qualified_ccnc_ev_stock(CP)) else None)

    self.accel_last = 0
    self.apply_torque_last = 0
    self.car_fingerprint = CP.carFingerprint
    self.last_button_frame = 0
    from opendbc.car.hyundai.software_cruise import selected as software_cruise_selected
    self.software_cruise_enabled = software_cruise_selected(self.CP)
    self.software_cruise_command = 0
    self.software_cruise_command_ns = 0
    self.cancel_counter = 0
    self.blended_hdai_stock = qualified_blended_stock_aol(CP) and not CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG
    self.blended_hdai_alpha_fca = (bool(CP.flags & HyundaiFlags.USE_FCA) and
                                  not CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG and qualified_blended_alpha(CP))
    self.blended_stock_cancel_pending = False
    self.blended_longitudinal = None
    self.palisade_lead_inputs = None
    self.blended_previous_lateral = False
    self.blended_lkas_counter = None
    self.blended_disengage_frame = None
    self.blended_camera_sent_frame = -5
    self.blended_camera_sent_counter = None
    self.last_ccnc_161_ts_ns = 0
    self.last_ccnc_162_ts_ns = 0
    self.last_ccnc_now_ns = 0
    self.ccnc_baselined = False
    self.ioniq6_longitudinal = (Ioniq6LongitudinalPolicy()
                                if CP.carFingerprint == CAR.HYUNDAI_IONIQ_6 and CP.openpilotLongitudinalControl and
                                   int(CP.safetyConfigs[-1].safetyParam) in (0x8015, 0x8095, 0x8815, 0x8895) else None)
    self.hide_aeb_off_icon = False
    self.pe_longitudinal = PELongitudinalPolicy() if pe_long_qualified(CP) else None
    self.angle_steering_reference = AngleSteeringReference() if self.angle_vm is not None else None
    self.pe_startup = None
    self.ev9_longitudinal = EV9LongitudinalPolicy() if ev9_long_qualified(CP) else None
    self.ev9_lead_inputs = None
    self.ev9_legacy_envelope = LegacyAngleEnvelope() if self.ev9_longitudinal is not None or self.pe_longitudinal is not None else None
    self.ev9_angle_filter = FirstOrderFilter(0.0, 0.2, DT_CTRL) if self.ev9_longitudinal is not None or self.pe_longitudinal is not None else None
    self.wind_torque_filter = FirstOrderFilter(0.0, 0.1, DT_CTRL) if self.pe_longitudinal is not None and CP.carFingerprint == CAR.KIA_EV6_2025 else None
    self.ioniq6_accel_request = None
    self.ioniq6_lead_inputs = None
    self.torque_ev_scc_enabled = torque_ev_scc_eligible(CP)
    self.torque_ev_lead_inputs = None
    self.torque_ev_floor_boot_ns = clock_boot_ns() if self.torque_ev_scc_enabled else 0
    self.adrv_template = None
    self.carnival_replaces_adas = carnival_replaces_adas(CP)
    self.gv70_stock_fallback = False
    self.gv70_lead_inputs = None
    self.gv70_lead_enabled = gv70_lead_eligible(CP)
    self.g90_lead_inputs = None
    self.g90_lead_state = G90LeadState() if g90_lead_eligible(CP) else None
    self.g90_longitudinal = (G90LongitudinalPolicy()
                              if CP.carFingerprint == CAR.GENESIS_G90 and CP.openpilotLongitudinalControl else None)
    ioniq6_status = (self.ioniq6_longitudinal is not None and
                     int(CP.safetyConfigs[-1].safetyParam) in (0x8015, 0x8095, 0x8815, 0x8895))
    self.niro_mirror_counter = 0
    self.ioniq6_bsm_enabled = ioniq6_status
    self.ioniq6_stock_aol_status = (CP.carFingerprint == CAR.HYUNDAI_IONIQ_6 and
                                  not CP.openpilotLongitudinalControl and CP.pcmCruise and
                                  int(CP.safetyConfigs[-1].safetyParam) in (0x0811, 0x0891))
    self.canfd_torque_aol_status = (qualified_canfd_stock_aol(CP) or qualified_canfd_long_aol(CP))
    self.ccnc_fault_ownership_required = preserves_stock_lfa(CP)
    self.canfd_dash_icons = CanFDDashIcons() if ioniq6_status or self.canfd_torque_aol_status else None
    self.classic_dash_icons = CanFDDashIcons() if classic_aol_dash_enabled(CP) else None
    self.classic_lfa_icon = None
    self.i30_hud_owned = False
    self.ioniq6_bsm_counter = 0
    self.ioniq6_bsm_last_can_ns = 0
    self._ray_pedal = ray_pedal_enabled(CP)
    self._ray_pedal_gas_last = 0.0
    self._ray_pedal_packer = CANPacker("hyundai_kia_ray_pedal") if self._ray_pedal else None
    self._ray_lfa_8byte = CP.carFingerprint == CAR.KIA_RAY_EV and bool(CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CAN_REFRESH_MSGS)
    self._ray_lfa_packer = CANPacker("hyundai_kia_ray_lfa") if self._ray_lfa_8byte else None
    self._ray_lkas11_active = False
    self._ray_lfa_icon = 0
    self._ray_prev_lat_active = False
    self._ray_disengage_frame = None

  def update(self, CC, CS, now_nanos):
    if getattr(CS, 'long_buttons', None) is not None:
      CS.long_buttons.engaged = CC.enabled
    pending_startup_required = self.pe_longitudinal is not None or self.ev9_longitudinal is not None
    if pending_startup_required and (self.pe_startup is None or not self.pe_startup.can_emit(self)):
      return structs.CarControl.Actuators.new_message(), []
    if pending_startup_required and not self.pe_startup.handed_off:
      CC = structs.CarControl.new_message().as_reader()
    _projection = self.learning_projection_observer
    if _projection is not None:
      _projection.begin(CC.actuators.torque, self.frame)
    actuators = CC.actuators
    if (self.CP.dashcamOnly and self.CP.carFingerprint in
        (CAR.KIA_EV6, CAR.KIA_EV6_2025, CAR.HYUNDAI_KONA_EV_2023_NON_SCC, CAR.HYUNDAI_I30_2026)):
      return actuators.as_builder(), []
    hud_control = CC.hudControl
    # Card finalizes the AOL safety marker after CarInterface constructs us.
    if self.classic_dash_icons is None and classic_aol_dash_enabled(self.CP):
      self.classic_dash_icons = CanFDDashIcons()
    if self.classic_dash_icons is not None:
      self.classic_lfa_icon = self.classic_dash_icons.update(self.frame, CC.enabled, CC.latActive)
    if self.CP.carFingerprint == CAR.KIA_RAY_EV:
      if CC.latActive:
        self._ray_disengage_frame = None
      elif self._ray_prev_lat_active:
        self._ray_disengage_frame = self.frame - 1
      disengaging = self._ray_disengage_frame is not None and (self.frame - self._ray_disengage_frame) * DT_CTRL < 1.0
      self._ray_lfa_icon = 2 if CC.enabled or CC.latActive else 3 if disengaging else 0
      self._ray_prev_lat_active = CC.latActive

    lat_active = CC.latActive
    if self.blended_hdai_stock:
      # Panda withdraws steering on the wheel packet before SCC reports disengagement.
      cancel_held = CS.cruise_buttons[-1] == Buttons.CANCEL
      cancel_pressed = any(event.type == ButtonType.cancel and event.pressed for event in CS.out.buttonEvents)
      if cancel_held or cancel_pressed:
        self.blended_stock_cancel_pending = True
      elif not CC.latActive:
        self.blended_stock_cancel_pending = False
      lat_active = CC.latActive and not self.blended_stock_cancel_pending

    # steering torque
    if self.CP.flags & HyundaiFlags.CANFD.value and self.angle_vm is None:
      self.params = CarControllerParams(self.CP, CS.out.vEgoRaw)
    high_angle = abs(CS.out.steeringAngleDeg) >= MAX_ANGLE
    previous_count = self.angle_limit_counter
    new_torque = int(round(actuators.torque * self.params.STEER_MAX))
    angle_frames = MAX_ANGLE_FRAMES
    if self.ioniq6_longitudinal is not None and self.angle_vm is None:
      # A short tick followed by a late tick can compress the next two
      # sends. During unwind, phase the whole pause one tick later, once.
      elapsed = now_nanos - self.ioniq6_last_tick_ns
      if not previous_count or not (high_angle and lat_active):
        self.ioniq6_angle_start_ns = now_nanos
        self.ioniq6_shift_pause = False
      elif previous_count == MAX_ANGLE_FRAMES:
        self.ioniq6_shift_pause = (
          self.ioniq6_short_tick and 12_500_000 <= elapsed < 15_000_000 and
          880_000_000 <= now_nanos - self.ioniq6_angle_start_ns < 895_000_000 and
          CS.out.canValid and not CS.out.canTimeout and not CS.out.steeringPressed and
          0. < CS.out.vEgoRaw < 15. and abs(self.apply_torque_last) > 8 * self.params.STEER_DELTA_DOWN and
          new_torque * self.apply_torque_last > 0 and abs(new_torque) < abs(self.apply_torque_last))
      self.ioniq6_short_tick = 5_000_000 < elapsed <= 7_500_000
      self.ioniq6_last_tick_ns = now_nanos
      angle_frames += int(self.ioniq6_shift_pause)
    self.angle_limit_counter, apply_steer_req = common_fault_avoidance(high_angle, lat_active, previous_count,
                                                                     angle_frames, MAX_ANGLE_CONSECUTIVE_FRAMES)

    # A driver-held high-angle turn can miss the two-frame release. Only
    # taper small requests that can reach zero by the end of that release.
    if self.ioniq6_longitudinal is not None and self.angle_vm is None:
      extend = self.ioniq6_neutral_pause and self.apply_torque_last == 0
      self.ioniq6_neutral_pause = False
      if lat_active and high_angle and CS.out.steeringPressed:
        if extend:
          # One extra neutral sample, never a third torque/request mismatch.
          new_torque = 0
          apply_steer_req = False
        else:
          remaining = angle_frames + MAX_ANGLE_CONSECUTIVE_FRAMES - previous_count
          if remaining <= 8 and abs(self.apply_torque_last) <= remaining * self.params.STEER_DELTA_DOWN:
            new_torque = 0
            self.ioniq6_neutral_pause = remaining == 1
    if _projection is not None:
      _projection.input(new_torque, self.params.STEER_MAX, self.apply_torque_last, CS.out.steeringTorque, self.params, limiter='driver')
    apply_torque = (0 if self.angle_vm is not None else
                    apply_driver_steer_torque_limits(new_torque, self.apply_torque_last, CS.out.steeringTorque, self.params))

    # Preserve the classic high-angle cut indicator independently of rack faults.
    torque_fault = lat_active and not apply_steer_req
    # The latest EPS sample can precede the controls loop's disengagement.
    if self.angle_vm is None and (CS.out.steerFaultTemporary or CS.out.steerFaultPermanent):
      self.angle_limit_counter = 0
      apply_steer_req = False
      apply_torque = 0
    elif not lat_active:
      apply_torque = 0

    self.apply_torque_last = apply_torque

    # Original lead hysteresis counts100Hz controller updates, not50Hz SCC.
    lead_data = None
    if self.g90_lead_state is not None and self.g90_lead_inputs is not None:
      lead_data = self.g90_lead_state.update(self.g90_lead_inputs.update(), hud_control.leadVisible)

    # accel + longitudinal
    accel = float(np.clip(actuators.accel, self.params.ACCEL_MIN, ACCEL_MAX_TAKEOFF))
    stopping = actuators.longControlState == LongCtrlState.stopping
    if self.pe_longitudinal is not None:
      request = self.pe_longitudinal.update(self.frame, active=CC.enabled and CC.longActive,
        override=CC.cruiseControl.override, accel=accel, speed=CS.out.vEgo, measured_accel=CS.out.aEgo,
        control_state=actuators.longControlState, last_sent_accel=self.accel_last)
      accel, stopping = request.accel, request.stopping
    if self.ev9_longitudinal is not None:
      accel = self.ev9_longitudinal.update(self.frame, float(np.clip(actuators.accel, -3.5, 3.5)), CS.out.vEgo,
                                            CS.out.aEgo, actuators.longControlState, CC.enabled, CC.cruiseControl.override)
    if self.ioniq6_longitudinal is not None:
      self.ioniq6_accel_request = self.ioniq6_longitudinal.update(
        self.frame, active=CC.enabled and CC.longActive, override=CC.cruiseControl.override,
        accel=accel, speed=CS.out.vEgo, measured_accel=CS.out.aEgo,
        control_state=actuators.longControlState, last_sent_accel=self.accel_last)
      accel = self.ioniq6_accel_request.accel
      stopping = self.ioniq6_accel_request.stopping
    if self.g90_longitudinal is not None:
      accel = self.g90_longitudinal.update(accel, CS.out.vEgo, actuators.longControlState, self.CP.openpilotLongitudinalControl)
    set_speed_in_units = hud_control.setSpeed * (CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH)

    can_sends = []

    if (self.CP.carFingerprint == CAR.KIA_NIRO_EV_2ND_GEN and self.CP.safetyConfigs[-1].safetyParam == 0x1895 and
        self.frame % 5 == 0 and CS.out.canValid and not CS.out.canTimeout and CS.niro_mirror_side_bits is not None):
      from opendbc.car.hyundai.niro_mirror import frame
      can_sends.append(frame(self.niro_mirror_counter, CS.niro_mirror_side_bits))
      self.niro_mirror_counter = (self.niro_mirror_counter + 1) & 0xff

    # *** common hyundai stuff ***

    if self.blended_longitudinal is not None:
      can_sends.extend(self.blended_longitudinal.tester_present(self.frame))

    # tester present - w/ no response (keeps relevant ECU disabled)
    if (self.frame % 100 == 0 and not (self.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC) and
        self.CP.openpilotLongitudinalControl and not self._ray_pedal and self.blended_longitudinal is None and
        getattr(self, 'interceptor', None) is None and not self.use_escc):
      # for longitudinal control, either radar or ADAS driving ECU
      addr, bus = 0x7d0, self.CAN.ECAN if self.CP.flags & HyundaiFlags.CANFD else 0
      if self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG.value:
        addr, bus = 0x730, self.CAN.ECAN
      can_sends.append(make_tester_present_msg(addr, bus, suppress_response=True))

      # for blinkers
      if self.CP.flags & HyundaiFlags.CANFD_ENABLE_BLINKERS:
        can_sends.append(make_tester_present_msg(0x7b1, self.CAN.ECAN, suppress_response=True))

    # Delay the cancel button send so the brake can disengage factory SCC first.
    # Reset whenever openpilot is no longer requesting cancel.
    self.cancel_counter = self.cancel_counter + 1 if CC.cruiseControl.cancel else 0

    # *** CAN/CAN FD specific ***
    if self.CP.flags & HyundaiFlags.CANFD.value:
      can_sends.extend(self.create_canfd_msgs(apply_steer_req, apply_torque, set_speed_in_units, accel,
                                              stopping, hud_control, CS, CC, now_nanos))
    else:
      can_sends.extend(self.create_can_msgs(apply_steer_req, apply_torque, torque_fault, set_speed_in_units, accel,
                                            stopping, hud_control, actuators, CS, CC, lead_data=lead_data))

      if self.CP.carFingerprint == CAR.HYUNDAI_I30_2026 and not can_sends:
        apply_torque = self.apply_torque_last = 0
        self.angle_limit_counter = 0

      if (self.software_cruise_enabled and self.cancel_counter <= CANCEL_BUTTON_DELAY_FRAMES and
          not CC.cruiseControl.resume and not CC.cruiseControl.cancel and not CC.cruiseControl.override):
        command = self.software_cruise_command
        if (command in (1, 2) and self.software_cruise_command_ns == now_nanos and
            (self.frame - self.last_button_frame) * DT_CTRL > 0.10):
          button = Buttons.RES_ACCEL if command == 1 else Buttons.SET_DECEL
          can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, button, self.CP))
          if (self.frame - self.last_button_frame) * DT_CTRL >= 0.15:
            self.last_button_frame = self.frame

    new_actuators = actuators.as_builder()
    new_actuators.torque = apply_torque / self.params.STEER_MAX
    new_actuators.torqueOutputCan = apply_torque
    if self.angle_vm is not None:
      new_actuators.steeringAngleDeg = self.apply_angle_last
    new_actuators.accel = accel

    if self.angle_tx_recovery is not None:
      self.angle_tx_recovery.record(can_sends, self.frame)
    self.frame += 1
    if _projection is not None:
      _projection.finish(new_actuators.torque)
    can_sends.extend(CS.daw.command(now_nanos))
    return new_actuators, can_sends

  def create_can_msgs(self, apply_steer_req, apply_torque, torque_fault, set_speed_in_units, accel, stopping,
                      hud_control, actuators, CS, CC, *, lead_data=None):
    _projection = self.learning_projection_observer
    can_sends = []

    if self.CP.carFingerprint == CAR.HYUNDAI_I30_2026:
      camera = CS.lkas11
      if (not (CC.enabled and CC.latActive and CS.out.cruiseState.enabled) or
          not camera or camera["CR_Lkas_StrToqReq"] != 0 or camera["CF_Lkas_ActToi"] or camera["CF_Lkas_ToiFlt"]):
        self.i30_hud_owned = False
        return can_sends
      healthy = (CS.out.canValid and not CS.out.canTimeout and
                 not CS.out.steerFaultTemporary and not CS.out.steerFaultPermanent and not CS.out.brakePressed and
                 not camera["CF_Lkas_FcwBasReq"] and not camera["CF_Lkas_FcwCollisionWarning"] and
                 not camera["CF_Lkas_LdwsLHWarning"] and not camera["CF_Lkas_LdwsRHWarning"])
      display = (camera["CF_Lkas_LdwsSysState"], camera["CF_Lkas_SysWarning"])
      self.i30_hud_owned = healthy and (
        (apply_steer_req and hyundaican.i30_camera_quiet(camera)) or
        (self.i30_hud_owned and (apply_steer_req or torque_fault) and
         (hyundaican.i30_camera_quiet(camera) or display == (15, 15)))
      )

    # HUD messages
    hud_enabled = CC.enabled or (self.CP.carFingerprint == CAR.KIA_STINGER_2022 and CC.latActive)
    sys_warning, sys_state, left_lane_warning, right_lane_warning = process_hud_alert(hud_enabled, self.car_fingerprint,
                                                                                      hud_control)

    hdai_fca = (self.blended_hdai_stock and bool(self.CP.flags & HyundaiFlags.USE_FCA)) or self.blended_hdai_alpha_fca
    # With independent steering, Panda forwards the camera again on neutral LKAS even while ACC holds a stop.
    independent_alpha = self.blended_hdai_alpha_fca and self.CP.alternativeExperience == 32
    factory_blended_standby = hdai_fca and not CC.latActive and (not CC.enabled or independent_alpha)
    # Release Panda's active LKAS forwarding lease before leaving standby to the camera.
    release_lkas = factory_blended_standby and self.CP.alternativeExperience == 32 and self.blended_previous_lateral
    if is_blended(self.CP):
      if CC.latActive:
        self.blended_disengage_frame = None
      elif self.blended_previous_lateral:
        self.blended_disengage_frame = (self.frame - 1 if self.blended_longitudinal is not None
                                          else self.frame)
      self.blended_previous_lateral = CC.latActive
      disengaging = self.blended_disengage_frame is not None and self.frame - self.blended_disengage_frame < 100
      icon = 2 if CC.enabled or CC.latActive else 3 if disengaging else 1
      if self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG:
        can_sends.append(hyundaican.create_blended_steering(self.packer, self.CAN, apply_torque, apply_steer_req, icon))
        if _projection is not None:
          _projection.emit('hyundai.BLENDED_TORQUE', apply_torque, apply_steer_req, can_sends[-1])
        if self.blended_longitudinal is not None and self.blended_longitudinal.owner.active():
          can_sends.extend(hyundaican.create_lkas11_can_canfd_blended(
            self.packer, self.frame, self.CP, apply_torque, apply_steer_req, torque_fault, CS.lkas11,
            sys_warning, sys_state, CC.enabled, hud_control.leftLaneVisible, hud_control.rightLaneVisible,
            left_lane_warning, right_lane_warning, {}, include_alerts=False, counter_mod=0xF,
            fcw_opt_usm=2 if apply_steer_req or icon == 3 else 1))
        if CS.out.canValid and not CS.out.canTimeout and CS.blended_camera_current:
          camera_counter = CS.lfa_block_msg["COUNTER"]
          if (self.frame - self.blended_camera_sent_frame >= 5 and camera_counter != self.blended_camera_sent_counter and
              (not CC.latActive or CS.blended_camera_updated)):
            can_sends.append(hyundaicanfd.create_suppress_lfa(self.packer, self.CAN, CS.lfa_block_msg, False))
            self.blended_camera_sent_frame = self.frame
            self.blended_camera_sent_counter = camera_counter
        else:
          self.blended_camera_sent_counter = None
      elif not factory_blended_standby or release_lkas:
        _projection_packet_index = len(can_sends) if _projection is not None else 0
        # Panda counts host LKAS frames only, even while the camera handles standby.
        counter = self.frame if self.blended_lkas_counter is None else self.blended_lkas_counter
        if hdai_fca and self.CP.alternativeExperience == 32:
          self.blended_lkas_counter = (counter + 1) % 16
        # A zero-torque angle pause has no request mismatch. Preserve an actual camera or EPS fault.
        if (torque_fault and not apply_torque and self.blended_hdai_stock and hdai_fca and self.CP.alternativeExperience == 32
            and CS.out.canValid and not CS.out.canTimeout and not CS.out.steerFaultTemporary and not CS.out.steerFaultPermanent
            and CS.lkas11.get("CF_Lkas_ToiFlt") == 0):
          torque_fault = False
        can_sends.extend(hyundaican.create_lkas11_can_canfd_blended(
          self.packer, counter, self.CP, apply_torque, apply_steer_req, torque_fault, CS.lkas11,
          sys_warning, sys_state, CC.enabled, hud_control.leftLaneVisible, hud_control.rightLaneVisible,
          left_lane_warning, right_lane_warning, CS.msg_364, include_alerts=not release_lkas))
        if _projection is not None:
          _projection.emit('hyundai.BLENDED_LKAS11', apply_torque, apply_steer_req, can_sends[_projection_packet_index])
    elif self.CP.carFingerprint != CAR.KIA_RAY_EV or self._ray_lkas11_active:
      can_sends.append(hyundaican.create_lkas11(self.packer, self.frame + self.cluster_loss_ticks, self.CP, apply_torque, apply_steer_req,
                                              torque_fault, CS.lkas11, sys_warning, sys_state, hud_enabled,
                                              hud_control.leftLaneVisible, hud_control.rightLaneVisible,
                                              left_lane_warning, right_lane_warning,
                                              ray_lka_icon=(self._ray_lfa_icon or 1) if self.CP.carFingerprint == CAR.KIA_RAY_EV else None,
                                              aol_lka_icon=(self.classic_lfa_icon or 1) if self.classic_lfa_icon is not None else None,
                                              i30_hud_owned=self.i30_hud_owned))
    if _projection is not None and can_sends:
      if not is_blended(self.CP) and (self.CP.carFingerprint != CAR.KIA_RAY_EV or self._ray_lkas11_active):
        _projection.emit('hyundai.LKAS11', apply_torque, apply_steer_req, can_sends[-1])
    if self.CP.carFingerprint == CAR.KIA_RAY_EV:
      self._ray_lkas11_active = True

    if self.CP.carFingerprint == CAR.HYUNDAI_I30_2026:
      return can_sends

    # Button messages
    if not self.CP.openpilotLongitudinalControl or self._ray_pedal:
      if self._ray_pedal and CC.enabled and CS.out.cruiseState.enabled:
        if (self.frame - self.last_button_frame) * DT_CTRL > 0.04:
          can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP))
          self.last_button_frame = self.frame
      elif self.cancel_counter > CANCEL_BUTTON_DELAY_FRAMES:
        can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP))
      elif CC.cruiseControl.resume and not self._ray_pedal and self.blended_longitudinal is None:
        # send resume at a max freq of 10Hz
        if (self.frame - self.last_button_frame) * DT_CTRL > 0.1:
          # send 25 messages at a time to increases the likelihood of resume being accepted
          can_sends.extend([hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP)] * 25)
          if (self.frame - self.last_button_frame) * DT_CTRL >= 0.15:
            self.last_button_frame = self.frame

    if self._ray_pedal and self.frame % 4 == 0:
      pedal_active = (CC.longActive and CS.ray_pedal_valid and CS.ray_pedal_state == 0 and
                      not CC.cruiseControl.override and not CS.out.gasPressed and not CS.out.brakePressed)
      self._ray_pedal_gas_last = ray_pedal_gas(self._ray_pedal_gas_last, CS.out.vEgo, accel, hud_control.setSpeed) if pedal_active else 0.0
      can_sends.append(create_ray_pedal_command(self._ray_pedal_packer, self._ray_pedal_gas_last, (self.frame // 4) & 0xF))

    if self.blended_longitudinal is not None:
      can_sends.extend(self.blended_longitudinal.commands(self.frame, CC, CS, accel, stopping, set_speed_in_units,
                                                           lead_inputs=self.palisade_lead_inputs))

    # Only replacement counters advance during a cluster outage. Keep diagnostics on the normal clock.
    if self.use_escc and CS.escc_msg is None:
      return can_sends
    acc_frame = self.frame + self.cluster_loss_ticks
    if acc_frame % 2 == 0 and self.CP.openpilotLongitudinalControl and not self._ray_pedal and self.blended_longitudinal is None:
      # TODO: unclear if this is needed
      jerk = 3.0 if actuators.longControlState == LongCtrlState.pid else 1.0
      use_fca = self.CP.flags & HyundaiFlags.USE_FCA.value
      can_sends.extend(hyundaican.create_acc_commands(self.packer, CC.enabled, accel, jerk, acc_frame // 2,
                                                      hud_control, set_speed_in_units, stopping,
                                                      CC.cruiseControl.override, use_fca, self.CP, lead_data=lead_data, legacy_fca11=self.legacy_fca11,
                                                      escc_msg=CS.escc_msg if self.use_escc else None,
                                                      legacy_scc14=self.legacy_fca11 and self.CP.carFingerprint == CAR.HYUNDAI_KONA_EV))

    # 20 Hz LFA MFA message
    if not factory_blended_standby and self.frame % 5 == 0 and (self.CP.flags & HyundaiFlags.SEND_LFA.value or
                               self.blended_longitudinal is not None and self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG):
      if self._ray_lfa_8byte:
        can_sends.append(hyundaican.create_ray_lfahda_mfc(self._ray_lfa_packer, CC.latActive, self._ray_lfa_icon))
      elif is_blended(self.CP):
        lfa_icon = 2 if CC.enabled or CC.latActive else 3 if disengaging else 0
        counter = self.frame // 5 % 15 if self.blended_longitudinal is not None and self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG else self.frame
        can_sends.append(hyundaican.create_blended_lfahda(self.packer, self.CAN, counter, lfa_icon))
      else:
        can_sends.append(hyundaican.create_lfahda_mfc(self.packer, CC.enabled, lfa_icon=self.classic_lfa_icon))

    # 5 Hz ACC options
    if self.frame % 20 == 0 and self.CP.openpilotLongitudinalControl and not self._ray_pedal and self.blended_longitudinal is None:
      can_sends.extend(hyundaican.create_acc_opt(self.packer, self.CP))

    # 2 Hz front radar options
    if self.frame % 50 == 0 and self.CP.openpilotLongitudinalControl and not self.use_escc and not self._ray_pedal and self.blended_longitudinal is None:
      can_sends.append(hyundaican.create_frt_radar_opt(self.packer))

    return can_sends

  def create_standard_canfd_cruise_button(self, CS, button):
    frames = [hyundaicanfd.create_buttons(self.packer, self.CP, self.CAN, CS.buttons_counter + 1, button)
              for _ in range(20)]
    self.last_button_frame = self.frame
    return frames

  def correct_angle_reference(self, desired, active, CS, CC, *, bound=None, rejected=False):
    reference = getattr(CS, "angle_reference", None)
    if reference is None or not active or rejected or CS.out.vEgo < 23.:
      self.angle_steering_reference.reset()
      return desired

    if bound is None:
      bound = get_max_angle_vm(max(CS.out.vEgoRaw - 1., 1.), self.angle_vm, self.params)

    stamp, eps_angle, difference = reference
    out = CS.out
    lateral_accel = abs(CC.actuators.curvature) * out.vEgo**2
    healthy = (out.gearShifter == structs.CarState.GearShifter.drive and
               out.canValid and not out.canTimeout and
               not (out.brakePressed or out.gasPressed or out.steeringPressed or out.steerFaultTemporary or
                    out.steerFaultPermanent or out.leftBlinker or out.rightBlinker) and
               abs(out.steeringTorque) < 125. and lateral_accel < .8 and
               abs(desired) + AngleSteeringReference.MAX_CORRECTION <= bound)
    tracking = (lateral_accel <= .55 and abs(out.steeringRateDeg) <= 1.5 and self.angle_gain_last >= .8 and
                abs(eps_angle - self.apply_angle_last) <= .4)
    return desired - self.angle_steering_reference.update((stamp, difference), clock_boot_ns(), healthy=healthy, tracking=tracking)

  def create_canfd_msgs(self, apply_steer_req, apply_torque, set_speed_in_units, accel, stopping, hud_control, CS, CC, now_nanos):
    if (interceptor := getattr(self, 'interceptor', None)) is not None:
      from opendbc.car.hyundai.adas_drv_interceptor import angle_frames, display_frames, options, torque_frames

      sends = []
      ready = False
      if CS.out.canValid and not CS.out.canTimeout and not CS.out.accFaulted:
        ready = interceptor.ready(now_nanos)
        parked = CS.out.standstill and CS.out.gearShifter == structs.CarState.GearShifter.park
        if ready or (parked and not CC.enabled):
          sends.append(options(self.packer, self.CAN, self.CP.openpilotLongitudinalControl))
        if ready:
          driver_braking = CS.out.brakePressed or CS.out.gasPressed
          driving = CS.out.gearShifter == structs.CarState.GearShifter.drive
          request = apply_steer_req and driving and not driver_braking and not (
            CS.out.steerFaultTemporary or CS.out.steerFaultPermanent)
          ccnc = self.angle_vm is not None or bool(self.CP.flags & HyundaiFlags.CCNC)
          panel = 0x161 if ccnc else 0x1e0
          press = interceptor.lfa_press(panel, self.frame, now_nanos)
          emergency = interceptor.emergency_active(now_nanos)
          camera = interceptor.camera_current(now_nanos)
          if self.angle_steering_reference is not None and (emergency or not camera):
            self.angle_steering_reference.reset()
          if emergency:
            self.apply_torque_last = 0
            self.apply_angle_last = CS.angle_steering_angle
            self.angle_gain_last = 0.0
          if camera and not emergency:
            if self.angle_vm is None:
              sends.extend(torque_frames(self.packer, self.CAN, request, apply_torque if request else 0, CC.enabled, camera, lfa_button=press))
            else:
              pe = self.CP.carFingerprint == CAR.HYUNDAI_IONIQ_5_PE
              target_max = PE_OP_LONG_ANGLE_TARGET_MAX if pe else EV9_OP_LONG_ANGLE_TARGET_MAX
              measured = CS.angle_steering_angle
              safety_speed = max(CS.out.vEgoRaw - 1.0, 1.0)
              bound = min(target_max, get_max_angle_vm(safety_speed, self.angle_vm, self.params))
              active = CC.latActive and lateral_request_allowed(
                CC, CS.out, CS.angle_steering_fault, independent=self.CP.alternativeExperience == 32) and (
                abs(measured) <= bound and abs(self.apply_angle_last) <= bound and not self.angle_fault_driver_override)
              desired = float(np.clip(CC.actuators.steeringAngleDeg, -target_max, target_max))
              desired = self.correct_angle_reference(desired, active, CS, CC, bound=bound)
              self.apply_angle_last = apply_steer_angle_limits_vm(desired, self.apply_angle_last, safety_speed, measured,
                                                                active, self.params, self.angle_vm)
              self.angle_gain_last = angle_torque_reduction_gain(CS.out.steeringTorque, CS.out.vEgoRaw, active, self.angle_gain_last)
              sends.extend(angle_frames(self.packer, self.CAN, active, self.apply_angle_last, self.angle_gain_last, camera, lfa_button=press))
          accel_active = CC.enabled and CC.longActive and driving and not driver_braking and not CC.cruiseControl.override
          if self.frame % 5 == 0 and not emergency:
            sends.extend(display_frames(self.packer, self.CAN, interceptor, self.frame, now_nanos, ccnc, CC, CS.out,
                                        set_speed_in_units, accel_active))
          if self.CP.openpilotLongitudinalControl and self.frame % 2 == 0 and not emergency:
            active = accel_active
            request_accel = accel if active else 0.
            if parked and not CC.enabled:
              sends.append(self.packer.make_can_msg('SCC_CONTROL', self.CAN.ECAN, {'aReqValue': 0, 'aReqRaw': 0}))
            else:
              lead = interceptor.lead_current(now_nanos)
              visible = hud_control.leadVisible and lead is not None
              dist, rel_speed = lead if visible else (0., 0.)
              sends.append(hyundaicanfd.create_acc_control(self.packer, self.CAN, active, self.accel_last, request_accel,
                                                           active and stopping, False, set_speed_in_units, hud_control,
                                                           direct_accel=not active, lead_distance=dist, lead_rel_speed=rel_speed,
                                                           lead_visible=visible))
            self.accel_last = request_accel
          if not self.CP.openpilotLongitudinalControl and (self.frame - self.last_button_frame) * DT_CTRL > 0.25:
            cancel = CC.cruiseControl.cancel and not suppress_stock_cancel(
              self.CP, CS.out.brakePressed, CC.latActive, stock_fallback=self.gv70_stock_fallback)
            if cancel and self.cancel_counter > CANCEL_BUTTON_DELAY_FRAMES:
              sends.extend(self.create_standard_canfd_cruise_button(CS, Buttons.CANCEL))
            elif not cancel and CC.cruiseControl.resume:
              sends.extend(self.create_standard_canfd_cruise_button(CS, Buttons.RES_ACCEL))
        else:
          self.accel_last = 0.
      if self.angle_steering_reference is not None and not ready:
        self.angle_steering_reference.reset()
      return sends

    _projection = self.learning_projection_observer
    can_sends = []
    stock_popup_owned = False
    icons_only = False
    sportage_legacy_display = False
    stock_ccnc_owned = False
    kona_handoff = (self.CP.carFingerprint == CAR.HYUNDAI_KONA_2ND_GEN and
                    self.CP.safetyConfigs[-1].safetyParam == KONA_IDLE_AOL_WORD)
    show_cruise = CS.out.cruiseState.available and (not kona_handoff or CC.enabled or
                                                   0. < CS.out.vCruiseCluster <= V_CRUISE_MAX)
    show_ccnc_lateral = CC.latActive
    canfd_lfa_icon = (self.canfd_dash_icons.update(self.frame, CC.enabled, CC.latActive)
                       if self.canfd_dash_icons is not None else None)

    lka_steering = self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG.value
    lka_steering_long = lka_steering and self.CP.openpilotLongitudinalControl
    ccnc_non_lka = bool(self.CP.flags & HyundaiFlags.CCNC.value and not lka_steering)
    if ccnc_non_lka:
      # A new controller instance or reversed clock must wait for a fresh pair.
      if not self.ccnc_baselined or now_nanos < self.last_ccnc_now_ns:
        self.last_ccnc_161_ts_ns = CS.ccnc_161_ts_ns
        self.last_ccnc_162_ts_ns = CS.ccnc_162_ts_ns
        self.ccnc_baselined = True
      self.last_ccnc_now_ns = now_nanos

    ccnc_longitudinal = self.pe_longitudinal or self.ev9_longitudinal
    pe_long = self.pe_longitudinal is not None
    long_sender = ioniq5pe_long_sender if pe_long else ev9_long_sender
    ev9_long = ccnc_longitudinal is not None
    angle_aol = qualified_angle_aol(self.CP, marked_only=True)
    angle_aol_active = angle_aol and CC.latActive and angle_aol_command_allowed(self.CP, CS.out)
    ev6_hda2 = ev6_hda2_profile(self.CP)
    ccnc_ev_stock = (self.CP.carFingerprint in (CAR.HYUNDAI_IONIQ_5_PE, CAR.KIA_EV9) or ev6_hda2) and not ev9_long
    ccnc_ev_replacement = replacement_requested(self.CP, CC, CS.out) if ccnc_ev_stock else False
    santa_fe_stock = (self.angle_vm is not None and self.CP.carFingerprint == CAR.HYUNDAI_SANTA_FE_HEV_5TH_GEN and self.CP.pcmCruise and
                      not self.CP.openpilotLongitudinalControl and self.CP.alternativeExperience == 0 and
                      self.CP.safetyConfigs[-1].safetyParam == 0x4492)

    # steering control
    if ev9_long:
      self.angle_fault_driver_override = bool(CS.out.steeringPressed and (
        self.angle_fault_driver_override or CS.out.steerFaultTemporary or CS.out.steerFaultPermanent))
      drive = CS.out.gearShifter == structs.CarState.GearShifter.drive
      measured = CS.angle_steering_angle
      rejected = self.angle_tx_recovery is not None and self.angle_tx_recovery.take_rejection(self.frame)
      if rejected:
        self.apply_angle_last = float(np.clip(measured, -self.params.ANGLE_LIMITS.STEER_ANGLE_MAX,
                                              self.params.ANGLE_LIMITS.STEER_ANGLE_MAX))
        self.angle_gain_last = 0.0
        if self.ev9_angle_filter is not None:
          self.ev9_angle_filter.x = self.apply_angle_last
      safety_speed = max(CS.out.vEgoRaw - 1.0, 1.0)
      target_max = PE_OP_LONG_ANGLE_TARGET_MAX if pe_long else EV9_OP_LONG_ANGLE_TARGET_MAX
      bound = min(get_max_angle_vm(safety_speed, self.ev9_legacy_envelope, self.params),
                  get_max_angle_vm(safety_speed, self.angle_vm, self.params))
      if pe_long:
        bound = min(bound, target_max)
      ev9_lateral_allowed = lateral_request_allowed(CC, CS.out, CS.angle_steering_fault,
                                                   independent=(ev9_long_aol_qualified(self.CP, marked_only=True) or
                                                                pe_long_aol_qualified(self.CP, marked_only=True)),
                                                   gas_ok=self.CP.carFingerprint == CAR.KIA_EV6_2025)
      active = bool(ev9_lateral_allowed and CC.latActive and not self.angle_fault_driver_override and
                    abs(measured) <= bound and abs(self.apply_angle_last) <= bound)
      self.ev9_angle_filter.update_alpha(float(np.interp(CS.out.vEgo, [5.0, 10.0, 20.0], [0.2, 0.1, 0.0])))
      desired = self.ev9_angle_filter.update(float(np.clip(CC.actuators.steeringAngleDeg,
                                                         -target_max,
                                                         target_max)))
      desired = self.correct_angle_reference(desired, active, CS, CC, bound=bound, rejected=rejected)
      # Preserve the original two VM passes and its final tolerance-envelope delta.
      angle = apply_steer_angle_limits_vm(desired, self.apply_angle_last, CS.out.vEgoRaw, measured,
                                         active, self.params, self.angle_vm)
      angle = apply_steer_angle_limits_vm(angle or desired, self.apply_angle_last, CS.out.vEgoRaw, measured,
                                         active, self.params, self.ev9_legacy_envelope)
      if active:
        delta = min(get_max_angle_delta_vm(safety_speed, self.ev9_legacy_envelope, self.params),
                    self.params.ANGLE_LIMITS.MAX_ANGLE_RATE, DIRECT_ANGLE_MAX_RATE)
        angle = float(np.clip(angle, self.apply_angle_last - delta, self.apply_angle_last + delta))
      # Exact typed EV9 safety envelope is an additional bound, not a new tune.
      self.apply_angle_last = apply_steer_angle_limits_vm(angle, self.apply_angle_last, safety_speed, measured,
                                                        active, self.params, self.angle_vm)
      driver_torque = CS.out.steeringTorque
      if self.wind_torque_filter is not None:
        # the column sensor rings while the EPS turns the wheel
        filtered_torque = self.wind_torque_filter.update(driver_torque)
        if active and not CS.out.steeringPressed and abs(driver_torque) < self.params.STEER_THRESHOLD:
          driver_torque = filtered_torque
      self.angle_gain_last = angle_torque_reduction_gain(driver_torque, CS.out.vEgoRaw, active, self.angle_gain_last)
      if not active:
        self.ev9_angle_filter.x = self.apply_angle_last
      # Native checks health even for an inactive CB; do not emit stale measurements.
      if CS.out.canValid and not CS.out.canTimeout:
        if drive:
          can_sends.append(long_sender.create_angle_adas_cmd(self.packer, self.CAN, self.apply_angle_last,
                                                                active, self.angle_gain_last))
        elif self.CP.carFingerprint == CAR.KIA_EV6_2025:
          can_sends.append(long_sender.create_angle_adas_cmd(self.packer, self.CAN, measured, False, 0.0))
        else:
          can_sends.extend(long_sender.create_inactive_angle_steering_messages(self.packer, self.CAN,
                                                                                 self.apply_angle_last))
    elif self.angle_vm is not None:
      drive_gear_required = self.CP.carFingerprint in (CAR.HYUNDAI_AZERA_HEV_7TH_GEN,
                                                       CAR.KIA_SORENTO_HEV_4TH_GEN_LFA2,
                                                       CAR.KIA_SPORTAGE_HEV_2026,
                                                       CAR.HYUNDAI_SANTA_FE_HEV_5TH_GEN,
                                                       CAR.KIA_SPORTAGE_2026)
      angle_active = bool(CC.latActive and CS.out.cruiseState.enabled and not CS.out.brakePressed and
                          not CS.out.gasPressed and not CS.out.steerFaultTemporary and
                          (not (self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT or drive_gear_required) or
                           CS.out.gearShifter == structs.CarState.GearShifter.drive))
      if angle_aol:
        angle_active = angle_aol_active
      if ccnc_ev_stock:
        angle_active = ccnc_ev_replacement
      if santa_fe_stock:
        angle_active &= (CS.out.canValid and not CS.out.canTimeout and not CS.out.standstill and
                         CS.out.vEgoRaw > 0.3 and not CS.out.steerFaultPermanent)
      measured_angle = CS.angle_steering_angle if ev6_hda2 else CS.out.steeringAngleDeg
      rejected = self.angle_tx_recovery is not None and self.angle_tx_recovery.take_rejection(self.frame)
      if rejected:
        self.apply_angle_last = measured_angle
        self.angle_gain_last = 0.0
      desired_angle = float(np.clip(CC.actuators.steeringAngleDeg, -self.params.ANGLE_LIMITS.STEER_ANGLE_MAX,
                                    self.params.ANGLE_LIMITS.STEER_ANGLE_MAX))
      safety_speed = max(CS.out.vEgoRaw - 1.0, 1.0)
      desired_angle = self.correct_angle_reference(desired_angle, angle_active, CS, CC, rejected=rejected)
      self.apply_angle_last = apply_steer_angle_limits_vm(
        desired_angle, self.apply_angle_last, safety_speed, measured_angle,
        angle_active, self.params, self.angle_vm)
      self.angle_gain_last = angle_torque_reduction_gain(CS.out.steeringTorque, CS.out.vEgoRaw,
                                                         angle_active, self.angle_gain_last)
      stock_angle_handoff = angle_aol and lka_steering and not ccnc_ev_stock
      if ((not ccnc_ev_stock or ccnc_ev_replacement) and (not santa_fe_stock or angle_active) and
          (not stock_angle_handoff or angle_active or self.stock_angle_lka_active)):
        can_sends.extend(
          hyundaicanfd.create_angle_steering_messages(
            self.packer,
            self.CP,
            self.CAN,
            CC.enabled or (angle_aol and angle_active),
            angle_active,
            self.apply_angle_last,
            self.angle_gain_last,
            CS.angle_lkas_status,
            measured_angle,
          )
        )
      self.stock_angle_lka_active = stock_angle_handoff and angle_active
    else:
      steering_status_active = CC.enabled
      if ((self.CP.carFingerprint in (CAR.KIA_CARNIVAL_2025, CAR.KIA_CARNIVAL_HEV_4TH_GEN) and
           self.CP.safetyConfigs[-1].safetyParam in (0x28B4, 0x28B6, 0x2CB6)) or
          self.ioniq6_stock_aol_status or self.canfd_torque_aol_status or (self.ioniq6_longitudinal is not None and
                                 self.CP.safetyConfigs[-1].safetyParam in (0x8815, 0x8895))):
        # AOL may steer while ordinary cruise engagement remains off.
        steering_status_active |= CC.latActive
      stock_source = getattr(CS, "stock_lfa_status", None)
      stock_lfa = stock_source.current(clock_boot_ns()) if stock_source is not None else None
      stock_faults = stock_source.last_fault() if stock_source is not None and stock_lfa is None else None
      stock_owned_status = False
      if kona_handoff:
        show_ccnc_lateral = bool(apply_steer_req and stock_source is not None and stock_source.steering_active_current(clock_boot_ns()))
      if stock_source is not None:
        icons_only = stock_source.ev6_stock
        display_healthy = CS.out.canValid and not (CS.out.canTimeout or CS.out.steerFaultTemporary or
                                                   CS.out.steerFaultPermanent or CS.out.accFaulted)
        stock_owned_status = stock_source.owns_display_status(apply_steer_req, clock_boot_ns(), healthy=display_healthy)
        stock_popup_owned = stock_source.owns_disengage_popup(apply_steer_req, clock_boot_ns(), healthy=display_healthy,
                                                            qualified_warning=stock_owned_status,
                                                            cluster_source=getattr(CS, 'stock_cluster_status', None))
        if self.CP.carFingerprint == CAR.KIA_SPORTAGE_5TH_GEN:
          sportage_legacy_display = stock_source.sportage_legacy_display(self.CP, clock_boot_ns(), healthy=display_healthy)
        if ccnc_non_lka and not kona_handoff:
          stock_ccnc_owned = stock_source.owns_ccnc_fault_status(clock_boot_ns(), display_sample_ns=CS.ccnc_162_ts_ns,
                                                               healthy=display_healthy, qualified_warning=stock_owned_status)
      damping_source = getattr(CS, "stock_lkas_damping", None)
      can_sends.extend(hyundaicanfd.create_steering_messages(self.packer, self.CP, self.CAN,
                                                            steering_status_active, apply_steer_req, apply_torque,
                                                            stock_lfa=stock_lfa, stock_lfa_faults=stock_faults,
                                                            stock_lfa_owned_status=stock_owned_status and not kona_handoff,
                                                            stock_lkas_damping=(damping_source.current_damping(clock_boot_ns())
                                                              if damping_source is not None else None),
                                                            legacy_lane_display=sportage_legacy_display))
      if _projection is not None:
        _projection.emit('hyundai.CANFD_TORQUE', apply_torque, apply_steer_req, can_sends[-1])

    # prevent LFA from activating on LKA steering cars by sending "no lane lines detected" to ADAS ECU
    if (
      self.frame % 5 == 0
      and lka_steering
      and (not angle_aol or angle_aol_active)
      and (not ccnc_ev_stock or ccnc_ev_replacement)
      and (not santa_fe_stock or angle_active)
      and (not ev9_long or ev9_lateral_allowed)
      and not (ev9_long and self.CP.carFingerprint == CAR.KIA_EV6_2025)
    ):
      can_sends.append(hyundaicanfd.create_suppress_lfa(self.packer, self.CAN, CS.lfa_block_msg,
                                                        self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT))

    # LFA and HDA icons
    if self.frame % 5 == 0 and (not lka_steering or lka_steering_long) and not ev9_long:
      if ccnc_non_lka:
        # Re-emit one paired camera display sample at most once. Missing or
        # held optional frames must not be replaced by a zero-filled payload.
        pair_ts = max(CS.ccnc_161_ts_ns, CS.ccnc_162_ts_ns)
        fresh_pair = (CS.ccnc_161_ts_ns > self.last_ccnc_161_ts_ns and
                      CS.ccnc_162_ts_ns > self.last_ccnc_162_ts_ns and
                      pair_ts <= now_nanos and
                      now_nanos - min(CS.ccnc_161_ts_ns, CS.ccnc_162_ts_ns) <= 50_000_000 and
                      abs(CS.ccnc_161_ts_ns - CS.ccnc_162_ts_ns) <= 50_000_000)
        if fresh_pair:
          support_current = (CS.ccnc_1b5_ts_ns > 0 and CS.ccnc_1b5_ts_ns <= now_nanos and
                             abs(CS.ccnc_1b5_ts_ns - pair_ts) <= 50_000_000)
          kona_armed_at_stop = (kona_handoff and CS.kona_lateral_armed and CS.out.standstill and not CC.latActive and
                                display_healthy and stock_source is not None and
                                stock_source.steering_feedback_current(clock_boot_ns()))
          # Keep the brief Carnival stop transition, using standby rather than active lane guidance.
          carnival_paused = (self.CP.carFingerprint == CAR.KIA_CARNIVAL_HEV_4TH_GEN and canfd_lfa_icon == 3 and
                             not CC.enabled and CS.out.brakePressed and (CS.out.standstill or abs(CS.out.vEgo) <= 0.3) and
                             CS.out.gearShifter == structs.CarState.GearShifter.drive and CS.out.cruiseState.available and
                             CS.out.canValid and not (CS.out.canTimeout or CS.out.steerFaultTemporary or
                                                      CS.out.steerFaultPermanent or CS.out.accFaulted))
          can_sends.extend(hyundaicanfd.create_ccnc(self.packer, self.CAN, self.CP.openpilotLongitudinalControl,
                                                    CC.enabled, hud_control, CC.leftBlinker, CC.rightBlinker,
                                                    CS.ccnc_161.copy(), CS.ccnc_162.copy(), CS.ccnc_1b5 if support_current else None,
                                                    CS.is_metric, CS.out, show_cruise, show_ccnc_lateral,
                                                    owned_lfa_status=stock_ccnc_owned if kona_handoff or self.ccnc_fault_ownership_required else None,
                                                    owned_cruise_status=kona_handoff, lateral_paused=kona_armed_at_stop or carnival_paused))
          self.last_ccnc_161_ts_ns = CS.ccnc_161_ts_ns
          self.last_ccnc_162_ts_ns = CS.ccnc_162_ts_ns
      else:
        cluster_source = getattr(CS, "stock_cluster_status", None)
        stock_cluster = cluster_source.current(clock_boot_ns()) if cluster_source is not None else None
        # Match sunnypilot's HDA1 EV6 cluster frame without copying camera popup bits.
        can_sends.append(hyundaicanfd.create_lfahda_cluster(self.packer, self.CAN, CC.enabled, lfa_icon=canfd_lfa_icon,
                                                         icons_only=icons_only,
                                                         stock_cluster=stock_cluster, owned_lfa_status=stock_popup_owned,
                                                         legacy_lane_display=sportage_legacy_display))

    # blinkers
    if lka_steering and self.CP.flags & HyundaiFlags.CANFD_ENABLE_BLINKERS:
      can_sends.extend(hyundaicanfd.create_spas_messages(self.packer, self.CAN, CC.leftBlinker, CC.rightBlinker))

    if self.CP.openpilotLongitudinalControl:
      if ev9_long and self.CP.carFingerprint != CAR.KIA_EV6_2025:
        left_escalated = CS.left_blindspot_from_radar and CC.leftBlinker and not CC.rightBlinker
        right_escalated = CS.right_blindspot_from_radar and CC.rightBlinker and not CC.leftBlinker
        left_warning, right_warning = BlindspotWarningOutput(), BlindspotWarningOutput()
        if self.frame % 5 == 0:
          left_warning = update_blindspot_warning(ccnc_longitudinal.left_warning, left_escalated, CC.leftBlinker)
          right_warning = update_blindspot_warning(ccnc_longitudinal.right_warning, right_escalated, CC.rightBlinker)
        can_sends.extend(long_sender.create_ccnc_adrv_messages(
          self.packer, self.CP, self.CAN, self.frame, CC.enabled, CS.out.cruiseState.available, hud_control, CS.out,
          CS.is_metric, CC.latActive or CC.enabled, active and self.angle_gain_last != 0.0 and not CS.out.steeringPressed,
          CS.left_blindspot_from_radar, CS.right_blindspot_from_radar, drive_gear=drive, hba_icon=CS.hba_icon,
          left_escalated=left_escalated, right_escalated=right_escalated,
          left_warning_lamp=left_warning.mirror_lamp_active, right_warning_lamp=right_warning.mirror_lamp_active,
          left_sound_active=left_warning.sound_active, right_sound_active=right_warning.sound_active,
          hide_aeb_off_icon=self.hide_aeb_off_icon))
        can_sends.append(long_sender.create_radar_heartbeat(self.frame, CS.out.brakePressed, CS.out.gasPressed))
      elif ev9_long and self.CP.carFingerprint == CAR.KIA_EV6_2025:
        if self.frame % 5 == 0:
          can_sends.append(long_sender.create_wind_cluster_keepalive(self.CAN, self.frame // 5))
        can_sends.extend(long_sender.create_wind_adrv_keepalives(self.CAN, self.frame))
        can_sends.extend(long_sender.create_wind_parked_adrv_messages(
          self.CAN, self.frame, CS.out.gearShifter == structs.CarState.GearShifter.park and CS.out.standstill))
      elif self.carnival_replaces_adas:
        can_sends.extend(create_carnival_adrv_messages(
          self.packer, self.CAN, self.frame,
          parked=CS.out.gearShifter == structs.CarState.GearShifter.park and CS.out.standstill,
          drive_gear=CS.out.gearShifter == structs.CarState.GearShifter.drive,
          hybrid=self.CP.carFingerprint == CAR.KIA_CARNIVAL_HEV_4TH_GEN))
      elif lka_steering and not ev9_long:
        can_sends.extend(hyundaicanfd.create_adrv_messages(
          self.packer, self.CAN, self.frame, template=self.adrv_template,
          drive_gear=CS.out.gearShifter == structs.CarState.GearShifter.drive,
          speed=CS.out.vEgoRaw if self.CP.carFingerprint == CAR.GENESIS_GV70_ELECTRIFIED_1ST_GEN else None))
        if self.gv60_longitudinal and self.frame % 4 == 0:
          can_sends.append(hyundaicanfd.create_gv60_radar_heartbeat(self.frame // 4, CS.out.brakePressed, CS.out.gasPressed))
        if self.ioniq6_longitudinal is not None and self.frame % 4 == 0:
          can_sends.append(hyundaicanfd.create_ioniq6_radar_heartbeat(self.frame // 4, CS.out.brakePressed, CS.out.gasPressed, bus=self.CAN.ACAN))
        if self.ioniq6_bsm_enabled and self.frame % 5 == 0:
          sources = getattr(CS, "ioniq6_bsm_sources", None)
          can_now_ns = getattr(CS, "ioniq6_bsm_now_ns", 0)
          status = (sources.status(can_now_ns) if sources is not None and can_now_ns > self.ioniq6_bsm_last_can_ns else None)
          if status is not None:
            left_queued = CC.leftBlinker and not CC.rightBlinker
            right_queued = CC.rightBlinker and not CC.leftBlinker
            if (CS.out.vEgoRaw < 5 * CV.MPH_TO_MS or
                status.left == 2 and not left_queued or status.right == 2 and not right_queued):
              status = BlindspotStatus(0, 0)
            can_sends.extend(hyundaicanfd.create_ioniq6_blindspot_status(self.ioniq6_bsm_counter, status, bus=self.CAN.ECAN))
            self.ioniq6_bsm_counter = (self.ioniq6_bsm_counter + 1) & 0xff
            self.ioniq6_bsm_last_can_ns = can_now_ns
      elif not (ccnc_non_lka or ev9_long or self.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC.value):
        can_sends.extend(hyundaicanfd.create_fca_warning_light(self.packer, self.CAN, self.frame))
      if self.frame % 2 == 0:
        acc_enabled = CC.enabled
        stop_request = stopping
        acc_options = {}
        if self.torque_ev_scc_enabled:
          lead = (self.torque_ev_lead_inputs.update(CS.torque_ev_camera_lead, hud_control.leadVisible, now_nanos)
                  if self.torque_ev_lead_inputs is not None else
                  fallback_lead(CS.torque_ev_camera_lead, hud_control.leadVisible, self.torque_ev_floor_boot_ns))
          acc_options = torque_ev_scc_options(show_cruise,
                                               CC.actuators.longControlState, lead)
          if (kona_handoff and CC.longActive and not CC.cruiseControl.override and stopping and
              not (CS.out.standstill or CS.out.brakePressed or CS.out.gasPressed or hud_control.leadVisible or lead.visible) and
              0.0 < CS.out.vEgo < 3.0 and self.CP.stopAccel - 0.02 <= accel < 0.0 and accel >= self.accel_last - 0.02):
            acc_options["jerk_lower"] = 1.2
          if (kona_handoff and CC.longActive and not CC.cruiseControl.override and
              not (CS.out.brakePressed or CS.out.gasPressed or hud_control.leadVisible or lead.visible)):
            stop_request = stopping and (CS.out.standstill or 0.0 <= CS.out.vEgo < 0.3)
        elif is_gv70(self.CP):
          request = scc_request(CC.enabled, CC.cruiseControl.override, stopping, accel, self.accel_last)
          accel = request.accel
          acc_options = {"direct_accel": True, "raw_accel": request.raw_accel,
                         "jerk_upper": request.jerk_upper, "jerk_lower": request.jerk_lower}
        elif self.ioniq6_accel_request is not None:
          lead = (self.ioniq6_lead_inputs.update(CS.ioniq6_camera_lead, hud_control.leadVisible, now_nanos)
                  if self.ioniq6_lead_inputs is not None else
                  select_lead(None, None, hud_visible=hud_control.leadVisible, observed_ns=now_nanos, epoch_floor_ns=0))
          # A rolling lead can briefly trip the low-speed forecast. Keep the
          # full deceleration command and defer only the initial hold bit.
          if (stopping and not self.ioniq6_stop_sent and CC.longActive and not CC.cruiseControl.override and
              CS.out.canValid and not CS.out.canTimeout and not (CS.out.standstill or CS.out.brakePressed or CS.out.gasPressed) and
              0.3 <= CS.out.vEgo < 1.0 and -1. <= accel < 0. and self.CP.stopAccel < CC.actuators.accel < 0. and
              hud_control.leadVisible and lead.visible and 6. <= lead.distance <= 10. and
              abs(lead.relative_speed) <= .4 and CS.out.vEgo + lead.relative_speed >= .2):
            stop_request = False
          self.ioniq6_stop_sent = stop_request
          acc_enabled = CC.enabled
          acc_options = {"direct_accel": True, "main_mode_acc": int(CS.out.cruiseState.available),
                         "jerk_upper": self.ioniq6_accel_request.jerk_upper, "jerk_lower": self.ioniq6_accel_request.jerk_lower,
                         "lead_visible": lead.visible, "lead_distance": lead.distance, "lead_rel_speed": lead.relative_speed}
        if self.gv70_lead_enabled:
          lead = self.gv70_lead_inputs.update(CS.gv70_camera_lead, hud_control.leadVisible, now_nanos) \
            if self.gv70_lead_inputs is not None else ABSENT
          acc_options.update(lead_distance=lead.distance, lead_rel_speed=lead.relative_speed, lead_visible=lead.visible)
        if ev9_long:
          tuning = ccnc_longitudinal.tuning
          dynamic = CC.actuators.longControlState in (LongCtrlState.starting, LongCtrlState.pid, LongCtrlState.stopping)
          jerk_lower = tuning.jerk_lower if dynamic else (5.0 if CC.enabled else 1.0)
          jerk_upper = tuning.jerk_upper if dynamic else (3.0 if CC.actuators.longControlState == LongCtrlState.pid else 1.0)
          zero = ccnc_longitudinal.update_stop(CC.enabled, CC.cruiseControl.override, stopping, CS.out.vEgo)
          wind_stop_hold = (self.CP.carFingerprint == CAR.KIA_EV6_2025 and CC.enabled and not CC.cruiseControl.override and
                            ccnc_longitudinal.stop.stop_request)
          if wind_stop_hold:
            accel = min(accel, CC.actuators.accel, 0.0)
          elif zero is not None:
            accel = zero
          lead = (self.ev9_lead_inputs.update(CS.ev9_camera_lead, hud_control.leadVisible, now_nanos)
                  if self.ev9_lead_inputs is not None else ABSENT)
          if self.CP.carFingerprint == CAR.KIA_EV6_2025:
            lead = ABSENT
          lead_visible, lead_distance, lead_rel_speed = lead.visible, lead.distance, lead.relative_speed
          accel = float(np.clip(accel, -3.5, ACCEL_MAX_TAKEOFF))
          enabled = CC.enabled
          gas_override = CC.cruiseControl.override
          if self.CP.carFingerprint == CAR.KIA_EV6_2025:
            gas_override = CC.enabled and CS.out.gasPressed
            enabled = (CC.enabled and (CC.longActive or gas_override) and CS.out.canValid and not CS.out.canTimeout and
                       not CS.out.accFaulted and not CS.out.brakePressed and drive)
            if not enabled:
              accel = 0.0
          can_sends.append(long_sender.create_ccnc_acc_control(
            self.packer, self.CAN, enabled, accel, enabled and ccnc_longitudinal.stop.stop_request,
            ccnc_longitudinal.stop.cruise_standstill, gas_override, set_speed_in_units,
            int(CS.out.cruiseState.available), lead_distance, lead_rel_speed, lead_visible, CS.out.vEgo,
            jerk_lower=jerk_lower, jerk_upper=jerk_upper, **({"stop_hold": True} if wind_stop_hold else {})))
        elif (self.CP.carFingerprint == CAR.KIA_NIRO_EV_2ND_GEN and self.CP.safetyConfigs[-1].safetyParam == 0x1895 and
              not acc_enabled and not CC.longActive and CS.out.standstill and CS.out.canValid and not CS.out.canTimeout and
              CS.out.gearShifter == structs.CarState.GearShifter.park):
          can_sends.append(hyundaicanfd.create_niro_parked_acc_control(self.packer, self.CAN))
        else:
          can_sends.append(hyundaicanfd.create_acc_control(self.packer, self.CAN, acc_enabled, self.accel_last, accel, stop_request,
                                                           CC.cruiseControl.override, set_speed_in_units, hud_control,
                                                           camera_scc=bool(self.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC.value), **acc_options))
        self.accel_last = accel
    else:
      # button presses
      if (self.frame - self.last_button_frame) * DT_CTRL > 0.25:
        # cruise cancel
        if CC.cruiseControl.cancel and not suppress_stock_cancel(
            self.CP, CS.out.brakePressed, CC.latActive, stock_fallback=self.gv70_stock_fallback):
          # Here we send ACC message to cancel, not buttons. Don't delay
          if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            if not (self.CP.carFingerprint == CAR.KIA_SORENTO_2024 and lka_steering):
              can_sends.append(hyundaicanfd.create_acc_cancel(self.packer, self.CP, self.CAN, CS.cruise_info))
              self.last_button_frame = self.frame
          elif self.cancel_counter > CANCEL_BUTTON_DELAY_FRAMES:
            can_sends.extend(self.create_standard_canfd_cruise_button(CS, Buttons.CANCEL))

        # cruise standstill resume
        elif CC.cruiseControl.resume:
          if (not self.CP.flags & HyundaiFlags.CANFD_ANGLE_STEERING and
              self.CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.CARNIVAL_ALT_RESUME):
            source = CS.cruise_buttons_alt_msg
            source_age = now_nanos - CS.cruise_buttons_alt_ts_ns
            if (source and CS.cruise_buttons_alt_ts_ns > 0 and 0 <= source_age <= 100_000_000 and
                source["CRUISE_BUTTONS"] == 0 and source["ADAPTIVE_CRUISE_MAIN_BTN"] == 0 and
                source["NORMAL_CRUISE_MAIN_BTN"] == 0 and source["LDA_BTN"] == 0):
              can_sends.append(hyundaicanfd.create_carnival_alt_resume(self.packer, self.CP, self.CAN, source))
              self.last_button_frame = self.frame
          elif self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            pass
          else:
            can_sends.extend(self.create_standard_canfd_cruise_button(CS, Buttons.RES_ACCEL))

    return can_sends
