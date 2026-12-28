"""Green-light virtual Resume, controlsd's half (C1_GREEN_RESUME_FLAG, handoff §0.25): the pull-away shadow's planner_would_go
with nothing blocking it and no lead at all becomes Resume Assist's Resume request, marked in C1_GREEN_RESUME_FILE. The car
side's PREP-only gate is in opendbc's test_c1_green_resume.py."""
from types import SimpleNamespace

import pytest

from opendbc.car.volvo.values import CarControllerParams as CCP
from openpilot.selfdrive.controls.lib.volvo_pullaway_shadow import (GREEN_SIGN_CLEAR_M, GREEN_SIGN_MIN_CONF,
                                                                   GREEN_VISION_MAX_AGE_S, PLANNER_ARM_S,
                                                                   PLANNER_GO_S, GreenResumeFile, StopSignGuard,
                                                                   VolvoPullawayShadow)

DT = 0.05


class Drive:
  """A stock hold: the planner's stop set PLANNER_ARM_S+, then clear (the green), as route 7f."""
  def __init__(self):
    self.shadow = VolvoPullawayShadow()
    self.t = 0.
    self.events = []
    self.requests = []  # (t, request)

  def tick(self, holding=True, planner=False, lead=False, lead_d=50., brake=False, gas=False, attentive=True, resume=False,
           stop_sign=None, model_stop=False):
    self.events += self.shadow.update(self.t, holding, False, lead, lead_d, brake, gas, attentive, resume, True,
                                      planner_stop=planner, model_stop=model_stop)
    go, events = self.shadow.green_resume(self.t, lead, brake, gas, attentive, stop_sign)
    self.events += events
    self.requests.append((round(self.t, 2), go))
    self.t += DT
    return go

  def run(self, seconds, **kw):
    return [self.tick(**kw) for _ in range(int(round(seconds / DT)))]

  def to_would_go(self, **kw):
    self.run(0.2)
    self.run(PLANNER_ARM_S + 0.5, planner=True)
    self.run(PLANNER_GO_S + DT, **kw)

  def by(self, name):
    return [ev for ev in self.events if ev["ev"] == name]


def test_planner_would_go_with_nothing_blocking_requests_resume():
  d = Drive()
  d.to_would_go()
  (go,) = d.by("planner_would_go")
  assert go["blocked"] == [] and not go["lead"]
  assert d.requests[-1][1]
  (start,) = d.by("green_resume")
  assert start["after_planner_would_go_s"] == 0.
  assert all(d.run(1.0))  # held until the hold ends
  d.run(0.1, holding=False)
  assert not d.requests[-1][1]


def test_never_before_planner_would_go():
  d = Drive()
  d.run(0.2)
  d.run(2.0, planner=True)
  d.run(PLANNER_GO_S - DT)  # cleared, not yet for PLANNER_GO_S
  assert not any(go for _, go in d.requests)


@pytest.mark.parametrize("kw", [{"lead": True, "lead_d": 40.}, {"lead": True, "lead_d": 8.}, {"brake": True}, {"gas": True},
                                {"attentive": False}])
def test_blocked_or_any_lead_at_planner_would_go_never_requests(kw):
  # blocked != [] (a pedal, a near lead, inattentive) or a lead at any distance (the shadow's 15 m block lets 40 m through)
  d = Drive()
  d.to_would_go(**kw)
  d.run(2.0)  # cleared again afterwards: still nothing for this hold
  assert not any(go for _, go in d.requests)
  assert not d.by("green_resume")


@pytest.mark.parametrize("kw,why", [({"lead": True}, "lead"), ({"brake": True}, "brake"), ({"planner": True}, "planner_stop"),
                                    ({"resume": True}, "resume_pressed"), ({"stop_sign": "stop_sign"}, "stop_sign")])
def test_a_block_after_the_start_ends_it_for_the_hold(kw, why):
  d = Drive()
  d.to_would_go()
  assert d.requests[-1][1]
  d.tick(**kw)
  assert not d.requests[-1][1]
  (off,) = d.by("green_resume_off")
  assert why in off["blocked"] and off["sent_before"]
  assert not any(d.run(1.0))  # stays off


def test_a_stop_sign_blocks_it():
  d = Drive()
  d.to_would_go(stop_sign="stop_sign")
  assert not any(go for _, go in d.requests)


def test_stop_sign_guard_fails_closed():
  g = StopSignGuard()
  assert g.blocks(0.) == "no_stop_sign_vision"  # nothing heard yet
  g.update(0., 0., 'unavailable')  # route 86's producer
  assert g.blocks(0.) == "no_stop_sign_vision"
  g.update(0.1, 0., 'valid', [0.3])
  assert g.blocks(0.1) is None
  assert g.blocks(0.1 + GREEN_VISION_MAX_AGE_S + 0.1) == "no_stop_sign_vision"  # the detector went quiet


def test_stop_sign_guard_blocks_until_driven_past():
  g = StopSignGuard()
  t = 0.
  g.update(t, 10., 'valid', [0.75])  # a sign at or above GREEN_SIGN_MIN_CONF counts
  for _ in range(int(GREEN_SIGN_CLEAR_M / 10. / 0.05) - 2):  # 10 m/s: the sign is still within GREEN_SIGN_CLEAR_M
    t += 0.05
    g.update(t, 10., 'valid', [])
  assert g.blocks(t) == "stop_sign"
  for _ in range(int(1. / 0.05)):  # held at the line: no distance, no time limit
    t += 0.05
    g.update(t, 0., 'valid', [])
  assert g.blocks(t) == "stop_sign"
  for _ in range(10):
    t += 0.05
    g.update(t, 10., 'valid', [])
  assert g.blocks(t) is None


@pytest.mark.parametrize("conf", [0.62, 0.69])
def test_red_light_false_sign_does_not_block(conf):
  # route 9b at 108.1 s: 0.62 on a red signal head + tail lights at a signalised red (handoff 0.49 F2)
  g = StopSignGuard()
  g.update(0., 0., 'valid', [conf])
  assert g.blocks(0.) is None


def test_a_sure_sign_still_blocks_and_vision_still_fails_closed():
  g = StopSignGuard()
  g.update(0., 0., 'valid', [GREEN_SIGN_MIN_CONF])
  assert GREEN_SIGN_MIN_CONF == 0.7 and g.blocks(0.) == "stop_sign"
  g = StopSignGuard()
  g.update(0., 0., 'invalid', [0.62])
  assert g.blocks(0.) == "no_stop_sign_vision"


def test_green_resume_file_is_its_own_and_atomic(tmp_path):
  assert CCP.C1_GREEN_RESUME_FLAG == "/data/volvo_c1_green_resume"
  assert CCP.C1_GREEN_RESUME_FLAG != CCP.C1_OP_PULLAWAY_FLAG
  from openpilot.selfdrive.controls.lib.volvo_resume_shadow import RESUME_ASSIST_FLAG
  assert CCP.C1_GREEN_RESUME_FLAG != RESUME_ASSIST_FLAG
  f = GreenResumeFile(str(tmp_path / "green"))
  assert f.mark(12.3456)
  assert (tmp_path / "green").read_text() == "12.346" and not (tmp_path / "green.tmp").exists()
  assert not GreenResumeFile(str(tmp_path / "missing" / "green")).mark(1.)


# controlsd's glue (real capnp readers). controlsd doesn't import on a dev Mac without msgq: then only on the device
try:
  import openpilot.cereal.messaging as messaging
  from opendbc.car.structs import car
  from openpilot.selfdrive.controls import controlsd
  from openpilot.selfdrive.controls.controlsd import Controls
  from openpilot.selfdrive.controls.lib.volvo_resume_shadow import ResumeAssistFlag
except Exception:
  controlsd = None
needs_controlsd = pytest.mark.skipif(controlsd is None, reason="controlsd doesn't import here (msgq)")


class FakeSubMaster:
  def __init__(self):
    self.seen = {'radarState': True}
    self.updated = {'slcVisionObservation': True}
    self.data = {}

  def __getitem__(self, key):
    return self.data[key]


def glue(monkeypatch, tmp_path, flag_on, lead=False, sign_conf=None, lead_req=False):
  clock = SimpleNamespace(now=0.)
  monkeypatch.setattr(controlsd.time, 'monotonic', lambda: clock.now)
  flag = tmp_path / 'volvo_c1_green_resume'
  if flag_on:
    flag.touch()
  fake = SimpleNamespace(sm=FakeSubMaster(), volvo_pullaway_shadow=VolvoPullawayShadow(),
                         volvo_green_resume_flag=ResumeAssistFlag(str(flag)),
                         volvo_green_resume_file=GreenResumeFile(str(tmp_path / 'green_file')),
                         volvo_green_sign_guard=StopSignGuard())
  msg = messaging.new_message('radarState')
  msg.radarState.leadOne.present = lead
  msg.radarState.leadOne.dRel = 30.
  fake.sm.data['radarState'] = msg.as_reader().radarState
  slc = messaging.new_message('slcVisionObservation')
  slc.slcVisionObservation.vision.stopSigns.status = 'valid'
  if sign_conf is not None:
    det = slc.slcVisionObservation.vision.stopSigns.init('detections', 1)
    det[0].confidence = sign_conf
  fake.sm.data['slcVisionObservation'] = slc.as_reader().slcVisionObservation
  dms = messaging.new_message('driverMonitoringState')
  dms.driverMonitoringState.visionPolicyState.faceDetected = True
  fake.sm.data['driverMonitoringState'] = dms.as_reader().driverMonitoringState
  cs = messaging.new_message('carState')
  cs.carState.standstill = True
  cs.carState.cruiseState.enabled = True
  CS = cs.as_reader().carState
  out = []
  for i in range(int(2.0 / DT)):
    clock.now = i * DT
    planner = 0.2 <= clock.now < 0.2 + PLANNER_ARM_S + 0.5
    fake.volvo_pullaway_shadow.update(clock.now, True, False, lead, 30., False, False, True, False, True, planner_stop=planner)
    CC = car.CarControl()
    CC.cruiseControl.resume = lead_req
    Controls.update_volvo_stop_sign_guard(fake, CS)  # controlsd feeds the guard first, every cycle (handoff 0.62)
    Controls.update_volvo_green_resume(fake, CC, CS)
    out.append(CC.cruiseControl.resume)
  return out, tmp_path / 'green_file'


@needs_controlsd
def test_controlsd_toggle_off_requests_nothing(monkeypatch, tmp_path):
  out, marker = glue(monkeypatch, tmp_path, flag_on=False)
  assert not any(out) and not marker.exists()


@needs_controlsd
def test_controlsd_toggle_on_marks_then_requests(monkeypatch, tmp_path):
  out, marker = glue(monkeypatch, tmp_path, flag_on=True)
  assert any(out) and marker.exists()


@needs_controlsd
@pytest.mark.parametrize("kw", [{"lead": True}, {"sign_conf": 0.9}])
def test_controlsd_lead_or_stop_sign_requests_nothing(monkeypatch, tmp_path, kw):
  out, marker = glue(monkeypatch, tmp_path, flag_on=True, **kw)
  assert not any(out) and not marker.exists()


@needs_controlsd
def test_controlsd_never_marks_resume_assists_own_request(monkeypatch, tmp_path):
  out, marker = glue(monkeypatch, tmp_path, flag_on=True, lead_req=True)
  assert all(out) and not marker.exists()  # Resume Assist's: the car side keeps it out of PREP as before


def test_model_stop_blocks_and_revokes_automatic_resume():
  drive = Drive()
  drive.to_would_go(model_stop=True)
  assert not any(go for _, go in drive.requests)
  assert not drive.tick()

  drive = Drive()
  drive.to_would_go()
  assert drive.requests[-1][1]
  assert not drive.tick(model_stop=True)
  assert not drive.tick()
