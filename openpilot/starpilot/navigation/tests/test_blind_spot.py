from types import SimpleNamespace as NS

import pytest

from opendbc.car.byd.values import CAR as BYD
from opendbc.car.car_helpers import interfaces
from opendbc.car.chrysler.values import CAR as CHRYSLER
from opendbc.car.ford.values import CAR as FORD
from opendbc.car.gm.values import CAR as GM, VOLT_BSM_CAR
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.leapmotor.values import CAR as LEAPMOTOR
from opendbc.car.nissan.values import CAR as NISSAN
from opendbc.car.rivian.values import CAR as RIVIAN
from opendbc.car.subaru.values import CAR as SUBARU
from opendbc.car.tesla.values import CAR as TESLA
from opendbc.car.toyota.values import CAR as TOYOTA
from opendbc.car.volkswagen.values import CAR as VOLKSWAGEN
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.starpilot.navigation.blind_spot import FLAGS, blind_spot_sensors


def params(car, messages=()):
  fingerprint = {bus: dict.fromkeys(messages, 8) for bus in range(8)}
  return interfaces[car].get_params(car, fingerprint, [], False, False, False).as_reader()


@pytest.mark.parametrize('car,messages', [
  (CHRYSLER.CHRYSLER_PACIFICA_2020, (0x2d0,)), (FORD.FORD_ESCAPE_MK4, (0x3A6, 0x3A7)), (GM.CHEVROLET_BOLT_EUV, (0x142,)),
  (HONDA.HONDA_CRV_5G, (0x12f8bfa7,)), (SUBARU.SUBARU_FORESTER, (0x228,)), (VOLKSWAGEN.VOLKSWAGEN_GOLF_MK7, (0x30F,)),
  (HYUNDAI.HYUNDAI_SONATA, (0x58b,)),
])
def test_found_only_when_the_car_sends_them(car, messages):
  assert blind_spot_sensors(params(car, messages))
  assert not blind_spot_sensors(params(car))


def test_cars_that_always_send_them():
  assert blind_spot_sensors(params(TESLA.TESLA_MODEL_3))
  assert blind_spot_sensors(params(BYD.BYD_ATTO_3))


@pytest.mark.parametrize('car', [*sorted(VOLT_BSM_CAR), TESLA.TESLA_MODEL_S_PREAP, LEAPMOTOR.LEAPMOTOR_B10, NISSAN.NISSAN_LEAF, next(iter(RIVIAN))])
def test_unproven_cars_count_as_without(car):
  assert not blind_spot_sensors(params(car, (0x142,)))


def test_corolla_is_unchanged_and_no_car_has_none():
  cp = interfaces[TOYOTA.TOYOTA_COROLLA_TSS2].get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  assert blind_spot_sensors(cp.as_reader()) == bool(cp.flags & FLAGS['toyota'])
  assert not blind_spot_sensors(None)


def test_without_sensors_the_driver_signals_and_nudges():
  helper = DesireHelper()
  cs = NS(vEgo=25., leftBlinker=False, rightBlinker=False, leftBlindspot=False, rightBlindspot=False, steeringPressed=False,
          steeringTorque=0., brakePressed=False)

  def run(frames):
    for _ in range(frames):
      helper.update(cs, True, 1., nav_request=0, now_ns=1, auto_evidence=True, engaged=True)
    return helper.desire

  assert run(40) == log.Desire.none
  cs.rightBlinker = True
  assert run(200) == log.Desire.none
  cs.steeringPressed, cs.steeringTorque = True, -1.
  assert run(2) == log.Desire.laneChangeRight
