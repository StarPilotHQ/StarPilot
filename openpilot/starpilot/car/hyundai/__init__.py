import hashlib
import os
import time
from pathlib import Path

from openpilot.common.hardware.hw import Paths


def carnival_stock_hold() -> Path:
  # Volatile across boots, shared across card restarts within this ignition.
  identity = (os.getuid(), os.environ.get("OPENPILOT_PREFIX", ""), os.environ.get("PARAMS_ROOT", ""))
  namespace = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
  return Path(Paths.shm_path()) / f"starpilot-carnival-stock-{namespace}"


def _carnival_parked(stock, recv):
  from opendbc.car import Bus, structs
  from opendbc.car.hyundai.interface import CarInterface

  # Observe the factory bus before publishing CarParams. No diagnostic or control TX.
  monitor = CarInterface(stock)
  parser = monitor.can_parsers[Bus.pt]
  start = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
  for _ in range(30):
    packets = [(p.log_mono_time_ns, p) for p in recv(True) if p.log_mono_time_ns > start]
    now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if now - start > 300_000_000:
      break
    if not packets:
      continue
    state = monitor.update(packets)
    if state.canValid and not state.canTimeout and all(
        start < ts <= now and now - ts <= 50_000_000 for ts in
        (parser.ts_nanos[monitor.CS.gear_msg_canfd]["GEAR"], parser.ts_nanos["WHEEL_SPEEDS"]["WHL_SpdFLVal"])):
      return state.standstill and state.gearShifter == structs.CarState.GearShifter.park and not (
        state.accFaulted or state.cruiseState.enabled)
  return False


def carnival_startup(cp, requested, recv=None):
  from opendbc.car.hyundai.ecu_startup import stock_copy
  from opendbc.car.hyundai.generic_hda2_startup import qualified
  from opendbc.car.hyundai.values import CAR
  if (requested and len(cp.safetyConfigs) == 1 and (cp.carFingerprint, cp.safetyConfigs[0].safetyParam) in (
      (CAR.KIA_CARNIVAL_2025, 0x20B4), (CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6)) and qualified(cp)):
    from openpilot.common.swaglog import cloudlog
    if carnival_stock_hold().exists():
      cloudlog.event("carnival_stock_fallback", reason="adas_conditions_not_correct", service=0x28, response=0x22)
      return stock_copy(cp), False
    if cp.carFingerprint == CAR.KIA_CARNIVAL_2025 and recv is not None:
      stock = stock_copy(cp)
      if not _carnival_parked(stock, recv):
        cloudlog.event("carnival_stock_fallback", reason="park_not_confirmed")
        return stock, False
  return cp, requested
