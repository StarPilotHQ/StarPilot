import os
import time

from opendbc.can import CANPacker
from opendbc.car import Bus, DT_CTRL
from opendbc.car.lateral import apply_meas_steer_torque_limits
from opendbc.car.chrysler import chryslercan
from opendbc.car.chrysler.aol_contract import qualified as aol_qualified
from opendbc.car.chrysler.brake_hold import brake_hold_supported, create_das_3_command
from opendbc.car.chrysler.pacifica_eco import PacificaHybridEcoPacer, pacifica_hybrid_eco_mph
from opendbc.car.chrysler.values import CUSW_CARS, RAM_CARS, RAM_DT, CarControllerParams, ChryslerFlags
from opendbc.car.structs import CarState
from opendbc.car.interfaces import CarControllerBase


# Zero-torque time after a bad CRUISE_BUTTONS checksum. Covers three 10 Hz pandaStates reports.
BUTTON_FAULT_HOLD_TIME = 0.3  # s


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.apply_torque_last = 0

    self.hud_count = 0
    self.last_lkas_falling_edge = 0
    self.lkas_control_bit_prev = False
    self.last_button_frame = 0
    self.button_checksum_fail_nanos = 0
    self.steer_hold_until_frame = 0
    self.pacifica_eco = PacificaHybridEcoPacer(pacifica_hybrid_eco_mph(CP))
    self.jeep_hold_replay = "REPLAY" in os.environ
    self.jeep_decel = -2.0
    self.last_das_3_counter = -1
    self.jeep_hold_cancelled = False
    self.jeep_cruise_was_active = False

    self.packer = CANPacker(dbc_names[Bus.pt])
    self.params = CarControllerParams(CP)

  def update(self, CC, CS, now_nanos):
    _projection = self.learning_projection_observer
    if _projection is not None:
      _projection.begin(CC.actuators.torque, self.frame)
    can_sends = []

    lkas_active = CC.latActive and self.lkas_control_bit_prev

    # cruise buttons
    das_bus = 2 if self.CP.carFingerprint in RAM_CARS else 0
    pause_stock_acc = bool(aol_qualified(self.CP, marked_only=True) and
      CS.aol_pause_longitudinal and 0 < CS.aol_pause_longitudinal_stamp_ns <= now_nanos and
      now_nanos - CS.aol_pause_longitudinal_stamp_ns <= 30_000_000 and
      CS.out.canValid and not CS.out.canTimeout)
    can_send_button = (self.frame - self.last_button_frame) * DT_CTRL > 0.05
    sent_button = False

    if can_send_button:
      # ACC cancellation
      if CC.cruiseControl.cancel or (pause_stock_acc and CS.out.cruiseState.enabled):
        self.last_button_frame = self.frame
        sent_button = True
        can_sends.append(chryslercan.create_cruise_buttons(self.packer, CS.button_counter + 1, das_bus, cancel=True))

      # ACC resume from standstill
      elif (CC.cruiseControl.resume and not pause_stock_acc and
            (not aol_qualified(self.CP, marked_only=True) or CS.out.cruiseState.enabled)):
        self.last_button_frame = self.frame
        sent_button = True
        can_sends.append(chryslercan.create_cruise_buttons(self.packer, CS.button_counter + 1, das_bus, resume=True))

    # Pacifica Hybrid ACC Eco: remember max cruise speed and pace stock ACC via ACC_Decel / ACC_Accel
    eco_cmd, eco_offset = self.pacifica_eco.update(
      self.frame,
      DT_CTRL,
      enabled=CS.out.cruiseState.enabled,
      can_valid=CS.out.canValid and not CS.out.canTimeout,
      button_counter=CS.button_counter,
      v_ego_ms=CS.out.vEgo,
      acc_speed_ms=CS.out.cruiseState.speed,
      gas_pressed=CS.out.gasPressed,
      brake_pressed=CS.out.brakePressed,
      pause_stock_acc=pause_stock_acc,
      can_send_button=not (sent_button or CC.cruiseControl.cancel or CC.cruiseControl.resume),
      driver_accel=CS.cruise_buttons["accel"],
      driver_decel=CS.cruise_buttons["decel"],
      driver_resume=CS.cruise_buttons["resume"],
      driver_cancel=CS.cruise_buttons["cancel"],
    )
    if eco_cmd == "decel":
      can_sends.append(chryslercan.create_cruise_buttons(self.packer, CS.button_counter + eco_offset, das_bus, decel=True))
    elif eco_cmd == "accel":
      can_sends.append(chryslercan.create_cruise_buttons(self.packer, CS.button_counter + eco_offset, das_bus, accel=True))

    # HUD alerts
    if self.frame % 25 == 0:
      if CS.lkas_car_model != -1:
        can_sends.append(chryslercan.create_lkas_hud(self.packer, self.CP, lkas_active, CC.hudControl.visualAlert,
                                                     self.hud_count, CS.lkas_car_model, CS.auto_high_beam))
        self.hud_count += 1

    # With ACC off, the panda revokes AOL lateral permission on a bad CRUISE_BUTTONS checksum, and we
    # only learn that from the next pandaStates. Blocked torque commands never reach the EPS, which
    # then faults. Zero-torque commands are always allowed, so send those, then ramp up with the panda.
    if CS.button_checksum_fail_nanos != self.button_checksum_fail_nanos:
      self.button_checksum_fail_nanos = CS.button_checksum_fail_nanos
      if aol_qualified(self.CP, marked_only=True) and not CS.out.cruiseState.enabled:
        self.steer_hold_until_frame = self.frame + int(BUTTON_FAULT_HOLD_TIME / DT_CTRL)

    # steering
    if self.frame % self.params.STEER_STEP == 0:

      # TODO: can we make this more sane? why is it different for all the cars?
      lkas_control_bit = self.lkas_control_bit_prev
      if self.CP.flags & ChryslerFlags.STEERING_SPEED_BYPASS:
        lkas_control_bit = CC.latActive
      elif self.CP.carFingerprint in RAM_DT:
        # Arm in the EPS speed window, then keep the request through lower speeds.
        if self.CP.minEnableSpeed <= CS.out.vEgo <= self.CP.minEnableSpeed + 0.5:
          lkas_control_bit = True
        if self.CP.minEnableSpeed >= 14.5 and CS.out.gearShifter != CarState.GearShifter.drive:
          lkas_control_bit = False
      elif CS.out.vEgo > self.CP.minSteerSpeed:
        lkas_control_bit = True
      elif self.CP.flags & ChryslerFlags.HIGHER_MIN_STEERING_SPEED:
        if CS.out.vEgo < (self.CP.minSteerSpeed - 3.0):
          lkas_control_bit = False
      elif self.CP.carFingerprint in RAM_CARS:
        if CS.out.vEgo < (self.CP.minSteerSpeed - 0.5):
          lkas_control_bit = False
      elif self.CP.carFingerprint in CUSW_CARS:
        if CS.out.vEgo < (self.CP.minSteerSpeed - 2.0):
          lkas_control_bit = False

      # EPS faults if LKAS re-enables too quickly
      lkas_control_bit = lkas_control_bit and (self.frame - self.last_lkas_falling_edge > 200)

      if not lkas_control_bit and self.lkas_control_bit_prev:
        self.last_lkas_falling_edge = self.frame
      self.lkas_control_bit_prev = lkas_control_bit
      CS.lkas_control_bit = lkas_control_bit

      # steer torque
      new_torque = int(round(CC.actuators.torque * self.params.STEER_MAX))
      if _projection is not None:
        _projection.input(new_torque, self.params.STEER_MAX, self.apply_torque_last, CS.out.steeringTorqueEps, self.params, limiter='measured')
      apply_torque = apply_meas_steer_torque_limits(new_torque, self.apply_torque_last, CS.out.steeringTorqueEps, self.params)
      lkas_control_bit_cmd = lkas_control_bit
      if not lkas_active or not lkas_control_bit or self.frame < self.steer_hold_until_frame:
        if self.CP.carFingerprint in CUSW_CARS and self.apply_torque_last != 0:
          # CUSW faults if torque is slammed to zero, ramp down at MAX_RATE_DOWN
          if self.apply_torque_last > 0:
            apply_torque = max(self.apply_torque_last - self.params.STEER_DELTA_DOWN, 0)
          else:
            apply_torque = min(self.apply_torque_last + self.params.STEER_DELTA_DOWN, 0)
          # keep LKAS active on CAN until torque reaches zero
          if apply_torque != 0:
            lkas_control_bit_cmd = True
        else:
          apply_torque = 0
      self.apply_torque_last = apply_torque

      can_sends.append(chryslercan.create_lkas_command(self.packer, self.CP, int(apply_torque), lkas_control_bit_cmd))
      if _projection is not None:
        _projection.emit('chrysler.LKAS_COMMAND', apply_torque, lkas_control_bit_cmd, can_sends[-1])

    if brake_hold_supported(self.CP) and self.CP.safetyConfigs[0].safetyParam == 4:
      withdraw = bool(aol_qualified(self.CP, marked_only=True) and CS.aol_pause_longitudinal and
                      0 < CS.aol_pause_longitudinal_stamp_ns <= now_nanos and
                      now_nanos - CS.aol_pause_longitudinal_stamp_ns <= 30_000_000)
      self.update_jeep_brake_hold(CC, CS, now_nanos, can_sends, withdraw=withdraw)
    else:
      CS.brake_hold = False

    self.frame += 1

    new_actuators = CC.actuators.as_builder()
    new_actuators.torque = self.apply_torque_last / self.params.STEER_MAX
    new_actuators.torqueOutputCan = self.apply_torque_last

    if _projection is not None:
      _projection.finish(new_actuators.torque)
    return new_actuators, can_sends

  def update_jeep_brake_hold(self, CC, CS, now_nanos, can_sends, *, withdraw=False):
    # CAN Event/parser timestamps are BOOTTIME. Card passes MONOTONIC for
    # ordinary live Chrysler controllers, and original CAN time during replay.
    # Select the established replay contract explicitly; never infer an offset
    # or renew the parser's original source timestamp at command time.
    now_boot_ns = now_nanos if self.jeep_hold_replay else time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if (not CS.das_3 or not CS.out.canValid or CS.out.canTimeout or
        not 0 <= now_boot_ns - CS.das_3_timestamp <= 100_000_000):
      CS.brake_hold = False
      return
    counter = int(CS.das_3["COUNTER"])
    changed = counter != self.last_das_3_counter
    self.last_das_3_counter = counter
    active = CS.out.cruiseState.enabled
    if active and not self.jeep_cruise_was_active:
      self.jeep_hold_cancelled = False
    self.jeep_cruise_was_active = active
    if CC.cruiseControl.cancel or CS.jeep_driver_cancel or withdraw:
      self.jeep_hold_cancelled = True
    if self.jeep_hold_cancelled:
      CS.brake_hold = False
      return
    decel = float(CS.das_3["ACC_DECEL"])
    if not CS.brake_hold and CS.out.cruiseState.enabled and decel < -0.5 and CS.out.standstill:
      CS.brake_hold = True
      self.jeep_decel = -2.0
    if (CC.cruiseControl.cancel or CS.jeep_driver_cancel or withdraw or CS.out.gasPressed or CS.out.brakePressed or
        CS.out.gearShifter != CarState.GearShifter.drive or not CS.out.standstill or
        not CS.out.cruiseState.available or CS.out.accFaulted):
      CS.brake_hold = False
      return
    if not CS.brake_hold:
      return
    if CS.out.cruiseState.enabled:
      self.jeep_decel = max(-3.0, min(-0.5, min(self.jeep_decel, decel)))
      return
    can_sends.append(create_das_3_command(self.packer, 2 if changed else 3, self.jeep_decel, CS.das_3))
    if self.frame % 10 == 0:
      can_sends.append(chryslercan.create_cruise_buttons(self.packer, CS.button_counter + 1, 0, resume=True))
