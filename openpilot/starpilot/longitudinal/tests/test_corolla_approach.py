from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car.honda.interface import CarInterface as Honda
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.hyundai.interface import CarInterface as Hyundai
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.interface import CarInterface as Toyota
from opendbc.car.toyota.values import CAR, ToyotaFlags
from openpilot.selfdrive.controls.lib import longitudinal_planner as module
from openpilot.starpilot.curve_speed.target import ComfortShape
from openpilot.starpilot.longitudinal.corolla_approach import comfort_shape, curve_brake_magnitude, navigation_brake_magnitude
from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import DRIVE, Frame, NOW


def corolla(hybrid=False):
  cp = Toyota.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  if hybrid:
    cp.flags |= int(ToyotaFlags.HYBRID)
  return cp


def test_only_the_gas_corolla_with_openpilot_longitudinal_is_tuned():
  assert comfort_shape(corolla()) == ComfortShape((0.0026, 0.006), (2.0, 1.8))
  assert curve_brake_magnitude(corolla()) == 1.2
  assert navigation_brake_magnitude(corolla()) == 1.5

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
    assert navigation_brake_magnitude(cp) is None


def test_navigation_turn_approach_brakes_firmer_on_the_gas_corolla_only():
  ioniq = Hyundai.get_non_essential_params(HYUNDAI.HYUNDAI_IONIQ_6)
  ioniq.openpilotLongitudinalControl = True
  floors = {}
  for name, cp in (('corolla', corolla()), ('hybrid', corolla(hybrid=True)), ('ioniq', ioniq)):
    planner = module.LongitudinalPlanner(cp, init_v=20.)
    lowest = 0.
    for tick in range(60):
      frame = Frame()
      now = NOW + tick * 50_000_000
      frame['carState'].vEgo = 20.
      frame['carState'].gearShifter = 'drive'
      frame.logMonoTime = dict.fromkeys(frame, now)
      with patch.object(module, 'navigation_ceiling', return_value=10.):
        planner.update(frame, now_ns=now, drive_id=DRIVE, traffic_mode=False)
      lowest = min(lowest, float(planner.a_cruise))
    floors[name] = lowest
  assert abs(floors['corolla'] + 1.5) < 1e-6
  assert abs(floors['hybrid'] + 1.) < 1e-6
  assert abs(floors['ioniq'] + 1.) < 1e-6
