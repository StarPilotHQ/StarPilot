from openpilot.selfdrive.controls.lib.volvo_pullaway_shadow import (GO_DELAY_S, GREEN_S, LEAD_CLEAR_M, PLANNER_ARM_S, PLANNER_GO_S,
                                                                   VolvoPullawayShadow)

DT = 0.05


def step(holding=True, green=False, lead=False, lead_d=50., brake=False, gas=False, attentive=True, resume=False, acc=True,
         model=False, planner=False):
  return (holding, green, lead, lead_d, brake, gas, attentive, resume, acc, model, planner)


def run(steps):
  shadow = VolvoPullawayShadow()
  out = []
  for i, s in enumerate(steps):
    for ev in shadow.update(i * DT, *s[:-2], model_stop=s[-2], planner_stop=s[-1]):
      out.append((round(i * DT, 2), ev))
  return out, shadow


def n(seconds, **kw):
  return [step(**kw)] * int(round(seconds / DT))


def by(events, name):
  return [ev for _, ev in events if ev["ev"] == name]


def test_would_go_one_second_after_the_green_with_nothing_ahead():
  events, shadow = run(n(2.) + n(GREEN_S, green=True) + n(1., resume=True) + n(0.2, holding=False))
  (go,) = by(events, "would_go")
  assert abs(go["after_green_s"] - GO_DELAY_S) < DT + 1e-6 and go["hold_s"] > 2.
  assert not by(events, "no_go")
  (end,) = by(events, "hold_end")
  assert end["outcome"] == "driver_resume" and end["would_go_s"] is not None
  assert end["resume_after_would_go_s"] > 0 and end["resume_after_green_s"] > end["resume_after_would_go_s"]


def test_never_without_the_green():
  events, shadow = run(n(10.) + n(0.2, holding=False))
  assert not by(events, "would_go") and not by(events, "green") and not shadow.would_go
  assert by(events, "hold_end")[0]["outcome"] == "moved"


def test_a_near_lead_blocks_it_a_far_one_doesnt():
  events, _ = run(n(1.) + n(GREEN_S + 0.1, green=True, lead=True, lead_d=LEAD_CLEAR_M - 1))
  assert not by(events, "would_go") and by(events, "no_go")[0]["blocked"] == ["lead"]
  events, _ = run(n(1.) + n(GREEN_S, green=True, lead=True, lead_d=LEAD_CLEAR_M + 5))
  assert by(events, "would_go")


def test_blocked_by_a_pedal_or_an_inattentive_driver():
  for kw, why in (({"brake": True}, "brake"), ({"gas": True}, "gas"), ({"attentive": False}, "inattentive")):
    events, _ = run(n(1.) + n(0.5, green=True) + n(GREEN_S, green=True, **kw))
    assert not by(events, "would_go") and why in by(events, "no_go")[0]["blocked"], kw


def test_goes_late_once_the_block_clears_within_the_advisory():
  events, _ = run(n(1.) + n(1.5, green=True, attentive=False) + n(1., green=True))
  (go,) = by(events, "would_go")
  assert 1.5 <= go["after_green_s"] < GREEN_S


def test_not_after_the_driver_already_pressed_resume():
  events, _ = run(n(1.) + n(0.5, green=True) + n(0.1, green=True, resume=True) + n(GREEN_S, green=True))
  assert not by(events, "would_go") and "resume_pressed" in by(events, "no_go")[0]["blocked"]


def test_once_per_hold_and_reset_by_the_next():
  steps = n(1.) + n(GREEN_S, green=True) + n(1.) + n(0.2, holding=False) + n(1.) + n(GREEN_S, green=True) + n(0.2, holding=False)
  events, _ = run(steps)
  assert len(by(events, "would_go")) == 2 and len(by(events, "hold_end")) == 2


def test_acc_off_ends_the_hold():
  events, shadow = run(n(1.) + n(GREEN_S, green=True) + [step(holding=False, acc=False)])
  assert by(events, "hold_end")[0]["outcome"] == "acc_off" and not shadow.would_go


def _dms(face, distracted):
  from openpilot.cereal import log
  dms = log.DriverMonitoringState.new_message()
  dms.visionPolicyState.faceDetected = face
  dms.visionPolicyState.isDistracted = distracted
  return dms


def test_driver_attentive_reads_the_real_schema():
  # route 7b: controlsd read dms.isDistracted, which driverMonitoringState doesn't have, and the shadow disabled itself
  from openpilot.selfdrive.controls.lib.volvo_pullaway_shadow import driver_attentive
  assert driver_attentive(_dms(True, False))
  assert not driver_attentive(_dms(True, True))
  assert not driver_attentive(_dms(False, False))  # no face: isDistracted stays False, but that isn't attentive


def test_model_release_logged_even_when_the_driver_resumes_first():
  # route 7b hold 1: the model held its stop for the whole red, cleared 0.4 s before the driver's Resume, no advisory
  steps = n(19., model=True) + n(0.4) + n(0.5, resume=True) + [step(holding=False)]
  events, _ = run(steps)
  rel = by(events, "model_release")
  assert len(rel) == 1 and rel[0]["hold_s"] == 19.0 and not rel[0]["resume_before"] and not rel[0]["green_before"]
  end = by(events, "hold_end")[0]
  assert end["model_release_s"] == 19.0 and end["resume_after_model_release_s"] == 0.4 and end["green_s"] is None


def test_model_release_once_with_flickers_counted_and_green_timed_against_it():
  steps = n(2., model=True) + n(0.2) + n(0.1, model=True) + n(0.3) + n(1.0, green=True) + n(GREEN_S) + [step(holding=False)]
  events, _ = run(steps)
  assert len(by(events, "model_release")) == 1
  end = by(events, "hold_end")[0]
  assert end["model_flickers"] == 1 and end["green_after_model_release_s"] == 0.6


def test_no_model_release_without_a_model_stop_first():
  events, _ = run(n(2.) + [step(holding=False)])
  assert not by(events, "model_release") and by(events, "hold_end")[0]["model_release_s"] is None


# Route 7f (video-timed): the planner's stop cleared 0.13/0.14 s after the green, before the driver's Resume (+0.54/+0.45 s) and
# the model's raw stop (+1.01/+0.46 s)
def test_planner_release_then_would_go_before_the_drivers_resume():
  stop = {"planner": True, "model": True}
  events, _ = run(n(0.1) + n(0.1, model=True) + n(3., **stop) + n(0.4, model=True) + n(0.1, model=True, resume=True) +
                  n(0.6) + n(0.2, holding=False))
  (rel,) = by(events, "planner_release")
  assert abs(rel["hold_s"] - 3.2) < DT + 1e-6 and not rel["resume_before"] and not rel["model_released_before"]
  (go,) = by(events, "planner_would_go")
  assert abs(go["after_planner_release_s"] - PLANNER_GO_S) < DT + 1e-6 and go["blocked"] == []
  (model,) = by(events, "model_release")
  (end,) = by(events, "hold_end")
  assert end["planner_release_s"] == rel["hold_s"] and end["planner_would_go_s"] == go["hold_s"]
  assert end["resume_after_planner_would_go_s"] > 0  # it would have gone before the driver
  assert end["model_release_after_planner_release_s"] > 0.4 and end["planner_flickers"] == 0 and end["planner_blips"] == 0


def test_sets_blip_at_the_start_of_a_hold_is_not_a_release():
  # 7f at 163.84/447.34 s: the planner's stop dropped for ~0.1 s as Set engaged the hold
  events, _ = run(n(0.1, planner=True) + n(0.1) + n(PLANNER_ARM_S + 1., planner=True) + n(0.5) + n(0.1, holding=False))
  (rel,) = by(events, "planner_release")
  assert rel["hold_s"] > PLANNER_ARM_S + 1.
  (end,) = by(events, "hold_end")
  assert end["planner_blips"] == 1


def test_planner_would_go_waits_for_a_steady_clear_and_counts_re_latches():
  # a clear shorter than PLANNER_GO_S isn't a would_go; 7f event 3 set it again at +1.74 s, after the would_go
  events, _ = run(n(1., planner=True) + n(0.1) + n(0.3, planner=True) + n(0.5) + n(0.3, planner=True) + n(0.3) +
                  n(0.1, holding=False))
  (rel,) = by(events, "planner_release")
  (go,) = by(events, "planner_would_go")
  assert go["after_planner_release_s"] >= 0.4 + PLANNER_GO_S - 1e-6  # not the first 0.1 s clear
  (end,) = by(events, "hold_end")
  assert end["planner_flickers"] == 2


def test_no_planner_release_in_a_queued_hold():
  # 7f 90-136 s: a queue ahead, the planner kept its stop through the green until the driver's gas
  events, _ = run(n(10., planner=True, lead=True, lead_d=18.) + n(0.1, gas=True, planner=True) + n(0.1, holding=False, gas=True))
  assert not by(events, "planner_release") and not by(events, "planner_would_go")
  (end,) = by(events, "hold_end")
  assert end["planner_release_s"] is None and end["outcome"] == "driver_gas"
