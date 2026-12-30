from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import patch
import pytest

from openpilot.starpilot.longitudinal.lead_takeoff import Frame, Lead, LeadTakeoff, project
from openpilot.starpilot.longitudinal.enhanced_stop import StopPlan

NOW = 100_000_000_000
DRIVE = NOW - 10_000_000_000


def frame(tick=0, **changes):
  now = NOW + tick * 50_000_000
  lead = Lead(0, 7, True, .99, 4.5, .4, .25, 0.)
  return replace(Frame(now, now - 5_000_000, DRIVE, True, True, 0., 0., 0., 1., 1.45, (lead,)), **changes)


def test_confirmed_departure_releases_stopped_plan_in_normal_acc():
  policy = LeadTakeoff()
  for tick in range(7):
    assert policy.step(True, frame(tick), 0., True) == (0., True)
  assert policy.step(True, frame(7), 0., True) == (.35, False)


def test_departing_lead_breakaway_holds_profile_ceiling_only_while_stationary():
  departing = replace(frame().leads[0], distance=5., speed=1., acceleration=.5)
  assert LeadTakeoff().step(True, frame(leads=(departing,), acceleration_max=2.), .2, False) == (2., False)
  assert LeadTakeoff().step(True, frame(leads=(departing,), acceleration_max=1.2), .2, False) == (1.2, False)
  rolling = LeadTakeoff().step(True, frame(leads=(departing,), acceleration_max=2., standstill=False, speed=.3), .2, False)
  assert rolling[0] < 1. and rolling[1] is False
  close = replace(departing, distance=3.6)
  assert LeadTakeoff().step(True, frame(leads=(close,), acceleration_max=2., model_accel=.2), .2, False)[0] < 1.
  braking = replace(departing, acceleration=-.5)
  assert LeadTakeoff().step(True, frame(leads=(braking,), acceleration_max=2.), .2, False) == (.2, False)
  assert LeadTakeoff().step(True, frame(leads=(departing,), acceleration_max=2., blocked=True), 0., True) == (0., True)


def test_creep_confirmation_and_profile_cap_remain_effective():
  policy = LeadTakeoff()
  lead = replace(frame().leads[0], distance=6., speed=.3, acceleration=.1)
  for tick in range(6):
    assert policy.step(True, frame(tick, leads=(lead,)), 0., True) == (0., True)
  assert policy.step(True, frame(6, leads=(lead,), acceleration_max=.15), 0., True) == (.15, False)
  policy.reset()
  for tick in range(7):
    result = policy.step(True, frame(tick, leads=(lead,), acceleration_max=.05), 0., True)
  assert result == (.05, True)


@pytest.mark.parametrize('changes', [{'mpc_accel': -.001}, {'blocked': True}, {'eligible': False},
                                   {'speed': 2.01}, {'drive_id': 0}, {'acceleration_max': 0.},
                                   {'model_ns': NOW-150_000_001}])
def test_native_braking_and_unavailable_or_stopping_context_never_release(changes):
  policy = LeadTakeoff()
  for tick in range(10):
    assert policy.step(True, frame(tick, **changes), -.2, True) == (-.2, True)


def test_track_replacement_stale_gap_and_toggle_off_clear_confirmation():
  policy = LeadTakeoff()
  for tick in range(7):
    policy.step(True, frame(tick), 0., True)
  changed = replace(frame(7).leads[0], track_id=8)
  assert policy.step(True, frame(7, leads=(changed,)), 0., True) == (0., True)
  assert policy.step(False, frame(8), 0., True) == (0., True)
  for tick in range(9, 15):
    assert policy.step(True, frame(tick), 0., True) == (0., True)
  assert policy.step(True, frame(20), 0., True) == (0., True)


def test_stopped_lead_conflict_and_acceleration_cap_cancel_departure():
  policy = LeadTakeoff()
  stopped = replace(frame().leads[0], slot=1, track_id=12, distance=5., speed=0., acceleration=0.)
  for tick in range(10):
    assert policy.step(True, frame(tick, leads=frame().leads+(stopped,)), 0., True) == (0., True)


def test_default_off_is_exact_numeric_and_state_path():
  policy = LeadTakeoff()
  for tick in range(20):
    target = float.fromhex('-0x1.23456789abcdep-4')
    result = policy.step(False, frame(tick), target, True)
    assert result[0] is target and result[1] is True
    assert vars(policy) == vars(LeadTakeoff())


@pytest.mark.parametrize('family', ['hyundai', 'honda', 'toyota'])
@pytest.mark.parametrize('selected_cap', [None, .2, 1.2, 2.])
def test_native_planner_stopped_release_and_off_trajectory_equivalence(selected_cap, family):
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR
  from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  from openpilot.starpilot.longitudinal.profile_runtime import SelectedProfileTuning
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame
  if family == 'hyundai':
    cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
  elif family == 'honda':
    from opendbc.car.honda.interface import CarInterface as Honda
    from opendbc.car.honda.values import CAR as HondaCar
    cp = Honda.get_non_essential_params(HondaCar.HONDA_CIVIC)
  else:
    from opendbc.car.toyota.interface import CarInterface as Toyota
    from opendbc.car.toyota.values import CAR as ToyotaCar
    cp = Toyota.get_non_essential_params(ToyotaCar.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  native, off, enabled = (LongitudinalPlanner(cp) for _ in range(3))
  released = False
  for tick in range(12):
    now = NOW + tick * 50_000_000
    sm = NativeFrame()
    sm.logMonoTime = dict.fromkeys(sm, now-5_000_000)
    sm.recv_time = dict.fromkeys(sm, (now-5_000_000)/1e9)
    sm['carState'].vEgo = 0.
    sm['carState'].standstill = True
    sm['selfdriveState'].experimentalMode = False
    sm['modelV2'].action.shouldStop = True
    sm['modelV2'].action.desiredAcceleration = .2
    lead = sm['radarState'].leadOne
    lead.present, lead.radar, lead.radarTrackId = True, True, 7
    lead.dRel, lead.vLead, lead.vLeadK, lead.vRel, lead.aLeadK = 7., 1., 1., 1., .3
    lead.yRel, lead.modelProb = 0., .99
    sm['radarState'].leadTwo.present = False
    def stop(follow, source=sm):
      return StopPlan(model_ns=source.logMonoTime['modelV2'], takeoff_light_observed=True)
    native.update(sm, now_ns=now, force_stop_provider=stop)
    off.update(sm, now_ns=now, force_stop_provider=stop, faster_lead_takeoff=False, takeoff_drive_id=DRIVE)
    enabled.update(sm, now_ns=now, force_stop_provider=stop, faster_lead_takeoff=True, takeoff_drive_id=DRIVE,
                   selected_profiles=SelectedProfileTuning(acceleration_max=selected_cap) if selected_cap is not None else None)
    assert native.output_a_target == off.output_a_target
    assert native.output_should_stop == off.output_should_stop
    assert (native.a_desired_trajectory == off.a_desired_trajectory).all()
    assert enabled.last_profile is None
    if selected_cap is not None:
      assert enabled.output_a_target <= selected_cap
    if (native.output_should_stop and not enabled.output_should_stop and
        enabled.output_a_target > native.output_a_target and
        enabled.output_a_target >= (.35 if selected_cap is None else min(.35, selected_cap) if family == 'toyota' else selected_cap)):
      released = True
  assert released  # Old partial port cannot release a stopped normal-ACC plan.


def test_force_stops_off_still_exposes_current_red_light_and_never_owns_control(tmp_path):
  from openpilot.common.params import Params
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
  from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import Frame as StopFrame, DRIVE as STOP_DRIVE
  params = Params(str(tmp_path))
  params.put_bool('ForceStops', False, block=True)
  cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  owner = EnhancedStopRuntime(params)
  for tick in range(40):
    sm = StopFrame(tick)
    plan = owner.sample(sm, cp, now_ns=sm.stamp+1_000_000, now_boot_ns=sm.stamp+2_001_000_000,
                        drive_id=STOP_DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=True)
  assert plan.takeoff_light_observed and plan.takeoff_light
  assert not plan.forcing and not plan.should_stop and plan.obstacle_m is None and plan.speed_ceiling_mps is None
  assert not owner.policy.forcing
  from pathlib import Path
  assert Path(params.get_param_path('ForceStops')).read_bytes() == b'0'
  owner = EnhancedStopRuntime(params)
  with patch.object(owner.light, 'step') as detect:
    for tick in range(2):
      sm = StopFrame(tick)
      assert owner.sample(sm, cp, now_ns=sm.stamp+1_000_000, now_boot_ns=sm.stamp+2_001_000_000,
                          drive_id=STOP_DRIVE, follow_seconds=1.45, traffic_mode=False) == StopPlan()
    detect.assert_not_called()


def test_projection_red_light_missing_observation_and_offcenter_conflict_veto():
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame
  sm = NativeFrame()
  sm.recv_time = dict.fromkeys(sm, (NOW-5_000_000)/1e9)
  sm['carState'].vEgo, sm['carState'].standstill = 0., True
  cp = NS(openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, notCar=False)
  args = {'now_ns': NOW, 'drive_id': DRIVE, 'acceleration_max': 1., 'mpc_accel': 0., 'follow_seconds': 1.45}
  for plan in (StopPlan(), StopPlan(model_ns=NOW-5_000_000, takeoff_light_observed=True, takeoff_light=True),
               StopPlan(model_ns=NOW-10_000_000, takeoff_light_observed=True)):
    observed = project(sm, cp, stop_plan=plan, **args)
    assert observed is None or observed.blocked


@pytest.mark.parametrize('raw', [None, b'0', b'1', b'2', b'true', b'1\n', b'1'*17])
def test_saved_takeoff_default_off_corruption_and_safe_mode_never_rewrite(tmp_path, raw):
  from openpilot.starpilot.longitudinal.lead_takeoff_preferences import TakeoffPreferences
  params = NS(get_param_path=lambda key: str(tmp_path/key))
  path = tmp_path/'FasterLeadTakeoff'
  if raw is not None:
    path.write_bytes(raw)
  host = TakeoffPreferences(params)
  assert host.sample(NOW) == (raw == b'1')
  assert (path.read_bytes() if path.exists() else None) == raw
  (tmp_path/'SafeMode').write_bytes(b'1')
  assert host.sample(NOW+1_000_000_000) is False
  assert (path.read_bytes() if path.exists() else None) == raw


def test_takeoff_light_carrier_rejects_corrupt_stop_preferences(tmp_path):
  from pathlib import Path
  from openpilot.common.params import Params
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
  from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import Frame as StopFrame, DRIVE as STOP_DRIVE
  params = Params(str(tmp_path))
  path = Path(params.get_param_path('ConditionalModeConfig'))
  path.write_bytes(b'{')
  cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  owner = EnhancedStopRuntime(params)
  for tick in range(40):
    sm = StopFrame(tick)
    assert owner.sample(sm, cp, now_ns=sm.stamp+1_000_000, now_boot_ns=sm.stamp+2_001_000_000,
                        drive_id=STOP_DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=True) == StopPlan()
  assert path.read_bytes() == b'{'


@pytest.mark.parametrize('standstill,speed,raw,expected', [
  (True, -0.0008, 0., False), (True, .044, .044, False), (True, .06, .06, None),
  (True, -0.0008, .02, None), (True, -.02, 0., None), (False, 0., 0., None)])
def test_takeoff_metadata_accepts_recorded_standstill_speed_noise(standstill, speed, raw, expected):
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import standstill_takeoff_light
  xs = [70. * index / 32 for index in range(33)]
  xs[1:3] = [0.0005, 0.0002]
  model = NS(position=NS(x=xs), action=NS(shouldStop=False))
  assert standstill_takeoff_light(model, NS(standstill=standstill, vEgo=speed, vEgoRaw=raw)) is expected


@pytest.mark.parametrize('stop,horizon,expected', [(False, 70., False), (True, 70., True), (False, 53.9, True)])
def test_actual_takeoff_metadata_uses_fresh_prefix_without_force_stop_authority(tmp_path, stop, horizon, expected):
  from openpilot.common.params import Params
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
  from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import Frame as StopFrame, DRIVE as STOP_DRIVE
  params = Params(str(tmp_path))
  params.put_bool('ForceStops', False, block=True)
  cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  owner = EnhancedStopRuntime(params)
  for tick in range(3):
    sm = StopFrame(tick, horizon=horizon, stopped=True)
    xs = list(sm['modelV2'].position.x)
    xs[1:3] = [0.0005, 0.0002]
    sm['modelV2'].position.x = xs
    sm['modelV2'].action.shouldStop = stop
    plan = owner.sample(sm, cp, now_ns=sm.stamp+1_000_000, now_boot_ns=sm.stamp+2_001_000_000,
                        drive_id=STOP_DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=True)
  assert plan.takeoff_light_observed and plan.takeoff_light is expected
  assert not plan.forcing and not plan.should_stop and plan.obstacle_m is None and plan.speed_ceiling_mps is None
  sm.valid['modelV2'] = False
  assert owner.sample(sm, cp, now_ns=sm.stamp+1_000_000, now_boot_ns=sm.stamp+2_001_000_000,
                      drive_id=STOP_DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=True) == StopPlan()


@pytest.mark.parametrize('cap', [1.2, 2., 3.5, 4.])
def test_highlander_departure_preserves_floor_without_maximum_pulse(cap):
  lead = replace(frame().leads[0], distance=5., speed=1., acceleration=.5)
  policy = LeadTakeoff()
  for tick in range(20):
    result = policy.step(True, frame(tick, leads=(lead,), acceleration_max=cap,
                                    maximum_breakaway=False), .2, False)
    assert result == (.35 if tick >= 7 else .25, False)


def test_highlander_departure_preserves_native_target_user_cap_and_safety():
  lead = replace(frame().leads[0], distance=5., speed=1., acceleration=.5)
  f = frame(leads=(lead,), acceleration_max=3.5, maximum_breakaway=False)
  assert LeadTakeoff().step(True, f, .8, False) == (.8, False)
  assert LeadTakeoff().step(True, replace(f, acceleration_max=.15), 0., False) == (.15, False)
  for changes in ({"blocked": True}, {"mpc_accel": -.1}, {"eligible": False},
                  {"model_ns": NOW-150_000_001}):
    assert LeadTakeoff().step(True, replace(f, **changes), -.2, True) == (-.2, True)
  assert LeadTakeoff().step(False, f, .2, True) == (.2, True)


@pytest.mark.parametrize('pedal', [False, True])
def test_odyssey_pedal_keeps_departure_floor_without_maximum_pulse(pedal):
  from opendbc.car.honda.values import CAR, HondaFlags
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame
  sm = NativeFrame()
  sm.recv_time = dict.fromkeys(sm, (NOW-5_000_000)/1e9)
  sm['carState'].vEgo, sm['carState'].standstill = 0., True
  cp = NS(carFingerprint=CAR.HONDA_ODYSSEY, flags=HondaFlags.GAS_INTERCEPTOR if pedal else 0,
          openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, notCar=False)
  observed = project(sm, cp, stop_plan=StopPlan(model_ns=NOW-5_000_000, takeoff_light_observed=True),
                     now_ns=NOW, drive_id=DRIVE, acceleration_max=3.5, mpc_accel=0., follow_seconds=1.45)
  lead = replace(frame().leads[0], distance=6.1875, speed=.90625, acceleration=.59)
  selected = replace(frame(model_accel=.25, leads=(lead,), acceleration_max=3.5), maximum_breakaway=observed.maximum_breakaway)
  assert LeadTakeoff().step(True, selected, .2, False) == (.35 if pedal else 3.5, False)


@pytest.mark.parametrize('fingerprint,maximum', [
  ('TOYOTA_HIGHLANDER_TSS2', False), ('TOYOTA_HIGHLANDER', True),
  ('TOYOTA_COROLLA_TSS2', True), ('HYUNDAI_IONIQ_6', True),
  ('HYUNDAI_KONA_EV', True), ('HONDA_CIVIC', True),
])
@pytest.mark.parametrize('hybrid', [False, True])
def test_maximum_breakaway_exception_is_exact_highlander_tss2(fingerprint, maximum, hybrid):
  from opendbc.car.toyota.values import ToyotaFlags
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame
  if hybrid:
    maximum = True
  sm = NativeFrame()
  sm.recv_time = dict.fromkeys(sm, (NOW-5_000_000)/1e9)
  sm['carState'].vEgo, sm['carState'].standstill = 0., True
  cp = NS(carFingerprint=fingerprint, flags=ToyotaFlags.HYBRID if hybrid else 1048,
          openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, notCar=False)
  observed = project(sm, cp, stop_plan=StopPlan(model_ns=NOW-5_000_000, takeoff_light_observed=True),
                     now_ns=NOW, drive_id=DRIVE, acceleration_max=3.5, mpc_accel=0., follow_seconds=1.45)
  assert observed is not None and observed.maximum_breakaway is maximum
  lead = replace(frame().leads[0], distance=5., speed=1., acceleration=.5)
  selected = replace(frame(leads=(lead,), acceleration_max=3.5), maximum_breakaway=observed.maximum_breakaway)
  assert LeadTakeoff().step(True, selected, .2, False) == (3.5 if maximum else .25, False)


@pytest.mark.parametrize('hybrid', [False, True])
def test_gas_corolla_keeps_departure_floor_without_maximum_pulse(hybrid):
  from opendbc.car.toyota.interface import CarInterface
  from opendbc.car.toyota.values import CAR, ToyotaFlags
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  if hybrid:
    cp.flags |= int(ToyotaFlags.HYBRID)
  sm = NativeFrame()
  sm.recv_time = dict.fromkeys(sm, (NOW-5_000_000)/1e9)
  sm['carState'].vEgo, sm['carState'].standstill = 0., True
  observed = project(sm, cp, stop_plan=StopPlan(model_ns=NOW-5_000_000, takeoff_light_observed=True),
                     now_ns=NOW, drive_id=DRIVE, acceleration_max=3.5, mpc_accel=0., follow_seconds=1.45)
  assert observed is not None and observed.maximum_breakaway is hybrid
  lead = replace(frame().leads[0], distance=5., speed=1., acceleration=.5)
  selected = replace(frame(leads=(lead,), acceleration_max=3.5), maximum_breakaway=observed.maximum_breakaway)
  assert LeadTakeoff().step(True, selected, .2, False) == (3.5 if hybrid else .25, False)


@pytest.mark.parametrize('hdaii', [False, True])
def test_palisade_close_lead_departure(hdaii):
  from opendbc.car.hyundai.tests.test_palisade_2023 import params
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame

  cp = params('hdaii' if hdaii else 'hdai')
  cp.openpilotLongitudinalControl = True
  sm = NativeFrame()
  sm.recv_time = dict.fromkeys(sm, (NOW-5_000_000)/1e9)
  sm['carState'].vEgo, sm['carState'].standstill = 0., True
  observed = project(sm, cp, stop_plan=StopPlan(model_ns=NOW-5_000_000, takeoff_light_observed=True),
                     now_ns=NOW, drive_id=DRIVE, acceleration_max=2., mpc_accel=.2, follow_seconds=1.25)
  assert observed is not None and observed.maximum_breakaway is not hdaii
  lead = replace(frame().leads[0], distance=5.9, speed=1., acceleration=.5)
  selected = replace(frame(leads=(lead,), model_accel=.15, acceleration_max=2.), maximum_breakaway=observed.maximum_breakaway)
  assert LeadTakeoff().step(True, selected, .2, False) == (.25 if hdaii else 2., False)
  stopped = replace(selected, leads=(replace(lead, speed=0., acceleration=0.),))
  assert LeadTakeoff().step(True, stopped, 0., True) == (0., True)


def test_every_other_registered_platform_retains_maximum_breakaway():
  from opendbc.car.values import PLATFORMS
  for fingerprint in PLATFORMS:
    for hybrid in (False, True):
      expected = fingerprint != 'TOYOTA_HIGHLANDER_TSS2' or hybrid
      test_maximum_breakaway_exception_is_exact_highlander_tss2(fingerprint, expected, hybrid)


@pytest.mark.parametrize('cap', [None, .2, 1.2, 2.])
def test_gas_highlander_actual_factory_planner_keeps_confirmed_departure_floor(cap, monkeypatch):
  from opendbc.car.toyota.interface import CarInterface
  from opendbc.car.toyota.values import CAR
  from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  from openpilot.starpilot.longitudinal.profile_runtime import SelectedProfileTuning
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_HIGHLANDER_TSS2)
  assert cp.openpilotLongitudinalControl and cp.flags == 1048
  owner = LongitudinalPlanner(cp)
  calls = []
  step = owner.lead_takeoff.step
  def record_step(enabled, projected, target, should_stop):
    result = step(enabled, projected, target, should_stop)
    calls.append((projected, target, result))
    return result
  monkeypatch.setattr(owner.lead_takeoff, "step", record_step)
  for tick in range(12):
    now = NOW + tick * 50_000_000
    sm = NativeFrame()
    sm.logMonoTime = dict.fromkeys(sm, now-5_000_000)
    sm.recv_time = dict.fromkeys(sm, (now-5_000_000)/1e9)
    sm['carState'].vEgo, sm['carState'].standstill = 0., True
    sm['selfdriveState'].experimentalMode = False
    sm['modelV2'].action.shouldStop = True
    sm['modelV2'].action.desiredAcceleration = .2
    lead = sm['radarState'].leadOne
    lead.present, lead.radar, lead.radarTrackId = True, True, 7
    lead.modelProb, lead.dRel, lead.vLead, lead.vLeadK, lead.vRel, lead.aLeadK, lead.yRel = .99, 7., 1., 1., 1., .3, 0.
    def stop(follow, source=sm):
      return StopPlan(model_ns=source.logMonoTime['modelV2'], takeoff_light_observed=True)
    owner.update(sm, faster_lead_takeoff=True, now_ns=now, takeoff_drive_id=DRIVE, force_stop_provider=stop,
                 selected_profiles=SelectedProfileTuning(acceleration_max=cap) if cap is not None else None)
  assert not owner.output_should_stop
  projected, native_target, result = calls[-1]
  assert projected is not None
  assert result == (max(native_target, min(.35, projected.acceleration_max)), False)
  assert owner.output_a_target == pytest.approx(result[0])
  if cap is not None:
    assert owner.output_a_target <= cap + 1e-6


def _departure(standstill=True, present=True, radar=True, d=5.4, y=0., v=.4, a=.3, stop=False, model_accel=.2):
  lead = NS(present=present, radar=radar, dRel=d, yRel=y, vLead=v, aLeadK=a)
  model = NS(action=NS(shouldStop=stop, desiredAcceleration=model_accel))
  return lead, model, NS(standstill=standstill)


@pytest.mark.parametrize('changes,expected', [
  ({}, True), ({'standstill': False}, False), ({'present': False}, False), ({'radar': False}, False),
  ({'d': 12.5}, False), ({'y': 1.2}, False), ({'v': .2}, False), ({'a': .1}, False), ({'stop': True}, False),
  ({'model_accel': .05}, False), ({'v': float('nan')}, False)])
def test_corolla_lead_departure_requires_a_moving_radar_lead_and_go_plan(changes, expected):
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import lead_departing
  assert lead_departing(*_departure(**changes)) is expected


def _released(tolerant):
  policy = LeadTakeoff()
  for tick in range(8):
    result = policy.step(True, frame(tick, track_swap_tolerant=tolerant), 0., True)
  assert result == (.35, False)
  return policy


def test_radar_track_swap_on_the_same_car_keeps_the_departure():
  swapped = replace(frame().leads[0], track_id=9, distance=4.7, speed=.5)
  policy = _released(True)
  assert policy.step(True, frame(8, leads=(swapped,), track_swap_tolerant=True), 0., True)[1] is False
  back = replace(swapped, track_id=7, distance=4.6)
  assert policy.step(True, frame(9, leads=(back,), track_swap_tolerant=True), 0., True)[1] is False


def test_track_swap_still_resets_without_the_flag_or_for_a_different_object():
  swapped = replace(frame().leads[0], track_id=9, distance=4.7, speed=.5)
  assert _released(False).step(True, frame(8, leads=(swapped,)), 0., True) == (0., True)
  farther = replace(frame().leads[0], track_id=9, distance=4.5 + 1.1 - .4)
  faster = replace(frame().leads[0], track_id=9, speed=.4 + .7, acceleration=0.)
  vision = replace(frame().leads[0], track_id=-1, radar=False)
  for lead in (replace(farther, distance=5.2, speed=.2), faster, vision):
    policy = _released(True)
    policy.step(True, frame(8, leads=(lead,), track_swap_tolerant=True), 0., True)
    assert policy.hold_floor is None or policy.confident_since in (None, frame(8).now_ns)


@pytest.mark.parametrize('fingerprint,tolerant', [('TOYOTA_COROLLA_TSS2', True), ('TOYOTA_CAMRY_TSS2', False), ('HYUNDAI_IONIQ_6', False),
                                                  ('wrong_safety_param', False)])
def test_only_corolla_projects_track_swap_tolerance(fingerprint, tolerant):
  from opendbc.car.hyundai.interface import CarInterface as Hyundai
  from opendbc.car.toyota.interface import CarInterface as Toyota
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame
  sm = NativeFrame()
  sm.recv_time = dict.fromkeys(sm, (NOW-5_000_000)/1e9)
  if fingerprint == 'wrong_safety_param':
    cp = Toyota.get_non_essential_params('TOYOTA_COROLLA_TSS2')
    cp.safetyConfigs[0].safetyParam = 585
  else:
    cp = (Toyota if fingerprint.startswith('TOYOTA') else Hyundai).get_non_essential_params(fingerprint)
  cp.openpilotLongitudinalControl = True
  observed = project(sm, cp, stop_plan=StopPlan(model_ns=NOW-5_000_000, takeoff_light_observed=True),
                     now_ns=NOW, drive_id=DRIVE, acceleration_max=3.5, mpc_accel=0., follow_seconds=1.45)
  assert observed is not None and observed.track_swap_tolerant is tolerant


def queue_frame(tick, **changes):
  lead = Lead(0, 42, True, .99, 5.6 + tick * .05, .8, 0., .1)
  return frame(tick, leads=(replace(lead, **changes),), queue_creep=True, mpc_accel=.35, model_accel=-.12)


def test_queue_creep_requires_sustained_opening_and_never_uses_breakaway():
  policy = LeadTakeoff()
  for tick in range(8):
    assert policy.step(True, queue_frame(tick), -.12, True) == (-.12, True)
  for tick, cap in enumerate((2., .13, .09), 8):
    assert policy.step(True, replace(queue_frame(tick), acceleration_max=cap), -.12, True) == (
      (min(.18, cap), False) if cap >= .1 else (-.12, True))
  assert policy.hold_floor is None and not policy.release_until


@pytest.mark.parametrize('change', [dict(speed=0.), dict(acceleration=-.5), dict(distance=5.9), dict(track_id=43),
                                   dict(lateral=1.), dict(radar=False), dict(probability=.8), dict(distance=9.)])
def test_queue_creep_requires_same_moving_radar_lead(change):
  policy = LeadTakeoff()
  for tick in range(9):
    policy.step(True, queue_frame(tick), -.12, True)
  assert policy.step(True, queue_frame(9, **change), -.12, True) == (-.12, True)


@pytest.mark.parametrize('change', [dict(standstill=False), dict(mpc_accel=-.01), dict(model_accel=-.4),
                                   dict(eligible=False), dict(blocked=True), dict(model_ns=NOW)])
def test_queue_creep_immediately_yields_to_native_guards(change):
  policy = LeadTakeoff()
  for tick in range(9):
    policy.step(True, queue_frame(tick), -.12, True)
  assert policy.step(True, replace(queue_frame(9), **change), -.12, True) == (-.12, True)
  assert policy.step(False, queue_frame(10), -.12, True) == (-.12, True)


@pytest.mark.parametrize('veto', ['none', 'light', 'brake', 'track', 'no_motion', 'no_radar', 'no_vision', 'no_stop'])
@pytest.mark.parametrize('enhanced', [False, True])
def test_stopped_queue_projection(tmp_path, veto, enhanced):
  from openpilot.common.params import Params
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
  from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import Frame as StopFrame, DRIVE as STOP_DRIVE

  params = Params(str(tmp_path))
  params.put_bool('ForceStops', enhanced, block=True)
  cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  cp.openpilotLongitudinalControl = True
  owner = EnhancedStopRuntime(params)
  policy = LeadTakeoff()
  for tick in range(20):
    sm = StopFrame(tick, horizon=15., stopped=True)
    sm['selfdriveState'].enabled = True
    sm['carState'].vEgoRaw = 0.
    sm['carState'].brakePressed = veto == 'brake' and tick >= 8
    model = sm['modelV2']
    model.action.shouldStop = True
    model.action.desiredAcceleration = -.12
    lead = sm['radarState'].leadOne
    lead.present, lead.radar, lead.modelProb = True, veto != 'no_radar', .99
    lead.radarTrackId = 42 if veto != 'track' or tick < 6 else 43
    lead.vLead = .8 if tick >= 4 or veto == 'no_stop' else 0.
    lead.dRel = 5.5 if veto == 'no_motion' else 5.5 + .05 * tick
    model.leadsV3 = [dict(prob=.99, x=[lead.dRel + 1.52], y=[0.], v=[.6])] if veto != 'no_vision' else []
    if veto == 'light' and tick == 5:
      owner.light.committed = True
    now = sm.stamp + 1_000_000
    plan = owner.sample(sm, cp, now_ns=now, now_boot_ns=now + 2_000_000_000,
                        drive_id=STOP_DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=True)
    current = project(sm, cp, now_ns=now, drive_id=STOP_DRIVE, stop_plan=plan, acceleration_max=2., mpc_accel=.35, follow_seconds=1.45)
    output = policy.step(True, current, -.12, True)
    if veto != 'none':
      assert output == (-.12, True)
  if veto == 'none':
    assert output == (.18, False), (plan, current)


@pytest.mark.parametrize('source', ['radar', 'vision', 'voacc', 'jump', 'safe', 'lost', 'conflict'])
@pytest.mark.parametrize('faster', [False, True])
def test_planner_creeps_independently_of_faster_takeoff(tmp_path, source, faster):
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR
  from openpilot.common.params import Params
  from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame as NativeFrame

  params = Params(str(tmp_path))
  params.put_bool('UseVOACC', source == 'voacc', block=True)
  params.put_bool('SafeMode', source == 'safe', block=True)
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
  cp.openpilotLongitudinalControl = True
  cp.radarUnavailable = source not in ('voacc', 'radar')
  planner = LongitudinalPlanner(cp)
  owner = EnhancedStopRuntime(params)
  for tick in range(30):
    now = NOW + tick * 50_000_000
    sm = NativeFrame()
    sm.logMonoTime = dict.fromkeys(sm, now - 5_000_000)
    sm.recv_time = dict.fromkeys(sm, (now - 5_000_000) / 1e9)
    car = sm['carState']
    car.vEgo = car.vEgoRaw = 0.
    car.standstill = True
    sm['selfdriveState'].experimentalMode = True
    model = sm['modelV2']
    model.timestampEof = now - 10_000_000
    model.action.shouldStop = source == 'radar' or tick < 23
    model.action.desiredAcceleration = -.12 if model.action.shouldStop else .13
    model.position.x = [15. * i / 32 for i in range(33)]
    model.position.y = model.velocity.x = model.orientationRate.z = [0.] * 33
    lead = sm['radarState'].leadOne
    lead.present, lead.radar, lead.radarTrackId = True, source == 'radar', 7 if source == 'radar' else -1
    lead.vLead = lead.vLeadK = lead.vRel = .85 if tick >= 6 else 0.
    lead.dRel = 5.55 + max(0, tick - 6) * .0425
    if source == 'jump' and tick >= 16:
      lead.dRel += .8
    if source == 'lost' and tick == 16:
      lead.present = False
    lead.yRel, lead.modelProb, lead.aLeadK = 0., .99, 0.
    sm['radarState'].leadTwo.present = False
    if source == 'conflict':
      sm['radarState'].leadTwo.present = True
      sm['radarState'].leadTwo.dRel = 4.
    model.leadsV3 = [dict(prob=.99, x=[lead.dRel + 1.52], y=[0.], v=[lead.vLead])]

    def stop(follow):
      return owner.sample(sm, cp, now_ns=now, now_boot_ns=now, drive_id=DRIVE, follow_seconds=follow,
                          traffic_mode=False, takeoff_enabled=faster)

    planner.update(sm, now_ns=now, force_stop_provider=stop, faster_lead_takeoff=faster, takeoff_drive_id=DRIVE)
    if source != 'radar' and tick < 23:
      assert planner.output_should_stop and planner.output_a_target <= 0.
  if source in ('jump', 'safe', 'lost', 'conflict'):
    assert planner.output_a_target <= .14
    return
  assert planner.output_a_target == pytest.approx(.18)
  assert not planner.output_should_stop


@pytest.mark.parametrize('change', [dict(model_stop=True), dict(blocked=True), dict(eligible=False), dict(mpc_accel=-.01),
                                   dict(model_accel=-.1), dict(standstill=False)])
def test_vision_queue_requires_live_clearance(change):
  policy = LeadTakeoff()
  for tick in range(17):
    current = replace(queue_frame(tick, track_id=-1, radar=False), model_accel=.12)
    result = policy.step(False, current, .12, False)
    if tick < 14:
      assert result == (.12, False)
  assert result == (.18, False)
  final = replace(queue_frame(17, track_id=-1, radar=False), model_accel=.12)
  assert policy.step(False, replace(final, **change), .12, False) == (.12, False)


@pytest.mark.parametrize('angle,gap', [(10.8, 6.), (8.9, 6.4)])
@pytest.mark.parametrize('veto', ['none', 'off', 'turn', 'path', 'angle', 'raw', 'gap', 'vision', 'brake', 'light', 'confidence', 'model', 'target'])
def test_straight_radar_departure(tmp_path, angle, gap, veto):
  from openpilot.common.params import Params
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
  from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import Frame as StopFrame, DRIVE as STOP_DRIVE

  cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  cp.openpilotLongitudinalControl = True
  owner = EnhancedStopRuntime(Params(str(tmp_path)))
  policy = LeadTakeoff()
  enabled = veto != 'off'
  for tick in range(18):
    sm = StopFrame(tick, horizon=65., stopped=True)
    sm['selfdriveState'].enabled = True
    car, model, lead = sm['carState'], sm['modelV2'], sm['radarState'].leadOne
    car.steeringAngleDeg = 20. if veto == 'angle' else angle
    car.vEgo, car.vEgoRaw = -2e-6, .1 if veto == 'raw' else 0.
    car.leftBlinker = veto == 'turn'
    car.brakePressed = veto == 'brake'
    model.action.shouldStop = True
    model.action.desiredAcceleration = -.1 if veto == 'model' else .05
    if veto == 'path':
      model.position.y = [i * .1 for i in range(33)]
    lead.present, lead.radar, lead.radarTrackId, lead.modelProb = True, veto != 'vision', 42, .99
    lead.dRel = (7. if veto == 'gap' else gap) + max(0, tick - 4) * .09
    lead.vLead, lead.aLeadK = (0., 0.) if tick < 4 else (1.8, .5)
    model.leadsV3 = [{'prob': .7 if veto == 'confidence' else .99, 'x': [lead.dRel + 1.52], 'y': [0.], 'v': [1.2]}]
    if veto == 'light' and tick == 5:
      owner.light.committed = True
    now = sm.stamp + 1_000_000
    plan = owner.sample(sm, cp, now_ns=now, now_boot_ns=now + 2_000_000_000,
                        drive_id=STOP_DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=enabled)
    current = project(sm, cp, now_ns=now, drive_id=STOP_DRIVE, stop_plan=plan, acceleration_max=2., mpc_accel=.35, follow_seconds=1.45)
    target = -.1 if veto == 'target' else .05
    output = policy.step(enabled, current, target, True)
    assert output == ((.18, False) if veto == 'none' and tick >= 12 else (target, True))
