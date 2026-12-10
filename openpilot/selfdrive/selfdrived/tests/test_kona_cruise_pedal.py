from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.hyundai.non_scc_aol import early_kona_ev_label_profile
from opendbc.car.hyundai.values import CAR
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.selfdrived import selfdrived
from openpilot.starpilot.car.events import event_rules


@pytest.mark.parametrize('gas_before_set', [False, True])
def test_kona_factory_pedal_interaction_is_not_a_cruise_mismatch(monkeypatch, gas_before_set):
  cp = structs.CarParams(carFingerprint=CAR.HYUNDAI_KONA_EV_NON_SCC, brand='hyundai', pcmCruise=True,
                         safetyConfigs=[structs.CarParams.SafetyConfig(safetyModel='hyundai', safetyParam=0x1451)])
  drive = selfdrived.SelfdriveD.__new__(selfdrived.SelfdriveD)
  drive.CP = cp
  drive.car_events = CarEvents(cp)
  drive.events = selfdrived.Events(event_rules(cp))
  drive.kona_label_pedal_guard = early_kona_ev_label_profile(cp)
  drive.kona_factory_pedal_override = False
  drive.cruise_mismatch_counter = 600
  drive.active = drive.enabled = not gas_before_set
  drive.aol_replay = drive.disengage_on_accelerator = drive.nostalgia_enabled = drive.nostalgia_paddle_cancel = False
  monkeypatch.setattr(drive, 'low_speed_advisory', SimpleNamespace(update=lambda *args, **kwargs: False), raising=False)

  class Inputs(SimpleNamespace):
    def __getitem__(self, name):
      return self.messages[name]

  inputs = Inputs(seen={'deviceState': False}, messages={'carControl': structs.CarControl(), 'deviceState': None})
  monkeypatch.setattr(drive, 'sm', inputs, raising=False)
  monkeypatch.setattr(selfdrived, 'advisory_eligible', lambda *args, **kwargs: False)

  before = structs.CarState(canValid=True, gearShifter='drive', gasPressed=gas_before_set,
                            cruiseState={'available': True, 'enabled': not gas_before_set})
  after = structs.CarState(canValid=True, gearShifter='drive', gasPressed=True, blockPcmEnable=True,
                           cruiseState={'available': True, 'enabled': True})
  drive._update_car_event_sample(after, before)
  assert selfdrived.EventName.pcmEnable not in drive.events.names
  if not gas_before_set:
    assert selfdrived.EventName.pedalPressed in drive.events.names
  drive.enabled = False
  drive._update_cruise_mismatch_event(after)
  assert selfdrived.EventName.cruiseMismatch not in drive.events.names
  assert drive.cruise_mismatch_counter == 0

  released = after.as_reader().as_builder()
  released.gasPressed = False
  drive._update_car_event_sample(released, after)
  assert drive.kona_factory_pedal_override
  canceled = structs.CarState(canValid=True, gearShifter='drive', cruiseState={'available': True, 'enabled': False})
  drive._update_car_event_sample(canceled, released)
  assert not drive.kona_factory_pedal_override
  rearmed = structs.CarState(canValid=True, gearShifter='drive', cruiseState={'available': True, 'enabled': True})
  drive.events.clear()
  drive._update_car_event_sample(rearmed, canceled)
  assert selfdrived.EventName.pcmEnable in drive.events.names
  drive.cruise_mismatch_counter = 600
  drive._update_cruise_mismatch_event(rearmed)
  assert selfdrived.EventName.cruiseMismatch in drive.events.names
