"""Volvo V40 step 5 phase B: is OP's planner slowing for a stop (a stop sign, a red light), not a lead or a limit?

On the V40 OP only brakes while its plan follows a lead (hudControl.leadBraking), so a stop the FSM ignores is only
coasted to. With the opt-in "OP Braking for stops" toggle the car side may also brake while this says the plan is
for a stop. Two Starpilot signals count, each only while fresh:
  - conditional experimental mode switched to experimental for a stop (reason cem_stop): the model sees a stop
    ahead (route 7c7d3d5e5ff31d51/0000002c: about 55-60 m before a stop sign, 6 s before the driver braked)
  - Force Stop (Enhanced Stops) is forcing a stop (a confirmed stop sign or light): its episode is running
"""

import numpy as np

FRESH_NS = 500_000_000
CEM_STOP_REASON = 'cem_stop'


def fresh(sm, service: str, now_ns: int) -> bool:
  try:
    return bool(sm.seen[service] and sm.valid[service] and 0 <= now_ns - int(sm.logMonoTime[service]) <= FRESH_NS)
  except (KeyError, TypeError, ValueError):
    return False


def stop_braking_requested(cem_fresh: bool, cem_experimental: bool, cem_reason: str,
                           force_stop_fresh: bool, force_stop_episode_ns: int) -> bool:
  cem_stop = cem_fresh and cem_experimental and cem_reason == CEM_STOP_REASON
  force_stop = force_stop_fresh and force_stop_episode_ns > 0
  return bool(cem_stop or force_stop)


def from_sm(sm, now_ns: int) -> bool:
  try:
    cem = sm['slcState'].conditionalMode
    plan = sm['starpilotLongitudinalPlan']
    return stop_braking_requested(fresh(sm, 'slcState', now_ns), bool(cem.experimental), str(cem.reason),
                                  fresh(sm, 'starpilotLongitudinalPlan', now_ns), int(plan.forceStopEpisodeMonoTime))
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


# Steady stop braking (route 0000002e: OP started 47-79 m out where a steady -0.9..-1.6 would do, but braked gently,
# then firmer near the line, still at 12-13 km/h there: it felt late). The model's planned path over its 10 s horizon
# ends at the stop (standstill_clear_horizon), STOP_LINE_MARGIN_M past where the driver stopped on that route, so the
# decel that stops at the line is v^2 / 2 (horizon - margin). Kept HOLD_S when the horizon drops out near the line.
# The brake module builds pressure 1.3-2.4 s after OP's request (routes 28-2f), so the distance the car covers in
# BRAKE_DELAY_S at the current speed doesn't count: the steady decel is firmer from the start (stop 2 of route
# 0000002e: 1.33 instead of 1.11) and the car reaches the line slower.
STOP_LINE_MARGIN_M = 15.0
# With OP full stop OP brakes to the standstill itself (no handoff at walking pace) and stopped 4-5 m short of the line
# (routes 00000040-42, "very un-human-like"): a 5 m smaller margin
# Was 10, then 6 (routes 4a/4b ~5 m short). Routes 9a/9b (handoff 0.50): 5, with COMMIT_BRAKE_DELAY_S; the replay put 4's
# first committed stop 0.6 m past the driver's at 9a's second light, 5's 0.4 m before it
FULL_STOP_MARGIN_M = 5.0
MIN_STOP_DISTANCE_M = 5.0
BRAKE_DELAY_S = 1.0
HOLD_NS = 1_000_000_000


def stop_decel(v_ego: float, horizon_m: float | None, margin_m: float = STOP_LINE_MARGIN_M) -> float:
  if horizon_m is None or v_ego <= 0.:
    return 0.
  return v_ego ** 2 / (2. * max(horizon_m - margin_m - v_ego * BRAKE_DELAY_S, MIN_STOP_DISTANCE_M))


# A mapped traffic light ahead (volvo_signals): the steady decel to stop SIGNAL_SETBACK_M before its map node, allowing
# BRAKE_DELAY_S as for the model's horizon. Routes 37/3e: the driver stopped 4-5 m from the node; 8 m allows for lights
# mapped further into the intersection. Only within SIGNAL_STOP_MAX_M. Routes 9a/9b (handoff 0.49 D / 0.50): 8 m set the
# stop (the firmer term) and the car stopped ~9 m before the node where the driver stops ~5 m before it (2.7 m at 9a's first
# light, 8.2 m at 9b's): 6 m (the replay put 5 m's target 0.5 m past the driver's stop at 9a's second light, 6 m's 0.5 m
# before it). Never firmer than SIGNAL_DECEL_MAX: near the node the 5 m floor asked 5.6 m/s^2 (9a at 114.6 s), which the
# brake module (still building below 25 km/h) only turns into a shorter stop.
SIGNAL_SETBACK_M = 6.
SIGNAL_STOP_MAX_M = 200.
SIGNAL_DECEL_MAX = 2.0  # m/s^2, = COMMIT_MAX


def signal_stop_decel(v_ego: float, signal_m: float) -> float:
  if signal_m <= 0. or signal_m > SIGNAL_STOP_MAX_M or v_ego <= 0.:
    return 0.
  return min(v_ego ** 2 / (2. * max(signal_m - SIGNAL_SETBACK_M - v_ego * BRAKE_DELAY_S, MIN_STOP_DISTANCE_M)),
             SIGNAL_DECEL_MAX)


# Committing to a full stop (OP full stop only): below COMMIT_V the stop distance may only shrink, d = min(d - travelled,
# horizon - margin - delay), and the decel is v^2 / 2d, never gentler than COMMIT_FLOOR (the automatic's idle creep, ~0.3
# m/s^2 from a standstill on route 69) nor firmer than COMMIT_MAX. Route 7b at 512/636 s: braking harder than asked (the
# brake module's pressure lag) the car slowed to 5-7 km/h 9-15 m before the line, the model's horizon receded, stopDecel
# fell to 0.01-0.14, the planner went positive, OP let go and the car sped up again (a camera cancel at 512, the driver
# at 636). Same on routes 78 at 412 and 69 at 277/316. The commit lasts while the stop signal does.
COMMIT_V = 15. / 3.6  # m/s
COMMIT_FLOOR = 0.3  # m/s^2
COMMIT_MAX = 2.0  # m/s^2
COMMIT_MIN_M = 1.0
COMMIT_MAX_GAP_NS = 500_000_000  # a longer gap between updates doesn't count as travel
# The commit's own brake delay: below COMMIT_V the car is already braking and the pressure answers in 0.26-0.5 s (the
# ease-in note below), not BRAKE_DELAY_S. With 1.0 s, routes 9a/9b: at 12 km/h a 10.7 m horizon left 1.3 m of room, the
# commit capped at COMMIT_MAX and the car stopped 4.5 m before the line (handoff 0.49 D).
COMMIT_BRAKE_DELAY_S = 0.3


class StopDecel:
  """The steady decel for the current stop, held briefly when the model's horizon is missing; 0 outside a stop. With a
  mapped light ahead, the firmer of the model's and the map's. In a full stop below COMMIT_V, the committed one."""
  def __init__(self):
    self.value = 0.
    self.at_ns = 0
    self.commit_m: float | None = None
    self.commit_ns = 0

  def update(self, now_ns: int, stop_braking: bool, v_ego: float, horizon_m: float | None, signal_m: float = 0.,
             full_stop: bool = False) -> float:
    if not stop_braking:
      self.value, self.at_ns, self.commit_m = 0., 0, None
      return 0.
    margin = FULL_STOP_MARGIN_M if full_stop else STOP_LINE_MARGIN_M
    decel = max(stop_decel(v_ego, horizon_m, margin), signal_stop_decel(v_ego, signal_m))
    if full_stop and v_ego < COMMIT_V:
      room = None if horizon_m is None else horizon_m - margin - max(v_ego, 0.) * COMMIT_BRAKE_DELAY_S
      if self.commit_m is None:
        if room is None and self.value > 0. and v_ego > 0.:
          room = v_ego ** 2 / (2. * self.value)  # no horizon at the moment: the distance the last decel stops in
        self.commit_m = room
      else:
        gap = now_ns - self.commit_ns
        if 0 < gap <= COMMIT_MAX_GAP_NS:
          self.commit_m -= max(v_ego, 0.) * gap / 1e9
        if room is not None:
          self.commit_m = min(self.commit_m, room)
      self.commit_ns = now_ns
      if self.commit_m is not None:
        committed = max(v_ego, 0.) ** 2 / (2. * max(self.commit_m, COMMIT_MIN_M))
        decel = max(decel, min(max(committed, COMMIT_FLOOR), COMMIT_MAX))
    else:
      self.commit_m = None
    if decel > 0.:
      self.value, self.at_ns = decel, now_ns
    elif now_ns - self.at_ns > HOLD_NS:
      self.value = 0.
    return self.value


# Easing in (V40): OP's hydraulic braking from cruising builds pressure 1.4-2.5 s later, but 0.26-0.5 s once the car
# already slows (routes 2e-31; the camera engine-brakes first, then adds its flags). The plan's lowest accel 0.5-2 s ahead
# tells the car side braking is coming, so it can engine-brake first.
AHEAD_FROM_S, AHEAD_TO_S = 0.5, 2.0


def plan_accel_ahead(accels, t_idxs) -> float:
  try:
    n = len(accels)
    if n < 2:
      return 0.
    ts = [AHEAD_FROM_S + (AHEAD_TO_S - AHEAD_FROM_S) * i / 6 for i in range(7)]
    return float(min(np.interp(ts, t_idxs[:n], list(accels))))
  except (TypeError, ValueError):
    return 0.


# A car ahead closing fast counts as a lead for OP's braking even while the plan's source is still cruise (route
# 00000035 at 67.8 s: a car waiting at a roundabout seen 76 m out closing at 13.6 m/s, the plan slowed as "cruise" for
# 1.2 s before switching to lead0, and OP's lead braking only started then).
CLOSING_V_REL = -3.0  # m/s


def closing_lead(present: bool, v_rel: float, plan_accel: float) -> bool:
  return bool(present and v_rel < CLOSING_V_REL and plan_accel < 0.)


# Stopped lead (step B): the FSM stops and holds behind a stopped car itself once it is at about 40 km/h or less within
# about 50 m (routes 25-37: 5 full stops, 3 held, gaps 5-13 m), but at 45-50 km/h it is late or never reacts (route
# 00000035 at 68 s: 51 km/h, 70 m, the driver braked). So OP brings the car to APPROACH_V by APPROACH_GAP before a
# stopped lead at the steady decel that does it, allowing BRAKE_DELAY_S at the current speed, and the FSM finishes.
STOPPED_LEAD_V = 1.5  # m/s, the lead's own speed
APPROACH_V = 30 / 3.6  # m/s
APPROACH_GAP = 35.  # m


def stopped_lead_decel(present: bool, d_rel: float, v_ego: float, v_rel: float) -> float:
  if not present or v_ego + v_rel >= STOPPED_LEAD_V or v_ego <= APPROACH_V or d_rel <= 0.:
    return 0.
  room = max(d_rel - APPROACH_GAP - v_ego * BRAKE_DELAY_S, MIN_STOP_DISTANCE_M)
  return (v_ego ** 2 - APPROACH_V ** 2) / (2. * room)


class V40PlanInput:
  """Read the V40-only plan in Card without extending the upstream CarControl schema."""
  def __init__(self):
    from openpilot.cereal import messaging
    from openpilot.selfdrive.controls.lib.volvo_signals import SignalLocator

    self.sm = messaging.SubMaster(['longitudinalPlan', 'modelV2', 'radarState', 'gpsLocationExternal',
                                   'slcState', 'starpilotLongitudinalPlan'])
    self.decel = StopDecel()
    self.signals = SignalLocator()

  def update(self, now_ns, speed, accel):
    from opendbc.car.volvo.carcontroller import C1Plan
    from openpilot.cereal import log
    from openpilot.selfdrive.modeld.constants import ModelConstants
    from openpilot.starpilot.model_geometry import standstill_clear_horizon

    sm = self.sm
    sm.update(0)
    plan = sm['longitudinalPlan']
    result = C1Plan(stop_braking=from_sm(sm, now_ns))
    result.resume_blocked = (not sm.all_checks(['modelV2', 'longitudinalPlan']) or
                             sm['modelV2'].action.shouldStop or plan.shouldStop)
    if fresh(sm, 'longitudinalPlan', now_ns):
      source = log.LongitudinalPlan.LongitudinalPlanSource
      result.lead_braking = plan.longitudinalPlanSource in (source.lead0, source.lead1, source.lead2)
      result.plan_accel = float(plan.aTarget)
      result.plan_accel_ahead = plan_accel_ahead(plan.accels, ModelConstants.T_IDXS)
    if fresh(sm, 'radarState', now_ns):
      lead = sm['radarState'].leadOne
      result.lead_braking |= closing_lead(lead.present, lead.vRel, accel)
      result.stopped_lead_decel = stopped_lead_decel(lead.present, lead.dRel, speed, lead.vRel)
    if sm.updated['gpsLocationExternal'] and sm.valid['gpsLocationExternal']:
      gps = sm['gpsLocationExternal']
      self.signals.locate(gps.hasFix, gps.latitude, gps.longitude, gps.bearingDeg, gps.speed, gps.horizontalAccuracy)
    if sm.alive['gpsLocationExternal'] and sm.valid['gpsLocationExternal']:
      result.signal_ahead = self.signals.value
    horizon = standstill_clear_horizon(sm['modelV2']) if fresh(sm, 'modelV2', now_ns) else None
    result.stop_decel = self.decel.update(now_ns, result.stop_braking, speed, horizon, result.signal_ahead, full_stop=True)
    return result
