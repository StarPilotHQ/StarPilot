"""Selected CANFD safety slot, retaining the exact captured-startup topology."""
from functools import lru_cache

from capnp.lib.capnp import _DynamicStructBuilder, _DynamicStructReader

from opendbc.car.structs import CarParams
from opendbc.car.hyundai.values import CAR, HyundaiFlags

# Integer masks avoid constructing IntFlag objects in live 100 Hz admission checks.
_FLAG_CANFD = HyundaiFlags.CANFD.value
_FLAG_CANFD_ALT_BUTTONS = HyundaiFlags.CANFD_ALT_BUTTONS.value
_FLAG_CANFD_ANGLE_STEERING = HyundaiFlags.CANFD_ANGLE_STEERING.value
_FLAG_CANFD_CAMERA_SCC = HyundaiFlags.CANFD_CAMERA_SCC.value
_FLAG_CANFD_LKA_STEER_MSG = HyundaiFlags.CANFD_LKA_STEER_MSG.value
_FLAG_CANFD_LKA_STEER_MSG_ALT = HyundaiFlags.CANFD_LKA_STEER_MSG_ALT.value
_FLAG_CCNC = HyundaiFlags.CCNC.value
_FLAG_EV = HyundaiFlags.EV.value
_FLAG_HYBRID = HyundaiFlags.HYBRID.value

_REQUIRED = _FLAG_CANFD | _FLAG_EV | _FLAG_CANFD_LKA_STEER_MSG

_EXCLUDED = (_FLAG_CANFD_ANGLE_STEERING | _FLAG_CANFD_LKA_STEER_MSG_ALT |
             _FLAG_CANFD_ALT_BUTTONS | _FLAG_CANFD_CAMERA_SCC | _FLAG_CCNC | _FLAG_HYBRID)


STOCK_SLC_MARKER = 0x1000
STOCK_SLC_BASE_WORDS = frozenset(topology | fuel for topology in (0x00, 0x08, 0x10, 0x90) for fuel in (0, 1, 2))
STOCK_SLC_WORDS = frozenset(
  base | aol | STOCK_SLC_MARKER for base in STOCK_SLC_BASE_WORDS for aol in (0, 0x0800)
)


def stock_cruise_base_param(param):
  return param ^ STOCK_SLC_MARKER if param in STOCK_SLC_WORDS else param


def topology_index(cp):
  if len(cp.safetyConfigs) == 1:
    return 0 if cp.safetyConfigs[0].safetyModel == CarParams.SafetyModel.hyundaiCanfd else None
  if len(cp.safetyConfigs) != 2:
    return None
  auxiliary, owner = cp.safetyConfigs
  if (cp.brand != 'hyundai' or cp.carFingerprint not in (CAR.KIA_EV6, CAR.GENESIS_GV70_ELECTRIFIED_1ST_GEN) or
      cp.passive or cp.dashcamOnly or cp.notCar or cp.steerControlType != CarParams.SteerControlType.torque or
      int(cp.flags) & _REQUIRED != _REQUIRED or int(cp.flags) & _EXCLUDED or
      auxiliary.safetyModel != CarParams.SafetyModel.noOutput or auxiliary.safetyParam != 0 or
      owner.safetyModel != CarParams.SafetyModel.hyundaiCanfd):
    return None
  return 1


def _config_index_uncached(cp):
  owner = topology_index(cp)
  if owner is None and len(cp.safetyConfigs) == 2:
    auxiliary, selected = cp.safetyConfigs
    try:
      factory = CAR(cp.carFingerprint)
    except ValueError:
      return None
    if (cp.brand == 'hyundai' and int(factory.config.flags) & _FLAG_CANFD and
        not int(factory.config.flags) & _FLAG_CANFD_ANGLE_STEERING and
        int(cp.flags) & _FLAG_CANFD and not int(cp.flags) & _FLAG_CANFD_ANGLE_STEERING and
        not cp.passive and not cp.dashcamOnly and not cp.notCar and
        cp.steerControlType == CarParams.SteerControlType.torque and
        auxiliary.safetyModel == CarParams.SafetyModel.noOutput and auxiliary.safetyParam == 0 and
        selected.safetyModel == CarParams.SafetyModel.hyundaiCanfd):
      return 1
  if owner != 1:
    return owner
  raw = int(cp.safetyConfigs[owner].safetyParam)
  if cp.openpilotLongitudinalControl and not cp.pcmCruise:
    word = 0x2015 if cp.carFingerprint == CAR.GENESIS_GV70_ELECTRIFIED_1ST_GEN else 0x15
    if raw == word and cp.alternativeExperience == 0:
      return 1
    if cp.carFingerprint in (CAR.KIA_EV6, CAR.GENESIS_GV70_ELECTRIFIED_1ST_GEN) and raw == (word | 0x800) and cp.alternativeExperience == 32:
      return 1
  elif not cp.openpilotLongitudinalControl and cp.pcmCruise and cp.alternativeExperience == 0 and stock_cruise_base_param(raw) in (0x11, 0x811):
    return 1
  return None


@lru_cache(maxsize=32)
def _config_index_for_bytes(key):
  with CarParams.from_bytes(key) as cp:
    return _config_index_uncached(cp)


def config_index(cp):
  if type(cp) in (_DynamicStructBuilder, _DynamicStructReader):
    configs = cp.safetyConfigs
    if len(configs) == 1:
      return 0 if configs[0].safetyModel == CarParams.SafetyModel.hyundaiCanfd else None
    if cp.schema == CarParams.schema and len(configs) == 2:
      try:
        snapshot = cp.copy() if type(cp) is _DynamicStructBuilder else cp.as_builder()
        key = snapshot.to_bytes()
        if len(key) <= 65536:
          return _config_index_for_bytes(key)
      except Exception:
        pass
  return _config_index_uncached(cp)
