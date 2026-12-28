from types import SimpleNamespace

from opendbc.car.honda.interface import CarInterface as Honda
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.toyota.interface import CarInterface as Toyota
from opendbc.car.toyota.values import CAR, ToyotaFlags
from openpilot.starpilot.curve_speed.target import ComfortShape
from openpilot.starpilot.longitudinal.corolla_approach import comfort_shape, curve_brake_magnitude


def corolla(hybrid=False):
  cp = Toyota.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  if hybrid:
    cp.flags |= int(ToyotaFlags.HYBRID)
  return cp


def test_only_the_gas_corolla_with_openpilot_longitudinal_is_tuned():
  assert comfort_shape(corolla()) == ComfortShape((0.0026, 0.006), (2.0, 1.8))
  assert curve_brake_magnitude(corolla()) == 1.2

  stock = corolla()
  stock.openpilotLongitudinalControl = False
  dashcam = corolla()
  dashcam.dashcamOnly = True
  others = (corolla(hybrid=True), stock, dashcam, Toyota.get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN),
            Toyota.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2), Toyota.get_non_essential_params(CAR.TOYOTA_HIGHLANDER_TSS2),
            Honda.get_non_essential_params(HONDA.HONDA_CIVIC), SimpleNamespace())
  for cp in others:
    assert comfort_shape(cp) is None
    assert curve_brake_magnitude(cp) is None
