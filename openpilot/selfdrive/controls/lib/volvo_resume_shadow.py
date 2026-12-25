"""Volvo V40 stop-and-go resume timing. The logging always runs; the optional Resume send is switched by the flag
file below and handled in controlsd, this class only decides when a Resume would be due.

Stock ACC holds the car at a standstill behind a lead. If the lead sits for a few seconds, stock ACC stops
resuming by itself and waits for the driver's Resume press. This class watches for that situation and logs
what a Resume sender would have done, so the timing can be checked against real drives before any button
frame is sent.

Events (dicts, the caller logs them):
  baseline      lead gap taken once the car has been held for BASELINE_S, with its radar track
  lead_moved    the baseline's own radar track pulled away from the baseline gap and is moving
  other_track_moved  a lead pulling away that is NOT the baseline's radar track (cross traffic at a red light, routes 9a
                at 209.7 / 9b at 112.2, handoff 0.49 F1): logged once per stop, never a departure
  baseline_rejected  (once per stop) the stopped lead can't be a departure baseline: E4 (handoff 0.62), with the reason
  would_resume  the baseline's own track has been pulling away for STOCK_GRACE_S, is STILL in view and still leaving, the
                driver is attentive and nothing holds the path (no planner/model stop, no stop sign): a sender fires here
  resume_blocked  (once per stop) would_resume was due but a gate held it: lead_lost / driver / the path reason
  stop_end      the hold ended, with how it ended: acc_auto_resume, driver_resume, no_lead_departure, acc_off,
                launch_failed (the car came off the hold but never got going, or stopped again), driver_gas (the
                driver took over with the gas pedal while the car was leaving).
                Only a sustained speed counts as moving off: a standstill flag that drops for a moment at ~0.2 m/s
                is not a launch. Needs v_ego; without it the old behavior (hold end = moved) is kept.
"""
import os
from dataclasses import dataclass

BASELINE_S = 1.0          # held this long before the lead gap is taken as the baseline
BASELINE_LEAD_SPEED = 0.3  # m/s, lead counts as stopped below this
LEAD_GAP_GROW_M = 0.4     # lead gap growth over the baseline that counts as pulling away
LEAD_MIN_SPEED = 1.0      # m/s, lead speed that counts as pulling away (a creep of ~0.6 m/s is not a departure)
LEAD_MOVED_CONFIRM_S = 0.2
STOCK_GRACE_S = 0.4       # time stock ACC gets to resume by itself before a sender would act
# Only the radar track that was stopped ahead at the baseline can leave: a vision-only lead (no track) or another track never
# counts. Routes 9a/9b: a car crossing the intersection became leadOne as a new track (3535 -> 3638, 2133 -> 2368) and its
# speed read as the lead pulling away, so Resume Assist sent Resume at a red light (the ECM ignored it, handoff 0.49 F1).
NO_TRACK = -1
# E4 (handoff 0.51 E4 / 0.62): the baseline must be a real car queued right in front, tracked into the stop. Route 9d at
# 244.64: a crossing car 23.3 m out read as a stopped lead (vLead ~0) and then "moved" on the same track, and the ECM took
# the Resume at a red light. 9a/9b: a different track moved. The car side adds the camera's own lock (0x30 8f + 0x270 lead
# for the whole hold, carcontroller._c1_ra_camera_ok).
BASELINE_MAX_D = 15.0     # m: a car queued right in front, not one 23 m into the intersection (9d 23.3 m, 9b 16.7 m)
BASELINE_MAX_Y = 1.0      # m: |yRel| in our lane
MIN_LOGGED_STOP_S = 1.0   # shorter stops are not logged
LAUNCH_MIN_SPEED = 0.55   # m/s (2 km/h), speed that counts as really moving off
LAUNCH_CONFIRM_S = 1.0    # the speed must hold this long
LAUNCH_WATCH_S = 3.0      # after the hold ends, how long to wait for a launch before calling it failed


# Resume Assist is part of the Alpha Longitudinal core since handoff 0.62 (CarControllerParams.C1_RESUME_ASSIST_FLAG), with the
# E4 gates here and in the car controller. RESUME_ASSIST_ENABLED is the master switch: False turns every Resume off again
# (it was False in 0.61 after 9d 244.64) while the shadow keeps logging.
RESUME_ASSIST_FLAG = "/data/volvo_c1_resume_assist"
RESUME_ASSIST_ENABLED = True
FLAG_CHECK_S = 1.0


class ResumeAssistFlag:
  """A V40 feature switch. The Alpha Longitudinal core (CarControllerParams.C1_ALPHA_LONG_CORE, handoff 0.61) is on exactly
  when alpha_long is; anything else is a dormant dev flag file, checked once a second."""
  def __init__(self, path: str = RESUME_ASSIST_FLAG, alpha_long: bool = False):
    from opendbc.car.volvo.values import CarControllerParams
    self.path = path
    self._core = path in CarControllerParams.C1_ALPHA_LONG_CORE
    self._alpha_long = alpha_long
    self._checked_at: float | None = None
    self._on = False

  def enabled(self, now: float) -> bool:
    if self._core:
      return self._alpha_long
    if self._checked_at is None or now - self._checked_at >= FLAG_CHECK_S:
      self._checked_at = now
      try:
        self._on = os.path.isfile(self.path)
      except OSError:
        self._on = False
    return self._on


@dataclass
class _Stop:
  t0: float
  d0: float | None = None
  track0: int = NO_TRACK
  track_start: int | None = None  # the radar track that was leadOne when the hold began (None: not seen yet)
  rejected: bool = False
  blocked_logged: bool = False
  other_logged: bool = False
  candidate_t: float | None = None
  moved_t: float | None = None
  would_fired: bool = False
  button_seen: bool = False
  button_after_lead_s: float | None = None
  end_t: float | None = None       # the hold ended here and the launch is being watched
  move_since: float | None = None
  max_v: float = 0.0


class VolvoResumeShadow:
  def __init__(self):
    self.stop: _Stop | None = None

  @property
  def resume_requested(self) -> bool:
    """True from would_resume until the hold ends: the lead is gone and stock ACC is still holding the car."""
    return self.stop is not None and self.stop.would_fired

  def _finish(self, stop: _Stop, t: float, outcome: str, events: list[dict]) -> None:
    end_t = stop.end_t if stop.end_t is not None else t
    duration = end_t - stop.t0
    if duration >= MIN_LOGGED_STOP_S:
      events.append({"ev": "stop_end", "stop_s": round(duration, 2), "outcome": outcome,
                     "lead_moved_s": None if stop.moved_t is None else round(stop.moved_t - stop.t0, 2),
                     "would_resume": stop.would_fired, "button_after_lead_s": stop.button_after_lead_s,
                     "moved_after_lead_s": None if stop.moved_t is None else round(end_t - stop.moved_t, 2),
                     "max_v": round(stop.max_v, 2)})
    self.stop = None

  def update(self, t: float, standstill: bool, acc_enabled: bool, lead_ok: bool, d_rel: float, v_lead: float,
             resume_pressed: bool, v_ego: float | None = None, gas_pressed: bool = False,
             track: int = NO_TRACK, y_rel: float | None = None, attentive: bool = True,
             path_block: str | None = None) -> list[dict]:
    """path_block: why the path ahead is held (planner/model stop, a stop sign), None when clear. attentive: the driver's
    face seen and not distracted. Both checked only when a Resume is due."""
    events: list[dict] = []
    holding = standstill and acc_enabled

    stop = self.stop
    if stop is not None and stop.end_t is not None:
      # The hold ended and the launch is being watched
      if v_ego is not None:
        stop.max_v = max(stop.max_v, v_ego)
      base = "driver_resume" if stop.button_seen else "acc_auto_resume"
      if not acc_enabled:
        self._finish(stop, t, "acc_off", events)
      elif gas_pressed:
        self._finish(stop, t, "driver_gas", events)
      elif v_ego is not None and v_ego >= LAUNCH_MIN_SPEED and not standstill:
        if stop.move_since is None:
          stop.move_since = t
        if t - stop.move_since >= LAUNCH_CONFIRM_S:
          self._finish(stop, t, base, events)
      else:
        stop.move_since = None
        if holding or t - stop.end_t >= LAUNCH_WATCH_S:
          self._finish(stop, t, "launch_failed", events)
      if self.stop is not None:
        return events

    if holding and self.stop is None:
      self.stop = _Stop(t0=t)

    stop = self.stop
    if stop is not None and holding:
      duration = t - stop.t0

      if resume_pressed and not stop.button_seen:
        stop.button_seen = True
        if stop.moved_t is not None:
          stop.button_after_lead_s = round(t - stop.moved_t, 2)

      if stop.track_start is None:
        stop.track_start = track if lead_ok else NO_TRACK
      if stop.d0 is None:
        if duration >= BASELINE_S and lead_ok and abs(v_lead) < BASELINE_LEAD_SPEED and not stop.rejected:
          why = ("no_radar_track" if track == NO_TRACK else
                 "not_tracked_into_the_stop" if track != stop.track_start else
                 "too_far" if d_rel >= BASELINE_MAX_D else
                 "not_in_lane" if y_rel is not None and abs(y_rel) >= BASELINE_MAX_Y else None)
          if why is None:
            stop.d0 = d_rel
            stop.track0 = track
            events.append({"ev": "baseline", "stop_s": round(duration, 2), "d0": round(d_rel, 2)})
          else:
            stop.rejected = True  # one verdict per stop: a later car (crossing traffic) never becomes the baseline
            events.append({"ev": "baseline_rejected", "stop_s": round(duration, 2), "why": why, "d0": round(d_rel, 2),
                           "track": track, "track_start": stop.track_start})
      else:
        leaving = lead_ok and (d_rel - stop.d0) > LEAD_GAP_GROW_M and v_lead > LEAD_MIN_SPEED
        same_track = stop.track0 != NO_TRACK and track == stop.track0
        if leaving and not same_track and not stop.other_logged:
          stop.other_logged = True
          events.append({"ev": "other_track_moved", "stop_s": round(duration, 2), "track0": stop.track0,
                         "gap": round(d_rel - stop.d0, 2), "v_lead": round(v_lead, 2)})
        pulling_away = leaving and same_track
        if pulling_away:
          if stop.candidate_t is None:
            stop.candidate_t = t
          if stop.moved_t is None and t - stop.candidate_t >= LEAD_MOVED_CONFIRM_S:
            stop.moved_t = t
            events.append({"ev": "lead_moved", "stop_s": round(duration, 2), "gap": round(d_rel - stop.d0, 2),
                           "v_lead": round(v_lead, 2)})
        else:
          stop.candidate_t = None

        if stop.moved_t is not None and not stop.would_fired and t - stop.moved_t >= STOCK_GRACE_S:
          # the departing car must still be in view and leaving: a track that vanished is never a departure
          blocked = [why for why, bad in (("lead_lost", not pulling_away), ("driver", not attentive),
                                          (path_block or "", path_block is not None)) if bad]
          if not blocked:
            stop.would_fired = True
            events.append({"ev": "would_resume", "stop_s": round(duration, 2), "since_lead_moved_s": round(t - stop.moved_t, 2)})
          elif not stop.blocked_logged:
            stop.blocked_logged = True
            events.append({"ev": "resume_blocked", "stop_s": round(duration, 2), "blocked": blocked})

    if stop is not None and not holding:
      if not acc_enabled:
        self._finish(stop, t, "acc_off", events)
      elif stop.button_seen or stop.moved_t is not None:
        if v_ego is None:
          self._finish(stop, t, "driver_resume" if stop.button_seen else "acc_auto_resume", events)
        else:
          # Wait for a real launch before calling it one
          stop.end_t = t
          stop.max_v = max(stop.max_v, v_ego)
          if v_ego >= LAUNCH_MIN_SPEED and not standstill:
            stop.move_since = t
          if gas_pressed:
            self._finish(stop, t, "driver_gas", events)
      else:
        self._finish(stop, t, "no_lead_departure", events)

    return events
