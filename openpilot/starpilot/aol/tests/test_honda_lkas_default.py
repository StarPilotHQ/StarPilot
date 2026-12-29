from types import SimpleNamespace

import pytest

from opendbc.car.honda.values import CAR
from openpilot.starpilot.aol.intent import AOL_TOGGLE, AolSettings
from openpilot.starpilot.car.honda.stock_intent import HondaStockCardIntent


def settings(lkas_action=0, lkas_unassigned=True):
  return AolSettings(True, 0., 0, 0, (0, 0, 0), (0, 0, 0), lkas_unassigned=lkas_unassigned) if lkas_action == 0 else \
    AolSettings(True, 0., lkas_action, 0, (0, 0, 0), (0, 0, 0), lkas_unassigned=False)


@pytest.mark.parametrize("car", (CAR.HONDA_ACCORD_11G, CAR.HONDA_ODYSSEY_5G_MMR))
def test_unassigned_lkas_toggles_aol_by_default(car):
  # with no LKAS button action chosen, the press toggles Always On Lateral instead of doing nothing
  assert HondaStockCardIntent(SimpleNamespace(carFingerprint=car), settings()).lkas_action == AOL_TOGGLE


def test_other_hondas_keep_their_unassigned_lkas():
  assert HondaStockCardIntent(SimpleNamespace(carFingerprint=CAR.HONDA_CIVIC_2022), settings()).lkas_action == 0


def test_a_chosen_lkas_action_wins_over_the_default():
  intent = HondaStockCardIntent(SimpleNamespace(carFingerprint=CAR.HONDA_ACCORD_11G), settings(lkas_action=3))
  assert intent.lkas_action == 3
