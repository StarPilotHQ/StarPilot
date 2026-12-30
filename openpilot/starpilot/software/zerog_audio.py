"""Read-only driving events for ZeroG services. Sampled only for declared subscriptions."""
import math

from openpilot.starpilot.audio.departure_alert import ALERT_TYPES
from openpilot.starpilot.software.zerog_plan import DRIVE_EVENTS

DEPARTURES = dict(zip(ALERT_TYPES, ("green_light", "lead_departure"), strict=True))
# The service supervisor polls at 4 Hz. This bounds continuity between samples,
# independently of each producer's much shorter message freshness checks.
MAX_GAP_NS = 750_000_000


def clip_allowed(sm, now_ns):
  """Never start a driving clip over a warning or an unrelated prompt."""
  from openpilot.starpilot.audio.axis_alerts import CRUISE_DISENGAGE_ALERTS
  topic = "selfdriveState"
  if not (sm.alive[topic] and sm.valid[topic] and 0 < sm.logMonoTime[topic] <= now_ns <= sm.logMonoTime[topic] + 100_000_000):
    return False
  state = sm[topic]
  alert = str(state.alertSound)
  return (alert in ("none", "engage") or (alert == "prompt" and state.alertType in DEPARTURES) or
          (alert == "disengage" and (state.alertType in CRUISE_DISENGAGE_ALERTS or state.alertType == "legacy2025AolDisengage/userDisable")))


class DriveEvents:
  def __init__(self, requested):
    self.requested = set(DRIVE_EVENTS).intersection(requested)
    self.topics = set()
    if self.requested & {"aol_engage", "aol_disengage"}:
      self.topics.update(("aolIntentWire", "aolAxisState"))
    if self.requested & {"longitudinal_engage", "longitudinal_disengage"}:
      self.topics.update(("aolIntentWire", "selfdriveState"))
    if self.requested.intersection(DEPARTURES.values()) or self.requested & {"slc_confirmation_requested", "slc_confirmed"}:
      self.topics.add("selfdriveState")
    if self.requested & {"lead_acquired", "lead_lost"}:
      self.topics.add("radarState")
    if self.requested & {"stop_confirmed", "slc_detected", "slc_confirmation_requested", "slc_confirmed"}:
      self.topics.add("slcState")
    self.drive = 0

  def reset(self, drive):
    self.drive = drive
    self.stamps = {}
    self.lateral = None
    self.longitudinal = self.departure = self.lead = self.candidate = None
    self.scene = self.limit = self.pending = None

  def fresh(self, sm, topic, now, age):
    stamp = sm.logMonoTime[topic]
    if not (sm.valid[topic] and sm.alive[topic] and self.drive < stamp <= now <= stamp + age):
      self.stamps.pop(topic, None)
      return None, False
    previous = self.stamps.get(topic, 0)
    if not sm.updated[topic] or stamp <= previous:
      return None, True
    self.stamps[topic] = stamp
    return sm[topic], bool(previous and stamp - previous <= MAX_GAP_NS)

  def sample(self, sm, now, drive):
    if not 0 < drive < now:
      self.drive = 0
      return {}
    if drive != self.drive:
      self.reset(drive)
    changes = {}
    if "aolIntentWire" in self.topics or "selfdriveState" in self.topics:
      self.engagement(sm, now, changes)
    if "radarState" in self.topics:
      radar, continuous = self.fresh(sm, "radarState", now, 150_000_000)
      if not continuous:
        self.lead = self.candidate = None
      if radar is not None:
        errors = radar.radarErrors
        if errors.canError or errors.radarFault or errors.wrongConfig or errors.radarUnavailableTemporary:
          self.lead = self.candidate = None
        else:
          self.observe_lead(radar.leadOne.present, changes)
    if "slcState" in self.topics:
      state, continuous = self.fresh(sm, "slcState", now, 100_000_000)
      if not continuous:
        self.limit = self.pending = self.scene = None
      if state is not None:
        self.planner(sm, state, now, changes)
    return {name: value for name, value in changes.items() if name in self.requested}

  def observe_lead(self, present, changes):
    # Require two distinct observations before reporting a change.
    if self.lead is None:
      self.lead = present
    elif present != self.lead and self.candidate == present:
      self.lead = present
      changes["lead_acquired" if present else "lead_lost"] = {}
    self.candidate = present

  def engagement(self, sm, now, changes):
    intent = None
    if "aolIntentWire" in self.topics:
      from openpilot.starpilot.aol.runtime import current_axis, current_intent
      intent = current_intent(sm, car_state_ns=sm.logMonoTime["aolIntentWire"], now_ns=now)
      if intent is not None and intent.carStateLogMonoTime <= self.drive:
        intent = None
      if "aolAxisState" in self.topics:
        if self.lateral is None:
          from openpilot.starpilot.audio.axis_alerts import LateralTransition
          self.lateral = LateralTransition()
        requested = bool(intent and intent.lateralArmed and not intent.pauseLateral)
        delta = self.lateral.update(intent, requested, current_axis(sm, now_ns=now), now, max_gap_ns=MAX_GAP_NS)
        if delta:
          changes["aol_engage" if delta > 0 else "aol_disengage"] = {}
    if "selfdriveState" not in self.topics:
      return
    state, continuous = self.fresh(sm, "selfdriveState", now, 100_000_000)
    if not continuous:
      self.departure = self.longitudinal = None
    if state is None:
      return
    # Use the alert that won arbitration. Never infer a green light from a lost lead.
    notice = DEPARTURES.get(state.alertType, "")
    if notice and self.departure is not None and notice != self.departure:
      changes[notice] = {}
    self.departure = notice
    if "aolIntentWire" in self.topics and sm.seen["aolIntentWire"] and intent is None:
      self.longitudinal = None
      return
    session = intent.producerSessionId if intent else ""
    enabled = state.enabled and not (intent and intent.pauseLongitudinal)
    if self.longitudinal is not None and self.longitudinal[0] == session and self.longitudinal[1] != enabled:
      changes["longitudinal_engage" if enabled else "longitudinal_disengage"] = {}
    self.longitudinal = (session, enabled)

  def planner(self, sm, state, now, changes):
    if "stop_confirmed" in self.requested:
      from openpilot.starpilot.conditional_mode.status import observation
      scene = observation(state, now)
      if scene is None or scene.drive_id != self.drive:
        self.scene = None
      elif not self.scene or scene.session != self.scene[0] or scene.sequence > self.scene[1]:
        stopped = state.conditionalMode.perceivedStop
        if self.scene and scene.session == self.scene[0] and stopped and not self.scene[2]:
          changes["stop_confirmed"] = {}
        self.scene = (scene.session, scene.sequence, stopped)

    if not self.requested.intersection(("slc_detected", "slc_confirmation_requested", "slc_confirmed")):
      return
    if not (state.sessionId and self.drive < state.frameMonoTime <= now <= state.frameMonoTime + 100_000_000 and
            (state.enabled or state.displayOnly)):
      self.limit = self.pending = None
      return
    continuous = self.limit is not None and state.sessionId == self.limit[0]
    speed = state.speedLimit
    known = state.observationKind == "valid" and math.isfinite(speed) and speed > 0
    last = self.limit[1] if continuous else None
    if known and (last is None or abs(speed - last) > .02):
      if continuous:
        changes["slc_detected"] = {"speedLimitMps": speed}
      last = speed
    self.limit = (state.sessionId, last)

    if not self.requested.intersection(("slc_confirmation_requested", "slc_confirmed")):
      return
    # Match a manual prompt to its published acceptance. A disappearing
    # prompt, a rejection or automatic adoption is not confirmation.
    from openpilot.starpilot.speed_limits.physical_actions import pending_confirmation
    if not 0 < self.stamps.get("selfdriveState", 0) <= now <= self.stamps["selfdriveState"] + 100_000_000 or not sm["selfdriveState"].enabled:
      self.pending = None
      return
    prompt = pending_confirmation(sm, now, long_active=sm["selfdriveState"].enabled)
    if prompt:
      if continuous and (self.pending is None or prompt != self.pending[0]):
        changes["slc_confirmation_requested"] = {"speedLimitMps": state.pendingSpeedLimit}
      self.pending = (prompt, state.pendingSpeedLimit, state.pendingSource, state.pendingSinceMonoTime)
    else:
      if continuous and self.pending and state.enabled and state.hasAccepted and not state.hasPending:
        _, target, source, start = self.pending
        if (start < state.acceptedMonoTime <= state.frameMonoTime and state.acceptedSource == source and
            abs(state.acceptedSpeedLimit - target) <= .02):
          changes["slc_confirmed"] = {"speedLimitMps": state.acceptedSpeedLimit}
      self.pending = None
