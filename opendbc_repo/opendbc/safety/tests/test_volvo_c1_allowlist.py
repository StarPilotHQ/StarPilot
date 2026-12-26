"""Guards for the three silent ways a StarPilot rebase can take the V40 off its own safety hooks (7.1.2: handoff §0.22).
Each one built and booted, then gave noOutput or the wrong hooks on the car with nothing in the logs but controlsMismatch:
1. safety.h's SAFETY_VOLVO allowlist: a param it doesn't list falls back to noOutput (set_safety_hooks -1).
2. volvo_dispatch.h: a C1 param it doesn't select runs the CMA hooks, and 7.1.2's dispatch sent C1 no fwd hook (fwd
   hard-coded false), no optional_rx and no get_counter. Without fwd the camera's frames reach the car beside OP's; without
   optional_rx OP has no camera templates, so every OP 0x160/0x280 is refused.
3. volvo_c1.h's bus names: 7.1.2 renamed VOLVO_MAIN_BUS/VOLVO_PARTY_BUS to VOLVO_C1_PT_BUS/VOLVO_C1_CAM_BUS (a
   _Static_assert there keeps the aliases equal; the rx tests below fail if a check lands on the wrong bus)."""
import re
from pathlib import Path

import pytest
from opendbc.car import structs
from opendbc.car.volvo.values import VolvoSafetyFlags
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_volvo_c1 import VOLVO_ADMITTED, packet
from opendbc.safety.tests.test_volvo_c1_long import ACC_REQUEST, REQUEST, with_request
from opendbc.safety.tests.test_volvo_c1_v40 import STOCK_BTN, brake_light, rx, tx

lib = libsafety_py.libsafety
VOLVO = int(structs.CarParams.SafetyModel.volvo)
F = VolvoSafetyFlags
C1_PARAMS = {
  F.C1: F.C1.value,
  F.C1 | F.C1_LONG: 18,
  F.C1 | F.C1_LONG | F.C1_BRAKE_TEST: 50,
  F.C1 | F.C1_LONG | F.C1_BRAKE_TEST | F.C1_TAKEOVER: 114,
  F.C1 | F.C1_LONG | F.C1_BRAKE_TEST | F.C1_PULLAWAY: 178,
}
SAFETY_H = Path(__file__).parents[1] / "safety.h"


def _hooks(param):
  lib.set_alternative_experience(0)
  assert lib.set_safety_hooks(VOLVO, param) == 0, param
  lib.init_tests()
  lib.set_timer(1_000_000)


def test_c1_flags_compose_to_the_admitted_params():
  for flags, param in C1_PARAMS.items():
    assert int(flags) == param
  assert set(C1_PARAMS.values()) | {0, F.EUCD.value} == set(VOLVO_ADMITTED)


def test_safety_h_lists_exactly_the_admitted_params():
  src = SAFETY_H.read_text()
  guard = src[src.index("(mode == SAFETY_VOLVO) && (param"):]
  guard = guard[:guard.index("{")]
  assert {int(n) for n in re.findall(r"param != (\d+)U", guard)} == set(VOLVO_ADMITTED)


@pytest.mark.parametrize("param", sorted(C1_PARAMS.values()))
def test_c1_param_reaches_the_c1_rx_checks(param):
  # C1's own required frames make the config valid on bus 0/2; under CMA (or swapped buses) they never would
  _hooks(param)
  for index in range(1, 30):
    lib.set_timer(1_000_000 + index * 10_000)
    rx('PSCM1', 0, {'SteeringAngleServo': 0})
    rx('FSM0', 2, {'ACCStatusActive': 1})
    rx('PedalandBrake', 0, {})
    rx('VehicleSpeed1', 0, {'VehicleSpeed': 0})
    rx('BrakeMessages', 0, {})
    rx('CEM0', 0, {})
    brake_light(False)
    lib.safety_tick()
  assert lib.safety_config_valid(), param


@pytest.mark.parametrize("param", sorted(C1_PARAMS.values()))
def test_c1_param_reaches_the_c1_fwd_hook(param):
  # the Resume relay holds the car's own CCButtons back from the camera: volvo_c1_fwd_hook, through the dispatch
  _hooks(param)
  brake_light(False)
  rx('VehicleSpeed1', 0, {'VehicleSpeed': 0})
  rx('PedalandBrake', 0, {'AccPedal': 0})
  rx('FSM0', 2, {'ACCStatusActive': 1, 'ACCStatusOnOff': 1})
  rx('BrakeMessages', 0, {'BrakeStatus': 0, 'BrakeHold': 1})
  lib.set_controls_allowed(True)
  rx('CCButtons', 0, STOCK_BTN)
  assert lib.safety_fwd_hook(0, 0x10) == 2
  assert tx('CCButtons', 0, {**STOCK_BTN, 'ACCResumeBtn': 1}), param
  assert lib.safety_fwd_hook(0, 0x10) == -1, param


@pytest.mark.parametrize("param", [18, 50, 114, 178])
def test_c1_long_param_reaches_the_c1_optional_rx(param):
  # OP's 0x160 must copy a camera frame that only volvo_c1_optional_rx stores; then volvo_c1_fwd_hook holds the camera's back
  _hooks(param)
  lib.set_controls_allowed(True)
  assert not lib.safety_tx_hook(packet((ACC_REQUEST, with_request(REQUEST, 0), 0)))
  lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))
  assert lib.safety_tx_hook(packet((ACC_REQUEST, with_request(REQUEST, 0), 0))), param
  assert lib.safety_fwd_hook(2, ACC_REQUEST) == -1, param


def test_aol_profiles_are_admitted():
  # pandad's AOL list (aol_policy.h, tied to aol.py by test_aol.py) must never name a param safety.h refuses
  header = (Path(__file__).parents[4] / "openpilot/starpilot/car/volvo/aol_policy.h").read_text()
  body = header[header.index("volvo_aol_param"):header.index("}")]
  aol = {int(n) for n in re.findall(r"param == (\d+)U", body)}
  assert aol and aol <= set(VOLVO_ADMITTED)
