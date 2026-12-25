"""Volvo V40 step 5 shadow: where the driving model would stop for a light or a sign, logged only, never acted on.

Stock ACC drives through red lights and stop signs, and OP's braking only follows a lead, so nothing here touches the
car. The class watches the model's planned speed: when it reaches a standstill within HORIZON_S while the car is
moving and no lead explains it (a red light, a stop sign, something in the road), that is a stop OP would make. Each
such episode is logged with how it ended, so drives show how often the model gets real stops right, how early it sees
them and how often it would have braked for nothing. The model runs whatever the Starpilot stop settings are.

Events (dicts, the caller logs them):
  would_stop    the model has planned a standstill for CONFIRM_S with no lead to explain it: speed, distance and time
                to the planned stop, the decel it needs, whether stock ACC was engaged and the model's shouldStop
  episode_end   how it ended: stopped (the car came to a standstill: a real stop), drove_on (the planned stop went away
                for CLEAR_S while the car kept going: green light, a wrong call or a turn), with its duration, the
                lowest speed and whether the driver braked
  missed_stop   the car stopped from MIN_SPEED with no lead close ahead and no episode in MISSED_WINDOW_S before it:
                a stop the model didn't plan for
"""
from dataclasses import dataclass

MIN_SPEED = 15 / 3.6   # m/s, below this nothing is logged (stop-and-go is the camera's)
STOP_V = 1.0           # m/s, a planned speed below this is a planned standstill
HORIZON_S = 8.0        # only planned stops this close in time
CONFIRM_S = 0.5        # the planned stop has to last this long
CLEAR_S = 2.0          # without a planned stop this long the episode is over
STANDSTILL_V = 0.5     # m/s
LEAD_MARGIN_M = 8.0    # a lead closer than the planned stop plus this explains it
LEAD_CLOSE_M = 15.0    # a stop with a lead this close isn't a missed light
MISSED_WINDOW_S = 15.0


def planned_stop(plan_t, plan_v, plan_x) -> tuple[float, float] | None:
  """(time, distance) of the first planned speed below STOP_V within HORIZON_S, or None."""
  for t, v, x in zip(plan_t, plan_v, plan_x, strict=False):
    if t > HORIZON_S:
      break
    if v < STOP_V:
      return float(t), float(x)
  return None


@dataclass
class _Episode:
  t0: float
  v0: float
  last_planned: float
  min_v: float
  braked: bool = False


class VolvoStopShadow:
  def __init__(self):
    self.candidate_since: float | None = None
    self.episode: _Episode | None = None
    self.last_episode_end = -1e9
    self.moving = False  # above MIN_SPEED since the last standstill

  def update(self, now: float, v_ego: float, driving: bool, acc_engaged: bool, brake_pressed: bool,
             plan_t, plan_v, plan_x, should_stop: bool, lead_present: bool, lead_d: float) -> list[dict]:
    events: list[dict] = []
    stop = planned_stop(plan_t, plan_v, plan_x) if driving and v_ego >= MIN_SPEED else None
    explained = stop is not None and lead_present and lead_d <= stop[1] + LEAD_MARGIN_M
    planned = stop is not None and not explained

    if planned:
      if self.candidate_since is None:
        self.candidate_since = now
      if self.episode is None and now - self.candidate_since >= CONFIRM_S:
        t_stop, d_stop = stop
        self.episode = _Episode(t0=now, v0=v_ego, last_planned=now, min_v=v_ego)
        events.append({'ev': 'would_stop', 'v_kph': round(v_ego * 3.6, 1), 'stop_m': round(d_stop, 1),
                       'stop_s': round(t_stop, 2), 'decel': round(v_ego ** 2 / (2. * max(d_stop, 1.)), 2),
                       'acc': bool(acc_engaged), 'should_stop': bool(should_stop)})
      elif self.episode is not None:
        self.episode.last_planned = now
    else:
      self.candidate_since = None

    if self.episode is not None:
      ep = self.episode
      ep.min_v = min(ep.min_v, v_ego)
      ep.braked |= bool(brake_pressed)
      outcome = ('stopped' if v_ego < STANDSTILL_V else
                 'drove_on' if not planned and now - ep.last_planned >= CLEAR_S else None)
      if outcome is not None:
        events.append({'ev': 'episode_end', 'outcome': outcome, 'duration_s': round(now - ep.t0, 1),
                       'v0_kph': round(ep.v0 * 3.6, 1), 'min_kph': round(ep.min_v * 3.6, 1), 'driver_braked': ep.braked})
        self.episode = None
        self.last_episode_end = now

    if v_ego >= MIN_SPEED:
      self.moving = True
    elif v_ego < STANDSTILL_V and self.moving:
      self.moving = False
      lead_close = lead_present and lead_d <= LEAD_CLOSE_M
      if not lead_close and now - self.last_episode_end > MISSED_WINDOW_S and not events:
        events.append({'ev': 'missed_stop', 'acc': bool(acc_engaged)})
    return events
