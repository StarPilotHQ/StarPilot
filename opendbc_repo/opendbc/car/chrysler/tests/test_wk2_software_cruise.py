"""WK2 stock-set SoT helpers: fingerprint selection and planner unit bridge."""

import unittest
from types import SimpleNamespace

from opendbc.car.chrysler.software_cruise import RATIO_MAX, planner_target_mps, selected
from opendbc.car.chrysler.values import CAR


def _cp(**kwargs):
  values = dict(brand='chrysler', carFingerprint=CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD,
                openpilotLongitudinalControl=True, pcmCruise=False)
  values.update(kwargs)
  return SimpleNamespace(**values)


class TestWk2SoftwareCruise(unittest.TestCase):
  def test_selected_only_for_wk2_alpha_long(self):
    self.assertTrue(selected(_cp()))
    self.assertFalse(selected(_cp(openpilotLongitudinalControl=False, pcmCruise=True)))
    self.assertFalse(selected(_cp(carFingerprint='CHRYSLER_PACIFICA_2018')))
    self.assertFalse(selected(None))

  def test_planner_converts_cluster_set_into_wheel_speed(self):
    # 60 kph cluster, wheel speed 8.7% low: planner target follows wheel speed so the cluster holds 60.
    cluster = 60.0 / 3.6
    wheel = cluster / 1.087
    target = planner_target_mps(cluster, wheel, cluster)
    self.assertAlmostEqual(target, wheel, delta=1e-6)

  def test_invalid_ratio_lowers_the_target(self):
    cluster = 60.0 / 3.6
    self.assertAlmostEqual(planner_target_mps(cluster, 10.0, 0.0), cluster / RATIO_MAX)
    self.assertAlmostEqual(planner_target_mps(cluster, 10.0, 20.0), cluster / RATIO_MAX)


if __name__ == '__main__':
  unittest.main()
