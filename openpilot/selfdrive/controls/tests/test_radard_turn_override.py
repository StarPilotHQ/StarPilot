import numpy as np
from types import SimpleNamespace as NS

from openpilot.selfdrive.controls.radard import KalmanParams, Track, get_lead, model_path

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
