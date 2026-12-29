"""XNOR Raven harness, adapted from xnor-tech/opendbc 6f035f1c (MIT)."""
from opendbc.can import CANParser
from opendbc.car import Bus, get_safety_config, structs
from opendbc.car.tesla.discovery import RAVEN_LAYOUT
from opendbc.car.tesla.fingerprints import FW_VERSIONS
from opendbc.car.tesla.values import CAR, DBC, TeslaSafetyFlags


def get_raven_params(ret, fingerprint, car_fw, alpha_long):
  model = structs.CarParams.SafetyModel
  eps = structs.CarParams.Ecu.eps
  supported = FW_VERSIONS[CAR.TESLA_MODEL_S_HW3][eps, 0x730, None]
  identity = {fw.fwVersion for fw in car_fw if fw.ecu == eps and fw.address == 0x730 and fw.bus == 0 and not fw.subAddress}
  wired = all(fingerprint.get(bus, {}).get(addr) == size for (bus, addr), size in RAVEN_LAYOUT.items())
  ret.dashcamOnly = not (wired and len(identity) == 1 and identity.issubset(supported))
  ret.steerLimitTimer = 0.4
  ret.steerActuatorDelay = 0.1
  ret.steerAtStandstill = True
  ret.steerControlType = structs.CarParams.SteerControlType.angle
  ret.radarUnavailable = not wired
  ret.pcmCruise = True
  ret.alphaLongitudinalAvailable = not ret.dashcamOnly
  ret.openpilotLongitudinalControl = alpha_long and not ret.dashcamOnly
  ret.safetyConfigs = [get_safety_config(model.noOutput)] if ret.dashcamOnly else [
    get_safety_config(model.tesla, int(TeslaSafetyFlags.RAVEN)),
    get_safety_config(model.tesla, int(TeslaSafetyFlags.RAVEN_POWERTRAIN) | int(alpha_long)),
  ]
  return ret


def get_raven_can_parsers():
  dbc = DBC[CAR.TESLA_MODEL_S_HW3]
  return {
    Bus.party: CANParser(dbc[Bus.party], [("EPAS_sysStatus", 100)], 0),
    Bus.chassis: CANParser(dbc[Bus.chassis], [("ESP_B", 50), ("BrakeMessage", 50), ("DI_state", 10),
      ("STW_ANGLHP_STAT", 100), ("DI_torque2", 100), ("GTW_carState", 10), ("RCM_status", 10)], 1),
    Bus.ap_party: CANParser(dbc[Bus.party], [("DAS_steeringControl", 50), ("APS_eacMonitor", 10)], 2),
    Bus.pt: CANParser(dbc[Bus.pt], [("DI_torque1", 100), ("BrakeMessage", 50), ("DI_state", 10)], 4),
    Bus.adas: CANParser(dbc[Bus.pt], [("DAS_control", 25)], 6),
  }
