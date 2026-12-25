"""Volvo V40 stop-sign 2 s auto-resume, SHADOW ONLY: nothing is sent (CarControllerParams.C1_SS2S_FLAG turns the logging on;
C1_SS2S_ACTUATE_FLAG is reserved for the actuation and only reported here).

At a stop sign the driver stops, the stock ACC hold latches (the driver's brake + Set at 0, or after OP's own stop) and the
pull-away window arms (PREP: a camera-led stock hold, never OP's own hold whose early Cancel drops it). This logs whether an
automatic Resume would go ARM_DELAY_S after that, and what would block it. Every gate is reported; none suppresses the line.

Which stops: only after a stop sign the vision detector (slcVisionObservation stopSigns) saw on the approach: within
SIGN_MAX_AGE_S and SIGN_MAX_DIST_M of the arm (route 7f: the sign at 287.5-298.8 s, conf to 0.96; it leaves the frame as the car
pulls up, so its last sighting was ~5 s / ~13 m before the Set at the line). cem_stop can't tell a sign from a red light (route
7c at 191 s: a red light; 246 s: a roundabout), so it is only logged. A hold with no sign on the approach is logged as
`skip` once: that's every red light, where a 2 s go would be a red-light run.

Events (dicts, the caller logs them as volvo_stop_sign_2s_<ev>):
  skip      a window armed with no stop sign on the approach (why, the sign's age/distance, cem_stop on the approach)
  armed     a window armed after a stop sign: the ARM_DELAY_S timer starts
  would_go  ARM_DELAY_S after armed, still at a standstill with ACC on: `blocked` lists every gate that fails (empty = it
            would go), with the nearest radar track, the nearest moving one and the vision lead for the video review
  hold_end  how the hold ended, the driver's action against the arm and whether the would_go came first
"""
import json
import os
from dataclasses import dataclass, field

ARM_DELAY_S = 2.0
SIGN_MAX_AGE_S = 20.0
SIGN_MAX_DIST_M = 40.0
SIGN_MIN_CONF = 0.7
OBJECT_CLEAR_M = 15.0  # no radar track (any probability: route 77 at 496 s, a crossing car, radar only) or vision lead closer
VISION_MIN_PROB = 0.5
MOVING_TRACK_MPS = 1.0  # reported only: the nearest track moving this fast within MOVING_TRACK_REPORT_M (crossing traffic)
MOVING_TRACK_REPORT_M = 40.0
STATUS_MAX_AGE_S = 2.0  # the car side refreshes C1_PA_STATUS_FILE every 1 s


@dataclass
class _Hold:
  t0: float
  resume_t: float | None = None
  cancel_t: float | None = None
  gas_t: float | None = None
  brake_t: float | None = None
  armed_t: float | None = None
  skipped: bool = False
  would_go_t: float | None = None
  blocked: list = field(default_factory=list)


def _rel(t, since):
  return None if t is None or since is None else round(t - since, 2)


def _track(p):
  return None if p is None else {"dist": round(p[0], 1), "d": round(p[1], 1), "y": round(p[2], 1), "v": round(p[3], 1)}


class StatusFile:
  """The car side's C1_PA_STATUS_FILE: parsed again only when it changed (mtime), None when missing, broken or older than
  STATUS_MAX_AGE_S (a crashed card's)."""
  def __init__(self, path: str):
    self.path = path
    self.mtime: int | None = None
    self.value: dict | None = None

  def read(self, now: float) -> dict | None:
    try:
      mtime = os.stat(self.path).st_mtime_ns
    except OSError:
      self.mtime = self.value = None
      return None
    if mtime != self.mtime:
      try:
        with open(self.path) as f:
          value = json.load(f)
      except (OSError, ValueError):
        return None
      self.mtime, self.value = mtime, value if isinstance(value, dict) else None
    value = self.value
    t = None if value is None else value.get("t")
    if not isinstance(t, (int, float)) or not -0.01 < now - t < STATUS_MAX_AGE_S:
      return None
    return value


class StopSign2sShadow:
  def __init__(self):
    self.hold: _Hold | None = None

  def update(self, t: float, *, holding: bool, acc_enabled: bool, status: dict | None, sign_age_s: float | None,
             sign_dist_m: float | None, cem_stop_recent: bool, tracks: list, vision_lead_d: float | None, attentive: bool,
             brake: bool, gas: bool, resume_pressed: bool, cancel_pressed: bool, actuate_flag: bool) -> list[dict]:
    """status: the car side's C1_PA_STATUS_FILE (None when missing or stale). tracks: (dRel, yRel, vRel) of every radar
    track. sign_*: the last stop-sign sighting (None: none this drive)."""
    events: list[dict] = []
    hold = self.hold
    if hold is None:
      if holding:
        self.hold = _Hold(t0=t)
      return events
    for name, on in (("resume_t", resume_pressed), ("cancel_t", cancel_pressed), ("gas_t", gas), ("brake_t", brake)):
      if on and getattr(hold, name) is None:
        setattr(hold, name, t)  # also on the frame the hold ends (the gas that ends it)
    if not holding:
      if hold.armed_t is not None or hold.skipped:
        outcome = "acc_off" if not acc_enabled else "driver_gas" if gas or hold.gas_t is not None else \
                  "driver_resume" if hold.resume_t is not None else "moved"
        events.append({"ev": "hold_end", "hold_s": round(t - hold.t0, 2), "outcome": outcome, "armed": hold.armed_t is not None,
                       "would_go_after_armed_s": _rel(hold.would_go_t, hold.armed_t), "would_go_blocked": hold.blocked,
                       "resume_after_armed_s": _rel(hold.resume_t, hold.armed_t), "gas_after_armed_s": _rel(hold.gas_t, hold.armed_t),
                       "brake_after_armed_s": _rel(hold.brake_t, hold.armed_t),
                       "cancel_after_armed_s": _rel(hold.cancel_t, hold.armed_t)})
      self.hold = None
      return events

    # arm: a confirmed latched stock hold = the car side's window in PREP, BrakeHold latched, the camera's stop bit set
    prep = status is not None and status.get("state") == "prep" and status.get("hold") and status.get("stopbit")
    if prep and hold.armed_t is None and not hold.skipped:
      sign = (sign_age_s is not None and sign_age_s <= SIGN_MAX_AGE_S and sign_dist_m is not None and
              sign_dist_m <= SIGN_MAX_DIST_M)
      info = {"hold_s": round(t - hold.t0, 2), "sign_age_s": None if sign_age_s is None else round(sign_age_s, 1),
              "sign_dist_m": None if sign_dist_m is None else round(sign_dist_m, 1), "cem_stop_on_approach": bool(cem_stop_recent)}
      if sign:
        hold.armed_t = t
        events.append({"ev": "armed", **info})
      else:
        hold.skipped = True
        events.append({"ev": "skip", "why": "no stop sign on the approach", **info})

    if hold.armed_t is not None and hold.would_go_t is None and t - hold.armed_t >= ARM_DELAY_S - 1e-6:
      hold.would_go_t = t
      near = [(d * d + y * y) ** 0.5 for d, y, _ in tracks]
      ordered = sorted(zip(near, (p[0] for p in tracks), (p[1] for p in tracks), (p[2] for p in tracks), strict=True))
      nearest = ordered[0] if ordered else None
      moving = next((p for p in ordered if abs(p[3]) >= MOVING_TRACK_MPS and p[0] <= MOVING_TRACK_REPORT_M), None)
      gates = (
        ("car_status_stale", status is None),
        ("window_ended", status is not None and status.get("state") != "prep"),
        ("hold_gone", status is not None and not status.get("hold")),
        ("camera_released", status is not None and not status.get("stopbit")),
        ("camera_flag_b", status is not None and bool(status.get("flag_b"))),
        ("camera_not_calm", status is not None and not status.get("calm")),
        ("camera_target", status is not None and bool(status.get("cam_target"))),
        ("radar_object_15m", nearest is not None and nearest[0] < OBJECT_CLEAR_M),
        ("vision_object_15m", vision_lead_d is not None and vision_lead_d < OBJECT_CLEAR_M),
        ("inattentive", not attentive),
        ("brake", brake),
        ("gas", gas),
        ("manual_resume", hold.resume_t is not None),
        ("manual_cancel", hold.cancel_t is not None),
      )
      hold.blocked = [why for why, bad in gates if bad]
      events.append({"ev": "would_go", "hold_s": round(t - hold.t0, 2), "after_armed_s": round(t - hold.armed_t, 2),
                     "blocked": hold.blocked, "nearest_track": _track(nearest), "nearest_moving_track": _track(moving),
                     "vision_lead_d": None if vision_lead_d is None else round(vision_lead_d, 1),
                     "actuate_flag": bool(actuate_flag), "sent": False})
    return events
