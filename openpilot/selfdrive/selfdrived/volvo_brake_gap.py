"""Volvo V40 (C1) OP longitudinal: warn when OP needs braking that nobody is giving.

OP's own braking is off on the V40 (it faulted stock ACC), so OP can only coast to C1_LONG_ACCEL_MIN, and the stock
ACC camera ignores stationary cars at speed. Approaching a stopped car the camera keeps asking to accelerate, OP wants
to brake hard but only coasts, and openpilot, thinking it owns longitudinal, raised no alert (route
7c7d3d5e5ff31d51/00000016, 123-129 s: stopped car seen from 91 m, OP asking for down to -3.4, driver braked at 21 m).

The warning fires when, for HOLD_S:
- OP long is active and the car is moving,
- the camera isn't braking: the accel that went out is OP's own, at or above its coast floor (while the camera brakes,
  its own request goes out and it already handles the car ahead),
- OP asks for more than gentle coasting,
- and stopping behind a lead we're closing on needs more than coasting can give.

Replayed over routes 0f, 10, 12, 13 and 16 it fires once: route 16 at 126.0 s, 58 m from the stopped car and about
3.5 s before the driver braked.
"""
import os

WANT_BELOW = -0.8  # m/s^2, OP's desired accel
WANT_MARGIN = 0.3  # m/s^2: OP wants this much more than the accel that went out (step 2b: OP may brake to ~-1.0 itself)
NEED_ABOVE = 1.0  # m/s^2, decel needed to stop behind the closing lead
HOLD_S = 0.3
MIN_SPEED = 3.0  # m/s
# m/s^2: below this the accel that went out is the camera's own braking. OP coasting only: -0.5. With OP braking on (its
# flag file) OP's own request may go to the brake table's -1.75 for -1.5 actual (step 2c stage 2; it was -1.28 for
# -1.0 in step 2b), so -1.85. With OP braking off the -0.5 floor still tells the camera's early braking from OP's
# coasting (route 00000013 at 157.7 s).
OP_FLOOR = -0.5
OP_FLOOR_OP_BRAKING = -1.85
STANDOFF = 4.0  # m, stopping gap behind the lead


def stopping_decel(d_rel: float, v_rel: float) -> float:
  """Constant decel needed to match a closing lead's speed before STANDOFF; 0 when not closing."""
  if v_rel >= 0.:
    return 0.
  return v_rel ** 2 / (2. * max(d_rel - STANDOFF, 0.5))


class BrakeGapWarning:
  def __init__(self):
    self.since: float | None = None

  def update(self, t: float, long_active: bool, v_ego: float, desired_accel: float, output_accel: float,
             lead_present: bool, d_rel: float, v_rel: float, op_braking: bool = False) -> bool:
    floor = OP_FLOOR_OP_BRAKING if op_braking else OP_FLOOR
    short = (long_active and v_ego > MIN_SPEED and output_accel >= floor and desired_accel < WANT_BELOW and
             desired_accel < output_accel - WANT_MARGIN and lead_present and stopping_decel(d_rel, v_rel) > NEED_ABOVE)
    if not short:
      self.since = None
      return False
    if self.since is None:
      self.since = t
    return t - self.since >= HOLD_S


# Step 5 phase B: below this OP doesn't brake for a stop any more; the stop handoff hands it to the driver by cancelling
# stock ACC, but the car doesn't always take OP's Cancel (route 0000002e at 190.4 s: ACC stayed on, no alert, the car
# coasted at 10 km/h until the driver braked). So the driver gets "BRAKE!" whenever OP still wants to stop for a stop
# sign or a light there, whatever ACC does.
STOP_HANDOFF_SPEED = 15 / 3.6  # m/s, CarControllerParams.C1_OP_STOP_BRAKE_MIN_SPEED
STOP_HANDOFF_MIN_SPEED = 2 / 3.6
# any real stop wish: near the line the planner may ask only -0.4 to -0.6 while OP still brakes for the stop (route
# 00000033 at 115.8 s), and the car side hands a stop over whatever the planner asks
STOP_HANDOFF_WANT = -0.3  # m/s^2
STOP_HANDOFF_HOLD_S = 0.3
# With OP full stop (test) OP finishes the stop itself: the alert only when it stalls (not slowing for this long)
STOP_STALL_ACCEL = -0.3  # m/s^2
STOP_STALL_S = 1.0
# At OP's own standstill (full stop, C2): the brake module's hold keeps the car while openpilot stays engaged. BRAKE as
# soon as a hold that came is gone, or when none came this long after the standstill.
FULL_STOP_NO_HOLD_S = 2.0
# Stopped at the line, the handoff is "hold the brake", not a collision warning: shown this long (selfdrived)
HOLD_BRAKE_ALERT_S = 3.0
HOLD_BRAKE_EVENT_TYPE = 'volvoHoldBrake'
# ...but never once the driver goes (route 7f at 468.1 s: it stayed 3 s past the gas, to 20 km/h round a corner)
DRIVER_GOING_SPEED = 0.3  # m/s
# OP's own stop, from the car side's C1_OP_STOP_FILE (_c1_fullstop stage 1 on). Route 7f: "Hold the Brake / OP stopped at
# the line" showed through every stock hold (Set at 0 with the brake: openpilot engaged at a standstill, the planner's stop
# signal on). It is for OP's stops only. The file is older than this only from a crashed card (the stop plus the 195 s hold)
OP_STOP_MAX_AGE_S = 240.0
# The car side's "press gas to move" (C1_PRESS_GAS_ALERT_FILE, route 7f at 465.5 s): a Resume the hold didn't let go for
PRESS_GAS_EVENT_TYPE = 'volvoPressGas'
PRESS_GAS_MAX_AGE_S = 5.0  # the car side ends it at 4 s


# OP's hold at a standstill: the ECM ignored OP's early Cancel (route 7c at 398.3 s, a lead at the hold) and its b9 at the
# latch +2.6 s would refuse Set for the drive. The car side (carcontroller._c1_tap_brake) keeps a file while the driver
# should tap the brake (the brake light makes the ECM drop ACC 0.55-0.59 s later), holding the alert's start in
# CLOCK_MONOTONIC (system-wide). Older than TAP_BRAKE_MAX_AGE_S it is a crashed card's file.
TAP_BRAKE_EVENT_TYPE = 'volvoTapBrake'
TAP_BRAKE_MAX_AGE_S = 3.0
# The camera's own ACC cancel while the car rolls (the car side's C1_CAM_CANCEL_ALERT_FILE, handoff 0.46): routes 98/99 creeping
# at ~4 km/h toward a stationary target showed only a quiet disengage. A take-control alert; the car side ends it at 4 s.
CAM_CANCEL_EVENT_TYPE = 'volvoCamCancel'
CAM_CANCEL_MAX_AGE_S = 5.0
# OP's takeover launch off a stop (the car side's C1_LAUNCH_FILE, handoff 0.55): route 9e at 424.42 the driver's Resume launched
# the takeover off a stop sign the planner still stopped for (stopBraking on, -2.01 asked), and the stall check below read the
# car not slowing at 2-15 km/h as a stalled stop: "BRAKE! Risk of Collision". The car side ends the file once that stop is
# behind (the takeover's end, a new stop, 15 km/h, stopBraking off, 15 s); older than this it is a crashed card's
LAUNCH_MAX_AGE_S = 15.0


# The stock standstill hold's own time limit (handoff 0.69 C): route a4 held 251.4 s from the brake module's hold flag (VIDA:
# 240 s), then the ECM dropped ACC and the brake module let go with nobody on the pedal; the car crept 0.13 m in D before the
# driver braked. Warn from HOLD_TIMEOUT_WARN_S into any continuous hold at a standstill, louder from HOLD_TIMEOUT_CRITICAL_S.
HOLD_TIMEOUT_WARN_S = 200.0
HOLD_TIMEOUT_CRITICAL_S = 235.0
HOLD_TIMEOUT_EVENT_TYPE = 'volvoHoldTimeout'


class HoldTimeoutAlert:
  """Seconds into the brake module's hold (CarState.brakeHoldActive at a standstill) -> 0 none, 1 warning, 2 critical."""
  def __init__(self):
    self.since: float | None = None

  def update(self, t: float, hold: bool, standstill: bool) -> int:
    if not (hold and standstill):
      self.since = None
      return 0
    if self.since is None:
      self.since = t
    held = t - self.since
    return 2 if held >= HOLD_TIMEOUT_CRITICAL_S else 1 if held >= HOLD_TIMEOUT_WARN_S else 0


class TapBrakeAlert:
  """A car-side /dev/shm alert file holding its start in CLOCK_MONOTONIC: active while it exists and is younger than max_age_s
  (an older one is a crashed card's). Also the op-stop and press-gas files."""
  def __init__(self, path: str, max_age_s: float = TAP_BRAKE_MAX_AGE_S):
    self.path = path
    self.max_age_s = max_age_s

  def active(self, now: float) -> bool:
    if not os.path.exists(self.path):
      return False
    try:
      with open(self.path) as f:
        start = float(f.read())
    except (OSError, ValueError):
      return False
    return -0.01 < now - start < self.max_age_s  # the start is rounded to 1 ms: read back at once it can lead `now`


def hands_free_hold(constant: bool, hold_file: bool, early_cancel_file: bool) -> bool:
  """Does OP's stop end in a hands-free hold? The car side's own rule (carcontroller._c1_op_brake_allowed): the hold file
  always brings the early Cancel (one switch writes both, and a stale file can't split them), and with the early Cancel the
  BCM lets go ~40 ms after the ECM drops (route 69). So the hold file alone means "OP stops, then hands back": the driver
  holds the brake. Only C1_FULLSTOP_HOLD without the early Cancel holds hands-free (C2)."""
  return (constant or hold_file) and not (early_cancel_file or hold_file)


def driver_going(v_ego: float, gas: bool) -> bool:
  return gas or v_ego > DRIVER_GOING_SPEED


def hold_brake_alert(v_ego: float, handoff: bool) -> bool:
  """The stop handoff came with the car already stopped (OP full stop): the calm alert instead of BRAKE!"""
  return handoff and v_ego < STOP_HANDOFF_MIN_SPEED


class StopHandoffAlert:
  def __init__(self):
    self.since: float | None = None
    self.stopped_since: float | None = None  # OP's full stop reached a standstill while stopping for a stop
    self.hold_seen = False

  def update(self, t: float, long_active: bool, v_ego: float, desired_accel: float, stop_braking: bool,
             full_stop: bool = False, a_ego: float = 0., brake_hold: bool = False, full_stop_hold: bool = True,
             op_stop: bool = True, launch: bool = False) -> bool:
    # op_stop: OP made this stop (C1_OP_STOP_FILE). A stock hold (Set at 0 with the brake) is the car's: nothing to hand over
    # launch: OP's takeover is driving off the stop (C1_LAUNCH_FILE): the car not slowing is the launch, not a stall
    if full_stop and op_stop and not full_stop_hold and long_active and stop_braking and v_ego < STOP_HANDOFF_MIN_SPEED:
      return True  # OP stopped the car and hands over at once: hold the brake
    if (full_stop and op_stop and long_active and v_ego < STOP_HANDOFF_MIN_SPEED and
        (stop_braking or self.stopped_since is not None)):
      if self.stopped_since is None:
        self.stopped_since, self.hold_seen = t, False
      self.hold_seen |= brake_hold
      self.since = None
      if brake_hold:
        return False
      return self.hold_seen or t - self.stopped_since >= FULL_STOP_NO_HOLD_S
    self.stopped_since = None
    want = (long_active and stop_braking and STOP_HANDOFF_MIN_SPEED <= v_ego < STOP_HANDOFF_SPEED and
            desired_accel < STOP_HANDOFF_WANT and (not full_stop or a_ego > STOP_STALL_ACCEL) and not launch)
    if not want:
      self.since = None
      return False
    if self.since is None:
      self.since = t
    return t - self.since >= (STOP_STALL_S if full_stop else STOP_HANDOFF_HOLD_S)
