"""pandad runs the Always On Lateral runtime only for the Honda safety words its policy lists (aol_policy.h).

Drive 2026-12-24: the Accord 11G with alpha long and Always On Lateral ran word 114, which the host and the Panda
accepted but pandad's list did not. pandad never published aolSafetyWire and openpilot showed "Communication
Issue between Processes" for the whole drive, so it could not engage. Every word the host accepts for stock
Always On Lateral must also be one pandad runs.
"""
import re
from pathlib import Path

import pytest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.honda import stock_aol
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR

POLICY = Path(__file__).resolve().parents[2] / "car" / "honda" / "aol_policy.h"


def policy_words(function):
  body = re.search(rf"inline bool {function}\(uint16_t param\) \{{(.*?)\}}", POLICY.read_text(), re.S)
  assert body is not None, function
  return {int(word) for word in re.findall(r"param == (\d+)U", body.group(1))}


def test_pandad_runs_every_host_bosch_word():
  assert set(stock_aol.BOSCH_WORDS) <= policy_words("honda_stock_aol_param")


def test_pandad_runs_every_host_nidec_word():
  assert set(stock_aol.NIDEC_WORDS) <= policy_words("honda_nidec_aol_param")


@pytest.mark.parametrize("alpha", [False, True], ids=["stock", "alpha_long"])
@pytest.mark.parametrize("hybrid", [False, True], ids=["gas", "hybrid"])
def test_accord_11g_marked_word_runs_in_pandad(alpha, hybrid):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  if hybrid:
    fingerprint[0][0x184] = 8
  cp = CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], alpha, False, False)
  cp.fingerprintSource = structs.CarParams.FingerprintSource.fw
  cp.alternativeExperience = 32
  if alpha:
    cp.safetyConfigs[0].safetyParam = 114  # what card sends once Always On Lateral is armed with alpha long
  assert stock_aol.qualified(cp, marked_only=True)
  assert cp.safetyConfigs[0].safetyParam in policy_words("honda_stock_aol_param")
