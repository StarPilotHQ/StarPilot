import numpy as np
from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.lateral import apply_meas_steer_torque_limits
from opendbc.car.interfaces import CarControllerBase
from opendbc.car.gwm import gwmcan
from opendbc.car.gwm.values import CarControllerParams

LongCtrlState = structs.CarControl.Actuators.LongControlState

MAX_USER_TORQUE = 100  # 1.0 Nm

STALK_COUNTER_CYCLE = 15
DOUBLE_PULL_NS = 350_000_000

# Stop & Go: the ACC ECU deactivates at a standstill (CRUISE_STATE_2 drops to 1 or
# 2) and waits for a stalk pull. It gives up again ~4 s after re-engaging if the
# car has not moved, so the pulse repeats while the planner still wants to go.
RESUME_PULSE_FRAMES = 20       # 0.2 s at 100 Hz
RESUME_RETRY_FRAMES = 50       # 0.5 s at 100 Hz
RESUME_ACCEL_THRESHOLD = 0.05  # m/s^2


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.params = CarControllerParams(self.CP)
    self.packer = CANPacker(dbc_names[Bus.pt])
    self.CAN = gwmcan.CanBus(CP)
    self.apply_torque_last = 0
    self.accel = 0.0

    # Free-running counter for the intercepted stalk stream. The panda fwd hook
    # blocks the stock STEER_AND_AP_STALK from reaching the camera, so openpilot
    # owns that stream exclusively and must provide a perfectly continuous
    # counter sequence at 100 Hz (independent of stock message phase/jitter).
    # The sequence wraps at STALK_COUNTER_CYCLE, matching the stock stalk.
    self.stalk_counter = 0
    self.last_pull_ns = None
    self.pull_held = False
    self.skip_camera_pull = False

    self.resume_pulse = 0
    self.resume_cooldown = 0

  def update_resume(self, CC, CS):
    if CS.auto_resume and CS.out.standstill:
      # The port has a recorded uphill rollback. Require a driver pull on grades or without a pitch estimate.
      near_level = len(CC.orientationNED) == 3 and abs(CC.orientationNED[1]) < 0.02
      if not near_level or not CC.longActive or CC.cruiseControl.cancel or CC.driverMonitoringEscalation or CS.out.gasPressed:
        CS.auto_resume = False
    allowed = (self.CP.openpilotLongitudinalControl and CC.longActive and CS.auto_resume and CS.out.standstill and
               not CS.steer_and_ap_stalk_msg["AP_ENABLE_COMMAND"] and
               CC.actuators.accel > RESUME_ACCEL_THRESHOLD and CS.cruise_state_2 in (1, 2))
    self.resume_cooldown = max(self.resume_cooldown - 1, 0)
    if not allowed:
      self.resume_pulse = 0
    elif self.resume_pulse == 0 and self.resume_cooldown == 0:
      self.resume_pulse = RESUME_PULSE_FRAMES
    if self.resume_pulse == 0:
      return False
    self.resume_pulse -= 1
    self.resume_cooldown = RESUME_RETRY_FRAMES
    return True

  def update(self, CC, CS, now_nanos):
    can_sends = []
    actuators = CC.actuators
    lat_active = CC.latActive and not CS.out.steerFaultPermanent and abs(CS.out.steeringTorque) < MAX_USER_TORQUE
    # CarState has no access to CarControl in this codebase, and its EPS-refusal
    # debounce has to know whether we are actually asking the EPS to steer.
    CS.lat_active = lat_active

    # One pull selects ACC. A rapid second pull also asks the camera to steer.
    # Keep the physical input for StarPilot, but send only the ACC pull to the camera.
    stalk = CS.steer_and_ap_stalk_msg
    pull = bool(stalk["AP_ENABLE_COMMAND"])
    if CC.cruiseControl.cancel or stalk["AP_CANCEL_COMMAND"] or CS.out.brakePressed or CS.out.steerFaultPermanent:
      self.last_pull_ns = None
      self.skip_camera_pull = pull and self.CP.openpilotLongitudinalControl
    elif pull and not self.pull_held:
      self.skip_camera_pull = (self.CP.openpilotLongitudinalControl and CS.out.cruiseState.enabled and not CS.out.standstill and
                               self.last_pull_ns is not None and 0 < now_nanos - self.last_pull_ns <= DOUBLE_PULL_NS)
      self.last_pull_ns = now_nanos
    elif not pull:
      self.skip_camera_pull = False
    self.pull_held = pull
    self.stalk_counter = (self.stalk_counter + 1) % STALK_COUNTER_CYCLE
    can_sends.append(gwmcan.create_buttons_command(
      self.packer,
      self.CAN,
      self.stalk_counter,
      stalk,
      cancel_command=CC.cruiseControl.cancel,
      inhibit_enable=self.skip_camera_pull or CS.out.brakePressed or CS.out.steerFaultPermanent,
      resume_command=self.update_resume(CC, CS),
    ))

    if self.frame % 2 == 0:  # 50 Hz

      # Steer command
      new_torque = int(round(actuators.torque * self.params.STEER_MAX))
      apply_torque = apply_meas_steer_torque_limits(new_torque, self.apply_torque_last, CS.out.steeringTorqueEps, self.params)
      # Prevent sending the same 'apply_torque = 1' torque repeatedly, as it can cause EPS faults.
      if abs(apply_torque) == 1:
        apply_torque = apply_torque * 2
      if not lat_active:
        apply_torque = 0
      can_sends.append(gwmcan.create_steer_command(
        self.packer,
        self.CAN,
        camera_stock_values=CS.camera_stock_values,
        steer=apply_torque,
        steer_req=lat_active,
      ))
      self.apply_torque_last = apply_torque

      # Longitudinal control - structure from Sato's original port: pass the
      # normalized desired accel straight through; the pure-integral tuning in
      # interface.py is what keeps the command smooth (no shaping needed here).
      if self.CP.openpilotLongitudinalControl:
        standstill = actuators.longControlState == LongCtrlState.stopping
        self.accel = float(np.clip(actuators.accel, CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX))
        # Hold through the pull until the ACC ECU reports active. A pull alone is not an acknowledgement.
        waiting = CS.out.standstill and ((CS.wait_for_driver and not CS.auto_resume) or CS.cruise_state_2 < 3)
        if (CS.out.cruiseState.standstill or waiting) and CC.longActive:
          standstill = True
          self.accel = min(self.accel, self.CP.stopAccel)
        if self.accel < 0:
          accel = -abs(self.accel / CarControllerParams.ACCEL_MIN)
        else:
          accel = self.accel / CarControllerParams.ACCEL_MAX
        can_sends.append(gwmcan.create_longitudinal_command(
          self.packer,
          self.CAN,
          longitudinal_stock_values=CS.longitudinal_stock_values,
          accel=accel,
          active=CC.longActive,
          standstill=standstill,
        ))

    if self.frame % 5 == 0:  # 20 Hz
      can_sends.append(gwmcan.create_hud_command(
        self.packer,
        self.CAN,
        hud_stock_values=CS.hud_stock_values,
        steer_required=CC.latActive,
      ))

    new_actuators = actuators.as_builder()
    new_actuators.torque = self.apply_torque_last / self.params.STEER_MAX
    new_actuators.torqueOutputCan = self.apply_torque_last
    new_actuators.accel = self.accel

    self.frame += 1
    return new_actuators, can_sends
