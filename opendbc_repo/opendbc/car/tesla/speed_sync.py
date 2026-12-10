"""Speed sync: one-way native selected-speed mirror for the Tesla Model 3/Y. Experimental.

No speed-control state is written here. Normal control packets are owned by the
existing controller. Only a bounded relative set-speed step can be returned: a UI_cruiseControl command or a wheel frame.

Each request is one right-wheel frame: a single click (+-1 mph), or a fast flick
(+-5 clicks) that moves the Tesla to the next multiple of 5. The Tesla only treats
a flick as fast when it starts a new gesture: a scroll soon after the previous one
moves the speed by 1. So fast steps are spaced, and the spacing
is learned.

Steps normally go as UI_cruiseControl (0x213) commands instead: the message the car's UI sends once it has worked out
what a scroll means (about 0.17 s after the wheel moved; the set speed follows about 0.04 s after the command). A whole
change goes out as one run of commands. Wheel frames are the fallback, whenever the commands are refused, go
unanswered or cannot be sent. The panda decides what may be sent. A request the panda does not transmit (no bus-129 return, or a
bus-193 rejection) never reached the car, so it is cleared and retried later.
"""
from dataclasses import dataclass
from collections import deque
import math

from opendbc.car.tesla.values import TeslaFlags, TeslaSafetyFlags

SYNC_FLAG = int(TeslaSafetyFlags.SCROLL_SPEED_SYNC)
MODELS = ("TESLA_MODEL_3", "TESLA_MODEL_Y")


def eligible(cp):
  """A Model 3/Y with StarPilot longitudinal control, its own cruise and the CAN add-on cable (Vehicle CAN)."""
  try:
    return bool(cp.brand == "tesla" and cp.carFingerprint in MODELS and cp.openpilotLongitudinalControl and cp.pcmCruise and
                not cp.passive and not cp.dashcamOnly and not cp.notCar and cp.flags & TeslaFlags.HAS_VEHICLE_BUS and
                len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyParam & TeslaSafetyFlags.LONG_CONTROL)
  except (AttributeError, TypeError, ValueError, IndexError):
    return False


def selected(cp):
  """The car started with the scroll frame admitted, so the comma may own the set speed and scroll the Tesla's to match.
  Whether it does follows the saved switch (openpilot/starpilot/car/tesla/set_speed.py)."""
  try:
    return bool(eligible(cp) and cp.safetyConfigs[0].safetyParam & SYNC_FLAG)
  except (AttributeError, TypeError, ValueError, IndexError):
    return False


def prepare(cp, requested):
  """Admit the scroll frame in the car's parameters at startup (the panda sends it only with this bit)."""
  if eligible(cp):
    cp.safetyConfigs[0].safetyParam &= ~SYNC_FLAG
    if requested:
      cp.safetyConfigs[0].safetyParam |= SYNC_FLAG
  return cp


NS = 1_000_000_000
FRESH_NS = 250_000_000
# No Tesla change by SETTLE_NS: the request went unanswered (the updated panda frees its own request after 0.8 s).
SETTLE_NS = 1_000_000_000
TOKENS_MAX = 30                   # panda rate limit: burst of 30 requests...
TOKEN_REFILL_NS = 1_050_000_000   # ...then one per second (a little slower here so the panda never refuses)
FAST_PAUSE_NS = 2 * NS            # after a refused fast step, single clicks for this long
MANUAL_COMPLETION_NS = 2 * NS
HANDOVER_NS = 100_000_000
TEMPLATE_SEND_NS = 100_000_000    # one wheel-frame period (panda allows 250 ms)
RETURN_NS = 100_000_000           # panda echoes a transmitted frame on bus 129 within ~5 ms
BACKOFF_NS = 300_000_000          # wait after a request the panda refused,
BACKOFF_MAX_NS = 2 * NS           # doubling on each refusal in a row
MANUAL_SETTLE_NS = 600_000_000    # let the Tesla apply the driver's own scroll first,
MANUAL_LANDED_NS = 400_000_000    # or this long once it has shown it
FAST_TICKS = 5
# Fast-step spacing. Measured: a flick 0.1-0.24 s after the previous scroll moved
# the Tesla by 1; the driver's own flicks 0.4 s apart all jumped 5. Start short and
# lengthen on each fast step that lands as a single click; shorten again after a
# run of good ones. Nothing here ever stops the sync.
FAST_GAP_NS = 280_000_000
FAST_GAP_STEP_NS = 100_000_000
FAST_GAP_MAX_NS = 800_000_000
FAST_GAP_RELAX = 30               # good fast steps in a row before trying a shorter gap
FAST_RESPONSE_NS = 250_000_000    # Tesla applies a new gesture after ~0.23 s
STREAM_STEP_NS = 100_000_000      # a click inside a gesture shows up at the next DI frame
ENGAGE_DELAY_NS = 150_000_000     # pandad tells the panda about engagement at 10 Hz
MAX_RETRIES = 3                   # unanswered clicks retried at one speed before waiting

# UI_cruiseControl (0x213): byte 0 bits 0-2 = the step, byte 1 bits 0-3 = counter, byte 2 = checksum.
CMD_ADDR = 0x213
# Commands: 1 +1, 2 up to the next multiple of 5, 3 -1, 4 down to a multiple of 5. 5 and 6 (snap to the speed limit, to the
# speed driven) are not used: both cap the set speed for 0.4-0.7 s, and steps above the cap are ignored.
CMD_STEPS = {1: 1, 3: -1, 2: FAST_TICKS, 4: -FAST_TICKS}  # command -> ticks
SCROLL_TO_STEP_NS = 450_000_000   # a step this soon after a scroll is that scroll's (measured 0.05-0.2 s)
SCROLL_MIN_STEP_NS = 120_000_000  # sooner than this after a scroll is the answer to the frame before it
STEP_AGE_NS = 300_000_000
CMD_UI_FRESH_NS = 1_150_000_000   # the UI sends it twice a second (the panda allows 1.2 s)
CMD_UI_PERIOD_NS = 500_000_000
CMD_UI_EARLY_NS, CMD_UI_LATE_NS = 15_000_000, 20_000_000  # its next frame is due: a step sent on top of it can be lost
CMD_SCROLL_QUIET_NS = 320_000_000 # after any scroll frame the UI may still send that scroll's step (the panda wants 0.3 s)
CMD_CONFIRM_NS = 170_000_000      # the set speed shows a step within 0.11 s; give up on it after this
CMD_LEARN_RUNS = 3                # clean runs before trying a closer spacing
# (how long a step stays asserted, time from one step to the next). The UI's own clicks come 70-100 ms apart; ours worked
# at 75 ms on the road. Times are a little short of a multiple of the 10 ms loop.
CMD_SPACING_NS = ((9_000_000, 18_000_000), (9_000_000, 28_000_000), (18_000_000, 38_000_000), (28_000_000, 48_000_000),
                  (48_000_000, 68_000_000), (48_000_000, 98_000_000), (98_000_000, 198_000_000))
CMD_SPACING_START = 0
CMD_ENGAGE_NS = 20_000_000        # after engaging commands are tried at once: the panda refuses until it knows
CMD_ENGAGE_RETRY_NS = 300_000_000
# After a driver's scroll the UI holds its step for up to 1 s. Only a change of the step counts, so ours then end on that
# same one and stay on it: the UI's next frame changes nothing.
CMD_TRIES = 3                     # unanswered runs before wheel frames take over,
CMD_TRIES_PROVEN = 6              # once the car has answered one (it ignores steps while it caps its own speed)
CMD_OPEN_MAX = 12                 # panda: steps without any change of the set speed
CMD_OPEN_NS = 800_000_000         # ...forgotten after this
CMD_PAUSE_NS = 10 * NS            # how long wheel frames keep it, doubling each time in a row
CMD_REFUSED_NS = 300_000_000      # the same after a refusal by the panda; the first two only wait
CMD_PAUSE_MAX_NS = 120 * NS
# The driver holding the right stalk down (SCCM_rightStalk 0x229, Vehicle CAN): about a second in, the Tesla sets its own
# speed to the limit it detects (measured 1.02-1.07 s). A pull down this long is a hold, everywhere on the comma: the Wheel
# Controls decoder (openpilot starpilot/controllers/tesla_controls.py) uses the same number, so a shorter pull is a press
# and never a hold, and a longer one is a hold and never a press. A change of the Tesla's set speed while the stalk has been
# held this long, or just after it is let go, is the Tesla's hold: card takes it as the comma's set speed instead of
# scrolling it back.
STALK_HOLD_NS = 800_000_000
STALK_AFTER_NS = 400_000_000      # the change can show this long after the stalk is let go
# The stalk's frames come at most 0.2 s apart (measured 0.2032 s): one lost frame must not end a hold, or the Tesla's change
# could arrive in the gap and be scrolled back instead of taken.
STALK_FRESH_NS = 450_000_000
STALK_ADOPT_NS = 1_000_000_000    # nothing is sent while the comma's set speed catches up, for at most this long


def neutral_wheel(data):
  if len(data) != 8 or data[0] & 3 != 1:
    return False
  bits = int.from_bytes(data, "little")
  return (all((bits >> shift) & 3 == 1 for shift in (3, 5, 8, 10, 12, 14)) and
          data[2] & 63 == 0 and data[3] & 63 == 0 and data[4] & 15 == 0)


def right_wheel_input(data):
  bits = int.from_bytes(data, "little")
  return data[3] & 63 != 0 or any((bits >> shift) & 3 != 1 for shift in (8, 10, 12))


def scroll_request(template, ticks):
  """Copy a physical neutral frame and set only the right-wheel scroll count."""
  if not neutral_wheel(template) or ticks not in (-FAST_TICKS, -1, 1, FAST_TICKS):
    return None
  data = bytearray(template)
  data[3] = (data[3] & 0xC0) | (ticks & 0x3F)
  return (0x3C2, bytes(data), 1)


def plan_step(native, target, allow_fast):
  """Return (ticks, expected native) for the next step from native toward target.

  A fast flick lands on the next multiple of 5 in that direction (measured: nearly
  every flick of 3+ clicks did this in one change). Use it only
  when that multiple does not pass the target and saves at least one click.
  """
  sign = 1 if target > native else -1
  if allow_fast:
    nxt = (native // 5 + 1) * 5 if sign > 0 else ((native - 1) // 5) * 5
    if abs(nxt - native) >= 2 and (target - nxt) * sign >= 0:
      return sign * FAST_TICKS, nxt
  return sign, native + sign


def command_frame(ui, counter, command):
  """A copy of the UI's own frame with this step and counter."""
  b0, b1 = (ui[0] & 0xF8) | command, (ui[1] & 0xF0) | (counter & 15)
  return bytes((b0, b1, (b0 + b1 + 0x15) & 0xFF))


def plan_commands(native, target, allow_fast, speed=None):
  """The fewest steps from native to target, as [(command, speed after it)]. May pass the target by 1 and come back
  when that saves at least two steps. A step up while driving faster than the set speed (speed) lands on about the
  speed driven, so it is planned that way."""
  jump = math.floor(speed) if speed is not None else 0

  def search(past):
    low = min(native, target) - past
    high = max(native, target, jump if target > native else 0) + past
    seen, edge = {native: []}, [native]
    while edge:
      following = []
      for at in edge:
        up = [(2, (at // 5 + 1) * 5)] if allow_fast else []
        down = [(4, ((at - 1) // 5) * 5)] if allow_fast else []
        for command, after in ([(c, max(a, jump)) for c, a in up + [(1, at + 1)]] + down + [(3, at - 1)]):
          if low <= after <= high and after > 0 and after not in seen:
            seen[after] = seen[at] + [(command, after)]
            following.append(after)
      if target in seen:
        return seen[target]
      edge = following
    return []
  straight, past = search(0), search(1)
  return past if past and (not straight or len(straight) - len(past) >= 2) else straight


def plan_ending(native, target, end, allow_fast, speed=None):
  """The fewest steps from native to target whose last one is this command, or [] if there are none."""
  if end in (1, 2) and speed is not None and math.floor(speed) > target:
    return []
  if end in (2, 4) and (target % 5 or not allow_fast):
    return []
  before = {1: (target - 1,), 3: (target + 1,), 2: range(target - 5, target), 4: range(target + 1, target + 6)}[end]
  best = []
  for at in before:
    steps = plan_commands(native, at, allow_fast, speed) if at != native else []
    if (steps or at == native) and at > 0 and (not best or len(steps) + 1 < len(best)):
      best = steps + [(end, target)]
  return best


@dataclass
class Run:
  """One run of commands: what is planned, what has been sent and what the set speed should become."""
  start: int
  target: int
  steps: list
  sent: int = 0
  predicted: int = 0
  learn: bool = True
  hold: int = 0                   # the step of the UI's it ends on and stays on


@dataclass(frozen=True)
class SyncAuthority:
  observed_boot_ns: int
  target_kph: float
  is_metric: bool
  configuration_id: str
  software_owned: bool
  document_hash: str = ""
  vehicle_hash: str = ""
  drive_start_ns: int = 0
  manual_receipts: tuple = ()


@dataclass(frozen=True)
class ManualReceipt:
  boot_ns: int
  frame_index: int
  name: str
  fast: bool
  worker_session: str
  sequence: int
  document_hash: str
  vehicle_hash: str
  drive_start_ns: int
  processed_boot_ns: int
  target_kph: float


@dataclass
class Pending:
  before: float
  direction: int
  units: int
  sent_ns: int
  data: bytes
  ticks: int = 0
  retry: bool = False
  returned: bool = False
  expected: int = 0
  gap_ns: int = 0                 # time since the previous scroll when sent


class SpeedSynchronizer:
  def __init__(self):
    self.template = None
    self.template_ns = 0
    self.driver_ns = 0
    self.native_ns = 0
    self.native = None
    self.units = None
    self.cruise_state = None
    self.autopark = None
    self.counter = None
    self.di_valid = False
    self.di_key = (0, -1)
    self.wheel_stamp = 0
    self.pending = None
    self.unanswered = None
    self.unanswered_count = 0
    self.last_sent = 0
    self.last_template_sent = 0
    self.last_update = 0
    self.backoff_until = 0
    self.target = None
    self.steps = 0
    self.blocked = None
    self.status = "idle"
    self.active = False
    self.authority_id = None
    self.manual_armed = False
    self.manual_active = None
    self.manual_queue = []
    self.manual_receipts = {}
    self.manual_receipt_acks = []
    self.manual_ack_key = (0, -1)
    self.wheel_key = (0, -1)
    self.wheel_held = False       # the last wheel frame was a tilt or press without a scroll
    self.gas_was_pressed = False
    self.handover_until = 0
    self.response_ns = 0
    self.history = deque(maxlen=32)
    self.failure_logged = False
    # Nothing is switched off for good: a refusal only pauses that feature.
    self.fast_paused_until = 0
    self.retry_refused = False
    self.tokens = TOKENS_MAX
    self.refill_ns = 0
    self.last_scroll_ns = 0       # last scroll the Tesla saw: our sent request or the driver's
    self.fast_gap_ns = FAST_GAP_NS
    self.fast_streak = 0
    self.engaged_ns = 0
    self.refusals = 0
    self.notices = []
    self.noticed = set()
    # UI_cruiseControl commands
    self.ui = None                # the UI's own last frame
    self.ui_ns = 0
    self.ui_key = (0, -1)
    self.cmd_counter = 0
    self.cmd_ns = 0               # when our last step was sent
    self.cmd_asserted = False     # it has not been returned to idle yet
    self.cmd_echoes = deque(maxlen=8)  # (sent_ns, data) of steps the panda has not reported on
    self.cmd_run = None
    self.cmd_level = CMD_SPACING_START
    self.cmd_fastest = 0          # closest spacing still worth trying this drive
    self.cmd_clean = 0
    self.cmd_unanswered = 0
    self.cmd_proven = False
    self.cmd_pauses = 0
    self.cmd_paused_until = 0
    self.cmd_keep = 0             # the step we stay on until the UI's frame takes its place
    self.cmd_need_idle = False    # the UI holds a step: end it first
    self.ui_timer_ns = 0          # the UI's twice-a-second frame, which runs on its own clock
    self.cmd_wait = False         # this pause only waits: no wheel frames meanwhile
    self.cmd_open = 0
    # The driver's steps, for card to apply to the comma's set speed
    self.direct = False           # the UI's steps have been seen: they are what counts, not the wheel gestures
    self.driver_steps = deque(maxlen=16)
    self.scroll_ns = 0            # the driver's last right-wheel scroll frame,
    self.scroll_ticks = 0         # the clicks of that scroll so far,
    self.scroll_start_ns = 0      # when it started,
    self.scroll_id = 0
    self.scroll_step = 0          # what it was counted as,
    self.scroll_open = False      # whether the UI's step for it is still to come,
    self.scroll_ignored = False   # and whether it was a tilt or press springing back
    self.verdict_ns = 0
    self.native_changed_ns = 0
    self.own_wheel_ns = 0         # our own last wheel frame on the bus, and whether its step has been seen
    self.own_wheel_open = False
    self.own_wheel_ticks = 0
    self.cmd_hold_until = 0       # steps of a run that was cut short may still be landing
    # The right stalk held down: the Tesla's own set speed for card to take
    self.stalk_key = (0, -1)
    self.stalk_ns = 0             # the stalk's last frame
    self.stalk_down_ns = 0        # when the stalk went down, 0 while it is not down
    self.stalk_up_ns = 0          # when a hold was let go
    self.stalk_adopt = None       # (stamp, the Tesla's new set speed, its units)
    self.stalk_wait_until = 0
    self.stalk_wait_speed = None

  def _cmd_drop(self):
    if self.cmd_run is not None:
      if self.cmd_run.sent:
        self.cmd_hold_until = self.cmd_ns + CMD_CONFIRM_NS
      self.cmd_run = None

  def _cmd_pause(self, reason, now_ns):
    self._cmd_drop()
    self.cmd_echoes.clear()
    self.cmd_unanswered = 0
    first = CMD_PAUSE_NS if reason == "no_response" else CMD_REFUSED_NS
    self.cmd_paused_until = now_ns + min(first << min(self.cmd_pauses, 4), CMD_PAUSE_MAX_NS)
    self.cmd_pauses += 1
    self.cmd_wait = reason != "no_response" and self.cmd_pauses <= 2
    self._notice("commands_paused", reason=reason)
    self._record("commands_paused", now_ns, reason=reason)

  def _observe_command(self, data, bus, stamp, frame_index):
    if bus == 1:
      key = (stamp, frame_index)
      if key <= self.ui_key or len(data) != 3 or data[2] != (data[0] + data[1] + 0x15) & 0xFF:
        return
      self.ui_key = key
      previous = self.ui[0] & 7 if self.ui is not None else data[0] & 7
      self.ui, self.ui_ns = bytes(data), stamp
      self.direct = True
      step = data[0] & 7
      if step == previous:
        self.ui_timer_ns = stamp
      if step != previous and step in CMD_STEPS:
        self._verdict(stamp)
      self.cmd_counter = data[1] & 15
      self.cmd_keep = 0
      if step:
        self.cmd_asserted = False   # it stands in place of our step: an idle frame of ours would cut it short
        self.cmd_need_idle = False
        if self.cmd_run is not None and self.cmd_run.hold == step:
          return
      # An idle frame of the UI's does not end our step: the car ignores it when its counter repeats ours. Ours always does.
      if step and self.cmd_run is not None:
        # The driver's own scroll: the rest is planned again from where the Tesla ends up.
        self._record("run_ended_by_ui", stamp)
        self._cmd_drop()
    elif any(stamp >= sent and bytes(data) == frame for sent, frame in self.cmd_echoes):
      self.cmd_echoes = deque((entry for entry in self.cmd_echoes if entry[1] != bytes(data)), maxlen=8)
      if bus == 129:
        if self.cmd_asserted and not self.cmd_echoes:
          self.cmd_counter = data[1] & 15  # the last frame on the bus, ours or the UI's, sets the next counter
        self.steps += 1
      else:
        self.tokens = min(self.tokens + 1, TOKENS_MAX)
        self.cmd_asserted, self.cmd_keep = False, 0
        if stamp < self.engaged_ns + CMD_ENGAGE_RETRY_NS:
          # The panda has not heard of the engagement yet: try again at once. The step never went out.
          self.cmd_run = None
          self.cmd_paused_until = stamp + CMD_ENGAGE_NS
          self.cmd_wait = True
        else:
          self._cmd_pause("panda_rejected", stamp)

  def _verdict(self, stamp):
    """A new step from the UI: the answer to one of our own wheel frames, or what the Tesla made of the driver's scroll.
    It never changes the comma's count; it ends that scroll and shows when the Tesla has acted on it."""
    recent = self.scroll_ns and 0 <= stamp - self.scroll_ns < SCROLL_TO_STEP_NS
    if self.own_wheel_open and stamp - self.own_wheel_ns < SCROLL_TO_STEP_NS:
      self.own_wheel_open = False
      if not recent or self.scroll_ns < self.own_wheel_ns or stamp - self.scroll_ns < SCROLL_MIN_STEP_NS:
        return
    if recent:
      self.scroll_open = False
      self.verdict_ns = stamp

  def _count_step(self, ticks, stamp):
    self.scroll_step = ticks
    self.driver_steps.append((stamp, self.scroll_id, ticks))
    self._record("driver_step", stamp, id=self.scroll_id, ticks=ticks)

  def _observe_scroll(self, ticks, stamp, ignored):
    """Count a scroll on its first frame. Frames until the UI's step for it are the same scroll: more clicks can make it
    a fast one (three or more, the Tesla's own rule), never a second step."""
    if not (self.scroll_open and stamp - self.scroll_ns <= CMD_SCROLL_QUIET_NS and ticks * self.scroll_ticks > 0):
      self.scroll_id += 1
      self.scroll_ticks, self.scroll_step, self.scroll_start_ns = 0, 0, stamp
      self.scroll_open, self.scroll_ignored = not ignored, ignored
    self.scroll_ticks += ticks
    self.scroll_ns = stamp
    step = (FAST_TICKS if abs(self.scroll_ticks) >= 3 else 1) * (1 if ticks > 0 else -1)
    if not self.scroll_ignored and step != self.scroll_step:
      self._count_step(step, stamp)

  def take_driver_steps(self, now_ns):
    """(scroll, step) pairs, each once. A later step for the same scroll replaces the one before."""
    steps = tuple((scroll, ticks) for stamp, scroll, ticks in self.driver_steps if 0 <= now_ns - stamp <= STEP_AGE_NS)
    self.driver_steps.clear()
    return steps

  def _cmd_release(self, now_ns):
    """The idle frame that ends our step: it must go out whatever else happens."""
    self.cmd_asserted, self.cmd_keep = False, 0
    if self.ui is None or (self.ui[0] & 7 and (self.cmd_run is None or not self.cmd_run.hold)):
      return None
    self.cmd_counter = (self.cmd_counter + 1) & 15
    return (CMD_ADDR, command_frame(self.ui, self.cmd_counter, 0), 1)

  def _cmd_available(self, now_ns):
    return (now_ns >= self.cmd_paused_until and self.ui is not None and 0 < self.ui_ns <= now_ns <= self.ui_ns + CMD_UI_FRESH_NS and
            self.ui[0] & 7 == 0 and self.ui[0] & 8 and self.pending is None and
            self.template is not None and 0 < self.template_ns <= now_ns <= self.template_ns + 2 * TEMPLATE_SEND_NS and
            now_ns > self.last_scroll_ns + CMD_SCROLL_QUIET_NS)

  def _cmd_resolve(self, native, now_ns):
    """Judge a run whose steps are all sent. True while it must still be waited for."""
    run = self.cmd_run
    if run.sent < len(run.steps):
      return False
    if self.native_ns > self.cmd_ns and native == run.predicted:
      self.cmd_proven, self.cmd_unanswered, self.cmd_pauses = True, 0, 0
      self._record("run_answered", now_ns, start=run.start, sent=run.sent, spacing=self.cmd_level)
      if run.learn and run.sent >= 2:
        self.cmd_clean += 1
        if self.cmd_clean >= CMD_LEARN_RUNS and self.cmd_level > self.cmd_fastest:
          self.cmd_level -= 1
          self.cmd_clean = 0
      self.cmd_run = None
      return False
    if now_ns < self.cmd_ns + CMD_CONFIRM_NS:
      self.status = "waiting_for_response"
      return True
    self._record("run_missed", now_ns, start=run.start, predicted=run.predicted, sent=run.sent, spacing=self.cmd_level)
    if native == run.start:
      self.cmd_unanswered += 1
      if self.cmd_unanswered >= (CMD_TRIES_PROVEN if self.cmd_proven else CMD_TRIES):
        self._cmd_pause("no_response", now_ns)
    else:
      self.cmd_proven, self.cmd_unanswered = True, 0
      if run.learn and run.sent >= 2 and min(run.start, run.predicted) < native < max(run.start, run.predicted):
        # Some steps were lost: space them further, and don't come this close again on this drive.
        self.cmd_fastest = min(self.cmd_level + 1, len(CMD_SPACING_NS) - 1)
        self.cmd_level, self.cmd_clean = self.cmd_fastest, 0
        self._notice("commands_spaced_further", spacing=self.cmd_level)
    self.cmd_run = None
    return False

  def _cmd_step(self, native, target, now_ns, speed):
    """The next command toward target, or None to wait."""
    run = self.cmd_run
    base = native if run is None else run.predicted
    if run is None or run.target != target:
      steps = plan_commands(base, target, allow_fast=self.units == 0, speed=speed)
      learn = True
      if self.cmd_unanswered:
        steps, learn = steps[:1], False  # the car ignored the last one: try a single step until it answers
      if target > base and speed is not None and speed > base:
        learn = False  # where a step up lands is only known roughly: says nothing about the spacing
      if run is None:
        run = self.cmd_run = Run(native, target, steps, predicted=native, learn=learn)
      else:
        run.target, run.steps, run.learn = target, run.steps[:run.sent] + steps, run.learn and learn
    if run.sent >= len(run.steps):
      self.status = "waiting_for_response"
      return None
    hold, period = CMD_SPACING_NS[self.cmd_level]
    if self.cmd_echoes and now_ns - self.cmd_echoes[0][0] >= RETURN_NS:
      self._cmd_pause("no_bus_return", now_ns)
      return None
    if now_ns > self.cmd_ns + CMD_OPEN_NS:
      self.cmd_open = 0
    if self.cmd_open >= CMD_OPEN_MAX:
      self.status = "waiting_for_response"
      return None
    if self._ui_frame_due(now_ns) < CMD_UI_EARLY_NS + CMD_UI_LATE_NS:
      self.status = "waiting_for_ui_frame"
      return None
    if self.cmd_asserted or now_ns < self.cmd_ns + period:
      self.status = "request_pending"
      return None
    return self._send_step(run, now_ns)

  def _ui_frame_due(self, now_ns):
    """Time from now to the end of the UI's next twice-a-second frame's window, counted from when that window opens."""
    if not self.ui_timer_ns:
      return CMD_UI_PERIOD_NS
    since = now_ns - self.ui_timer_ns + CMD_UI_EARLY_NS
    if since < CMD_UI_PERIOD_NS:
      return CMD_UI_PERIOD_NS
    return since % CMD_UI_PERIOD_NS

  def _ui_frame_in(self, now_ns):
    """How long until the UI's next twice-a-second frame may come; 0 while it is due."""
    if not self.ui_timer_ns or now_ns - self.ui_timer_ns > 2 * CMD_UI_PERIOD_NS:
      return 0
    return max(0, self.ui_timer_ns + CMD_UI_PERIOD_NS - CMD_UI_EARLY_NS - now_ns)

  def _scroll_overlaps(self):
    """The scroll started close to one of our own wheel frames: the UI makes one step of both."""
    return bool(self.own_wheel_ns) and abs(self.scroll_start_ns - self.own_wheel_ns) < SCROLL_TO_STEP_NS

  def _held_run(self, native, target, now_ns, speed):
    """Steps while the UI still holds one for the driver's last scroll, ending on that same one. (handled, message)."""
    run = self.cmd_run
    held = self.ui[0] & 7 if self.ui is not None else 0
    period = CMD_SPACING_NS[self.cmd_level][1]
    if (run is None and held in CMD_STEPS and native != target and not self.scroll_open and self.cmd_proven and self.units == 0 and
        self.ui[0] & 8 and self.ui_ns <= now_ns <= self.ui_ns + CMD_UI_FRESH_NS and now_ns >= self.cmd_paused_until and
        now_ns >= self.cmd_hold_until and self.pending is None and self.tokens > 0 and now_ns > self.engaged_ns + ENGAGE_DELAY_NS and
        self.template is not None and 0 < self.template_ns <= now_ns <= self.template_ns + 2 * TEMPLATE_SEND_NS and
        now_ns > max(self.last_scroll_ns, self.own_wheel_ns) + CMD_SCROLL_QUIET_NS and now_ns > self.verdict_ns + CMD_CONFIRM_NS):
      steps = plan_ending(native, target, held, True, speed)
      # The UI's own frame must not come while the step is between: it would count.
      # the idle frame that ends the UI's step spends a token too
      if steps and len(steps) + 1 <= self.tokens and self._ui_frame_in(now_ns) > (len(steps) + 2) * period:
        run = self.cmd_run = Run(native, target, steps, predicted=native, learn=False, hold=held)
        self.cmd_need_idle = True
    if run is None or not run.hold:
      return bool(self.cmd_keep), None
    if run.sent >= len(run.steps) and (now_ns > self.cmd_ns + CMD_CONFIRM_NS or self.native_ns > self.cmd_ns and native == run.predicted):
      self.cmd_run = None
      return bool(self.cmd_keep), None
    self.status = "request_pending"
    if self.cmd_need_idle:
      self.cmd_need_idle = False
      self.cmd_ns = now_ns - period + 8_000_000
      self.tokens = max(self.tokens - 1, 0)
      return True, self._cmd_release(now_ns)
    if run.sent >= len(run.steps) or self.cmd_asserted or now_ns < self.cmd_ns + period or self.cmd_open >= CMD_OPEN_MAX or self.tokens <= 0:
      return True, None
    message = self._send_step(run, now_ns)
    if run.sent >= len(run.steps):
      self.cmd_keep = run.hold
    return True, message

  def _send_step(self, run, now_ns):
    command, after = run.steps[run.sent]
    self.cmd_counter = (self.cmd_counter + 1) & 15
    data = command_frame(self.ui, self.cmd_counter, command)
    run.sent += 1
    self.cmd_open += 1
    run.predicted = after
    self.cmd_ns, self.cmd_asserted = now_ns, True
    self.cmd_echoes.append((now_ns, data))
    self.tokens = max(self.tokens - 1, 0)
    self.last_sent = now_ns
    self.status = "request_pending"
    self._record("command", now_ns, command=command, predicted=after, hold=run.hold)
    return (CMD_ADDR, data, 1)

  def observe(self, packets):
    """Use original arrival timestamps; cached values never refresh freshness."""
    for stamp, frames in packets:
      if type(stamp) is not int or stamp <= 0:
        continue
      for frame_index, (address, data, bus) in enumerate(frames):
        if address == CMD_ADDR and bus in (1, 129, 193):
          self._observe_command(data, bus, stamp, frame_index)
          continue
        if address == 0x3C2 and bus in (129, 193):
          # Panda echo of a frame we asked it to send: 129 = transmitted,
          # 193 = refused by safety. Exact bytes and clock must match.
          p = self.pending
          if bus == 129:
            self.own_wheel_ns, self.own_wheel_open = stamp, True
            self.own_wheel_ticks = (data[3] & 63) - (64 if data[3] & 32 else 0)
          if p is not None and not p.returned and stamp >= p.sent_ns and bytes(data) == p.data:
            if bus == 129:
              p.returned = True
              self.last_scroll_ns = max(self.last_scroll_ns, p.sent_ns)
              self.refusals = 0
              self.steps += 1
              self.tokens = max(self.tokens - 1, 0)
            else:
              self._not_transmitted(p, "panda_rejected")
          continue
        if address == 0x3C2 and bus == 1:
          key = (stamp, frame_index)
          if key == self.wheel_key:
            continue
          if key < self.wheel_key:
            self.template = None
            self.blocked = "wheel_clock_reversal"
            continue
          self.wheel_key = key
          self.wheel_stamp = stamp
          if len(data) != 8:
            self.template = None
            if self.manual_active:
              self._pause_manual("ambiguous_manual_input")
            self.manual_armed = False
            continue
          mux = data[0] & 3
          if mux == 0:
            continue
          if mux != 1:
            self.template = None
            if self.manual_active:
              self._pause_manual("ambiguous_manual_input")
            self.manual_armed = False
            continue
          held = self.wheel_held
          self._observe_manual(data, stamp, frame_index)
          # A wheel tilted or pressed often clicks once as it springs back: not a scroll.
          ignored = held and data[3] & 63 in (1, 63) or not neutral_wheel(data[:3] + bytes((data[3] & 0xC0,)) + data[4:])
          if neutral_wheel(data):
            self.template, self.template_ns = bytes(data), stamp
          else:
            self.template = None
            if not right_wheel_input(data):
              continue  # the left wheel (volume) has nothing to do with the set speed
            self.driver_ns = stamp
            self.last_scroll_ns = max(self.last_scroll_ns, stamp)
            if data[3] & 63:
              self._observe_scroll((data[3] & 63) - (64 if data[3] & 32 else 0), stamp, ignored)
            # Genuine controls take priority. The request stays outstanding
            # until the Tesla's speed changes; direction is then recomputed
            # from reality, so nothing is repeated blindly.
            if self.pending is not None:
              self._record("input_during_request", stamp)
            self._cmd_drop()
        elif address == 0x229 and bus == 1:
          self._observe_stalk(data, stamp, frame_index)
        elif address == 0x286 and bus == 0:
          # Several DI frames can share one receive batch (same stamp), so
          # order by (stamp, index) like the wheel frames above.
          key = (stamp, frame_index)
          if key <= self.di_key:
            if key < self.di_key:
              self.blocked = "feedback_clock_reversal"
              self.native_ns = 0
            continue
          self.di_key = key
          if len(data) != 8 or data[0] != ((0x86 + 2 + sum(data[1:])) & 0xFF):
            self.di_valid = False
            continue
          counter = data[1] & 15
          advancing = self.counter is None or (counter - self.counter) % 16 == 1
          self.counter = counter
          # Same rule as the panda: a frame after a counter gap is not used,
          # and nothing may be sent until the next in-sequence frame.
          self.di_valid = advancing
          if not advancing:
            continue
          bits = int.from_bytes(data, "little")
          native = ((bits >> 15) & 511) * .5
          if native != self.native:
            self.cmd_open = 0
            self.native_changed_ns = stamp
            if self.native is not None and native > 0 and self._stalk_holding(stamp):
              self.stalk_adopt = (stamp, native, (bits >> 24) & 1)
              self.stalk_wait_until, self.stalk_wait_speed = stamp + STALK_ADOPT_NS, math.floor(native + .5)
              self._record("stalk_hold_speed", stamp, before=self.native, after=native)
          self.native = native
          self.units = (bits >> 24) & 1  # 0 mph, 1 km/h
          self.cruise_state = (bits >> 12) & 7
          self.autopark = (bits >> 25) & 15
          self.native_ns = stamp

  def _observe_manual(self, data, stamp, frame_index):
    right = data[3] & 63
    right = right - 64 if right >= 32 else right
    if right:
      released = bytearray(data)
      released[3] &= 0xC0
      name = "right_wheel_up" if right > 0 else "right_wheel_down"
      if self.manual_active is None and self.wheel_held and abs(right) == 1 and neutral_wheel(released):
        # A wheel tilted or pressed often clicks once as it springs back. That click ends the nudge and is not a
        # scroll: the comma does not act on it, so nothing waits for it, and the Tesla's change is corrected below.
        self._record("nudge_release_click", stamp)
        self.wheel_held = False
        self.manual_armed = False
        return
      if (not neutral_wheel(released) or
          self.manual_active is None and not (self.manual_armed and self.template is not None and
            0 < self.template_ns <= stamp <= self.template_ns + FRESH_NS) or
          self.manual_active is not None and self.manual_active[0] != name):
        self._pause_manual("ambiguous_manual_input")
        return
      peak = max(abs(right), self.manual_active[1] if self.manual_active else 0)
      self.manual_active = (name, peak)
      self.manual_armed = False
      self.wheel_held = False
    elif neutral_wheel(data):
      if self.manual_active:
        if len(self.manual_queue) >= 16:
          self._fail("manual_input_overflow")
        else:
          name, peak = self.manual_active
          if not self.direct:  # card counts the UI's steps itself: there is no receipt to wait for
            self.manual_queue.append((stamp, frame_index, name, peak >= 2))
        self.manual_active = None
      self.manual_armed = True
      self.wheel_held = False
    else:
      if self.manual_active:
        self._pause_manual("ambiguous_manual_input")
      self.manual_active = None
      self.manual_armed = False
      self.wheel_held = True

  def _observe_stalk(self, data, stamp, frame_index):
    key = (stamp, frame_index)
    if key <= self.stalk_key or len(data) < 3:
      return
    self.stalk_key, self.stalk_ns = key, stamp
    if ((int.from_bytes(data, "little") >> 12) & 7) in (3, 4):  # down, first click or all the way
      if not self.stalk_down_ns:
        self.stalk_down_ns = stamp
        self._cmd_drop()  # the driver's own control: nothing of ours goes out while it is held
    elif self.stalk_down_ns:
      if stamp - self.stalk_down_ns >= STALK_HOLD_NS:
        self.stalk_up_ns = stamp
      self.stalk_down_ns = 0

  def _stalk_down(self, now_ns):
    """The stalk is held down now, by its own current frames."""
    return bool(self.stalk_down_ns and abs(now_ns - self.stalk_ns) <= STALK_FRESH_NS)

  def _stalk_holding(self, stamp):
    return bool(self._stalk_down(stamp) and stamp - self.stalk_down_ns >= STALK_HOLD_NS or
                self.stalk_up_ns and 0 <= stamp - self.stalk_up_ns <= STALK_AFTER_NS)

  def take_stalk_hold(self, now_ns):
    """The Tesla's set speed after a stalk hold set it to the limit, as (speed, units: 0 mph, 1 km/h), once; or None."""
    adopt, self.stalk_adopt = self.stalk_adopt, None
    if adopt is None or not 0 <= now_ns - adopt[0] <= STALK_ADOPT_NS:
      return None
    return adopt[1], adopt[2]

  def _pause_manual(self, reason):
    """Wheel input that cannot be read as one clean scroll. The comma's own input reader ignores the same gesture, so
    nothing waits for it: sync carries on and, after the driver's settle time, puts the Tesla back on the comma's speed.
    Logged once per engagement."""
    self._notice(reason)
    self._record(reason, self.last_update)
    self.manual_active = None
    self.manual_armed = False

  def accept_manual_receipts(self, authority, now_ns):
    # Metadata may arrive before Card sees the corresponding CAN batch. Cache
    # only bounded, validated receipts; never infer a gesture from the receipt.
    if type(authority.manual_receipts) is not tuple or len(authority.manual_receipts) > 16:
      self._fail("invalid_manual_receipts")
      return
    for receipt in authority.manual_receipts:
      if not isinstance(receipt, ManualReceipt):
        continue
      try:
        good = (
          type(receipt.boot_ns) is int and type(receipt.processed_boot_ns) is int and
          0 < receipt.boot_ns <= receipt.processed_boot_ns <= now_ns and
          type(receipt.frame_index) is int and 0 <= receipt.frame_index < 4096 and
          receipt.name in ("right_wheel_up", "right_wheel_down") and type(receipt.fast) is bool and
          type(receipt.worker_session) is str and len(receipt.worker_session) == 32 and
          all(c in "0123456789abcdef" for c in receipt.worker_session) and
          type(receipt.sequence) is int and receipt.sequence > 0 and
          receipt.document_hash == authority.document_hash and len(authority.document_hash) == 64 and
          receipt.vehicle_hash == authority.vehicle_hash and len(authority.vehicle_hash) == 64 and
          type(receipt.drive_start_ns) is int and receipt.drive_start_ns == authority.drive_start_ns > 0 and
          type(receipt.target_kph) in (int, float) and math.isfinite(receipt.target_kph) and
          0 < receipt.target_kph < 255)
      except (AttributeError, TypeError, ValueError):
        good = False
      if not good:
        continue
      if now_ns > receipt.boot_ns + MANUAL_COMPLETION_NS:
        # Validated but expired metadata cannot complete a gesture. Dispose of
        # it explicitly so it cannot occupy the producer queue indefinitely;
        # update() independently faults any unconfirmed observed gesture.
        self._ack_manual_receipt(receipt)
        continue
      key = (receipt.boot_ns, receipt.frame_index)
      if key <= self.manual_ack_key:
        self._ack_manual_receipt(receipt)
        continue
      if key not in self.manual_receipts and len(self.manual_receipts) >= 16:
        self._fail("manual_receipt_overflow")
        return
      if key in self.manual_receipts and self.manual_receipts[key] != receipt:
        self._fail("conflicting_manual_receipt")
        return
      self.manual_receipts[key] = receipt
      self._ack_manual_receipt(receipt)
    self.manual_receipts = {key: r for key, r in self.manual_receipts.items() if now_ns <= r.boot_ns + MANUAL_COMPLETION_NS}
    while self.manual_queue:
      stamp, index, name, fast = self.manual_queue[0]
      receipt = self.manual_receipts.get((stamp, index))
      if receipt is None:
        break
      if (receipt.name, receipt.fast) != (name, fast):
        self._fail("manual_receipt_mismatch")
        return
      self.manual_queue.pop(0)
      self.manual_receipts.pop((stamp, index))
      self.manual_ack_key = (stamp, index)
      self.target = None  # Re-read the processed target; never write its owner.

  def _ack_manual_receipt(self, receipt):
    # Acknowledge metadata custody only; this never acknowledges or repeats a
    # speed action. Card removes exactly these immutable receipts next frame.
    if receipt not in self.manual_receipt_acks:
      if len(self.manual_receipt_acks) >= 16:
        self._fail("manual_receipt_ack_overflow")
      else:
        self.manual_receipt_acks.append(receipt)

  def take_manual_receipt_acks(self):
    result = tuple(self.manual_receipt_acks)
    self.manual_receipt_acks.clear()
    return result

  def _fail(self, reason):
    if not self.blocked:
      self._record("fault", self.last_update, reason=reason)
    self.blocked = reason
    self.pending = None
    self.unanswered = None
    self._reset_handover()
    self.status = reason
    return None

  def _notice(self, kind, **extra):
    # One log line per kind per engagement; these are recoverable pauses.
    if kind not in self.noticed:
      self.noticed.add(kind)
      self.notices.append(dict(kind=kind, native=self.native, target=self.target, **extra))

  def _not_transmitted(self, p, reason):
    """The panda never put this frame on the bus, so the car never saw it."""
    self.pending = None
    if abs(p.ticks) > 1:
      # Use single clicks for a while, then try fast steps again.
      self.fast_paused_until = self.last_update + FAST_PAUSE_NS
      self._notice("fast_step_refused", reason=reason)
    elif p.retry:
      # Wait for the Tesla's speed to change for this request only.
      self.retry_refused = True
      self._notice("retry_refused", reason=reason)
    else:
      self._notice("request_not_transmitted", reason=reason)
      self.backoff_until = self.last_update + min(BACKOFF_NS << min(self.refusals, 3), BACKOFF_MAX_NS)
      self.refusals += 1
    self._record("not_transmitted", self.last_update, reason=reason, ticks=p.ticks)

  def _learn_fast_gap(self, p):
    landed = math.floor(self.native + .5)
    before = math.floor(p.before + .5)
    if landed == p.expected:
      self.fast_streak += 1
      if self.fast_streak >= FAST_GAP_RELAX and self.fast_gap_ns > FAST_GAP_NS:
        self.fast_gap_ns = max(self.fast_gap_ns - FAST_GAP_STEP_NS, FAST_GAP_NS)
        self.fast_streak = 0
    elif abs(landed - before) == 1 and abs(p.expected - before) >= 2:
      # The Tesla took it as part of the previous gesture: space them further.
      self.fast_streak = 0
      if p.gap_ns < FAST_GAP_MAX_NS:
        self.fast_gap_ns = min(max(self.fast_gap_ns, p.gap_ns) + FAST_GAP_STEP_NS, FAST_GAP_MAX_NS)
      self._notice("fast_step_landed_single", gap_ns=p.gap_ns, fast_gap_ns=self.fast_gap_ns)
      self._record("fast_landed_single", self.last_update, gap_ns=p.gap_ns, fast_gap_ns=self.fast_gap_ns)

  def _reset_handover(self):
    self.gas_was_pressed = False
    self.handover_until = 0

  def _record(self, event, now_ns, **extra):
    self.history.append(dict(event=event, boot_ns=now_ns, native=self.native,
                             target=self.target, native_ns=self.native_ns,
                             template_ns=self.template_ns, last_sent=self.last_sent,
                             units=self.units, cruise_state=self.cruise_state, **extra))

  def _display(self, speed_kph):
    return None if speed_kph is None else (speed_kph if self.units else speed_kph / 1.609344)

  def _cmd_continue(self, native, target, now_ns, speed_kph):
    """Carry on a run under way; end it if a command cannot be sent now."""
    if self.tokens <= 0 or not self._cmd_available(now_ns):
      if self.cmd_run.sent < len(self.cmd_run.steps):
        self.cmd_run.steps = self.cmd_run.steps[:self.cmd_run.sent]  # judge what was sent, then start again
      return None
    return self._cmd_step(native, target, now_ns, self._display(speed_kph))

  def _resolve_pending(self, now_ns):
    """Advance the outstanding request. Returns True while it still blocks sending."""
    p = self.pending
    if p is None:
      return False
    if self.units is not None and self.units != p.units:
      self._fail("units_changed_during_request")
      return True
    if not p.returned and now_ns - p.sent_ns >= RETURN_NS:
      self._not_transmitted(p, "no_bus_return")
      return True
    if self.native_ns > p.sent_ns and self.native != p.before:
      # Fresh selected-speed feedback releases one outstanding request.
      # This is not an acknowledgement of command delivery or input origin:
      # Tesla may change its selection independently. Recompute from reality.
      self.pending = None
      self.unanswered = None
      self.unanswered_count = 0
      self.retry_refused = False
      self.response_ns = self.native_ns
      if abs(p.ticks) == FAST_TICKS:
        self._learn_fast_gap(p)
      self._record("native_response", now_ns, before=p.before, sent_ns=p.sent_ns, ticks=p.ticks)
      self.status = "native_speed_changed"
      return False
    if now_ns - p.sent_ns >= SETTLE_NS:
      # Unanswered. The panda keeps its own request open until the speed
      # changes (or, with the updated firmware, until its 1 s timeout).
      self.pending = None
      self.unanswered = p
      self.unanswered_count += 1
      self._notice("no_native_response", before=p.before, ticks=p.ticks)
      self._record("unanswered", now_ns, before=p.before, ticks=p.ticks)
      return True
    self.status = "waiting_for_response"
    return True

  def update(self, now_ns, *, target_kph, enabled, safe, longitudinal_active=True, gas_pressed=False, speed_kph=None):
    if (self.cmd_asserted and not self.cmd_keep and type(now_ns) is int and
        now_ns >= self.cmd_ns + CMD_SPACING_NS[self.cmd_level][0]):
      release = self._cmd_release(now_ns)
      if release is not None:
        return release
    if not enabled or not safe or self.blocked:
      self._cmd_drop()
      self.cmd_keep, self.cmd_need_idle = 0, False
    if not enabled:
      self.pending = None
      self.unanswered = None
      self.unanswered_count = 0
      self.retry_refused = False
      self.target = None
      self.steps = 0
      self.blocked = None
      self.active = False
      self.authority_id = None
      self._reset_handover()
      self.response_ns = 0
      self.backoff_until = 0
      self.engaged_ns = 0
      self.failure_logged = False
      self.noticed.clear()
      self.history.clear()
      self.manual_armed = bool(self.template is not None and
                               0 < self.template_ns <= now_ns <= self.template_ns + FRESH_NS)
      self.manual_active = None
      self.manual_queue.clear()
      self.manual_receipts.clear()
      self.manual_receipt_acks.clear()
      self.manual_ack_key = self.wheel_key
      self.stalk_adopt, self.stalk_wait_until, self.stalk_wait_speed = None, 0, None
      self.status = "inactive"
      self.last_update = now_ns
      return None
    if type(now_ns) is not int or now_ns <= 0 or (self.last_update and now_ns <= self.last_update):
      return self._fail("controller_clock_reversal")
    gap = bool(self.last_update and now_ns - self.last_update > FRESH_NS)
    self.last_update = now_ns
    self.active = True
    if not self.engaged_ns:
      self.engaged_ns = now_ns
    if self.blocked:
      self.status = self.blocked
      return None
    if self._resolve_pending(now_ns) and self.pending is not None:
      return None
    if self.blocked:
      return None
    if gap:
      self._cmd_drop()
      # A late controller frame only pauses this frame; a request is never
      # sent on timing that has not been observed continuously.
      self._reset_handover()
      self.status = "controller_clock_gap"
      return None
    # Past this bound no matching receipt can pass accept_manual_receipts: the comma did not act on that scroll
    # (it refused it, or never saw it). Drop it and carry on; the Tesla's change is then corrected like any other
    # change of its own. Never infer completion or repeat the input.
    if self.manual_queue and now_ns > self.manual_queue[0][0] + MANUAL_COMPLETION_NS:
      dropped = [entry for entry in self.manual_queue if now_ns > entry[0] + MANUAL_COMPLETION_NS]
      self.manual_queue = [entry for entry in self.manual_queue if entry not in dropped]
      self.manual_ack_key = max(self.manual_ack_key, (dropped[-1][0], dropped[-1][1]))
      self._notice("manual_action_unconfirmed", dropped=len(dropped))
      self._record("manual_action_unconfirmed", now_ns, dropped=len(dropped))
      self.target = None
    if not safe:
      self._reset_handover()
      self.target = None
      self.status = "inhibited"
      return None
    if not (0 < self.native_ns <= now_ns <= self.native_ns + FRESH_NS and self.di_valid and
            self.native is not None and self.native > 0 and
            self.cruise_state in (2, 4) and self.autopark not in (3, 4, 9)):
      self._reset_handover()
      self.status = "waiting_for_native_speed"
      return None
    if not math.isfinite(target_kph) or not 0 < target_kph < 255:
      self._reset_handover()
      self.status = "invalid_target"
      return None
    # Match the displayed selected speed in Tesla's units, not actual vehicle
    # speed or a transient model/curve/lead slowdown.
    target = math.floor((target_kph if self.units else target_kph / 1.609344) + .5)
    if target <= 0:
      self.status = "invalid_target"
      return None
    target_key = (target, self.units)
    if self.target != target_key:
      self.target = target_key
    # The driver is holding the right stalk down, has just let go of a hold (the Tesla's own change can still arrive, and
    # a step of ours sent now could be taken for it), or the comma's set speed is still catching up with the Tesla's after
    # a hold: nothing is sent.
    if self.stalk_wait_until and (now_ns >= self.stalk_wait_until or target == self.stalk_wait_speed):
      self.stalk_wait_until, self.stalk_wait_speed = 0, None
    if (self._stalk_down(now_ns) or self.stalk_wait_until or
        self.stalk_up_ns and 0 <= now_ns - self.stalk_up_ns <= STALK_AFTER_NS):
      self._cmd_drop()
      self.status = "waiting_for_stalk"
      return None
    # Card and controls publish independently. A genuine pedal release may
    # precede longActive by a frame; never transmit while neither current
    # authority is present.
    if self.gas_was_pressed and not gas_pressed:
      self.handover_until = now_ns + HANDOVER_NS
    self.gas_was_pressed = bool(gas_pressed)
    authorized = bool(longitudinal_active or gas_pressed)
    if authorized:
      self.handover_until = 0
    elif not (self.handover_until and now_ns < self.handover_until):
      self._reset_handover()
      self.status = "inhibited"
      return None
    if authorized:
      handled, message = self._held_run(math.floor(self.native + .5), target, now_ns, self._display(speed_kph))
      if handled:
        return message
    if self.manual_active is not None or self.manual_queue:
      self.status = "waiting_for_manual_processing"
      return None
    if not authorized:
      if self.status != "waiting_for_handover":
        self._record("handover_wait", now_ns, until_ns=self.handover_until)
      self.status = "waiting_for_handover"
      return None
    native = math.floor(self.native + .5)
    if self.cmd_run is not None:
      # The last step may still be on its way: a set speed equal to the target in passing is not the end of the run.
      if self._cmd_resolve(native, now_ns):
        if self.cmd_run.target != target:
          return self._cmd_continue(native, target, now_ns, speed_kph)
        return None
      if self.cmd_run is not None:
        return self._cmd_continue(native, target, now_ns, speed_kph)
    if now_ns < self.cmd_hold_until:
      self.status = "waiting_for_response"
      return None
    if native == target:
      self.unanswered = None
      self.unanswered_count = 0
      self.status = "matched"
      return None
    # The driver's own scroll takes 0.18-0.4 s to reach the Tesla's selected
    # speed (measured). A request in that window can cancel a fast flick, so
    # let the Tesla act on it first.
    landed = bool(self.scroll_ns < self.verdict_ns < self.native_changed_ns) and not self.scroll_open
    if self.driver_ns and now_ns < self.driver_ns + (MANUAL_LANDED_NS if landed else MANUAL_SETTLE_NS):
      self.status = "waiting_for_driver_scroll"
      return None
    retry = False
    if self.unanswered is not None:
      u = self.unanswered
      # The Tesla moved, or the comma now wants the other way (the Tesla was at its own limit in the old direction):
      # the unanswered request says nothing about this one.
      if (self.native_ns > u.sent_ns and self.native != u.before) or u.direction != (1 if target > native else -1):
        self.unanswered = None
        self.unanswered_count = 0
        self.retry_refused = False
      elif self.retry_refused or self.unanswered_count > MAX_RETRIES:
        # e.g. the Tesla is at its own speed limit; don't keep scrolling.
        self.status = "waiting_for_native_change"
        return None
      else:
        retry = True
    if now_ns < self.backoff_until:
      self.status = "backoff"
      return None
    # The panda only learns that comma engaged from pandad's next heartbeat.
    if now_ns < self.engaged_ns + (CMD_ENGAGE_NS if self._cmd_available(now_ns) else ENGAGE_DELAY_NS):
      self.status = "waiting_for_panda_engage"
      return None
    # Mirror the panda's rate limit so it never has to refuse a request.
    if self.refill_ns == 0:
      self.refill_ns = now_ns
    while self.tokens < TOKENS_MAX and now_ns - self.refill_ns >= TOKEN_REFILL_NS:
      self.tokens += 1
      self.refill_ns += TOKEN_REFILL_NS
    if self.tokens >= TOKENS_MAX:
      self.refill_ns = now_ns
    if self.tokens <= 0:
      self.status = "rate_limited"
      return None
    if self.cmd_wait and now_ns < self.cmd_paused_until:
      self.status = "backoff"
      return None
    if self._cmd_available(now_ns) and not retry:
      return self._cmd_step(native, target, now_ns, self._display(speed_kph))
    # Any physical neutral frame newer than the last one used, still current.
    if not (self.template is not None and 0 < self.template_ns <= now_ns <= self.template_ns + TEMPLATE_SEND_NS and
            self.template_ns > self.last_template_sent):
      self.status = "waiting_for_neutral_wheel"
      return None
    ticks, expected = plan_step(native, target, allow_fast=now_ns >= self.fast_paused_until and self.units == 0)
    gap_ns = now_ns - self.last_scroll_ns if self.last_scroll_ns else 10 * NS
    if abs(ticks) == FAST_TICKS and gap_ns < self.fast_gap_ns:
      # Too soon for the Tesla to start a new gesture. Clicks give 1 mph per
      # 0.1 s and each one restarts the gap, so while fast steps are quicker
      # overall (gap under 0.5 s) wait for them on any change of 5 or more.
      # For a short change, wait only if that beats clicking there.
      wait_ns = self.fast_gap_ns - gap_ns
      if ((self.fast_gap_ns < FAST_TICKS * STREAM_STEP_NS and abs(target - native) >= FAST_TICKS) or
          wait_ns + FAST_RESPONSE_NS <= abs(expected - native) * STREAM_STEP_NS):
        self.status = "waiting_for_fast_gap"
        return None
      ticks, expected = plan_step(native, target, allow_fast=False)
    message = scroll_request(self.template, ticks)
    if message is None:
      return self._fail("invalid_template")
    direction = 1 if ticks > 0 else -1
    self.pending = Pending(self.native, direction, self.units, now_ns, message[1], ticks=ticks, retry=retry,
                           expected=expected, gap_ns=gap_ns)
    # A retry keeps the unanswered request on record until the speed changes,
    # so a refused retry falls back to waiting rather than retrying forever.
    self.last_sent = now_ns
    self.last_template_sent = self.template_ns
    self.status = "request_pending"
    self._record("request", now_ns, direction=direction, ticks=ticks, retry=retry, gap_ns=gap_ns)
    return message


def display_speed_kph(out):
  """The speed the dash shows, or the car's own when that is unknown."""
  return float(out.vEgoCluster if out.vEgoCluster > 0 else out.vEgo) * 3.6


def sync_controller(controller, CC, CS, now_ns):
  """Read-only mirror. now_ns is BOOTTIME, matching the CAN producer clock."""
  from opendbc.car.structs import CarState
  synchronizer = controller.speed_sync
  out = CS.out
  authority = getattr(controller, "speed_sync_authority", None)
  authority_valid = bool(
    isinstance(authority, SyncAuthority) and authority.software_owned is True and
    type(authority.observed_boot_ns) is int and
    0 < authority.observed_boot_ns <= now_ns <= authority.observed_boot_ns + 100_000_000 and
    type(authority.is_metric) is bool and synchronizer.units == int(authority.is_metric) and
    type(authority.target_kph) in (int, float) and math.isfinite(authority.target_kph) and authority.target_kph == float(out.vCruise) and
    type(authority.configuration_id) is str and len(authority.configuration_id) == 64 and all(c in "0123456789abcdef" for c in authority.configuration_id))
  if authority_valid and CC.enabled:
    if synchronizer.authority_id not in (None, authority.configuration_id):
      synchronizer._fail("configuration_changed")
    synchronizer.authority_id = authority.configuration_id
    synchronizer.accept_manual_receipts(authority, now_ns)
  safe = (authority_valid and out.canValid and not out.canTimeout and out.cruiseState.enabled and
          out.gearShifter == CarState.GearShifter.drive and
          not (out.standstill or out.brakePressed or out.accFaulted or out.stockAeb or out.stockFcw or
               out.espDisabled or out.espActive or out.vehicleSensorsInvalid or out.carNotReady or out.doorOpen or out.seatbeltUnlatched or
               out.steerFaultPermanent or out.steerFaultTemporary or out.stockLkas or
               out.invalidLkasSetting or CS.autopark))
  message = synchronizer.update(now_ns, target_kph=float(out.vCruise),
                                enabled=bool(CC.enabled and not CC.cruiseControl.cancel), safe=bool(safe),
                                longitudinal_active=bool(CC.longActive), gas_pressed=bool(out.gasPressed),
                                speed_kph=display_speed_kph(out))
  if not authority_valid and CC.enabled and not synchronizer.blocked:
    synchronizer.status = "owner_or_config_ineligible"
  if synchronizer.notices or (synchronizer.blocked and not synchronizer.failure_logged):
    from opendbc.car.carlog import carlog
    for notice in synchronizer.notices:
      carlog.warning("speed sync paused: %s", dict(notice, boot_ns=now_ns, history=list(synchronizer.history)[-8:]))
    synchronizer.notices.clear()
    if synchronizer.blocked and not synchronizer.failure_logged:
      synchronizer.failure_logged = True
      carlog.warning("speed sync stopped: %s", {"reason": synchronizer.blocked, "boot_ns": now_ns,
                     "native": synchronizer.native, "target": synchronizer.target, "history": list(synchronizer.history)})
  return [] if message is None else [message]
