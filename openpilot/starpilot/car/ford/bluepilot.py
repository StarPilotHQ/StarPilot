"""BluePilot lateral: StarPilot's startup settings and the per-frame inputs its Ford CarController reads
(opendbc bluepilot_lateral/hosts/starpilot)."""
from collections import deque
from dataclasses import replace
import json
import math
import time
from typing import TYPE_CHECKING, cast
import numpy as np

import openpilot.cereal.messaging as messaging
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.car.ford.angle_smoothing_prefs import read_angle_smoothing_prefs
from openpilot.starpilot.car.ford.aviator_autotune import (
  AUTOTUNE_KEYS,
  KEY_HIGH_DAMPENING,
  KEY_HIGH_SPEED,
  KEY_LANE_CHANGE,
  KEY_LANE_STRENGTH,
  KEY_LOW_SPEED,
  SPECS,
  AviatorAngleAutoTuner,
  format_param,
)
from openpilot.starpilot.lateral.learning_preferences import read_preference as read_learning_preference

from opendbc.bluepilot_lateral.core.values_ext import BP_ANGLE_LIMITS, BP_LATERAL_PARAMS
from opendbc.bluepilot_lateral.hosts.starpilot.lateral import BluePilotLateral, FrameInputs
from opendbc.bluepilot_lateral.core.lateral_curv_ext import PrimaryLateralControl, MAX_LATERAL_ACCEL
from opendbc.bluepilot_lateral.core.lateral_angle_ext import LateralAngleExt
from opendbc.bluepilot_lateral.core.lateral_inputs import lateral_inputs_complete
from opendbc.bluepilot_lateral.can.fordcan_ext import BP_LKA_SHADOW_CURVATURE_SCALE, lat_ctl2_checksum, create_lat_ctl_msg, create_lat_ctl2_msg
from opendbc.car.ford.values import CAR, CarControllerParams, FordFlags
from openpilot.starpilot.car.ford.platform_constants import FORD_ANGLE_CARS, FORD_CD6_CARS, FORD_NEXTEER_T3T6_CD6_CARS
from opendbc.car.ford.aol import qualified as qualified_aol
from opendbc.car import DT_CTRL, structs
from opendbc.car.vehicle_model import calc_slip_factor
from opendbc.bluepilot_lateral.core.carcontroller_ext import pinion_vehicle_model
from opendbc.car.lateral import ISO_LATERAL_ACCEL
from openpilot.starpilot.car.ford.controller_selection import FordController, read_controller
try:
  from openpilot.starpilot.curve_speed.extra_prefs import FORD_SLIPPERY_MODES, write_ford_slippery_mode
except ImportError:
  FORD_SLIPPERY_MODES = frozenset((3, 5))
  def write_ford_slippery_mode(*_args, **_kwargs) -> None:
    return None

_F32_0_1 = np.float32(0.1)
_F32_1600 = np.float32(1600.0)
_F32_DEG2RAD = np.float32(math.pi / 180.0)
_F32_50000 = np.float32(50000.0)
_F32_1000 = np.float32(1000.0)
_F32_0_01_KPH_TO_MS = np.float32(0.01 / 3.6)

if TYPE_CHECKING:
  from openpilot.starpilot.car.ford.starpilot_controller import StarPilotFordController
  from openpilot.starpilot.car.ford.stratosphere_controller import StratosphereController


NATIVE_CURVATURE_STEP = .00002
MAX_SHADOW_CURVATURE_CAN = int(((1 << 15) - 1) * BP_LKA_SHADOW_CURVATURE_SCALE / NATIVE_CURVATURE_STEP)


STARTUP_KEYS = ("FordPrefSteerAngleCurvature",)
# Global StarPilot lane settings are the only lane-positioning owner.
HOST_SETTINGS = {
  "disable_BP_lat_UI": False,
  "enable_lane_positioning_curv": False,
  "enable_lane_full_mode_curv": False,
  "custom_path_offset_curv": 0.0,
  "LC_PID_gain_UI_curv": 0.0,
  "enable_lane_positioning_ang": False,
  "custom_path_offset_ang": 0.0,
  "lane_centering_strength_ang": 0.0,
}
SETTINGS_REFRESH_FRAMES = 300  # 3 s of card's 100 Hz loop


def quiet_cluster_display(address, data):
  if len(data) != 8:
    return False
  if address == 0x18A:
    return ((data[5] >> 2) & 7) <= 1 and not (
      data[0] & 0xE0 or data[1] & 1 or data[3] & 0xF0 or data[4] & 0xC0 or data[5] & 0x80 or data[6] & 0x3F)
  if address == 0x3D8:
    return data[6] >> 3 in (0, 30) and not (data[4] & 0x0D or data[5] & 0x18 or data[6] & 6)
  return False


def startup_params(params, *, enabled: bool) -> dict[str, str]:
  """The startup settings init_ford_safety_param_starpilot reads. BluePilot lateral stays off without the openpilot
  toggle, in Safe Mode, or when a startup setting can't be read. Legacy stock selection is retired."""
  safe, safe_readable = read_saved(params, "SafeMode", 8)
  if not enabled or not safe_readable or safe not in (None, b"0"):
    return {"disable_BP_lat_UI": "1"}
  choice, _, readable = read_controller(None, params)
  if not readable or choice is None:
    return {"disable_BP_lat_UI": "1"}
  settings = {"disable_BP_lat_UI": "0"}
  for key in STARTUP_KEYS:
    raw, readable = read_saved(params, key, 8)
    if not readable:
      return {"disable_BP_lat_UI": "1"}
    settings[key] = raw.decode() if raw is not None else ("1" if params.get_default_value(key) else "0")
  return settings


def encode(value) -> bytes:
  return (b"1" if value else b"0") if isinstance(value, bool) else str(value).encode()


AVIATOR_HISTORY_FILENAME = "aviator-autotune-history.jsonl"
AVIATOR_HISTORY_MAX_BYTES = 64 * 1024
AVIATOR_HISTORY_KEEP_LINES = 200


def _append_aviator_history(
  key: str,
  old_val: float,
  new_val: float,
  reason: str,
  *,
  source: str = "auto",
  storage_root=None,
) -> None:
  """Best-effort append-only history for Galaxy's Aviator Activity tab (no fsync, never raises)."""
  try:
    if storage_root is None:
      from openpilot.starpilot.storage import starpilot_storage_root
      storage_root = starpilot_storage_root()
    path = storage_root / AVIATOR_HISTORY_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    record = json.dumps({
      "ts": round(time.time(), 1),
      "key": str(key),
      "old": round(float(old_val), 4),
      "new": round(float(new_val), 4),
      "reason": str(reason or ""),
      "source": str(source),
    }, separators=(",", ":")) + "\n"
    if path.exists() and path.stat().st_size > AVIATOR_HISTORY_MAX_BYTES:
      lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
      trimmed = "\n".join(lines[-(AVIATOR_HISTORY_KEEP_LINES - 1):]) + "\n" + record
      tmp = path.with_suffix(".jsonl.tmp")
      tmp.write_text(trimmed, encoding="utf-8")
      tmp.replace(path)
    else:
      with path.open("a", encoding="utf-8") as handle:
        handle.write(record)
  except Exception:
    pass


def _latest_auto_history_values(storage_root=None) -> dict[str, float]:
  """Return {key: latest_new_val} for keys whose most recent aviator-autotune-history entry is source='auto'."""
  latest: dict[str, tuple[str, float]] = {}
  try:
    if storage_root is None:
      from openpilot.starpilot.storage import starpilot_storage_root
      storage_root = starpilot_storage_root()
    path = storage_root / AVIATOR_HISTORY_FILENAME
    if not path.is_file():
      return {}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
      line = line.strip()
      if not line:
        continue
      try:
        rec = json.loads(line)
      except ValueError:
        continue
      if not isinstance(rec, dict):
        continue
      key = rec.get("key")
      src = str(rec.get("source") or "auto")
      val = rec.get("new")
      if isinstance(key, str) and isinstance(val, (int, float)) and math.isfinite(val):
        latest[key] = (src, float(val))
  except Exception:
    return {}
  return {k: v for k, (src, v) in latest.items() if src == "auto"}


def heal_legacy_stranded_autotune(
  params,
  *,
  parsed_factors: dict[str, float],
  last_raw_factors: dict[str, bytes | None],
  authorized,
  storage_root=None,
) -> dict[str, float]:
  """Recover sliders stranded by the legacy Issue #4 (<0.75 dampening) AutoTune bug.

  Only touches values whose exact disk value matches the latest source='auto' history entry,
  so any manual Galaxy slider edit is always strictly preserved.
  """
  damp = parsed_factors.get(KEY_HIGH_DAMPENING)
  damp_spec = SPECS[KEY_HIGH_DAMPENING]
  if damp is None or not (0.50 - 1e-6 <= damp < damp_spec.auto_min - 1e-6):
    return {}
  latest_auto = _latest_auto_history_values(storage_root=storage_root)
  auto_damp = latest_auto.get(KEY_HIGH_DAMPENING)
  if auto_damp is None or abs(auto_damp - damp) > 0.015:
    return {}

  to_heal: dict[str, float] = {KEY_HIGH_DAMPENING: damp_spec.default}
  for key in (KEY_LOW_SPEED, KEY_HIGH_SPEED, KEY_LANE_CHANGE):
    val = parsed_factors.get(key)
    auto_val = latest_auto.get(key)
    if val is not None and auto_val is not None and val > 1.12 and abs(auto_val - val) <= 0.015:
      to_heal[key] = SPECS[key].default

  healed: dict[str, float] = {}
  for key, new_val in to_heal.items():
    old_val = parsed_factors[key]
    expected = last_raw_factors.get(key)
    result = commit_exact(
      params,
      key=key,
      max_bytes=16,
      raw=format_param(new_val),
      expected=expected,
      authorized=authorized,
      temp_prefix=".aviator-autotune-",
    )
    if result.committed and result.verified:
      last_raw_factors[key] = format_param(new_val)
      parsed_factors[key] = new_val
      healed[key] = new_val
      cloudlog.info(f"AviatorAutoTune persisted {key}: {old_val:g} -> {new_val:g} (legacy_auto_recover)")
      _append_aviator_history(key, old_val, new_val, "legacy_auto_recover", storage_root=storage_root)
  return healed


def is_ford_angle_car(cp) -> bool:
  """True for all Ford/Lincoln platforms that use path-angle/curvature steering (0x3D3/0x3D6), excluding Transit LKA."""
  if cp is None:
    return False
  fp = str(getattr(cp, "carFingerprint", ""))
  if fp == CAR.FORD_TRANSIT_MK5 or (int(getattr(cp, "flags", 0)) & int(FordFlags.LKA_STEERING)):
    return False
  if fp in FORD_ANGLE_CARS:
    return True
  return str(getattr(cp, "brand", "")) == "ford" and bool(fp)


class BluePilotInputs:
  """Card-owned: this frame's model and vehicle-parameter inputs, and the per-frame settings (BP_LATERAL_PARAMS)."""

  def __init__(self, params, cp=None):
    self.params = params
    self.cp = cp
    self.controller_choice = FordController.STARPILOT
    self.current_inputs_valid = False
    self._model_packet = None
    self._model_arrays: dict[str, list[float]] = {}
    self.auto_learn_enabled = False
    self.lane_centering_enabled = False
    self.lane_center_offset_m = 0.0
    self.angle_smoothing_enabled = True
    self.angle_smoothing_menu = 1.0
    self.aviator_autotuner = None
    self._last_raw_factors: dict[str, bytes | None] = {}
    self._latest_saved_factors: dict[str, float] = {}
    self._legacy_heal_checked = False
    self.lead_one: tuple[float, float, float] | None = None
    self.lead_two: tuple[float, float, float] | None = None
    self.radar_valid: bool = False
    self.sm = messaging.SubMaster(["modelV2", "vehicleParameters", "lateralDelay", "radarState"])
    self.frames = 0
    self.settings = []
    self.unknown_keys = set()
    self._cached_frame: FrameInputs | None = None
    self.settings = self.read_settings()
    self.pending_settings = (self.controller_choice, self.settings)

  def _is_ford_angle_car(self) -> bool:
    return is_ford_angle_car(self.cp)

  def _read_auto_learn_enabled(self, choice=None) -> bool:
    if not self._is_ford_angle_car():
      return False
    if choice is None:
      choice = read_controller(self.cp, self.params)[0]
    if choice not in (FordController.STRATOSPHERE, FordController.BLUEPILOT_ANGLE):
      return False
    safe, safe_readable = read_saved(self.params, "SafeMode", 8)
    if not safe_readable or safe not in (None, b"0"):
      return False
    pref = read_learning_preference(self.params, self.cp)
    return bool(pref.valid and pref.enabled)

  def _persist_aviator_autotune(self) -> None:
    tuner = self.aviator_autotuner
    if tuner is None or not self._is_ford_angle_car():
      return
    if not self._read_auto_learn_enabled():
      tuner.set_enabled(False)
      return
    ready = tuner.consume_pending_writes()
    if not ready:
      return
    for key, (old_val, new_val) in ready.items():
      expected = self._last_raw_factors.get(key)
      result = commit_exact(
        self.params,
        key=key,
        max_bytes=16,
        raw=format_param(new_val),
        expected=expected,
        authorized=self._read_auto_learn_enabled,
        temp_prefix=".aviator-autotune-",
      )
      if result.committed and result.verified:
        tuner.mark_persisted(key, new_val)
        self._last_raw_factors[key] = format_param(new_val)
        reason = tuner.get_last_reason(key, old_val=old_val, new_val=new_val)
        cloudlog.info(f"AviatorAutoTune persisted {key}: {old_val:g} -> {new_val:g}" + (f" ({reason})" if reason else ""))
        _append_aviator_history(key, old_val, new_val, reason or "")
      # Persist at most one key per refresh cycle to avoid back-to-back flash fsync stalls.
      break

  def read_settings(self):
    self.controller_choice, entries = self._read_settings()
    return entries

  def refresh_settings(self):
    self._persist_aviator_autotune()
    self.pending_settings = self._read_settings()

  def _read_settings(self):
    entries = []
    choice = read_controller(self.cp, self.params)[0]
    is_angle_ford = self._is_ford_angle_car()
    auto_learn = self._read_auto_learn_enabled(choice=choice) if is_angle_ford else False
    self.auto_learn_enabled = auto_learn
    parsed_factors: dict[str, float] = {}
    for key in BP_LATERAL_PARAMS:
      try:
        if key == "FordPrefLateralControl":
          value = int(choice in (FordController.BLUEPILOT_ANGLE, FordController.STARPILOT, FordController.STRATOSPHERE))
        elif key == "disable_BP_lat_UI" and choice is None:
          value = True
        else:
          value = HOST_SETTINGS[key] if key in HOST_SETTINGS else self.params.get(key, return_default=True)
      except Exception:
        if key not in self.unknown_keys:
          cloudlog.warning(f"BluePilot lateral param {key} not registered in params_keys.h; skipping")
          self.unknown_keys.add(key)
        continue
      if is_angle_ford and key in AUTOTUNE_KEYS:
        raw, readable = read_saved(self.params, key, 16)
        if readable:
          self._last_raw_factors[key] = raw
        if value is not None:
          try:
            parsed_factors[key] = float(value)
          except (TypeError, ValueError):
            pass
      if value is not None:
        entries.append(FrameInputs.Param(key, encode(value)))
    if is_angle_ford:
      safe, safe_readable = read_saved(self.params, "SafeMode", 8)
      in_safe_mode = (not safe_readable) or (safe not in (None, b"0"))
      sm_en, sm_menu = read_angle_smoothing_prefs()
      self.angle_smoothing_enabled = bool(sm_en and not in_safe_mode)
      self.angle_smoothing_menu = float(sm_menu)
      lc_raw, lc_ok = read_saved(self.params, "LaneCentering", 8)
      self.lane_centering_enabled = bool(lc_ok and lc_raw == b"1")
      off_raw, off_ok = read_saved(self.params, "LaneCenterOffset", 16)
      try:
        self.lane_center_offset_m = float(off_raw) if (off_ok and off_raw is not None) else 0.0
      except (TypeError, ValueError):
        self.lane_center_offset_m = 0.0
      str_raw, str_ok = read_saved(self.params, KEY_LANE_STRENGTH, 16)
      if str_ok:
        self._last_raw_factors[KEY_LANE_STRENGTH] = str_raw
        try:
          if str_raw is not None:
            parsed_factors[KEY_LANE_STRENGTH] = float(str_raw)
        except (TypeError, ValueError):
          pass
    if is_angle_ford and auto_learn and parsed_factors and not self._legacy_heal_checked:
      self._legacy_heal_checked = True
      healed = heal_legacy_stranded_autotune(
        self.params,
        parsed_factors=parsed_factors,
        last_raw_factors=self._last_raw_factors,
        authorized=self._read_auto_learn_enabled,
      )
      if healed:
        entries = [
          FrameInputs.Param(e.key, encode(healed[e.key])) if e.key in healed else e
          for e in entries
        ]
    if is_angle_ford and parsed_factors:
      self._latest_saved_factors = dict(parsed_factors)
    if is_angle_ford and self.aviator_autotuner is not None:
      self.aviator_autotuner.set_enabled(auto_learn)
      if parsed_factors:
        self.aviator_autotuner.sync_saved(parsed_factors)
    return choice, entries

  def update(self) -> FrameInputs:
    self.sm.update(0)
    settings_refreshed = (self.frames % SETTINGS_REFRESH_FRAMES == 0)
    if settings_refreshed:
      self.controller_choice, self.settings = self.pending_settings
    self.frames += 1

    updated = getattr(self.sm, "updated", None)
    radar_seen = bool(self.sm.seen.get("radarState", False))
    radar_alive = bool(self.sm.alive.get("radarState", True)) if hasattr(self.sm, "alive") else True
    radar_valid_map = bool(self.sm.valid.get("radarState", True)) if hasattr(self.sm, "valid") else True
    self.radar_valid = bool(radar_seen and radar_alive and radar_valid_map)
    if not self.radar_valid:
      self.lead_one = None
      self.lead_two = None
    elif updated is None or updated.get("radarState", False):
      rs = self.sm["radarState"]
      lead = getattr(rs, "leadOne", None)
      self.lead_one = (float(lead.dRel), float(lead.vRel), float(lead.vLead)) if (lead is not None and lead.present) else None
      lead2 = getattr(rs, "leadTwo", None)
      self.lead_two = (float(lead2.dRel), float(lead2.vRel), float(lead2.vLead)) if (lead2 is not None and lead2.present) else None
    inputs_updated = True if updated is None else bool(
      updated["modelV2"] or updated["vehicleParameters"] or updated["lateralDelay"]
    )
    if self._cached_frame is not None and not settings_refreshed and not inputs_updated:
      li = self._cached_frame.lateralInputs
      self.current_inputs_valid = bool(li.valid and self.sm.all_checks(["modelV2", "vehicleParameters"]))
      return self._cached_frame

    frame = FrameInputs(params=self.settings)
    li, md, vp = frame.lateralInputs, self.sm["modelV2"], self.sm["vehicleParameters"]
    li.valid = bool(self.sm.seen["modelV2"] and self.sm.seen["vehicleParameters"] and
                    len(md.laneLines) >= 3 and len(md.laneLineProbs) >= 3 and len(md.laneLineStds) >= 3)
    self.current_inputs_valid = bool(li.valid and self.sm.all_checks(["modelV2", "vehicleParameters"]))
    if li.valid:
      if md is not self._model_packet:
        left, right = md.laneLines[1], md.laneLines[2]
        self._model_arrays = {
          "pathYawRate": list(md.orientationRate.z),
          "pathX": list(md.position.x),
          "pathY": list(md.position.y),
          "laneLineLeftX": list(left.x),
          "laneLineLeftY": list(left.y),
          "laneLineRightX": list(right.x),
          "laneLineRightY": list(right.y),
          "laneLineProbs": list(md.laneLineProbs),
          "laneLineStds": list(md.laneLineStds),
        }
        self._model_packet = md
      for name, values in self._model_arrays.items():
        setattr(li, name, values.copy())
      li.laneChangeState = int(md.meta.laneChangeState.raw)
      li.laneChangeDirection = int(md.meta.laneChangeDirection.raw)
      li.steerRatio = vp.steerRatio
      li.stiffnessFactor = vp.stiffnessFactor
      li.roll = vp.roll
      li.angleOffsetDeg = vp.angleOffsetDeg
      li.lateralDelay = self.sm["lateralDelay"].lateralDelay
    self._cached_frame = frame
    return frame


class FordBluePilotController(BluePilotLateral):
  """Keep the library's curvature handoff inside its unchanged native convergence envelope."""

  def __init__(self, CP, packer, CAN, inputs_source=None):
    super().__init__(CP, packer, CAN)
    self.inputs_source = inputs_source
    self.starpilot_controller = None
    self.starpilot_selected = False
    self.stratosphere_selected = False
    self.starpilot_frame_valid = False
    fp = str(getattr(CP, "carFingerprint", ""))
    self._is_cd6 = fp in FORD_CD6_CARS
    self._is_nexteer_eps = fp in FORD_NEXTEER_T3T6_CD6_CARS
    self._bp_angle_autotuner = AviatorAngleAutoTuner(is_cd6=self._is_cd6) if is_ford_angle_car(CP) else None
    self._bp_autotune_accum_dt = 0.0
    self._bp_autotune_dirty = False
    self._bad_pinion_cs_count = 0
    self._pinion_cs_fault = False
    self._cached_li_ref = None
    self._cached_li_complete = False
    self.lateral_active = False
    self.last_measured_curvature = 0.0
    self.speed_history = deque(maxlen=6)
    self.measured_history = deque([0] * 6, maxlen=6)
    self.measured_speed = 0
    self.measured_seen = False
    self._slippery_mode_sent: bool | None = None
    self._slippery_mode_sent_ns = 0
    self.native_pinion_model = pinion_vehicle_model(CP) if self.inputs.bp_pinion_curvature_enabled else None
    self.native_pinion_slip = (np.float32(calc_slip_factor(self.native_pinion_model))
                               if self.native_pinion_model is not None else np.float32(0.))
    self._native_pinion_l = np.float32(self.native_pinion_model.l) if self.native_pinion_model is not None else np.float32(1.0)
    self._native_pinion_sr = np.float32(self.native_pinion_model.sR) if self.native_pinion_model is not None else np.float32(1.0)

  def observe_can(self, can_list):
    # Match Panda's receive order: yaw can precede the new speed in the same batch.
    main_bus = self.CAN.main
    has_pinion = self.native_pinion_model is not None
    pinion_slip = self.native_pinion_slip
    pinion_l = float(self._native_pinion_l)
    pinion_sr = self._native_pinion_sr
    for _, batch in can_list:
      for address, data, bus in batch:
        if bus != main_bus or len(data) != 8:
          continue
        if address == 0x415 and data[2] >> 6 == 3:
          speed = np.float32(((data[0] << 8) | data[1]) * .01 * (1. / 3.6))
          self.measured_speed = math.floor(float(np.float32(speed * _F32_1000)) + .5)
          self.speed_history.append(self.measured_speed)
        elif address == 0x7E and has_pinion:
          # Mirror the fixed native pinion geometry, before live ratio/roll corrections.
          raw_angle = ((data[2] & 0x7F) << 8) | data[3]
          angle = np.float32(np.float32(raw_angle) * _F32_0_1 - _F32_1600)
          radians = np.float32(angle * _F32_DEG2RAD)
          speed = np.float32(max(self.measured_speed * 0.001, .1))
          slip_speed = np.float32(pinion_slip * np.float32(speed * speed))
          factor = np.float32(1. / (1. - float(slip_speed)) / pinion_l)
          curvature = np.float32(np.float32(radians * factor) / pinion_sr)
          raw = float(np.float32(curvature * _F32_50000))
          self.measured_history.append(math.floor(raw + .5) if raw >= 0 else math.ceil(raw - .5))
          self.measured_seen = True
        elif address == 0x91 and (data[6] >> 4) & 3 == 3 and not self.inputs.bp_pinion_curvature_enabled:
          yaw = np.float32(((data[2] << 8) | data[3]) * .0002 - 6.5)
          speed = np.float32(self.measured_speed * 0.001)
          curvature = np.float32(yaw / max(speed, np.float32(.1)))
          raw = float(np.float32(curvature * _F32_50000))
          self.measured_history.append(math.floor(raw + .5) if raw >= 0 else math.ceil(raw - .5))
          self.measured_seen = True

  def update(self, frame_inputs, frame):
    choice = self.inputs_source.controller_choice if self.inputs_source is not None else None
    sp_selected = (choice == FordController.STARPILOT)
    strat_selected = (choice == FordController.STRATOSPHERE and is_ford_angle_car(self.CP))
    if (sp_selected != self.starpilot_selected or strat_selected != self.stratosphere_selected) and self.lateral_active:
      # Apply a controller change only after an inactive steering frame, never mid-maneuver.
      sp_selected = self.starpilot_selected
      strat_selected = self.stratosphere_selected
      mode = int(self.curv.primary_lateral_control == PrimaryLateralControl.angle)
      frame_inputs = replace(frame_inputs, params=[
        FrameInputs.Param(p.key, str(mode).encode()) if p.key == "FordPrefLateralControl" else p
        for p in frame_inputs.params])
    if sp_selected != self.starpilot_selected or strat_selected != self.stratosphere_selected:
      if strat_selected:
        from openpilot.starpilot.car.ford.stratosphere_controller import StratosphereController
        self.angle = StratosphereController(self.CP, self.inputs, self.shared)
      elif sp_selected:
        from openpilot.starpilot.car.ford.starpilot_controller import StarPilotFordController
        self.angle = StarPilotFordController(self.CP, self.inputs, self.shared)
      else:
        self.angle = LateralAngleExt(self.CP, self.inputs, self.shared)
      self.angle.bp_kappa_cmd = self.last_measured_curvature
      self.shared.human_turn_detector.reset()
      self.starpilot_controller = self.angle if (sp_selected or strat_selected) else None
    if self.inputs_source is not None:
      if strat_selected:
        tuner = getattr(self.starpilot_controller, "autotuner", None)
      elif choice == FordController.BLUEPILOT_ANGLE:
        tuner = self._bp_angle_autotuner
      else:
        tuner = None
        if self._bp_angle_autotuner is not None:
          self._bp_angle_autotuner.set_enabled(False)
          self._bp_angle_autotuner.reset_episode()
      if tuner is not None and getattr(self.inputs_source, "aviator_autotuner", None) is not tuner:
        tuner.load_initial(getattr(self.inputs_source, "_latest_saved_factors", {}))
      if strat_selected and self.starpilot_controller is not None:
        self.starpilot_controller._external_saved_sync = True
        self.starpilot_controller._lane_centering_enabled = bool(getattr(self.inputs_source, "lane_centering_enabled", False))
        self.starpilot_controller._lane_center_offset_m = float(getattr(self.inputs_source, "lane_center_offset_m", 0.0))
      self.inputs_source.aviator_autotuner = tuner
      if tuner is not None:
        tuner.set_enabled(bool(getattr(self.inputs_source, "auto_learn_enabled", False)))
      smoother = getattr(self.angle, "smoother", None)
      if smoother is not None:
        smoother.configure(
          bool(getattr(self.inputs_source, "angle_smoothing_enabled", False)),
          float(getattr(self.inputs_source, "angle_smoothing_menu", 1.0)),
        )
    self.starpilot_selected = sp_selected
    self.stratosphere_selected = strat_selected
    host_angle_selected = sp_selected or strat_selected
    li = frame_inputs.lateralInputs
    if li is not self._cached_li_ref:
      self._cached_li_ref = li
      self._cached_li_complete = bool(li.valid and lateral_inputs_complete(li))
    self.starpilot_frame_valid = bool(host_angle_selected and self._cached_li_complete and getattr(self.inputs_source, "current_inputs_valid", False))
    active = super().update(frame_inputs, frame)
    if (not host_angle_selected and self._bp_angle_autotuner is not None and
        self._bp_angle_autotuner.enabled and self.curv.primary_lateral_control == PrimaryLateralControl.angle):
      self.angle.low_speed_curv_factor = self._bp_angle_autotuner.get_factor("FordLowSpeedFactor_ang")
      self.angle.high_speed_curv_factor = self._bp_angle_autotuner.get_factor("FordHighSpeedFactor_ang")
      self.angle.user_dampening_factor = self._bp_angle_autotuner.get_factor("FordHighSpeedDampening_ang")
      self.angle.lane_change_factor_high_ang = self._bp_angle_autotuner.get_factor("lane_change_factor_high_ang")
    return active

  def _observe_bp_angle_autotune(self, CC, CS) -> None:
    tuner = self._bp_angle_autotuner
    if tuner is None:
      return
    angle_mode = self.curv.primary_lateral_control == PrimaryLateralControl.angle
    if (not angle_mode or not CC.latActive or
        self.angle.angle_human_turn_active or self.angle.angle_stall_blip_active):
      self._bp_autotune_accum_dt = 0.0
      self._bp_autotune_dirty = False
      tuner.reset_episode()
      return
    v_ego = float(CS.out.vEgoRaw)
    kappa_cmd = float(self.angle.bp_kappa_cmd)
    if not (math.isfinite(v_ego) and math.isfinite(kappa_cmd)):
      self._bp_autotune_accum_dt = 0.0
      self._bp_autotune_dirty = False
      tuner.reset_episode()
      return
    steer_dt = CarControllerParams.STEER_STEP * DT_CTRL
    pscm_lim = int(getattr(CS, "lat_ctl_lim_stat", 0))
    hard_sat = pscm_lim >= 2 or abs(float(self.shared.path_angle_last)) >= 0.45
    eps_amps_raw = float(getattr(CS, "eps_current_amps", 0.0)) if self._is_nexteer_eps else 0.0
    abs_amps = abs(eps_amps_raw)
    eps_mod_stat = int(getattr(CS, "eps_module_stat", 2)) if self._is_nexteer_eps else 2
    eps_volt = float(getattr(CS, "eps_voltage_v", 0.0)) if self._is_nexteer_eps else 0.0
    eps_derated = bool(
      self._is_nexteer_eps and (eps_mod_stat == 1 or (6.5 <= eps_volt < 11.2) or bool(getattr(CS, "la_act_deny", False)))
    )
    self._bp_autotune_dirty |= (
      bool(CS.out.steeringPressed)
      or pscm_lim != 0
      or hard_sat
      or eps_derated
      or self._pinion_cs_fault
      or bool(self.angle.bp_angle_rate_limited)
      or bool(self.shared.bp_curvature_deviation_limited)
      or abs(float(CS.out.steeringTorque)) >= 1.0
      or (30.0 <= abs_amps < 135.0)
      or abs(float(CS.out.aEgo)) >= 2.0
    )
    self._bp_autotune_accum_dt += steer_dt
    if self._bp_autotune_accum_dt < 0.049:
      return
    obs_dt = self._bp_autotune_accum_dt
    dirty = self._bp_autotune_dirty
    self._bp_autotune_accum_dt = 0.0
    self._bp_autotune_dirty = False
    md = self.inputs.model
    lane_change = bool(md is not None and md.meta.laneChangeState in (1, 2, 3))
    lc_enabled = bool(getattr(self.inputs_source, "lane_centering_enabled", False))
    lc_offset = float(getattr(self.inputs_source, "lane_center_offset_m", 0.0))
    lane_error_m = None
    if lc_enabled and md is not None:
      if (len(md.laneLines) >= 3 and len(md.laneLineProbs) >= 3 and
          len(md.laneLines[1].y) > 0 and len(md.laneLines[2].y) > 0 and
          md.laneLineProbs[1] >= 0.5 and md.laneLineProbs[2] >= 0.5):
        left_y = float(md.laneLines[1].y[0])
        right_y = float(md.laneLines[2].y[0])
        width = right_y - left_y
        if 2.6 <= width <= 4.8:
          lane_error_m = (left_y + right_y) * 0.5 + lc_offset
    raw_lat_delay = float(getattr(self.inputs, "lateral_delay", 0.0))
    if bool(getattr(self.inputs, "bp_pinion_curvature_enabled", False)):
      sensor_delay = max(0.12, raw_lat_delay - 0.27) if (math.isfinite(raw_lat_delay) and 0.18 <= raw_lat_delay <= 0.60) else 0.16
    else:
      sensor_delay = max(0.15, raw_lat_delay - 0.15) if (math.isfinite(raw_lat_delay) and 0.18 <= raw_lat_delay <= 0.60) else 0.28
    tuner.observe(
      dt=obs_dt,
      lat_active=True,
      v_ego=v_ego,
      kappa_cmd=kappa_cmd,
      measured_curvature=self.last_measured_curvature,
      lateral_delay_s=sensor_delay,
      steering_pressed=bool(CS.out.steeringPressed),
      steering_torque=float(CS.out.steeringTorque),
      human_turn=False,
      stall_blip=False,
      pscm_lim=pscm_lim,
      hard_sat=bool(hard_sat or dirty),
      angle_rate_limited=bool(self.angle.bp_angle_rate_limited),
      deviation_limited=bool(self.shared.bp_curvature_deviation_limited),
      lane_change=lane_change,
      eps_current_amps=eps_amps_raw,
      chassis_drive_mode=int(getattr(CS, "chassis_drive_mode", 0)) if self._is_cd6 else 0,
      a_ego=float(CS.out.aEgo),
      lane_centering_enabled=lc_enabled,
      lane_error_m=lane_error_m,
    )

  def _shadow_outside_native_range(self):
    if not self.measured_seen or self.measured_speed <= 10_000:
      return False
    error = 150 if self.native_pinion_model is not None else round(CarControllerParams.CURVATURE_ERROR / NATIVE_CURVATURE_STEP)
    # Panda allows the six-sample curvature window plus the configured error and one CAN unit.
    limit = MAX_SHADOW_CURVATURE_CAN + error + 1
    return min(self.measured_history) > limit or max(self.measured_history) < -limit

  def step_lateral(self, CC, CS, actuators, apply_curvature_last):
    if self._is_cd6:
      slippery = int(getattr(CS, "chassis_drive_mode", 0)) in FORD_SLIPPERY_MODES
      if slippery != self._slippery_mode_sent or (slippery and time.monotonic_ns() - self._slippery_mode_sent_ns >= 2_000_000_000):
        now_ns = time.monotonic_ns()
        if slippery or self._slippery_mode_sent is True:
          write_ford_slippery_mode(slippery, now_ns)
        self._slippery_mode_sent = slippery
        self._slippery_mode_sent_ns = now_ns
    # Active Nexteer 0x07E pinion checksum guard (CD6 MM531A only, matching Panda ford_bp_100hz):
    # fall back cleanly to yaw curvature after >=3 consecutive bad checksum frames while pinion mode is active.
    if self._is_cd6 and self.inputs.bp_pinion_curvature_enabled and not bool(getattr(CS, "pinion_checksum_valid", True)):
      self._bad_pinion_cs_count = min(self._bad_pinion_cs_count + 1, 10)
    else:
      self._bad_pinion_cs_count = 0
    self._pinion_cs_fault = self._bad_pinion_cs_count >= 3
    if self._pinion_cs_fault:
      measured = -float(CS.out.yawRate) / max(float(CS.out.vEgoRaw), 0.1)
    else:
      measured = self.inputs.get_current_curvature(CS)
    self.last_measured_curvature = measured if math.isfinite(measured) else 0.0
    self.lateral_active = bool(CC.latActive)
    host_angle_selected = self.starpilot_selected or getattr(self, "stratosphere_selected", False)
    if host_angle_selected:
      angle = cast("StratosphereController | StarPilotFordController", self.angle)
      if self.stratosphere_selected:
        angle._pinion_cs_fault = self._pinion_cs_fault
      shadow_unavailable = (self.CP.flags & FordFlags.CANFD and self.curv.primary_lateral_control == PrimaryLateralControl.angle and
                            self._shadow_outside_native_range())
      if shadow_unavailable or not self.starpilot_frame_valid or not angle.inputs_valid(CS, actuators):
        # Send a neutral steering frame without changing the driver's AOL request.
        CC = structs.CarControl.new_message(latActive=False)
      angle.native_curvature_bounds = None
      if self.measured_seen and CS.out.vEgoRaw > 10.:
        if self.native_pinion_model is not None:
          # Pinion native limits use 150 CAN curvature units, without learned geometry.
          error = 150 * .00002
          low = -max(self.measured_history) * .00002 - error
          high = -min(self.measured_history) * .00002 + error
        else:
          # An old yaw extreme can expire before the next steering packet consumes its metadata.
          history = list(self.measured_history)
          sample_step = max((abs(b - a) for a, b in zip(history[:-1], history[1:], strict=True)), default=0)
          # Native RX may advance one sample before the host receives the same batch.
          error = max(0., CarControllerParams.CURVATURE_ERROR - (sample_step + 1) * .00002)
          current_native = -self.measured_history[-1] * .00002
          low = current_native - error
          high = current_native + error
        low = max(low, measured - CarControllerParams.CURVATURE_ERROR)
        high = min(high, measured + CarControllerParams.CURVATURE_ERROR)
        # Tighten the host envelope only where both measurements agree on a command.
        if low <= high:
          angle.native_curvature_bounds = (low, high)
    packets, applied = super().step_lateral(CC, CS, actuators, apply_curvature_last)
    if not host_angle_selected and self._bp_angle_autotuner is not None:
      self._observe_bp_angle_autotune(CC, CS)
    return self._constrain_curvature(CC, CS, actuators, apply_curvature_last, packets, applied)

  def order_can_sends(self, frames):
    if not self.CP.flags & (FordFlags.CANFD | FordFlags.NEW_PORT) and qualified_aol(self.CP, marked_only=True) and not self.lateral_active:
      # Inactive classic steering returns display ownership to the camera.
      frames = [(a, d, b) for a, d, b in frames if b != self.CAN.main or not quiet_cluster_display(a, d)]
    steer_step = CarControllerParams.STEER_STEP
    host_angle_selected = self.starpilot_selected or getattr(self, "stratosphere_selected", False)
    if (not host_angle_selected or self.curv.primary_lateral_control != PrimaryLateralControl.angle or
        self.frame % steer_step or self.frame % CarControllerParams.LKA_STEP):
      return frames
    lka, lmc = [], []
    steering_address = 0x3D6 if self.CP.flags & FordFlags.CANFD else 0x3D3
    for index, (address, data, bus) in enumerate(frames):
      if bus == self.CAN.main and len(data) == 8:
        if address == 0x3CA:
          lka.append(index)
        elif address == steering_address:
          lmc.append(index)
    if len(lka) != 1 or len(lmc) != 1 or lka[0] < lmc[0]:
      return frames
    # Both were computed this tick; Panda must see the current shadow before its steering command.
    reordered = list(frames)
    reordered.insert(lmc[0], reordered.pop(lka[0]))
    return reordered

  def _constrain_curvature(self, CC, CS, actuators, apply_curvature_last, packets, applied):
    state = CS.out
    canfd = bool(self.CP.flags & FordFlags.CANFD)
    if (not CC.latActive or
        self.curv.primary_lateral_control == PrimaryLateralControl.angle or applied == 0. or
        not state.canValid or state.canTimeout or state.steerFaultTemporary or state.steerFaultPermanent or
        not math.isfinite(state.vEgoRaw) or state.vEgoRaw <= 10.):
      return packets, applied
    measured = self.inputs.get_current_curvature(CS)
    if not math.isfinite(measured):
      return packets, applied
    error = CarControllerParams.CURVATURE_ERROR
    low, high = measured - error, measured + error
    if self.measured_seen and not self.inputs.bp_pinion_curvature_enabled:
      low = max(low, -max(self.measured_history) * .00002 - error)
      high = min(high, -min(self.measured_history) * .00002 + error)
    if low > high:
      return packets, applied
    accel_cap = MAX_LATERAL_ACCEL if canfd else ISO_LATERAL_ACCEL
    limit = min(self.curv.curvature_max, accel_cap / state.vEgoRaw ** 2)
    steering_addr = 0x3D6 if canfd else 0x3D3
    if state.steeringPressed and (low > limit or high < -limit):
      # Use the curvature controller's neutral reset while the driver exceeds its acceleration cap.
      inactive = structs.CarControl.new_message(latActive=False)
      super().step_lateral(inactive, CS, actuators, apply_curvature_last)
      for index, (address, data, bus) in enumerate(packets):
        if address == steering_addr and bus == self.CAN.main:
          if canfd:
            packets[index] = create_lat_ctl2_msg(self.packer, self.CAN, 1, 3, 1, 0., 0., 0., 0., (data[7] >> 1) & 0xF)
          else:
            packets[index] = create_lat_ctl_msg(self.packer, self.CAN, True, 3, 1, 0., 0., 0., 0.)
          return packets, 0.
      return packets, applied
    angle_limits = BP_ANGLE_LIMITS
    delta = float(np.interp(state.vEgoRaw, *angle_limits.ANGLE_RATE_LIMIT_DOWN))
    # Rejoin the measured band with the library's existing unwind rate.
    target = float(np.clip(applied, low, high))
    corrected = float(np.clip(target, apply_curvature_last - delta, apply_curvature_last + delta))
    corrected = float(np.clip(corrected, -limit, limit))
    if corrected == applied:
      return packets, applied
    for index, (address, data, bus) in enumerate(packets):
      if address != steering_addr or bus != self.CAN.main:
        continue
      raw = round(-corrected / 0.00002) + 1000
      payload = bytearray(data)
      if canfd:
        if (data[0] >> 4) & 7 != 1:
          continue
        payload[2] = raw >> 3
        payload[3] = (payload[3] & 0x1F) | ((raw & 7) << 5)
        payload[1] = lat_ctl2_checksum(1, (payload[7] >> 1) & 0xF, bytes(payload))
      else:
        if (data[4] >> 2) & 7 != 1:
          continue
        # Classic CAN 0x3D3 LatCtlCurv_No_Actl: 11-bit Motorola (ford.h: (data[0] << 3) | (data[1] >> 5))
        payload[0] = (raw >> 3) & 0xFF
        payload[1] = (payload[1] & 0x1F) | ((raw & 7) << 5)
      packets[index] = (address, bytes(payload), bus)
      return packets, float((1000 - raw) * 0.00002)
    return packets, applied
