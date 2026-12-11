from math import isfinite
from capnp.lib.capnp import _DynamicStructBuilder, _DynamicStructReader

from opendbc.car import structs
from opendbc.car.hyundai.values import CAR, EV6_2026_HDA2_CAMERA_FW, EV6_2026_HDA2_RADAR_FW
from opendbc.car.hyundai.ccnc_ev_stock import qualified as stock_qualified, metadata_qualified
from opendbc.car.hyundai.ev9_longitudinal import copy_cp

STOCK_PARAM = 0x5491
LONG_PARAM = 0x5495
WIND_STOCK_PARAM = 0x7891
WIND_LONG_PARAM = 0x7895


def wind_firmware(cp):
  expected = {("fwdCamera", 0x7c4, EV6_2026_HDA2_CAMERA_FW),
              ("fwdRadar", 0x7d0, EV6_2026_HDA2_RADAR_FW),
              ("adas", 0x730, b"\xf1\x00CV1 FBL6 1.00 1.03 250923")}
  return (cp.carFingerprint == CAR.KIA_EV6_2025 and not cp.fuzzyFingerprint and
          expected <= {(str(fw.ecu), fw.address, bytes(fw.fwVersion)) for fw in cp.carFw if fw.subAddress == 0})


def wind_long(cp):
  return (wind_firmware(cp) and len(cp.safetyConfigs) == 1 and
          cp.safetyConfigs[0].safetyParam == WIND_LONG_PARAM)


def required(cp):

  return cp.openpilotLongitudinalControl and (cp.carFingerprint == CAR.HYUNDAI_IONIQ_5_PE or wind_long(cp))


def candidate(stock, *, enabled, is_release):
  wind = wind_firmware(stock)
  if (not enabled or is_release or not (stock.carFingerprint == CAR.HYUNDAI_IONIQ_5_PE or wind) or
      not stock.alphaLongitudinalAvailable or not stock_qualified(stock)):
    return None
  cp = copy_cp(stock)
  cp.alphaLongitudinalAvailable = True
  cp.openpilotLongitudinalControl = True
  cp.pcmCruise = False
  cp.safetyConfigs[0].safetyParam = WIND_LONG_PARAM if wind else LONG_PARAM
  if wind:
    cp.radarUnavailable = True
  cp.deprecated.startingState = True
  cp.deprecated.startAccel = 1.0
  cp.deprecated.vEgoStarting = 0.4
  cp.deprecated.vEgoStopping = 0.3
  cp.longitudinalActuatorDelay = 0.35
  cp.deprecated.stoppingDecelRate = 0.4
  return cp


def qualified(cp):
  from opendbc.car.hyundai.adas_drv_interceptor import base_safety_param
  wind = wind_long(cp)
  if (not required(cp) or cp.pcmCruise or not cp.alphaLongitudinalAvailable or
      cp.alternativeExperience not in ((0,) if wind else (0, 32)) or len(cp.safetyConfigs) != 1 or
      (wind and not cp.radarUnavailable) or
      base_safety_param(cp.safetyConfigs[0].safetyParam) != (WIND_LONG_PARAM if wind else LONG_PARAM) or
      cp.steerControlType != structs.CarParams.SteerControlType.angle):
    return False
  deprecated = cp.deprecated
  if (not deprecated.startingState or not all(isfinite(value) for value in (deprecated.startAccel, deprecated.vEgoStarting, deprecated.vEgoStopping,
                                             deprecated.stoppingDecelRate, cp.longitudinalActuatorDelay)) or
      abs(deprecated.startAccel - 1.) > 1e-6 or abs(deprecated.vEgoStarting - .4) > 1e-6 or
      abs(deprecated.vEgoStopping - .3) > 1e-6 or abs(deprecated.stoppingDecelRate - .4) > 1e-6 or
      abs(cp.longitudinalActuatorDelay - .35) > 1e-6):
    return False
  if not wind and type(cp) in (_DynamicStructBuilder, _DynamicStructReader) and cp.schema == structs.CarParams.schema:
    return metadata_qualified(cp)
  stock = copy_cp(cp)
  stock.alternativeExperience = 0
  stock.openpilotLongitudinalControl = False
  stock.pcmCruise = True
  stock.alphaLongitudinalAvailable = False
  stock.safetyConfigs[0].safetyParam = WIND_STOCK_PARAM if wind else STOCK_PARAM
  return stock_qualified(stock)
