from types import SimpleNamespace

import pytest

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, ToyotaFlags
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.controls.radard import KalmanParams, RADAR_TO_CAMERA, RadarD, Track
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.car.toyota.far_lead import KEY, FarLead, selected, supported
from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsGateway


def test_galaxy_far_lead(tmp_path):
  params = Params(str(tmp_path))
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  parked = True

  class Context:
    def sample(self):
      return AuthorityContext(parked, cp, b'vehicle')

  gateway = SettingsGateway(params, Context(), clock=lambda: 10)

  def rows():
    page = gateway.page('vehicle', 'session', b'generation')
    return page, [(i, row) for i, row in enumerate(page['rows']) if row['id'] == KEY]

  assert not selected(params, cp)
  for value in ('On', 'Off', 'On'):
    page, ((index, row),) = rows()
    assert row['available'] and row['value'] != value
    intent = gateway.preview(page['view'], index, 0, 'session', b'generation', value=value)
    assert gateway.confirm(intent['intent'], 'session', b'generation')
    assert selected(params, cp) == (value == 'On')
  parked = False
  assert not rows()[1][0][1]['available']
  for key in ('UseVOACC', 'SafeMode'):
    params.put_bool(key, True, block=True)
    assert not selected(params, cp)
    params.put_bool(key, False, block=True)
  cp.openpilotLongitudinalControl = False
  assert not rows()[1] and not selected(params, cp)


def test_vehicle_scope():
  assert supported(CarInterface.get_non_essential_params(CAR.TOYOTA_PRIUS_TSS2))
  assert not supported(CarInterface.get_non_essential_params(CAR.TOYOTA_PRIUS))
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  for field in ('radarUnavailable', 'passive', 'dashcamOnly', 'notCar'):
    setattr(cp, field, True)
    assert not supported(cp)
    setattr(cp, field, False)
  cp.flags |= int(ToyotaFlags.ARS510_RADAR)
  assert not supported(cp)
  assert RadarD(radar_available=True).far_lead is None
  assert RadarD(radar_available=True, toyota_far_lead=True, use_voacc=True).far_lead is None


class Sources(dict):
  updated = {'modelV2': True}


@pytest.fixture
def frame():
  policy = FarLead()
  xs = ModelConstants.X_IDXS
  lines = [SimpleNamespace(x=xs, y=[y] * len(xs)) for y in (-5., -1.8, 1.8, 5.)]
  model = SimpleNamespace(laneLines=lines, laneLineProbs=[1.] * 4, position=SimpleNamespace(x=xs), leadsV3=[None, None])
  cs = SimpleNamespace(leftBlinker=False, rightBlinker=False, canValid=True, canTimeout=False, vEgo=30., standstill=False)
  sm = Sources(modelV2=model, carState=cs)
  track = Track(23, 20., KalmanParams(.05))
  near = Track(42, 20., KalmanParams(.05))

  def update(i, *, distance=None, lateral=0., speed=20., existing=None, stale=False, valid=True, frozen=False, fault=False,
             include=True, second=False):
    now = 1_000_000_000 + i * 50_000_000
    model.timestampEof = now
    sm.logMonoTime = {'modelV2': now, 'carState': now, 'radarTracks': now - 200_000_000 if stale else now}
    if frozen:
      sm.logMonoTime['radarTracks'] = now - (i % 3) * 50_000_000
    state = log.RadarState.new_message()
    state.radarErrors.canError = fault
    if existing:
      setattr(state, existing, {'present': True, 'dRel': 80., 'modelProb': .9})
    track.update(150. - i * .5 if distance is None else distance, lateral, speed - cs.vEgo, speed)
    tracks = {23: track} if include else {}
    if second:
      near.update(110. - i * .5, 0., -10., 20.)
      tracks[42] = near
    policy.update(sm, tracks, state, valid, (now, now, 0), RADAR_TO_CAMERA)
    return state

  return update, model, cs


def test_persistence_and_priority(frame):
  step, _, _ = frame
  assert not any(step(i).leadOne.present for i in range(10))
  lead = step(10).leadOne
  assert lead.present and lead.radar and lead.radarTrackId == 23 and lead.modelProb == 0.
  assert step(11, existing='leadOne').leadOne.dRel == 80.
  assert not step(12).leadOne.present
  for i in range(13, 24):
    step(i)
  state = step(24, existing='leadTwo')
  assert state.leadTwo.present and not state.leadOne.present


@pytest.mark.parametrize('change', [{'lateral': 1.4}, {'lateral': -3.5}, {'speed': 0.}, {'speed': 32.},
                                   {'distance': 50.}, {'distance': 191.}, {'stale': True}, {'valid': False}, {'fault': True},
                                   {'distance': 95.}, {'include': False}, {'speed': float('nan')}])
def test_drop_and_requalify(frame, change):
  step, _, _ = frame
  for i in range(11):
    state = step(i)
  assert state.leadOne.present
  assert not step(11, **change).leadOne.present
  assert not step(12).leadOne.present


def test_invalid_lane_or_lane_change(frame):
  step, model, cs = frame
  assert not any(step(i, frozen=True).leadOne.present for i in range(12))
  model.laneLineProbs[1] = .3
  assert not any(step(i).leadOne.present for i in range(12, 25))
  model.laneLineProbs[1] = 1.
  cs.rightBlinker = True
  assert not any(step(i).leadOne.present for i in range(25, 40))
  cs.rightBlinker = False
  model.laneLines[2].y[5] = float('nan')
  assert not any(step(i).leadOne.present for i in range(40, 55))


def test_nearest_stable_track_only(frame):
  step, _, _ = frame
  for i in range(10):
    step(i)
  assert step(10, second=True).leadOne.radarTrackId == 23
  for i in range(11, 20):
    assert step(i, second=True).leadOne.radarTrackId == 23
  assert step(20, second=True).leadOne.radarTrackId == 42
  assert not step(21, include=False).leadOne.present
  assert not step(22, second=True).leadOne.present


def test_lane_boundary_noise_requires_live_in_lane_track(frame):
  step, model, _ = frame
  for i in range(11):
    state = step(i)
  assert state.leadOne.present
  for line in model.laneLines:
    line.y = [y + 1.5 for y in line.y]
  assert step(11).leadOne.present
  assert not step(12, lateral=.4).leadOne.present
  assert not any(step(i).leadOne.present for i in range(13, 26))
