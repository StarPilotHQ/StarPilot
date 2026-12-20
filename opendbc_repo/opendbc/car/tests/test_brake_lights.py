import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, CanData
from opendbc.car.brake_lights import SOURCES
from opendbc.car.car_helpers import interfaces
from opendbc.car.values import PLATFORMS


def interface_for(name):
  cls = interfaces[name]
  return cls(cls.get_non_essential_params(name))


@pytest.mark.parametrize("name", [name for name, car in PLATFORMS.items() if car.config.dbc_dict.get(Bus.pt) in SOURCES])
def test_vehicle_lamp_status(name):
  interface = interface_for(name)
  reader = interface.brake_light_reader
  assert reader is not None
  assert reader.parser not in interface.can_parsers.values()
  assert interface.CS.brake_lights is None

  source = reader.source
  packer = CANPacker(reader.parser.dbc_name)
  bus = interface.can_parsers[source.bus].bus
  for index, active in enumerate([False, True, False]):
    msg = packer.make_can_msg(source.message, bus, {source.signal: int(active)})
    stamp = 1_000_000_000 + index * 100_000_000
    interface.update([(stamp, [msg])])
    assert interface.CS.brake_lights is active
    interface.update([(stamp + 50_000_000, [])])
    assert interface.CS.brake_lights is active
  interface.update([(stamp + source.max_age_ns + 1, [])])
  assert interface.CS.brake_lights is None


@pytest.mark.parametrize("name, bus, message, other", [
  ("JEEP_CHEROKEE_5TH_GEN", 0, "BRAKE_2", {"BRAKE_HUMAN": 1, "BRAKE_TORQUE": 1}),
  ("HYUNDAI_SONATA", 0, "TCS13", {"DriverOverride": 2, "ACC_REQ": 1}),
  ("NISSAN_ALTIMA", 1, "DOORS_LIGHTS", {"USER_BRAKE_PRESSED": 1}),
  ("NISSAN_ROGUE", 0, "DOORS_LIGHTS", {"USER_BRAKE_PRESSED": 1}),
  ("SUBARU_IMPREZA", 0, "Brake_Pedal", {"Brake_Pedal": 1}),
  ("SUBARU_OUTBACK_PREGLOBAL", 0, "Stalk", {"Headlights": 1, "Runlights": 1}),
  ("VOLKSWAGEN_PASSAT_NMS", 0, "Gate_Komf_1", {"GK1_BLS_ILM": 1, "GK1_BLS_AAG": 1}),
  ("VOLKSWAGEN_GOLF_MK7", 1, "Licht_hinten_01", {"LH_Bremsl_li_def": 1}),
  ("AUDI_Q5_MK1", 1, "Licht_hinten_01", {"LH_Bremsl_re_def": 1}),
  ("VOLKSWAGEN_ID4_MK1", 0, "Licht_hinten_01", {"LH_Bremsl_li_def": 1}),
])
def test_only_lamp_bit_on_vehicle_bus_counts(name, bus, message, other):
  reader = interface_for(name).brake_light_reader
  packer = CANPacker(reader.parser.dbc_name)
  addr, data, _ = packer.make_can_msg(message, bus, other)
  assert reader.update([(10, [CanData(addr, data, bus + 128)])]) is None
  assert reader.update([(20, [CanData(addr, data, 2)])]) is None
  assert reader.update([(30, [CanData(addr, data[:-1], bus)])]) is None
  assert reader.update([(40, [CanData(addr, data, bus)])]) is False


@pytest.mark.parametrize("name", ["RIVIAN_R1", "TESLA_MODEL_3", "HYUNDAI_IONIQ_5", "NISSAN_LEAF",
                                  "TOYOTA_PRIUS", "HONDA_CIVIC", "JEEP_GRAND_CHEROKEE"])
def test_no_substitution_for_missing_status(name):
  interface = interface_for(name)
  assert interface.brake_light_reader is None
  assert interface.CS.brake_lights is None
