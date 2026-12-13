"""Tests for Galaxy's offline Vehicle Plant System-ID extractor."""
from __future__ import annotations

import json
import math
from types import SimpleNamespace
import unittest

from openpilot.starpilot.galaxy.plant_sysid import (
  FORD_LKA3_ADDR,
  FORD_LMC2_ADDR,
  FORD_LMC_ADDR,
  FORD_TRAILER_AID_ADDR,
  PlantSysIdAccumulator,
  decode_ford_steer_cmd,
  extract_route_plant_sysid,
)


def _pack_lmc(mode: int, c1: float, c2: float, c3: float) -> bytes:
  raw_angle = max(0, min(2047, int(round(-c1 / 0.0005)) + 1000))
  raw_curv = max(0, min(2047, int(round(-c2 / 0.00002)) + 1000))
  raw_rate = max(0, min(8191, int(round(-c3 / 0.00000025)) + 4096))
  b0 = (raw_curv >> 3) & 0xFF
  b1 = ((raw_curv & 7) << 5) | ((raw_rate >> 8) & 0x1F)
  b2 = raw_rate & 0xFF
  b3 = (raw_angle >> 3) & 0xFF
  b4 = ((raw_angle & 7) << 5) | ((mode & 7) << 2)
  return bytes([b0, b1, b2, b3, b4, 0, 0, 0])


def _pack_lmc2(mode: int, c1: float, c2: float, c3: float) -> bytes:
  raw_angle = max(0, min(2047, int(round(-c1 / 0.0005)) + 1000))
  raw_curv = max(0, min(2047, int(round(-c2 / 0.00002)) + 1000))
  raw_rate = max(0, min(2047, int(round(-c3 / 0.000001)) + 1024))
  b0 = (mode & 7) << 4
  b2 = (raw_curv >> 3) & 0xFF
  b3 = ((raw_curv & 7) << 5) | ((raw_angle >> 6) & 0x1F)
  b4 = (raw_angle & 0x3F) << 2
  b6 = (raw_rate >> 3) & 0xFF
  b7 = (raw_rate & 7) << 5
  return bytes([b0, 0, b2, b3, b4, 0, b6, b7])


class TestPlantSysId(unittest.TestCase):
  def test_decode_ford_steer_cmd_classic_and_canfd(self):
    lmc = _pack_lmc(mode=1, c1=0.05, c2=-0.002, c3=0.0001)
    dec = decode_ford_steer_cmd(FORD_LMC_ADDR, lmc)
    self.assertIsNotNone(dec)
    mode, c1, c2, c3 = dec
    self.assertEqual(mode, 1)
    self.assertAlmostEqual(c1, 0.05, places=4)
    self.assertAlmostEqual(c2, -0.002, places=5)
    self.assertAlmostEqual(c3, 0.0001, places=6)

    lmc2 = _pack_lmc2(mode=1, c1=-0.04, c2=0.003, c3=-0.0002)
    dec2 = decode_ford_steer_cmd(FORD_LMC2_ADDR, lmc2)
    self.assertIsNotNone(dec2)
    mode2, c1_2, c2_2, c3_2 = dec2
    self.assertEqual(mode2, 1)
    self.assertAlmostEqual(c1_2, -0.04, places=4)
    self.assertAlmostEqual(c2_2, 0.003, places=5)
    self.assertAlmostEqual(c3_2, -0.0002, places=6)

    self.assertIsNone(decode_ford_steer_cmd(FORD_LMC_ADDR, b"\x00\x01"))
    self.assertIsNone(decode_ford_steer_cmd(0x999, bytes(8)))

  def test_canfd_lat_ctl_ste_gating(self):
    acc = PlantSysIdAccumulator()
    acc.start_segment()
    lmc2_dat = _pack_lmc2(mode=1, c1=0.05, c2=0.0, c3=0.0)
    lka3_standby = bytes([0, 0, 0, 0, 0, 0, 0, 0])  # ste=0 (Unavailable)
    lka3_active = bytes([0, 0, 2, 0, 0, 0, 0, 0])   # ste=2 (ContLatCtrl)
    for i in range(25):
      t = i * 0.05
      acc.observe_car_state(t, v_ego=20.0, yaw_rate=-0.04, steering_angle_deg=-15.0,
                            standstill=False, a_ego=0.0, gas_pressed=False, brake_pressed=False)
      acc.observe_sendcan(t, [SimpleNamespace(address=FORD_LMC2_ADDR, src=0, dat=lmc2_dat)])
      acc.observe_can([SimpleNamespace(address=FORD_LKA3_ADDR, src=0, dat=lka3_standby)], lat_active=True, t_s=t)
      acc.observe_controls(t, desired_curv=0.002, actual_curv=0.0, v_ego=20.0, clean_settled=True, live_delay_s=0.20)
    self.assertEqual(len(acc._m_cells), 0)
    self.assertEqual(acc._silent_atten_episodes, 0)

    for i in range(25, 55):
      t = i * 0.05
      acc.observe_car_state(t, v_ego=20.0, yaw_rate=-0.04, steering_angle_deg=-15.0,
                            standstill=False, a_ego=0.0, gas_pressed=False, brake_pressed=False)
      acc.observe_sendcan(t, [SimpleNamespace(address=FORD_LMC2_ADDR, src=0, dat=lmc2_dat)])
      acc.observe_can([SimpleNamespace(address=FORD_LKA3_ADDR, src=0, dat=lka3_active)], lat_active=True, t_s=t)
      acc.observe_controls(t, desired_curv=0.002, actual_curv=0.002, v_ego=20.0, clean_settled=True, live_delay_s=0.20)
    self.assertGreater(len(acc._m_cells), 0)

  def test_synthetic_fopdt_and_lookahead_identification(self):
    acc = PlantSysIdAccumulator()
    acc.start_segment()
    dt = 0.05
    v = 20.0
    m_true = 20.0
    l_true = 0.16
    tau_true = 0.12
    cmd_hist: list[tuple[float, float]] = []
    k_meas = 0.0
    for step in range(400):  # 20 s @ 20 Hz
      t = step * dt
      k_cmd = 0.0025 * math.sin(2.0 * math.pi * 0.18 * t) + 0.0012 * math.sin(2.0 * math.pi * 0.37 * t)
      c1 = k_cmd * m_true
      cmd_hist.append((t, k_cmd))
      u_del = next((val for tt, val in reversed(cmd_hist) if tt <= t - l_true + 1e-6), 0.0)
      k_meas += (1.0 - math.exp(-dt / tau_true)) * (u_del - k_meas)
      lmc = _pack_lmc(mode=1, c1=c1, c2=0.0, c3=0.0)
      acc.observe_car_state(t, v_ego=v, yaw_rate=-k_meas * v, steering_angle_deg=-math.degrees(k_meas * 50.0),
                            standstill=False, a_ego=0.0, gas_pressed=False, brake_pressed=False)
      acc.observe_sendcan(t, [SimpleNamespace(address=FORD_LMC_ADDR, src=0, dat=lmc)])
      acc.observe_controls(t, desired_curv=k_cmd, actual_curv=k_meas, v_ego=v, clean_settled=True, live_delay_s=0.28)

    # Standstill yaw-bias check
    for step in range(30):
      acc.observe_car_state(30.0 + step * dt, v_ego=0.0, yaw_rate=0.0012, steering_angle_deg=0.0,
                            standstill=True, a_ego=0.0, gas_pressed=False, brake_pressed=False)

    summary = acc.finalize()
    encoded = json.dumps(summary)
    self.assertTrue(len(encoded) > 50)
    self.assertIn("fordPlantLookaheadM", summary)
    cell = summary["fordPlantLookaheadM"]["16_22"]["high"]
    self.assertAlmostEqual(cell["mPlantM"], m_true, delta=1.2)
    self.assertGreater(cell["r2"], 0.90)
    self.assertIn("fopdtOpenLoop", summary)
    self.assertGreater(summary["fopdtOpenLoop"]["bestR2"], 0.95)
    self.assertAlmostEqual(summary["fopdtOpenLoop"]["bestLMs"], 160, delta=40)
    self.assertAlmostEqual(summary["fopdtOpenLoop"]["bestTauMs"], 120, delta=60)
    self.assertAlmostEqual(summary["kinematics"]["standstillYawBiasRadS"], 0.0012, places=4)

  def test_classic_0x417_trailer_aid_does_not_inflate_eps_status(self):
    acc = PlantSysIdAccumulator()
    acc.start_segment()
    lmc = _pack_lmc(mode=1, c1=0.04, c2=0.0, c3=0.0)
    acc.observe_sendcan(0.05, [SimpleNamespace(address=FORD_LMC_ADDR, src=0, dat=lmc)])
    # Classic 0x417 TrailerAid_Data2 with non-zero byte 2 must only increment canPresence,
    # never inflating EPS limit/state/rampout/denied counters.
    acc.observe_can([SimpleNamespace(address=FORD_TRAILER_AID_ADDR, src=0, dat=bytes([0, 0, 0xFF, 0, 0, 0, 0, 0]))],
                    lat_active=True, t_s=0.05)
    summary = acc.finalize()
    self.assertEqual(summary["canDiscovery"]["canPresence"]["0x417"], 1)
    self.assertEqual(summary["canControl"]["epsDeniedCount"], 0)
    self.assertNotIn("epsLimCounts", summary["canControl"])
    self.assertNotIn("epsSteCounts", summary["canControl"])

    # Classic 0x3CC LaActDeny_B_Actl (bit 6 of byte 0) IS a valid DBC denial source.
    acc.observe_can([SimpleNamespace(address=FORD_LKA3_ADDR, src=0, dat=bytes([0x40, 0, 0, 0, 0, 0, 0, 0]))],
                    lat_active=True, t_s=0.10)
    summary2 = acc.finalize()
    self.assertEqual(summary2["canControl"]["epsDeniedCount"], 1)

  def test_configured_and_auto_detected_offset_main_bus(self):
    lmc2_dat = _pack_lmc2(mode=1, c1=0.04, c2=0.0, c3=0.0)
    lka3_active = bytes([0, 0, 2, 0, 1, 0, 0, 0])  # ste=2, lim=1

    # Explicit main_bus=4 accepts bus 4 and rejects bus 0 & bus 6 (camera)
    acc = PlantSysIdAccumulator(main_bus=4)
    acc.start_segment()
    for i in range(30):
      t = i * 0.05
      acc.observe_car_state(t, v_ego=20.0, yaw_rate=-0.04, steering_angle_deg=-15.0,
                            standstill=False, a_ego=0.0, gas_pressed=False, brake_pressed=False)
      acc.observe_sendcan(t, [
        SimpleNamespace(address=FORD_LMC_ADDR, src=0, dat=_pack_lmc(mode=1, c1=0.09, c2=0.0, c3=0.0)),
        SimpleNamespace(address=FORD_LMC2_ADDR, src=4, dat=lmc2_dat),
      ])
      acc.observe_can([
        SimpleNamespace(address=FORD_LKA3_ADDR, src=0, dat=bytes([0, 0, 4, 0, 2, 0, 0, 0])),
        SimpleNamespace(address=FORD_LKA3_ADDR, src=6, dat=bytes([0, 0, 4, 0, 2, 0, 0, 0])),
        SimpleNamespace(address=FORD_LKA3_ADDR, src=4, dat=lka3_active),
      ], lat_active=True, t_s=t)
      acc.observe_controls(t, desired_curv=0.002, actual_curv=0.002, v_ego=20.0, clean_settled=True, live_delay_s=0.20)
    summary = acc.finalize()
    self.assertEqual(summary["canControl"]["steerAddr"], "0x3D6")
    self.assertTrue(summary["canControl"]["canfd"])
    self.assertEqual(summary["canControl"]["epsLimCounts"]["close"], 30)
    self.assertEqual(summary["canControl"]["epsDeniedCount"], 0)
    self.assertIn("fordPlantLookaheadM", summary)

    # Auto-detected offset bus (main_bus=None) locks to src=4 and ignores camera bus 6
    acc_auto = PlantSysIdAccumulator()
    acc_auto.start_segment()
    acc_auto.observe_can([SimpleNamespace(address=FORD_LKA3_ADDR, src=6, dat=bytes([0x40, 0, 0, 0, 0, 0, 0, 0]))],
                         lat_active=True, t_s=0.0)
    acc_auto.observe_sendcan(0.05, [SimpleNamespace(address=FORD_LMC2_ADDR, src=4, dat=lmc2_dat)])
    acc_auto.observe_can([SimpleNamespace(address=FORD_LKA3_ADDR, src=4, dat=lka3_active)], lat_active=True, t_s=0.05)
    summary_auto = acc_auto.finalize()
    self.assertEqual(summary_auto["canControl"]["steerAddr"], "0x3D6")
    self.assertEqual(summary_auto["canControl"]["epsLimCounts"]["close"], 1)

  def test_constant_turn_without_excitation_omits_fopdt_fit(self):
    acc = PlantSysIdAccumulator()
    acc.start_segment()
    lmc = _pack_lmc(mode=1, c1=0.04, c2=0.0, c3=0.0)
    for i in range(80):
      t = i * 0.05
      acc.observe_car_state(t, v_ego=20.0, yaw_rate=-0.04, steering_angle_deg=-15.0,
                            standstill=False, a_ego=0.0, gas_pressed=False, brake_pressed=False)
      acc.observe_sendcan(t, [SimpleNamespace(address=FORD_LMC_ADDR, src=0, dat=lmc)])
      acc.observe_controls(t, desired_curv=0.002, actual_curv=0.002, v_ego=20.0, clean_settled=True, live_delay_s=0.20)
    summary = acc.finalize()
    self.assertIn("fordPlantLookaheadM", summary)
    self.assertNotIn("fopdtOpenLoop", summary)
    self.assertNotIn("fopdtClosedLoop", summary)

  def test_lane_centering_omits_unavailable_roll_and_lc_channels(self):
    acc = PlantSysIdAccumulator()
    for _ in range(25):
      acc.observe_lane_centering(v_ego=15.0, center_m=0.10, roll_rad=None, lc_curv=float("nan"), clean_both_lines=True)
    for i in range(25):
      valid = i < 10
      acc.observe_lane_centering(
        v_ego=28.0, center_m=-0.05,
        roll_rad=math.radians(2.0) if valid else 1.0,
        lc_curv=0.001 if valid else None,
        clean_both_lines=True,
      )
    summary = acc.finalize()
    sub = summary["laneCenteringProfile"]["suburban"]
    self.assertAlmostEqual(sub["centerMeanCm"], 10.0, places=2)
    self.assertNotIn("rollMeanDeg", sub)
    self.assertNotIn("lcMeanMrad", sub)

    hwy = summary["laneCenteringProfile"]["highway"]
    self.assertAlmostEqual(hwy["centerMeanCm"], -5.0, places=2)
    self.assertAlmostEqual(hwy["rollMeanDeg"], 2.0, places=2)
    self.assertAlmostEqual(hwy["lcMeanMrad"], 1.0, places=4)

  def test_extract_route_plant_sysid_streams_segments_and_car_params_bus(self):
    def _ev(kind: str, t_s: float, payload):
      ns = SimpleNamespace(logMonoTime=int(round(t_s * 1e9)), which=lambda k=kind: k)
      setattr(ns, kind, payload)
      return ns

    lmc2_dat = _pack_lmc2(mode=1, c1=0.04, c2=0.0, c3=0.0)
    lka3_active = bytes([0, 0, 2, 0, 1, 0, 0, 0])
    events = [
      _ev("carParams", 0.0, SimpleNamespace(brand="ford", busLookup={"pt": 4})),
      _ev("carControl", 0.0, SimpleNamespace(latActive=True, longActive=True)),
      _ev("liveParameters", 0.0, SimpleNamespace(roll=math.radians(1.5))),
      _ev("lateralDelay", 0.0, SimpleNamespace(lateralDelay=0.20)),
    ]
    for i in range(45):
      t = i * 0.05
      events.append(_ev("carState", t, SimpleNamespace(
        vEgo=20.0, yawRate=-0.04, steeringAngleDeg=-15.0, standstill=False,
        aEgo=0.0, gasPressed=False, brakePressed=False, steeringPressed=False,
      )))
      events.append(_ev("sendcan", t, [SimpleNamespace(address=FORD_LMC2_ADDR, src=4, dat=lmc2_dat)]))
      events.append(_ev("can", t, [SimpleNamespace(address=FORD_LKA3_ADDR, src=4, dat=lka3_active)]))
      events.append(_ev("controlsState", t, SimpleNamespace(desiredCurvature=0.002, curvature=0.002)))
      events.append(_ev("modelV2", t, SimpleNamespace(
        action=SimpleNamespace(desiredCurvature=0.0015),
        laneLines=[SimpleNamespace(y=[]), SimpleNamespace(y=[-1.7]), SimpleNamespace(y=[1.9])],
        laneLineProbs=[0.0, 0.9, 0.9, 0.0],
      )))

    summary = extract_route_plant_sysid(["seg0.rlog.zst"], events_loader=lambda _p: events)
    self.assertEqual(summary["canControl"]["steerAddr"], "0x3D6")
    self.assertEqual(summary["canControl"]["epsLimCounts"]["close"], 45)
    self.assertIn("fordPlantLookaheadM", summary)
    self.assertAlmostEqual(summary["laneCenteringProfile"]["suburban"]["centerMeanCm"], 10.0, places=2)
    self.assertAlmostEqual(summary["laneCenteringProfile"]["suburban"]["rollMeanDeg"], 1.5, places=2)


if __name__ == "__main__":
  unittest.main()
