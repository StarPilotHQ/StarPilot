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

  def update(self, CC, CS, now_nanos):
    can_sends = []
    actuators = CC.actuators
    lat_active = CC.latActive and not CS.out.steerFaultPermanent and abs(CS.out.steeringTorque) < MAX_USER_TORQUE
    # CarState has no access to CarControl in this codebase, and its EPS-refusal
    # debounce has to know whether we are actually asking the EPS to steer.
    CS.lat_active = lat_active

    # Relay physical buttons only. Cancel always wins over a simultaneous pull.
    self.stalk_counter = (self.stalk_counter + 1) % STALK_COUNTER_CYCLE
    can_sends.append(gwmcan.create_buttons_command(
      self.packer,
      self.CAN,
      self.stalk_counter,
      CS.steer_and_ap_stalk_msg,
      cancel_command=CC.cruiseControl.cancel,
      inhibit_enable=CS.out.brakePressed or CS.out.steerFaultPermanent,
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
        if CS.out.cruiseState.standstill and CC.longActive:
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
