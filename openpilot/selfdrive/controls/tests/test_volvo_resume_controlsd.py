"""controlsd's V40 Resume glue, read from real cereal messages.

test_volvo_resume_shadow.py drives VolvoResumeShadow with plain values, so it cannot catch controlsd reading a
radarState field that no longer exists (LeadData.status was renamed to present). Here the inputs are real capnp
readers, as controlsd sees them on the car."""
from types import SimpleNamespace

import openpilot.cereal.messaging as messaging
from opendbc.car.structs import car
from openpilot.selfdrive.controls import controlsd
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.selfdrive.controls.lib.volvo_pullaway_shadow import StopSignGuard
from openpilot.selfdrive.controls.lib.volvo_resume_shadow import ResumeAssistFlag, VolvoResumeShadow

DT = 0.05


def path_and_driver(plan_stop=False, model_stop=False, face=True, distracted=False):
  """The E4 inputs controlsd reads at a Resume (handoff 0.62): the planner's and the model's stop, the driver's attention."""
  plan = messaging.new_message('longitudinalPlan')
  plan.longitudinalPlan.shouldStop = plan_stop
  model = messaging.new_message('modelV2')
  model.modelV2.action.shouldStop = model_stop
  dms = messaging.new_message('driverMonitoringState')
  dms.driverMonitoringState.visionPolicyState.faceDetected = face
  dms.driverMonitoringState.visionPolicyState.isDistracted = distracted
  return {'longitudinalPlan': plan.as_reader().longitudinalPlan, 'modelV2': model.as_reader().modelV2,
          'driverMonitoringState': dms.as_reader().driverMonitoringState}


class FakeSubMaster:
  def __init__(self, **path):
    self.seen = {'radarState': True}
    self.data = path_and_driver(**path)

  def __getitem__(self, key):
    return self.data[key]


def radar_state(d_rel, v_lead, present=True, radar=True, track=7):
  msg = messaging.new_message('radarState')
  lead = msg.radarState.leadOne
  lead.present = present
  lead.dRel = d_rel
  lead.vLead = v_lead
  lead.radar = radar
  lead.radarTrackId = track
  return msg.as_reader().radarState


def car_state(standstill, v_ego=0.):
  msg = messaging.new_message('carState')
  cs = msg.carState
  cs.standstill = standstill
  cs.cruiseState.enabled = True
  cs.vEgo = v_ego
  return msg.as_reader().carState


def run_stop(monkeypatch, tmp_path, radar=True, leaving_track=7, flag_on=False, **path):
  clock = SimpleNamespace(now=0.)
  monkeypatch.setattr(controlsd.time, 'monotonic', lambda: clock.now)
  logged = []
  monkeypatch.setattr(controlsd.cloudlog, 'info', logged.append)

  fake = SimpleNamespace(sm=FakeSubMaster(**path), volvo_resume_shadow=VolvoResumeShadow(),
                         volvo_resume_assist_flag=ResumeAssistFlag(str(tmp_path / 'off')), volvo_green_sign_guard=StopSignGuard())
  if flag_on:
    (tmp_path / 'on').touch()
    fake.volvo_resume_assist_flag = ResumeAssistFlag(str(tmp_path / 'on'))
  fake.resumes = 0

  # Held at a standstill behind a lead, the lead pulls away, then the car moves off
  steps = [(True, 4.0, 0.0)] * int(8.0 / DT)
  steps += [(True, 4.0 + 1.5 * i * DT, 1.5) for i in range(int(3.5 / DT))]
  steps += [(False, 12.0, 3.0)] * int(1.0 / DT)
  for i, (standstill, d_rel, v_lead) in enumerate(steps):
    clock.now = i * DT
    fake.sm.data['radarState'] = radar_state(d_rel, v_lead, radar=radar, track=7 if v_lead == 0. else leaving_track)
    CC = car.CarControl()
    fake.volvo_green_sign_guard.update(clock.now, 0., 'valid', [])  # the stop-sign detector running, no sign (E4 path gate)
    Controls.update_volvo_resume(fake, CC, car_state(standstill, 0. if standstill else 2.))
    fake.resumes += CC.cruiseControl.resume
    assert fake.volvo_resume_shadow is not None, "update_volvo_resume hit an exception and disabled the shadow"
  if flag_on:
    return fake.resumes, [m for m in logged if m.startswith("volvo_resume_shadow ")]
  return [m for m in logged if m.startswith("volvo_resume_shadow ")]


def test_real_radar_lead_keeps_shadow_running(monkeypatch, tmp_path):
  events = run_stop(monkeypatch, tmp_path)
  assert any('"lead_moved"' in e for e in events)
  assert all('"radar": true' in e and '"track": 7' in e for e in events)


def test_vision_only_lead_has_no_track(monkeypatch, tmp_path):
  events = run_stop(monkeypatch, tmp_path, radar=False)
  assert events
  assert all('"radar": false' in e and '"track": -1' in e for e in events)


def test_master_switch_off_stops_every_resume(monkeypatch, tmp_path):
  # RESUME_ASSIST_ENABLED False (as in 0.61) turns every Resume off again; the shadow still logs what it would have done
  monkeypatch.setattr(controlsd, 'RESUME_ASSIST_ENABLED', False)
  resumes, events = run_stop(monkeypatch, tmp_path, flag_on=True)
  assert any('"ev": "would_resume"' in e for e in events)
  assert resumes == 0


def test_e4_planner_or_model_stop_or_inattentive_driver_blocks(monkeypatch, tmp_path):
  # handoff 0.62: a red light / stop line ahead (planner or model stop) or a driver not watching: no Resume
  for path in ({"plan_stop": True}, {"model_stop": True}, {"distracted": True}, {"face": False}):
    resumes, events = run_stop(monkeypatch, tmp_path, flag_on=True, **path)
    assert resumes == 0 and any('"ev": "resume_blocked"' in e for e in events), path


def test_controlsd_passes_the_track_so_its_own_lead_still_resumes(monkeypatch, tmp_path):
  assert controlsd.RESUME_ASSIST_ENABLED is True  # handoff 0.62: on, with the E4 gates
  resumes, events = run_stop(monkeypatch, tmp_path, flag_on=True)
  assert any('"ev": "would_resume"' in e for e in events)
  assert resumes > 0


def test_controlsd_never_resumes_for_another_track(monkeypatch, tmp_path):
  # handoff 0.49 F1: the stopped lead is track 7, the car pulling away is track 8 (cross traffic)
  resumes, events = run_stop(monkeypatch, tmp_path, leaving_track=8, flag_on=True)
  assert any('"ev": "other_track_moved"' in e for e in events)
  assert not any('"ev": "would_resume"' in e for e in events)  # stop_end carries "would_resume": false
  assert resumes == 0


def test_e4_no_stop_sign_vision_blocks(monkeypatch, tmp_path):
  # fail-closed: without a valid stop-sign detector the path can't be shown clear (route 86 had it 'unavailable' all drive)
  monkeypatch.setattr(StopSignGuard, 'update', lambda self, *a, **k: None)
  resumes, events = run_stop(monkeypatch, tmp_path, flag_on=True)
  assert resumes == 0 and any('no_stop_sign_vision' in e for e in events)
