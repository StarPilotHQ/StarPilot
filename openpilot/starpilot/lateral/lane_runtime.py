"""Saved lane-centering preferences and fresh host authority, opt-in at startup."""

import math
import os

from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.realtime import DT_CTRL
from openpilot.common.params import UnknownKeyName
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.lateral.lane_centering import ControlMode, LaneCenteringRequest, LaneCenteringSettings, STRENGTH_BASELINE, STRENGTH_MAX
from openpilot.starpilot.lateral.lane_strength_autotune import (
  KEY_LANE_STRENGTH,
  UniversalLaneStrengthAutoTuner,
  universal_lane_strength_autotune_eligible,
)
from openpilot.starpilot.feature_capabilities import lateral_supported


def read_settings(params) -> LaneCenteringSettings:
  def raw(key, default):
    value, readable = read_saved(params, key, 64)
    if not readable:
      raise ValueError('Invalid lane preference')
    return default if value is None else value

  def boolean(key, default):
    value = raw(key, default)
    if value not in (b'0', b'1'):
      raise ValueError('Invalid lane preference')
    return value == b'1'

  try:
    enabled = boolean('LaneCentering', b'0')
    pause = boolean('LaneCenteringPauseOnSignal', b'1')
    offset = float(raw('LaneCenterOffset', b'0.0'))
    authority = float(raw('LaneCenteringE2EAuthority', b'0.5'))
    try:
      strength = float(raw('LaneCenteringStrength', str(STRENGTH_BASELINE).encode()))
    except UnknownKeyName:
      strength = STRENGTH_BASELINE
    if not math.isfinite(strength) or not 0.5 <= strength <= STRENGTH_MAX:
      raise ValueError('Invalid lane strength')
    if not math.isfinite(offset) or not -0.3 <= offset <= 0.3 or not math.isfinite(authority) or not 0 <= authority <= 1:
      raise ValueError('Invalid lane tuning')
    return LaneCenteringSettings(enabled, offset, authority, pause, strength)
  except (OSError, ValueError):
    return LaneCenteringSettings()


def runtime_supported(CP) -> bool:
  """Keep the preference reader available for every configured steering owner."""
  return os.getenv('LANE_CENTERING_REPLAY_RUNTIME') == '1' or lateral_supported(CP)


class LaneCenteringHost:
  REFRESH_NS = 1_000_000_000
  MAX_TICK_NS = 50_000_000
  REQUIRED = ('carState', 'selfdriveState', 'modelV2', 'vehicleParameters')
  FREQUENCY_CHECKED = ('carState', 'modelV2', 'vehicleParameters')

  def __init__(self, params, *, settings_reader=None, strength_pref_reader=None, cp=None):
    self.params = params
    self.settings_reader = settings_reader
    self._strength_pref_reader = strength_pref_reader
    self.settings = LaneCenteringSettings()
    self.last_refresh_ns: int | None = None
    self.last_tick_ns: int | None = None
    self.last_refusal = 'inactive'
    self._strength_tuner = (
      UniversalLaneStrengthAutoTuner()
      if (cp is not None and os.getenv('REPLAY') != '1' and universal_lane_strength_autotune_eligible(cp))
      else None
    )
    self._strength_accum_dt = 0.0
    self._strength_sync_ns: int | None = None

  def inputs_need_refresh(self, sm, *, now_ns: int) -> bool:
    """Leave time to receive queued state before checking its original age."""
    return self.settings.enabled and any(
      0 < int(sm.logMonoTime[name]) < now_ns - 15_000_000 for name in ('carState', 'selfdriveState')
    )

  def sample(self, sm, *, now_ns: int, lateral_active: bool, longitudinal_active: bool) -> LaneCenteringRequest | None:
    self.last_refusal = 'inactive'
    previous = self.last_tick_ns
    self.last_tick_ns = now_ns
    discontinuity = previous is not None and not 0 < now_ns - previous <= self.MAX_TICK_NS
    if now_ns <= 0:
      self.settings = LaneCenteringSettings()
      self.last_refresh_ns = None
      self.last_refusal = 'host_clock'
      return None
    if self.settings_reader is not None:
      settings = self.settings_reader()
      if settings is not self.settings:
        self.settings = settings
        self.last_refresh_ns = now_ns
    elif self.last_refresh_ns is None or now_ns < self.last_refresh_ns or now_ns - self.last_refresh_ns >= self.REFRESH_NS:
      self.settings = read_settings(self.params)
      self.last_refresh_ns = now_ns
    if (self._strength_tuner is not None and
        (self._strength_sync_ns is None or now_ns < self._strength_sync_ns or now_ns - self._strength_sync_ns >= self.REFRESH_NS)):
      self._strength_sync_ns = now_ns
      if self._strength_pref_reader is not None:
        raw_str, raw_ok, auto_ok = self._strength_pref_reader()
      else:
        raw_str, raw_ok = read_saved(self.params, KEY_LANE_STRENGTH, 16)
        safe_raw, safe_ok = read_saved(self.params, 'SafeMode', 8)
        off_raw, off_ok = read_saved(self.params, 'ForceAutoTuneOff', 8)
        auto_ok = bool(safe_ok and safe_raw in (None, b'0') and off_ok and off_raw in (None, b'0'))
      self._strength_tuner.set_enabled(auto_ok)
      self._strength_tuner.sync_saved(self.settings.strength, raw_str if raw_ok else None, raw_readable=raw_ok)
      if auto_ok:
        self._strength_tuner.maybe_persist_async(self.params)
    if not self.settings.enabled:
      self.last_refusal = 'host_disabled'
      return None
    if not sm['carState'].canValid:
      self.last_refusal = 'host_can_invalid'
      return None
    if sm['carState'].canTimeout:
      self.last_refusal = 'host_can_timeout'
      return None
    # The polled subscriber's mean frequency measures this consumer loop.
    # Its source still requires a live, valid snapshot within the bound below.
    if not (sm.all_checks(list(self.FREQUENCY_CHECKED)) and
            sm.all_alive(['selfdriveState']) and sm.all_valid(['selfdriveState'])):
      self.last_refusal = self._unhealthy_reason(sm)
      return None
    for name in self.REQUIRED:
      stamp = int(sm.logMonoTime[name])
      if stamp <= 0:
        self.last_refusal = f'host_{name}_missing_time'
        return None
      if not 0 <= now_ns - stamp <= int(2.5e9 / SERVICE_LIST[name].frequency):
        self.last_refusal = f'host_{name}_future' if stamp > now_ns else f'host_{name}_stale'
        return None
    mode = (ControlMode.COMBINED if longitudinal_active else ControlMode.LATERAL_ONLY) if lateral_active else (
      ControlMode.LONGITUDINAL_ONLY if longitudinal_active else ControlMode.OFF)
    dt = DT_CTRL if previous is None or discontinuity else (now_ns - previous) / 1e9
    settings = self.settings
    if self._strength_tuner is not None:
      if discontinuity or not lateral_active:
        self._strength_accum_dt = 0.0
        self._strength_tuner.reset_episode()
      else:
        self._strength_accum_dt += dt
        if self._strength_accum_dt >= 0.049:
          obs_dt = self._strength_accum_dt
          self._strength_accum_dt = 0.0
          cs = sm['carState']
          md = sm['modelV2']
          lc_state = int(getattr(md.meta.laneChangeState, 'raw', md.meta.laneChangeState))
          lane_err = None
          if (len(md.laneLines) >= 3 and len(md.laneLineProbs) >= 3 and
              len(md.laneLines[1].y) > 0 and len(md.laneLines[2].y) > 0 and
              md.laneLineProbs[1] >= 0.5 and md.laneLineProbs[2] >= 0.5):
            ly = float(md.laneLines[1].y[0])
            ry = float(md.laneLines[2].y[0])
            if 2.6 <= (ry - ly) <= 4.8:
              lane_err = 0.5 * (ly + ry) + settings.offset_m
          desired_k = 0.0
          if len(md.orientationRate.z) > 0 and float(cs.vEgo) > 1.0:
            desired_k = float(md.orientationRate.z[0]) / float(cs.vEgo)
          self._strength_tuner.observe(
            dt=obs_dt,
            lat_active=True,
            lane_centering_enabled=settings.enabled,
            v_ego=float(cs.vEgo),
            desired_curvature=desired_k,
            steering_pressed=bool(cs.steeringPressed),
            lane_change=(lc_state != 0 or bool(cs.leftBlinker or cs.rightBlinker)),
            lane_error_m=lane_err,
          )
        # Apply live auto-tuned strength on EVERY 100 Hz tick (not just 20 Hz observe ticks)
        # to eliminate 20 Hz square-wave strength pulsing between live_s and saved strength.
        live_s = self._strength_tuner.live
        if abs(live_s - settings.strength) > 1e-6:
          settings = LaneCenteringSettings(
            settings.enabled, settings.offset_m, settings.e2e_authority, settings.pause_on_signal, live_s,
          )
    return LaneCenteringRequest(mode, settings, dt, discontinuity)

  def _unhealthy_reason(self, sm) -> str:
    # Reuse the subscriber checks so their ignored-service policy stays intact.
    for method, reason in (('all_alive', 'not_alive'), ('all_freq_ok', 'frequency'), ('all_valid', 'invalid')):
      check = getattr(sm, method, None)
      if check is not None:
        names = self.FREQUENCY_CHECKED if method == 'all_freq_ok' else self.REQUIRED
        for name in names:
          if not check([name]):
            return f'host_{name}_{reason}'
    return 'host_checks'
