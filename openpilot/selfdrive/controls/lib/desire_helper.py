import math

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.starpilot.lateral.adjacent_lane_evidence import MIN_MARKING_PROB
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy, MINIMUM_SPEED_MPS

LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection

LANE_CHANGE_SPEED_MIN = 20 * CV.MPH_TO_MS
LANE_CHANGE_TIME_MAX = 10.
LANE_CHANGE_START_TIME = 0.5
NAV_COOLDOWN_NS = 6_000_000_000
STATUS_HOLD_TIME = 0.5
MAX_MARKING_GAP = 0.5
LANE_CHANGE_TAKEN_PROB = 0.5

class DesireHelper:
  def __init__(self, policy: LaneChangePolicy | None = None):
    self.policy = policy if policy is not None else LaneChangePolicy()
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    self.prev_one_blinker = False
    self.prev_steering_pressed = False
    self.steering_pressed = False
    self.lane_change_performed = False
    self.desire = log.Desire.none
    self.pre_lane_change_timer = 0.0
    self.tracking_time = self.marking_gap = 0.
    self.width_dip_used = False
    self.auto_signal_blocked = False
    self.turn_signal_held = False
    self.last_signal_direction = LaneChangeDirection.none
    self.auto_status = "manualRequired"
    self.nav_direction = 0
    self.nav_sample_ns = 0
    self.nav_resume_ns = 0
    self.evidence_gap = math.inf
    self.lane_change_peak = 0.0
    self.retried = False
    self.uncrossed_frame = None

  @staticmethod
  def get_lane_change_direction(CS):
    return LaneChangeDirection.left if CS.leftBlinker else LaneChangeDirection.right

  def lane_change_speed(self):
    return max(MINIMUM_SPEED_MPS, self.policy.minimum_speed_mps,
               20 * CV.MPH_TO_MS if self.policy.turn_signal_guidance else 0.0)

  def waiting_for_lane(self, carstate):
    return (self.policy.enabled and carstate.vEgo >= self.lane_change_speed() and
            carstate.leftBlinker != carstate.rightBlinker and
            (self.lane_change_state == LaneChangeState.preLaneChange or
             (self.lane_change_state == LaneChangeState.off and not self.prev_one_blinker)))

  def status(self, carstate, direction, automatic, engaged, evidence):
    if carstate.leftBlindspot if direction == LaneChangeDirection.left else carstate.rightBlindspot:
      return "blindspotBlocked"
    if not (automatic and engaged):
      return "manualRequired"
    self.evidence_gap = 0. if evidence else self.evidence_gap + DT_MDL
    return "waitingForDelay" if not self.auto_signal_blocked and self.evidence_gap <= STATUS_HOLD_TIME else "laneUnavailable"

  def nav_allowed(self, cs, direction, now_ns, *, confirmed=True):
    if (direction not in (-1, 1) or not self.policy.enabled or not cs.vEgo > max(LANE_CHANGE_SPEED_MIN, self.lane_change_speed()) or
        cs.steeringPressed or cs.brakePressed or now_ns <= 0 or now_ns < self.nav_resume_ns):
      return False
    if self.nav_direction and (direction != self.nav_direction or not 0 <= now_ns - self.nav_sample_ns <= 150_000_000):
      return False
    # The driver's own matching signal confirms a route lane change; the route only suggests it.
    left, right = cs.leftBlinker and not cs.rightBlinker, cs.rightBlinker and not cs.leftBlinker
    if direction < 0:
      return not (cs.leftBlindspot or cs.rightBlinker) and (left or not confirmed)
    return not (cs.rightBlindspot or cs.leftBlinker) and (right or not confirmed)

  def update(self, carstate, lateral_active, lane_change_prob, *, model=None, auto_evidence=False, engaged=False, navigation_turn=False,
             route_turn=False, nav_request=0, now_ns=0, turn_signal=False, width_dip=False, tracking_lane=False, marking_dip=False):
    v_ego = carstate.vEgo
    starting = self.lane_change_state == LaneChangeState.laneChangeStarting
    one_blinker = carstate.leftBlinker != carstate.rightBlinker
    if not carstate.leftBlinker and not carstate.rightBlinker:
      self.lane_change_performed = False
      self.retried = False
      self.auto_signal_blocked = False
      self.turn_signal_held = False
    elif turn_signal:
      self.turn_signal_held = True
    signal_direction = self.get_lane_change_direction(carstate) if one_blinker else LaneChangeDirection.none
    if self.policy.auto_lane_change and (carstate.leftBlinker or carstate.rightBlinker) and (
      not one_blinker or not lateral_active or not engaged or
      (self.last_signal_direction not in (LaneChangeDirection.none, signal_direction))):
      self.auto_signal_blocked = True
    self.last_signal_direction = signal_direction
    self.auto_status = "manualRequired"
    below_lane_change_speed = v_ego < self.lane_change_speed()

    # Only synthesize the helper's signal. Never mutate carState or take over a driver-initiated change.
    nav = (engaged and self.nav_allowed(carstate, nav_request, now_ns, confirmed=not starting) and
           (self.nav_direction or self.lane_change_state in (LaneChangeState.off, LaneChangeState.preLaneChange)) and
           (auto_evidence or starting))
    cancel_nav = self.nav_direction and not nav
    if nav:
      self.nav_direction, self.nav_sample_ns = nav_request, now_ns
      one_blinker = True
      signal_direction = LaneChangeDirection.left if nav_request < 0 else LaneChangeDirection.right
      route_turn = True
      self.auto_status = "waitingForDelay"
    automatic = (self.policy.auto_lane_change and not self.turn_signal_held) or nav

    self.steering_pressed = lateral_active and carstate.steeringPressed and (self.steering_pressed or not self.prev_steering_pressed)
    self.prev_steering_pressed = carstate.steeringPressed

    if self.lane_change_state != LaneChangeState.preLaneChange or nav_request or not one_blinker:
      self.tracking_time = self.marking_gap = 0.

    if cancel_nav or not self.policy.enabled or not lateral_active or below_lane_change_speed or self.lane_change_timer > LANE_CHANGE_TIME_MAX:
      self.lane_change_state = LaneChangeState.off
      self.lane_change_direction = LaneChangeDirection.none
      self.lane_change_timer = 0.0
      self.pre_lane_change_timer = 0.0
    else:
      if navigation_turn and not route_turn and self.lane_change_state == LaneChangeState.preLaneChange:
        self.lane_change_state = LaneChangeState.off
        self.lane_change_direction = LaneChangeDirection.none
        self.pre_lane_change_timer = 0.0
      if (self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and
          not below_lane_change_speed and (route_turn or not navigation_turn) and not (self.policy.one_per_signal and self.lane_change_performed)):
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_timer = 0.0
        self.pre_lane_change_timer = 0.0
        # Initialize lane change direction to prevent UI alert flicker
        self.lane_change_direction = signal_direction
        self.evidence_gap = math.inf
        self.auto_status = self.status(carstate, signal_direction, automatic, engaged, auto_evidence)

      elif self.lane_change_state == LaneChangeState.preLaneChange:
        # Update lane change direction
        self.lane_change_direction = signal_direction if nav else self.get_lane_change_direction(carstate)

        torque_applied = self.steering_pressed and \
                         ((carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.left) or
                          (carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.right))

        blindspot_detected = ((carstate.leftBlindspot and self.lane_change_direction == LaneChangeDirection.left) or
                              (carstate.rightBlindspot and self.lane_change_direction == LaneChangeDirection.right))
        auto_allowed = automatic and engaged and not blindspot_detected and not self.auto_signal_blocked
        # One valid-width dip can pause a countdown. A qualifying frame is still required to start.
        pause_for_width = auto_allowed and width_dip and self.pre_lane_change_timer > 0 and not self.width_dip_used
        if auto_allowed and auto_evidence:
          if self.pre_lane_change_timer == 0:
            self.width_dip_used = False
          self.pre_lane_change_timer += DT_MDL
        elif pause_for_width:
          self.width_dip_used = True
        else:
          self.pre_lane_change_timer = 0.0
        delay = max(1., self.policy.auto_delay_s) if nav else self.policy.auto_delay_s
        # Keep signal-only progress separate from navigation and the width-dip allowance.
        # Count elapsed time while the lane still meets the width requirement.
        # A fading stripe cannot start a maneuver, even after the delay expires.
        if auto_allowed and one_blinker and not nav_request and (tracking_lane or auto_evidence):
          self.tracking_time += DT_MDL
          self.marking_gap = 0.
        elif (auto_allowed and one_blinker and not nav_request and marking_dip and
              self.tracking_time > 0. and self.marking_gap + DT_MDL <= MAX_MARKING_GAP):
          self.tracking_time += DT_MDL
          self.marking_gap += DT_MDL
        else:
          self.tracking_time = self.marking_gap = 0.
        tracked = self.tracking_time >= delay and not nav_request
        auto_ready = auto_allowed and auto_evidence and (self.pre_lane_change_timer >= delay or tracked)
        self.auto_status = self.status(carstate, self.lane_change_direction, automatic, engaged, auto_evidence or pause_for_width)

        if not one_blinker or below_lane_change_speed:
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
        elif (torque_applied or auto_ready) and not blindspot_detected and not (self.policy.one_per_signal and self.lane_change_performed):
          self.lane_change_state = LaneChangeState.laneChangeStarting
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
          self.lane_change_peak = 0.0
          self.uncrossed_frame = None
          if auto_ready and not torque_applied and not nav and self.policy.one_per_signal and model is not None:
            self.uncrossed_frame = model.frameId
          if self.policy.one_per_signal:
            self.lane_change_performed = True

      elif self.lane_change_state == LaneChangeState.laneChangeStarting:
        self.lane_change_timer += DT_MDL
        self.lane_change_peak = max(self.lane_change_peak, lane_change_prob)

        # A high desire peak only means the model tried. Require uninterrupted evidence
        # that the divider stayed on the original side before offering a manual retry.
        if self.uncrossed_frame is not None:
          left = self.lane_change_direction == LaneChangeDirection.left
          idx = 1 if left else 2
          if (model is not None and model.frameId == self.uncrossed_frame + 1 and
              signal_direction == self.lane_change_direction and not carstate.steeringPressed and
              len(model.laneLineProbs) > idx and MIN_MARKING_PROB <= model.laneLineProbs[idx] <= 1. and
              len(model.laneLines) > idx and len(model.laneLines[idx].y) and
              .5 < model.laneLines[idx].y[0] * (-1 if left else 1) < 2.5):
            self.uncrossed_frame = model.frameId
          else:
            self.uncrossed_frame = None

        if lane_change_prob < 0.02 and self.lane_change_timer >= LANE_CHANGE_START_TIME:
          self.lane_change_timer = 0.0
          if self.lane_change_peak < LANE_CHANGE_TAKEN_PROB or self.uncrossed_frame is not None:
            self.auto_signal_blocked = True
            if not self.retried:
              self.retried = True
              self.lane_change_performed = False
          if one_blinker and not route_turn and not (self.policy.one_per_signal and self.lane_change_performed):
            self.lane_change_state = LaneChangeState.preLaneChange
            self.lane_change_direction = self.get_lane_change_direction(carstate)
            self.evidence_gap = math.inf
          else:
            self.lane_change_state = LaneChangeState.off
            self.lane_change_direction = LaneChangeDirection.none

    if starting and self.lane_change_state != LaneChangeState.laneChangeStarting:
      self.nav_resume_ns = now_ns + NAV_COOLDOWN_NS
    if self.lane_change_state == LaneChangeState.off:
      self.nav_direction = 0
    self.prev_one_blinker = (carstate.leftBlinker != carstate.rightBlinker) and lateral_active

    self.desire = log.Desire.none
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      if self.lane_change_direction == LaneChangeDirection.left:
        self.desire = log.Desire.laneChangeLeft
      elif self.lane_change_direction == LaneChangeDirection.right:
        self.desire = log.Desire.laneChangeRight
