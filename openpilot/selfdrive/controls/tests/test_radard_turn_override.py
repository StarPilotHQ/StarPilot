import numpy as np
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from opendbc.car.honda.interface import CarInterface as HondaInterface
from opendbc.car.honda.values import CAR as HONDA
from openpilot.common.test import require_value
from opendbc.car.toyota.interface import CarInterface as ToyotaInterface
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.selfdrive.controls import radard
from openpilot.selfdrive.controls.radard import KalmanParams, RadarD, Track, get_lead, model_path
from openpilot.selfdrive.controls.tests.test_adjacent_radar_transport import Captured, MONO, Sources

XS = np.linspace(0., 30., 33)


def stopped(d=8., y=0.):
  track = Track(1, 0., KalmanParams(.05))
  track.update(d, y, -2., 0.)
  return track


def lead(path, track=None):
  model = NS(x=[0.] * 6, y=[0.] * 6, v=[0.] * 6, a=[0.] * 6, xStd=[1.] * 6, yStd=[1.] * 6, vStd=[1.] * 6, aStd=[1.] * 6)
  return get_lead(2., True, {1: track or stopped()}, model, 2., 0., low_speed_override=True, path=path)


def test_low_speed_override_follows_a_turning_path():
  assert not lead((XS, -XS ** 2 / 12.))['present']


def test_low_speed_override_keeps_objects_in_path():
  assert lead((XS, np.zeros_like(XS)))['present']
  assert lead((XS, -XS ** 2 / 12.), stopped(8., 9.52 ** 2 / 12.))['present']
  assert lead(None)['present']


def test_short_or_invalid_path_falls_back_to_straight_ahead():
  assert lead((np.linspace(0., 2., 33), np.linspace(0., -5., 33)))['present']
  assert model_path(NS(position=NS(x=[0., 1.], y=[0., float('nan')]))) is None
  assert model_path(NS(position=NS(x=[1., 0.], y=[0., 0.]))) is None


def turning_source():
  source = Sources(MONO, points=((1, 8., 0., 0.),))
  source.data['radarTracks'].init('errors')
  source.data['carState'].vEgo = 0.
  model = source.data['modelV2']
  model.position.x = XS.tolist()
  model.position.y = (-XS ** 2 / 12.).tolist()
  for lead in model.leadsV3:
    lead.prob = 0.
    lead.x, lead.y, lead.v, lead.a = [0.], [0.], [0.], [0.]
    lead.xStd, lead.yStd, lead.vStd = [1.], [1.], [1.]
  return source


def radar_lead(**kwargs):
  source = turning_source()
  radar = RadarD(**kwargs)
  radar.update(source, source['radarTracks'])
  return require_value(radar.radar_state).leadOne


def test_path_aware_lead_is_off_by_default():
  assert radar_lead().present
  assert not radar_lead(path_aware_low_speed=True).present


@pytest.mark.parametrize("fingerprint, expected", [
  (TOYOTA.TOYOTA_COROLLA_TSS2, True),
  (TOYOTA.TOYOTA_RAV4_TSS2, False),
  (TOYOTA.TOYOTA_COROLLA, False),
  (HONDA.HONDA_CIVIC_2022, False),
  ('wrong_safety_param', False),
])
def test_main_locks_path_aware_lead_to_corolla_tss2(fingerprint, expected):
  params = NS(get=lambda *args, **kwargs: b'cp')
  if fingerprint == 'wrong_safety_param':
    cp = ToyotaInterface.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
    cp.safetyConfigs[0].safetyParam = 585
  else:
    cp = (HondaInterface if fingerprint in HONDA else ToyotaInterface).get_non_essential_params(fingerprint)
  cp.radarDelay, cp.radarUnavailable, cp.openpilotLongitudinalControl = 0., False, True
  source = turning_source()
  source.update = Mock(side_effect=(None, StopIteration))
  instances = []

  def create(*args, **kwargs):
    instances.append(RadarD(*args, **kwargs))
    return instances[-1]

  with patch.object(radard, 'Params', return_value=params), \
       patch.object(radard, 'config_realtime_process'), patch.object(radard, 'set_core_affinity'), \
       patch.object(radard, 'feature_enabled', return_value=False), \
       patch.object(radard, 'voacc_selected', return_value=False), \
       patch.object(radard.messaging, 'log_from_bytes', return_value=cp), \
       patch.object(radard.messaging, 'SubMaster', return_value=source), \
       patch.object(radard.messaging, 'PubMaster', return_value=Captured()), \
       patch.object(radard, 'RadarD', side_effect=create):
    with pytest.raises(StopIteration):
      radard.main()
  assert instances[0].path_aware_low_speed is expected
  assert instances[0].radar_state.leadOne.present is not expected


@pytest.mark.parametrize("speed, expected", [(3.99, True), (4., False), (4.01, False)])
def test_path_lookup_only_below_stationary_override_speed(speed, expected):
  source = turning_source()
  source.data['carState'].vEgo = speed
  source.data['modelV2'].position.y = np.zeros_like(XS).tolist()
  radar = RadarD(path_aware_low_speed=True)
  with patch.object(radard, 'model_path', wraps=model_path) as lookup:
    radar.update(source, source['radarTracks'])
  assert lookup.called == expected
  assert require_value(radar.radar_state).leadOne.present == expected
