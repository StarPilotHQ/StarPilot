"""Stock SCC buttons follow the configured mapping, independently of PCM MAIN."""
from dataclasses import replace

import pytest

from opendbc.car.structs import car
from openpilot.starpilot.aol.tests.test_forte_intent import params, settings, state
from openpilot.starpilot.car.hyundai.classic_scc_intent import ClassicSccCardIntent
from opendbc.car.hyundai.values import CAR

Button = car.CarState.ButtonEvent.Type


@pytest.mark.parametrize('button', [Button.mainCruise, Button.lkas])
@pytest.mark.parametrize('available', [False, True])
def test_mapped_buttons_toggle_once_without_requiring_stock_main(button, available):
  owner = ClassicSccCardIntent(params(CAR.HYUNDAI_SONATA_HYBRID), settings(main=9))
  def update(events=(), **kwargs):
    owner.update(state(main=available, events=events), fault_active=False, **kwargs)
  update(now_ns=1)
  assert not owner.allowed_latch
  update(((button, True),), now_ns=2)
  assert owner.allowed_latch and not owner.pause_lateral
  update(((button, True),), now_ns=3)
  assert owner.allowed_latch and not owner.pause_lateral
  update(((button, False),), now_ns=4)
  update(((button, True),), now_ns=5)
  assert not owner.allowed_latch and owner.pause_lateral


@pytest.mark.parametrize('button', [Button.mainCruise, Button.lkas])
def test_fault_and_disabled_settings_do_not_arm_mapped_buttons(button):
  configured = settings(main=9)
  for disabled in (False, True):
    owner = ClassicSccCardIntent(params(CAR.HYUNDAI_SONATA_HYBRID), replace(configured, enabled=not disabled))
    owner.update(state(), fault_active=False, now_ns=1)
    owner.update(state(events=((button, True),)), fault_active=not disabled, now_ns=2)
    assert not owner.allowed_latch


@pytest.mark.parametrize('vehicle', [CAR.HYUNDAI_SANTA_FE_2022, CAR.HYUNDAI_SONATA_HYBRID])
@pytest.mark.parametrize('armed', [False, True])
def test_unassigned_main_does_not_toggle_default_lkas_latch(vehicle, armed):
  owner = ClassicSccCardIntent(params(vehicle), settings(lkas=0, main=0))
  owner.update(state(), fault_active=False, now_ns=1)
  if armed:
    owner.update(state(events=((Button.lkas, True),)), fault_active=False, now_ns=2)
    owner.update(state(events=((Button.lkas, False),)), fault_active=False, now_ns=3)
  assert owner.allowed_latch is armed
  for stamp, available, pressed in ((4, False, True), (5, True, False)):
    cs = state(main=available, cruise=available, events=((Button.mainCruise, pressed),))
    cs.gasPressed = True
    owner.update(cs, fault_active=False, now_ns=stamp)
    assert owner.allowed_latch is armed
    assert not owner.pause_lateral
  owner.update(state(main=True, cruise=True, events=((Button.lkas, True),)), fault_active=False, now_ns=6)
  assert owner.allowed_latch is not armed
