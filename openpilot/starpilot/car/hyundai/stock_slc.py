from opendbc.car import Bus, CanData
from opendbc.car.crc import CRC8J1850, mk_crc8_fun
from opendbc.car.hyundai.canfd_owner import STOCK_SLC_MARKER
from opendbc.car.hyundai.canfd_stock_aol import stock_slc_owner
from opendbc.car.hyundai.hyundaicanfd import create_buttons
from opendbc.car.hyundai.values import Buttons, CAR, HyundaiFlags
from openpilot.common.constants import CV
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX
from openpilot.starpilot.car.hyundai.redneck_cruise import current, get_minimum_set_speed, ready
from openpilot.starpilot.car.hyundai.stock_slc_settings import KEY
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.speed_limits import physical_actions
from openpilot.starpilot.speed_limits.selection import Source


ACTION_AGE_NS = 250_000_000
STEP_NS = 200_000_000
BUTTON_SEND_AGE_NS = 10_000_000
ACK_NS = 450_000_000
MAP_GAP_NS = 1_500_000_000
ADJUSTMENT_NS = 8_000_000_000


button_crc = mk_crc8_fun(CRC8J1850, init_crc=0x97, xor_out=0x97)


class Adjustment:
  step_ns = STEP_NS
  adjustment_ns = ADJUSTMENT_NS

  def __init__(self, *, retry_missed_step=False):
    self.retry_missed_step = retry_missed_step
    self.retried = False
    self.identity = None
    self.last_action = 0
    self.deadline = 0
    self.map_resume_until = 0
    self.expected = 0
    self.previous = 0
    self.sent_at = 0
    self.defer_set_until = 0
    self.next_button_frame = 0
    self.button_phase = 0
    self.awaiting = False

  def step(self, now, identity, action, speed, target, *, send_window=True, shared_batch=False):
    fresh_action = self.last_action < action <= now <= action + ACTION_AGE_NS
    if fresh_action or identity is None:
      self.defer_set_until = 0
    if fresh_action:
      self.last_action = action
    if identity is None:
      self.identity = None
      return None
    if fresh_action:
      if self.awaiting and now <= self.sent_at + ACK_NS and speed != self.expected:
        self.identity = None
        return None
      self.identity = identity
      self.deadline = action + self.adjustment_ns
      # At 21–22 frames per step, 50 km/h takes over ten seconds even without retries.
      if self.retry_missed_step:
        self.deadline = action + max(self.adjustment_ns, min(15_000_000_000, abs(target - speed) * 300_000_000))
      self.expected = speed
      self.previous = speed
      self.awaiting = False
      self.retried = False
    elif self.identity != identity:
      self.identity = None
      return None
    if now > self.deadline or speed not in (self.expected, self.previous):
      self.identity = None
      return None
    expired = self.awaiting and now > self.sent_at + ACK_NS
    # Leave room for both one-step responses if the original arrives late.
    retry = (expired and now <= self.sent_at + ACK_NS + ACTION_AGE_NS and
             self.retry_missed_step and not self.retried and
             speed == self.previous and abs(target - speed) >= 2)
    if expired and not retry:
      self.identity = None
      return None
    if speed == target:
      self.identity = None
      return None
    if speed != self.expected and not retry:
      return None
    if not retry:
      self.awaiting = False
      self.previous = speed
    if not send_window or now - self.sent_at < self.step_ns:
      return None
    # A wheel counter batched with SCC can be about to roll over before SET reaches Panda.
    # Prefer a separate wheel sample, but bound the wait when both 50 Hz streams stay aligned.
    if self.retry_missed_step and target < speed and shared_batch:
      if not self.defer_set_until:
        self.defer_set_until = now + 60_000_000
      if now < self.defer_set_until:
        return None
    self.defer_set_until = 0
    self.retried = retry
    self.expected = speed + (1 if target > speed else -1)
    self.sent_at = now
    self.awaiting = True
    return Buttons.RES_ACCEL if target > speed else Buttons.SET_DECEL

  def update(self, card, cs, cc, now):
    state = card.CI.CS
    parser = card.CI.can_parsers[Bus.pt]
    scc_parser = card.CI.can_parsers[Bus.cam] if card.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC.value else parser
    scc, buttons = scc_parser.vl['SCC_CONTROL'], parser.vl['CRUISE_BUTTONS']
    scc_ns = scc_parser.ts_nanos['SCC_CONTROL']['ACCMode']
    button_ns = parser.ts_nanos['CRUISE_BUTTONS']['COUNTER']
    units_ns = parser.ts_nanos['CRUISE_BUTTONS_ALT']['DISTANCE_UNIT']
    evidence = getattr(state, 'dashboard_limit', None)
    limit = physical_actions.state_current(card.sm, evidence.observation if evidence is not None else None, card.slc_producer_session, now)
    wheel_action = int(limit.wheelAdoptMonoTime) if limit is not None else 0
    action = wheel_action
    # A new acceptance while SLC owns the cruise adjustment, never a restored limit.
    if limit is not None and not wheel_action and limit.hasCeiling and limit.acceptedMonoTime == limit.frameMonoTime:
      action = int(limit.acceptedMonoTime)
    identity = None
    speed, target = int(scc['VSetDis']), 0
    eligible = (card.slc_control_enabled and current(card.sm, 'controlsState', now) and
                not card.sm['controlsState'].forceDecel and ready(cs, cc) and not cs.cruiseState.standstill and
                not cs.cruiseState.nonAdaptive and not cs.buttonEvents and not cc.cruiseControl.cancel and
                not cc.cruiseControl.resume and not cc.cruiseControl.override and
                0 < scc_ns <= now <= scc_ns + 60_000_000 and scc['ACCMode'] == 1 and
                0 < button_ns <= now <= button_ns + 40_000_000 and 0 < units_ns <= now <= units_ns + 1_000_000_000 and
                not any(buttons[name] for name in ('CRUISE_BUTTONS', 'ADAPTIVE_CRUISE_MAIN_BTN', 'NORMAL_CRUISE_MAIN_BTN',
                                                   'LDA_BTN', 'LEFT_PADDLE', 'RIGHT_PADDLE')))
    if not eligible:
      self.map_resume_until = 0
      return self.step(now, None, action, speed, target)
    unit = CV.KPH_TO_MS if state.is_metric else CV.MPH_TO_MS
    # A brief map gap can interrupt a confirmed run. Observe SCC acknowledgments
    # while paused, but never send from the retained limit or renew its deadline.
    if self.retry_missed_step and self.identity is not None and limit is None:
      gap = physical_actions._state(card.sm, now)
      if (gap is not None and str(gap.source) == 'none' and str(gap.observationKind) == 'unknown' and
          gap.hasAccepted and gap.hasCeiling and gap.hasAcceptedAdjustedLimit and not gap.hasPending and
          not gap.driverOverrideActive and not gap.acceptedIsPreview and not gap.upcomingBoundaryId and
          not gap.wheelAdoptMonoTime and gap.acceptedSource == Source.MAP and
          gap.acceptedMonoTime == self.last_action and 0 < gap.acceptedAdjustedLimit <= V_CRUISE_MAX * CV.KPH_TO_MS and
          (not self.awaiting or now <= self.sent_at + ACK_NS)):
        if not self.map_resume_until:
          self.map_resume_until = now + MAP_GAP_NS
        if now <= self.map_resume_until:
          target = round(gap.acceptedAdjustedLimit / unit)
          identity = (str(gap.sessionId), int(gap.acceptedMonoTime), str(Source.MAP), 0, '',
                      card.slc_source_floor_ns, state.is_metric, target, gap.acceptedSpeedLimit, gap.acceptedAdjustedLimit)
          return self.step(now, identity, 0, speed, target, send_window=False)
    if self.map_resume_until:
      if (now > self.map_resume_until or limit is None or not limit.hasCeiling or limit.driverOverrideActive or
          limit.hasPending or not limit.hasAccepted):
        self.identity = None
      self.map_resume_until = 0
    # The dash can confirm a map limit before SCC acknowledges the last press.
    # Only transfer an existing automatic transaction, and pin the new dash episode.
    handoff = (self.retry_missed_step and self.identity is not None and limit is not None and
               limit.acceptedSource == Source.MAP and limit.source == Source.DASHBOARD and
               not wheel_action and limit.acceptedMonoTime == self.last_action and
               limit.hasAccepted and limit.hasCeiling and not limit.hasPending and not limit.driverOverrideActive)
    if (limit is not None and limit.hasAcceptedAdjustedLimit and limit.hasPresentationAdjustedLimit and not limit.acceptedIsPreview and
        not limit.upcomingBoundaryId and (limit.acceptedSource == limit.source or handoff) and str(limit.source) != Source.ONLINE and
        (str(limit.source) != Source.VISION or 0 < limit.sourceObservedMonoTime <= now <= limit.sourceValidUntilMonoTime) and
        abs(limit.acceptedAdjustedLimit - limit.presentationAdjustedLimit) <= 0.02 and
        abs(limit.acceptedSpeedLimit - limit.speedLimit) <= 0.02 and
        (not action or card.slc_source_floor_ns < action) and
        (not wheel_action or abs(limit.wheelAdoptTargetMps - limit.acceptedAdjustedLimit) <= 0.02)):
      target = round(limit.acceptedAdjustedLimit / unit)
      if (get_minimum_set_speed(state.is_metric) <= min(speed, target) and
          max(speed, target) * unit <= V_CRUISE_MAX * CV.KPH_TO_MS):
        identity = (str(limit.sessionId), int(limit.acceptedMonoTime), str(limit.source), int(limit.sourceEpisode),
                    str(limit.sourceProducerSessionId), card.slc_source_floor_ns, state.is_metric, target)
        if handoff:
          prior = (str(limit.sessionId), int(limit.acceptedMonoTime), str(Source.MAP), 0, '',
                   card.slc_source_floor_ns, state.is_metric, target, limit.acceptedSpeedLimit, limit.acceptedAdjustedLimit)
          identity += (limit.acceptedSpeedLimit, limit.acceptedAdjustedLimit)
          if self.identity == prior:
            self.identity = identity
        elif self.retry_missed_step and limit.source == Source.MAP:
          identity += (limit.acceptedSpeedLimit, limit.acceptedAdjustedLimit)
    send_window = now - button_ns <= BUTTON_SEND_AGE_NS
    if self.retry_missed_step:
      send_window = send_window and card.CI.CC.frame >= self.next_button_frame
      # Two 50 Hz streams can put the retry back in the same slot as the missed press.
      # Prefer the end of the current SCC cycle, leaving time for SET deferral.
      if (self.awaiting and limit is not None and limit.acceptedSource == Source.DASHBOARD and
          ACK_NS < now - self.sent_at < ACK_NS + 150_000_000):
        send_window = send_window and 17_000_000 <= now - scc_ns < 20_000_000
    button = self.step(now, identity, action, speed, target, send_window=send_window, shared_batch=button_ns == scc_ns)
    if button is None:
      return None
    controller = card.CI.CC
    if self.retry_missed_step:
      self.next_button_frame = controller.frame + (21, 22, 21)[self.button_phase]
      self.button_phase = (self.button_phase + 1) % 3
    address, data, bus = create_buttons(controller.packer, card.CP, controller.CAN, (int(buttons['COUNTER']) + 1) % 15, button)
    return CanData(address, bytes((button_crc(data[1:]),)) + data[1:], bus)


def configure(card):
  owner = stock_slc_owner(card.CP)
  if (owner is None or card.CI.CC is None or card.vehicle_startup.owner is not None or
      read_saved(card.params, KEY, 8) != (b'1', True) or
      read_saved(card.params, 'SafeMode', 8) not in ((None, True), (b'0', True))):
    return None
  card.CP.safetyConfigs[owner].safetyParam |= STOCK_SLC_MARKER
  if card.CP.carFingerprint == CAR.HYUNDAI_I30_2026:
    from openpilot.starpilot.car.hyundai.i30_stock_slc import I30Adjustment
    return I30Adjustment()
  return Adjustment(retry_missed_step=(card.CP.carFingerprint == CAR.HYUNDAI_IONIQ_5 and
                                      card.CP.alternativeExperience == 0 and
                                      card.CP.safetyConfigs[owner].safetyParam == 0x1811))
