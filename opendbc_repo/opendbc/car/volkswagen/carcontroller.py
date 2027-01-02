import numpy as np
from opendbc.car import ACCEL_MAX_TAKEOFF
from opendbc.can import CANPacker
from opendbc.car import Bus, DT_CTRL, structs
from opendbc.car.lateral import apply_driver_steer_torque_limits
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.interfaces import CarControllerBase
from opendbc.car.volkswagen import mebcan, mlbcan, mqbcan, pqcan
from opendbc.car.volkswagen.stock_aol import qualified as stock_aol_qualified
from opendbc.car.volkswagen.long_aol import qualified as long_aol_qualified
from opendbc.car.volkswagen.values import CanBus, CarControllerParams, VolkswagenFlags

VisualAlert = structs.CarControl.HUDControl.VisualAlert
LongCtrlState = structs.CarControl.Actuators.LongControlState


class HCAMitigation:
  """
  Manages HCA fault mitigations for VW/Audi EPS racks:
    * Reduces torque by 1 for a single frame after commanding the same torque value for too long
  """

  def __init__(self, CCP):
    self._max_same_torque_frames = CCP.STEER_TIME_STUCK_TORQUE / (DT_CTRL * CCP.STEER_STEP)
    self._same_torque_frames = 0

  def update(self, apply_torque, apply_torque_last):
    if apply_torque != 0 and apply_torque_last == apply_torque:
      self._same_torque_frames += 1
      if self._same_torque_frames > self._max_same_torque_frames:
        apply_torque -= (1, -1)[apply_torque < 0]
        self._same_torque_frames = 0
    else:
      self._same_torque_frames = 0

    return apply_torque


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.CCP = CarControllerParams(CP)
    self.CAN = CanBus(CP)
    self.packer_pt = CANPacker(dbc_names[Bus.pt])
    self.mqb_hud = dbc_names[Bus.pt] == "vw_mqb"
    self.mute_cluster_takeover = False
    self.mqb_gas_override_ns = 0
    self.aeb_available = not CP.flags & VolkswagenFlags.PQ

    if CP.flags & VolkswagenFlags.MEB:
      self.meb_long_state = mebcan.MebLongStateMachine(self.CP, self.CCP)

    if CP.flags & VolkswagenFlags.PQ:
      self.CCS = pqcan
    elif CP.flags & VolkswagenFlags.MLB:
      self.CCS = mlbcan
    else:
      self.CCS = mqbcan

    self.apply_torque_last = 0
    self.next_aol_ldw_frame = 0
    self.ldw_camera_warning_ns = 0
    self.ldw_cluster_warning_ns = 0
    self.keep_ldw_warning = False
    self.acc_hud_handoff = self.mqb_hud and CP.openpilotLongitudinalControl and self.CAN.ext == self.CAN.cam
    self.acc_hud_stock_ns = 0
    self.acc_hud_next = 0
    self.acc_hud_pending: bytes | None = None
    self.apply_curvature_last = 0.
    self.steering_power_last = 0
    self.accel_last = 0.
    self.lead_icon = mqbcan.LeadIcon(self.CCP.ACC_HUD_STEP * DT_CTRL) if self.mqb_hud and CP.openpilotLongitudinalControl else None
    self.hud_lead_distance_m = 0.
    self.lead_distance_bars_last = None
    self.distance_bar_frame = 0
    self.gra_acc_counter_last = None
    self.hca_mitigation = HCAMitigation(self.CCP)

  def observe_acc_hud_handoff(self, can_packets):
    # While the relay is closed the cluster still sees the radar's ACC_02.
    # Panda can reject several host attempts before switching to VW safety.
    for ts, frames in can_packets:
      for addr, data, src in frames:
        if addr != 0x30C or len(data) != 8:
          continue
        if src == self.CAN.pt + 128:
          self.acc_hud_handoff = False
          return
        if src == self.CAN.pt + 192 and data == self.acc_hud_pending:
          self.acc_hud_pending = None
        if src == self.CAN.pt and ts > self.acc_hud_stock_ns and (addr, data, self.CAN.cam) in frames:
          if mqbcan.volkswagen_mqb_meb_checksum(addr, None, bytearray(data)) == data[0]:
            self.acc_hud_stock_ns = ts
            self.acc_hud_next = (data[1] + 1) & 0xF

  def observe_ldw_handoff(self, can_packets, cam):
    # A zero-torque handoff can expose the camera's continuous Lane Assist warning.
    # Repeatedly clearing it on the next owned HUD frame retriggers the cluster chime.
    self.keep_ldw_warning = False
    now = can_packets[-1][0] if can_packets else 0
    stamp = cam.ts_nanos["ACC_06"]["ACC_Status_ACC"]
    if cam.vl["ACC_06"]["ACC_Status_ACC"] != 7 or not 0 < stamp <= now < stamp + 100_000_000:
      self.ldw_camera_warning_ns = self.ldw_cluster_warning_ns = 0
      return
    for ts, frames in can_packets:
      for addr, data, src in frames:
        if addr == 0x397 and len(data) == 8:
          warning = (data[2] & 0xF) == self.CCP.LDW_MESSAGES["laneAssistUnavailChime"]
          if src == self.CAN.cam:
            self.ldw_camera_warning_ns = ts if warning else 0
          elif src == self.CAN.pt + 128:
            self.ldw_cluster_warning_ns = ts if warning else 0
    # Require both the camera and a real Panda TX echo within two 10 Hz HUD periods.
    self.keep_ldw_warning = all(0 < t <= now < t + 200_000_000 for t in (self.ldw_camera_warning_ns, self.ldw_cluster_warning_ns))

  def update(self, CC, CS, now_nanos):
    _projection = self.learning_projection_observer
    if _projection is not None:
      _projection.begin(CC.actuators.torque, self.frame)
    actuators = CC.actuators
    hud_control = CC.hudControl
    can_sends = []
    # Card finalizes the AOL safety configuration after constructing the controller.
    # Panda forwards stock EPS and LDW whenever it does not own steering.
    mqb_aol = self.mqb_hud and (stock_aol_qualified(self.CP, marked_only=True) or long_aol_qualified(self.CP, marked_only=True))
    # Current TSK can withdraw MAIN before the next controls update.
    main_off = mqb_aol and not CS.out.cruiseState.available
    mqb_override = self.mqb_hud and self.CP.openpilotLongitudinalControl and (
      main_off or CS.gra_stock_values.get("GRA_Abbrechen", 0) or CS.out.gasPressed or CS.out.parkingBrake or
      (CS.out.brakePressed and not CS.out.standstill))
    mqb_acc_fault = self.mqb_hud and self.CP.openpilotLongitudinalControl and CS.out.accFaulted
    # One apply only. Gas always keeps long_active false and both requests inactive.
    driver_override = (0 < self.mqb_gas_override_ns == now_nanos and mqb_override and not main_off and not mqb_acc_fault and
                       CS.out.gasPressed and CC.enabled and not CC.longActive and CC.cruiseControl.override)
    self.mqb_gas_override_ns = 0
    lat_active = CC.latActive and not (main_off or mqb_acc_fault)

    # **** Steering Controls ************************************************ #

    if self.frame % self.CCP.STEER_STEP == 0:
      apply_torque = 0
      if self.CP.flags & VolkswagenFlags.MEB:
        # Logic to avoid HCA refused state:
        #   * steering power as counter and near zero before OP lane assist deactivation
        # MEB rack can be used continuously without time limits
        # maximum real steering angle change ~ 120-130 deg/s

        if lat_active:
          hca_enabled = True
          # compensate the gap between measured and current curvature
          apply_curvature = actuators.curvature + (CS.curvature_meas - CC.currentCurvature)
          apply_curvature = self.CCP.CURVATURE_LIMITS.apply_limits(apply_curvature, self.apply_curvature_last, CS.out.vEgoRaw, CS.curvature_meas,
                                                                   lat_active, self.CCP.STEER_STEP)

          min_power = max(self.steering_power_last - self.CCP.STEERING_POWER_STEP, self.CCP.STEERING_POWER_MIN)
          max_power = min(self.steering_power_last + self.CCP.STEERING_POWER_STEP, self.CCP.STEERING_POWER_MAX)
          target_power_driver = int(np.interp(abs(CS.out.steeringTorque), [self.CCP.STEER_DRIVER_ALLOWANCE, self.CCP.STEER_DRIVER_MAX],
                                                                          [self.CCP.STEERING_POWER_MAX, self.CCP.STEERING_POWER_MIN]))
          target_power = int(np.interp(CS.out.vEgo, [0., 0.5], [self.CCP.STEERING_POWER_MIN, target_power_driver]))
          steering_power = min(max(target_power, min_power), max_power)

        else:
          if self.steering_power_last > 0:  # keep HCA alive until steering power has reduced to zero
            hca_enabled = True
            apply_curvature = float(np.clip(CS.curvature_meas, -self.CCP.CURVATURE_MAX, self.CCP.CURVATURE_MAX))
            steering_power = max(self.steering_power_last - self.CCP.STEERING_POWER_STEP, 0)
          else:
            hca_enabled = False
            apply_curvature = 0.  # inactive curvature
            steering_power = 0

        can_sends.append(mebcan.create_steering_control(self.packer_pt, self.CAN.pt, apply_curvature, hca_enabled, steering_power))
        self.apply_curvature_last = apply_curvature
        self.steering_power_last = steering_power

      else:
        if lat_active:
          new_torque = int(round(actuators.torque * self.CCP.STEER_MAX))
          if _projection is not None:
            _projection.input(new_torque, self.CCP.STEER_MAX, self.apply_torque_last, CS.out.steeringTorque, self.CCP, limiter='driver')
          apply_torque = apply_driver_steer_torque_limits(new_torque, self.apply_torque_last, CS.out.steeringTorque, self.CCP)

        apply_torque = self.hca_mitigation.update(apply_torque, self.apply_torque_last)
        hca_enabled = apply_torque != 0
        self.apply_torque_last = apply_torque
        can_sends.append(self.CCS.create_steering_control(self.packer_pt, self.CAN.pt, apply_torque, hca_enabled))
        if _projection is not None:
          _projection.emit('volkswagen.HCA_TORQUE', apply_torque, hca_enabled, can_sends[-1])

      if self.CP.flags & VolkswagenFlags.STOCK_HCA_PRESENT and (not mqb_aol or (lat_active and apply_torque != 0)):
        # Pacify VW Emergency Assist driver inactivity detection by changing its view of driver steering input torque
        # to the greatest of actual driver input or 2x openpilot's output (1x openpilot output is not enough to
        # consistently reset inactivity detection on straight level roads). See commaai/openpilot#23274 for background.
        ea_simulated_torque = float(np.clip(apply_torque * 2, -self.CCP.STEER_MAX, self.CCP.STEER_MAX))
        if abs(CS.out.steeringTorque) > abs(ea_simulated_torque):
          ea_simulated_torque = CS.out.steeringTorque
        can_sends.append(self.CCS.create_eps_update(self.packer_pt, self.CAN.cam, CS.eps_stock_values, ea_simulated_torque))

    # Emergency Assist intervention
    if self.CP.flags & VolkswagenFlags.MEB and self.CP.flags & VolkswagenFlags.STOCK_KLR_PRESENT:
      # send capacitive steering wheel hands-on message to keep ACC resume active and control Emergency Assist
      # MEB Emergency Assist brake jerks after 30s of continued hands-off time.
      # We send the stock wheeltouch message to start the stock DM timer when openpilot latches the critical driver monitoring alert
      if self.frame % self.CCP.KLR_01_STEP == 0:
        lat_active = lat_active and not CC.driverMonitoringEscalation
        can_sends.append(mebcan.create_capacitive_wheel_touch(self.packer_pt, self.CAN.cam, lat_active, CS.klr_stock_values))
        can_sends.append(mebcan.create_capacitive_wheel_touch(self.packer_pt, self.CAN.pt, lat_active, CS.klr_stock_values))

    # **** Acceleration Controls ******************************************** #

    if self.CP.openpilotLongitudinalControl:
      if self.frame % self.CCP.ACC_CONTROL_STEP == 0:
        if self.CP.flags & VolkswagenFlags.MEB:
          accel = float(np.clip(actuators.accel, self.CCP.ACCEL_MIN, min(ACCEL_MAX_TAKEOFF, 3.0)))
          accel, acc_status, acc_hold_type, braking_to_stop, leaving_standstill = self.meb_long_state.update(CS, CC, accel)
          acc_enabled = self.meb_long_state._long_active(CS, CC)
          can_sends.extend(mebcan.create_acc_accel_control(self.packer_pt, self.CAN.pt, self.CCP, CS.acc_type, acc_enabled,
                                                           accel, acc_status, acc_hold_type, braking_to_stop, leaving_standstill,
                                                           CS.out.vEgoRaw * CV.MS_TO_KPH, CS.travel_assist_available))

        else:
          long_active = CC.longActive and not (mqb_acc_fault or mqb_override)
          allow_transition = long_active if self.mqb_hud else True
          esp_hold = CS.esp_hold_confirmation and not mqb_acc_fault
          stopping = allow_transition and actuators.longControlState == LongCtrlState.stopping
          acc_control = 4 if driver_override else self.CCS.acc_control_value(CS.out.cruiseState.available, CS.out.accFaulted, long_active)
          accel = float(np.clip(actuators.accel, self.CCP.ACCEL_MIN, min(ACCEL_MAX_TAKEOFF, 3.0)) if long_active else 0)
          starting = allow_transition and actuators.longControlState == LongCtrlState.pid and (esp_hold or CS.out.vEgo < 0.25)
          can_sends.extend(self.CCS.create_acc_accel_control(self.packer_pt, self.CAN.pt, CS.acc_type, long_active, accel,
                                                             acc_control, stopping, starting, esp_hold))

        self.accel_last = accel

      #if self.aeb_available:
      #  if self.frame % self.CCP.AEB_CONTROL_STEP == 0:
      #    can_sends.append(self.CCS.create_aeb_control(self.packer_pt, False, False, 0.0))
      #  if self.frame % self.CCP.AEB_HUD_STEP == 0:
      #    can_sends.append(self.CCS.create_aeb_hud(self.packer_pt, False, False))

    # **** HUD Controls ***************************************************** #

    # Retry a missed HUD slot on the next owned HCA frame, then resume the normal cadence.
    ldw_due = self.frame % self.CCP.LDW_STEP == 0
    if mqb_aol:
      ldw_due = (lat_active and self.frame % self.CCP.STEER_STEP == 0 and self.apply_torque_last != 0 and
                 self.frame >= self.next_aol_ldw_frame)
      if ldw_due:
        self.next_aol_ldw_frame = self.frame + self.CCP.LDW_STEP
    if ldw_due:
      hud_alert = 0
      if (hud_control.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw) and
          not (self.mqb_hud and self.mute_cluster_takeover)):
        hud_alert = self.CCP.LDW_MESSAGES["laneAssistTakeOver"]
      elif mqb_aol and self.CP.openpilotLongitudinalControl and self.keep_ldw_warning:
        hud_alert = self.CCP.LDW_MESSAGES["laneAssistUnavailChime"]
      can_sends.append(self.CCS.create_lka_hud_control(self.packer_pt, self.CAN.pt, CS.ldw_stock_values, lat_active,
                                                       CS.out.steeringPressed, hud_alert, hud_control))
    if hud_control.leadDistanceBars != self.lead_distance_bars_last:
      self.distance_bar_frame = self.frame

    if self.frame % self.CCP.ACC_HUD_STEP == 0 and self.CP.openpilotLongitudinalControl:
      if self.CP.flags & VolkswagenFlags.MEB:
        fcw_alert = hud_control.visualAlert == VisualAlert.fcw
        show_distance_bars = self.frame - self.distance_bar_frame < 400
        lead_distance = 0
        if hud_control.leadVisible and self.frame * DT_CTRL > 1.0:
          lead_distance = 8
        can_sends.append(mebcan.create_acc_hud_control(self.packer_pt, self.CAN.pt, self.meb_long_state.acc_status, hud_control.setSpeed * CV.MS_TO_KPH,
                                                       hud_control.leadVisible, hud_control.leadDistanceBars, show_distance_bars,
                                                       lead_distance, fcw_alert))

      else:
        lead_distance = 0
        lead_visible = hud_control.leadVisible and self.frame * DT_CTRL > 1.0
        icon_position = 0
        if self.lead_icon is not None and CS.upscale_lead_car_signal:
          icon_position = self.lead_icon.update(self.hud_lead_distance_m if lead_visible else 0., CS.out.vEgo)
        if lead_visible:
          lead_distance = icon_position if CS.upscale_lead_car_signal and icon_position > 0 else (512 if CS.upscale_lead_car_signal else 8)
        acc_hud_status = 4 if driver_override else self.CCS.acc_hud_status_value(
          CS.out.cruiseState.available, CS.out.accFaulted, CC.longActive and not mqb_override)
        # FIXME: PQ may need to use the on-the-wire mph/kmh toggle to fix rounding errors
        # FIXME: Detect clusters with vEgoCluster offsets and apply an identical vCruiseCluster offset
        set_speed = hud_control.setSpeed * CV.MS_TO_KPH
        if self.acc_hud_handoff:
          # Never retry an unconfirmed counter. Accept stock data for at most two HUD periods.
          if self.acc_hud_pending is not None or self.frame >= 100:
            self.acc_hud_handoff = False
          elif 0 < self.acc_hud_stock_ns <= now_nanos < self.acc_hud_stock_ns + 120_000_000:
            self.packer_pt.counters[0x30C] = self.acc_hud_next
        hud = self.CCS.create_acc_hud_control(self.packer_pt, self.CAN.pt, acc_hud_status, set_speed,
                                              lead_distance, hud_control.leadDistanceBars)
        if self.acc_hud_handoff:
          self.acc_hud_pending = hud[1]
        can_sends.append(hud)

    # **** Stock ACC Button Controls **************************************** #

    gra_send_ready = self.CP.pcmCruise and CS.gra_stock_values["COUNTER"] != self.gra_acc_counter_last
    if gra_send_ready and (CC.cruiseControl.cancel or CC.cruiseControl.resume):
      button_control = mebcan.create_acc_buttons_control if self.CP.flags & VolkswagenFlags.MEB else self.CCS.create_acc_buttons_control
      can_sends.append(button_control(self.packer_pt, self.CAN.ext, CS.gra_stock_values,
                                                           cancel=CC.cruiseControl.cancel, resume=CC.cruiseControl.resume))

    new_actuators = actuators.as_builder()
    new_actuators.torque = self.apply_torque_last / self.CCP.STEER_MAX
    new_actuators.torqueOutputCan = self.apply_torque_last
    new_actuators.curvature = self.apply_curvature_last
    new_actuators.accel = self.accel_last

    self.lead_distance_bars_last = hud_control.leadDistanceBars
    self.gra_acc_counter_last = CS.gra_stock_values["COUNTER"]
    self.frame += 1
    if _projection is not None:
      _projection.finish(new_actuators.torque)
    return new_actuators, can_sends
