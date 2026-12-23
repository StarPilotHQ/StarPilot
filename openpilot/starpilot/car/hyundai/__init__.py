import hashlib
import os
from pathlib import Path

from openpilot.common.hardware.hw import Paths


def carnival_stock_hold() -> Path:
  # Volatile across boots, shared across card restarts within this ignition.
  identity = (os.getuid(), os.environ.get("OPENPILOT_PREFIX", ""), os.environ.get("PARAMS_ROOT", ""))
  namespace = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
  return Path(Paths.shm_path()) / f"starpilot-carnival-stock-{namespace}"


def carnival_startup(cp, requested):
  from opendbc.car.hyundai.ecu_startup import stock_copy
  from opendbc.car.hyundai.generic_hda2_startup import qualified
  from opendbc.car.hyundai.values import CAR
  if (requested and cp.carFingerprint == CAR.KIA_CARNIVAL_2025 and qualified(cp) and
      cp.safetyConfigs[0].safetyParam == 0x20B4 and carnival_stock_hold().exists()):
    return stock_copy(cp), False
  return cp, requested


def carnival_refusal_notice() -> Path:
  # Advisory only. Never use this timestamp as authorization to switch profiles.
  return carnival_stock_hold().with_suffix(".refused")
