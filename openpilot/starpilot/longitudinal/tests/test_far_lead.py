from types import SimpleNamespace

import pytest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, ToyotaFlags, ToyotaSafetyFlags
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.controls.radard import KalmanParams, RADAR_TO_CAMERA, RadarD, Track
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.longitudinal.far_lead import KEY, TOYOTA_KEY, FarLead, profile, selected
from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsGateway


@pytest.mark.parametrize("vehicle, setting", [(CAR.TOYOTA_COROLLA_TSS2, TOYOTA_KEY), ("ACURA_ILX", KEY)])
def test_galaxy_far_lead(tmp_path, vehicle, setting):
  params = Params(str(tmp_path))
  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  params.put_bool(KEY if setting == TOYOTA_KEY else TOYOTA_KEY, True, block=True)
  parked = True

  class Context:
    def sample(self):
      return AuthorityContext(parked, cp, b'vehicle')

  gateway = SettingsGateway(params, Context(), clock=lambda: 10)

  def rows():
    page = gateway.page('vehicle', 'session', b'generation')
    return page, [(i, row) for i, row in enumerate(page['rows']) if row['id'] == setting]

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
  assert profile(CarInterface.get_non_essential_params(CAR.TOYOTA_PRIUS_TSS2))
  assert not profile(CarInterface.get_non_essential_params(CAR.TOYOTA_PRIUS))
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  for field in ('radarUnavailable', 'passive', 'dashcamOnly', 'notCar'):
    setattr(cp, field, True)
    assert not profile(cp)
    setattr(cp, field, False)
  cp.flags |= int(ToyotaFlags.ARS510_RADAR)
  assert not profile(cp)
  assert RadarD(radar_available=True).far_lead is None
  assert RadarD(radar_available=True, far_lead_scale=True, use_voacc=True).far_lead is None


def ars510_params(car):
  cp = CarInterface.get_non_essential_params(car)
  cp.flags = (cp.flags | int(ToyotaFlags.ARS510_RADAR)) & ~int(ToyotaFlags.DISABLE_RADAR)
  cp.safetyConfigs[0].safetyParam &= ~int(ToyotaSafetyFlags.STOCK_LONGITUDINAL)
  cp.openpilotLongitudinalControl = True
  cp.radarUnavailable = cp.passive = cp.dashcamOnly = False
  return cp


@pytest.mark.parametrize("car", [CAR.TOYOTA_RAV4_TSS2_2022, CAR.TOYOTA_RAV4_TSS2_2023])
def test_ars510_scope(tmp_path, car):
  cp = ars510_params(car)
  assert profile(cp) == (TOYOTA_KEY, 1.)
  params = Params(str(tmp_path))
  assert not selected(params, cp)
  params.put_bool(TOYOTA_KEY, True, block=True)
  assert selected(params, cp) == 1.
  for key in ("UseVOACC", "SafeMode"):
    params.put_bool(key, True, block=True)
    assert not selected(params, cp)
    params.put_bool(key, False, block=True)
  cp.flags |= int(ToyotaFlags.DISABLE_RADAR)
  assert profile(cp) is None
  cp.flags &= ~int(ToyotaFlags.DISABLE_RADAR)
  cp.safetyConfigs[0].safetyParam |= int(ToyotaSafetyFlags.STOCK_LONGITUDINAL)
  assert profile(cp) is None
  cp = ars510_params(car)
  cp.flags &= ~int(ToyotaFlags.ARS510_RADAR)
  assert profile(cp) is None


class Sources(dict):
  updated = {'modelV2': True}


@pytest.fixture
def frame(request):
  policy = FarLead(getattr(request, "param", 1.))
  xs = ModelConstants.X_IDXS
  lines = [SimpleNamespace(x=xs, y=[y] * len(xs)) for y in (-5., -1.8, 1.8, 5.)]
  model = SimpleNamespace(laneLines=lines, laneLineProbs=[1.] * 4, position=SimpleNamespace(x=xs), leadsV3=[None, None])
  cs = SimpleNamespace(leftBlinker=False, rightBlinker=False, canValid=True, canTimeout=False, vEgo=30., standstill=False)
  sm = Sources(modelV2=model, carState=cs)
  track = Track(23, 20., KalmanParams(.05))
  near = Track(42, 20., KalmanParams(.05))

  def update(i, *, distance=None, lateral=0., speed=20., existing=None, stale=False, valid=True, frozen=False, fault=False,
             include=True, second=False, measured=True):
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
    track.measured = measured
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


@pytest.mark.parametrize('change', [{'measured': False}, {'lateral': 1.4}, {'lateral': -3.5}, {'speed': 0.}, {'speed': 32.},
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


@pytest.mark.parametrize("frame", [2.], indirect=True)
def test_half_lateral_receiver(frame):
  step, _, _ = frame
  assert not any(step(i, lateral=1.).leadOne.present for i in range(12))
  for i in range(12, 23):
    lead = step(i, lateral=-.5).leadOne
  assert lead.present and lead.yRel == -1.


def test_frozen_range(frame):
  step, _, _ = frame
  assert not any(step(i, distance=120.).leadOne.present for i in range(25))


@pytest.mark.parametrize("vehicle, scale", [
  ("FORD_BRONCO_SPORT_MK1", 1.), ("VOLVO_V60", 1.), ("HONDA_CIVIC_BOSCH", 1.),
  ("HYUNDAI_SONATA", 2.), ("CHEVROLET_VOLT", 1.), ("RIVIAN_R1", 1.),
  ("TESLA_MODEL_3", 1.), ("VOLKSWAGEN_ID4_MK1", 1.),
])
def test_radar_profiles(vehicle, scale):
  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  cp.openpilotLongitudinalControl = True
  cp.radarUnavailable = cp.passive = cp.dashcamOnly = False
  assert profile(cp) == (KEY, scale)
  cp.safetyConfigs[-1].safetyModel = "noOutput"
  assert profile(cp) is None


def test_smart_dsu_and_multi_panda():
  rack = structs.CarParams.CarFw.new_message(ecu="eps", fwVersion=b"8965B47070" + bytes(6), brand="toyota", address=0x7A1)
  cp = CarInterface.get_params(CAR.TOYOTA_PRIUS_RETROFIT, {0: {0x2FF: 4}, 1: {}, 2: {}}, [rack], False, False, False)
  assert profile(cp) == (KEY, 1.)

  fp = gen_empty_fingerprint()
  fp[1][0x500] = 8
  cp = interfaces["HYUNDAI_SONATA"].get_params("HYUNDAI_SONATA", fp, [], True, False, False)
  assert profile(cp) == (KEY, 2.)
  cp.safetyConfigs = [{"safetyModel": "noOutput"}, cp.safetyConfigs[0].to_dict()]
  assert profile(cp) == (KEY, 2.)
  cp.safetyConfigs[0].safetyModel = "toyota"
  assert profile(cp) is None


def test_camera_only_ford():
  cp = interfaces["FORD_ESCAPE_MK4_5"].get_params("FORD_ESCAPE_MK4_5", gen_empty_fingerprint(), [], True, False, False)
  assert cp.openpilotLongitudinalControl and not cp.radarUnavailable
  assert profile(cp) is None


@pytest.mark.parametrize("existing", ["leadOne", "leadTwo"])
def test_distant_track_qualifies_behind_normal_lead(frame, existing):
  step, _, _ = frame
  for i in range(12):
    state = step(i, distance=188. - .5 * i, existing=existing)
    assert getattr(state, existing).dRel == 80.
    assert state.leadOne.present == (existing == "leadOne")
  assert not step(12, distance=182.).leadOne.present
  assert not step(13, distance=181.5).leadOne.present
  assert step(14, distance=181.).leadOne.radarTrackId == 23


def test_no_prequalification_outside_lane_horizon_or_after_loss(frame):
  step, _, _ = frame
  for i in range(20):
    assert not step(i, distance=226. - .5 * i).leadOne.present
  for i in range(20, 32):
    step(i, distance=195. - .5 * i, existing="leadTwo")
  assert not step(32, include=False).leadOne.present
  assert not any(step(i, distance=195. - .5 * i).leadOne.present for i in range(33, 43))


def extended_position(model):
  xs = [10. * i for i in range(ModelConstants.IDX_N)]
  model.position = SimpleNamespace(x=xs, y=[0.] * len(xs), yStd=[.4] * len(xs))
  return model.position


def test_path_only_confirmation_and_lane_handoff(frame):
  step, model, _ = frame
  extended_position(model)
  for i in range(20):
    assert not step(i, distance=202. - .5 * i).leadOne.present
  assert step(20, distance=192.).leadOne.present
  assert step(21, distance=191.5, existing='leadTwo').leadTwo.present
  assert not step(22, distance=191.).leadOne.present
  assert not step(23, distance=190.5).leadOne.present
  assert step(24, distance=190.).leadOne.present
  assert not step(25, distance=189.5, lateral=2.).leadOne.present


@pytest.mark.parametrize('problem', ['short', 'uncertain', 'missing', 'nan', 'reversed', 'offset', 'diverging', 'adjacent', 'range', 'frozen'])
def test_path_extension_refuses_unsupported_targets(frame, problem):
  step, model, _ = frame
  pos = extended_position(model)
  lateral = 0.
  if problem == 'short':
    model.laneLines[1].x = [x * .95 for x in model.laneLines[1].x]
  elif problem == 'uncertain':
    pos.yStd = [.61] * len(pos.x)
  elif problem == 'missing':
    pos.yStd = []
  elif problem == 'nan':
    pos.y[22] = float('nan')
  elif problem == 'reversed':
    pos.x[22] = pos.x[21]
  elif problem == 'offset':
    pos.y = [.6] * len(pos.x)
  elif problem == 'diverging':
    pos.y = [min(3., max(0., (x - 195.) * .2)) for x in pos.x]
    lateral = -3.
  elif problem == 'adjacent':
    lateral = 1.3
  for i in range(25):
    distance = 245. if problem == 'range' else 226.
    assert not step(i, distance=distance - i * .5, lateral=lateral, frozen=problem == 'frozen').leadOne.present


@pytest.mark.parametrize('side', [-1., 1.])
def test_path_tracks_lane_direction_on_bends(frame, side):
  step, model, _ = frame
  pos = extended_position(model)
  for line in model.laneLines:
    line.y = [y + side * x * x / 10000. for x, y in zip(line.x, line.y, strict=True)]
  pos.y = [side * x * x / 10000. for x in pos.x]
  for i in range(21):
    distance = 225. - .5 * i
    lead = step(i, distance=distance, lateral=-side * (distance + RADAR_TO_CAMERA) ** 2 / 10000.).leadOne
  assert lead.present
