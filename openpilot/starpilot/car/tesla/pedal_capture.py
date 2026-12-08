"""Pedal interceptor calibration from a driver press (pre-AP Model S only). BogPilot's capture, ported.

Source: BogPilot fix/preap-all @ 9ed906a641, opendbc/car/tesla_ap1/preap/calib.py (math and thresholds) and
preap/carcontroller.py `_update_detection_and_calib` (the capture steps). Both references set "calibration done" only
from a measurement of the installed pedal (BogPilot calib.py apply_calibration_result; NAP calibrate_pedal.py
persist_calibration); this is the only writer of NAPPedalCalibFactor / NAPPedalCalibZero / NAPPedalCalibDone=1 here.

Listen only: nothing is sent to the car and the panda is not touched (driver press, no commanded gas, as BogPilot). The
saved values are startup inputs, used from the next start (`pedal_preferences.read_pedal_settings`).

Armed from the device settings screen (ARMED, cleared on manager start and when card starts). While armed, every CAN
batch card drains is one step (BogPilot: one 100 Hz controller frame):
  step 1, feet off: COAST_FRAMES pedal readings while the car reads DI_pedalPos = 0, accepted on their medians;
  step 2, driver press: the reading at the first frame with DI_pedalPos >= 0.4 % (onset = zero) and at the first with
          DI_pedalPos >= 99.6 % (full); factor = 100 / (full - zero).
Port additions (stricter): the car must stay in Park and stopped for the whole capture, the pedal must keep being heard
on the saved pedal bus with frames the panda would accept (including its counter rule), DI_torque1 must keep
advancing, the whole capture times out after TIMEOUT_BATCHES, and the
result must pass the same check startup uses (`check_calibration`) before anything is written. The write order is
Done=0, Factor, Zero, Done=1 (blocking), and it is read back and checked; a failure leaves Done=0.
"""
import math
import statistics
import struct

from opendbc.car.tesla.values import CAR
from opendbc.car.tesla.preap.pedal_contract import (AGREE_OFFSET, AGREE_SLOPE, AGREE_TOLERANCE, D, M1, MIN_RAW_ONE,
                                                     MIN_RAW_TWO, STATE_IDLE, STATE_OK, checksum, float32)
from openpilot.starpilot.car.tesla.pedal_preferences import check_calibration
from openpilot.starpilot.saved_source import read_saved

ARMED = "TeslaPreAPPedalCalibArmed"
STATUS = "TeslaPreAPPedalCalibStatus"
DONE, BUS, FACTOR, ZERO = "NAPPedalCalibDone", "NAPPedalCanBus", "NAPPedalCalibFactor", "NAPPedalCalibZero"
PEDAL_ADDRESS = 0x552
# DI_torque1 on the pre-AP car: BO_ 264 in tesla_can.dbc (the port's pre-AP DBC, parsed on bus 0 by preap/stock.py; NAP
# tesla_preap.dbc and BogPilot tesla_ap1_can.dbc also 264). DI_pedalPos 48|8@1+ (0.4, 0) %, 255 = SNA; DI_torque1Counter 13|3.
# The owner's logs (2026-12-07 check): 264 on bus 0 at 100 Hz, counter +1 every frame, pedalPos 0 while parked, no 0x106.
DI_TORQUE1, DI_BUS, DI_SNA = 0x108, 0, 255

# BogPilot calib.py, unchanged.
COAST_FRAMES = 200
COAST_DRIFT_MAX = 1.0
COAST_P2P_MAX = 10.0
NOISE_FLOOR_PCT = 99.0
NOISE_FLOOR_MARGIN = 0.25
PRESS_DI_ONSET = 0.004 - 1e-6
PRESS_DI_FULL = 0.996 - 1e-6
PRESS_DI_MIN = 0.05
PRESS_RELEASE_FRAMES = 10
PRESS_WINDOW_FRAMES = 500
MIN_SPAN = 10.0
FACTOR_MIN, FACTOR_MAX = 0.82, 3.0
# Port additions.
TIMEOUT_BATCHES = 9000      # ~90 s, BogPilot's UI limit (preap_pedal_cal.py TIMEOUT_S), enforced here on the car side
PEDAL_STALE_BATCHES = 50    # ~0.5 s without a valid advancing pedal frame: the pedal is lost (BogPilot pedal_feedback 500 ms)
DI_STALE_BATCHES = 10       # ~0.1 s without a valid advancing DI_torque1 (100 Hz): no step is taken
ARM_POLL_BATCHES = 10       # the armed flag is read every ~0.1 s
# Port addition (stricter than both references): the onset must be approached slowly. The car's DI_pedalPos trails the
# interceptor reading and the interceptor reports every 20 ms, so the reading at the first DI frame >= 0.4 % overshoots the
# real onset by (pedal speed x lag). Owner's car 2026-12-08: two fast presses (0.2-0.35 s to the floor) gave zeros 4.37 and
# 8.43 for an onset between 2.7 and 4.4. A zero too high puts "coast" above the onset, i.e. throttle. A press is measured only
# only if the pedal moved slowly through the onset: the mean reading over ONSET_AVG_BATCHES ending ONSET_AFTER_BATCHES after
# the onset, minus the mean over ONSET_AVG_BATCHES ending ONSET_BEFORE_BATCHES before it (0.5 s apart), is at most
# ONSET_RISE_MAX (6 units/s). Looking past the onset catches a stomp, which the car registers before the readings show it;
# the averages hide the interceptor's +-1.5 unit noise. The zero is the mean of the ONSET_AVG_BATCHES readings up to the
# onset rather than one noisy reading, capped at that reading: it can only read low, i.e. coast further from throttle.
ONSET_AVG_BATCHES = 10      # ~0.1 s
ONSET_BEFORE_BATCHES = 30   # the "before" average ends ~0.3 s before the onset
ONSET_AFTER_BATCHES = 20    # the "after" average ends ~0.2 s after it
ONSET_RISE_MAX = 3.0        # DBC units over the 0.5 s between the two averages
# No single reading from the "before" average to the end of the check may exceed it by more than this (a jab that settles
# back near the onset passes the two averages but not this). 3.0 plus the interceptor's rest noise (about +-1.5).
ONSET_PEAK_MAX = 4.5        # DBC units
MESSAGE_MAX = 300

STAGE_IDLE, STAGE_COAST, STAGE_COAST_OK, STAGE_SAVED, STAGE_FAILED = "", "coast", "coast_ok", "saved", "failed"
PRESS_NOT_FULL = "The accelerator was not pressed all the way down. Press it slowly to the floor, then let go and try again."
ONSET_BELOW_REST = "The car saw the accelerator before the pedal interceptor reading moved. Check the wiring and try again."
NOT_PARKED = "Calibration runs only in Park with the car stopped. Put the car in Park and try again."
PEDAL_LOST = "The pedal interceptor is not being heard on its CAN bus. Check the bus setting and the wiring, then try again."
BAD_BUS = "The saved pedal CAN bus setting is invalid. Set it to Bus 2 (or Bus 0) and try again."
NOT_SAVED = "The calibration could not be saved. Try again."
NOT_CLEARED = ("The calibration could not be saved and the old one could not be cleared. Set Pedal calibration to Not set "
               "and keep the pedal off.")
TIMED_OUT = "Calibration took longer than 90 seconds. Try again."
TOO_FAST = ("The accelerator was pressed too quickly. Press it very slowly until the car registers throttle, then press it "
            "to the floor and hold it there for a second. Try again.")
CANCELLED = "Cancelled. The saved calibration was not changed."


def percentile(samples, pct):
  vals = sorted(float(v) for v in samples)
  return vals[max(1, math.ceil(pct / 100.0 * len(vals))) - 1]


def rest_stats(samples):
  vals = [float(v) for v in samples]
  return {"mean": statistics.fmean(vals), "median": statistics.median(vals), "p99": percentile(vals, NOISE_FLOOR_PCT),
          "p2p": max(vals) - min(vals)}


def coast_steady(samples):
  vals = [float(v) for v in samples]
  if len(vals) < COAST_FRAMES:
    return False
  half = len(vals) // 2
  return abs(statistics.median(vals[:half]) - statistics.median(vals[half:])) <= COAST_DRIFT_MAX and \
    (max(vals) - min(vals)) <= COAST_P2P_MAX


def compute(rest, onset, full):
  """(zero, factor, '') or (None, None, reason): BogPilot zero_from_onset + validate_calibration."""
  floor = rest["p99"] + NOISE_FLOOR_MARGIN
  if not (math.isfinite(onset) and math.isfinite(full)):
    return None, None, ONSET_BELOW_REST
  if onset >= floor:
    zero = onset
  elif onset >= rest["mean"]:
    zero = floor
  else:
    return None, None, ONSET_BELOW_REST
  span = full - zero
  if span < MIN_SPAN:
    return None, None, "The accelerator pedal barely moved. Press it fully, check the wiring and try again."
  factor = 100.0 / span
  if not FACTOR_MIN <= factor <= FACTOR_MAX:
    return None, None, f"Pedal scale {factor:.3f} is out of range ({FACTOR_MIN:.2f} to {FACTOR_MAX:.2f}). Check the wiring and try again."
  return zero, factor, ""


def mean(values) -> float:
  return sum(values) / len(values)


def pedal_frame(data):
  """(INTERCEPTOR_GAS in DBC units, counter) of a 0x552 frame that passes the panda's per-frame checks while nothing is
  commanded (tesla_preap_pedal.h: checksum, STATE 0/5, channel agreement, minimums), else None. The panda's counter
  rule (advance by 1 or 2) needs the previous frame: PedalCapture applies it."""
  if len(data) != 6:
    return None
  payload = bytes(data)
  one, two, flags = struct.unpack('>HHB', payload[:5])
  if (checksum(PEDAL_ADDRESS, payload[:5]) != payload[5] or (flags >> 4) not in (STATE_OK, STATE_IDLE) or
      one == 65535 or two == 65535 or one < MIN_RAW_ONE or two < MIN_RAW_TWO or
      abs((one - 2 * two) - (AGREE_SLOPE * one + AGREE_OFFSET)) > AGREE_TOLERANCE):
    return None
  return one * M1 + D, flags & 15


def pedal_reading(data):
  frame = pedal_frame(data)
  return None if frame is None else frame[0]


def di_frame(data):
  """(DI_pedalPos / 100, DI_torque1Counter) of a DI_torque1 frame, None when short or SNA."""
  if len(data) != 8 or data[6] == DI_SNA:
    return None
  return data[6] * 0.4 / 100.0, (data[1] >> 5) & 7


def di_gas(data):
  frame = di_frame(data)
  return None if frame is None else frame[0]


def parked(car_state):
  """In Park and stopped, from card's carState of this batch."""
  from opendbc.car import structs
  v = car_state.vEgo
  return car_state.gearShifter == structs.CarState.GearShifter.park and math.isfinite(v) and abs(v) < 0.1


class PedalCapture:
  def __init__(self, params):
    self.params = params
    self.batches = 0
    self.armed = False
    self.stage = None
    self._reset()
    try:
      params.put(ARMED, False, block=True)   # never resume an arm from an earlier card; blocking, so it cannot land after a new arm
    except Exception:
      pass

  def _reset(self):
    self.bus = self.bus_raw = None
    self.start = 0
    self.last_pedal = self.last_di = 0
    self.pedal_counter = self.di_counter = None
    self.pedal = None
    self.di = None
    self.coast = []
    self.rest = None
    self.onset = None
    self.press_frames = self.press_low = 0
    self.press_peak = 0.0
    self.recent = []   # the latest pedal readings (one per step), for the onset average and speed check
    self.onset_before = None   # the "before" average, while the speed check is pending
    self.onset_wait = 0

  def _status(self, stage, message="", **extra):
    if (stage, message) == self.stage:
      return
    self.stage = (stage, message)
    self.params.put(STATUS, {"version": 1, "stage": stage, "message": message[:MESSAGE_MAX], **extra}, block=True)  # parked, armed only

  def _disarm(self, stage, message="", **extra):
    self.armed = False
    self._reset()
    self.params.put(ARMED, False, block=True)
    self._status(stage, message, **extra)

  def update(self, can_list, parked):
    """One step per CAN batch. `parked`: the car is in Park and stopped (from this batch's carState)."""
    self.batches += 1
    if self.batches % ARM_POLL_BATCHES == 0:
      want = self.params.get_bool(ARMED)
      if want and not self.armed:
        self._reset()
        self.stage = None   # a new attempt: always publish its status (the screen clears the old one before arming)
        self.start = self.last_pedal = self.last_di = self.batches
        self.armed = True
        # The saved bytes, read exactly as startup reads them (pedal_preferences: None, b"0" or b"2").
        bus_raw, readable = read_saved(self.params, BUS, 64)
        if not readable or bus_raw not in (None, b"0", b"2"):
          return self._disarm(STAGE_FAILED, BAD_BUS)
        self.bus, self.bus_raw = (0 if bus_raw == b"0" else 2), bus_raw
        self._status(STAGE_COAST)
      elif not want and self.armed:
        self._disarm(STAGE_IDLE, CANCELLED)
    if not self.armed:
      return

    for _, frames in can_list:
      for address, data, src in frames:
        if address == PEDAL_ADDRESS and src == self.bus:
          frame = pedal_frame(data)
          # The panda's rule: each frame's counter advances by 1 or 2; anything else (bad frame, repeat, jump) is a fault.
          if frame is not None and (self.pedal_counter is None or (frame[1] - self.pedal_counter) & 15 in (1, 2)):
            if self.pedal_counter is not None:
              self.pedal, self.last_pedal = frame[0], self.batches
            self.pedal_counter = frame[1]
          else:
            self.pedal_counter, self.pedal = None, None
        elif address == DI_TORQUE1 and src == DI_BUS:
          frame = di_frame(data)
          if frame is not None and (self.di_counter is None or (frame[1] - self.di_counter) & 7 == 1):
            if self.di_counter is not None:
              self.di, self.last_di = frame[0], self.batches
            self.di_counter = frame[1]
          else:
            self.di_counter, self.di = None, None

    if not parked:
      return self._disarm(STAGE_FAILED, NOT_PARKED)
    if self.batches - self.start > TIMEOUT_BATCHES:
      return self._disarm(STAGE_FAILED, TIMED_OUT)
    if self.batches - self.last_pedal > PEDAL_STALE_BATCHES:
      return self._disarm(STAGE_FAILED, PEDAL_LOST)
    if self.pedal is None or self.di is None or self.batches - self.last_di > DI_STALE_BATCHES:
      return
    # One step per card cycle on the latest readings, as BogPilot's 100 Hz controller frame uses CarState's last values.

    raw, gas = self.pedal, self.di
    self.recent = (self.recent + [raw])[-(ONSET_BEFORE_BATCHES + ONSET_AVG_BATCHES):]
    if self.rest is None:
      if gas < PRESS_DI_ONSET:
        self.coast = (self.coast + [raw])[-COAST_FRAMES:]
        if coast_steady(self.coast):
          self.rest = rest_stats(self.coast)
          self._status(STAGE_COAST_OK)
      else:
        self.coast = []
    elif self.onset is None:
      if gas >= PRESS_DI_ONSET:
        if len(self.recent) < ONSET_BEFORE_BATCHES + ONSET_AVG_BATCHES:
          return self._disarm(STAGE_FAILED, TOO_FAST)
        self.onset_before = mean(self.recent[:ONSET_AVG_BATCHES])
        if max(self.recent) - self.onset_before > ONSET_PEAK_MAX:
          return self._disarm(STAGE_FAILED, TOO_FAST)
        self.onset_wait = ONSET_AFTER_BATCHES
        # The 0.1 s mean, but never above the reading at the onset itself (also keeps BogPilot's below-rest wiring check
        # on that single reading).
        zero = min(mean(self.recent[-ONSET_AVG_BATCHES:]), raw)
        self.onset, self.press_frames, self.press_low, self.press_peak = zero, 1, 0, gas
    else:
      if self.onset_before is not None:
        self.onset_wait -= 1
        if gas >= PRESS_DI_FULL:
          return self._disarm(STAGE_FAILED, TOO_FAST)   # full throttle within 0.2 s of the onset
        if self.onset_wait <= 0:
          if (mean(self.recent[-ONSET_AVG_BATCHES:]) - self.onset_before > ONSET_RISE_MAX or
              max(self.recent[-(ONSET_AFTER_BATCHES + 1):]) - self.onset_before > ONSET_PEAK_MAX):
            return self._disarm(STAGE_FAILED, TOO_FAST)
          self.onset_before = None
      self.press_frames += 1
      self.press_peak = max(self.press_peak, gas)
      self.press_low = self.press_low + 1 if gas < PRESS_DI_ONSET else 0
      if gas >= PRESS_DI_FULL:
        self._finish(raw)
      elif self.press_low >= PRESS_RELEASE_FRAMES and self.press_peak < PRESS_DI_MIN:
        self.onset = self.onset_before = None   # a twitch, not a press: wait for the real one
      elif self.press_low >= PRESS_RELEASE_FRAMES or self.press_frames >= PRESS_WINDOW_FRAMES:
        self._disarm(STAGE_FAILED, PRESS_NOT_FULL)

  def _finish(self, full):
    zero, factor, reason = compute(self.rest, self.onset, full)
    if zero is None:
      return self._disarm(STAGE_FAILED, reason)
    zero, factor = float32(zero), float32(factor)
    calibration, why = check_calibration(b"1", self.bus_raw, repr(factor).encode(), repr(zero).encode())
    if calibration is None:
      return self._disarm(STAGE_FAILED, f"The measured calibration would be refused at startup ({why}). Try again.")
    # Fail-safe order: an interruption leaves Done=0 (refused at startup), never a half-changed calibration.
    # Blocking writes inside card's loop: only once, in Park, at the end of a capture.
    try:
      self.params.put(DONE, False, block=True)
      if self.params.get_bool(DONE):   # Params.put can fail without raising: never write values over a "done" flag
        return self._disarm(STAGE_FAILED, NOT_SAVED)
      self.params.put(FACTOR, factor, block=True)
      self.params.put(ZERO, zero, block=True)
      # Done is set only over values read back as written: a silently failed value write leaves Done=0.
      saved = self.params.get(FACTOR) == factor and self.params.get(ZERO) == zero
      if saved:
        self.params.put(DONE, True, block=True)
        saved = self.params.get_bool(DONE)
    except Exception:
      saved = False
    if not saved:
      cleared = False
      try:
        self.params.put(DONE, False, block=True)
        cleared = not self.params.get_bool(DONE)
      finally:
        self._disarm(STAGE_FAILED, NOT_SAVED if cleared else NOT_CLEARED)
      return
    self._disarm(STAGE_SAVED, "Saved. Used from the next start.", factor=factor, zero=zero)


def install(cp, params):
  """The capture for this car, or None for any other car."""
  try:
    if cp.brand == "tesla" and cp.carFingerprint == CAR.TESLA_MODEL_S_PREAP and not cp.notCar:
      return PedalCapture(params)
  except Exception:
    pass
  return None
