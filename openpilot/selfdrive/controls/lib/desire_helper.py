import math

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy, MINIMUM_SPEED_MPS

LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection

LANE_CHANGE_SPEED_MIN = 20 * CV.MPH_TO_MS
LANE_CHANGE_TIME_MAX = 10.
LANE_CHANGE_START_TIME = 0.5
AUTO_EVIDENCE_UI_HOLD_TICKS = 6  # 0.30 s @ 20 Hz UI status hold against transient lane-width/prob flickers (Issue #28)
SHARP_TURN_NUDGE_MAX_DEG = 45.0   # Manual turn wheel angle above which driver torque is a turn, not a lane-change nudge
SHARP_TURN_ABORT_DEG = 60.0       # Intersection-turn wheel angle that cancels & disarms lane-change desires (Issue #34)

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
    self.width_dip_used = False
    self.auto_signal_blocked = False
    self.last_signal_direction = LaneChangeDirection.none
    self.auto_status = "manualRequired"
    self._evidence_confirmed = False
    self._evidence_drop_ticks = 0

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

  def update(self, carstate, lateral_active, lane_change_prob, *, auto_evidence=False, width_dip=False, engaged=False, navigation_turn=False, route_turn=False):
    v_ego = carstate.vEgo
    one_blinker = carstate.leftBlinker != carstate.rightBlinker
    if not carstate.leftBlinker and not carstate.rightBlinker:
      self.lane_change_performed = False
      self.auto_signal_blocked = False
    signal_direction = self.get_lane_change_direction(carstate) if one_blinker else LaneChangeDirection.none
    if self.policy.auto_lane_change and (carstate.leftBlinker or carstate.rightBlinker) and (
      not one_blinker or not lateral_active or not engaged or
      (self.last_signal_direction not in (LaneChangeDirection.none, signal_direction))):
      self.auto_signal_blocked = True
    self.last_signal_direction = signal_direction
    self.auto_status = "manualRequired"
    below_lane_change_speed = v_ego < self.lane_change_speed()
    raw_steer_deg = getattr(carstate, "steeringAngleDeg", 0.0)
    steer_deg = float(raw_steer_deg) if isinstance(raw_steer_deg, (int, float)) and math.isfinite(float(raw_steer_deg)) else 0.0
    sharp_turn_wheel = abs(steer_deg) >= SHARP_TURN_ABORT_DEG
    if sharp_turn_wheel and (carstate.leftBlinker or carstate.rightBlinker):
      # A >= 60 deg wheel input with a blinker is a sharp intersection turn, never a lane change:
      # disarm auto/repeat lane change until the blinker clears so finishing a left/right turn
      # never latches Desire.laneChangeLeft/Right and pulls into the curb (Issue #34).
      self.auto_signal_blocked = True
      self.lane_change_performed = True

    # only count steering presses that start after engaging
    cs_steering_pressed = bool(getattr(carstate, "steeringPressed", False))
    self.steering_pressed = lateral_active and cs_steering_pressed and (self.steering_pressed or not self.prev_steering_pressed)
    self.prev_steering_pressed = cs_steering_pressed

    if not self.policy.enabled or not lateral_active or below_lane_change_speed or self.lane_change_timer > LANE_CHANGE_TIME_MAX:
      self.lane_change_state = LaneChangeState.off
      self.lane_change_direction = LaneChangeDirection.none
      self.lane_change_timer = 0.0
      self.pre_lane_change_timer = 0.0
      self._evidence_confirmed = False
      self._evidence_drop_ticks = 0
    else:
      if navigation_turn and not route_turn and self.lane_change_state == LaneChangeState.preLaneChange:
        self.lane_change_state = LaneChangeState.off
        self.lane_change_direction = LaneChangeDirection.none
        self.pre_lane_change_timer = 0.0
        self._evidence_confirmed = False
        self._evidence_drop_ticks = 0
      if (self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and
          not below_lane_change_speed and not sharp_turn_wheel and (route_turn or not navigation_turn) and
          not (self.policy.one_per_signal and self.lane_change_performed)):
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_timer = 0.0
        self.pre_lane_change_timer = 0.0
        self._evidence_confirmed = False
        self._evidence_drop_ticks = 0
        # Initialize lane change direction to prevent UI alert flicker
        self.lane_change_direction = self.get_lane_change_direction(carstate)

      elif self.lane_change_state == LaneChangeState.preLaneChange:
        # Update lane change direction
        prev_dir = self.lane_change_direction
        self.lane_change_direction = self.get_lane_change_direction(carstate)
        if self.lane_change_direction != prev_dir:
          self._evidence_confirmed = False
          self._evidence_drop_ticks = 0

        torque_applied = self.steering_pressed and abs(steer_deg) < SHARP_TURN_NUDGE_MAX_DEG and \
                         ((carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.left) or
                          (carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.right))

        blindspot_detected = ((carstate.leftBlindspot and self.lane_change_direction == LaneChangeDirection.left) or
                              (carstate.rightBlindspot and self.lane_change_direction == LaneChangeDirection.right))
        auto_allowed = self.policy.auto_lane_change and engaged and not blindspot_detected and not self.auto_signal_blocked
        # One valid-width dip can pause a countdown. A qualifying frame is still required to start.
        pause_for_width = auto_allowed and width_dip and self.pre_lane_change_timer > 0 and not self.width_dip_used
        if not auto_allowed:
          self.pre_lane_change_timer = 0.0
          self._evidence_confirmed = False
          self._evidence_drop_ticks = 0
        elif auto_evidence:
          if self.pre_lane_change_timer == 0:
            self.width_dip_used = False
          self.pre_lane_change_timer += DT_MDL
          self._evidence_confirmed = True
          self._evidence_drop_ticks = 0
        elif pause_for_width:
          self.width_dip_used = True
          self._evidence_drop_ticks = 0
        else:
          self.pre_lane_change_timer = 0.0
          if self._evidence_confirmed:
            self._evidence_drop_ticks += 1
            if self._evidence_drop_ticks > AUTO_EVIDENCE_UI_HOLD_TICKS:
              self._evidence_confirmed = False
        auto_ready = auto_allowed and auto_evidence and self.pre_lane_change_timer >= self.policy.auto_delay_s
        if blindspot_detected:
          self.auto_status = "blindspotBlocked"
        elif self.policy.auto_lane_change and engaged:
          ui_available = auto_allowed and (auto_evidence or pause_for_width or self._evidence_confirmed)
          self.auto_status = "waitingForDelay" if ui_available else "laneUnavailable"

        if not one_blinker or below_lane_change_speed or sharp_turn_wheel:
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
          self._evidence_confirmed = False
          self._evidence_drop_ticks = 0
        elif (torque_applied or auto_ready) and not blindspot_detected and not (self.policy.one_per_signal and self.lane_change_performed):
          self.lane_change_state = LaneChangeState.laneChangeStarting
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
          self._evidence_confirmed = False
          self._evidence_drop_ticks = 0
          if self.policy.one_per_signal:
            self.lane_change_performed = True

      elif self.lane_change_state == LaneChangeState.laneChangeStarting:
        self.lane_change_timer += DT_MDL
        opposing_torque = self.steering_pressed and (
          (carstate.steeringTorque < -0.5 and self.lane_change_direction == LaneChangeDirection.left) or
          (carstate.steeringTorque > 0.5 and self.lane_change_direction == LaneChangeDirection.right)
        )
        if sharp_turn_wheel or opposing_torque:
          # Abort immediately on intersection-scale wheel turn or opposing driver pull-back (Issue #34).
          self.lane_change_timer = 0.0
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
          self.auto_signal_blocked = True
          self.lane_change_performed = True
        elif lane_change_prob < 0.02 and self.lane_change_timer >= LANE_CHANGE_START_TIME:
          self.lane_change_timer = 0.0
          if one_blinker and not route_turn and not (self.policy.one_per_signal and self.lane_change_performed):
            self.lane_change_state = LaneChangeState.preLaneChange
            self.lane_change_direction = self.get_lane_change_direction(carstate)
          else:
            self.lane_change_state = LaneChangeState.off
            self.lane_change_direction = LaneChangeDirection.none

    self.prev_one_blinker = one_blinker and lateral_active

    self.desire = log.Desire.none
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      if self.lane_change_direction == LaneChangeDirection.left:
        self.desire = log.Desire.laneChangeLeft
      elif self.lane_change_direction == LaneChangeDirection.right:
        self.desire = log.Desire.laneChangeRight
