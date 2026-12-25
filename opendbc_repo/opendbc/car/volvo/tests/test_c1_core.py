# Handoff 0.61: the validated C1 behaviour is the Alpha Longitudinal core (C1_ALPHA_LONG_CORE), on with OP long and no flag
# files; every other C1 flag file is a dormant dev hook. These tests run with the real core (no flag-matrix narrowing) and NO
# flag file present at all: what the car runs after a clean install with Alpha Longitudinal on.
import pytest

from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, CarControllerParams, VolvoSafetyFlags, volvo_c1_feature_on
from opendbc.car.volvo.tests.test_c1_long import Tko

CCP = CarControllerParams
pytestmark = pytest.mark.production_core

CORE = {CCP.C1_OP_BRAKE_FLAG, CCP.C1_OP_STOP_BRAKE_FLAG, CCP.C1_OP_DEEPEN_FLAG, CCP.C1_OP_FULLSTOP_FLAG,
        CCP.C1_OP_FULLSTOP_HOLD_FLAG, CCP.C1_OP_EARLY_CANCEL_FLAG, CCP.C1_OP_TAKEOVER_FLAG, CCP.C1_GREEN_RESUME_FLAG,
        CCP.C1_RESUME_ASSIST_FLAG}  # Resume Assist with the E4 gates since handoff 0.62
DORMANT = (CCP.C1_OP_C3_FLAG, CCP.C1_OP_CMD_STOP_FLAG, CCP.C1_OP_NO_CLAMP_FLAG, CCP.C1_OP_PULLAWAY_FLAG,
           CCP.C1_OP_PULLAWAY_SPOOF_FLAG, CCP.C1_SS2S_FLAG, CCP.C1_SS2S_ACTUATE_FLAG, CCP.C1_BRAKE_TEST_FLAG)


@pytest.fixture
def no_flag_files(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: False)
  monkeypatch.setattr(carcontroller.os.path, "isfile", lambda path: False)


def v40(alpha):
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  return CarInterface._get_params(cp, CAR.VOLVO_V40, {0: {}, 1: {}, 2: {}}, [], alpha, False, False)


def test_the_core_is_exactly_the_validated_set():
  assert CCP.C1_ALPHA_LONG_CORE == CORE
  assert CCP.C1_AUTO_HOLD_FLAG not in CORE  # Auto Brake Hold stays its own toggle
  assert not CORE & set(DORMANT)


def test_feature_on_follows_alpha_long_not_files(no_flag_files):
  for path in CORE:
    assert volvo_c1_feature_on(path) and volvo_c1_feature_on(path, alpha_long=True)
    assert not volvo_c1_feature_on(path, alpha_long=False)
  for path in DORMANT + (CCP.C1_AUTO_HOLD_FLAG,):
    assert not volvo_c1_feature_on(path)


def test_alpha_long_selects_114_without_a_flag_file(no_flag_files):
  cp = v40(alpha=True)
  assert cp.openpilotLongitudinalControl
  assert cp.safetyConfigs[0].safetyParam == (VolvoSafetyFlags.C1 | VolvoSafetyFlags.C1_LONG | VolvoSafetyFlags.C1_BRAKE_TEST |
                                             VolvoSafetyFlags.C1_TAKEOVER) == 114
  stock = v40(alpha=False)
  assert not stock.openpilotLongitudinalControl and stock.safetyConfigs[0].safetyParam == VolvoSafetyFlags.C1


def test_car_side_arms_the_core_and_nothing_else(no_flag_files):
  tko = Tko()
  cc = tko.drive.cc
  for _ in range(150):  # past the once-a-second flag reads
    tko.step(v=30.)
  assert cc.c1_ob_armed and cc.c1_osb_armed and cc.c1_deepen_armed and cc.c1_fs_armed and cc.c1_fs_hold_armed
  assert cc.c1_early_cancel_armed and cc.c1_tko_armed
  assert not (cc.c1_c3_armed or cc.c1_cmd_stop_enabled or cc.c1_no_clamp or cc.c1_ah_on)


def test_solo_stop_takes_over_with_no_flag_files(no_flag_files):
  # the route 99/9f stop-sign stop: OP brakes for the stop, takes over below 25 km/h and holds, from Alpha Longitudinal alone
  tko = Tko()
  cc = tko.drive.cc
  for _ in range(100):
    tko.step(v=30.)
  for _ in range(5):
    tko.step(v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)
  assert cc.c1_fs_stage >= 1 and cc.c1_tko_scoped
