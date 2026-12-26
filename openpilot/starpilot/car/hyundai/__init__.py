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
  if (requested and len(cp.safetyConfigs) == 1 and (cp.carFingerprint, cp.safetyConfigs[0].safetyParam) in (
      (CAR.KIA_CARNIVAL_2025, 0x20B4), (CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6)) and qualified(cp) and carnival_stock_hold().exists()):
    # The refusal and factory SCC recovery happened in a separate, often unuploaded route.
    from openpilot.common.swaglog import cloudlog
    cloudlog.event("carnival_stock_fallback", reason="adas_conditions_not_correct", service=0x28, response=0x22)
    return stock_copy(cp), False
  return cp, requested
