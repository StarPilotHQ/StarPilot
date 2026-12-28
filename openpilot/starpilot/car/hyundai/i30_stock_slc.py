"""Factory cruise set speed adjustments for the 2026 i30: classic CAN, SCC11/SCC12 from the camera, buttons on CLU11."""

from opendbc.car import Bus
from opendbc.car.hyundai.hyundaican import create_clu11
from openpilot.common.constants import CV
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX
from openpilot.starpilot.car.hyundai.redneck_cruise import current, get_minimum_set_speed, ready
from openpilot.starpilot.car.hyundai.stock_slc import ACK_NS, ACTION_AGE_NS, Adjustment
from openpilot.starpilot.speed_limits import physical_actions
from openpilot.starpilot.speed_limits.selection import Source

# Logged driver presses: 2 to 10 cluster frames of 20 ms change the set speed by exactly 1 km/h on release.
PRESS_FRAMES = 3
FRESH_FRAME_NS = 8_000_000  # answer only a cluster frame from this cycle, the next one is at least 10 ms away
LOST_PRESS_NS = 300_000_000  # the set speed normally follows within 150 ms
LOST_PRESS_RETRIES = 2
MAX_STARTS = 3  # starts in a row without any set speed change
RESTART_NS = 500_000_000
DRIVER_HOLD_NS = 600_000_000  # a held button changes the set speed in tens


def timestamp(parser, message, signal):
  return int(parser.ts_nanos.get(message, {}).get(signal, 0))


class I30Adjustment(Adjustment):
  step_ns = 160_000_000  # fastest logged driver rhythm
  adjustment_ns = 15_000_000_000  # 120 to 50 km/h takes 11 s

  def __init__(self):
    super().__init__()
    # Following a limit until the set speed reaches it
    self.engaged = False
    self.pending_ns = 0
    self.pending_speed = 0
    self.starts = 0
    self.started_ns = 0
    self.last_engaged = None
    self.resumed = None
    self.driver_button_ns = 0
    # Press on the bus
    self.press = None
    self.press_frame_ns = 0
    self.press_counter = -1
    self.lost_speed = None
    self.lost_retries = 0

  def update(self, card, cs, cc, now):
    state = card.CI.CS
    pt, cam = card.CI.can_parsers[Bus.pt], card.CI.can_parsers[Bus.cam]
    scc11, scc12, clu11 = cam.vl['SCC11'], cam.vl['SCC12'], pt.vl['CLU11']
    scc_ns = min(timestamp(cam, 'SCC11', 'VSetDis'), timestamp(cam, 'SCC12', 'ACCMode'))
    button_ns = timestamp(pt, 'CLU11', 'CF_Clu_AliveCnt1')
    evidence = getattr(state, 'dashboard_limit', None)
    limit = physical_actions.state_current(card.sm, evidence.observation if evidence is not None else None, card.slc_producer_session, now)
    wheel_action = int(limit.wheelAdoptMonoTime) if limit is not None else 0
    action = wheel_action
    if limit is not None and not wheel_action and limit.hasCeiling and limit.acceptedMonoTime == limit.frameMonoTime:
      action = int(limit.acceptedMonoTime)
    identity = None
    speed, target = int(scc11['VSetDis']), 0
    if (card.slc_control_enabled and current(card.sm, 'controlsState', now) and
        not card.sm['controlsState'].forceDecel and ready(cs, cc) and not cs.cruiseState.standstill and
        not cs.cruiseState.nonAdaptive and not cs.buttonEvents and not cc.cruiseControl.cancel and
        not cc.cruiseControl.resume and not cc.cruiseControl.override and
        0 < scc_ns <= now <= scc_ns + 60_000_000 and scc12['ACCMode'] == 1 and scc11['MainMode_ACC'] == 1 and
        0 < button_ns <= now <= button_ns + 40_000_000 and
        clu11['CF_Clu_CruiseSwState'] == 0 and clu11['CF_Clu_CruiseSwMain'] == 0 and
        limit is not None and limit.hasAcceptedAdjustedLimit and limit.hasPresentationAdjustedLimit and not limit.acceptedIsPreview and
        not limit.upcomingBoundaryId and limit.acceptedSource == limit.source and str(limit.source) != Source.ONLINE and
        (str(limit.source) != Source.VISION or 0 < limit.sourceObservedMonoTime <= now <= limit.sourceValidUntilMonoTime) and
        abs(limit.acceptedAdjustedLimit - limit.presentationAdjustedLimit) <= 0.02 and
        abs(limit.acceptedSpeedLimit - limit.speedLimit) <= 0.02 and
        (not action or card.slc_source_floor_ns < action) and
        (not wheel_action or abs(limit.wheelAdoptTargetMps - limit.acceptedAdjustedLimit) <= 0.02)):
      unit = CV.KPH_TO_MS if state.is_metric else CV.MPH_TO_MS
      target = round(limit.acceptedAdjustedLimit / unit)
      if (get_minimum_set_speed(state.is_metric) <= min(speed, target) and
          max(speed, target) * unit <= V_CRUISE_MAX * CV.KPH_TO_MS):
        identity = (str(limit.sessionId), int(limit.acceptedMonoTime), str(limit.source), int(limit.sourceEpisode),
                    str(limit.sourceProducerSessionId), card.slc_source_floor_ns, state.is_metric, target)
    action = self.follow(now, cs, clu11, limit, identity, action, speed, target)
    self.release_lost_press(now, identity, speed)
    button = self.step(now, identity, action, speed, target)
    return self.press_frame(card, state, clu11, identity, button, button_ns, now)

  def follow(self, now, cs, clu11, limit, identity, action, speed, target):
    """Keep adjusting until the set speed reaches the accepted limit. Returns the action for step().

    Starts with a new accepted limit, a wheel action, or engaging the factory cruise. Engaging keeps a set speed the
    car restored exactly if the limit is unchanged. Gas only pauses. A driver RES/SET press, cruise off, or repeated
    starts without any change end it."""
    if clu11['CF_Clu_CruiseSwState'] not in (1, 2):
      self.driver_button_ns = 0
    elif not self.driver_button_ns:
      self.driver_button_ns = now
    engaged = bool(cs.cruiseState.enabled)
    fresh = self.last_action < action <= now <= action + ACTION_AGE_NS
    if engaged and (fresh or not self.engaged):
      self.pending_ns, self.pending_speed, self.starts, self.started_ns = now, speed, 0, 0
      self.resumed = None if fresh else self.last_engaged
    if self.engaged and engaged and identity is not None:
      self.last_engaged = (speed, target)
    self.engaged = engaged

    button_ns = self.driver_button_ns
    if not engaged or button_ns > self.pending_ns or button_ns and now - button_ns > DRIVER_HOLD_NS:
      self.pending_ns = 0
    if not self.pending_ns or identity is None:
      return action
    if speed == target:
      self.pending_ns = 0
      return action
    if speed != self.pending_speed:
      self.pending_speed, self.starts = speed, 0
    if action or self.identity is not None or not limit.hasCeiling:
      return action

    resumed, self.resumed = self.resumed, None
    if resumed == (speed, target):
      self.pending_ns = 0
    elif self.awaiting and now <= self.sent_at + ACK_NS and speed == self.previous:
      pass  # the last press may still land
    elif now - self.started_ns >= RESTART_NS:
      if self.starts >= MAX_STARTS:
        self.pending_ns = 0
      else:
        self.awaiting = False  # a press can move the set speed by more than 1, continue from the new value
        self.starts += 1
        self.started_ns = now
        return now
    return action

  def release_lost_press(self, now, identity, speed):
    # A late frame can shorten a press so the camera ignores it. Press again instead of giving up.
    if speed != self.lost_speed:
      self.lost_retries = 0
    self.lost_speed = speed
    if (identity is not None and identity == self.identity and self.awaiting and self.press is None and
        speed == self.previous and now > self.sent_at + LOST_PRESS_NS and self.lost_retries < LOST_PRESS_RETRIES):
      self.lost_retries += 1
      self.awaiting, self.expected = False, speed

  def press_frame(self, card, state, clu11, identity, button, button_ns, now):
    """Replace the next cluster frame while a press is active."""
    counter = int(clu11['CF_Clu_AliveCnt1'])
    if identity is None:
      self.press = None
    elif button is not None:
      self.press = (button, PRESS_FRAMES)
    new_frame = 0 < button_ns != self.press_frame_ns
    if self.press is not None and self.press[1] < PRESS_FRAMES and new_frame and counter != self.press_counter:
      self.press = None  # a cluster frame reached the camera unreplaced, which already released the button
    if self.press is None or not new_frame or not button_ns <= now <= button_ns + FRESH_FRAME_NS:
      return None
    button, frames = self.press
    self.press = (button, frames - 1) if frames > 1 else None
    self.press_frame_ns = button_ns
    self.press_counter = (counter + 1) % 0x10
    return create_clu11(card.CI.CC.packer, self.press_counter, state.clu11, button, card.CP)
