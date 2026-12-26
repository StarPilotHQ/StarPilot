"""openpilot longitudinal ("alpha long") for the Honda Accord 11G (Bosch CAN FD).

Ported from eyezenheim2/opendbc e1fa4c95 (opendbc/car/honda). On CAN FD the radar sits on the powertrain bus,
not behind the comma relay, so openpilot cannot simply block it: the radar is silenced over UDS, and openpilot
then authors ACC_CONTROL plus the radar's other periodic messages (the "look-alikes") that the brake module, the
camera and the dash expect from it.

Startup order (see CarInterface.init and CarController):
  1. init(), still in the ELM327 safety mode: read and log stored DTCs only. Silencing the radar from here raced the
     safety-mode switch, and whenever the switch took longer than ~110 ms after the radar went silent the brake
     module latched CRUISE_FAULT (accFaulted) for the whole drive.
  2. Car safety mode, relay open: CarController sends the extended-session and CommunicationControl requests until
     the radar's own ACC_CONTROL stops (CanfdRadarTracker.stock_acc_alive).
  3. Radar silent: openpilot's ACC_CONTROL and look-alikes start within a few frames, phased to the radar's tick
     references (which keep running while its data messages are disabled), and tester present keeps it silent.

Engagement follows the handover (CanfdRadarTracker): cruise is unavailable until the handover is complete, and a
handover that fails (the relay never opens, or the radar is still transmitting HANDOVER_TIMEOUT_FRAMES after it
does) or is lost (the radar transmits again afterwards) latches a cruise fault for the drive. After a fault the
radar is left to the car: no more disable requests or tester present, so it returns to stock operation.

A cruise fault that the brake module raises during the handover or just after it counts as a failed takeover too. It
is latched for the drive, but the replacement messages keep running: the radar coming back would trip the panda's relay
check, which also stops the camera's messages. For the same reason stock ACC is not handed back mid-drive. StarPilot
turns alpha longitudinal off instead, so the next start is stock (starpilot/car/honda/takeover_fallback.py).
"""
import math
from dataclasses import dataclass, field

import numpy as np

from opendbc.car import ACCELERATION_DUE_TO_GRAVITY, make_tester_present_msg, structs
from opendbc.car.carlog import carlog
from opendbc.car.common.pid import PIDController
from opendbc.car.honda import hondacan, lane_path
from opendbc.car.honda.bosch_longitudinal import update_honda_bosch_braking
from opendbc.car.honda.hud_objects import HudObjectAuthor, ModelLead
from opendbc.car.honda.values import CAR, HondaFlags, HondaSafetyFlags

LongCtrlState = structs.CarControl.Actuators.LongControlState

CANFD_LONG_CARS = frozenset((CAR.HONDA_ACCORD_11G,))
# hondaBosch words: BOSCH_CANFD | BOSCH_CANFD_MVL | BOSCH_LONG, optionally | ALT_BRAKE (panda: honda_mvl_long): 82/83.
# With Always On Lateral (alternative experience 32) also | AOL_BOSCH_LONG: 114/115, which the panda's stock AOL
# module handles with the same EPS, gear and gesture checks as the stock 11G words 80/81.
CANFD_LONG_SAFETY_PARAM = int(HondaSafetyFlags.BOSCH_CANFD | HondaSafetyFlags.BOSCH_CANFD_MVL | HondaSafetyFlags.BOSCH_LONG)
CANFD_LONG_AOL = int(HondaSafetyFlags.AOL_BOSCH_LONG)

# UDS requests to the radar (0x18DAB0F1), allowed by the panda only in this profile
RADAR_DIAG_ADDR = 0x18DAB0F1
RADAR_EXT_DIAG_SESSION = b'\x02\x10\x03\x00\x00\x00\x00\x00'
# ECUs asked for their stored DTCs at startup: the radar, the camera and the brake module (which may not answer here)
CANFD_DTC_ADDRS = (RADAR_DIAG_ADDR, 0x18DAB5F1, 0x18DA28F1)
RADAR_COM_CONT_DISABLE = b'\x03\x28\x83\x03\x00\x00\x00\x00'  # disableRxAndTx, 0x80 suppresses the response

# Radar MUX banks: 1-10, 17-26, 33-42, 49-58. Each bank is a fresh sweep of path points.
RADAR_MUX_BANK_STARTS = (1, 17, 33, 49)
NO_LEAD = ModelLead(False, 0.0, 0.0, 0.0)


@dataclass(frozen=True)
class CanfdDashContent:
  """What the radar look-alikes draw on the dash: openpilot's lane (None = the stock idle path) and lead (status False
  = no lead). Supplied by CanfdRadarEmulator.dash, which StarPilot sets from modelV2 (starpilot/car/honda/canfd_dash)."""
  lane: lane_path.DashLane | None = None
  lead: ModelLead = field(default_factory=lambda: ModelLead(False, 0.0, 0.0, 0.0))

# Handover deadlines, in CarState frames (100 Hz). The radar normally goes silent ~0.1 s after the relay opens (the
# first disable attempt); 3 s is six attempts, and past the panda's own relay check (~2 s after the safety mode is
# set), which faults the panda if the stock radar's ACC_CONTROL is still on the bus. The relay opens as soon as the
# car safety mode is set, a fraction of a second after CarState starts; 10 s without it means it never will.
HANDOVER_TIMEOUT_FRAMES = 300
RELAY_TIMEOUT_FRAMES = 1000
# CarState frames after the handover in which a new brake module fault is put down to it. The fault it is known for comes
# ~0.16 s after the radar goes silent.
BRAKE_FAULT_WINDOW_FRAMES = 500
# CarState frames with the camera never seen before the relay is assumed open (see CanfdRadarTracker.update)
RELAY_ASSUME_OPEN_FRAMES = 500


class HandoverFault:
  NONE = ""
  RELAY_CLOSED = "relay_closed"   # the camera's STEERING_CONTROL never left the PT bus
  RADAR_ACTIVE = "radar_active"   # the radar kept transmitting after the disable attempts
  RADAR_RETURNED = "radar_returned"  # the radar transmitted again after the handover
  BRAKE_FAULT = "brake_fault"     # the brake module raised a cruise fault during or just after the handover


def qualified(cp) -> bool:
  return (cp.brand == "honda" and cp.carFingerprint in CANFD_LONG_CARS and
          bool(cp.flags & HondaFlags.BOSCH) and bool(cp.flags & HondaFlags.BOSCH_CANFD) and
          cp.openpilotLongitudinalControl and not cp.pcmCruise and
          not cp.passive and not cp.dashcamOnly and not cp.notCar and cp.alternativeExperience in (0, 32) and
          len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hondaBosch and
          cp.safetyConfigs[0].safetyParam == (CANFD_LONG_SAFETY_PARAM | int(bool(cp.flags & HondaFlags.BOSCH_ALT_BRAKE)) |
                                              (CANFD_LONG_AOL if cp.alternativeExperience == 32 else 0)))


class CanfdRadarTracker:
  """CarState side: the radar's tick references, whether the stock radar is still transmitting, whether the comma
  relay is open, and the handover state built from those: complete, or a fault latched for the drive.

  The tick references keep running while the radar's data messages are disabled, so the look-alikes are phased to
  the stock cadence off of them.

  There is a one-frame (10 ms) delay between reading a tick in carstate and transmitting the response in
  carcontroller. The stock radar sends each data message in the SAME frame as its tick, so each pulse fires one
  frame BEFORE the next tick (counter == period - 1) and the +1 transmit delay lands it on the tick frame.
    period (frames @100Hz): 0x710 = 100, 0x730 = 10, 0x750 = 2, RADAR_REFERENCE = 20
  """

  def __init__(self):
    self.radar_ref_counter = 0
    self.radar_5hz_tick_counter = 0
    self.radar_5hz_tick = False
    self.supp_tick_counter = 0
    self.supp_tick = False
    self.hud_tick_counter = 0
    self.hud_tick = False
    self.radar_50hz_tick_counter = 0
    self.radar_50hz_tick = False

    self.stock_acc_counter = 0
    self.stock_acc_alive = True  # assumed alive until it has been silent for a few frames
    self.camera_steer_counter = 0
    self.camera_steer_seen = False
    self.frames = 0
    self.relay_open = False

    self.relay_open_frames = 0
    self.handover_complete = False
    self.handover_fault = HandoverFault.NONE
    self.frames_since_handover = 0
    self.brake_fault_before = False  # the brake module was already faulted before the radar was touched
    self.brake_fault = False         # latched: it faulted because of the takeover

  @property
  def takeover_failure(self) -> str:
    """Why openpilot could not take over from the radar, latched for the drive, or an empty string."""
    return self.handover_fault or (HandoverFault.BRAKE_FAULT if self.brake_fault else HandoverFault.NONE)

  def observe_brake_fault(self, faulted: bool):
    """The brake module's cruise fault bit, once per frame after update()."""
    if not self.relay_open:
      self.brake_fault_before = faulted
      return
    if self.brake_fault_before:
      self.brake_fault_before = faulted  # the car's own fault, not the takeover's
      return
    if faulted and not self.takeover_failure and self.frames_since_handover <= BRAKE_FAULT_WINDOW_FRAMES:
      self.brake_fault = True
      carlog.warning("Honda CAN FD long: brake module cruise fault %.2f s after the radar handover",
                     self.frames_since_handover / 100)

  @staticmethod
  def _tick(seen: bool, counter: int) -> int:
    return 0 if seen else counter + 1

  def update(self, cp, cp_radar):
    self.radar_ref_counter = cp.vl["RADAR_REFERENCE"]["COUNTER"]

    # 5 Hz: RADAR_REFERENCE (0x3A1) is on the powertrain bus. RADAR_LEAD does not ride with the reference: stock
    # sends it ~120 ms (12 frames) after, so fire at frame 11 (+1 transmit delay)
    self.radar_5hz_tick_counter = self._tick(len(cp.vl_all["RADAR_REFERENCE"]["COUNTER"]) > 0, self.radar_5hz_tick_counter)
    self.radar_5hz_tick = self.radar_5hz_tick_counter == 11

    # 1 Hz: 0x710 -> BOSCH_SUPPLEMENTAL_CANFD
    self.supp_tick_counter = self._tick(len(cp_radar.vl_all["RADAR_SUPP_TICK_REFERENCE"]["IGNORE"]) > 0, self.supp_tick_counter)
    self.supp_tick = self.supp_tick_counter == 99

    # 10 Hz: 0x730 -> RADAR_HUD_CANFD and ACC_HUD
    self.hud_tick_counter = self._tick(len(cp_radar.vl_all["RADAR_HUD_TICK_REFERENCE"]["IGNORE"]) > 0, self.hud_tick_counter)
    self.hud_tick = self.hud_tick_counter == 9

    # 50 Hz: 0x750 -> LANE_PATH/HUD_OBJECTS
    self.radar_50hz_tick_counter = self._tick(len(cp_radar.vl_all["RADAR_50HZ_TICK_REFERENCE"]["IGNORE"]) > 0,
                                              self.radar_50hz_tick_counter)
    self.radar_50hz_tick = self.radar_50hz_tick_counter == 1

    # The stock radar transmits ACC_CONTROL every 2 frames, so 4 missed frames means it has been silenced; it is
    # assumed alive until then so the replacement stream never overlaps it
    self.frames += 1
    self.stock_acc_counter = self._tick(len(cp.vl_all["ACC_CONTROL"]["COUNTER"]) > 0, self.stock_acc_counter)
    self.stock_acc_alive = self.stock_acc_counter < 4

    # While the relay is closed the camera's STEERING_CONTROL is physically visible on the PT bus; when the relay
    # opens it disappears (openpilot's own 0xE4 TX is not parsed as RX). Fallback: assume the relay is open after
    # 5 s in case the camera was never seen. A camera that is still on the PT bus means a closed relay, whatever
    # the time.
    seen = len(cp.vl_all["STEERING_CONTROL"]["COUNTER"]) > 0
    self.camera_steer_seen = self.camera_steer_seen or seen
    self.camera_steer_counter = self._tick(seen, self.camera_steer_counter)
    self.relay_open = ((self.camera_steer_seen and self.camera_steer_counter >= 5) or
                       (not self.camera_steer_seen and self.frames >= RELAY_ASSUME_OPEN_FRAMES))

    self._update_handover()

  def _update_handover(self):
    if self.handover_fault:
      return
    if self.handover_complete:
      self.frames_since_handover += 1
      if self.stock_acc_alive:
        self._fault(HandoverFault.RADAR_RETURNED)
      return
    if not self.relay_open:
      if self.frames >= RELAY_TIMEOUT_FRAMES:
        self._fault(HandoverFault.RELAY_CLOSED)
      return
    if not self.stock_acc_alive:
      self.handover_complete = True
      carlog.info("Honda CAN FD long: radar handover complete %.2f s after the relay opened", self.relay_open_frames / 100)
      return
    self.relay_open_frames += 1
    if self.relay_open_frames >= HANDOVER_TIMEOUT_FRAMES:
      self._fault(HandoverFault.RADAR_ACTIVE)

  def _fault(self, fault):
    self.handover_complete = False
    self.handover_fault = fault
    carlog.warning("Honda CAN FD long: radar handover fault: %s", fault)


class CanfdRadarEmulator:
  """CarController side: the deferred radar disable and the radar look-alikes."""

  def __init__(self):
    self.radar_disable_counter = 0
    self.radar_mux = 0
    # stock RADAR_HUD_CANFD raises its CMBS bit only for a short burst after ACC engages, in 10 Hz hud ticks
    self.radar_hud_pulse = 0
    self.last_acc_enabled = False
    # dash content source: update(car_state, car_control, now_nanos) -> CanfdDashContent | None, or None for the
    # stock idle path and no lead
    self.dash = None
    self.hud_author = HudObjectAuthor()
    # RADAR_LEAD (5 Hz) mirrors the current path: valid-point count and the lane lines
    self.lane_length = lane_path.CANFD_MIN_VALID_PTS
    self.left_lane = 0
    self.right_lane = 0

  def radar_disable(self, CAN, radar: CanfdRadarTracker, frame: int):
    if radar.handover_fault:
      # the handover failed or was lost: leave the radar to the car (no disable requests, no tester present), so it
      # returns to stock operation
      return []
    if radar.stock_acc_alive:
      # Silenced from here rather than CarInterface.init(), and only once the relay is confirmed open: with the
      # relay open the stock radar keeps feeding the brake module right up to the switchover, and the replacement
      # stream starts within a few frames of radar silence, well inside the fault threshold. Retried every 0.5 s.
      if not radar.relay_open:
        return []
      sends = []
      if self.radar_disable_counter % 50 == 0:
        sends.append((RADAR_DIAG_ADDR, RADAR_EXT_DIAG_SESSION, CAN.pt))
      elif self.radar_disable_counter % 50 == 5:
        sends.append((RADAR_DIAG_ADDR, RADAR_COM_CONT_DISABLE, CAN.pt))
      self.radar_disable_counter += 1
      return sends
    if frame % 10 == 0:
      # tester present, no response: keeps the radar disabled
      return [make_tester_present_msg(RADAR_DIAG_ADDR, CAN.pt, suppress_response=True)]
    return []

  def _advance_mux(self):
    # Cycle through the stock radar's banks 1-10, 17-26, 33-42, 49-58, one step per transmitted frame so the sweep
    # stays contiguous even when a tick is missed
    if self.radar_mux >= 58:
      self.radar_mux = 1
    elif self.radar_mux == 10:
      self.radar_mux = 17
    elif self.radar_mux == 26:
      self.radar_mux = 33
    elif self.radar_mux == 42:
      self.radar_mux = 49
    else:
      self.radar_mux += 1

  def look_alikes(self, packer, CAN, CC, car_state, radar: CanfdRadarTracker, now_nanos: int):
    """Radar messages the brake module, the camera (behind the relay) and the dash expect. Each is packed exactly
    once so the counter/checksum advance once per cycle, then mirrored onto the powertrain and camera buses
    (openpilot's own TX is not forwarded across the open relay). While the stock radar still transmits, it authors
    all of these itself."""
    if radar.stock_acc_alive:
      return []
    enabled = CC.enabled
    if enabled and not self.last_acc_enabled:
      self.radar_hud_pulse = 30  # ~3 s at 10 Hz, matching the stock 2-6 s engage burst
    self.last_acc_enabled = enabled

    msgs = []
    if radar.hud_tick:
      msgs.append(hondacan.create_radar_hud_canfd(packer, CAN.pt, enabled, self.radar_hud_pulse > 0))
      self.radar_hud_pulse = max(0, self.radar_hud_pulse - 1)
    if radar.supp_tick:
      msgs.append(hondacan.create_canfd_supplemental(packer, CAN.pt))
    if radar.radar_50hz_tick:
      self._advance_mux()
      content = self.dash.update(car_state, CC, now_nanos) if self.dash is not None else None
      msgs.extend(self._dash_frames(packer, CAN.pt, content, now_nanos))
    if radar.radar_5hz_tick:
      msgs.extend(hondacan.create_canfd_5hz_radar_messages(packer, CAN.pt, radar.radar_ref_counter, self.lane_length,
                                                           self.left_lane, self.right_lane))

    sends = []
    for addr, dat, _ in msgs:
      sends.append((addr, dat, CAN.pt))
      sends.append((addr, dat, CAN.camera))
    return sends

  def _dash_frames(self, packer, bus, content, now_nanos):
    """LANE_PATH and HUD_OBJECTS for this 50 Hz tick, on the same mux (the dash freezes the lanes if they differ).
    Without content: the stock radar's idle path (6 valid points) and the empty-slot sentinel, as it sends with
    nothing detected."""
    lane = content.lane if content is not None else None
    if lane is not None and lane.reach > 0.0 and lane.offsets[0] != lane_path.OFFSET_UNAVAILABLE:
      offsets = lane_path.canfd_lane_offsets(lane)
      self.lane_length = lane_path.canfd_lane_length(lane)
      self.left_lane = lane_path.LANE_LINE_ON if lane.left_line else 0
      self.right_lane = lane_path.LANE_LINE_ON if lane.right_line else 0
    else:
      offsets = lane_path.CANFD_IDLE_OFFSETS
      self.lane_length = lane_path.CANFD_MIN_VALID_PTS
      self.left_lane = self.right_lane = 0
    lead = content.lead if content is not None else NO_LEAD
    return [lane_path.create_lane_path(packer, bus, offsets, self.radar_mux),
            self.hud_author.create(packer, bus, lead, None, self.radar_mux, now_nanos * 1e-9, canfd=True)]


# Final stop. In LongCtrlState.stopping StarPilot ramps its output toward stopAccel at 0.3 m/s^2/s and no longer follows
# the planner, and the controller below deepens braking at only 0.1 m/s^2/s for comfort. If the planner asks for clearly
# more braking than that (a lead braking hard after the stop began, a cut-in), both ramps brake late. stopping_output
# (StarPilot, 100 Hz) then steps toward the planner's target instead, and the controller lets a request falling faster
# than STOP_RAMP_BYPASS_DROP per 50 Hz tick through its comfort ramp. Starting values, to be tuned from drive logs.
STOP_FOLLOW_MARGIN = 0.25     # m/s^2 the planner's target must be below the stop output
STOP_FOLLOW_MIN_SPEED = 1.0   # m/s: below this the final-stop comfort ramp keeps the last metre smooth
STOP_FOLLOW_STEP_BP = [1.0, 3.0, 6.0, 10.0]  # m/s
STOP_FOLLOW_STEP_V = [0.02, 0.03, 0.05, 0.07]  # m/s^2 per 10 ms: 2-7 m/s^2/s, faster at speed
# StarPilot's own stop ramp moves 0.006 per 50 Hz tick; a following step moves >= 0.04
STOP_RAMP_BYPASS_DROP = 0.02  # m/s^2 per 50 Hz tick


def stopping_output(output: float, target: float, should_stop: bool, v_ego: float, brake_pressed: bool) -> float:
  """StarPilot's LongCtrlState.stopping output for the Accord 11G alpha long (see above)."""
  if (should_stop and not brake_pressed and math.isfinite(target) and math.isfinite(v_ego) and
      v_ego > STOP_FOLLOW_MIN_SPEED and target < output - STOP_FOLLOW_MARGIN):
    return max(target, output - float(np.interp(v_ego, STOP_FOLLOW_STEP_BP, STOP_FOLLOW_STEP_V)))
  return output


def get_wind_brake_mps2(v_ego: float) -> float:
  return float(np.interp(v_ego, [0.0, 13.4, 22.4, 31.3, 40.2], [0.000, 0.049, 0.136, 0.267, 0.441]))


class CanfdBoschLongitudinal:
  """Bosch gas/brake split for the Accord 11G, as in the source's Bosch path.

  Same interface as BoschLongitudinal (observe_orientation, update, set_factors, bosch_gas_factor,
  bosch_wind_factor), so StarPilot's BoschLearningParams persists the gas and wind factors. set_gas_alpha and
  gas_alpha add the learned gas offset, which BoschLearningParams persists too (in its own file, not a Params key),
  as the source does, so each drive starts from the last one's offset instead of relearning it from 0."""

  GAS_LEARN_SPEED = 50.0
  WIND_LEARN_SPEED = 1000.0
  GAS_ALPHA_MAX = 0.4

  def __init__(self, cp, params):
    if not qualified(cp):
      raise ValueError("Honda CAN FD longitudinal requires its admitted Accord 11G profile")
    self.CP = cp
    self.params = params
    self.pitch = 0.0
    self.accel = 0.0
    self.gas = 0.0
    self.last_gas = 0.0
    self.last_applied_brake = 0.0
    self.stop_ramp_free = False  # the driver just had the car: the next stop isn't held to the slow stopping ramp
    self.last_accel_request = 0.0
    self.braking = False  # BRAKE_REQUEST, with the classic Bosch hysteresis
    self.gas_alpha = 0.0
    # Low-speed extra brake: integrates the decel shortfall while asking to slow below 3 m/s
    self.brake_pid = PIDController(k_p=0.0, k_i=1.0, pos_limit=0.0, neg_limit=-2.0, rate=50)
    self.set_factors(1.0, 1.0)

  def set_factors(self, gas, wind):
    self.bosch_gas_factor = float(gas) if math.isfinite(gas) and 0.01 <= gas <= 3.0 else 1.0
    self.bosch_wind_factor = float(wind) if math.isfinite(wind) and 0.1 <= wind <= 3.0 else 1.0
    self.wind_factor_before_brake = self.bosch_wind_factor
    self.gas_factor_before_gasmax = self.bosch_gas_factor
    self.wind_factor_before_gasmax = self.bosch_wind_factor

  def set_gas_alpha(self, gas_alpha):
    # a saved value outside the learner's own range is not one it produced: start from 0
    valid = math.isfinite(gas_alpha) and 0.0 <= gas_alpha <= self.GAS_ALPHA_MAX
    self.gas_alpha = float(gas_alpha) if valid else 0.0

  def observe_orientation(self, orientation):
    if len(orientation) == 3 and math.isfinite(orientation[1]):
      self.pitch = orientation[1]

  def _invalid_input(self, accel):
    """A speed, measured accel or request that isn't a finite number: no gas, keep any braking asked for, and start the
    helpers afresh. Nothing is learned from it."""
    self.brake_pid.reset()
    brake = min(float(accel), 0.0) if math.isfinite(accel) else 0.0
    self.accel = float(np.clip(brake, self.params.BOSCH_ACCEL_MIN, 0.0))
    self.last_applied_brake = self.last_accel_request = self.accel
    self.gas = self.last_gas = 0.0
    gas_pedal_force = self.accel if self.accel < 0.0 else 0.0
    self.braking = gas_pedal_force < 0.0
    return self.accel, self.gas, gas_pedal_force, self.braking

  def update(self, CC, CS, accel):
    """50 Hz. Returns (accel command, gas command, gas pedal force, braking)."""
    actuators = CC.actuators
    v_ego, a_ego = CS.out.vEgo, CS.out.aEgo
    if not (math.isfinite(v_ego) and math.isfinite(a_ego) and math.isfinite(accel)):
      return self._invalid_input(accel)
    hill_brake = math.sin(self.pitch) * ACCELERATION_DUE_TO_GRAVITY
    wind_brake = get_wind_brake_mps2(v_ego)

    if CS.out.gasPressed or not CC.longActive:
      # The driver has the car: the asked accel reads 0 while the driver speeds up, so the low-speed brake helper
      # would keep adding brake (error 0 - aEgo) for the whole press and land all of it at once on release. Nothing
      # builds up while overridden, and the stop after it isn't held to the slow stopping ramp below.
      self.brake_pid.reset()
      target_accel = accel
      self.stop_ramp_free = True
    elif accel < 1e-3 and v_ego < 3.0 and not (-1e-3 < v_ego < 1e-3):
      brake_addon = self.brake_pid.update(error=accel - a_ego, speed=v_ego)
      target_accel = min(accel, accel + brake_addon)
    else:
      if self.brake_pid.i < 0.0:
        self.brake_pid.i = min(0.0, self.brake_pid.i + 0.02)  # release 1 m/s^2/s at 50 Hz
      else:
        self.brake_pid.reset()
      target_accel = min(accel, accel + self.brake_pid.i)
    if v_ego < 1e-3:
      self.stop_ramp_free = False
    # a request falling faster than StarPilot's stop ramp is it following a stronger planner target (stopping_output)
    stronger_stop = self.last_accel_request - accel > STOP_RAMP_BYPASS_DROP
    self.last_accel_request = accel
    if actuators.longControlState == LongCtrlState.stopping and not self.stop_ramp_free and not stronger_stop:
      # the old stoppingDecelRate of 0.1 m/s^2/s at 50 Hz
      target_accel = max(target_accel, self.last_applied_brake - 0.002)
    self.last_applied_brake = target_accel
    # the source's 11G cap (BOSCH_ACCEL_MAX, 2.0 m/s^2), not the classic-Bosch takeoff cap of 3.5
    self.accel = float(np.clip(target_accel, self.params.BOSCH_ACCEL_MIN, self.params.BOSCH_ACCEL_MAX))
    gas_pedal_force = target_accel + wind_brake * self.bosch_wind_factor + hill_brake + self.gas_alpha

    # live-learn the gas pedal while openpilot controls gas
    if actuators.longControlState == LongCtrlState.pid and not CS.out.gasPressed:
      gas_error = accel - a_ego
      if gas_error != 0.0 and gas_pedal_force > 0:
        self.bosch_gas_factor = float(np.clip(self.bosch_gas_factor + gas_error / self.GAS_LEARN_SPEED * gas_pedal_force, 0.01, 3.0))
      if (-0.5 < gas_pedal_force - self.gas_alpha < 0.1) and v_ego > 1.0:
        self.gas_alpha = float(np.clip(self.gas_alpha + gas_error / self.GAS_LEARN_SPEED / 10.0, 0.0, self.GAS_ALPHA_MAX))
      if gas_error != 0.0 and not CS.out.brakePressed and v_ego > 0.0:
        wind_adjust = 1 + wind_brake / self.WIND_LEARN_SPEED
        self.bosch_wind_factor = float(np.clip(self.bosch_wind_factor * (wind_adjust if gas_error > 0 else 1.0 / wind_adjust), 0.1, 3.0))
      if gas_pedal_force <= 0.0:  # don't reduce the wind factor while braking, allow increases
        self.bosch_wind_factor = max(self.bosch_wind_factor, self.wind_factor_before_brake)
      else:
        self.wind_factor_before_brake = self.bosch_wind_factor
      if gas_pedal_force >= self.params.BOSCH_ACCEL_MAX:  # don't increase either factor at accel max, allow decreases
        self.bosch_gas_factor = min(self.bosch_gas_factor, self.gas_factor_before_gasmax)
        self.bosch_wind_factor = min(self.bosch_wind_factor, self.wind_factor_before_gasmax)
      else:
        self.gas_factor_before_gasmax = self.bosch_gas_factor
        self.wind_factor_before_gasmax = self.bosch_wind_factor

    # Near a stop a negative target must never become a gas request: the hill and learned gas_alpha offsets
    # (~0.27 each on the Accord 11G) can outweigh a gentle planner decel at crawl speed, dropping BRAKE_REQUEST
    # and sending gas, and the car surges ~0.5 m/s^2 and stops twice. Applied after the learners.
    if target_accel < 0.0 and v_ego < 3.0:
      gas_pedal_force = min(gas_pedal_force, -1e-3)
    self.gas = float(np.interp(gas_pedal_force * self.bosch_gas_factor,
                               [0, self.params.BOSCH_GAS_LOOKUP_BP[1]], self.params.BOSCH_GAS_LOOKUP_V))

    # limit the gas ramp to 60 units per frame, as stock; higher sometimes makes the powertrain ignore gas
    self.gas = min(self.gas, max(60.0, self.last_gas + 60.0))
    self.last_gas = self.gas

    # BRAKE_REQUEST with the classic Bosch hysteresis (on below -0.12, off above -0.02): drive logs showed it flipping
    # for under 0.2 s in heavy braking. Always on while stopping and, as above, for any negative target near a stop, so
    # the final-stop braking is never left to coasting.
    hold_brake = actuators.longControlState == LongCtrlState.stopping or (target_accel < 0.0 and v_ego < 3.0)
    self.braking = update_honda_bosch_braking(self.braking, gas_pedal_force, hold_brake, CC.longActive)
    return self.accel, self.gas, gas_pedal_force, self.braking
