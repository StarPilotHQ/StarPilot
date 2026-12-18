"""Compact on-device Vehicle Plant System-ID extractor for Galaxy offline diagnostics.

Extracts PII-free, GPS-free open-loop and closed-loop steering & longitudinal plant
identification metrics in a single O(1)-memory pass over rlog/qlog route segments so
drivers on ANY Ford/Lincoln (or other make) can extract exact plant calibration data
(M_plant(v, |kappa|), FOPDT (L, tau), steer-ratio/understeer gradient, CAN cadence & EPS
limits, standstill yaw bias, and standstill launch lag) for offline diagnostics.
"""
from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Callable, Iterable
import json
import math
from pathlib import Path
import statistics
from typing import Any

# Speed bands (m/s) and curvature magnitude bands (rad/m) for M_plant(v, |kappa|) grid
SPEED_BINS: tuple[tuple[str, float, float], ...] = (
  ("6_11", 6.0, 11.0),
  ("11_16", 11.0, 16.0),
  ("16_22", 16.0, 22.0),
  ("22_27", 22.0, 27.0),
  ("27_35", 27.0, 35.0),
)
CURV_BINS: tuple[tuple[str, float, float], ...] = (
  ("low", 0.00015, 0.00060),
  ("mid", 0.00060, 0.00180),
  ("high", 0.00180, 0.02500),
)

# Compact causal FOPDT (dead-time L, first-order rack lag tau) identification grid
FOPDT_L_MS: tuple[int, ...] = (40, 80, 120, 160, 200, 240, 280, 320)
FOPDT_TAU_MS: tuple[int, ...] = (60, 120, 180, 240, 300, 360)

FORD_LMC_ADDR = 0x3D3
FORD_LMC2_ADDR = 0x3D6
FORD_TRAILER_AID_ADDR = 0x417
FORD_LKA3_ADDR = 0x3CC
FORD_EPAS_INFO_ADDR = 0x082
FORD_BRAKE_SYS3_ADDR = 0x41E
FORD_PINION_ADDR = 0x07E
FORD_ENG_THROTTLE_ADDR = 0x204

_DISCOVERY_ADDRS: tuple[int, ...] = (
  FORD_EPAS_INFO_ADDR,
  FORD_TRAILER_AID_ADDR,
  FORD_LKA3_ADDR,
  FORD_BRAKE_SYS3_ADDR,
  FORD_PINION_ADDR,
  FORD_ENG_THROTTLE_ADDR,
)


def decode_ford_steer_cmd(addr: int, data: bytes) -> tuple[int, float, float, float] | None:
  """Bit-exact decoder matching opendbc/safety/modes/ford.h & carcontroller_ext.py for 0x3D3 & 0x3D6.

  Returns (mode, c1_path_angle_rad, c2_curv, c3_curv_rate) in openpilot curvature sign convention
  (carcontroller_ext packs negated -path_angle, -apply_curvature, -curvature_rate onto CAN).
  """
  if len(data) < 8:
    return None
  if addr == FORD_LMC_ADDR:
    mode = (data[4] >> 2) & 0x7
    raw_curv = (data[0] << 3) | (data[1] >> 5)
    raw_rate = ((data[1] & 0x1F) << 8) | data[2]
    raw_angle = (data[3] << 3) | (data[4] >> 5)
    c1 = -(raw_angle - 1000) * 0.0005
    c2 = -(raw_curv - 1000) * 0.00002
    c3 = -(raw_rate - 4096) * 0.00000025
    return mode, c1, c2, c3
  if addr == FORD_LMC2_ADDR:
    mode = (data[0] >> 4) & 0x7
    raw_curv = (data[2] << 3) | (data[3] >> 5)
    raw_rate = (data[6] << 3) | (data[7] >> 5)
    raw_angle = ((data[3] & 0x1F) << 6) | (data[4] >> 2)
    c1 = -(raw_angle - 1000) * 0.0005
    c2 = -(raw_curv - 1000) * 0.00002
    c3 = -(raw_rate - 1024) * 0.000001
    return mode, c1, c2, c3
  return None


def _speed_bin_name(v_ego: float) -> str | None:
  for name, lo, hi in SPEED_BINS:
    if lo <= v_ego < hi:
      return name
  return None


def _curv_bin_name(abs_k: float) -> str | None:
  for name, lo, hi in CURV_BINS:
    if lo <= abs_k < hi:
      return name
  return None


class PlantSysIdAccumulator:
  """Single-pass streaming plant system-ID collector for rlog/qlog routes."""

  def __init__(self, *, main_bus: int | None = None) -> None:
    # Ford CAN command & telemetry counters
    self._main_bus: int | None = int(main_bus) if main_bus is not None else None
    self._detected_main_bus: int | None = self._main_bus
    self._steer_addr: int | None = None
    self._is_canfd: bool = False
    self._last_tx_t: float | None = None
    self._tx_dts: list[float] = []
    self._c1_active_frames: int = 0
    self._c2_active_frames: int = 0
    self._c3_active_frames: int = 0
    self._max_abs_c1: float = 0.0
    self._max_abs_curv: float = 0.0
    self._max_abs_lat_accel: float = 0.0
    self._eps_lim_counts: list[int] = [0, 0, 0, 0]  # 0=none, 1=close, 2=reached, 3=driver
    self._eps_ste_counts: list[int] = [0, 0, 0, 0, 0]  # 0=unavail, 1=avail, 2=active, 3=rampout, 4=denied
    self._eps_unavail_while_active: int = 0
    self._eps_rampout_count: int = 0
    self._eps_denied_count: int = 0
    self._eps_derated_frames: int = 0
    self._last_canfd_ste: int | None = None
    self._peak_eps_amps: float = 0.0
    self._min_eps_voltage_v: float | None = None
    self._can_presence: dict[int, int] = {addr: 0 for addr in _DISCOVERY_ADDRS}
    self._drive_modes_seen: set[int] = set()
    self._silent_atten_s: float = 0.0
    self._silent_atten_episodes: int = 0
    self._silent_atten_last_t: float = -1e9

    # Rolling command buffers (reset per segment)
    self._c1_buf: deque[tuple[float, float, float, bool]] = deque(maxlen=200)  # (t, c1, v, clean)
    self._cmd_k_buf: deque[tuple[float, float, float, bool]] = deque(maxlen=200)  # (t, des_k, v, clean)
    self._last_c1_cmd: float = 0.0
    self._last_c1_active: bool = False

    # Open-loop Ford M_plant(v, |kappa|) table:
    # key -> [n, sum_v, sum_absk, sum_c1_k, sum_k2, sum_c1_2, sum_c1_yk, sum_yk2]
    self._m_cells: dict[tuple[str, str], list[float]] = {}

    # Causal FOPDT (L, tau) streaming filter bank (updated at 20 Hz):
    # Curve banks (0.5..12 /km) + straightaway sub-highway (8..21 m/s) & highway (>=22 m/s) banks
    # so any Ford feedback bundle reveals straightaway rack-pole lag & sub-highway lagd residuals.
    self._last_fopdt_t: float = -1e9
    n_grid = len(FOPDT_L_MS) * len(FOPDT_TAU_MS)
    self._fopdt_c1_states: list[float] = [0.0] * n_grid
    # [n, sum_st, sum_k, sum_st2, sum_stk, sum_k2]
    self._fopdt_c1_acc: list[list[float]] = [[0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(n_grid)]
    self._fopdt_subhwy_str_c1_acc: list[list[float]] = [[0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(n_grid)]
    self._fopdt_hwy_str_c1_acc: list[list[float]] = [[0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(n_grid)]
    self._fopdt_des_states: list[float] = [0.0] * n_grid
    self._fopdt_des_acc: list[list[float]] = [[0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(n_grid)]
    self._fopdt_subhwy_str_des_acc: list[list[float]] = [[0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(n_grid)]
    self._delay_subhwy_samples: list[float] = []
    self._delay_hwy_samples: list[float] = []

    # Universal steer-angle vs curvature (effective steerRatio * wheelbase & understeer gradient)
    # low speed (6-15 m/s) vs highway (22-34 m/s): [n, sum_ang_k, sum_k2, sum_ang2, sum_v]
    self._steer_ratio_low: list[float] = [0.0, 0.0, 0.0, 0.0, 0.0]
    self._steer_ratio_hwy: list[float] = [0.0, 0.0, 0.0, 0.0, 0.0]
    # Actual curvature (pinion/VM) vs RCM yaw curvature agreement: [n, sum_a_y, sum_y2, sum_a2]
    self._pinion_vs_yaw: list[float] = [0.0, 0.0, 0.0, 0.0]

    # Standstill RCM yaw bias samples
    self._standstill_yaws: list[float] = []

    # Longitudinal standstill breakaway lag, 1st-gear takeoff profiles, & engine RPM telemetry
    self._launch_cmd_t: float | None = None
    self._launch_lags_ms: list[float] = []
    self._takeoff_t0: float | None = None
    self._takeoff_t10: float | None = None
    self._takeoff_t15: float | None = None
    self._takeoff_v2: float | None = None
    self._takeoff_peak_a: float = 0.0
    self._takeoffs: list[dict[str, Any]] = []
    self._rpm_seen: bool = False
    self._max_rpm_sub49: float = 0.0
    self._rpm_hang_s: float = 0.0
    self._rpm_hang_episodes: int = 0
    self._rpm_hang_last_t: float = -1e9
    self._last_rpm: float = 0.0
    self._last_rpm_t: float = -1e9
    self._long_active: bool = False
    self._a_target: float = 0.0
    self._max_pos_a_ego: float = 0.0
    self._min_neg_a_ego: float = 0.0

    # Lane-centering bias & road-roll profile: suburban (11-21 m/s) vs highway (>=22 m/s)
    # [n, sum_c_cm, sum_c2_cm2, n_roll, sum_roll_deg, n_lc, sum_lc_mrad]
    self._lc_suburban: list[float] = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    self._lc_highway: list[float] = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    # Per-segment latest carState kinematics
    self._v_ego: float = 0.0
    self._yaw_rate: float = 0.0
    self._steer_angle_deg: float = 0.0
    self._standstill: bool = False
    self._a_ego: float = 0.0
    self._gas_pressed: bool = False
    self._brake_pressed: bool = False

  def set_main_bus(self, main_bus: int) -> None:
    """Explicitly bind the Ford main powertrain CAN bus (e.g. CanBus(CP).main = 0 or 4)."""
    bus = int(main_bus)
    self._main_bus = bus
    self._detected_main_bus = bus

  def _accept_main_bus(self, src: int) -> bool:
    if self._main_bus is not None:
      return src == self._main_bus
    if self._detected_main_bus is not None:
      return src == self._detected_main_bus
    # Ford CanBus.main is always offset by a multiple of 4 (0, 4, 8, ...); radar=+1, camera=+2.
    if src >= 0 and (src % 4) == 0:
      self._detected_main_bus = src
      return True
    return False

  def start_segment(self) -> None:
    self._last_tx_t = None
    self._c1_buf.clear()
    self._cmd_k_buf.clear()
    self._last_c1_cmd = 0.0
    self._last_c1_active = False
    self._last_canfd_ste = None
    self._last_fopdt_t = -1e9
    self._fopdt_c1_states = [0.0] * len(self._fopdt_c1_states)
    self._fopdt_des_states = [0.0] * len(self._fopdt_des_states)
    self._launch_cmd_t = None
    self._takeoff_t0 = None
    self._takeoff_t10 = None
    self._takeoff_t15 = None
    self._takeoff_v2 = None
    self._takeoff_peak_a = 0.0
    self._silent_atten_s = 0.0
    self._rpm_hang_s = 0.0
    self._last_rpm_t = -1e9

  def observe_car_state(
    self,
    t_s: float,
    *,
    v_ego: float,
    yaw_rate: float,
    steering_angle_deg: float,
    standstill: bool,
    a_ego: float,
    gas_pressed: bool,
    brake_pressed: bool,
  ) -> None:
    if math.isfinite(v_ego) and 0.0 <= v_ego < 90.0:
      self._v_ego = v_ego
    if math.isfinite(yaw_rate) and abs(yaw_rate) < 3.0:
      self._yaw_rate = yaw_rate
    if math.isfinite(steering_angle_deg) and abs(steering_angle_deg) < 900.0:
      self._steer_angle_deg = steering_angle_deg
    self._standstill = bool(standstill)
    self._gas_pressed = bool(gas_pressed)
    self._brake_pressed = bool(brake_pressed)
    if math.isfinite(a_ego) and abs(a_ego) < 12.0:
      self._a_ego = a_ego
      if a_ego > self._max_pos_a_ego:
        self._max_pos_a_ego = a_ego
      if a_ego < self._min_neg_a_ego:
        self._min_neg_a_ego = a_ego

    # Collect standstill yaw-rate bias samples (detects permanent RCM zero-offsets like -0.010 rad/s)
    if self._standstill and self._v_ego < 0.05 and abs(self._yaw_rate) < 0.05 and len(self._standstill_yaws) < 400:
      self._standstill_yaws.append(self._yaw_rate)

    # Measure standstill-to-rollout breakaway delay & 1st-gear takeoff profile (0 -> 10 / 15 mph)
    if self._launch_cmd_t is not None:
      if self._gas_pressed or self._brake_pressed:
        self._launch_cmd_t = None
      elif not self._standstill and self._v_ego >= 0.25:
        lag_ms = (t_s - self._launch_cmd_t) * 1000.0
        if 20.0 <= lag_ms <= 4000.0 and len(self._launch_lags_ms) < 40:
          self._launch_lags_ms.append(lag_ms)
        if self._takeoff_t0 is None and len(self._takeoffs) < 8:
          self._takeoff_t0 = self._launch_cmd_t
          self._takeoff_t10 = None
          self._takeoff_t15 = None
          self._takeoff_v2 = None
          self._takeoff_peak_a = max(0.0, self._a_ego)
        self._launch_cmd_t = None
      elif (t_s - self._launch_cmd_t) > 4.5:
        self._launch_cmd_t = None

    if self._takeoff_t0 is not None:
      elapsed = t_s - self._takeoff_t0
      if not self._long_active or self._gas_pressed or self._brake_pressed or elapsed < 0.0:
        self._takeoff_t0 = None
      else:
        if self._a_ego > self._takeoff_peak_a:
          self._takeoff_peak_a = self._a_ego
        v_mph = self._v_ego * 2.23693629
        if self._takeoff_v2 is None and elapsed >= 2.0:
          self._takeoff_v2 = v_mph
        if self._takeoff_t10 is None and v_mph >= 10.0:
          self._takeoff_t10 = elapsed
        if self._takeoff_t15 is None and v_mph >= 15.0:
          self._takeoff_t15 = elapsed
        if self._takeoff_t15 is not None or elapsed >= 8.0:
          if self._takeoff_t10 is not None or self._takeoff_v2 is not None:
            self._takeoffs.append({
              "vAt2sMph": round(self._takeoff_v2, 1) if self._takeoff_v2 is not None else None,
              "t10MphS": round(self._takeoff_t10, 2) if self._takeoff_t10 is not None else None,
              "t15MphS": round(self._takeoff_t15, 2) if self._takeoff_t15 is not None else None,
              "peakAEgo": round(self._takeoff_peak_a, 2),
            })
          self._takeoff_t0 = None

  def observe_long_plan(self, t_s: float, *, long_active: bool, a_target: float, should_stop: bool) -> None:
    self._long_active = bool(long_active)
    if math.isfinite(a_target):
      self._a_target = a_target
    if (long_active and self._standstill and not should_stop and
        not self._gas_pressed and not self._brake_pressed and
        math.isfinite(a_target) and a_target >= 0.40):
      if self._launch_cmd_t is None:
        self._launch_cmd_t = t_s
    elif not long_active or should_stop or (math.isfinite(a_target) and a_target < 0.15):
      self._launch_cmd_t = None

  def observe_lane_centering(
    self,
    *,
    v_ego: float,
    center_m: float,
    roll_rad: float | None,
    lc_curv: float | None,
    clean_both_lines: bool,
  ) -> None:
    if not clean_both_lines or not (math.isfinite(v_ego) and math.isfinite(center_m)) or abs(center_m) > 2.0:
      return
    acc = None
    if 11.0 <= v_ego < 21.0:
      acc = self._lc_suburban
    elif v_ego >= 22.0:
      acc = self._lc_highway
    if acc is None:
      return
    c_cm = center_m * 100.0
    acc[0] += 1.0
    acc[1] += c_cm
    acc[2] += c_cm * c_cm
    if roll_rad is not None and math.isfinite(roll_rad) and abs(roll_rad) < 0.5:
      acc[3] += 1.0
      acc[4] += math.degrees(roll_rad)
    if lc_curv is not None and math.isfinite(lc_curv) and abs(lc_curv) < 0.02:
      acc[5] += 1.0
      acc[6] += lc_curv * 1000.0

  def observe_sendcan(self, t_s: float, can_msgs: Any) -> None:
    for msg in can_msgs:
      addr = int(getattr(msg, "address", 0))
      if addr not in (FORD_LMC_ADDR, FORD_LMC2_ADDR):
        continue
      src = int(getattr(msg, "src", 0))
      if not self._accept_main_bus(src):
        continue
      dat = bytes(getattr(msg, "dat", b""))
      decoded = decode_ford_steer_cmd(addr, dat)
      if decoded is None:
        continue
      mode, c1, c2, c3 = decoded
      if self._steer_addr is None:
        self._steer_addr = addr
        self._is_canfd = (addr == FORD_LMC2_ADDR)
      if self._last_tx_t is not None:
        dt = t_s - self._last_tx_t
        if 0.004 <= dt <= 0.20 and len(self._tx_dts) < 600:
          self._tx_dts.append(dt)
      self._last_tx_t = t_s
      active = mode in (1, 2)
      self._last_c1_active = active
      self._last_c1_cmd = c1 if active else 0.0
      if active:
        if abs(c1) > 1e-4:
          self._c1_active_frames += 1
        if abs(c2) > 1e-5:
          self._c2_active_frames += 1
        if abs(c3) > 1e-6:
          self._c3_active_frames += 1
        if abs(c1) > self._max_abs_c1:
          self._max_abs_c1 = abs(c1)

  def observe_can(self, can_msgs: Any, *, lat_active: bool = False, t_s: float | None = None) -> None:
    active_now = bool(lat_active or self._last_c1_active)
    for msg in can_msgs:
      addr = int(getattr(msg, "address", 0))
      if addr not in self._can_presence:
        continue
      if not self._accept_main_bus(int(getattr(msg, "src", 0))):
        continue
      dat = bytes(getattr(msg, "dat", b""))
      if len(dat) < 8:
        continue
      self._can_presence[addr] += 1
      if addr == FORD_BRAKE_SYS3_ADDR:
        mode = (dat[5] >> 1) & 0x1F
        if mode < 31 and len(self._drive_modes_seen) < 16:
          self._drive_modes_seen.add(mode)
        continue
      if addr == FORD_ENG_THROTTLE_ADDR:
        raw_rpm = ((dat[3] & 0x1F) << 8) | dat[4]
        if raw_rpm != 0x1FFF:
          rpm = raw_rpm * 2.0
          if 300.0 <= rpm <= 8500.0:
            self._rpm_seen = True
            self._last_rpm = rpm
            if self._v_ego < 22.0 and rpm > self._max_rpm_sub49:
              self._max_rpm_sub49 = rpm
            if t_s is not None and math.isfinite(t_s):
              dt_r = (t_s - self._last_rpm_t) if (0.0 < (t_s - self._last_rpm_t) <= 0.2) else 0.01
              self._last_rpm_t = t_s
              if (self._long_active and not self._gas_pressed and not self._brake_pressed
                  and self._v_ego < 22.0 and self._a_target > 0.2 and rpm >= 3400.0):
                self._rpm_hang_s += dt_r
                if self._rpm_hang_s >= 0.50 and (t_s - self._rpm_hang_last_t) >= 4.0:
                  self._rpm_hang_episodes += 1
                  self._rpm_hang_last_t = t_s
                  self._rpm_hang_s = 0.0
              else:
                self._rpm_hang_s = max(0.0, self._rpm_hang_s - 2.0 * dt_r)
        continue
      if addr == FORD_EPAS_INFO_ADDR:
        mod_stat = (dat[6] >> 5) & 0x7
        if mod_stat == 1:
          self._eps_derated_frames += 1
        raw_i = ((dat[2] & 0x3F) << 6) | (dat[3] >> 2)
        if raw_i != 4095:
          amps = abs(raw_i * 0.05 - 64.0)
          if amps < 135.0 and amps > self._peak_eps_amps:
            self._peak_eps_amps = amps
        raw_u = dat[4]
        if raw_u != 255:
          volts = raw_u * 0.05 + 6.0
          if 6.5 <= volts <= 18.0 and (self._min_eps_voltage_v is None or volts < self._min_eps_voltage_v):
            self._min_eps_voltage_v = volts
        continue
      if addr == FORD_PINION_ADDR or self._steer_addr is None:
        continue
      if addr == FORD_LKA3_ADDR:
        if self._is_canfd:
          ste = dat[2] & 0x7
          lim = dat[4] & 0x3
          self._last_canfd_ste = ste
          self._eps_lim_counts[lim] += 1
          if 0 <= ste < len(self._eps_ste_counts):
            self._eps_ste_counts[ste] += 1
          if ste == 0 and active_now:
            self._eps_unavail_while_active += 1
          elif ste == 3:
            self._eps_rampout_count += 1
          elif ste == 4:
            self._eps_denied_count += 1
        elif (dat[0] >> 6) & 0x1:
          # Classic CAN 0x3CC (Lane_Assist_Data3_FD1) carries LaActDeny_B_Actl; LatCtlLim_D_Stat
          # and LatCtlSte_D_Stat are CAN-FD only in ford_lincoln_base_pt.dbc.
          self._eps_denied_count += 1

  def observe_controls(
    self,
    t_s: float,
    *,
    desired_curv: float,
    actual_curv: float,
    v_ego: float,
    clean_settled: bool,
    live_delay_s: float,
  ) -> None:
    if not (math.isfinite(desired_curv) and math.isfinite(actual_curv) and math.isfinite(v_ego)):
      return
    abs_k = abs(actual_curv)
    if abs_k < 0.05:
      if abs_k > self._max_abs_curv:
        self._max_abs_curv = abs_k
      lat_a = abs_k * v_ego * v_ego
      if lat_a < 10.0 and lat_a > self._max_abs_lat_accel:
        self._max_abs_lat_accel = lat_a

    # Multi-vehicle CAN-FD System-ID proved 0x3D6 LatCtl_D2_Rq can read active while 0x3CC
    # LatCtlSte_D_Stat is still 0/1/3/4 (standby/ramp-out). Gate plant-ID accumulators strictly on
    # PSCM-confirmed ContLatCtrl (ste == 2) when CAN-FD 0x3CC telemetry is present.
    canfd_pscm_unconfirmed = (
      self._is_canfd and self._last_canfd_ste is not None and self._last_canfd_ste != 2
    )
    clean_sysid = bool(clean_settled and not canfd_pscm_unconfirmed)

    # Record command history for delay-aligned plant ID
    self._cmd_k_buf.append((t_s, desired_curv, v_ego, clean_sysid))
    if self._steer_addr is not None:
      c1_now = self._last_c1_cmd if self._last_c1_active else 0.0
      self._c1_buf.append((t_s, c1_now, v_ego, clean_sysid and self._last_c1_active))

    # 1. Universal effective steerAngleRad / curvature ratio (identifies steerRatio & understeer gradient)
    if clean_sysid and abs_k >= 0.0008 and abs(self._steer_angle_deg) > 1.0:
      ang_rad = -math.radians(self._steer_angle_deg)  # +right matching openpilot curvature
      target_acc = None
      if 6.0 <= v_ego < 15.0:
        target_acc = self._steer_ratio_low
      elif 22.0 <= v_ego < 34.0:
        target_acc = self._steer_ratio_hwy
      if target_acc is not None:
        target_acc[0] += 1.0
        target_acc[1] += ang_rad * actual_curv
        target_acc[2] += actual_curv * actual_curv
        target_acc[3] += ang_rad * ang_rad
        target_acc[4] += v_ego

    # 2. Subsampled 20 Hz updates for Ford M_plant(v, |kappa|) table & FOPDT (L, tau) grid
    dt_f = t_s - self._last_fopdt_t
    if dt_f < 0.048:
      return
    if dt_f > 0.25:
      dt_f = 0.05
    self._last_fopdt_t = t_s

    yaw_k = (-self._yaw_rate / v_ego) if v_ego >= 6.0 else 0.0
    align_delay = max(0.10, min(0.50, float(live_delay_s) if math.isfinite(live_delay_s) else 0.28))

    # Track speed-split live lagd samples, pinion-vs-yaw agreement, & silent PSCM attenuation episodes
    if clean_sysid and math.isfinite(live_delay_s) and 0.05 <= live_delay_s <= 0.80:
      if 8.0 <= v_ego < 21.0 and len(self._delay_subhwy_samples) < 400:
        self._delay_subhwy_samples.append(live_delay_s)
      elif v_ego >= 22.0 and len(self._delay_hwy_samples) < 400:
        self._delay_hwy_samples.append(live_delay_s)
    if clean_sysid and v_ego >= 8.0 and abs_k >= 0.0008 and abs(yaw_k) >= 0.0005:
      self._pinion_vs_yaw[0] += 1.0
      self._pinion_vs_yaw[1] += actual_curv * yaw_k
      self._pinion_vs_yaw[2] += yaw_k * yaw_k
      self._pinion_vs_yaw[3] += actual_curv * actual_curv
    if (clean_sysid and v_ego > 9.0 and abs(desired_curv) >= 0.0008
        and abs(desired_curv - actual_curv) >= 0.0006
        and (actual_curv * desired_curv <= 0.0 or abs(actual_curv) < 0.35 * abs(desired_curv))):
      self._silent_atten_s += dt_f
      if self._silent_atten_s >= 0.70 and (t_s - self._silent_atten_last_t) >= 5.0:
        self._silent_atten_episodes += 1
        self._silent_atten_last_t = t_s
        self._silent_atten_s = 0.0
    else:
      self._silent_atten_s = 0.0

    # 2a. Ford open-loop c1 -> measured curvature M_plant(v, |kappa|) cells
    if self._steer_addr is not None and len(self._c1_buf) >= 3 and clean_sysid and v_ego >= 6.0:
      want_t = t_s - align_delay
      # Find closest entry in _c1_buf
      best = None
      best_err = 0.08
      for entry in self._c1_buf:
        err = abs(entry[0] - want_t)
        if err < best_err:
          best_err = err
          best = entry
      if best is not None and best[3] and abs(best[1]) >= 0.002:
        c1_al = best[1]
        v_al = best[2]
        sb = _speed_bin_name(v_al)
        cb = _curv_bin_name(abs_k)
        if sb is not None and cb is not None and (abs_k * v_al * v_al) <= 2.4:
          key = (sb, cb)
          cell = self._m_cells.get(key)
          if cell is None:
            cell = [0.0] * 8
            self._m_cells[key] = cell
          cell[0] += 1.0
          cell[1] += v_al
          cell[2] += abs_k
          cell[3] += c1_al * actual_curv
          cell[4] += actual_curv * actual_curv
          cell[5] += c1_al * c1_al
          cell[6] += c1_al * yaw_k
          cell[7] += yaw_k * yaw_k

    # 2b. Causal FOPDT (L, tau) grid update (curves + straightaway sub-highway & highway splits)
    self._update_fopdt_bank(
      t_s, dt_f, self._c1_buf, self._fopdt_c1_states, self._fopdt_c1_acc,
      actual_curv, clean_sysid, v_ego, normalize_by_v=True,
      subhwy_str_accs=self._fopdt_subhwy_str_c1_acc,
      hwy_str_accs=self._fopdt_hwy_str_c1_acc,
    )
    self._update_fopdt_bank(
      t_s, dt_f, self._cmd_k_buf, self._fopdt_des_states, self._fopdt_des_acc,
      actual_curv, clean_sysid, v_ego, normalize_by_v=False,
      subhwy_str_accs=self._fopdt_subhwy_str_des_acc,
    )

  def _update_fopdt_bank(
    self,
    t_s: float,
    dt_f: float,
    buf: deque[tuple[float, float, float, bool]],
    states: list[float],
    accs: list[list[float]],
    actual_curv: float,
    clean_settled: bool,
    v_ego: float,
    *,
    normalize_by_v: bool,
    subhwy_str_accs: list[list[float]] | None = None,
    hwy_str_accs: list[list[float]] | None = None,
  ) -> None:
    if len(buf) < 4:
      return
    # Pre-fetch delayed inputs for each L_ms in O(len(buf))
    n_tau = len(FOPDT_TAU_MS)
    delayed_u: list[tuple[float, bool] | None] = [None] * len(FOPDT_L_MS)
    for li, l_ms in enumerate(FOPDT_L_MS):
      want_t = t_s - (l_ms * 1e-3)
      best = None
      best_err = 0.07
      for entry in buf:
        err = abs(entry[0] - want_t)
        if err < best_err:
          best_err = err
          best = entry
      if best is not None:
        u = (best[1] / max(best[2], 6.0)) if normalize_by_v else best[1]
        delayed_u[li] = (u, best[3])

    abs_k = abs(actual_curv)
    acc_curve = clean_settled and v_ego >= 8.0 and 0.0005 <= abs_k <= 0.012 and (abs_k * v_ego * v_ego) <= 2.2
    acc_subhwy_str = (subhwy_str_accs is not None and clean_settled and 8.0 <= v_ego < 21.0 and 0.00008 <= abs_k <= 0.00075)
    acc_hwy_str = (hwy_str_accs is not None and clean_settled and v_ego >= 22.0 and 0.00006 <= abs_k <= 0.00060)
    k2 = actual_curv * actual_curv
    for li, item in enumerate(delayed_u):
      if item is None:
        continue
      u_val, u_clean = item
      base_idx = li * n_tau
      for ti, tau_ms in enumerate(FOPDT_TAU_MS):
        idx = base_idx + ti
        alpha = 1.0 - math.exp(-dt_f / (tau_ms * 1e-3))
        st = states[idx] + alpha * (u_val - states[idx])
        states[idx] = st
        if not u_clean:
          continue
        abs_st = abs(st)
        if acc_curve and abs_st >= 0.0002:
          acc = accs[idx]
          acc[0] += 1.0
          acc[1] += st
          acc[2] += actual_curv
          acc[3] += st * st
          acc[4] += st * actual_curv
          acc[5] += k2
        if acc_subhwy_str and abs_st >= 0.00008:
          acc_s = subhwy_str_accs[idx]  # type: ignore[index]
          acc_s[0] += 1.0
          acc_s[1] += st
          acc_s[2] += actual_curv
          acc_s[3] += st * st
          acc_s[4] += st * actual_curv
          acc_s[5] += k2
        if acc_hwy_str and abs_st >= 0.00006:
          acc_h = hwy_str_accs[idx]  # type: ignore[index]
          acc_h[0] += 1.0
          acc_h[1] += st
          acc_h[2] += actual_curv
          acc_h[3] += st * st
          acc_h[4] += st * actual_curv
          acc_h[5] += k2

  @staticmethod
  def _best_fopdt(
    accs: list[list[float]],
    signal_name: str,
    *,
    min_std_k: float = 0.00025,
    min_std_st: float = 0.00015,
  ) -> dict[str, Any] | None:
    n_tau = len(FOPDT_TAU_MS)
    scored: list[tuple[float, int, int, float, int]] = []
    for li, l_ms in enumerate(FOPDT_L_MS):
      for ti, tau_ms in enumerate(FOPDT_TAU_MS):
        acc = accs[li * n_tau + ti]
        n = int(acc[0])
        if n < 30:
          continue
        mean_st = acc[1] / n
        mean_k = acc[2] / n
        var_st = acc[3] - acc[1] * mean_st
        var_k = acc[5] - acc[2] * mean_k
        cov = acc[4] - acc[1] * mean_k
        if var_st <= 1e-12 or var_k <= 1e-12 or cov <= 0.0:
          continue
        if math.sqrt(var_st / n) < min_std_st or math.sqrt(var_k / n) < min_std_k:
          continue
        r2 = min(1.0, (cov * cov) / (var_st * var_k))
        gain = cov / var_st
        scored.append((r2, l_ms, tau_ms, gain, n))
    if not scored:
      return None
    scored.sort(key=lambda row: row[0], reverse=True)
    best_r2, best_l, best_tau, best_gain, best_n = scored[0]
    return {
      "signal": signal_name,
      "samples": best_n,
      "bestLMs": best_l,
      "bestTauMs": best_tau,
      "bestR2": round(best_r2, 4),
      "gainAtBest": round(best_gain, 4),
      "topGrid": [
        {"lMs": r[1], "tauMs": r[2], "r2": round(r[0], 4), "gain": round(r[3], 4)}
        for r in scored[:5]
      ],
    }

  def finalize(self) -> dict[str, Any]:
    out: dict[str, Any] = {"version": 2}

    # 1. Ford CAN control, EPS telemetry, & optional CAN capability discovery
    if self._steer_addr is not None:
      cadence_hz = None
      if len(self._tx_dts) >= 5:
        med_dt = statistics.median(self._tx_dts)
        if med_dt > 1e-4:
          cadence_hz = round(1.0 / med_dt, 1)
      can_ctrl: dict[str, Any] = {
        "steerAddr": f"0x{self._steer_addr:03X}",
        "canfd": self._is_canfd,
        "cadenceHz": cadence_hz,
        "c1ActiveFrames": self._c1_active_frames,
        "c2ActiveFrames": self._c2_active_frames,
        "c3ActiveFrames": self._c3_active_frames,
        "maxAbsC1Rad": round(self._max_abs_c1, 4),
        "epsDeniedCount": self._eps_denied_count,
        "epsDeratedFrames": self._eps_derated_frames,
        "peakEpsAmps": round(self._peak_eps_amps, 1) if self._peak_eps_amps > 0.0 else None,
        "minEpsVoltageV": round(self._min_eps_voltage_v, 2) if self._min_eps_voltage_v is not None else None,
        "silentAttenEpisodes": self._silent_atten_episodes,
      }
      if self._is_canfd:
        can_ctrl["epsLimCounts"] = {
          "none": self._eps_lim_counts[0],
          "close": self._eps_lim_counts[1],
          "reached": self._eps_lim_counts[2],
          "driver": self._eps_lim_counts[3],
        }
        can_ctrl["epsSteCounts"] = {
          "unavail": self._eps_ste_counts[0],
          "avail": self._eps_ste_counts[1],
          "active": self._eps_ste_counts[2],
          "rampout": self._eps_ste_counts[3],
          "denied": self._eps_ste_counts[4],
        }
        can_ctrl["epsUnavailWhileActive"] = self._eps_unavail_while_active
        can_ctrl["epsRampOutCount"] = self._eps_rampout_count
      out["canControl"] = can_ctrl
    present_map = {f"0x{addr:03X}": cnt for addr, cnt in self._can_presence.items() if cnt > 0}
    if present_map or self._drive_modes_seen:
      disc: dict[str, Any] = {"canPresence": present_map}
      if self._drive_modes_seen:
        disc["driveModesSeen"] = sorted(self._drive_modes_seen)
      out["canDiscovery"] = disc

    # 2. Empirical Ford open-loop lookahead matrix M_plant(v, |kappa|)
    m_table: dict[str, dict[str, Any]] = {}
    for (sb, cb), cell in sorted(self._m_cells.items()):
      n = int(cell[0])
      if n < 15 or cell[4] <= 1e-12 or cell[5] <= 1e-12:
        continue
      v_mean = cell[1] / n
      k_mean = cell[2] / n
      m_plant = cell[3] / cell[4]  # meters: c1 / kappa_meas
      r = cell[3] / math.sqrt(cell[4] * cell[5])
      row: dict[str, Any] = {
        "n": n,
        "vMean": round(v_mean, 2),
        "kMeanMrad": round(k_mean * 1000.0, 2),
        "mPlantM": round(m_plant, 3),
        "mOverV": round(m_plant / max(v_mean, 0.5), 4),
        "r2": round(min(1.0, max(0.0, r * r)), 4),
      }
      if cell[7] > 1e-12:
        row["yawMPlantM"] = round(cell[6] / cell[7], 3)
      m_table.setdefault(sb, {})[cb] = row
    if m_table:
      out["fordPlantLookaheadM"] = m_table

    # 3. FOPDT (L, tau) fit: curve open/closed-loop + straightaway sub-highway & highway splits
    fopdt_c1 = self._best_fopdt(self._fopdt_c1_acc, "ford_c1_over_v")
    fopdt_des = self._best_fopdt(self._fopdt_des_acc, "desired_curv")
    fopdt_subhwy_str_c1 = self._best_fopdt(
      self._fopdt_subhwy_str_c1_acc, "ford_c1_over_v_subhwy_straight", min_std_k=0.00005, min_std_st=0.00004,
    )
    fopdt_hwy_str_c1 = self._best_fopdt(
      self._fopdt_hwy_str_c1_acc, "ford_c1_over_v_hwy_straight", min_std_k=0.00004, min_std_st=0.00003,
    )
    fopdt_subhwy_str_des = self._best_fopdt(
      self._fopdt_subhwy_str_des_acc, "desired_curv_subhwy_straight", min_std_k=0.00005, min_std_st=0.00004,
    )
    if fopdt_c1 is not None:
      out["fopdtOpenLoop"] = fopdt_c1
    if fopdt_des is not None:
      out["fopdtClosedLoop"] = fopdt_des
    if fopdt_subhwy_str_c1 is not None:
      out["fopdtSubhwyStraightOpenLoop"] = fopdt_subhwy_str_c1
    if fopdt_hwy_str_c1 is not None:
      out["fopdtHwyStraightOpenLoop"] = fopdt_hwy_str_c1
    if fopdt_subhwy_str_des is not None:
      out["fopdtSubhwyStraightClosedLoop"] = fopdt_subhwy_str_des

    delay_by_speed: dict[str, Any] = {}
    subhwy_med = None
    if len(self._delay_subhwy_samples) >= 10:
      subhwy_med = float(statistics.median(self._delay_subhwy_samples))
      delay_by_speed["subhwyMedianS"] = round(subhwy_med, 3)
    if len(self._delay_hwy_samples) >= 10:
      delay_by_speed["hwyMedianS"] = round(float(statistics.median(self._delay_hwy_samples)), 3)
    if (subhwy_med is not None and fopdt_subhwy_str_c1 is not None
        and fopdt_subhwy_str_c1["bestR2"] >= 0.65):
      total_str_s = (fopdt_subhwy_str_c1["bestLMs"] + fopdt_subhwy_str_c1["bestTauMs"]) * 1e-3
      delay_by_speed["subhwyStraightTotalLagS"] = round(total_str_s, 3)
      delay_by_speed["subhwyDelayGapS"] = round(total_str_s - subhwy_med, 3)
    if delay_by_speed:
      out["liveDelayBySpeed"] = delay_by_speed

    # 4. Universal effective steering kinematics & understeer gradient (steerAngleRad / curvature)
    kin: dict[str, Any] = {
      "maxAbsCurvMrad": round(self._max_abs_curv * 1000.0, 2),
      "maxAbsLatAccelMps2": round(self._max_abs_lat_accel, 2),
    }
    for label, acc in (("steerRadPerCurvLowV", self._steer_ratio_low), ("steerRadPerCurvHwyV", self._steer_ratio_hwy)):
      n = int(acc[0])
      if n >= 20 and acc[2] > 1e-12:
        kin[label] = round(acc[1] / acc[2], 2)
        kin[f"{label}MeanV"] = round(acc[4] / n, 1)
    if int(self._pinion_vs_yaw[0]) >= 20 and self._pinion_vs_yaw[2] > 1e-12 and self._pinion_vs_yaw[3] > 1e-12:
      kin["pinionVsYawRatio"] = round(self._pinion_vs_yaw[1] / self._pinion_vs_yaw[2], 3)
      r_py = self._pinion_vs_yaw[1] / math.sqrt(self._pinion_vs_yaw[2] * self._pinion_vs_yaw[3])
      kin["pinionVsYawR2"] = round(min(1.0, max(0.0, r_py * r_py)), 4)
    if len(self._standstill_yaws) >= 20:
      kin["standstillYawBiasRadS"] = round(float(statistics.median(self._standstill_yaws)), 5)
    out["kinematics"] = kin

    # 5. Lane-centering bias & road-roll profile (suburban vs highway)
    lc_prof: dict[str, Any] = {}
    for label, acc in (("suburban", self._lc_suburban), ("highway", self._lc_highway)):
      n = int(acc[0])
      if n >= 20:
        mean_c = acc[1] / n
        var_c = max(0.0, (acc[2] / n) - mean_c * mean_c)
        entry: dict[str, Any] = {
          "n": n,
          "centerMeanCm": round(mean_c, 2),
          "centerStdCm": round(math.sqrt(var_c), 2),
        }
        n_roll = int(acc[3])
        if n_roll > 0:
          entry["rollMeanDeg"] = round(acc[4] / n_roll, 2)
        n_lc = int(acc[5])
        if n_lc > 0:
          entry["lcMeanMrad"] = round(acc[6] / n_lc, 4)
        lc_prof[label] = entry
    if lc_prof:
      out["laneCenteringProfile"] = lc_prof

    # 6. Longitudinal plant summary (standstill launch lag, 1st-gear takeoffs, RPM profile, & accel envelope)
    long_info: dict[str, Any] = {
      "maxPosAEgo": round(self._max_pos_a_ego, 2),
      "minNegAEgo": round(self._min_neg_a_ego, 2),
    }
    if self._launch_lags_ms:
      long_info["standstillLaunchLagMs"] = {
        "count": len(self._launch_lags_ms),
        "median": round(float(statistics.median(self._launch_lags_ms)), 0),
        "p90": round(float(sorted(self._launch_lags_ms)[int(0.9 * (len(self._launch_lags_ms) - 1))]), 0),
      }
    if self._takeoffs:
      long_info["takeoffs"] = self._takeoffs
    if self._rpm_seen:
      long_info["rpmProfile"] = {
        "rpmSeen": True,
        "maxRpmSub49Mph": round(self._max_rpm_sub49, 0),
        "rpmHangEpisodes": self._rpm_hang_episodes,
      }
    out["longitudinalPlant"] = long_info
    return out


SYSID_RETAIN_SERVICES: frozenset[str] = frozenset((
  "carParams", "carState", "carControl", "controlsState", "longitudinalPlan",
  "modelV2", "liveParameters", "lateralDelay", "can", "sendcan",
))


def _ford_main_bus_from_car_params(cp: Any) -> int | None:
  if getattr(cp, "brand", "") != "ford":
    return None
  try:
    from opendbc.car.ford.fordcan import CanBus
    return int(CanBus(cp).main)
  except Exception:
    return None


def analyze_segment_events(acc: PlantSysIdAccumulator, events: Iterable[Any], *, settle_s: float = 0.8) -> None:
  """Stream decoded cereal segment events into a PlantSysIdAccumulator."""
  acc.start_segment()
  lat_active = False
  long_active = False
  v_ego = 0.0
  steering_pressed = False
  brake_pressed = False
  gas_pressed = False
  live_delay_s = 0.25
  roll_rad: float | None = None
  desired_curv = 0.0
  model_des_curv: float | None = None
  clean_since_t: float | None = None

  for event in events:
    which = event.which()
    t_s = int(getattr(event, "logMonoTime", 0)) * 1e-9
    if which == "carParams":
      if acc._main_bus is None:
        bus = _ford_main_bus_from_car_params(event.carParams)
        if bus is not None:
          acc.set_main_bus(bus)
    elif which == "sendcan":
      acc.observe_sendcan(t_s, event.sendcan)
    elif which == "can":
      acc.observe_can(event.can, lat_active=lat_active, t_s=t_s)
    elif which == "carControl":
      cc = event.carControl
      lat_active = bool(getattr(cc, "latActive", False))
      long_active = bool(getattr(cc, "longActive", False))
    elif which == "carState":
      cs = event.carState
      v_ego = float(getattr(cs, "vEgo", 0.0))
      steering_pressed = bool(getattr(cs, "steeringPressed", False))
      brake_pressed = bool(getattr(cs, "brakePressed", False))
      gas_pressed = bool(getattr(cs, "gasPressed", False))
      acc.observe_car_state(
        t_s,
        v_ego=v_ego,
        yaw_rate=float(getattr(cs, "yawRate", 0.0)),
        steering_angle_deg=float(getattr(cs, "steeringAngleDeg", 0.0)),
        standstill=bool(getattr(cs, "standstill", False)),
        a_ego=float(getattr(cs, "aEgo", 0.0)),
        gas_pressed=gas_pressed,
        brake_pressed=brake_pressed,
      )
    elif which == "longitudinalPlan":
      lp = event.longitudinalPlan
      acc.observe_long_plan(
        t_s,
        long_active=long_active,
        a_target=float(getattr(lp, "aTarget", 0.0)),
        should_stop=bool(getattr(lp, "shouldStop", False)),
      )
    elif which == "liveParameters":
      r = float(getattr(event.liveParameters, "roll", float("nan")))
      roll_rad = r if math.isfinite(r) else None
    elif which == "lateralDelay":
      d = float(getattr(event.lateralDelay, "lateralDelay", float("nan")))
      if math.isfinite(d) and 0.05 <= d <= 0.80:
        live_delay_s = d
    elif which == "controlsState":
      st = event.controlsState
      desired_curv = float(getattr(st, "desiredCurvature", 0.0))
      actual_curv = float(getattr(st, "curvature", 0.0))
      clean_now = lat_active and v_ego >= 6.0 and not (steering_pressed or brake_pressed or gas_pressed)
      if clean_now:
        if clean_since_t is None:
          clean_since_t = t_s
      else:
        clean_since_t = None
      settled = clean_since_t is not None and (t_s - clean_since_t) >= settle_s
      acc.observe_controls(
        t_s,
        desired_curv=desired_curv,
        actual_curv=actual_curv,
        v_ego=v_ego,
        clean_settled=settled,
        live_delay_s=live_delay_s,
      )
    elif which == "modelV2":
      md = event.modelV2
      action = getattr(md, "action", None)
      if action is not None:
        mc = float(getattr(action, "desiredCurvature", float("nan")))
        model_des_curv = mc if math.isfinite(mc) else None
      lines = getattr(md, "laneLines", None)
      probs = getattr(md, "laneLineProbs", None)
      if lines is not None and probs is not None and len(lines) >= 3 and len(probs) >= 3:
        if float(probs[1]) >= 0.5 and float(probs[2]) >= 0.5 and len(lines[1].y) > 0 and len(lines[2].y) > 0:
          ly0 = float(lines[1].y[0])
          ry0 = float(lines[2].y[0])
          width = ry0 - ly0
          if 2.4 <= width <= 4.6:
            lc_delta = (desired_curv - model_des_curv) if model_des_curv is not None else None
            acc.observe_lane_centering(
              v_ego=v_ego,
              center_m=0.5 * (ly0 + ry0),
              roll_rad=roll_rad,
              lc_curv=lc_delta,
              clean_both_lines=lat_active and not (steering_pressed or brake_pressed),
            )


def _default_events_loader(path: Path) -> Iterable[Any]:
  suffix = path.suffix.lower()
  if suffix in (".zst", ".bz2"):
    from openpilot.starpilot.flm.log_decode import decode_segment
    return decode_segment(path.read_bytes(), suffix[1:], retain=SYSID_RETAIN_SERVICES)
  from openpilot.tools.lib.logreader import LogReader
  return LogReader(str(path))


def extract_route_plant_sysid(
  log_paths: Iterable[str | Path],
  *,
  events_loader: Callable[[Path], Iterable[Any]] | None = None,
  main_bus: int | None = None,
) -> dict[str, Any]:
  """Extract offline plant system-ID diagnostics across one or more rlog/qlog segment files."""
  loader = events_loader if events_loader is not None else _default_events_loader
  acc = PlantSysIdAccumulator(main_bus=main_bus)
  for seg in log_paths:
    analyze_segment_events(acc, loader(Path(seg)))
  return acc.finalize()


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description="Extract offline Vehicle Plant System-ID diagnostics from route segments.")
  parser.add_argument("logs", nargs="+", help="Paths to rlog/qlog segment files (.zst, .bz2, or raw)")
  parser.add_argument("--main-bus", type=int, default=None, help="Explicit Ford main CAN bus index (auto-detected if omitted)")
  parser.add_argument("--indent", type=int, default=2, help="JSON indentation level")
  args = parser.parse_args(argv)
  summary = extract_route_plant_sysid(args.logs, main_bus=args.main_bus)
  print(json.dumps(summary, indent=args.indent))
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
