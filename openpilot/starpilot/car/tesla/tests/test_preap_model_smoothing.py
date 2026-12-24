from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.drive_helpers import smooth_value
from openpilot.starpilot.car.subaru.smoothing import filter_action
from openpilot.starpilot.car.tesla.model_smoothing import PREAP_SMOOTH_SECONDS, seconds


def cp(**kw):
  base = {'brand': 'tesla', 'carFingerprint': 'TESLA_MODEL_S_PREAP', 'passive': False, 'dashcamOnly': False, 'notCar': False}
  return SimpleNamespace(**{**base, **kw})


def test_preap_gets_smoothing():
  assert seconds(cp()) == PREAP_SMOOTH_SECONDS


@pytest.mark.parametrize('kw', ({'carFingerprint': 'TESLA_MODEL_Y'}, {'carFingerprint': 'TESLA_MODEL_S_HW1'},
                                {'brand': 'gm'}, {'passive': True}, {'dashcamOnly': True}, {'notCar': True}))
def test_other_cars_unchanged(kw):
  assert seconds(cp(**kw)) == 0.


def test_filter_touches_curvature_only():
  previous = log.ModelDataV2.Action(desiredCurvature=0., desiredAcceleration=1.)
  action = log.ModelDataV2.Action(desiredCurvature=.01, desiredAcceleration=-.25, shouldStop=True)
  filter_action(action, previous, 10., seconds(cp()))
  assert action.desiredCurvature == pytest.approx(smooth_value(.01, 0., PREAP_SMOOTH_SECONDS))
  assert 0. < action.desiredCurvature < .01
  assert action.desiredAcceleration == -.25 and action.shouldStop
