# Handoff 0.62 (0.51 E4): Resume Assist's shadow gates. The baseline must be a real car queued right in front (< 15 m, in lane,
# the same radar track that was the lead when the hold began); a Resume is due only while that track is still in view and
# leaving, with the driver attentive and no stop ahead. Routes 9a/9b/9d (crossing traffic at red lights) never fire.
from openpilot.selfdrive.controls.lib.volvo_resume_shadow import BASELINE_MAX_D, NO_TRACK, VolvoResumeShadow

DT = 0.05
Q = 7  # the car queued in front


def run(steps):
  """steps: dicts with d, v (lead), track, y, lead (present), att, block, held (default True)."""
  sh, out, requested = VolvoResumeShadow(), [], []
  for i, s in enumerate(steps):
    lead = s.get("lead", True)
    for ev in sh.update(i * DT, s.get("held", True), True, lead, s.get("d", 4.), s.get("v", 0.), False, 0., False,
                        s.get("track", Q) if lead else NO_TRACK, y_rel=s.get("y", 0.), attentive=s.get("att", True),
                        path_block=s.get("block")):
      out.append(ev)
    requested.append(sh.resume_requested)
  return out, any(requested)


def hold(seconds, **kw):
  return [dict(kw)] * int(seconds / DT)


def leave(seconds, d0=4., speed=1.5, **kw):
  return [dict(d=d0 + speed * i * DT, v=speed, **kw) for i in range(int(seconds / DT))]


def kinds(events):
  return [e["ev"] for e in events]


def test_queue_departure_fires():
  ev, req = run(hold(3.) + leave(2.))
  assert kinds(ev)[:3] == ["baseline", "lead_moved", "would_resume"] and req


def test_9d_crossing_car_23m_out_is_too_far():
  # route 9d 242.90: track 4891, a crossing car 23.3 m into the intersection read as the stopped lead
  ev, req = run(hold(3., d=23.3) + leave(2., d0=23.3, speed=1.9))
  assert kinds(ev) == ["baseline_rejected"] and ev[0]["why"] == "too_far" and not req
  ev, req = run(hold(3., d=BASELINE_MAX_D - 0.1) + leave(2., d0=BASELINE_MAX_D - 0.1))
  assert "would_resume" in kinds(ev) and req


def test_a_car_that_was_not_the_lead_when_the_hold_began_is_never_the_baseline():
  # 9a/9b/9d: no radar lead at the hold start, then a crossing car appears in front (a new track)
  ev, req = run(hold(0.5, lead=False) + hold(2.5, track=42) + leave(2., track=42))
  assert kinds(ev) == ["baseline_rejected"] and ev[0]["why"] == "not_tracked_into_the_stop" and not req
  ev, req = run(hold(0.5, track=41) + hold(2.5, track=42) + leave(2., track=42))  # another track at the start
  assert ev[0]["why"] == "not_tracked_into_the_stop" and not req


def test_not_in_our_lane():
  ev, req = run(hold(3., y=1.2) + leave(2., y=1.2))
  assert ev[0]["why"] == "not_in_lane" and not req


def test_vision_only_lead_is_never_a_baseline():
  ev, req = run(hold(3., track=NO_TRACK) + leave(2., track=NO_TRACK))
  assert ev[0]["why"] == "no_radar_track" and not req


def test_a_vanished_lead_is_never_a_departure():
  # the same track pulls away, then drops out of view before the stock grace is over: no Resume (9b's target-dropout case)
  ev, req = run(hold(3.) + leave(0.8) + hold(2., lead=False))  # moved at ~0.5 s, gone before the 0.4 s grace
  assert "lead_moved" in kinds(ev) and "would_resume" not in kinds(ev) and not req
  assert any(e["ev"] == "resume_blocked" and e["blocked"] == ["lead_lost"] for e in ev)


def test_driver_not_attentive_waits():
  ev, req = run(hold(3.) + leave(1.2, att=False) + leave(1.0, d0=5.8, att=True))
  assert any(e["ev"] == "resume_blocked" and e["blocked"] == ["driver"] for e in ev)
  assert kinds(ev)[-1] == "would_resume" and req  # fires once attentive, the car still pulling away


def test_red_light_or_stop_sign_holds_it():
  for block in ("planner_stop", "model_stop", "stop_sign"):
    ev, req = run(hold(3.) + leave(2., block=block))
    assert any(e["ev"] == "resume_blocked" and e["blocked"] == [block] for e in ev) and not req, block


def test_one_verdict_per_stop():
  # a rejected stop never takes a later car as its baseline
  ev, req = run(hold(3., d=20.) + hold(2., d=5.) + leave(2.))
  assert kinds(ev) == ["baseline_rejected"] and not req
