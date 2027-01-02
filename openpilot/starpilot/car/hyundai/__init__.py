import hashlib
import json
import os
import time
from pathlib import Path

from openpilot.common.hardware.hw import Paths


def carnival_stock_hold() -> Path:
  # Volatile across boots, shared across card restarts within this ignition.
  identity = (os.getuid(), os.environ.get("OPENPILOT_PREFIX", ""), os.environ.get("PARAMS_ROOT", ""))
  namespace = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
  return Path(Paths.shm_path()) / f"starpilot-carnival-stock-{namespace}"


def carnival_request_snapshot(cs, packets, now_ns):
  # Keep the raw gear-frame word. Its relationship to engine speed is inferred, not an admission signal.
  word = next((int.from_bytes(data[16:18], "little") for ts, frames in reversed(packets or [])
               if 0 <= now_ns - ts <= 50_000_000 for addr, data, bus in frames
               if bus == 1 and addr == 0x40 and len(data) == 32), None)
  return json.dumps({"boot_ms": now_ns // 1_000_000, "gear": str(cs.gearShifter), "standstill": cs.standstill,
                     "brake": cs.brakePressed, "gas": cs.gasPressed, "gear_alt_word16": word})


def _carnival_parked(stock, recv, local=None):
  from opendbc.car import Bus, structs
  from opendbc.car.hyundai.interface import CarInterface

  # Observe the factory bus before publishing CarParams. No diagnostic or control TX.
  monitor = CarInterface(stock)
  parser = monitor.can_parsers[Bus.pt]
  start = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
  attempts = 50 if local is not None else 30  # Allow two consecutive 5 Hz motion frames.
  for _ in range(attempts):
    packets = [(p.log_mono_time_ns, p) for p in recv(True) if p.log_mono_time_ns > start]
    now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if now - start > attempts * 10_000_000:
      break
    if not packets:
      continue
    state = monitor.update(packets)
    if local is not None:
      local.observe(packets, now)
      if not local.current(now):
        continue
    if state.canValid and not state.canTimeout and all(
        start < ts <= now and now - ts <= 50_000_000 for ts in
        (parser.ts_nanos[monitor.CS.gear_msg_canfd]["GEAR"], parser.ts_nanos["WHEEL_SPEEDS"]["WHL_SpdFLVal"])):
      return state.standstill and state.gearShifter == structs.CarState.GearShifter.park and not (
        state.accFaulted or state.cruiseState.enabled)
  return False


def carnival_startup(cp, requested, recv=None):
  from opendbc.car.hyundai.ecu_startup import stock_copy
  from opendbc.car.hyundai.generic_hda2_startup import CarnivalLocalCan, carnival_local_can, qualified
  from opendbc.car.hyundai.values import CAR
  if (requested and len(cp.safetyConfigs) == 1 and (cp.carFingerprint, cp.safetyConfigs[0].safetyParam) in (
      (CAR.KIA_CARNIVAL_2025, 0x20B4), (CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6), (CAR.KIA_SORENTO_2024, 0xB4)) and qualified(cp)):
    from openpilot.common.swaglog import cloudlog
    local_can = carnival_local_can(cp)
    sorento = cp.carFingerprint == CAR.KIA_SORENTO_2024
    event = "sorento_stock_fallback" if sorento else "carnival_stock_fallback"
    if carnival_stock_hold().exists():
      # OnroadCycleRequested splits the recording. The hold alone selects stock, even if the snapshot is missing.
      details = {}
      if local_can or cp.carFingerprint == CAR.KIA_CARNIVAL_2025:
        try:
          with carnival_stock_hold().open("rb") as f:
            snapshot = json.loads(f.read(512))
          if isinstance(snapshot, dict):
            details["request_state"] = snapshot
        except (OSError, ValueError, RecursionError):
          pass
      if local_can:
        cloudlog.event(event, reason="selective_takeover_unconfirmed", **details)
      else:
        cloudlog.event(event, reason="adas_conditions_not_correct", service=0x28, response=0x22, **details)
      return stock_copy(cp), False
    if sorento and recv is None:
      return stock_copy(cp), False
    if (cp.carFingerprint == CAR.KIA_CARNIVAL_2025 or local_can) and recv is not None:
      stock = stock_copy(cp)
      local = CarnivalLocalCan(require_rear=sorento, require_accessory=cp.carFingerprint == CAR.KIA_CARNIVAL_HEV_4TH_GEN) if local_can else None
      if not _carnival_parked(stock, recv, local):
        reason = "park_not_confirmed" if local is None else "hybrid_ready" if local.ready() else "park_or_local_can_unconfirmed"
        cloudlog.event(event, reason=reason)
        return stock, False
  return cp, requested
