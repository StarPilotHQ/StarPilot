import json

from openpilot.selfdrive.controls.lib.volvo_stop_sign_shadow import (ARM_DELAY_S, OBJECT_CLEAR_M, SIGN_MAX_AGE_S, STATUS_MAX_AGE_S,
                                                                     StatusFile, StopSign2sShadow)

DT = 0.05
PREP = {"state": "prep", "window": True, "hold": True, "stopbit": True, "flag_b": False, "calm": True, "cam_target": False}
IDLE = {**PREP, "state": "idle", "window": False}
# route 7f at 304-308 s: the stop-sign hold at the line, the nearest radar track 19.5 m away (parked, still)
FAR_TRACKS = [(17.9, 7.7, -0.1), (21.3, -8.3, 0.0)]
# route 7f at 195.1 s / 77 at 496 s: a car crossing in front, radar only (low model probability)
CROSSING = (5.8, 2.5, -8.0)


def frame(**kw):
  f = {"holding": True, "acc_enabled": True, "status": PREP, "sign_age_s": 8.0, "sign_dist_m": 13.0, "cem_stop_recent": True,
       "tracks": FAR_TRACKS, "vision_lead_d": None, "attentive": True, "brake": False, "gas": False, "resume_pressed": False,
       "cancel_pressed": False, "actuate_flag": False}
  f.update(kw)
  return f


def run(frames):
  shadow, out = StopSign2sShadow(), []
  for i, f in enumerate(frames):
    for ev in shadow.update(i * DT, **f):
      out.append((round(i * DT, 2), ev))
  return out


def n(seconds, **kw):
  return [frame(**kw)] * int(round(seconds / DT))


def by(events, name):
  return [ev for _, ev in events if ev["ev"] == name]


def test_would_go_two_seconds_after_the_stop_sign_hold_arms():
  # the hold latched at the line, the window armed (PREP): the timer runs from there
  events = run(n(1.0, status=IDLE) + n(ARM_DELAY_S + 0.5) + n(0.1, holding=False, gas=True))
  ((t_armed, armed),) = [(t, ev) for t, ev in events if ev["ev"] == "armed"]
  ((t_go, go),) = [(t, ev) for t, ev in events if ev["ev"] == "would_go"]
  assert abs(t_go - t_armed - ARM_DELAY_S) < DT + 1e-6 and go["blocked"] == []
  assert go["sent"] is False and go["actuate_flag"] is False and go["nearest_track"]["dist"] > OBJECT_CLEAR_M
  assert armed["cem_stop_on_approach"] and armed["sign_dist_m"] == 13.0
  (end,) = by(events, "hold_end")
  assert end["armed"] and end["would_go_after_armed_s"] is not None and end["would_go_blocked"] == []


def test_no_would_go_before_the_timer():
  events = run(n(1.0, status=IDLE) + n(ARM_DELAY_S - 0.2) + n(0.1, holding=False, gas=True))
  assert by(events, "armed") and not by(events, "would_go")
  (end,) = by(events, "hold_end")
  assert end["would_go_after_armed_s"] is None and end["gas_after_armed_s"] is not None


def test_a_crossing_radar_track_blocks_it():
  events = run(n(1.0, status=IDLE) + n(ARM_DELAY_S - 0.5) + n(1.0, tracks=FAR_TRACKS + [CROSSING]))
  (go,) = by(events, "would_go")
  assert "radar_object_15m" in go["blocked"]
  assert go["nearest_track"]["d"] == 5.8 and go["nearest_moving_track"]["v"] == -8.0


def test_a_vision_object_blocks_it():
  (go,) = by(run(n(1.0, status=IDLE) + n(ARM_DELAY_S + 0.2, vision_lead_d=9.0)), "would_go")
  assert go["blocked"] == ["vision_object_15m"]


def test_a_stuck_flag_b_never_arms():
  # route 7f at 447-468 s: the camera kept ACC_BrakeRequest_B all hold, so the car side never opened the window
  stuck = {**IDLE, "flag_b": True, "calm": False}
  events = run(n(10.0, status=stuck) + n(0.1, holding=False, gas=True))
  assert not by(events, "armed") and not by(events, "would_go") and not by(events, "hold_end")


def test_flag_b_after_the_arm_blocks_it():
  late = {**PREP, "flag_b": True, "calm": False}
  (go,) = by(run(n(1.0, status=IDLE) + n(1.0) + n(1.5, status=late)), "would_go")
  assert {"camera_flag_b", "camera_not_calm"} <= set(go["blocked"])


def test_every_other_gate_is_logged_not_suppressed():
  target = {**PREP, "cam_target": True}
  frames = (n(1.0, status=IDLE) + n(0.2) + n(0.1, resume_pressed=True) + n(0.1, cancel_pressed=True) +
            n(ARM_DELAY_S, status=target, attentive=False, brake=True, gas=True))
  (go,) = by(run(frames), "would_go")
  assert set(go["blocked"]) == {"camera_target", "inattentive", "brake", "gas", "manual_resume", "manual_cancel"}


def test_red_light_holds_are_skipped():
  # route 7f at 166-201 / 447-468 s: red lights, no stop sign seen on the approach (cem_stop was on)
  for age, dist in ((None, None), (SIGN_MAX_AGE_S + 5., 13.), (8., 120.)):
    events = run(n(1.0, status=IDLE) + n(4.0, sign_age_s=age, sign_dist_m=dist) + n(0.1, holding=False, gas=True))
    (skip,) = by(events, "skip")
    assert skip["why"] == "no stop sign on the approach" and skip["cem_stop_on_approach"]
    assert not by(events, "armed") and not by(events, "would_go")
    assert not by(events, "hold_end")[0]["armed"]


def test_never_in_ops_own_hold():
  # OP's stop: no window (the car side keeps the window out of OP's own hold; its early Cancel drops the hold)
  events = run(n(5.0, status=IDLE) + n(0.1, holding=False))
  assert events == []


def test_a_stale_car_status_never_arms_and_blocks_a_would_go():
  assert not run(n(5.0, status=None))
  (go,) = by(run(n(1.0, status=IDLE) + n(1.0) + n(1.5, status=None)), "would_go")
  assert go["blocked"] == ["car_status_stale"]


def test_status_file(tmp_path):
  path = tmp_path / "volvo_c1_pa_status"
  status = StatusFile(str(path))
  assert status.read(100.) is None  # none yet
  path.write_text(json.dumps({**PREP, "t": 100.0}))
  assert status.read(100.5)["state"] == "prep"
  assert status.read(100. + STATUS_MAX_AGE_S + 0.1) is None  # a crashed card's
  path.write_text("{half")
  assert status.read(100.5) is None
  path.unlink()
  assert status.read(100.5) is None
