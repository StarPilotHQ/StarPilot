from types import SimpleNamespace

from opendbc.car.structs import car
from opendbc.car.toyota.values import ToyotaFlags
from openpilot.starpilot.galaxy.settings import SettingsGateway


class Saved:
  def __init__(self, on):
    self.on = on

  def get_bool(self, key):
    assert key == 'NavAutoDrive'
    return self.on


def setup(cp, on=False):
  gateway = SimpleNamespace(params=Saved(on), _read_context=lambda: SimpleNamespace(cp=cp, parked=True))
  return SettingsGateway.navigation_setup(gateway)


def vehicle(bsm):
  cp = car.CarParams.new_message(brand='toyota', carFingerprint='TOYOTA_COROLLA_TSS2', flags=int(ToyotaFlags.HAS_BSM) if bsm else 0, steerControlType='torque')
  cp.safetyConfigs = [{'safetyModel': 'toyota'}]
  return cp


def test_setup_reports_switch_and_car():
  assert setup(vehicle(True), on=True) == {'enabled': True, 'parked': True, 'supported': True, 'blindSpot': True}
  assert setup(vehicle(False)) == {'enabled': False, 'parked': True, 'supported': True, 'blindSpot': False}


def test_unknown_car_is_not_reported_as_unsupported():
  assert setup(None) == {'enabled': False, 'parked': True, 'supported': None, 'blindSpot': None}
