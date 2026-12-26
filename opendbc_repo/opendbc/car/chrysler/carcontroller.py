import os
import time

import numpy as np

from opendbc.can import CANPacker
from opendbc.car import Bus, DT_CTRL, structs
from opendbc.car.carlog import carlog
from opendbc.car.lateral import apply_meas_steer_torque_limits
from opendbc.car.chrysler import chryslercan
from opendbc.car.chrysler.aol_contract import qualified as aol_qualified
from opendbc.car.chrysler.brake_hold import brake_hold_supported, create_das_3_command
from opendbc.car.chrysler.pacifica_eco import PacificaHybridEcoPacer, pacifica_hybrid_eco_mph
from opendbc.car.chrysler.wk2_das3_tx import DAS3_GAP_MAX_NS, DAS3_GAP_MIN_NS, Das3TxMode, effective_das3_tx_mode
from opendbc.car.chrysler.values import (
  CUSW_CARS, RAM_CARS, RAM_DT, WK2_2019, CarControllerParams, ChryslerFlags,
  WK2_2019_BRAKE_ENTER, WK2_2019_BRAKE_EXIT, WK2_2019_STANDSTILL_DECEL,
  WK2_2019_TORQUE_BASE_V, WK2_2019_TORQUE_GAIN_V, WK2_2019_TORQUE_SPEED_BP,
)
from opendbc.car.structs import CarState
from opendbc.car.interfaces import CarControllerBase

LongCtrlState = structs.CarControl.Actuators.LongControlState


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.apply_torque_last = 0
    self.accel_last = 0.0

    self.hud_count = 0
    self.last_lkas_falling_edge = 0
    self.lkas_control_bit_prev = False
    self.last_button_frame = 0
    self.pacifica_eco = PacificaHybridEcoPacer(pacifica_hybrid_eco_mph(CP))
    self.jeep_hold_replay = "REPLAY" in os.environ
    self.jeep_decel = -2.0
    self.last_das_3_counter = -1
    # Gap-timed DAS_3: one frame per stock counter, requested once the stock frame is 3-12 ms old.
    self.das3_gap_pending = False
    self.jeep_hold_cancelled = False
    self.jeep_cruise_was_active = False
    self.jeep_long_braking = False
    self.jeep_long_standstill_hold = False
    self.jeep_long_state = "normal"
    self.wk2_long = CP.carFingerprint in WK2_2019 and CP.openpilotLongitudinalControl
    # Set (never cleared) by card's bus-0 CAN health watchdog: our DAS_3 stays off the bus, even the standstill hold.
    self.can_health_yield = False
    # Build-time DAS_3 TX mode (Wk2Das3TxMode). Default: StarPilot owns DAS_3, one frame per stock counter.
    self.das3_tx_mode = effective_das3_tx_mode()
    self.last_update_nanos = 0

    self.packer = CANPacker(dbc_names[Bus.pt])
    self.params = CarControllerParams(CP)

  def update(self, CC, CS, now_nanos):
    _projection = self.learning_projection_observer
    if _projection is not None:
      _projection.begin(CC.actuators.torque, self.frame)
    can_sends = []

    # WK2 alpha long: panda hands steering to the factory camera after 100 ms without our LKAS_COMMAND.
    # Re-enter as after a falling edge, from zero torque and behind the EPS re-enable lockout.
    if self.wk2_long and self.last_update_nanos and now_nanos - self.last_update_nanos > 100_000_000:
      self.apply_torque_last = 0
      self.lkas_control_bit_prev = False
      self.last_lkas_falling_edge = self.frame
    self.last_update_nanos = now_nanos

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
    if self.pacifica_eco.max_future_speed_mph > 0:
      cruise_buttons = getattr(CS, "cruise_buttons", None) or {}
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
        driver_accel=bool(cruise_buttons.get("accel")),
        driver_decel=bool(cruise_buttons.get("decel")),
        driver_resume=bool(cruise_buttons.get("resume")),
        driver_cancel=bool(cruise_buttons.get("cancel")),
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

      # steer torque
      new_torque = int(round(CC.actuators.torque * self.params.STEER_MAX))
      if _projection is not None:
        _projection.input(new_torque, self.params.STEER_MAX, self.apply_torque_last, CS.out.steeringTorqueEps, self.params, limiter='measured')
      apply_torque = apply_meas_steer_torque_limits(new_torque, self.apply_torque_last, CS.out.steeringTorqueEps, self.params)
      if not lkas_active or not lkas_control_bit:
        apply_torque = 0
      self.apply_torque_last = apply_torque

      can_sends.append(chryslercan.create_lkas_command(self.packer, self.CP, int(apply_torque), lkas_control_bit))
      if _projection is not None:
        _projection.emit('chrysler.LKAS_COMMAND', apply_torque, lkas_control_bit, can_sends[-1])

    # WK2 2019 alpha-long only: replace DAS_3 while engaged. No other Chrysler fingerprint.
    if self.wk2_long:
      CS.brake_hold = False
      self.update_jeep_wk2_2019_long(CC, CS, now_nanos, can_sends)
    elif brake_hold_supported(self.CP) and self.CP.safetyConfigs[0].safetyParam == 4:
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
    if self.wk2_long:
      new_actuators.accel = self.accel_last

    if _projection is not None:
      _projection.finish(new_actuators.torque)
    return new_actuators, can_sends

  def update_jeep_wk2_2019_long(self, CC, CS, now_nanos, can_sends):
    """WK2 2019-21 cooperative DAS_3 longitudinal commands."""
    if self.frame % self.params.LONG_STEP != 0:
      return
    if self.jeep_hold_replay:
      now_boot_ns = now_nanos
    else:
      clock = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
      now_boot_ns = time.clock_gettime_ns(clock)
    if self.das3_tx_mode not in (Das3TxMode.LEGACY, Das3TxMode.GAP_TIMED) or self.can_health_yield:
      # Stock owns DAS_3 only on an explicit yield build or after the bus-0 health latch. Resetting the state keeps a
      # later hand-back free of stale braking.
      self.accel_last = 0.0
      self.jeep_long_braking = False
      self.jeep_long_standstill_hold = False
      self.das3_gap_pending = False
      CS.brake_hold = False
      self._log_long_state("yield to stock (CAN bus errors)" if self.can_health_yield else "yield to stock (DAS_3 TX mode)")
      return
    if (not CS.das_3 or not CS.out.canValid or CS.out.canTimeout or
        not 0 <= now_boot_ns - CS.das_3_timestamp <= 100_000_000):
      self.accel_last = 0.0
      self.jeep_long_braking = False
      self.das3_gap_pending = False
      self._log_long_state("no fresh stock DAS_3, not sending")
      return

    counter = int(CS.das_3["COUNTER"])
    changed = counter != self.last_das_3_counter
    self.last_das_3_counter = counter
    if changed:
      self.das3_gap_pending = True

    # Engaged: our DAS_3 follows each stock radar frame on bus 0 (the radar cannot be blocked).
    # Disengaged: stock ACC keeps the bus until it releases a standstill, then this hold bridges it.
    long_active = bool(CC.longActive and CC.enabled)
    stock = CS.das_3
    if not long_active:
      self.accel_last = 0.0
      self.jeep_long_braking = False
      self._disengaged_standstill_hold(CC, CS, can_sends, stock, now_boot_ns)
      self._log_long_state("disengaged standstill hold" if CS.brake_hold else "disengaged")
      return
    self.jeep_long_standstill_hold = False
    stock_decel_req = int(stock["ACC_DECEL_REQ"])
    stock_braking = bool(stock["ACC_ACTIVE"]) and stock_decel_req == 1
    stock_accel = float(stock["ACC_DECEL"])

    # OEM collision handling owns DAS_3: stop replacing it so the stock warning and braking
    # reach the ESC unmodified. Hard stock braking yields even without ACC_ACTIVE (AEB need not
    # set it). Panda safety enforces the same yield.
    if (CS.out.stockFcw or stock["COLLISION_BRK_PREP"] or stock["ACC_FAULTED"] or stock_decel_req > 1 or
        (stock_decel_req == 1 and stock_accel < self.params.ACCEL_MIN)):
      if stock_decel_req == 1:
        # Resume from the stock request so the hand-back does not step the brakes.
        self.accel_last = max(self.params.ACCEL_MIN, min(self.accel_last, stock_accel))
        self.jeep_long_braking = True
      else:
        # Never resume a pre-warning acceleration after the stock system took over.
        self.accel_last = min(self.accel_last, 0.0)
      reason = (f"fcw={int(CS.out.stockFcw)} brk_prep={int(stock['COLLISION_BRK_PREP'])} faulted={int(stock['ACC_FAULTED'])} " +
                f"decel_req={stock_decel_req} decel={stock_accel:.2f}")
      self.das3_gap_pending = False
      self._log_long_state(f"yield to stock ({reason})")
      return

    actuators = CC.actuators
    standstill = CS.out.standstill
    stopping = actuators.longControlState == LongCtrlState.stopping
    starting = (actuators.longControlState == LongCtrlState.starting or
                (actuators.longControlState == LongCtrlState.pid and standstill))
    accel = float(actuators.accel)
    if stopping and standstill:
      accel = min(accel, WK2_2019_STANDSTILL_DECEL)
    accel = max(self.params.ACCEL_MIN, min(self.params.ACCEL_MAX, accel))
    max_delta = 0.1 * self.params.LONG_STEP
    accel = max(self.accel_last - max_delta, min(self.accel_last + max_delta, accel))
    stock_floor = stock_braking and not standstill
    if stock_floor:
      # Any stock braking request is a floor. A torque frame or lighter braking while the stock
      # ACC brakes makes the ACC module fault. Do not rate limit into it.
      accel = min(accel, stock_accel)
    self.accel_last = accel
    self._log_long_state("stock braking floor" if stock_floor else "normal")

    if stock_floor or accel < WK2_2019_BRAKE_ENTER:
      self.jeep_long_braking = True
    elif accel > WK2_2019_BRAKE_EXIT:
      self.jeep_long_braking = False

    v_ego = CS.out.vEgo
    torque = (np.interp(v_ego, WK2_2019_TORQUE_SPEED_BP, WK2_2019_TORQUE_BASE_V) +
              np.interp(v_ego, WK2_2019_TORQUE_SPEED_BP, WK2_2019_TORQUE_GAIN_V) * accel)
    torque = float(max(self.params.TORQUE_MIN, min(self.params.TORQUE_MAX, torque)))

    # One DAS_3 per stock radar frame, placed in the inter-frame gap so it does not collide with the radar.
    if self._das3_gap_send_ready(CS, now_boot_ns):
      can_sends.append(chryslercan.create_das_3_long_command(
        self.packer, 2, stock,
        braking=self.jeep_long_braking, accel=accel, torque=torque, stopping=stopping, starting=starting,
      ))
    # Resume button helps OEM leave standstill when starting from a stop (provisional).
    if starting and self.frame % 10 == 0:
      can_sends.append(chryslercan.create_cruise_buttons(self.packer, CS.button_counter + 1, 0, resume=True))

  def _das3_now_ns(self, replay_now_ns):
    if self.jeep_hold_replay:
      return replay_now_ns
    clock = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
    return time.clock_gettime_ns(clock)

  def _das3_await_gap(self, CS, now_boot_ns):
    """Wait only until a pending stock frame is 3 ms old. Replay keeps the passed clock."""
    if self.jeep_hold_replay or not self.das3_gap_pending or CS.das_3_timestamp <= 0:
      return now_boot_ns
    age_ns = now_boot_ns - CS.das_3_timestamp
    if not 0 <= age_ns < DAS3_GAP_MIN_NS:
      return now_boot_ns
    deadline_ns = CS.das_3_timestamp + DAS3_GAP_MIN_NS
    # A stuck clock must not stall card. The stock period is 20 ms, so a few ms is enough.
    stop_ns = now_boot_ns + DAS3_GAP_MIN_NS + 2_000_000
    while now_boot_ns < deadline_ns and now_boot_ns < stop_ns:
      time.sleep(min(deadline_ns - now_boot_ns, 500_000) / 1e9)
      now_boot_ns = self._das3_now_ns(now_boot_ns)
    return now_boot_ns

  def _das3_gap_ready(self, age_ns):
    """Send once while the pending stock frame is 3-12 ms old.

    A cycle that is still too early stays pending. A cycle that is already past the window drops
    this counter instead of transmitting late.
    """
    if not self.das3_gap_pending:
      return False
    if age_ns < DAS3_GAP_MIN_NS:
      return False
    self.das3_gap_pending = False
    return age_ns <= DAS3_GAP_MAX_NS

  def _das3_gap_send_ready(self, CS, now_boot_ns):
    now_boot_ns = self._das3_await_gap(CS, now_boot_ns)
    return self._das3_gap_ready(now_boot_ns - CS.das_3_timestamp)

  def _log_long_state(self, state):
    """Edge-triggered so post-drive analysis sees every yield, floor and hold without per-frame spam."""
    if state != self.jeep_long_state:
      carlog.warning(f"wk2 long: {self.jeep_long_state} -> {state}")
      self.jeep_long_state = state

  def _disengaged_standstill_hold(self, CC, CS, can_sends, stock, now_boot_ns):
    """Bridge the factory 2 s ACC stop timeout while alpha long is selected but not engaged."""
    out = CS.out
    cancel = bool(CC.cruiseControl.cancel or CS.jeep_driver_cancel)
    if (cancel or out.gasPressed or out.brakePressed or not out.standstill or
        out.gearShifter not in (CarState.GearShifter.drive, CarState.GearShifter.low) or out.accFaulted):
      self.jeep_long_standstill_hold = False
      CS.brake_hold = False
      return
    stock_holding = bool(stock["ACC_ACTIVE"]) and int(stock["ACC_DECEL_REQ"]) == 1
    if stock_holding:
      self.jeep_long_standstill_hold = True
      CS.brake_hold = False
      return
    if not self.jeep_long_standstill_hold:
      CS.brake_hold = False
      return
    CS.brake_hold = True
    if self._das3_gap_send_ready(CS, now_boot_ns):
      can_sends.append(chryslercan.create_das_3_long_command(
        self.packer, 2, stock,
        braking=True, accel=WK2_2019_STANDSTILL_DECEL, torque=self.params.TORQUE_MIN,
        stopping=True, starting=False,
      ))

  def update_jeep_brake_hold(self, CC, CS, now_nanos, can_sends, *, withdraw=False):
    # CAN Event/parser timestamps are BOOTTIME. Card passes MONOTONIC for
    # ordinary live Chrysler controllers, and original CAN time during replay.
    # Select the established replay contract explicitly; never infer an offset
    # or renew the parser's original source timestamp at command time.
    if self.jeep_hold_replay:
      now_boot_ns = now_nanos
    else:
      # CLOCK_BOOTTIME is Linux-only; host unit tests on macOS use MONOTONIC.
      clock = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
      now_boot_ns = time.clock_gettime_ns(clock)
    if (not CS.das_3 or not CS.out.canValid or CS.out.canTimeout or
        not 0 <= now_boot_ns - CS.das_3_timestamp <= 100_000_000):
      CS.brake_hold = False
      return
    counter = int(CS.das_3["COUNTER"])
    changed = counter != self.last_das_3_counter
    self.last_das_3_counter = counter
    if changed:
      self.das3_gap_pending = True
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
    if self._das3_gap_send_ready(CS, now_boot_ns):
      can_sends.append(create_das_3_command(self.packer, 2, self.jeep_decel, CS.das_3))
    if self.frame % 10 == 0:
      can_sends.append(chryslercan.create_cruise_buttons(self.packer, CS.button_counter + 1, 0, resume=True))
