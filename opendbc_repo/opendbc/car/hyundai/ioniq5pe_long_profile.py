from math import isfinite
from capnp.lib.capnp import _DynamicStructBuilder, _DynamicStructReader

from opendbc.car import structs
from opendbc.car.hyundai.values import CAR, HyundaiFlags
from opendbc.car.hyundai.ccnc_ev_stock import qualified as pe_stock_qualified, metadata_qualified
from opendbc.car.hyundai.ev9_longitudinal import copy_cp

# The PE-shaped CCNC angle long profile: the ADAS ECU (0x730) is silenced before
# READY and openpilot owns its ECAN/ACAN frames. Ioniq 5 PE is the original
# identity; the HDA II EV6 2025-26 (LKAS_ALT topology) shares the frame set.
STOCK_PARAM = 0x5491
LONG_PARAM = 0x5495
EV6_STOCK_PARAM = 0x7891
EV6_LONG_PARAM = 0x7895
STOCK_PARAMS = {CAR.HYUNDAI_IONIQ_5_PE: STOCK_PARAM, CAR.KIA_EV6_2025: EV6_STOCK_PARAM}
LONG_PARAMS = {CAR.HYUNDAI_IONIQ_5_PE: LONG_PARAM, CAR.KIA_EV6_2025: EV6_LONG_PARAM}

# EV6 HDA II carries the PE transport flags except CCNC (its cluster frames come from the ADAS ECU).
EV6_REQUIRED_FLAGS = (HyundaiFlags.CANFD | HyundaiFlags.EV | HyundaiFlags.CANFD_ANGLE_STEERING |
                      HyundaiFlags.CANFD_LKA_STEER_MSG | HyundaiFlags.CANFD_LKA_STEER_MSG_ALT)
_IGNORED_EV_GEAR_FLAGS = HyundaiFlags.CANFD_ALT_GEARS | HyundaiFlags.CANFD_ALT_GEARS_2


def is_ev6(cp) -> bool:
  return cp.carFingerprint == CAR.KIA_EV6_2025


def _ev6_metadata_qualified(cp) -> bool:
  return (is_ev6(cp) and cp.brand == "hyundai" and not (cp.notCar or cp.passive or cp.dashcamOnly) and
          int(cp.flags) & ~int(_IGNORED_EV_GEAR_FLAGS) == int(EV6_REQUIRED_FLAGS) and
          len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hyundaiCanfd)


def ev6_stock_qualified(cp) -> bool:
  return (_ev6_metadata_qualified(cp) and not cp.openpilotLongitudinalControl and cp.pcmCruise and
          cp.alternativeExperience == 0 and cp.safetyConfigs[0].safetyParam == EV6_STOCK_PARAM)


def stock_qualified(cp) -> bool:
  return ev6_stock_qualified(cp) if is_ev6(cp) else pe_stock_qualified(cp)


def required(cp):
  if is_ev6(cp):
    # Only the HDA II LKAS_ALT topology is a PE-shaped long candidate; HDA I EV6 long is ev6_startup.
    return bool(cp.openpilotLongitudinalControl and cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT and
                cp.flags & HyundaiFlags.CANFD_ANGLE_STEERING)
  return cp.carFingerprint == CAR.HYUNDAI_IONIQ_5_PE and cp.openpilotLongitudinalControl


def candidate(stock, *, enabled, is_release):
  if (not enabled or is_release or stock.carFingerprint not in LONG_PARAMS or
      not stock.alphaLongitudinalAvailable or not stock_qualified(stock)):
    return None
  cp = copy_cp(stock)
  cp.alphaLongitudinalAvailable = True
  cp.openpilotLongitudinalControl = True
  cp.pcmCruise = False
  cp.safetyConfigs[0].safetyParam = LONG_PARAMS[stock.carFingerprint]
  cp.deprecated.startingState = True
  cp.deprecated.startAccel = 1.0
  cp.deprecated.vEgoStarting = 0.4
  cp.deprecated.vEgoStopping = 0.3
  cp.longitudinalActuatorDelay = 0.35
  cp.deprecated.stoppingDecelRate = 0.4
  return cp


def qualified(cp):
  from opendbc.car.hyundai.adas_drv_interceptor import base_safety_param
  if cp.carFingerprint not in LONG_PARAMS:
    return False
  # No always-on lateral (alternativeExperience 32) for the EV6 HDA II profile yet.
  allowed_experience = (0,) if is_ev6(cp) else (0, 32)
  if (not required(cp) or cp.pcmCruise or not cp.alphaLongitudinalAvailable or
      cp.alternativeExperience not in allowed_experience or len(cp.safetyConfigs) != 1 or
      base_safety_param(cp.safetyConfigs[0].safetyParam) != LONG_PARAMS[cp.carFingerprint] or
      cp.steerControlType != structs.CarParams.SteerControlType.angle):
    return False
  deprecated = cp.deprecated
  if (not deprecated.startingState or not all(isfinite(value) for value in (deprecated.startAccel, deprecated.vEgoStarting, deprecated.vEgoStopping,
                                             deprecated.stoppingDecelRate, cp.longitudinalActuatorDelay)) or
      abs(deprecated.startAccel - 1.) > 1e-6 or abs(deprecated.vEgoStarting - .4) > 1e-6 or
      abs(deprecated.vEgoStopping - .3) > 1e-6 or abs(deprecated.stoppingDecelRate - .4) > 1e-6 or
      abs(cp.longitudinalActuatorDelay - .35) > 1e-6):
    return False
  if type(cp) in (_DynamicStructBuilder, _DynamicStructReader) and cp.schema == structs.CarParams.schema:
    return _ev6_metadata_qualified(cp) if is_ev6(cp) else metadata_qualified(cp)
  stock = copy_cp(cp)
  stock.alternativeExperience = 0
  stock.openpilotLongitudinalControl = False
  stock.pcmCruise = True
  stock.alphaLongitudinalAvailable = False
  stock.safetyConfigs[0].safetyParam = STOCK_PARAMS[cp.carFingerprint]
  return stock_qualified(stock)
