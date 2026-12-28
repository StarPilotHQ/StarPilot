import time
import numpy as np
from opendbc.car import ACCEL_MAX_TAKEOFF
from opendbc.can import CANPacker
from opendbc.car import Bus
from opendbc.car.lateral import apply_steer_angle_limits_vm
from opendbc.car.interfaces import CarControllerBase
from opendbc.car.tesla.teslacan import TeslaCAN
from opendbc.car.tesla.preap.stock import PreAPStockCarController
from opendbc.car.tesla.hw1 import HW1CarController
from opendbc.car.tesla.values import CAR, CarControllerParams, STEER_THRESHOLD, TeslaSafetyFlags
from opendbc.car.tesla.coop_steering import CooperativeSteeringController, STEER_OVERRIDE_MIN_TORQUE
from opendbc.car.vehicle_model import VehicleModel
from opendbc.car.tesla.speed_sync import SpeedSynchronizer, selected as speed_sync_selected, sync_controller


def get_safety_CP():
  # We use the TESLA_MODEL_Y platform for lateral limiting to match safety
  # A Model 3 at 40 m/s using the Model Y limits sees a <0.3% difference in max angle (from curvature factor)
  from opendbc.car.tesla.interface import CarInterface
  return CarInterface.get_non_essential_params("TESLA_MODEL_Y")


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.speed_sync = SpeedSynchronizer() if speed_sync_selected(CP) else None
    if CP.carFingerprint == CAR.TESLA_MODEL_S_PREAP:
      self.preap = PreAPStockCarController(dbc_names, CP)
      return
    if CP.carFingerprint in (CAR.TESLA_MODEL_S_HW1, CAR.TESLA_MODEL_S_HW3):
      self.hw1 = HW1CarController(dbc_names, CP)
      return
    self.apply_angle_last = 0
    self.filtered_turn_angle = None
    self.turn_lead = 0.0
    self.last_accelerator_pressed_ns = 0
    self.coop_steer = CooperativeSteeringController()
    self.coop_enabled = (CP.carFingerprint in (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y) and
                                bool(CP.safetyConfigs[0].safetyParam & TeslaSafetyFlags.COOP_STEERING))
    self.steering_limit_info = {}
    self.packer = CANPacker(dbc_names[Bus.party])
    self.tesla_can = TeslaCAN(CP, self.packer)

    # Vehicle model used for lateral limiting
    self.VM = VehicleModel(get_safety_CP())

  def _turn_target(self, target, state, active):
    if (not active or state.steeringPressed or abs(state.steeringTorque) >= STEER_THRESHOLD or
        state.steerFaultTemporary or state.steerFaultPermanent or not state.canValid or state.canTimeout or
        not 2.0 < state.vEgo < 10.0):
      self.filtered_turn_angle = None
      self.turn_lead = 0.0
      return target

    if self.filtered_turn_angle is None:
      self.filtered_turn_angle = target
    # Lead turn-in only. Let the original target control the unwind.
    self.filtered_turn_angle += (target - self.filtered_turn_angle) / 6.0
    lead = target - self.filtered_turn_angle
    error = target - state.steeringAngleDeg
    tracking = (abs(state.steeringTorque) <= STEER_OVERRIDE_MIN_TORQUE and not state.steeringDisengage and
                lead * target > 0.0 and lead * error > 0.0 and target * state.steeringAngleDeg > 0.0 and
                (int(getattr(state, 'leftBlinker', False)) - int(getattr(state, 'rightBlinker', False))) * target > 0.0 and
                not state.brakePressed and not (state.leftBlindspot or state.rightBlindspot))
    # Release residual offset only after the driver's torque returns to neutral.
    if (abs(state.steeringTorque) <= STEER_OVERRIDE_MIN_TORQUE and not state.steeringDisengage and
        self.coop_steer.angle_override * error < 0.0 and abs(error) > 5.0):
      release = 1.2 if tracking else .6
      self.coop_steer.unwind_override_angle(float(np.clip(-error * .05, -release, release)))
    if lead * target <= 0.0 or lead * error <= 0.0:
      self.turn_lead = 0.0
      return target

    turn = float(np.clip((abs(target) - 12.0) / 30.0, 0.0, 1.0))
    speed = min(1.0, state.vEgo - 2.0, (10.0 - state.vEgo) / 3.0)
    correction = min(abs(lead), abs(error) * 0.65, 12.0)
    desired = float(np.copysign(correction * turn * speed, lead))
    step = 1.2 if tracking else .6
    self.turn_lead += float(np.clip(desired - self.turn_lead, -step, step))
    if self.turn_lead * lead < 0.0:
      self.turn_lead = 0.0
    return target + self.turn_lead

  def update(self, CC, CS, now_nanos):
    if self.CP.carFingerprint == CAR.TESLA_MODEL_S_PREAP:
      CS.preap.out = CS.out
      CS.preap.preap_lateral_authorized = CS.preap_lateral_authorized
      return self.preap.update(CC, CS.preap, now_nanos)
    if self.CP.carFingerprint in (CAR.TESLA_MODEL_S_HW1, CAR.TESLA_MODEL_S_HW3):
      return self.hw1.update(CC, CS, now_nanos)
    actuators = CC.actuators
    can_sends = []

    # Tesla EPS enforces disabling steering on heavy lateral override force.
    # When enabling in a tight curve, we wait until user reduces steering force to start steering.
    # Canceling is done on rising edge and is handled generically with CC.cruiseControl.cancel
    lat_active = CC.latActive and (not CS.out.steeringDisengage if self.coop_enabled else CS.hands_on_level < 3)
    if not lat_active:
      self.steering_limit_info = {}

    if self.frame % 2 == 0:
      # Angular rate limit based on speed
      target = actuators.steeringAngleDeg
      if self.coop_enabled and self.CP.carFingerprint == CAR.TESLA_MODEL_Y:
        target = self._turn_target(target, CS.out, lat_active)
      self.apply_angle_last = apply_steer_angle_limits_vm(target, self.apply_angle_last, CS.out.vEgoRaw, CS.out.steeringAngleDeg,
                                                          lat_active, CarControllerParams, self.VM)

      command_angle, lat_active = self.coop_steer.update(self.apply_angle_last, lat_active, self.coop_enabled, CS, self.VM)
      self.command_angle = command_angle
      if self.coop_enabled and lat_active:
        self.steering_limit_info = {
          "valid": True, "monoTime": now_nanos,
          "modelLimitErrorDeg": abs(target - self.apply_angle_last),
          "resumeLimitErrorDeg": self.coop_steer.resume_limit_error_deg,
          "cooperativeLimitErrorDeg": self.coop_steer.cooperative_limit_error_deg,
          "cooperativeOffsetDeg": self.coop_steer.cooperative_offset_deg,
          "combinedLimitErrorDeg": abs(target + self.coop_steer.cooperative_offset_deg - command_angle),
        }
      can_sends.append(self.tesla_can.create_steering_control(command_angle, lat_active))

    if self.frame % 10 == 0:
      can_sends.append(self.tesla_can.create_steering_allowed())

    # Longitudinal control
    if self.CP.openpilotLongitudinalControl:
      gas_pressed = bool(CS.out.gasPressed)
      if not (CC.enabled and CS.out.canValid and not CS.out.canTimeout and not CS.out.brakePressed):
        self.last_accelerator_pressed_ns = 0
      elif gas_pressed:
        self.last_accelerator_pressed_ns = now_nanos
      if self.frame % 4 == 0:
        state = 13 if CC.cruiseControl.cancel else 4  # 4=ACC_ON, 13=ACC_CANCEL_GENERIC_SILENT
        accel = float(np.clip(actuators.accel, CarControllerParams.ACCEL_MIN, ACCEL_MAX_TAKEOFF))
        cntr = (self.frame // 4) % 8
        # A light pedal can flicker before a queued command reaches Panda.
        # Keep zero jerk briefly for acceleration only, leaving brake requests immediate.
        pedal_handoff = (state == 4 and accel > 0 and
                         0 < self.last_accelerator_pressed_ns <= now_nanos < self.last_accelerator_pressed_ns + 250_000_000)
        can_sends.append(self.tesla_can.create_longitudinal_command(state, accel, cntr, CS.out.vEgo, CC.longActive,
                                                                    gas_pressed=gas_pressed or pedal_handoff,
                                                                    cruise_override=getattr(CS, "cruise_override", False)))

    else:
      # Increment counter so cancel is prioritized even without openpilot longitudinal
      if CC.cruiseControl.cancel:
        cntr = (CS.das_control["DAS_controlCounter"] + 1) % 8
        can_sends.append(self.tesla_can.create_longitudinal_command(13, 0, cntr, CS.out.vEgo, False))

    # Speed sync: append-only mirror; never changes the selected target or actuators.
    if self.speed_sync is not None:
      can_sends.extend(sync_controller(self, CC, CS, time.clock_gettime_ns(time.CLOCK_BOOTTIME)))

    # TODO: HUD control
    new_actuators = actuators.as_builder()
    new_actuators.steeringAngleDeg = getattr(self, "command_angle", self.apply_angle_last)

    self.frame += 1
    return new_actuators, can_sends
