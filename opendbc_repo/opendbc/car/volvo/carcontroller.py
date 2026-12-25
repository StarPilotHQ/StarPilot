import json
import math
import os
import time
from collections import deque

import numpy as np

from opendbc.can import CANPacker
from opendbc.car import DT_CTRL, Bus, structs
from opendbc.car.carlog import carlog
from opendbc.car.interfaces import CarControllerBase
from opendbc.car.lateral import apply_std_steer_angle_limits
from opendbc.car.volvo.eucd_params import LongMode
from opendbc.car.volvo.helpers import LcaAuthorityEnvelope
from opendbc.car.volvo.values import CAR, CarControllerParams, VolvoC1PlatformConfig, VolvoSafetyFlags
from opendbc.car.volvo.volvocan import (c1_next_long_mode, create_c1_acc_mode, create_c1_acc_request, create_c1_brake_relay, create_c1_cancel,
                                        create_c1_ecm_acc_off, create_c1_fsm0_hold, create_c1_set,
                                        create_c1_fullstop_request, create_c1_ecm_exit_request, create_c1_fsm3_clean, create_c1_fsm5_active,
                                        create_c1_fsm0_relay, create_c1_pa_spoof, create_c1_pullaway_request,
                                        create_c1_pscm_message, create_c1_resume, create_c1_steering_control)
from opendbc.car.volvo.volvocan import (create_lca_message, create_pscm_message, create_lca_3_message, create_lca_2_message,
                                        create_lca_4_message, create_lca_5_message, create_pscm_related_message)

LongCtrlState = structs.CarControl.Actuators.LongControlState


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.is_c1 = isinstance(CAR(CP.carFingerprint).config, VolvoC1PlatformConfig)
    self.packer = CANPacker(dbc_names[Bus.pt] if self.is_c1 else dbc_names[Bus.party])
    self.apply_angle_last = 0.0
    self.c1_torque_samples = deque(maxlen=CarControllerParams.C1_N_ZERO_TORQUE)
    self.c1_recovery_until = -1
    self.c1_lat_active_last = False  # the last FSM1's direction was 3
    self.c1_blend_frame = None  # the frame OP started steering: the engagement blend runs C1_ENGAGE_BLEND_FRAMES from it
    self.c1_lat_requested_last = False
    self.c1_center_gate = False  # Fix C: lateral dropped with the brake pressed; back only with the wheel near centre
    self.c1_center_gate_frame = None  # Fix C holding lateral back since
    self.c1_gear_exit_last = False
    self.c1_gear_exit_frames = 0
    self.c1_gear_exit_frame = None
    self.lca_5_angle_last = 0.0
    self.lca_auth = LcaAuthorityEnvelope()
    self.angle_error = CarControllerParams.ANGLE_ERROR_OVERRIDE
    self.c1_resume_frames = 0  # V40 Resume burst, frames left
    self.c1_resume_done = False  # this hold already got its burst
    self.c1_resume_last_frame = None  # frame the last burst started
    self.c1_accel = 0.0  # accel OP sent last, or the camera's while it owns the frames
    self.c1_long_mode = LongMode.COAST
    self.c1_cam_accel = 0.0
    self.c1_cam_mode = LongMode.COAST
    self.c1_long_was_active = False
    self.c1_handoff = False  # OP is cancelling stock ACC to hand a stop it can't finish to the driver
    self.c1_handoff_frame = None  # frame the handoff's first cancel went out
    self.c1_handoff_gave_up = False  # ACC stayed on through C1_LONG_HANDOFF_MAX_FRAMES of cancels: none until ACC is off
    self.c1_handoff_wish_frames = 0  # frames in a row the handoff's conditions have held
    self.c1_cam_brake_frame = None  # last frame the camera braked
    # OP's own braking and the brake test: the panda allows them only with the C1_BRAKE_TEST safety flag
    self.c1_bt_capable = any(cfg.safetyParam & VolvoSafetyFlags.C1_BRAKE_TEST for cfg in CP.safetyConfigs)
    self.c1_bt_armed = False  # the flag file is on the device
    self.c1_bt_check_frame = None
    self.c1_bt_lka = None  # LKA switch state last frame; a change is the trigger
    self.c1_bt_active = False
    self.c1_bt_start = 0
    self.c1_bt_v0 = 0.
    self.c1_bt_depth = CarControllerParams.C1_BRAKE_TEST_DEPTHS["1.0"]  # from the flag file: (accel, speed drop, max s)
    self.c1_bt_accel, self.c1_bt_drop, self.c1_bt_max_s = self.c1_bt_depth  # the running test's
    self.c1_bt_relay_until = -1  # last frame to relay 0x1B0 to the camera
    self.c1_bt_release = False  # overshoot: flags dropped until the car is back near the request
    self.c1_bt_flags = False  # OP's hydraulic flags went out this frame
    self.c1_bt_pressure_logged = False
    # step 2b: OP's planner braking (C1_OP_BRAKE_FLAG), same panda permission as the brake test
    self.c1_ob_armed = False  # the flag file is on the device
    self.c1_osb_armed = False  # step 5 phase B: OP Braking for stops (its own flag file)
    self.c1_deepen_armed = False  # stage B: OP deepens the camera's braking (its own flag file)
    self.c1_deepen_req = None  # OP's deeper request while the camera brakes, None while it doesn't deepen
    self.c1_fs_armed = False  # Phase C: full stop (its own flag file)
    self.c1_fs_stage = 0  # 0 off, 1 approach, 2 stopping, 3 standstill, 4 holding, 5 fallback (C1_OP_FULLSTOP_FLAG)
    self.c1_fs_frame = 0  # the frame the current stage began
    self.c1_c2 = False  # Phase C2: the camera is in standby and OP holds (C1_FULLSTOP_HOLD, or C3)
    self.c1_c3_armed = False  # C3: the camera shown the ECM's ACC state off (C1_OP_C3_FLAG)
    self.c1_tko_armed = False  # takeover armed (C1_OP_TAKEOVER_FLAG)
    self.c1_fs_lead_seen = False  # a lead appeared during this stop (logged once; it doesn't end the stop)
    self.c1_fs_hold_armed = False  # AEB-on hold armed (C1_OP_FULLSTOP_HOLD_FLAG): standstill hold, camera stays active on the approach
    self.c1_tko_scoped = False  # eucd_p3: the camera in standby only for the low-speed stop (AEB on above C1_SCOPED_ENTER_SPEED)
    self.c1_lead_frame: int | None = None  # the last frame with hudControl.leadVisible (C1_SOLO_NO_LEAD_FRAMES)
    self.c1_tko_gate_logged = False  # the takeover's entry waited for a lead / the camera's target this stop (logged once)
    self.c1_launch_mark = False  # C1_LAUNCH_FILE is on: OP's takeover launch, until the stop it left is behind
    self.c1_launch_left_frames = 0  # frames in a row out of the stop the launch left (C1_LAUNCH_MARK_LEFT_FRAMES)
    self.c1_lt_max_bstat = 0  # v40aeb0 latch test: max 0x1B0 BrakeStatus seen during a full-stop/takeover hold attempt
    self.c1_lt_latched = False  # v40aeb0 latch test: did BrakeHold latch during this attempt
    self.c1_tpl_160 = None  # the camera's last clean ACTIVE 0x160/0x280 (replayed in the standby hold so the brake module
    self.c1_tpl_280 = None  # latches, as it does for a real active stop; built from the standby frame it would not)
    self.c1_tpl_fsm0 = None  # the camera's last clean ACTIVE 0x30 (route 57: the hold frame synthesized from the live frame
    #                          carried byte4=0x5c (standby) when the camera dropped out -> the BCM let go; replay the active one
    self.c1_tpl_fsm0s_frame = {}  # the frame each c1_tpl_fsm0s variant was last captured (C1_TPL_MAX_FRAMES)
    self.c1_tpl_fsm0s = {}  # one per byte 4 variant (it toggles 0x00/0x5c while active), replayed in the live frame's variant
    # (_c1_fsm0_hold_src); volvo_c1.h keeps one of each (route 5d: OP's one frame wasn't the panda's -> refused)
    self.c1_resync_frame = None  # eucd_p3: the frame a scoped stop drove off, within which OP re-engages the camera
    self.c1_resync_set = 0  # the Set burst to the camera, frames left
    # c1v40noaeb takeover (C1_OP_TAKEOVER_FLAG, param 114): the panda allows it only with the C1_TAKEOVER flag
    self.c1_tko_capable = any(cfg.safetyParam & VolvoSafetyFlags.C1_TAKEOVER for cfg in CP.safetyConfigs)
    self.c1_tpl_160s = {}  # the takeover's 0x160 templates by type (byte 0 bit 7: the frame, or its masked copy)
    self.c1_tpl_frame = None  # the frame a template was last captured (C1_TKO_TPL_MAX_FRAMES)
    self.c1_tko_cam_clean = False  # the camera's last 0x30: active, no cancel reason, no warning
    self.c1_tko_standby = False  # this takeover's camera went to standby: it ends with the resync or the hand-back
    self.c1_tko_go_frame = None  # OP's Resume went out in the takeover's hold (the launch follows the ECM's release)
    self.c1_tko_launch_frame = None  # the launch ramp after the release, None while it doesn't run
    self.c1_tko_launch_req = 0  # its request in counts of 0.08 m/s^2
    self.c1_tko_launch_inc = 0
    self.c1_tko_light_frame = None  # the last 0x0F5 with the brake light on (or implausible)
    self.c1_ecm_hold = False  # the ECM's standstill hold, 0x145 byte 0 bit 4 (b9)
    self.c1_ecm_hold_frame = None  # the frame the ECM entered its hold (b9), None outside it (C1_TKO_ECM_HOLD_MIN_FRAMES)
    self.c1_ecm_exit_fast = False  # the ECM-led exit is the takeover's (moving, up to C1_TKO_EXIT_MAX_SPEED)
    self.c1_resync_tries = 0
    self.c1_resync_last = None  # the frame the last Set burst began
    self.c1_tko_cancel_first = None  # the takeover's first camera-only Cancel press (C1_TKO_C3_DELAY_FRAMES)
    self.c1_tko_cancel_frame = None  # the current press (C1_TKO_CANCEL_FRAMES, C1_TKO_CANCEL_RETRY_FRAMES)
    self.c1_tko_c3 = False  # the camera shown the ECM's standby before its drop (handoff 0.34)
    self.c1_tko_stop_guard = False  # the takeover's stop carried on by _c1_op_brake_allowed's no-coast rule (logged once)
    self.c1_tko_go_driver = False  # c1_tko_go_frame came from the driver's own Resume press (handoff 0.38)
    self.c1_tko_press_frame = None  # the Resume that set c1_tko_go_frame (the launch's marker window, handoff 0.39)
    self.c1_tko_marker = False  # this launch sends the Resume marker (C1_TKO_MARKER_FRAMES)
    self.c1_tko_launch_free = False  # the BCM let go during this launch (its hold back = the re-hold, _c1_tko_launch)
    self.c1_tko_rehold_cue = False  # a failed launch's "press gas" cue, raised once the BCM holds again (_c1_press_gas)
    self.c1_hd_light = False  # hold diagnostics (_c1_hold_diag): the brake light's last state in the hold
    self.c1_hd_base = None  # the hold's settled 0x1B0 pressure (BrakePress0), None outside a hold
    self.c1_hd_rise = False  # a pressure rise already logged in this hold
    self.c1_hd_frame = None  # the hold's start
    self.c1_c2_end = None  # the frame the reported hold ends after the stage machine let go
    self.c1_c2_failed = False  # stage 5 came after the camera's standby: nothing more to send
    self.c1_c3_frame = None  # the last frame OP sent the camera C3's masked ECM frames in a stop (starts the C3 tail)
    self.c1_ecm_engaged = False  # the ECM's own ACC state, 0x145 byte 7 bits 1-0 = 0b11 (C1_ECM_EXIT_FRAMES)
    self.c1_ecm3_frame = None  # the frame its last 0x145 came in
    self.c1_ecm_exit_frame = None  # the ECM-led exit after the standby hold, the frame it began
    self.c1_tpl_fsm5_b0 = None  # the camera's last ACTIVE 0x355 byte 0 (0xCB), for the FSM5 active replay
    self.c1_fsm5_parity = None  # byte 5 of OP's last 0x355 (0x55/0xAA)
    self.c1_fsm5_frame = None  # the frame OP last sent one
    self.c1_ob_stop = False  # this frame OP may brake for a stop
    self.c1_ob_check_frame = None
    self.c1_ra_cam_lock: bool | None = None  # E4: the camera locked on a target all this hold (None: not in a hold)
    self.c1_ra_270_lead = False  # the camera's last 0x270 has a lead (not ffff)
    self.c1_ra_cam_logged = False
    self.c1_resume_ra = False  # the running Resume burst is Resume Assist's (not the green light's)
    self.c1_lag_frame = None  # OP's hydraulic flag rose this frame, BrakePress0 not seen yet (_c1_flag_lag)
    self.c1_lag_v = 0.
    self.c1_lag_flags = False  # OP's hydraulic flags last frame
    self.c1_ob_active = False  # OP's planner brakes, or ramps back out of it
    self.c1_ob_release = False  # overshoot: flags dropped until the car is back near the target
    self.c1_ob_pressure = False  # this OP braking has built brake pressure (0x1B0)
    self.c1_ob_deep = False  # this OP braking may go to C1_OP_BRAKE_DEEP_MIN
    self.c1_ob_onset_wait = False  # a stop on its own waits for C1_OP_STOP_ONSET_DECEL (logged once)
    self.c1_ob_latch_frame = None  # a stop on its own kept on through a dropout of its signal (C1_OP_STOP_LATCH_SPEED)
    self.c1_cam_alert_frame = None  # the camera's last collision warning (City Safety)
    self.c1_ease_in = False  # engine braking ahead of OP's braking behind a lead (C1_EASE_IN_FROM)
    self.c1_ease_in_frame = 0
    self.c1_lead_ease = False  # the lead ease-in's own state (c1_ease_in is it or the traffic light one)
    self.c1_signal_ease = False  # engine braking ahead of a mapped traffic light (C1_SIGNAL_EASE_M)
    self.c1_signal_ease_frame = 0
    self.c1_ease_in_clear = 0
    self.c1_want = 0.  # what OP's braking follows: the controller's accel, wind-up limited (C1_PLAN_WINDUP_MARGIN)
    self.c1_ob_lead_frame = None  # the last frame OP's lead braking had its lead (C1_OP_LEAD_HOLD_FRAMES)
    self.c1_cam_hydraulic_frame = None  # the camera's last hydraulic braking frame (C1_CAM_RELEASE_GUARD_FRAMES)
    self.c1_cmd_stop = False  # LKA double-tap commanded brake-to-stop + hold test (C1_OP_CMD_STOP_FLAG)
    self.c1_cmd_stop_enabled = False
    self.c1_no_clamp = False  # A/B: disable only the creep clamp (C1_OP_NO_CLAMP_FLAG)
    self.c1_early_cancel_armed = False  # early ECM hand-back after the latch (C1_OP_EARLY_CANCEL_FLAG)
    self.c1_ec_latch_frame = None  # the frame this stop's BrakeHold latched
    self.c1_ec_frame = None  # the frame OP's early Cancel began, None while it doesn't press
    self.c1_ec_done = False  # once per stop: pressed, skipped or timed out
    self.c1_ec_brake_pedal = False  # the driver's pedal (brakePressed) in this stop's standstill
    self.c1_fs_lead_stop = False  # OP's lead (not the camera's target) was there as this stop reached the standstill
    self.c1_tb_frame = None  # the "tap the brake" alert's start, None while it is off (C1_TAP_BRAKE_ALERT_FILE)
    self._c1_tap_brake_file(False)  # a stale file from a crashed card must not show the alert
    self.c1_op_stop_on = False  # C1_OP_STOP_FILE is up (OP's own stop, _c1_fullstop stage 1 on)
    self._c1_alert_file(CarControllerParams.C1_OP_STOP_FILE, False)
    self.c1_pg_resume_frame = None  # a Resume outside a window, still held: "press gas" once it lasts C1_PRESS_GAS_DELAY_FRAMES
    self.c1_pg_frame = None  # the "press gas to move" cue's start, None while it is off (C1_PRESS_GAS_ALERT_FILE)
    self._c1_alert_file(CarControllerParams.C1_PRESS_GAS_ALERT_FILE, False)
    self.c1_cam_active_prev = False  # the camera's ACCStatusActive on its last 0x30 (_c1_cam_cancel)
    self.c1_cc_frame = None  # the camera-cancel alert's start, None while it is off (C1_CAM_CANCEL_ALERT_FILE)
    self._c1_alert_file(CarControllerParams.C1_CAM_CANCEL_ALERT_FILE, False)
    self.c1_lka_prev = False  # previous dash LKA switch state, for the double-tap edge detector
    self.c1_lka_edge_frame = None
    # Pull-away from a camera-led no-lead hold (C1_OP_PULLAWAY_FLAG): the panda allows it only with the C1_PULLAWAY flag
    self.c1_pa_capable = any(cfg.safetyParam & VolvoSafetyFlags.C1_PULLAWAY for cfg in CP.safetyConfigs)
    self.c1_pa_armed = False  # the flag file is on the device
    self.c1_pa_stage = 0  # the stage file's speed cap (C1_PA_STAGES), latched into c1_pa_cap when a window opens
    self.c1_pa_check_frame = None
    self.c1_pa_state = "idle"  # idle, prep, release, drive, done (one window per stop)
    self.c1_pa_frame = 0  # the frame the current phase began
    self.c1_pa_cap = 0
    self.c1_pa_req = 0  # OP's request in counts of 0.08 m/s^2
    self.c1_pa_sent_req = 0  # the request of OP's last 0x160 (the panda bounds the traction by it)
    self.c1_pa_inc_frame = 0  # the frame of the last request increase (P2-P4: the first 0x160 that carried it)
    self.c1_pa_quiet_until = -1  # no 0x160/0x280 from OP until then, so the panda's window closes (C1_PA_QUIET_FRAMES)
    self.c1_pa_hold_frame = None  # the stock hold's rising edge
    self.c1_pa_light_frame = None  # the last 0x0F5 with the brake light on (or implausible)
    self.c1_pa_light_rx = None  # the last 0x0F5
    self.c1_pa_fsm0_rx = None  # the last 0x30
    self.c1_pa_cam_clean = False  # the camera's last 0x30: ACC active, byte 3 zero
    self.c1_pa_req_rx = None  # the last camera 0x160
    self.c1_pa_cam_bad_frame = None  # the last camera 0x160 with a hydraulic flag or standby marker, or 0x270 with its cancel
    self.c1_pa_ecm_rx = None  # the last 0x145
    self.c1_pa_ecm_hold = False  # its standstill-hold flag (byte 0 bit 4: b9 holding, a1 released)
    self.c1_pa_resume_frame = None  # the driver's last Resume press (logged against the release)
    self.c1_pa_v_max = 0.
    self.c1_pa_req_peak = 0
    self.c1_pa_stopbit_frame = None  # the last frame OP sent a 0x160 with the stopping bit (volvo_c1.h: OP's own stop)
    self.c1_ss2s_on = False  # C1_SS2S_FLAG: write C1_PA_STATUS_FILE for the stop-sign 2 s shadow
    self.c1_pas_last = None  # the status last written (without its time)
    self.c1_pas_frame = None  # the frame it was written
    self.c1_pas_prep_t = None  # CLOCK_MONOTONIC when the current window's PREP began
    self.c1_pas_stopbit = None  # the camera's own 0x160: stopping bit / flag B, last seen
    self.c1_pas_flag_b = None
    self._c1_alert_file(CarControllerParams.C1_PA_STATUS_FILE, False)
    self.c1_pa_spoof_sel = "28c"  # the override spoof's signal from C1_OP_PULLAWAY_SPOOF_FLAG, read with the flags ...
    self.c1_pa_spoof = "off"  # ... and latched when a window opens
    self.c1_pa_spoof_on = False  # sending the spoof now (from the release until a bound fails, once per window)
    self.c1_pa_spoof_wait = False  # released, but the camera still has a target: the spoof waits for it to clear
    self.c1_pa_release_frame = 0
    self.c1_pa_rolled = 0.  # m rolled since the release (vEgo integrated), for C1_PA_SPOOF_TARGET_MAX_M
    self.c1_pa_rolled_frame = 0
    self.c1_pa_prep_tx_frame = None  # OP's first PREP 0x160 of the window (volvo_c1.h's PREP clock starts on it)
    self.c1_green_armed = False  # C1_GREEN_RESUME_FLAG, read with the pull-away's flags
    # Auto Brake Hold (C1_AUTO_HOLD_FLAG): one Set per stop with the foot on the brake, re-armed above C1_AUTO_HOLD_REARM_SPEED
    self.c1_ah_on = False
    self.c1_ah_check_frame = None
    self.c1_ah_armed = False  # a car started at a standstill isn't a stop: armed once it has moved (as volvo_c1.h)
    self.c1_ah_still_frame = None  # the frame the car stood still with the brake light on, in D, the ECM in standby
    self.c1_ah_frames = 0  # Set frames left in the press
    self.c1_ah_set_frame = None  # the press's first frame, until the ECM engages or C1_AUTO_HOLD_CONFIRM_FRAMES
    self.c1_ah_ecm_standby = False  # 0x145 byte 7 bits 1-0 = 0b10 (fe/fa): main on, not engaged
    # its gas exit (handoff 0.49 I): the hold this Set latched, until the gas/Resume/ACC off ends it; then the Cancel press
    self.c1_ah_owned = False
    self.c1_ah_gas = False  # last frame's gasPressed (the rising edge)
    self.c1_ah_cancel_frames = 0
    self.c1_ah_cancel_frame = None

  def update(self, CC, CS, now_nanos):
    if self.is_c1:
      return self._update_c1(CC, CS)
    return self._update_spa(CC, CS)

  def _finish_update(self, actuators, can_sends):
    new_actuators = actuators.as_builder()
    new_actuators.steeringAngleDeg = self.apply_angle_last
    self.frame += 1
    return new_actuators, can_sends

  def _update_spa(self, CC, CS):
    actuators = CC.actuators
    CS.lat_commanding = bool(CC.latActive)  # rack acceptance check on the next CarState update

    if not CC.latActive:
      self.apply_angle_last = apply_std_steer_angle_limits(
        actuators.steeringAngleDeg, self.apply_angle_last, CS.out.vEgoRaw, CS.out.steeringAngleDeg,
        False, CarControllerParams.ANGLE_LIMITS,
      )
      self.lca_5_angle_last = CS.out.steeringAngleDeg
      self.lca_auth.reset()
      self.angle_error = CarControllerParams.ANGLE_ERROR_OVERRIDE
      return self._finish_update(actuators, [])

    # Torque-authority envelope for driver override
    authority_pos, authority_neg = self.lca_auth.update(CS.out.steeringTorque)

    # Clamp commanded angle near the wheel
    self.angle_error = self._update_angle_error(CS.out.vEgoRaw)
    apply_angle = float(np.clip(
      actuators.steeringAngleDeg,
      CS.out.steeringAngleDeg - self.angle_error,
      CS.out.steeringAngleDeg + self.angle_error,
    ))

    # Rate limit
    apply_angle = apply_std_steer_angle_limits(
      apply_angle, self.apply_angle_last,
      CS.out.vEgoRaw,
      CS.out.steeringAngleDeg,
      True,
      CarControllerParams.ANGLE_LIMITS,
    )
    self.apply_angle_last = apply_angle

    frames = CS.stock_frames
    can_sends = []
    # LCA (0x58, 100 Hz), PSCM (0x16) and PSCM_RELATED (0x17) relayed party -> main (100 Hz)
    can_sends += [create_lca_message(self.packer, msg, authority_pos, authority_neg) for msg in frames['LCA']]
    can_sends += [create_pscm_message(self.packer, msg) for msg in frames['PSCM']]
    can_sends += [create_pscm_related_message(self.packer, msg, CS.pilot_assist_engaged) for msg in frames['PSCM_RELATED']]
    # LCA_3 (0x57, ~67 Hz), LCA_2 (0x69, 50 Hz), LCA_4 (0x90, ~29 Hz)
    can_sends += [create_lca_3_message(self.packer, msg) for msg in frames['LCA_3']]
    can_sends += [create_lca_2_message(self.packer, msg) for msg in frames['LCA_2']]
    can_sends += [create_lca_4_message(self.packer, msg) for msg in frames['LCA_4']]
    # LCA_5 (0x67, 50 Hz) carries the angle command; limited per send against the last one
    for msg in frames['LCA_5']:
      self.lca_5_angle_last = apply_std_steer_angle_limits(
        apply_angle, self.lca_5_angle_last, CS.out.vEgoRaw, CS.out.steeringAngleDeg,
        True, CarControllerParams.LCA_5_ANGLE_LIMITS,
      )
      can_sends.append(create_lca_5_message(self.packer, self.lca_5_angle_last, msg))

    return self._finish_update(actuators, can_sends)

  def _update_angle_error(self, v_ego):
    """Max commanded-vs-actual angle error"""
    P = CarControllerParams
    if self.lca_auth.overriding:
      return P.ANGLE_ERROR_OVERRIDE
    limit = float(np.interp(v_ego, P.ANGLE_ERROR_BP, P.ANGLE_ERROR_V))
    return min(limit, self.angle_error + P.ANGLE_ERROR_RAMP * DT_CTRL)

  @staticmethod
  def _c1_angle_counts(angle: float) -> int:
    """An angle as FSM1/PSCM1 counts, rounded as the packer rounds it (floor(x + 0.5) on the offset raw value)."""
    scale = CarControllerParams.C1_ANGLE_CAN_SCALE
    return int(math.floor((angle + 8192 * scale) / scale + 0.5)) - 8192

  @staticmethod
  def _c1_converge(apply_angle: float, angle_last: float, v_ego: float, steering_angle: float) -> float:
    """Keep FSM1 legal for volvo_c1.h volvo_c1_angle_cmd_checks when the wheel has run away from OP's command (the driver
    steering faster than OP's rate). Within C1_ANGLE_ERROR_COUNTS of the measured angle the command is unchanged. Outside
    it the panda wants a step back toward the wheel between its relaxed and its normal rate, both from its own table and
    the speed +-1 m/s, so OP steps by the middle of that band (at least a count inside each edge), in counts from the
    last command it sent. The panda's window spans the min/max of 6 measured samples, OP's one sample is among them, so
    inside for OP is inside for the panda too."""
    P = CarControllerParams
    last = CarController._c1_angle_counts(angle_last)
    meas = int(round(steering_angle / P.C1_ANGLE_CAN_SCALE))
    if abs(last - meas) <= P.C1_ANGLE_ERROR_COUNTS:
      return apply_angle
    up = int(float(np.interp(v_ego - 1., P.C1_PANDA_ANGLE_RATE_BP, P.C1_PANDA_ANGLE_RATE_V)) / P.C1_ANGLE_CAN_SCALE + 1.)
    relaxed = int(float(np.interp(v_ego + 1., P.C1_PANDA_ANGLE_RATE_BP, P.C1_PANDA_ANGLE_RATE_V)) / P.C1_ANGLE_CAN_SCALE - 1.)
    step = (up + relaxed) // 2
    return (last - step if last > meas else last + step) * P.C1_ANGLE_CAN_SCALE

  def _update_c1(self, CC, CS):
    can_sends = []
    actuators = CC.actuators

    if self.frame % 2 == 0:  # stock FSM1 and PSCM1 messages are 50 Hz
      requested_active = CC.latActive and CS.out.vEgo > self.CP.minSteerSpeed
      requested_active = self._c1_center_gate(CS, requested_active)
      recovering = requested_active and self.frame < self.c1_recovery_until

      if not requested_active:
        self.c1_torque_samples.clear()
        self.c1_recovery_until = -1
      elif recovering:
        self.c1_torque_samples.clear()
      else:
        if self.c1_recovery_until >= 0:
          self.c1_recovery_until = -1
          self.c1_torque_samples.clear()
        self.c1_torque_samples.append(CS.c1_lka_torque)
        if (len(self.c1_torque_samples) == CarControllerParams.C1_N_ZERO_TORQUE and
            all(torque == 0 for torque in self.c1_torque_samples)):
          self.c1_recovery_until = self.frame + 100
          self.c1_torque_samples.clear()
          recovering = True

      lat_active = requested_active and not recovering
      desired_angle = float(np.clip(
        actuators.steeringAngleDeg,
        CS.out.steeringAngleDeg - CarControllerParams.C1_ANGLE_ERROR,
        CS.out.steeringAngleDeg + CarControllerParams.C1_ANGLE_ERROR,
      ))
      if lat_active and not self.c1_lat_active_last:
        self.c1_blend_frame = self.frame
      self.c1_lat_active_last = lat_active
      desired_angle = self._c1_engage_blend(desired_angle, CS.out.steeringAngleDeg, lat_active)
      apply_angle = apply_std_steer_angle_limits(desired_angle, self.apply_angle_last, CS.out.vEgoRaw, CS.out.steeringAngleDeg,
                                                 lat_active, CarControllerParams.C1_ANGLE_LIMITS)
      if lat_active:
        apply_angle = self._c1_converge(apply_angle, self.apply_angle_last, CS.out.vEgoRaw, CS.out.steeringAngleDeg)
      # CarState's rack-refusal check (C1RackMonitor) on its next update
      CS.c1_lat_requested, CS.c1_lat_steering = bool(requested_active), bool(lat_active)

      can_sends.append(create_c1_pscm_message(self.packer, CS.c1_msg_pscm))
      can_sends.append(create_c1_steering_control(self.packer, apply_angle, lat_active))
      self.apply_angle_last = apply_angle

    if CC.cruiseControl.cancel and self.frame % 10 == 0:
      self._c1_cancel(CS, can_sends)
    self._c1_gear_exit(CS, can_sends)

    self._c1_resume_buttons(CC, CS, can_sends)
    if self.CP.openpilotLongitudinalControl:
      can_sends.extend(self._c1_longitudinal(CC, CS))
      self._c1_tpl_hygiene(CS)  # after the stage machine: the camera's standby at stage 2 sets c1_c2 in that same frame
      self._c1_c3_tail(CS, can_sends)  # keep the camera's view masked a few seconds after the hold ends (routes 5e/5f)
      self._c1_resync(CC, CS, can_sends)  # re-engage the camera above 33 km/h after a scoped stop (eucd_p3)

    if self.CP.openpilotLongitudinalControl:
      self._c1_auto_hold(CC, CS, can_sends)  # after the stage machine and the pull-away: their state is this frame's

    if any(addr == 0x160 and bus == 0 and dat[0] & 0x08 for addr, dat, bus in can_sends):
      self.c1_pa_stopbit_frame = self.frame

    new_actuators = actuators.as_builder()
    new_actuators.steeringAngleDeg = self.apply_angle_last
    if CC.longActive:
      new_actuators.accel = self.c1_accel
    self.frame += 1
    return new_actuators, can_sends

  def _c1_engage_blend(self, desired_angle: float, steering_angle: float, lat_active: bool) -> float:
    """The engagement blend (handoff 0.70 L1): for C1_ENGAGE_BLEND_FRAMES after OP starts steering, the command goes from the
    measured angle to the controller's in a straight line, measured afresh each frame (the driver may still be moving the
    wheel). Route a4 at 1016.0 s: the model's whole 4 deg step went out in ~0.2 s, the PSCM's own torque ramp moved the wheel
    0.28 s later and the car swung 0.25 m past the lane centre. The rate limit and the panda convergence still apply after
    it, and it only moves the command toward the measured angle, so nothing the panda allowed before is refused."""
    if not lat_active or self.c1_blend_frame is None:
      return desired_angle
    done = (self.frame - self.c1_blend_frame + 2) / CarControllerParams.C1_ENGAGE_BLEND_FRAMES  # the first FSM1 is 1 step in
    if done >= 1.:
      self.c1_blend_frame = None
      return desired_angle
    return steering_angle + done * (desired_angle - steering_angle)

  def _c1_center_gate(self, CS, requested_active: bool) -> bool:
    """Fix C (handoff 0.64/0.70 L2): once lateral drops with the brake pressed (AOL's brake pause below its speed, OP's brake
    disengage), it comes back only with the wheel within C1_CENTER_GATE_DEG of centre. Route a4 at 101.6, 603.6 and 1033.9 s
    lateral paused with the wheel near straight (-26, 13, -1 deg), the driver turned during the pause, and AOL re-engaged at
    the brake's release at -134, -190 and -308 deg, mid-turn: the model wanted the wheel unwound while the driver still turned,
    the PSCM at its torque cap against the driver's hands. So the angle counts when lateral comes back, not when it paused.
    Until then OP sends no steering (direction 0, which the rack-refusal check doesn't count), and the engagement blend
    starts from wherever the driver lets go."""
    if self.c1_lat_requested_last and not requested_active and CS.out.brakePressed:
      self.c1_center_gate = True
    gated = False
    if requested_active and self.c1_center_gate:
      if abs(CS.out.steeringAngleDeg) <= CarControllerParams.C1_CENTER_GATE_DEG:
        self.c1_center_gate = False
        if self.c1_center_gate_frame is not None:
          carlog.warning(f"volvo_c1_center_gate released at {CS.out.steeringAngleDeg:.0f} deg, {CS.out.vEgo * 3.6:.1f} km/h, " +
                         f"after {(self.frame - self.c1_center_gate_frame) * DT_CTRL:.2f} s")
        self.c1_center_gate_frame = None
      else:
        gated = True
        if self.c1_center_gate_frame is None:
          self.c1_center_gate_frame = self.frame
          carlog.warning(f"volvo_c1_center_gate holding: lateral back after a brake pause at {CS.out.steeringAngleDeg:.0f} deg, " +
                         f"{CS.out.vEgo * 3.6:.1f} km/h")
    self.c1_lat_requested_last = requested_active and not gated
    return requested_active and not gated

  def _c1_gear_exit(self, CS, can_sends):
    """Out of D with the stock standstill hold latched (handoff 0.70 G2): CarState already reads ACC off from the first non-D
    frame (G1, c1_gear_exit_hold). OP presses a stock Cancel (volvo_c1.h stock_cancel, always allowed) at most
    C1_GEAR_EXIT_CANCEL_FRAMES, until the camera drops ACC, so the ECM and the brake module let go now rather than
    0.08-0.48 s later on their own (route a4). The car's own drop needs nobody: this only shortens it."""
    CCP = CarControllerParams
    gear_exit = bool(getattr(CS, "c1_gear_exit_hold", False))
    if gear_exit and not self.c1_gear_exit_last:
      self.c1_gear_exit_frames = CCP.C1_GEAR_EXIT_CANCEL_FRAMES
      self.c1_gear_exit_frame = self.frame
      carlog.warning(f"volvo_c1_gear_exit cancel: {CS.out.gearShifter} with the stock hold latched, ACC reads off")
    self.c1_gear_exit_last = gear_exit
    if self.c1_gear_exit_frames <= 0:
      return
    since = (self.frame - self.c1_gear_exit_frame) * DT_CTRL
    if not getattr(CS, "c1_cam_acc_active", False):
      carlog.warning(f"volvo_c1_gear_exit cancel end (the camera dropped ACC) after {since:.2f} s")
      self.c1_gear_exit_frames = 0
      return
    if self.c1_ah_cancel_frames == 0:  # Auto Hold's gas-exit Cancel already presses it this frame
      self._c1_cancel(CS, can_sends)
    self.c1_gear_exit_frames -= 1
    if self.c1_gear_exit_frames == 0:
      carlog.warning(f"volvo_c1_gear_exit cancel end (timeout: the camera kept ACC) after {since + DT_CTRL:.2f} s")

  def _c1_cancel(self, CS, can_sends):
    """Cancel like a real press: the stock frame's bytes on the car side, and the car's frames relayed pressed to the
    camera (volvo_c1.h holds back their forwarding meanwhile), as for Resume."""
    stock = getattr(CS, "c1_buttons_stock", None)
    # an all-zero stock frame means the car's CCButtons haven't been seen yet: the plain Cancel only
    stock = stock if stock is not None and any(v for k, v in stock.items() if k.startswith("byte")) else None
    can_sends.append(create_c1_cancel(self.packer, stock))
    if stock is not None:
      for frame in getattr(CS, "c1_button_frames", []):
        can_sends.append(create_c1_cancel(self.packer, frame, bus=2))

  def _c1_resume_buttons(self, CC, CS, can_sends):
    """Stop and go: one Resume burst per hold when controlsd asks for it (flag on, lead gone, stock ACC still holding).

    volvo_c1.h lets Resume through only at a held standstill with ACC active and caps the frames per hold."""
    at_hold = (CS.out.cruiseState.enabled and CS.out.standstill and CS.c1_brake_hold and
               not CS.out.gasPressed and not CS.out.brakePressed)
    cam_locked = self._c1_ra_camera_ok(CS)
    # the green light's request alone (C1_GREEN_RESUME_FILE fresh) goes out only in PREP; Resume Assist's only outside the window
    green = bool(CC.cruiseControl.resume) and self._c1_green_request()
    request = CC.cruiseControl.resume and not green
    if request and not cam_locked:
      # E4 (handoff 0.62): Resume Assist only with the camera locked on its target for the whole hold (9b/9d: 8e at the press)
      if not self.c1_ra_cam_logged:
        self.c1_ra_cam_logged = True
        carlog.warning("volvo_c1_resume_assist blocked: the camera lost its target in this hold (0x30 tracking " +
                       f"{int(bool(getattr(CS, 'c1_cam_target', False)))}, 0x270 lead {int(self.c1_ra_270_lead)})")
      request = False
    if self.c1_pa_state in ("prep", "release", "drive"):
      # in the pull-away the driver presses Resume (v40_pullaway_spec.md §3: OP's own burst only after P4), except the
      # green-light Resume (C1_GREEN_RESUME_FLAG) in PREP
      at_hold = at_hold and green and self._c1_green_prep_ok(CC, CS)
      request = green
    elif self.c1_tko_scoped and self.c1_tko_standby:
      # the takeover's own hold: Resume Assist's (the lead moved) or the green light's request, once the hold is settled
      if at_hold and self._c1_resume_pressed(CS) and self._c1_tko_resume_ready(CC, CS, driver=True):
        # the driver's own Resume (handoff 0.38, route 92: it only showed "Press Gas"): the press already reaches the ECM on
        # the car side, so no burst; the launch follows the ECM's release (b9 -> a1, routes 92: +71-73 ms) as for OP's
        self.c1_tko_go_frame, self.c1_tko_go_driver = self.frame, True
        self.c1_tko_press_frame = self.frame
        ecm_s = self._c1_ecm_hold_s()
        early = "" if self._c1_ecm_hold_settled() else f", early: the ECM in b9 only {ecm_s or 0.:.2f} s (route 99 L2)"
        carlog.warning(f"volvo_c1_tko resume driver after {(self.frame - self.c1_fs_frame) * DT_CTRL:.2f} s held{early}")
      # a burst already going keeps going while the ECM still holds (volvo_c1_tko_resume_ok): its first frame sets
      # c1_tko_go_frame, which _c1_tko_resume_ready refuses, and route 9c at 487.717 sent 1 frame per bus, ignored (0.51 D1)
      # (this frame's 0x145: the stored state updates later in the frame, and the panda refuses a press once the ECM let go)
      ecm3 = getattr(CS, "c1_ecm3_frames", [])
      engaged, held = (((int(ecm3[-1]["Byte_7"]) & 0x3) == 0x3, bool(int(ecm3[-1]["Byte_0"]) & 0x10)) if ecm3 else
                       (self.c1_ecm_engaged, self.c1_ecm_hold))
      burst = self.c1_resume_frames > 0 and engaged and held
      at_hold = at_hold and (burst or self._c1_tko_resume_ready(CC, CS))
      request = green or request  # Resume Assist's only with the camera lock (E4), which the takeover's standby camera never has
    if not at_hold:
      # A burst in progress stops when the hold ends. The next burst is allowed only once the rearm time has passed,
      # so a brief hold flicker right after a burst cannot start a second one.
      self.c1_resume_frames = 0
      if (self.c1_resume_last_frame is None or
          self.frame - self.c1_resume_last_frame >= CarControllerParams.C1_RESUME_REARM_FRAMES):
        self.c1_resume_done = False
      return

    if request and not self.c1_resume_done:
      self.c1_resume_frames = CarControllerParams.C1_RESUME_HOLD_FRAMES
      self.c1_resume_done = True
      self.c1_resume_last_frame = self.frame
      self.c1_resume_ra = not green  # Resume Assist's burst (E4): it stops the moment the camera's lock goes
      if self.c1_pa_state == "prep":
        carlog.warning(f"volvo_c1_green_resume burst in prep after {(self.frame - self.c1_pa_frame) * DT_CTRL:.2f} s")
      if self.c1_tko_scoped and self.c1_tko_standby:
        self.c1_tko_go_frame = self.c1_tko_press_frame = self.frame
        carlog.warning(f"volvo_c1_tko resume {'green' if green else 'resume assist'} after " +
                       f"{(self.frame - self.c1_fs_frame) * DT_CTRL:.2f} s held")

    if self.c1_resume_frames > 0 and self.c1_resume_ra and not cam_locked:
      carlog.warning("volvo_c1_resume_assist burst stopped after " +
                     f"{CarControllerParams.C1_RESUME_HOLD_FRAMES - self.c1_resume_frames} frames: the camera lost its target")
      self.c1_resume_frames = 0
    if self.c1_resume_frames > 0 and CS.c1_buttons_stock is not None:
      # The stock-shaped frame only: the plain one (bytes 0-6 zero) did nothing on routes 00000022/24. The car side
      # gets it first, then every car frame since the last update goes to the camera with the Resume bit set, so the
      # camera sees the press too (route 00000024: it saw only the car's unpressed frames and dropped ACC).
      can_sends.append(create_c1_resume(self.packer, CS.c1_buttons_stock))
      for frame in CS.c1_button_frames:
        can_sends.append(create_c1_resume(self.packer, frame, bus=2))
      self.c1_resume_frames -= 1

  def _c1_auto_hold(self, CC, CS, can_sends):
    """Auto Brake Hold (C1_AUTO_HOLD_FLAG): stopped in D, ACC on in standby, the foot on the brake for C1_AUTO_HOLD_STILL_FRAMES,
    OP presses Set (the stock frame's bytes on the car side, the car's frames relayed pressed to the camera, as for Resume), so
    the stock hold latches as for the driver's own Set. Leaving the hold is the car's own: the gas or a brake tap. One press per
    stop, spent when the ECM engages or holds at the stop (also the driver's own Set), re-armed above C1_AUTO_HOLD_REARM_SPEED.
    Never with OP's own stop, hold, takeover or pull-away window. volvo_c1.h volvo_c1_auto_set_allowed holds the same gate."""
    CCP = CarControllerParams
    if self.c1_ah_check_frame is None or self.frame - self.c1_ah_check_frame >= CCP.C1_AUTO_HOLD_FLAG_CHECK_FRAMES:
      self.c1_ah_on = self.c1_bt_capable and os.path.exists(CCP.C1_AUTO_HOLD_FLAG)
      self.c1_ah_check_frame = self.frame
    ecm3 = getattr(CS, "c1_ecm3_frames", [])
    if ecm3:
      self.c1_ah_ecm_standby = (int(ecm3[-1]["Byte_7"]) & 0x3) == 0x2
    elif self.c1_ecm3_frame is None or self.frame - self.c1_ecm3_frame > CCP.C1_ECM3_MAX_AGE_FRAMES:
      self.c1_ah_ecm_standby = False
    if CS.out.vEgoRaw > CCP.C1_AUTO_HOLD_REARM_SPEED:
      self.c1_ah_armed = True
    stopped = CS.out.vEgoRaw == 0. and CS.out.standstill

    if self.c1_ah_set_frame is not None:
      waited = (self.frame - self.c1_ah_set_frame) * DT_CTRL
      if self.c1_ecm_engaged or self.c1_ecm_hold:
        carlog.warning(f"volvo_c1_auto_hold engaged: ECM {'b9' if self.c1_ecm_hold else 'a1'}/ff {waited:.2f} s after the Set")
        self.c1_ah_set_frame = None
        self.c1_ah_frames = 0
        self.c1_ah_owned = True
      elif self.frame - self.c1_ah_set_frame >= CCP.C1_AUTO_HOLD_CONFIRM_FRAMES:
        carlog.warning(f"volvo_c1_auto_hold refused: the ECM stayed in standby {waited:.2f} s after the Set")
        self.c1_ah_set_frame = None
    if stopped and (self.c1_ecm_engaged or self.c1_ecm_hold):
      self.c1_ah_armed = False  # ACC engaged at this stop (ours or the driver's Set): spent until the car moves
    self._c1_auto_hold_gas_exit(CS, can_sends)

    frames = getattr(CS, "c1_brake_light_frames", [])
    light = bool(getattr(CS, "c1_brake_light", False)) and all(on and not inv for on, inv in frames)
    ready = (self.c1_ah_on and CS.out.gearShifter == structs.CarState.GearShifter.drive and CS.out.cruiseState.available and
             not CS.out.cruiseState.enabled and stopped and light and not CS.out.gasPressed and self.c1_ah_ecm_standby and
             not self.c1_ecm_engaged and not self.c1_ecm_hold and not CC.cruiseControl.cancel and self.c1_fs_stage == 0 and
             not self.c1_tko_scoped and not self.c1_tko_standby and self.c1_pa_state in ("idle", "done") and
             self.c1_resume_frames == 0 and CS.c1_buttons_stock is not None)
    if not ready:
      self.c1_ah_still_frame = None
      self.c1_ah_frames = 0  # a press in progress stops at once (light off, gas, moving, the ECM engaged)
      return
    if self.c1_ah_still_frame is None:
      self.c1_ah_still_frame = self.frame
    if self.c1_ah_armed and self.frame - self.c1_ah_still_frame >= CCP.C1_AUTO_HOLD_STILL_FRAMES:
      self.c1_ah_armed = False
      self.c1_ah_frames = CCP.C1_AUTO_HOLD_SET_FRAMES
      self.c1_ah_set_frame = self.frame
      carlog.warning(f"volvo_c1_auto_hold set after {(self.frame - self.c1_ah_still_frame) * DT_CTRL:.2f} s at 0 km/h on the brake")
    if self.c1_ah_frames > 0:
      can_sends.append(create_c1_set(self.packer, CS.c1_buttons_stock))
      can_sends.extend(create_c1_set(self.packer, frame, bus=2) for frame in CS.c1_button_frames)
      self.c1_ah_frames -= 1

  def _c1_auto_hold_gas_exit(self, CS, can_sends):
    """Auto Brake Hold's gas exit (handoff 0.49 I): the gas lets the brake module go (~30 ms), but the ECM keeps ACC engaged
    (routes 9a/9b: a1/ff, then stock ACC pulls to its 28 km/h minimum set speed or a lead). For a hold OP's own Set latched,
    on the gas's rising edge with the ECM still engaged below C1_AUTO_HOLD_CANCEL_MAX_SPEED, OP presses Cancel as the driver's
    press is shaped (the stock bytes on the car side, the car's frames relayed pressed to the camera; volvo_c1.h's
    stock_cancel / relay, no firmware change) for at most C1_AUTO_HOLD_CANCEL_FRAMES, and stops once the ECM drops ACC
    (fe/fa). OP's own stock Cancel on routes 9a/9b: the ECM dropped ACC in 0.04-0.10 s, the next Set engaged. Not after
    the driver's Resume (they chose ACC), not for the driver's own Set, never for OP's stop/hold/takeover."""
    CCP = CarControllerParams
    gas_edge = CS.out.gasPressed and not self.c1_ah_gas
    self.c1_ah_gas = CS.out.gasPressed
    if self.c1_ah_cancel_frames > 0:
      since = (self.frame - self.c1_ah_cancel_frame) * DT_CTRL
      if not self.c1_ecm_engaged:
        carlog.warning(f"volvo_c1_auto_hold cancel end (the ECM dropped ACC) after {since:.2f} s at {CS.out.vEgo * 3.6:.1f} km/h")
        self.c1_ah_cancel_frames = 0
        return
      self._c1_cancel(CS, can_sends)
      self.c1_ah_cancel_frames -= 1
      if self.c1_ah_cancel_frames == 0:
        carlog.warning(f"volvo_c1_auto_hold cancel end (timeout: the ECM kept ACC) after {since + DT_CTRL:.2f} s")
      return
    if not self.c1_ah_owned:
      return
    if not (self.c1_ecm_engaged or self.c1_ecm_hold) or CS.out.vEgo > CCP.C1_AUTO_HOLD_CANCEL_MAX_SPEED:
      self.c1_ah_owned = False  # ACC off (a brake tap, the driver's Cancel) or driven off: not ours any more
    elif self._c1_resume_pressed(CS):
      self.c1_ah_owned = False  # the driver's Resume: they want ACC, the gas after it is theirs
      carlog.warning("volvo_c1_auto_hold resume by the driver: ACC stays on (no gas-exit Cancel)")
    elif gas_edge and self.c1_ecm_engaged:
      self.c1_ah_owned = False
      self.c1_ah_cancel_frames = CCP.C1_AUTO_HOLD_CANCEL_FRAMES
      self.c1_ah_cancel_frame = self.frame
      carlog.warning(f"volvo_c1_auto_hold cancel (gas) at {CS.out.vEgo * 3.6:.1f} km/h: " +
                     f"ECM {'b9' if self.c1_ecm_hold else 'a1'} engaged")
      self._c1_cancel(CS, can_sends)
      self.c1_ah_cancel_frames -= 1

  def _c1_tko_resume_ready(self, CC, CS, driver=False) -> bool:
    """OP's Resume in the takeover's hold (volvo_c1.h volvo_c1_tko_resume_ok + volvo_c1_resume_allowed): holding (stage 4)
    C1_TKO_RESUME_MIN_FRAMES, the ECM engaged and in its hold (b9/ff), the brake light off C1_TKO_LIGHT_OFF_FRAMES, and the
    planner not stopping for a sign or a light (Resume Assist's lead may leave a red light or a stop sign behind it). The
    driver's own press is the driver's call at a sign or a light: without the planner's stop condition.

    OP's own request also waits until the ECM has been in its hold C1_TKO_ECM_HOLD_MIN_FRAMES (route 99 L2). The driver's press
    can't: it reaches the ECM on the car's bus whatever OP does, and the ECM lets go on it, so OP launches then as before
    (declining would leave the car released with OP's hold frames going out, never tried on the car); it is logged as early."""
    CCP = CarControllerParams
    light_off = self.c1_tko_light_frame is None or self.frame - self.c1_tko_light_frame > CCP.C1_TKO_LIGHT_OFF_FRAMES
    return (self.c1_fs_stage == 4 and self.frame - self.c1_fs_frame >= CCP.C1_TKO_RESUME_MIN_FRAMES and self.c1_ecm_engaged and
            self.c1_ecm_hold and light_off and (driver or not CC.hudControl.stopBraking) and self.c1_tko_go_frame is None and
            (driver or self._c1_ecm_hold_settled()))

  def _c1_ecm_hold_s(self) -> float | None:
    """How long the ECM has been in its hold (b9), None outside it."""
    return None if self.c1_ecm_hold_frame is None else (self.frame - self.c1_ecm_hold_frame) * DT_CTRL

  def _c1_ecm_hold_settled(self) -> bool:
    return self.c1_ecm_hold_frame is not None and self.frame - self.c1_ecm_hold_frame >= CarControllerParams.C1_TKO_ECM_HOLD_MIN_FRAMES

  @staticmethod
  def _c1_green_request() -> bool:
    """controlsd's Resume request is the green light's alone: C1_GREEN_RESUME_FILE (its CLOCK_MONOTONIC) is fresh."""
    try:
      with open(CarControllerParams.C1_GREEN_RESUME_FILE) as f:
        t = float(f.read())
    except (OSError, ValueError):
      return False
    return -0.01 <= time.monotonic() - t <= CarControllerParams.C1_GREEN_RESUME_MAX_AGE_S  # written to 1 ms

  def _c1_green_prep_ok(self, CC, CS) -> bool:
    """The green-light Resume in PREP: its toggle on, PREP open past volvo_c1.h's VOLVO_C1_PA_PREP_RESUME_US since OP's first
    PREP 0x160, the ECM still in its hold and none of the window's aborts holding on this frame's bus (the camera's flag B
    included: _c1_pullaway, later in this frame, ends PREP on it, so not a single 0x10 goes out first)."""
    CCP = CarControllerParams
    if not self.c1_green_armed or self.c1_pa_prep_tx_frame is None:
      return False
    if self.frame - self.c1_pa_prep_tx_frame < CCP.C1_PA_PREP_RESUME_FRAMES + CCP.C1_PA_PREP_RESUME_MARGIN_FRAMES:
      return False
    request_frames = CS.c1_stock_acc_request_frames
    self._c1_pa_observe(CS, request_frames)  # this frame's bus; _c1_pullaway's own call later sees the same
    return self.c1_pa_ecm_hold and self._c1_pa_abort(CC, CS, request_frames) is None

  def _c1_brake_test(self, CC, CS, cam_brakes) -> bool:
    """Button-triggered brake test (see C1_BRAKE_TEST_FLAG): True while OP sends its fixed brake request."""
    CCP = CarControllerParams
    if not self.c1_bt_capable:
      return False
    if self.c1_bt_check_frame is None or self.frame - self.c1_bt_check_frame >= CCP.C1_BRAKE_TEST_FLAG_CHECK_FRAMES:
      self.c1_bt_armed, self.c1_bt_depth = self._c1_brake_test_flag()
      self.c1_bt_check_frame = self.frame
    lka = bool(getattr(CS, "c1_lka_on", False))
    flipped = self.c1_bt_lka is not None and lka != self.c1_bt_lka
    self.c1_bt_lka = lka
    clear = (CC.longActive and not CS.out.gasPressed and not CS.out.brakePressed and not cam_brakes and
             not CC.hudControl.leadVisible and self.c1_bt_armed)
    if self.c1_bt_active:
      elapsed = (self.frame - self.c1_bt_start) * DT_CTRL
      reason = ("speed drop" if CS.out.vEgo <= self.c1_bt_v0 - self.c1_bt_drop else
                "low speed" if CS.out.vEgo < CCP.C1_BRAKE_TEST_END_SPEED else
                "time" if elapsed >= self.c1_bt_max_s else None if clear else "aborted")
      if reason is not None:
        self.c1_bt_active = False
        carlog.warning(f"volvo_c1_brake_test end {reason} after {elapsed:.2f}s, {self.c1_bt_v0 * 3.6:.1f} -> {CS.out.vEgo * 3.6:.1f} km/h")
    elif flipped and clear and CS.out.vEgo >= CCP.C1_BRAKE_TEST_MIN_SPEED:
      self.c1_bt_active, self.c1_bt_start, self.c1_bt_v0 = True, self.frame, CS.out.vEgo
      self.c1_bt_accel, self.c1_bt_drop, self.c1_bt_max_s = self.c1_bt_depth
      self.c1_bt_release = False
      self.c1_bt_pressure_logged = False
      carlog.warning(f"volvo_c1_brake_test start at {CS.out.vEgo * 3.6:.1f} km/h, {self.c1_bt_accel:+.1f} m/s^2")
    return self.c1_bt_active

  @staticmethod
  def _c1_brake_test_flag():
    """(armed, (accel, speed drop)) from the flag file: its text is the depth, empty is the original -1.0 test."""
    CCP = CarControllerParams
    try:
      with open(CCP.C1_BRAKE_TEST_FLAG) as f:
        text = f.read().strip()
    except OSError:
      return False, CCP.C1_BRAKE_TEST_DEPTHS["1.0"]
    depth = CCP.C1_BRAKE_TEST_DEPTHS.get(text or "1.0")
    return depth is not None, depth or CCP.C1_BRAKE_TEST_DEPTHS["1.0"]

  @staticmethod
  def _c1_brake_request(target, a_ego) -> float:
    """The brake table's request for target, eased off (by up to 0.5 per m/s^2 of target) while the car brakes harder."""
    CCP = CarControllerParams
    ease_max = max(CCP.C1_BRAKE_TEST_EASE, CCP.C1_BRAKE_EASE_PER_MPS2 * abs(target))
    ease = float(np.clip(CCP.C1_BRAKE_TEST_EASE_GAIN * (target - a_ego), 0., ease_max))
    return float(np.interp(target, CCP.C1_BRAKE_ACCEL_BP, CCP.C1_BRAKE_REQUEST_V)) + ease

  @staticmethod
  def _c1_brake_release(target, a_ego, released, overshoot=None) -> bool:
    """Overshoot limiter: the flags drop while the car brakes much harder than target, and come back near it."""
    CCP = CarControllerParams
    if overshoot is None:
      overshoot = max(CCP.C1_BRAKE_TEST_OVERSHOOT, CCP.C1_BRAKE_OVERSHOOT_PER_MPS2 * abs(target))
    if a_ego < target - overshoot:
      return True
    if a_ego > target - max(CCP.C1_BRAKE_TEST_REAPPLY, CCP.C1_BRAKE_REAPPLY_PER_MPS2 * abs(target)):
      return False
    return released

  def _c1_brake_ramp(self) -> float:
    CCP = CarControllerParams
    if self.c1_accel > CCP.C1_BRAKE_TEST_FAST_UNTIL:
      return CCP.C1_BRAKE_TEST_FAST_RAMP
    return CCP.C1_BRAKE_TEST_RAMP if self.c1_accel > CCP.C1_BRAKE_SLOW_FROM else CCP.C1_BRAKE_SLOW_RAMP

  @staticmethod
  def _c1_on(path: str) -> bool:
    """A core feature (CarControllerParams.C1_ALPHA_LONG_CORE): always on here, the C1 car side only runs it with OP long and
    the brake-test permission. Anything else: its dev flag file."""
    return path in CarControllerParams.C1_ALPHA_LONG_CORE or os.path.exists(path)

  def _c1_ra_camera_ok(self, CS) -> bool:
    """E4 (handoff 0.62), every frame: Resume Assist may press only if the camera has been locked on a target (0x30 byte 7 bit 0,
    8f, AND a 0x270 lead, not ffff) on every frame since this standstill hold began, and still is. Any dropout ends it for the
    hold: route 9b/9d's cross traffic left the camera at 8e (no target) when the radar's "lead" moved."""
    for f in getattr(CS, "c1_fsm3_frames", []):
      self.c1_ra_270_lead = int(f["ACC_LeadDecelRaw"]) != -1  # bytes 2-3 ffff (signed -1) = no lead
    now = bool(getattr(CS, "c1_cam_target", False)) and self.c1_ra_270_lead
    if not (CS.out.standstill and CS.out.cruiseState.enabled):
      self.c1_ra_cam_lock = None  # not in a hold: the next one starts fresh
      self.c1_ra_cam_logged = False
      return False
    self.c1_ra_cam_lock = now if self.c1_ra_cam_lock is None else (self.c1_ra_cam_lock and now)
    return self.c1_ra_cam_lock

  def _c1_flag_lag(self, CS) -> None:
    """Every OP stop: OP's hydraulic flag -> the first BrakePress0 > 0, the brake module's bite lag (0.97-3.77 s on the V40,
    handoff 0.59/0.60). Logging only (carlog volvo_c1_flag_lag)."""
    CCP = CarControllerParams
    flags = self.c1_bt_flags and self.c1_ob_active
    p0 = int(getattr(CS, "c1_brake_pressure", 0))
    if flags and not self.c1_lag_flags and p0 == 0:
      self.c1_lag_frame, self.c1_lag_v = self.frame, CS.out.vEgo
    elif self.c1_lag_frame is not None:
      lag = (self.frame - self.c1_lag_frame) * DT_CTRL
      head = f"volvo_c1_flag_lag: flag at {self.c1_lag_v * 3.6:.1f} km/h"
      if p0 > 0:
        carlog.warning(f"{head}, BrakePress0 {p0} after {lag:.2f} s at {CS.out.vEgo * 3.6:.1f} km/h")
        self.c1_lag_frame = None
      elif not flags or lag > CCP.C1_FLAG_LAG_MAX_S:
        carlog.warning(f"{head}, no BrakePress0 ({'flag dropped' if not flags else 'timeout'}) after {lag:.2f} s")
        self.c1_lag_frame = None
    self.c1_lag_flags = flags

  def _c1_stop_latch_end(self, CS, why: str) -> None:
    if self.c1_ob_latch_frame is not None:
      carlog.warning(f"volvo_c1_op_brake stop latch end ({why}) after {(self.frame - self.c1_ob_latch_frame) * DT_CTRL:.2f} s " +
                     f"at {CS.out.vEgo * 3.6:.1f} km/h")
      self.c1_ob_latch_frame = None

  @staticmethod
  def _c1_lead_braking(CC) -> bool:
    """The plan follows a lead that is there. At the frame CEM leaves cem_stop the planner reports lead0 for 0.1-0.2 s with no
    lead at all (routes 8e at 212.39 / 324.20: leadVisible 0, no radar track); taken as lead braking it ended a stop's latch
    at 25.6 km/h and opened a 'lead' onset at stopDecel 0.40. Every real lead episode on 8e-90 had leadVisible."""
    return bool(CC.hudControl.leadBraking and CC.hudControl.leadVisible)

  def _c1_no_lead(self, CC) -> bool:
    """No lead now and none for C1_SOLO_NO_LEAD_FRAMES without a break (route 9e at 450.66: a 108 ms leadVisible gap as a
    lead turned left out of the path started OP's solo stop and the takeover). c1_lead_frame is kept every frame in
    _c1_longitudinal."""
    return (not CC.hudControl.leadVisible and
            (self.c1_lead_frame is None or self.frame - self.c1_lead_frame > CarControllerParams.C1_SOLO_NO_LEAD_FRAMES))

  @staticmethod
  def _c1_onset_decel(stop_decel: float, v_ego: float) -> float:
    """hudControl.stopDecel (v^2 / 2d) with the stop C1_OP_STOP_ONSET_EXTRA_M nearer: the onset's 9 m margin."""
    CCP = CarControllerParams
    if stop_decel <= 0. or v_ego <= 0.:
      return 0.
    d = v_ego ** 2 / (2. * stop_decel)
    return v_ego ** 2 / (2. * max(d - CCP.C1_OP_STOP_ONSET_EXTRA_M, CCP.C1_OP_STOP_MIN_DISTANCE))

  def _c1_op_brake_allowed(self, CC, CS, cam_brakes) -> bool:
    """Step 2b: may OP's planner brake now (see C1_OP_BRAKE_FLAG)?"""
    CCP = CarControllerParams
    if not self.c1_bt_capable:
      return False
    if self.c1_ob_check_frame is None or self.frame - self.c1_ob_check_frame >= CCP.C1_BRAKE_TEST_FLAG_CHECK_FRAMES:
      self.c1_ob_armed = self._c1_on(CCP.C1_OP_BRAKE_FLAG)
      self.c1_osb_armed = self._c1_on(CCP.C1_OP_STOP_BRAKE_FLAG)
      self.c1_deepen_armed = self._c1_on(CCP.C1_OP_DEEPEN_FLAG)
      self.c1_fs_armed = self._c1_on(CCP.C1_OP_FULLSTOP_FLAG)
      self.c1_c3_armed = os.path.exists(CCP.C1_OP_C3_FLAG)
      self.c1_tko_armed = self.c1_tko_capable and self._c1_on(CCP.C1_OP_TAKEOVER_FLAG)  # param 114 at car start
      self.c1_fs_hold_armed = self._c1_on(CCP.C1_OP_FULLSTOP_HOLD_FLAG)
      # the vehicle page's "Commanded stop - LKA double-tap" (op_cmd_stop_settings), at either param (114 or 178)
      self.c1_cmd_stop_enabled = os.path.exists(CCP.C1_OP_CMD_STOP_FLAG)
      self.c1_no_clamp = os.path.exists(CCP.C1_OP_NO_CLAMP_FLAG)
      # never the hold without the early Cancel: one switch sets both (op_stops_settings), and a stale file can't split them
      self.c1_early_cancel_armed = self._c1_on(CCP.C1_OP_EARLY_CANCEL_FLAG) or self.c1_fs_hold_armed
      self.c1_ob_check_frame = self.frame
    was_stop = self.c1_ob_stop
    self.c1_ob_stop = False
    if not (CC.longActive and not CS.out.gasPressed and not CS.out.brakePressed and not cam_brakes):
      self._c1_stop_latch_end(CS, "gas" if CS.out.gasPressed else "brake" if CS.out.brakePressed else
                              "camera" if cam_brakes else "inactive")
      return False
    # starts at the minimum speed; once braking it carries on down to the handoff
    keep_on = self.c1_ob_active and (CS.out.vEgo >= CCP.C1_LONG_HANDOFF_MIN_SPEED or self.c1_fs_stage >= 1)
    lead = (self.c1_ob_armed and CC.hudControl.leadVisible and CC.hudControl.leadBraking and
            (CS.out.vEgo >= CCP.C1_OP_BRAKE_MIN_SPEED or keep_on))
    if lead:
      self.c1_ob_lead_frame = self.frame
    elif (self.c1_ob_armed and keep_on and self.c1_ob_lead_frame is not None and
          self.frame - self.c1_ob_lead_frame <= CCP.C1_OP_LEAD_HOLD_FRAMES and self.c1_want < CCP.C1_OP_BRAKE_EXIT):
      lead = True  # the lead dropped out a moment ago and the plan still brakes: carry on
    stop = (self.c1_osb_armed and CC.hudControl.stopBraking and
            (CS.out.vEgo >= CCP.C1_OP_STOP_BRAKE_MIN_SPEED or keep_on))
    if stop:
      self._c1_stop_latch_end(CS, "the stop is back")
    elif (was_stop and keep_on and self.c1_osb_armed and not self.c1_cmd_stop and not self._c1_lead_braking(CC) and
          CCP.C1_OP_STOP_LATCH_MIN_SPEED <= CS.out.vEgo < CCP.C1_OP_STOP_LATCH_SPEED and not CS.out.standstill):
      # the stop's signal dropped out while OP already brakes for it (route 83 at 515.3 s: the model's horizon jumped
      # 54 -> 73-85 m at 30 km/h, Enhanced Stop's model stop cleared, cem_stop -> cem_hold; stopBraking went at 21.4 km/h
      # ~4 m from the line and only the driver's brake stopped the car): carry on, as a stop, for C1_OP_STOP_LATCH_FRAMES
      if self.c1_ob_latch_frame is None:
        self.c1_ob_latch_frame = self.frame
        carlog.warning(f"volvo_c1_op_brake stop latched at {CS.out.vEgo * 3.6:.1f} km/h: its signal dropped mid-stop")
      if self.frame - self.c1_ob_latch_frame < CCP.C1_OP_STOP_LATCH_FRAMES:
        stop = True
      else:
        self._c1_stop_latch_end(CS, "max time")
    else:
      self._c1_stop_latch_end(CS, "lead" if self._c1_lead_braking(CC) else "ended")
    self.c1_ob_stop = bool(stop)
    if self.c1_cmd_stop and not CC.hudControl.leadVisible:
      self.c1_ob_stop = True  # commanded stop (LKA double-tap): brake as if the planner commanded a firm stop
      return True
    if self.c1_fs_stage in (1, 2) and self.c1_tko_scoped and self.c1_tko_standby:
      # never coast with the FSM (its AEB) in standby: the takeover's stop brakes on to the standstill whatever the planner's
      # stop or lead signal does (route 92 at 241.3 s: the stop dropped at 14.3 km/h, 9.7 km/h towards a stationary object).
      # The planner's want still counts when it is firmer (a lead); the pedals end it (and the takeover) above
      if not (lead or stop) and not self.c1_tko_stop_guard:
        carlog.warning(f"volvo_c1_tko stop carries on at {CS.out.vEgo * 3.6:.1f} km/h: the camera is in standby, no coasting")
      self.c1_tko_stop_guard = not (lead or stop)
      self.c1_ob_stop = True
      return True
    self.c1_tko_stop_guard = False
    return bool(lead or stop)

  def _c1_deepen(self, CC, CS, cam_braking: bool) -> None:
    """Stage B (C1_OP_DEEPEN_FLAG): while the camera brakes hydraulically, the request OP would send for its own braking
    (lead, stop or stopped lead, as OP braking), when deeper than the camera's; it moves down from the camera's at
    C1_DEEPEN_RAMP. None when OP doesn't deepen."""
    CCP = CarControllerParams
    target = None
    allowed = cam_braking and self._c1_op_brake_allowed(CC, CS, False)  # also refreshes the flag files
    if allowed and self.c1_deepen_armed:
      want = self.c1_want
      stop_decel = float(getattr(CC.hudControl, 'stopDecel', 0.))
      lead_decel = float(getattr(CC.hudControl, 'stoppedLeadDecel', 0.))
      if self.c1_ob_stop:
        want = min(want, -max(stop_decel, CCP.C1_OP_STOP_BRAKE_FLOOR))
      elif lead_decel > 0. and self.c1_want < CCP.C1_STOPPED_LEAD_PLAN:
        want = min(want, -lead_decel)
      deep = (self.c1_want < CCP.C1_OP_BRAKE_DEEP_MIN or stop_decel > CCP.C1_OP_STOP_DEEP_FROM or
              lead_decel > CCP.C1_OP_STOP_DEEP_FROM)
      floor = CCP.C1_OP_BRAKE_DEEP_MIN if deep else CCP.C1_OP_BRAKE_ACCEL_MIN
      if want < CCP.C1_OP_BRAKE_ENTER:
        target = self._c1_brake_request(max(want, floor), CS.out.aEgo)
    if target is None or target >= self.c1_cam_accel:
      if self.c1_deepen_req is not None:
        carlog.warning(f"volvo_c1_deepen end at {CS.out.vEgo * 3.6:.1f} km/h, camera {self.c1_cam_accel:+.2f}")
      self.c1_deepen_req = None
      return
    if self.c1_deepen_req is None:
      carlog.warning(f"volvo_c1_deepen start at {CS.out.vEgo * 3.6:.1f} km/h, camera {self.c1_cam_accel:+.2f}, OP {target:+.2f}")
      self.c1_deepen_req = self.c1_cam_accel
    self.c1_deepen_req = min(max(target, self.c1_deepen_req - CCP.C1_DEEPEN_RAMP * DT_CTRL), self.c1_cam_accel)

  def _c1_cmd_stop_update(self, CC, CS) -> None:
    """LKA double-tap commands a brake-to-stop-and-hold test (C1_OP_CMD_STOP_FLAG). Two flicks of the dash LKA switch
    within C1_LKA_DOUBLETAP_FRAMES, while OP long is active at C1_CMD_STOP_MIN_KPH..MAX with feet off and no lead, make
    OP brake smoothly to a standstill and hold (the full-stop stages + C3 double logic), independent of the planner's
    stop detection. Gas, brake, a lead or another double-tap ends it."""
    CCP = CarControllerParams
    v_kph = CS.out.vEgo * 3.6
    lka = bool(getattr(CS, "c1_lka_on", False))
    double_tap = False
    if lka != self.c1_lka_prev:
      if self.c1_lka_edge_frame is not None and self.frame - self.c1_lka_edge_frame <= CCP.C1_LKA_DOUBLETAP_FRAMES:
        double_tap, self.c1_lka_edge_frame = True, None
      else:
        self.c1_lka_edge_frame = self.frame
      self.c1_lka_prev = lka
    # a lead ends it only on the way down: at the standstill (stage 3+) a target that shows up (route 5d: a stationary radar
    # return 16 m ahead, 90 ms into the hold) is no reason to let the car go
    lead = CC.hudControl.leadVisible and self.c1_fs_stage < 3
    if self.c1_cmd_stop and (not CC.longActive or CS.out.gasPressed or CS.out.brakePressed or lead):
      why = "gas" if CS.out.gasPressed else "brake" if CS.out.brakePressed else "lead" if lead else "inactive"
      carlog.warning(f"volvo_c1_cmdstop off ({why}) at {v_kph:.1f} km/h")
      self.c1_cmd_stop = False
    if double_tap and not self.c1_cmd_stop_enabled:
      # never silent (route 91: ten double-taps in range, no stop and no log line while the switch was retired)
      carlog.warning(f"volvo_c1_cmdstop double-tap ignored at {v_kph:.1f} km/h: the vehicle page's commanded stop is Off")
    elif double_tap:
      if self.c1_cmd_stop:
        self.c1_cmd_stop = False
        carlog.warning(f"volvo_c1_cmdstop cancelled (double-tap) at {v_kph:.1f} km/h")
      elif (CC.longActive and not CS.out.gasPressed and not CS.out.brakePressed and not CC.hudControl.leadVisible and
            CCP.C1_CMD_STOP_MIN_KPH <= v_kph <= CCP.C1_CMD_STOP_MAX_KPH):
        self.c1_cmd_stop = True
        carlog.warning(f"volvo_c1_cmdstop armed (double-tap) at {v_kph:.1f} km/h: brake to a stop and hold")
      else:
        why = ", ".join(w for w, bad in (("long not active", not CC.longActive), ("gas", CS.out.gasPressed),
                                          ("brake", CS.out.brakePressed), ("lead", CC.hudControl.leadVisible),
                                          (f"outside {CCP.C1_CMD_STOP_MIN_KPH:.0f}-{CCP.C1_CMD_STOP_MAX_KPH:.0f} km/h",
                                           not CCP.C1_CMD_STOP_MIN_KPH <= v_kph <= CCP.C1_CMD_STOP_MAX_KPH)) if bad)
        carlog.warning(f"volvo_c1_cmdstop double-tap ignored at {v_kph:.1f} km/h: {why}")

  def _c1_c3_mode(self) -> bool:
    """C3 (the camera shown the ECM's ACC off) for every hold that lets the camera go to standby, not only the C3 flag and
    the commanded stop: route 5f's planner stop held without it and the camera saw the ECM's hold flag (0xB1) unmasked."""
    return (CarControllerParams.C1_FULLSTOP_HOLD or self.c1_fs_hold_armed or self.c1_c3_armed or self.c1_cmd_stop)

  def _c1_c3_tail(self, CS, can_sends) -> None:
    """C3 tail (C1_C3_TAIL_FRAMES): once the hold ends OP stops its stop frames, but the ECM's 0x145 hold flag (0xB1) stays
    up ~3 s and the camera, in standby, stored a fault on it that locked ACC out for the drive (routes 5e/5f). So the
    camera keeps getting the masked ECM frames and the 0x1B0 relay until the tail ends: the time, the camera's ACC
    back on, the car moving off or the collision warning. A dropped hold then fails like route 5d (resumable)."""
    CCP = CarControllerParams
    if self.c1_c3_frame is None or self.c1_c3_frame == self.frame:
      return
    if (self.frame - self.c1_c3_frame > CCP.C1_C3_TAIL_FRAMES or getattr(CS, "c1_cam_acc_active", False) or
        CS.out.vEgo > CCP.C1_C3_TAIL_MAX_SPEED or self.c1_cam_alert_frame is not None):
      carlog.warning(f"volvo_c1_c3_tail end after {(self.frame - self.c1_c3_frame) * DT_CTRL:.1f} s at {CS.out.vEgo * 3.6:.1f} km/h")
      self.c1_c3_frame = None
      return
    can_sends += self._c1_c3_frames(CS)
    if not any(addr == 0x1B0 and bus == 2 for addr, _, bus in can_sends):
      can_sends += [create_c1_brake_relay(self.packer, f) for f in getattr(CS, "c1_brake_msg_frames", [])]

  def _c1_c3_frames(self, CS) -> list:
    """C3: the car's ECM frames for the camera with its ACC state off. At param 114 in the ECM's stock standby shape (handoff
    0.34: 0x145 byte 7 fe/fa, 0x2C5 unchanged), which volvo_c1.h allows only with the takeover."""
    standby = self.c1_tko_armed
    return ([create_c1_ecm_acc_off(self.packer, "ACC", f, standby) for f in getattr(CS, "c1_ecm_acc_frames", [])] +
            [create_c1_ecm_acc_off(self.packer, "ECM7", f, standby) for f in getattr(CS, "c1_ecm7_frames", [])] +
            [create_c1_ecm_acc_off(self.packer, "ECM3", f, standby) for f in getattr(CS, "c1_ecm3_frames", [])])

  def _c1_ecm_exit(self, CS, request_frames, mode_frames) -> list | None:
    """ECM-led exit (C1_ECM_EXIT_FRAMES, route 00000060): after the standby hold, until the ECM drops ACC (0x145 byte 7), the
    car keeps seeing an active camera: the captured active 0x30, the camera's 0x160 with its standby markers cleared and the
    hold's brake-mode 0x280 (no traction, no hydraulic flags: the driver's gas or the car's own brake does the rest), and
    Cancel, so the ECM drops ACC first as in stock. None once it ends (the camera's frames reach the car again)."""
    CCP = CarControllerParams
    since = self.frame - self.c1_ecm_exit_frame
    why = ("the ECM dropped ACC" if not self.c1_ecm_engaged else
           "timeout: the ECM kept ACC" if since > CCP.C1_ECM_EXIT_FRAMES else
           "the camera's ACC is back" if getattr(CS, "c1_cam_acc_active", False) else
           "too fast" if CS.out.vEgo > (CCP.C1_TKO_EXIT_MAX_SPEED if self.c1_ecm_exit_fast else CCP.C1_ECM_EXIT_MAX_SPEED) else None)
    if why is not None:
      carlog.warning(f"volvo_c1_ecm_exit end ({why}) after {since * DT_CTRL:.2f} s at {CS.out.vEgo * 3.6:.1f} km/h")
      self.c1_ecm_exit_frame, self.c1_ecm_exit_fast = None, False
      return None
    sends = [create_c1_ecm_exit_request(self.packer, f) for f in request_frames]
    # brake mode, no traction; at a stop SpeedTarget 0 (route 60), moving (the takeover's exit) the camera's own target, which
    # volvo_c1.h's floor (VOLVO_C1_BRAKE_TARGET_MAX_DROP_KPH under the speed) would refuse at 0
    target = None if self.c1_ecm_exit_fast else 0.
    sends += [create_c1_acc_mode(self.packer, f, 0., LongMode.BRAKE, target) for f in mode_frames]
    sends += [create_c1_fsm0_hold(self.packer, f) for f in self._c1_fsm0_hold_src(CS)]
    sends += [create_c1_fsm3_clean(self.packer, f) for f in getattr(CS, "c1_fsm3_frames", [])]
    sends += self._c1_fsm5_active(CS)
    self._c1_cancel(CS, sends)
    return sends

  def _c1_early_cancel(self, CS, sends) -> None:
    """Early ECM hand-back (C1_OP_EARLY_CANCEL_FLAG, routes 64-68): C1_EARLY_CANCEL_DELAY_FRAMES after the BCM latches, OP
    presses the stock Cancel (the car side, relayed pressed to the camera, as a real press) until the ECM drops ACC, so it drops
    as it did after the driver's brake touch in routes 64/66, before the camera's own cancel and the ECM's b9 (65/67/68:
    Set refused for the drive). The hold's frames and masks carry on unchanged meanwhile. Once per stop; not after the
    driver's pedal (brakePressed: their touch makes the ECM drop by itself, the A/B this flag tests against). Not the brake
    light: route 86 at 230.07/339.44 s, OP's own standstill squeeze (accel -2.0, 0x1B0 pressure ~70 -> 245) lit 0x0F5 about
    0.25 s after 0 km/h with no foot on the pedal, and the skip read it as the driver's. volvo_c1.h passes the stock Cancel
    with the light on, and a Cancel only hands ACC back, so a light touch brakePressed misses costs one redundant press."""
    CCP = CarControllerParams
    if self.c1_fs_stage not in (3, 4) or self.c1_tko_scoped:
      return  # never in the takeover's hold: the ECM's drop lets the BCM go ~40 ms later (route 69), the car would creep
    self.c1_ec_brake_pedal |= bool(CS.out.brakePressed)
    if not self.c1_early_cancel_armed or self.c1_ec_done:
      return
    if self.c1_ec_latch_frame is None:
      if getattr(CS, "c1_brake_hold", False):
        self.c1_ec_latch_frame = self.frame
      return
    if self.c1_ec_frame is None:
      if self.frame - self.c1_ec_latch_frame < CCP.C1_EARLY_CANCEL_DELAY_FRAMES:
        return
      why = ("the driver's brake pedal" if self.c1_ec_brake_pedal else
             "the ECM isn't engaged" if not self.c1_ecm_engaged else None)
      if why is not None:
        carlog.warning(f"volvo_c1_early_cancel skipped ({why}) {(self.frame - self.c1_ec_latch_frame) * DT_CTRL:.2f} s after the latch")
        self.c1_ec_done = True
        return
      carlog.warning(f"volvo_c1_early_cancel start {(self.frame - self.c1_ec_latch_frame) * DT_CTRL:.2f} s after the latch: "
                     "the ECM still has ACC engaged")
      self.c1_ec_frame = self.frame
    since = self.frame - self.c1_ec_frame
    why = ("the ECM dropped ACC" if not self.c1_ecm_engaged else
           "timeout: the ECM kept ACC" if since >= CCP.C1_EARLY_CANCEL_MAX_FRAMES else None)
    if why is not None:
      carlog.warning(f"volvo_c1_early_cancel end ({why}) after {since * DT_CTRL:.2f} s, "
                     f"{(self.frame - self.c1_ec_latch_frame) * DT_CTRL:.2f} s after the latch")
      self.c1_ec_frame, self.c1_ec_done = None, True
      return
    if self.c1_tb_frame is None and (self.c1_fs_lead_stop or since >= CCP.C1_EARLY_CANCEL_ALERT_FRAMES):
      # route 7c at 398.3 s: the ECM ignored the Cancel (a lead at the hold) and went b9 at latch +2.58 s. The driver's
      # brake light is the hand-back that still works: ask for it now, while it can still beat the b9
      lead = " (a lead at the hold)" if self.c1_fs_lead_stop else ""
      carlog.warning(f"volvo_c1_tap_brake start {(self.frame - self.c1_ec_latch_frame) * DT_CTRL:.2f} s after the latch, " +
                     f"{since * DT_CTRL:.2f} s into the Cancel{lead}")
      self.c1_tb_frame = self.frame
      self._c1_tap_brake_file(True)
    self._c1_cancel(CS, sends)

  def _c1_tap_brake(self, CC, CS) -> None:
    """The "tap the brake" alert (C1_TAP_BRAKE_ALERT_FILE), raised by _c1_early_cancel: on until the ECM drops ACC, the
    driver's brake (light or pedal), the gas, or C1_TAP_BRAKE_MAX_FRAMES (by then the ECM's b9 has come or not)."""
    if self.c1_tb_frame is None:
      return
    why = ("the ECM dropped ACC" if not self.c1_ecm_engaged else
           "the brake" if getattr(CS, "c1_brake_light", False) or CS.out.brakePressed else
           "the gas" if CS.out.gasPressed else
           "timeout" if self.frame - self.c1_tb_frame >= CarControllerParams.C1_TAP_BRAKE_MAX_FRAMES else None)
    if why is not None:
      carlog.warning(f"volvo_c1_tap_brake end ({why}) after {(self.frame - self.c1_tb_frame) * DT_CTRL:.2f} s")
      self.c1_tb_frame = None
      self._c1_tap_brake_file(False)

  def _c1_cam_cancel(self, CS) -> None:
    """The camera's own ACC cancel while rolling (C1_CAM_CANCEL_*, handoff 0.46): a 0x30 whose ACCStatusActive drops with a
    cancel code in byte 3 above C1_CAM_CANCEL_MIN_SPEED. Routes 98/99: the camera lost its target creeping after a Resume, the
    ECM went to standby and openpilot showed only a quiet disengage, the car still rolling. "TAKE CONTROL" (selfdrived, from
    C1_CAM_CANCEL_ALERT_FILE) until the driver's brake or gas, a standstill or C1_CAM_CANCEL_MAX_FRAMES. Not in OP's takeover
    (its own camera-only Cancel puts the camera in standby, b3 00) and not with the driver already on the gas."""
    CCP = CarControllerParams
    braking = CS.out.brakePressed or self.c1_tko_light_frame == self.frame
    for f in getattr(CS, "c1_fsm0_frames", []):
      active = bool(int(f["ACCStatusActive"]))
      code = (int(f["Byte_3_b7_2"]) << 2) & CCP.C1_CAM_CANCEL_CODES
      if (self.c1_cam_active_prev and not active and code and self.c1_cc_frame is None and
          CS.out.vEgo > CCP.C1_CAM_CANCEL_MIN_SPEED and not CS.out.gasPressed and not braking and not self.c1_tko_scoped):
        carlog.warning(f"volvo_c1_cam_cancel start: the camera dropped ACC (0x30 byte 3 {code:02x}) at {CS.out.vEgo * 3.6:.1f} km/h")
        self.c1_cc_frame = self.frame
        self._c1_alert_file(CCP.C1_CAM_CANCEL_ALERT_FILE, True)
      self.c1_cam_active_prev = active
    if self.c1_cc_frame is not None:
      why = ("the brake" if braking else "the gas" if CS.out.gasPressed else
             "stopped" if CS.out.vEgo < CCP.C1_CAM_CANCEL_STOP_SPEED else
             "timeout" if self.frame - self.c1_cc_frame >= CCP.C1_CAM_CANCEL_MAX_FRAMES else None)
      if why is not None:
        carlog.warning(f"volvo_c1_cam_cancel end ({why}) after {(self.frame - self.c1_cc_frame) * DT_CTRL:.2f} s")
        self.c1_cc_frame = None
        self._c1_alert_file(CCP.C1_CAM_CANCEL_ALERT_FILE, False)

  def _c1_press_gas(self, CC, CS) -> None:
    """The "press gas to move" cue (C1_PRESS_GAS_ALERT_FILE, route 7f at 465.5 s): the driver's Resume at a standstill in a
    hold with no pull-away window open, and the BCM still holding C1_PRESS_GAS_DELAY_FRAMES later (the camera's stopping bit
    keeps it: a no-lead stock Resume never drives off). The window's own gate is unchanged (it never arms while the camera
    has hydraulic flag B). On until the gas, motion, the hold's end or C1_PRESS_GAS_MAX_FRAMES."""
    CCP = CarControllerParams
    hold = bool(getattr(CS, "c1_brake_hold", False))
    pressed = self._c1_resume_pressed(CS)
    moving = CS.out.vEgo > CCP.C1_PRESS_GAS_MOVING
    if self.c1_tko_rehold_cue:
      # a failed takeover launch (_c1_tko_launch): the cue once the BCM holds again; the gas, motion or the takeover's end first
      if CS.out.gasPressed or moving or not (self.c1_tko_scoped and self.c1_tko_standby):
        self.c1_tko_rehold_cue = False
      elif hold and self.c1_pg_frame is None:
        carlog.warning("volvo_c1_press_gas start: the takeover's launch failed, the ECM re-held")
        self.c1_tko_rehold_cue = False
        self.c1_pg_frame = self.frame
        self._c1_alert_file(CCP.C1_PRESS_GAS_ALERT_FILE, True)
    if self.c1_pg_frame is not None:
      why = ("the gas" if CS.out.gasPressed else "moving" if moving else "the hold ended" if not hold else
             "timeout" if self.frame - self.c1_pg_frame >= CCP.C1_PRESS_GAS_MAX_FRAMES else None)
      if why is not None:
        carlog.warning(f"volvo_c1_press_gas end ({why}) after {(self.frame - self.c1_pg_frame) * DT_CTRL:.2f} s")
        self.c1_pg_frame = None
        self._c1_alert_file(CCP.C1_PRESS_GAS_ALERT_FILE, False)
      return
    window = self.c1_pa_state in ("prep", "release", "drive")
    # the takeover's hold: the driver's Resume starts OP's launch (_c1_resume_buttons, handoff 0.38), no cue meanwhile; if the
    # ECM keeps its hold the release timeout raises the cue (_c1_fullstop)
    tko = self.c1_tko_scoped and self.c1_tko_standby
    if pressed and CC.enabled and CS.out.standstill and hold and not window and not tko:
      self.c1_pg_resume_frame = self.frame
    if self.c1_pg_resume_frame is None:
      return
    if CS.out.gasPressed or moving or not hold or window or tko:
      self.c1_pg_resume_frame = None  # it let go (stock, with the camera's target) or the driver went
    elif self.frame - self.c1_pg_resume_frame >= CCP.C1_PRESS_GAS_DELAY_FRAMES:
      carlog.warning(f"volvo_c1_press_gas start: Resume {(self.frame - self.c1_pg_resume_frame) * DT_CTRL:.2f} s ago, the hold "
                     f"still latched, no pull-away window (state {self.c1_pa_state})")
      self.c1_pg_resume_frame, self.c1_pg_frame = None, self.frame
      self._c1_alert_file(CCP.C1_PRESS_GAS_ALERT_FILE, True)

  def _c1_hold_diag(self, CS) -> None:
    """Hold diagnostics (logging only, handoff 0.38): in a BCM hold (0x1B0 BrakeHold) a carlog line for each brake light edge
    (0x0F5) and for the first pressure rise (BrakePress0 C1_HOLD_DIAG_RISE above the hold's settled level), with the ECM's
    state. CarState's brakePressed can't tell the driver's pedal there: volvo_c1_acc_owns_brake masks the pressure bits in
    a hold and for 1 s after (route 92: hold #2's end, and route 8f's "self re-squeeze", read as late or absent pedals)."""
    CCP = CarControllerParams
    hold = bool(getattr(CS, "c1_brake_hold", False))
    light = bool(getattr(CS, "c1_brake_light", False))
    p0 = int(getattr(CS, "c1_brake_pressure", 0))
    if not hold:
      if self.c1_hd_frame is not None:
        carlog.warning(f"volvo_c1_hold end after {(self.frame - self.c1_hd_frame) * DT_CTRL:.2f} s: p0 {p0}, light {int(light)}, "
                       f"ECM {'b9' if self.c1_ecm_hold else 'a1'}/{'ff' if self.c1_ecm_engaged else 'fe'}")
      self.c1_hd_frame = self.c1_hd_base = None
      self.c1_hd_rise = False
      self.c1_hd_light = light
      return
    if self.c1_hd_frame is None:
      self.c1_hd_frame, self.c1_hd_light = self.frame, light
    held = (self.frame - self.c1_hd_frame) * DT_CTRL
    ecm = f"ECM {'b9' if self.c1_ecm_hold else 'a1'}/{'ff' if self.c1_ecm_engaged else 'fe'}"
    if light != self.c1_hd_light:
      self.c1_hd_light = light
      carlog.warning(f"volvo_c1_hold brake light {'on' if light else 'off'} at {held:.2f} s held: p0 {p0} "
                     f"(settled {self.c1_hd_base}), {ecm}{', after the pressure rise' if self.c1_hd_rise else ''}")
    if self.frame - self.c1_hd_frame < CCP.C1_HOLD_DIAG_SETTLE_FRAMES:
      return
    if self.c1_hd_base is None:
      self.c1_hd_base = p0
    elif not self.c1_hd_rise and p0 > self.c1_hd_base + CCP.C1_HOLD_DIAG_RISE:
      self.c1_hd_rise = True
      carlog.warning(f"volvo_c1_hold pressure rise at {held:.2f} s held: p0 {self.c1_hd_base} -> {p0}, brake light "
                     f"{'on' if light else 'off'}, {ecm} (light off = before the pedal's switch or the BCM's own)")
    elif p0 > self.c1_hd_base and not self.c1_hd_rise:
      self.c1_hd_base = min(p0, self.c1_hd_base + 1)  # the hold's slow creep (route 92: 96 -> 139 in 38 s), not a ramp

  def _c1_pa_status(self, CS, request_frames) -> None:
    """C1_PA_STATUS_FILE for the stop-sign 2 s shadow (controlsd, another process): the pull-away window's state and the
    gates only the car side sees (BrakeHold, the camera's own stopping bit and hydraulic flag B, its 0x30 target, `calm`).
    Written on a change and every C1_PA_STATUS_REFRESH_FRAMES while C1_SS2S_FLAG is on; logging only, it changes nothing."""
    CCP = CarControllerParams
    if self.c1_pa_check_frame == self.frame:  # read with the pull-away's own flags
      self.c1_ss2s_on = os.path.exists(CCP.C1_SS2S_FLAG)
    if not self.c1_ss2s_on:
      if self.c1_pas_last is not None:
        self.c1_pas_last = self.c1_pas_frame = None
        self._c1_alert_file(CCP.C1_PA_STATUS_FILE, False)
      return
    if request_frames:
      self.c1_pas_stopbit = all(int(f["Byte_0"]) & 0x08 for f in request_frames)
      self.c1_pas_flag_b = any(f["ACC_BrakeRequest_B"] for f in request_frames)
    window = self.c1_pa_state in ("prep", "release", "drive")
    if self.c1_pa_state != "prep":
      self.c1_pas_prep_t = None
    elif self.c1_pas_prep_t is None:
      self.c1_pas_prep_t = time.monotonic() - (self.frame - self.c1_pa_frame) * DT_CTRL
    calm = self.c1_pa_cam_bad_frame is None or self.frame - self.c1_pa_cam_bad_frame > 2 * CCP.C1_PA_RX_MAX_AGE_FRAMES
    status = {"state": self.c1_pa_state, "window": window, "prep_t": self.c1_pas_prep_t,
              "hold": bool(getattr(CS, "c1_brake_hold", False)), "stopbit": self.c1_pas_stopbit, "flag_b": self.c1_pas_flag_b,
              "calm": calm, "cam_target": bool(getattr(CS, "c1_cam_target", False))}
    if status == self.c1_pas_last and self.frame - self.c1_pas_frame < CCP.C1_PA_STATUS_REFRESH_FRAMES:
      return
    self.c1_pas_last, self.c1_pas_frame = status, self.frame
    try:
      tmp = CCP.C1_PA_STATUS_FILE + ".tmp"
      with open(tmp, "w") as f:
        json.dump({**status, "t": round(time.monotonic(), 3)}, f)
      os.replace(tmp, CCP.C1_PA_STATUS_FILE)  # atomic: the reader never sees half a file
    except OSError:
      pass  # no /dev/shm (a Mac test run)

  @staticmethod
  def _c1_resume_pressed(CS) -> bool:
    # the driver's Resume press (CarState's edge). Not c1_button_frames: those carry only C1_BUTTON_STOCK_SIGNALS, without
    # ACCResumeBtn (route 7f: the pull-away's "Resume ... ago" was never logged)
    return any(be.pressed and be.type == structs.CarState.ButtonEvent.Type.resumeCruise for be in CS.out.buttonEvents)

  @staticmethod
  def _c1_tap_brake_file(on: bool) -> None:
    CarController._c1_alert_file(CarControllerParams.C1_TAP_BRAKE_ALERT_FILE, on)

  @staticmethod
  def _c1_alert_file(path: str, on: bool) -> None:
    """A /dev/shm file selfdrived (another process) shows an alert by: it holds the start in CLOCK_MONOTONIC."""
    try:
      if on:
        with open(path, "w") as f:
          f.write(f"{time.monotonic():.3f}")  # CLOCK_MONOTONIC is system-wide: selfdrived ages it against its own
      else:
        os.remove(path)
    except OSError:
      pass  # already gone, or no /dev/shm (a Mac test run): the carlog still has it

  def _c1_hold_mode(self) -> bool:
    return (CarControllerParams.C1_FULLSTOP_HOLD or self.c1_fs_hold_armed or self.c1_c3_armed or
            (self.c1_tko_scoped and self.c1_tko_standby) or self.c1_cmd_stop)

  def _c1_launch_mark_set(self, on: bool, CS, why: str) -> None:
    """C1_LAUNCH_FILE on/off (selfdrived's stop handoff skips its stall check while it is on)."""
    if on == self.c1_launch_mark:
      return
    self.c1_launch_mark = on
    self.c1_launch_left_frames = 0
    carlog.warning(f"volvo_c1_launch_mark {'start' if on else 'end'} ({why}) at {CS.out.vEgo * 3.6:.1f} km/h")
    self._c1_alert_file(CarControllerParams.C1_LAUNCH_FILE, on)

  def _c1_launch_mark_update(self, CC, CS) -> None:
    """Every frame: the launch mark lasts until the stop the launch left is behind (C1_LAUNCH_FILE)."""
    CCP = CarControllerParams
    if not self.c1_launch_mark:
      return
    since = self.frame - self.c1_fs_frame
    # out of the stop: no stop signal, or the planner out of its stopping/starting state (as _c1_tko_launch's planner_left_stop),
    # for C1_LAUNCH_MARK_LEFT_FRAMES without a break, so a one-frame blip of the same stop can't end it
    left = (not CC.hudControl.stopBraking or
            CC.actuators.longControlState not in (LongCtrlState.stopping, LongCtrlState.starting))
    self.c1_launch_left_frames = self.c1_launch_left_frames + 1 if left else 0
    why = ("the takeover ended" if not self.c1_tko_scoped else "disengaged" if not CC.enabled else
           "speed" if CS.out.vEgo >= CCP.C1_LAUNCH_MARK_END_SPEED else
           "the planner left the stop" if self.c1_launch_left_frames >= CCP.C1_LAUNCH_MARK_LEFT_FRAMES else
           "time" if since > CCP.C1_LAUNCH_MARK_MAX_FRAMES else None)
    if why is not None:
      self._c1_launch_mark_set(False, CS, why)

  def _c1_fs_go(self, stage: int, CS, why: str) -> None:
    carlog.warning(f"volvo_c1_fullstop {self.c1_fs_stage}->{stage} ({why}) at {CS.out.vEgo * 3.6:.1f} km/h")
    if why == "launch":
      # the takeover's Resume took the ECM out of its hold: OP drives off (C1_TKO_LAUNCH_*), still owning ACC, no hold end,
      # no ECM-led exit (the ECM stays engaged, as in a stock hold's Resume)
      self.c1_fs_stage, self.c1_fs_frame = 0, self.frame
      self.c1_op_stop_on = False
      self._c1_alert_file(CarControllerParams.C1_OP_STOP_FILE, False)
      CS.c1_c2_hold, self.c1_c2, self.c1_c2_end = False, False, None
      self.c1_fs_lead_seen = self.c1_fs_lead_stop = False
      self.c1_ob_active = False
      self.c1_cmd_stop = False  # a commanded stop's hold launched: its forced stop must not brake the launch again
      self.c1_tko_launch_frame = self.c1_tko_launch_inc = self.frame
      self.c1_tko_launch_req = CarControllerParams.C1_PA_PREP_REQ
      self.c1_tko_launch_free = False
      self.c1_tko_marker = (self.c1_tko_press_frame is not None and
                            self.frame - self.c1_tko_press_frame <= CarControllerParams.C1_TKO_MARKER_PRESS_FRAMES)
      self.c1_tko_go_frame, self.c1_tko_go_driver = None, False
      self._c1_launch_mark_set(True, CS, "the takeover's launch")
      return
    if stage >= 1:
      self._c1_launch_mark_set(False, CS, "a new stop")  # a re-hold, or the next stop: its stall check is a real one
    if stage in (0, 5) and self.c1_fs_stage >= 2:
      # v40aeb0 latch test: did this hold attempt drive the BCM through BrakeStatus 5 (ACC braking) and latch BrakeHold?
      carlog.warning(f"volvo_c1_latchtest max_BrakeStatus={self.c1_lt_max_bstat} latched={self.c1_lt_latched} "
                     f"camera_standby(c2)={self.c1_c2} takeover={self.c1_tko_armed}")
      self.c1_lt_max_bstat, self.c1_lt_latched = 0, False
    self.c1_fs_stage, self.c1_fs_frame = stage, self.frame
    if bool(stage) != self.c1_op_stop_on:  # OP's own stop, for selfdrived's "Hold the Brake" (C1_OP_STOP_FILE)
      self.c1_op_stop_on = bool(stage)
      self._c1_alert_file(CarControllerParams.C1_OP_STOP_FILE, self.c1_op_stop_on)
    if stage in (0, 1):
      self.c1_fs_lead_seen = self.c1_fs_lead_stop = False
      self.c1_tko_gate_logged = False
    if stage == 3:  # a new standstill: the early ECM hand-back starts over
      self.c1_ec_latch_frame, self.c1_ec_frame, self.c1_ec_done, self.c1_ec_brake_pedal = None, None, False, False
    if (stage == 3 and self._c1_hold_mode()) or (stage == 2 and self.c1_c3_armed):
      CS.c1_c2_hold = True  # from here on ACC counts as active (the camera drops to standby: C2/C3)
    if stage in (0, 5) and self.c1_c2_end is None and getattr(CS, "c1_c2_hold", False):
      if self.c1_c2:
        # the hold ends: engaged a little longer when it fails, so the BRAKE alert shows (not on the gas: the driver goes)
        self.c1_c2_end = self.frame + (CarControllerParams.C1_C2_END_FRAMES if stage == 5 else 0)
      else:
        CS.c1_c2_hold = False  # the camera never went to standby: it is still the camera's ACC
    if stage == 5:
      # before the camera's standby: keep the brakes on and hand over (Cancel and the alert, as the stop handoff); after
      # it OP just lets go (the camera is already off) and the alert shows
      self.c1_c2_failed = self.c1_c2
      self.c1_handoff = not self.c1_c2
    if stage in (0, 5) and self.c1_c2 and self.c1_ecm_engaged and self.c1_ecm_exit_frame is None:
      self.c1_ecm_exit_fast = bool(self.c1_tko_scoped)
      # the camera is in standby but the ECM still has ACC engaged: it must drop ACC before it sees the camera's standby
      # (route 00000060), so OP keeps the active view and presses Cancel until it does (_c1_ecm_exit)
      carlog.warning(f"volvo_c1_ecm_exit start ({why}) at {CS.out.vEgo * 3.6:.1f} km/h: the ECM still has ACC engaged")
      self.c1_ecm_exit_frame = self.frame
    if stage in (0, 5):
      self.c1_c2 = False
      self.c1_cmd_stop = False  # a commanded stop (LKA double-tap) ends here: held out, released, or aborted

  def _c1_fullstop(self, CC, CS, cam_hydraulic: bool) -> None:
    """Phase C stage machine (see C1_OP_FULLSTOP_FLAG). Never drives off: it ends on the gas, the brake pedal or ACC off."""
    CCP = CarControllerParams
    s = self.c1_fs_stage
    v = CS.out.vEgo
    stopped = CS.out.standstill or v < 0.1
    hold = bool(getattr(CS, "c1_brake_hold", False))
    if s in (1, 2, 3, 4):  # v40aeb0 latch test: track the BCM's BrakeStatus and whether the hold latched across the attempt
      self.c1_lt_max_bstat = max(self.c1_lt_max_bstat, int(getattr(CS, "c1_brake_status", 0)))
      self.c1_lt_latched = self.c1_lt_latched or hold
    if self.c1_c2_end is not None and self.frame >= self.c1_c2_end:
      CS.c1_c2_hold, self.c1_c2_end = False, None
    if not CC.longActive or CS.out.gasPressed or CS.out.brakePressed or not (self.c1_fs_armed or self.c1_cmd_stop):
      if s:
        self._c1_fs_go(0, CS, "gas" if CS.out.gasPressed else "brake" if CS.out.brakePressed else "released")
      return
    if s == 0:
      if (self.c1_osb_armed or self.c1_cmd_stop) and self.c1_ob_active and self.c1_ob_stop and self._c1_no_lead(CC) and not cam_hydraulic:
        self._c1_fs_go(1, CS, "cmd-stop approach" if self.c1_cmd_stop else "approach")
      return
    if s in (2, 3, 4) and not self.c1_c2 and self._c1_hold_mode() and not getattr(CS, "c1_cam_acc_active", True):
      self.c1_c2 = True
      carlog.warning(f"volvo_c1_c2 the camera is in standby at {v * 3.6:.1f} km/h, stage {s}: OP holds")
    if s in (1, 2):
      if self.c1_c2 and not CC.hudControl.leadVisible:
        if stopped:
          self._c1_fs_go(3, CS, "standstill")
        return
      if CC.hudControl.leadVisible and not self.c1_fs_lead_seen:
        # a lead never ends the stop (route 77 at 496: a car crossing the intersection, radar only, 0.7 s, dropped the stop
        # to 0 and the handoff cancelled ACC at 8.5 km/h): OP's want is the firmer of the planner's (which brakes for the
        # lead) and the stop's, the handoff needs stage 0, and the camera braking for it still takes the stop over below
        self.c1_fs_lead_seen = True
        carlog.warning(f"volvo_c1_fullstop lead during the stop at {v * 3.6:.1f} km/h: the stop carries on")
      if cam_hydraulic or not self.c1_ob_active:
        self._c1_fs_go(0, CS, "the camera brakes" if cam_hydraulic else "stop gone")
      elif s == 1 and v < CCP.C1_FULLSTOP_BIT_SPEED:
        self._c1_fs_go(2, CS, "stopping")
      elif s == 2 and stopped:
        cam_target = any(int(f["ACCStatusTracking"]) for f in getattr(CS, "c1_fsm0_frames", []))
        if cam_target and getattr(CS, "c1_cam_acc_active", False):
          # the camera has its own target: its stock lead-gated hold is a clean one (its Resume and lead drive-off work),
          # unlike OP's hold, whose Cancel the ECM ignored with a lead there (route 7c at 398.3 s): the standstill is the
          # camera's (cam_owns at a standstill), no OP latch, no early Cancel
          self._c1_fs_go(0, CS, "standstill behind the camera's target: the camera holds")
          return
        hold = self._c1_hold_mode()
        if hold and CC.hudControl.leadVisible:
          # OP's lead only (route 7c at 397.4 s: radar 21 m at a stop sign, the camera without a target): the camera would
          # cancel this stop as one it didn't make, so there's no clean hand-back; OP holds, and with the Cancel's start the
          # driver gets "tap the brake" (_c1_early_cancel), the hand-back the ECM still takes
          self.c1_fs_lead_stop = True
          carlog.warning("volvo_c1_fullstop lead at the standstill (OP's, not the camera's): OP holds, tap the brake from the Cancel")
        self._c1_fs_go(3 if hold else 5, CS, "standstill" if hold else "standstill: hand over")
      return
    if s in (3, 4):
      since = self.frame - self.c1_fs_frame
      if self.c1_tko_go_frame is not None:
        if not self.c1_ecm_hold:
          self._c1_fs_go(0, CS, "launch")
          return
        if self.frame - self.c1_tko_go_frame > CCP.C1_TKO_RELEASE_MAX_FRAMES:
          carlog.warning(f"volvo_c1_tko resume ({'driver' if self.c1_tko_go_driver else 'OP'}): the ECM kept its hold, still held")
          if self.c1_tko_go_driver and self.c1_pg_frame is None:
            # the driver pressed and nothing moved: the "press gas to move" cue, as in a stock hold (_c1_press_gas ends it)
            carlog.warning("volvo_c1_press_gas start: the driver's Resume in the takeover's hold, the ECM kept its hold")
            self.c1_pg_frame = self.frame
            self._c1_alert_file(CCP.C1_PRESS_GAS_ALERT_FILE, True)
          self.c1_tko_go_frame, self.c1_tko_go_driver = None, False
      if v > CCP.C1_FULLSTOP_CREEP:
        self._c1_fs_go(5, CS, "creeping")
      elif s == 3 and hold and since >= CCP.C1_FULLSTOP_FLAG_A_FRAMES:
        self._c1_fs_go(4, CS, "holding")
      elif s == 3 and since >= CCP.C1_FULLSTOP_FLAG_A_FRAMES + CCP.C1_FULLSTOP_HOLD_WAIT_FRAMES:
        self._c1_fs_go(5, CS, "no hold")
      elif s == 4 and not hold:
        self._c1_fs_go(5, CS, "hold lost")
      elif s == 4 and since >= CCP.C1_C2_MAX_FRAMES:
        self._c1_fs_go(5, CS, "held a minute")

  def _c1_longitudinal(self, CC, CS):
    """V40 OP long: drive and coast, stock ACC engaged and keeping all braking (see C1_LONG_ACCEL_MIN).

    One frame for each camera 0x160/0x280 frame, so the camera's cadence and masked copies carry through; volvo_c1.h
    only takes the camera's recent frames with the request, the hydraulic brake flags or the mode and traction replaced.
    OP never sends brake mode or the hydraulic flags. While the camera brakes (brake flags), asks
    for more decel than OP may, or the car is at a standstill (the camera's hold), its frames go out unchanged. The
    camera's brake mode without the flags is engine braking only: OP keeps the request then, and the
    camera's 0x280 (brake mode, no traction) goes out unchanged, since volvo_c1.h passes only that while the camera is in
    brake mode. A stop OP would have to finish while the camera asks to drive is handed to the driver by cancelling
    stock ACC (C1_LONG_HANDOFF_SPEED); until ACC is off OP's frames keep going out, also at a standstill."""
    CCP = CarControllerParams
    if CC.hudControl.leadVisible:
      self.c1_lead_frame = self.frame  # every frame, for _c1_no_lead
    self._c1_cmd_stop_update(CC, CS)  # LKA double-tap commanded stop (arm/cancel/abort), before the braking logic below
    ecm3 = getattr(CS, "c1_ecm3_frames", [])
    if ecm3:
      self.c1_ecm_engaged, self.c1_ecm3_frame = (int(ecm3[-1]["Byte_7"]) & 0x3) == 0x3, self.frame
      self.c1_ecm_hold = bool(int(ecm3[-1]["Byte_0"]) & 0x10)
    elif self.c1_ecm3_frame is None or self.frame - self.c1_ecm3_frame > CCP.C1_ECM3_MAX_AGE_FRAMES:
      self.c1_ecm_engaged = self.c1_ecm_hold = False
    if not self.c1_ecm_hold:
      self.c1_ecm_hold_frame = None
    elif self.c1_ecm_hold_frame is None:
      self.c1_ecm_hold_frame = self.frame
    for light, inverse in getattr(CS, "c1_brake_light_frames", []):
      if light or light == inverse:
        self.c1_tko_light_frame = self.frame
    self._c1_tap_brake(CC, CS)
    self._c1_press_gas(CC, CS)
    self._c1_cam_cancel(CS)
    self._c1_hold_diag(CS)
    request_frames, mode_frames = CS.c1_stock_acc_request_frames, CS.c1_stock_acc_mode_frames
    cam_active = getattr(CS, "c1_cam_acc_active", False)
    pa_sends = self._c1_pullaway(CC, CS, request_frames, mode_frames)
    self._c1_pa_status(CS, request_frames)
    if pa_sends is not None:
      return pa_sends
    # Capture the camera's last clean ACTIVE templates (not braking) while it is engaged, for the takeover hold replay:
    # the brake module latches the hold for real active frames (routes 00000035, 41/42) but not for ones synthesized from
    # the standby frame (routes 45-47 crept). Replaying captured active frames is leomonde's V60 method.
    fsm0_now = getattr(CS, "c1_fsm0_frames", [])
    if fsm0_now:
      self.c1_tko_cam_clean = all(int(f["ACCStatusActive"]) and not int(f["Byte_3_b7_2"]) and not int(f["FCWSomething"])
                                  for f in fsm0_now)
    if cam_active and request_frames and not any(f["ACC_BrakeRequest"] or f["ACC_BrakeRequest_B"] for f in request_frames):
      self.c1_tpl_160 = request_frames[-1]
      if mode_frames and int(mode_frames[-1]["ACC_Mode"]) != 3:
        self.c1_tpl_280 = mode_frames[-1]
    if cam_active and self.c1_tko_cam_clean and not self.c1_tko_standby:
      # the takeover's templates, as volvo_c1.h captures them (volvo_c1_tko_tpl_*): no stopping bit, no hydraulic flags, no
      # standby markers, one per type (the masked copy is every 5th frame)
      for f in request_frames:
        if not (int(f["Byte_0"]) & 0x08 or f["ACC_BrakeRequest"] or f["ACC_BrakeRequest_B"] or int(f["Byte_2_b4_0"]) & 0x02 or
                int(f["Byte_3_b7_3"]) & 0x10):
          self.c1_tpl_160s[int(f["Byte_0"]) & 0x80] = f
          self.c1_tpl_frame = self.frame
      if getattr(CS, "c1_fsm0_frames", None):
        self.c1_tpl_fsm0 = CS.c1_fsm0_frames[-1]  # clean active 0x30 (byte4=0 active vs 0x5c standby) for the hold replay
        for f in CS.c1_fsm0_frames:
          if int(f["ACCStatusActive"]) and not int(f["Byte_3_b7_2"]) and not int(f["FCWSomething"]):
            self.c1_tpl_fsm0s[int(f["Byte_4_b6_0"]) != 0] = f
            self.c1_tpl_fsm0s_frame[int(f["Byte_4_b6_0"]) != 0] = self.frame
    for f in getattr(CS, "c1_fsm5_frames", []):
      if cam_active and not int(f["NEW_SIGNAL_1"]) & 0x04:
        self.c1_tpl_fsm5_b0 = int(f["NEW_SIGNAL_1"])  # the camera's active 0x355 byte 0 (0xCB) for the FSM5 active replay
    live_request_frames, live_mode_frames = request_frames, mode_frames  # the ECM-led exit's (volvo_c1.h checks it on them)
    if self.c1_tko_scoped and CC.longActive and not cam_active:
      # the takeover: the captured active templates instead of the camera's standby frames, one per live frame of the same
      # type so the 50 Hz cadence and the every-5th masked copy carry on (a type never captured: no frame, the panda would
      # refuse it)
      # ACC_MeasuredAccel (the camera's measured-accel feedback) stays live: route 8f held the moving capture's -0.9 m/s^2
      # through a 15 s standstill (volvo_c1.h volvo_c1_tko_measured_live)
      request_frames = [{**self.c1_tpl_160s[int(f["Byte_0"]) & 0x80], "ACC_MeasuredAccel": f["ACC_MeasuredAccel"]}
                        for f in request_frames if int(f["Byte_0"]) & 0x80 in self.c1_tpl_160s]
      mode_frames = [self.c1_tpl_280] * len(mode_frames) if self.c1_tpl_280 is not None else []
    plan = getattr(CC.hudControl, 'planAccel', None)
    self.c1_want = CC.actuators.accel if plan is None else max(CC.actuators.accel, float(plan) - CCP.C1_PLAN_WINDUP_MARGIN)
    if self.c1_cmd_stop:
      self.c1_want = min(self.c1_want, CCP.C1_CMD_STOP_DECEL)  # LKA double-tap: commanded decel to a stop (planner-independent)
    # City Safety: from the camera's collision warning its own frames reach the car untouched (volvo_c1.h refuses OP's
    # 0x160/0x280 and relays meanwhile), so OP sends none and picks up from the camera's request afterwards
    if any(int(f["FCWSomething"]) >> 1 for f in getattr(CS, "c1_fsm0_frames", [])):
      if self.c1_cam_alert_frame is None:
        carlog.warning(f"volvo_c1_cam_alert at {CS.out.vEgo * 3.6:.1f} km/h: the camera's frames go out untouched")
      self.c1_cam_alert_frame = self.frame
    if self.c1_cam_alert_frame is not None:
      if self.frame - self.c1_cam_alert_frame <= CCP.C1_CAM_ALERT_FRAMES:
        self.c1_ob_active = self.c1_long_was_active = self.c1_handoff = False
        if self.c1_fs_stage:
          self._c1_fs_go(0, CS, "the camera's collision warning")
          CS.c1_c2_hold, self.c1_c2_end = False, None
        self.c1_ecm_exit_frame = None
        if self.c1_tko_scoped:
          self._c1_tko_end(CS, "the camera's collision warning")  # volvo_c1.h drops the takeover and its controls
        CS.c1_tko_hold = False
        return []
      self.c1_cam_alert_frame = None
    if request_frames:
      self.c1_cam_accel = float(request_frames[-1]["ACC_AccelRequest"])
    # route 00000026 at 506.6 s: at the engage the camera sent ACC_Mode 3 for 0.3 s, which isn't a LongMode and crashed
    # card. An unknown mode keeps the last known one, and the camera's own frames go out unchanged meanwhile.
    cam_mode_known = True
    if mode_frames:
      raw_mode = int(mode_frames[-1]["ACC_Mode"])
      cam_mode_known = raw_mode in LongMode._value2member_map_
      if cam_mode_known:
        self.c1_cam_mode = LongMode(raw_mode)
    cam_hydraulic = any(f["ACC_BrakeRequest"] or f["ACC_BrakeRequest_B"] for f in request_frames)
    cam_brakes = cam_hydraulic or self.c1_cam_accel < CCP.C1_LONG_ACCEL_MIN
    tko_standby = self.c1_tko_scoped and CC.longActive and not getattr(CS, "c1_cam_acc_active", True)
    if tko_standby:
      # takeover: request_frames are the frozen active template, not the camera's command. Route 92 at 240.3 s: the
      # camera's last active frame asked -1.84 m/s^2 (engine braking), so cam_brakes stayed True for the whole standby,
      # _c1_op_brake_allowed refused OP's stop at 14.3 km/h and the car coasted with the FSM AEB in standby (FCW)
      cam_hydraulic = cam_brakes = False
    if cam_hydraulic:
      self.c1_cam_hydraulic_frame = self.frame
    cam_releasing = (self.c1_cam_hydraulic_frame is not None and
                     self.frame - self.c1_cam_hydraulic_frame <= CCP.C1_CAM_RELEASE_GUARD_FRAMES)
    if (cam_brakes and not cam_hydraulic and not cam_releasing and not self.c1_bt_active and
        self._c1_op_brake_allowed(CC, CS, False)):
      # the camera engine-brakes (or eases out of its braking): OP takes over if it wants clearly more (C1_OP_TAKEOVER_MARGIN)
      want = self.c1_want
      if self.c1_ob_stop and getattr(CC.hudControl, 'stopDecel', 0.) > 0.:
        want = min(want, -max(float(CC.hudControl.stopDecel), CCP.C1_OP_STOP_BRAKE_FLOOR))
      if want < min(self.c1_cam_accel - CCP.C1_OP_TAKEOVER_MARGIN, CCP.C1_OP_BRAKE_ENTER):
        if not self.c1_ob_active:
          carlog.warning(f"volvo_c1_op_brake takes over from the camera at {CS.out.vEgo * 3.6:.1f} km/h, " +
                         f"camera {self.c1_cam_accel:+.2f}, OP {want:+.2f}")
        cam_brakes = False

    # Stop handoff (see C1_LONG_HANDOFF_SPEED): latched until ACC is off, once OP's stop wish has lasted
    # C1_LONG_HANDOFF_PERSIST_FRAMES and the camera hasn't braked for C1_LONG_HANDOFF_CAM_GRACE_FRAMES
    if cam_brakes:
      self.c1_cam_brake_frame = self.frame
    cam_grace = self.c1_cam_brake_frame is not None and self.frame - self.c1_cam_brake_frame < CCP.C1_LONG_HANDOFF_CAM_GRACE_FRAMES
    wish = (CC.enabled and CC.longActive and not CS.out.standstill and
            CCP.C1_LONG_HANDOFF_MIN_SPEED <= CS.out.vEgo < CCP.C1_LONG_HANDOFF_SPEED and
            (self.c1_want < CCP.C1_LONG_HANDOFF_ACCEL or (self.c1_ob_active and self.c1_ob_stop)) and
            self.c1_fs_stage == 0 and
            not cam_brakes and not cam_grace and self.c1_cam_accel > 0.)
    self.c1_handoff_wish_frames = self.c1_handoff_wish_frames + 1 if wish else 0
    if not CC.enabled:
      self.c1_handoff = self.c1_handoff_gave_up = False
    elif self.c1_handoff_wish_frames >= CCP.C1_LONG_HANDOFF_PERSIST_FRAMES and not self.c1_handoff_gave_up:
      if not self.c1_handoff:
        carlog.warning(f"volvo_c1_handoff at {CS.out.vEgo * 3.6:.1f} km/h, OP {CC.actuators.accel:+.2f}, camera {self.c1_cam_accel:+.2f}")
      self.c1_handoff = True
    if self.c1_handoff and self.c1_handoff_frame is not None and self.frame - self.c1_handoff_frame >= CCP.C1_LONG_HANDOFF_MAX_FRAMES:
      carlog.warning("volvo_c1_handoff gave up: stock ACC still on after the cancels")
      self.c1_handoff, self.c1_handoff_gave_up = False, True
    cam_owns = cam_brakes or not cam_mode_known or (CS.out.standstill and not self.c1_handoff)
    if tko_standby:
      cam_owns = False  # takeover: the camera is standby, its frames aren't commands; OP owns the drive
    # a cycle without a camera frame (0x160 is 50 Hz) keeps the last frame's flags, and with them the camera's ownership
    # (C1_DEEPEN_FRAME_GAP); a cycle with frames decides as before
    cam_hydraulic_now = cam_hydraulic or (not request_frames and not tko_standby and self.c1_cam_hydraulic_frame is not None and
                                          self.frame - self.c1_cam_hydraulic_frame <= CCP.C1_DEEPEN_FRAME_GAP)
    self._c1_deepen(CC, CS, cam_hydraulic_now and (cam_owns or not cam_hydraulic) and cam_mode_known and not CS.out.standstill)
    self._c1_fullstop(CC, CS, cam_hydraulic and not tko_standby)  # the standby camera isn't really braking
    self._c1_tko_update(CC, CS, cam_active)
    self._c1_launch_mark_update(CC, CS)
    if self.c1_ecm_exit_frame is not None:
      exit_sends = self._c1_ecm_exit(CS, live_request_frames, live_mode_frames)
      if exit_sends is not None:
        return exit_sends
    if self.c1_fs_stage >= 2:
      cam_owns = False  # OP's stop and hold (also at the standstill, which otherwise is the camera's)
    brake_test = self._c1_brake_test(CC, CS, cam_brakes)
    op_brake_ok = not brake_test and self._c1_op_brake_allowed(CC, CS, cam_brakes)
    # what OP wants: the planner's accel, and for a stop at least the steady decel that stops at the line
    op_want = self.c1_want
    stop_decel = float(getattr(CC.hudControl, 'stopDecel', 0.))
    # for a stop at least C1_OP_STOP_BRAKE_FLOOR until its signal ends, also once the model loses the line close to it
    # (route 00000033 at 115.8 s: stopDecel gone at 11 km/h, the planner at -0.5, OP let go and the car coasted)
    fs_planner = self.c1_fs_stage >= 1 and self.c1_ob_stop and CS.out.vEgo < CCP.C1_FULLSTOP_PLAN_SPEED
    if op_brake_ok and fs_planner:
      op_want = min(op_want, CCP.C1_FULLSTOP_MIN_WANT)  # the model's stop point (C1_FULLSTOP_PLAN_SPEED)
      if CS.out.vEgo < CCP.C1_FULLSTOP_COMMIT_SPEED and stop_decel > 0.:
        op_want = min(op_want, -stop_decel)  # committed to the stop (C1_FULLSTOP_COMMIT_SPEED)
    elif op_brake_ok and self.c1_ob_stop:
      op_want = min(op_want, -max(stop_decel, CCP.C1_OP_STOP_BRAKE_FLOOR))
    # a stopped lead: at least the steady decel to the FSM's approach speed, while the plan agrees
    lead_decel = float(getattr(CC.hudControl, 'stoppedLeadDecel', 0.))
    stopped_lead = op_brake_ok and not self.c1_ob_stop and lead_decel > 0. and self.c1_want < CCP.C1_STOPPED_LEAD_PLAN
    if stopped_lead:
      op_want = min(op_want, -lead_decel)
    # a stop on its own starts late enough to reach the line: once stopDecel reaches C1_OP_STOP_ONSET_DECEL; lead braking or
    # a commanded stop at once. Never on c1_want: while the stop waits OP doesn't brake, so the long controller winds
    # actuators.accel up against the plan and opened the onset on its own (route 8c at 41.4 s: -1.31 at stopDecel 1.08, 95 m
    # from the line at 42 km/h; 88 at 327 s and 89 at 132 s too, stopDecel 0.95 / 0.53). The onset counts the stop
    # C1_OP_STOP_ONSET_EXTRA_M nearer (_c1_onset_decel); the braking itself keeps stopDecel
    stop_only = self.c1_ob_stop and not self.c1_cmd_stop and not self._c1_lead_braking(CC)
    onset_decel = self._c1_onset_decel(stop_decel, CS.out.vEgo)
    onset_ok = not stop_only or onset_decel >= CCP.C1_OP_STOP_ONSET_DECEL
    want_start = op_brake_ok and op_want < CCP.C1_OP_BRAKE_ENTER and not self.c1_ob_active
    if want_start and not onset_ok and not self.c1_ob_onset_wait:
      carlog.warning(f"volvo_c1_op_brake stop onset waits at {CS.out.vEgo * 3.6:.1f} km/h, stop decel {stop_decel:.2f}, " +
                     f"onset {onset_decel:.2f}")
    self.c1_ob_onset_wait = want_start and not onset_ok
    if want_start and onset_ok:
      self.c1_ob_active, self.c1_ob_release, self.c1_ob_pressure, self.c1_ob_deep = True, False, False, False
      reason = "stop" if CC.hudControl.stopBraking and not self._c1_lead_braking(CC) else "lead"
      carlog.warning(f"volvo_c1_op_brake start at {CS.out.vEgo * 3.6:.1f} km/h, planner {self.c1_want:+.2f}, {reason}, " +
                     f"stop decel {stop_decel:.2f}, onset {onset_decel:.2f}")
    if brake_test or not CC.longActive:
      self.c1_ob_active = False

    # easing in ahead of OP's braking behind a lead: allowed as OP braking is, but not braking yet
    ahead = float(getattr(CC.hudControl, 'planAccelAhead', 0.))
    lead_ok = op_brake_ok and not self.c1_ob_stop and not cam_brakes
    allowed = lead_ok and not self.c1_ob_active
    if not self.c1_lead_ease:
      ease_in = allowed and ahead < CCP.C1_EASE_IN_FROM and self.c1_want < 0.1
      if ease_in:
        self.c1_ease_in_frame = self.frame
        self.c1_ease_in_clear = 0
        carlog.warning(f"volvo_c1_ease_in at {CS.out.vEgo * 3.6:.1f} km/h, plan {self.c1_want:+.2f}, ahead {ahead:+.2f}")
    else:
      self.c1_ease_in_clear = self.c1_ease_in_clear + 1 if ahead > CCP.C1_EASE_IN_EXIT else 0
      held = self.frame - self.c1_ease_in_frame < CCP.C1_EASE_IN_MIN_FRAMES
      ease_in = allowed and (held or self.c1_ease_in_clear < CCP.C1_EASE_IN_CLEAR_FRAMES)
    self.c1_lead_ease = ease_in
    self.c1_ease_in = ease_in
    # easing in ahead of a mapped traffic light (C1_SIGNAL_EASE_M)
    signal_m = float(getattr(CC.hudControl, 'signalAhead', 0.))
    signal_ok = (self.c1_osb_armed and CC.longActive and not CS.out.gasPressed and not CS.out.brakePressed and
                 not cam_brakes and not brake_test and not self.c1_ob_active and not CC.hudControl.leadVisible and
                 CS.out.vEgo >= CCP.C1_OP_STOP_BRAKE_MIN_SPEED and 0. < signal_m <= CCP.C1_SIGNAL_EASE_M)
    if not self.c1_signal_ease:
      signal_ease = signal_ok and ahead < CCP.C1_SIGNAL_EASE_FROM and self.c1_want < 0.1
      if signal_ease:
        self.c1_signal_ease_frame = self.frame
        carlog.warning(f"volvo_c1_signal_ease_in at {CS.out.vEgo * 3.6:.1f} km/h, light {signal_m:.0f} m, ahead {ahead:+.2f}")
    else:
      held = self.frame - self.c1_signal_ease_frame < CCP.C1_EASE_IN_MIN_FRAMES
      signal_ease = signal_ok and (held or ahead < CCP.C1_SIGNAL_EASE_EXIT)
    self.c1_signal_ease = signal_ease
    self.c1_ease_in = self.c1_ease_in or signal_ease

    if not CC.longActive:
      self.c1_long_was_active = False
      if not CC.enabled:
        return []  # the panda forwards the camera's frames itself
      # Engaged without long (an override): the panda may already block the camera's frames, so they go out unchanged.
      # It only takes them while it blocks, so the car never gets both.
      cam_owns = True
    else:
      if cam_owns or not self.c1_long_was_active:
        # hand back from (or start at) the camera's request, so OP's ramps from where the car is. The camera's brake
        # mode carries on as OP's only with its hydraulic flags; without them it was engine braking, so OP coasts.
        self.c1_accel = self.c1_cam_accel
        self.c1_long_mode = LongMode.COAST if self.c1_cam_mode == LongMode.BRAKE and not cam_hydraulic else self.c1_cam_mode
      self.c1_long_was_active = True

    launch = self._c1_tko_launch(CC, CS)
    if not cam_owns and launch is not None:
      # the takeover's launch (C1_TKO_LAUNCH_*): drive mode at the ramp's request, no hydraulic flags
      self.c1_accel, self.c1_long_mode = launch, LongMode.DRIVE
    elif not cam_owns and brake_test:
      # request from the brake table for the target, eased off while the car brakes harder than the target, ramped in
      # at C1_BRAKE_TEST_RAMP the way the camera does (out of braking it may rise at the normal jerk limit)
      target = self.c1_bt_accel
      request = self._c1_brake_request(target, CS.out.aEgo)
      self.c1_accel = min(max(request, self.c1_accel - self._c1_brake_ramp() * DT_CTRL), self.c1_accel + CCP.C1_LONG_JERK_DOWN * DT_CTRL)
      if not self.c1_bt_pressure_logged and getattr(CS, "c1_brake_pressure", 0) > CCP.C1_BRAKE_TEST_PRESSURE_SEEN:
        self.c1_bt_pressure_logged = True
        carlog.warning(f"volvo_c1_brake_test pressure after {(self.frame - self.c1_bt_start) * DT_CTRL:.2f}s, request {self.c1_accel:+.2f}")
      # overshoot limiter: drop the flags while the car brakes much harder than asked
      released = self._c1_brake_release(target, CS.out.aEgo, self.c1_bt_release)
      if released and not self.c1_bt_release:
        carlog.warning(f"volvo_c1_brake_test overshoot release at {CS.out.aEgo:+.2f} m/s^2")
      self.c1_bt_release = released
      self.c1_long_mode = LongMode.BRAKE if self.c1_accel < 0. else LongMode.COAST
    elif not cam_owns and self.c1_ob_active:
      # step 2b/2c: the planner's braking, never deeper than C1_OP_BRAKE_ACCEL_MIN actual; back to coasting once the need
      # ends or a condition fails, ramping up at the normal jerk limit, then the normal path takes over
      braking = op_brake_ok and (op_want < CCP.C1_OP_BRAKE_EXIT or fs_planner)
      deep = (self.c1_want < CCP.C1_OP_BRAKE_DEEP_MIN or (self.c1_ob_stop and stop_decel > CCP.C1_OP_STOP_DEEP_FROM) or
              (stopped_lead and lead_decel > CCP.C1_OP_STOP_DEEP_FROM))
      if braking and deep and not self.c1_ob_deep:
        self.c1_ob_deep = True
        carlog.warning(f"volvo_c1_op_brake deep at {CS.out.vEgo * 3.6:.1f} km/h, planner {self.c1_want:+.2f}, " +
                       f"stop decel {stop_decel:.2f}")
      floor = CCP.C1_OP_BRAKE_DEEP_MIN if self.c1_ob_deep else CCP.C1_OP_BRAKE_ACCEL_MIN
      target = max(op_want, floor) if braking else CCP.C1_LONG_ACCEL_MIN
      self.c1_ob_pressure |= getattr(CS, "c1_brake_pressure", 0) > CCP.C1_BRAKE_TEST_PRESSURE_SEEN
      onset = braking and not self.c1_ob_pressure
      if braking:
        # onset: the table's request, not eased while engine braking already slows the car as much, so brake mode and
        # the brake module's 1.3-2.4 s build-up start at once (route 0000002e: eased, OP coasted 0.2-1.8 s first)
        goal = (float(np.interp(target, CCP.C1_BRAKE_ACCEL_BP, CCP.C1_BRAKE_REQUEST_V)) if onset else
                self._c1_brake_request(target, CS.out.aEgo))
        released = self._c1_brake_release(target, CS.out.aEgo, self.c1_ob_release, CCP.C1_OP_BRAKE_OVERSHOOT)
        if self.c1_fs_stage >= 1:
          # a full stop never lets go: the brake module ignored the re-apply after a release (route 0000003f at 161.7 s
          # and 240 s, 10-12 km/h: no pressure again, the car crawled at 8.5 km/h); the request eases instead
          released = False
          # ... but never past C1_FULLSTOP_REQUEST_MAX: route 7c at 304.1 s the ease reached +0.08, brake mode and the
          # flags went all the same, and the module ignored their return (13-9 km/h coasting to the line)
          goal = min(goal, CCP.C1_FULLSTOP_REQUEST_MAX)
          if not self.c1_ob_deep and self.c1_want > CCP.C1_FULLSTOP_REQUEST_MIN:
            # the stop's own request no deeper than C1_FULLSTOP_REQUEST_MIN: route 7c at 392-397 s -1.6 built the
            # pressure ~35/s to -3.3 m/s^2, 25 m short. The planner wanting more (a lead) or a deep stop still gets it
            goal = max(goal, CCP.C1_FULLSTOP_REQUEST_MIN)
        if released and not self.c1_ob_release:
          carlog.warning(f"volvo_c1_op_brake overshoot release at {CS.out.aEgo:+.2f} m/s^2, target {target:+.2f}")
        self.c1_ob_release = released
      else:
        goal = target
        self.c1_ob_release = False
      self.c1_accel = min(max(goal, self.c1_accel - self._c1_brake_ramp() * DT_CTRL), self.c1_accel + CCP.C1_LONG_JERK_UP * DT_CTRL)
      self.c1_long_mode = c1_next_long_mode(self.c1_long_mode, self.c1_accel)
      if onset and self.c1_accel < 0.:
        self.c1_long_mode = LongMode.BRAKE  # brake mode from the first frame, as in the LKA brake tests
      if not braking and self.c1_accel >= CCP.C1_LONG_ACCEL_MIN:
        self.c1_ob_active = False
        self.c1_long_mode = LongMode.COAST if self.c1_long_mode == LongMode.BRAKE else self.c1_long_mode
        carlog.warning(f"volvo_c1_op_brake end at {CS.out.vEgo * 3.6:.1f} km/h")
    elif not cam_owns:
      accel = min(max(CC.actuators.accel, CCP.C1_LONG_ACCEL_MIN), CCP.C1_LONG_ACCEL_MAX)
      if self.c1_ease_in:
        accel = CCP.C1_LONG_ACCEL_MIN
      if CCP.C1_LONG_CAMERA_CAP and not tko_standby:  # in the takeover the camera's request is a frozen template's
        accel = min(accel, max(self.c1_cam_accel, CCP.C1_LONG_ACCEL_MIN))
      # ramp from the last request, within OP's range: after the camera's braking that is OP's floor
      last = min(max(self.c1_accel, CCP.C1_LONG_ACCEL_MIN), CCP.C1_LONG_ACCEL_MAX)
      accel = min(max(accel, last - CCP.C1_LONG_JERK_DOWN * DT_CTRL), last + CCP.C1_LONG_JERK_UP * DT_CTRL)
      self.c1_accel = accel
      mode = c1_next_long_mode(self.c1_long_mode, accel)
      self.c1_long_mode = LongMode.COAST if mode == LongMode.BRAKE else mode
      if self.c1_ease_in and accel < 0.:
        self.c1_long_mode = LongMode.BRAKE  # engine braking in brake mode, without the hydraulic flags

    test_flags = brake_test and not self.c1_bt_release
    op_flags = self.c1_ob_active and not self.c1_ob_release and not cam_releasing
    self.c1_bt_flags = (test_flags or op_flags) and not cam_owns and self.c1_long_mode == LongMode.BRAKE and self.c1_accel < 0.
    sends = []
    if (self.c1_fs_stage == 5 and self.c1_c2_failed) or self.c1_c2_end is not None:
      return []  # the hold ended after the camera's standby: the panda has dropped the controls
    if self.c1_fs_stage >= 2 and CC.longActive:
      # Phase C: the camera's own stop-and-hold sequence (C1_OP_FULLSTOP_FLAG), with the 0x1B0 relay as OP's braking
      s, since = self.c1_fs_stage, self.frame - self.c1_fs_frame
      if self._c1_c3_mode():
        # C3 (every standby hold: the C3 flag, the AEB-on hold, the LKA double-tap commanded stop): the camera sees the
        # ECM's ACC state off from OP's stopping frames on, so the FSM takes the stop as the driver's and doesn't fault
        sends += self._c1_c3_frames(CS)
        self.c1_c3_frame = self.frame
      elif (s == 3 and CCP.C1_FULLSTOP_HOLD and getattr(CS, "c1_cam_acc_active", False) and
            since < CCP.C1_C2_CANCEL_FRAMES):
        # C2: the car's own button frames pressed Cancel, to the camera only, so it goes to standby
        sends += [create_c1_cancel(self.packer, f, bus=2) for f in getattr(CS, "c1_button_frames", [])]
      # Creep clamp (routes 59/5a): while not yet latched and still rolling, brake firmly to a true 0 so the brake module
      # gets a clean standstill to latch (the automatic's idle creep balanced the gentle -0.4/0 and the car hung/crept).
      # flag A stays on with it so the panda accepts the sub-zero request (op_brake == op_brake_b); below the release speed
      # OP eases to the normal hold sequence (request 0, flag A off).
      clamp = (s in (2, 3, 4) and not self.c1_no_clamp and not bool(getattr(CS, "c1_brake_hold", False)) and
               CS.out.vEgo > CCP.C1_FULLSTOP_CLAMP_RELEASE)
      accel = CCP.C1_FULLSTOP_CLAMP_ACCEL if clamp else {2: CCP.C1_FULLSTOP_STOP_ACCEL, 4: CCP.C1_FULLSTOP_HOLD_ACCEL,
                                                          5: CCP.C1_FULLSTOP_FALLBACK_ACCEL}.get(s, 0.)
      flag_a = clamp or s in (2, 5) or (s == 3 and since < CCP.C1_FULLSTOP_FLAG_A_FRAMES)
      self.c1_accel, self.c1_long_mode, self.c1_bt_flags = accel, LongMode.BRAKE, True
      self.c1_bt_relay_until = self.frame + CCP.C1_BRAKE_TEST_RELAY_TAIL_FRAMES
      sends += [create_c1_fullstop_request(self.packer, f, accel, flag_a, True) for f in request_frames]
      sends += [create_c1_acc_mode(self.packer, f, accel, LongMode.BRAKE, 0.) for f in mode_frames]
      # FSM3 cancel mask (routes 5e/5f/60): the camera's own cancel marker (0x270 byte 6 bit 0) never reaches the ECM in the
      # stop or hold; after the stopping frames above, which open the panda's window
      sends += [create_c1_fsm3_clean(self.packer, f) for f in getattr(CS, "c1_fsm3_frames", [])]
      # FSM5 active replay (routes 5e/5f/60/65): nor does the camera's "ACC on, not engaged" 0x355 while the ECM is engaged
      sends += self._c1_fsm5_active(CS)
      request_frames = mode_frames = []
      if self.c1_c2 or s in (3, 4):
        # Assert ACC active from the standstill on, BEFORE the camera faults ~90 ms after the stop (route 00000051: the
        # hold latched then released the instant the camera went 0x8e->0x8a). Sending it now blocks the camera's 0x30 at
        # the panda so the brake module never sees ACC drop and keeps the latch. volvo_c1.h allows this at a validated
        # full-stop standstill. The 0x1B0 relay now keeps going through the hold (create_c1_brake_relay masks the hold flag),
        # so the camera never sees "ACC off (C3) but the brake module holding" and faults (route 00000057/5a). It used to be
        # cut at c2, which exposed the car's real 0x1B0 (BrakeHold=1) to the camera.
        # Replay the captured clean ACTIVE 0x30 (route 00000057: the frame built from the live standby frame carried
        # byte4=0x5c and the BCM let go the moment the camera dropped out; the active one is byte4=0). Cadence off the
        # live frames; fall back to the live frame only if nothing was captured.
        sends += [create_c1_fsm0_hold(self.packer, f) for f in self._c1_fsm0_hold_src(CS)]
      self._c1_early_cancel(CS, sends)
    for frame in request_frames:
      if cam_owns:
        cam_request = float(frame["ACC_AccelRequest"])
        cam_flags = bool(frame["ACC_BrakeRequest"] or frame["ACC_BrakeRequest_B"])
        if self.c1_deepen_req is not None and cam_flags and self.c1_deepen_req < cam_request:
          cam_request = self.c1_deepen_req  # stage B: the camera's frame and flags, OP's deeper request
        sends.append(create_c1_acc_request(self.packer, frame, cam_request))
      else:
        brake = self.c1_bt_flags
        if (self.c1_tko_marker and launch is not None and not brake and self.c1_accel > 0. and
            self.frame - self.c1_tko_launch_frame < CCP.C1_TKO_MARKER_FRAMES):
          # the launch's Resume marker (byte 0 bit 5), as the active camera sets it at a Resume (handoff 0.39)
          frame = {**frame, "Byte_0": int(frame["Byte_0"]) | 0x20}
        sends.append(create_c1_acc_request(self.packer, frame, self.c1_accel, brake))
        if brake:
          # relay the car's 0x1B0 to the camera from OP's first braking frame on, as volvo_c1.h allows
          self.c1_bt_relay_until = self.frame + CCP.C1_BRAKE_TEST_RELAY_TAIL_FRAMES
    for frame in mode_frames:
      # the camera's engine-braking frames go out as they are, except while OP brakes hydraulically: then OP's brake frame
      # with its target speed (volvo_c1.h allows it while the camera itself isn't braking hydraulically). Not the takeover's
      # template: its brake mode is the camera's last engine braking before standby (route 93: 400000000025dc00), not a
      # command, so passing it unchanged sent the launch and OP's long in brake mode with no traction and the ECM re-held
      # (handoff 0.39); volvo_c1_tko_mode_ok takes OP's mode and traction on it
      cam_frame = cam_owns or (int(frame["ACC_Mode"]) == LongMode.BRAKE and not self.c1_bt_flags and not tko_standby)
      # the speed the braking aims for: the test's end speed, never more than C1_BRAKE_TARGET_DROP below the current
      # speed (the panda's floor); for the planner C1_BRAKE_TARGET_DROP below the current speed
      target = CS.out.vEgo - CCP.C1_BRAKE_TARGET_DROP
      if brake_test:
        target = max(self.c1_bt_v0 - self.c1_bt_drop, target)
      target_kph = target * 3.6 if self.c1_bt_flags else None
      sends.append(create_c1_acc_mode(self.packer, frame) if cam_frame else
                   create_c1_acc_mode(self.packer, frame, self.c1_accel, self.c1_long_mode, target_kph))
    self._c1_flag_lag(CS)
    if self.frame <= self.c1_bt_relay_until:
      # the 0x1B0 relay keeps going through the hold so create_c1_brake_relay masks the brake module's hold from the camera;
      # the 0x30 relay stops at the camera's standby (c2) - the fsm0_hold (above) owns 0x30 to the car from there on
      for frame in getattr(CS, "c1_brake_msg_frames", []):
        sends.append(create_c1_brake_relay(self.packer, frame))
      if not self.c1_c2:
        for frame in getattr(CS, "c1_fsm0_frames", []):
          sends.append(create_c1_fsm0_relay(self.packer, frame, self.c1_bt_flags))
    if self.c1_handoff:
      # every cycle while latched (at most C1_LONG_HANDOFF_MAX_FRAMES), so the camera's relay stays within its window
      if self.c1_handoff_frame is None:
        self.c1_handoff_frame = self.frame
      self._c1_cancel(CS, sends)
    if not self.c1_handoff:
      self.c1_handoff_frame = None
    if self.c1_tko_scoped and self.c1_tko_armed and CC.enabled and CC.longActive:
      sends = self._c1_takeover(CC, CS, sends)
    else:
      CS.c1_tko_hold = False
    return sends

  def _c1_pa_observe(self, CS, request_frames) -> None:
    """The pull-away's view of the bus, kept every frame: what volvo_c1.h tracks for its window (VOLVO_C1_PA_*)."""
    for light, inverse in getattr(CS, "c1_brake_light_frames", []):
      self.c1_pa_light_rx = self.frame
      if light or light == inverse:
        self.c1_pa_light_frame = self.frame
    fsm0 = getattr(CS, "c1_fsm0_frames", [])
    if fsm0:
      self.c1_pa_fsm0_rx = self.frame
      # byte 3 = Byte_3_b7_2 (bits 7-2) and FCWSomething's top two bits (bits 1-0: the collision warning)
      self.c1_pa_cam_clean = all(int(f["ACCStatusActive"]) and not int(f["Byte_3_b7_2"]) and not int(f["FCWSomething"]) >> 1
                                 for f in fsm0)
    if request_frames:
      self.c1_pa_req_rx = self.frame
    if (any(f["ACC_BrakeRequest"] or f["ACC_BrakeRequest_B"] or int(f["Byte_2_b4_0"]) & 0x02 or int(f["Byte_3_b7_3"]) & 0x10
            for f in request_frames) or any(int(f["Byte_6"]) & 0x01 for f in getattr(CS, "c1_fsm3_frames", []))):
      self.c1_pa_cam_bad_frame = self.frame
    ecm3 = getattr(CS, "c1_ecm3_frames", [])
    if ecm3:
      self.c1_pa_ecm_rx = self.frame
      self.c1_pa_ecm_hold = bool(int(ecm3[-1]["Byte_0"]) & 0x10)
    hold = bool(getattr(CS, "c1_brake_hold", False))
    if not hold:
      self.c1_pa_hold_frame = None
    elif self.c1_pa_hold_frame is None:
      self.c1_pa_hold_frame = self.frame
    if self._c1_resume_pressed(CS):
      self.c1_pa_resume_frame = self.frame

  def _c1_pa_fresh(self, rx) -> bool:
    return rx is not None and self.frame - rx <= CarControllerParams.C1_PA_RX_MAX_AGE_FRAMES

  def _c1_pa_abort(self, CC, CS, request_frames, camera=True) -> str | None:
    """The first of volvo_c1.h's window aborts that holds now (VOLVO_C1_PA_*), or None. Without camera, not the camera's
    hydraulic flags/markers/cancel (in the stock hold the camera keeps flag B ~2 s, route 70 at 693.6-695.8)."""
    CCP = CarControllerParams
    light = (not self._c1_pa_fresh(self.c1_pa_light_rx) or
             (self.c1_pa_light_frame is not None and self.frame - self.c1_pa_light_frame <= CCP.C1_PA_BRAKE_LIGHT_FRAMES))
    return ("disengaged" if not (CC.enabled and CC.longActive) else
            "gas" if CS.out.gasPressed else
            "brake" if CS.out.brakePressed else
            "brake light" if light else
            "the camera left ACC" if not (self._c1_pa_fresh(self.c1_pa_fsm0_rx) and self.c1_pa_cam_clean) else
            "the camera brakes or cancels" if camera and self.c1_pa_cam_bad_frame == self.frame else
            "no camera 0x160" if not self._c1_pa_fresh(self.c1_pa_req_rx) else
            "the ECM dropped ACC" if not (self._c1_pa_fresh(self.c1_pa_ecm_rx) and self.c1_ecm_engaged) else
            "toggle off" if not self.c1_pa_armed else None)

  def _c1_pa_go(self, state: str, CS, why: str = "") -> None:
    since = (self.frame - self.c1_pa_frame) * DT_CTRL
    resume = "" if self.c1_pa_resume_frame is None else f", Resume {(self.frame - self.c1_pa_resume_frame) * DT_CTRL:.2f} s ago"
    carlog.warning(f"volvo_c1_pullaway {self.c1_pa_state}->{state}{f' ({why})' if why else ''} after {since:.2f} s at "
                   f"{CS.out.vEgo * 3.6:.1f} km/h, stage {self.c1_pa_cap} km/h, request {self.c1_pa_req:+d}{resume}")
    if state == "done":
      carlog.warning(f"volvo_c1_pullaway end ({why}): v max {self.c1_pa_v_max * 3.6:.1f} km/h, peak request {self.c1_pa_req_peak:+d}")
      self.c1_pa_quiet_until = self.frame + CarControllerParams.C1_PA_QUIET_FRAMES
      self.c1_pa_spoof_on = self.c1_pa_spoof_wait = False
      self.c1_long_was_active = False  # OP long picks up from the camera's request afterwards
    self.c1_pa_state, self.c1_pa_frame = state, self.frame

  def _c1_pullaway(self, CC, CS, request_frames, mode_frames) -> list | None:
    """Pull-away (C1_OP_PULLAWAY_FLAG, v40_pullaway_spec.md §3): in a camera-led stock hold with no lead (the camera's 0x160
    stopping bit set) OP sends the camera's 0x160 with that bit cleared and +5 counts (prep); the driver's Resume takes the
    ECM out of its hold (release); once the BCM drops BrakeHold OP ramps the request towards the planner's and sends 0x280
    drive mode (drive), within the stage's speed cap. It mirrors every abort of volvo_c1.h's window, each limit a little
    inside the panda's. The frames to send while the window (or the quiet after it) lasts, None otherwise."""
    CCP = CarControllerParams
    if not self.c1_pa_capable:
      return None
    if self.c1_pa_check_frame is None or self.frame - self.c1_pa_check_frame >= CCP.C1_BRAKE_TEST_FLAG_CHECK_FRAMES:
      self.c1_pa_armed, self.c1_pa_stage = self._c1_pullaway_flag()
      self.c1_pa_spoof_sel = self._c1_pa_spoof_flag()
      self.c1_green_armed = self._c1_on(CCP.C1_GREEN_RESUME_FLAG)
      self.c1_pa_check_frame = self.frame
    self._c1_pa_observe(CS, request_frames)
    v_kph = CS.out.vEgo * 3.6
    state = self.c1_pa_state
    if state == "done" and v_kph >= CCP.C1_PA_REARM_KPH:
      self.c1_pa_state = state = "idle"
    if state in ("idle", "done"):
      if self.frame < self.c1_pa_quiet_until:
        return []
      stopping = bool(request_frames) and all(int(f["Byte_0"]) & 0x08 for f in request_frames)
      calm = self.c1_pa_cam_bad_frame is None or self.frame - self.c1_pa_cam_bad_frame > 2 * CCP.C1_PA_RX_MAX_AGE_FRAMES
      held = self.c1_pa_hold_frame is not None and self.frame - self.c1_pa_hold_frame >= CCP.C1_PA_HOLD_MIN_FRAMES
      # only a camera-led stock hold: never OP's own stop, hold or exit, the takeover or a collision warning
      own = (self.c1_fs_stage or self.c1_c2 or self.c1_ecm_exit_frame is not None or self.c1_handoff or self.c1_cmd_stop or
             self.c1_tko_armed or getattr(CS, "c1_c2_hold", False) or getattr(CS, "c1_tko_hold", False) or
             self.c1_cam_alert_frame is not None)
      if (state != "idle" or not self.c1_pa_armed or own or not stopping or not CS.out.standstill or self.c1_pa_hold_frame is None or
          not self.c1_pa_ecm_hold or self._c1_pa_abort(CC, CS, request_frames, camera=False) is not None):
        return None
      gap = self.c1_pa_stopbit_frame is None or self.frame - self.c1_pa_stopbit_frame >= CCP.C1_PA_STOPBIT_GAP_FRAMES
      if not (calm and held and gap):
        return []  # a hold the window may open in: the camera's own frames reach the car (C1_PA_STOPBIT_GAP_FRAMES)
      if self._c1_pa_abort(CC, CS, request_frames) is not None:
        return []
      self.c1_pa_cap, self.c1_pa_req, self.c1_pa_v_max, self.c1_pa_req_peak = self.c1_pa_stage, CCP.C1_PA_PREP_REQ, 0., CCP.C1_PA_PREP_REQ
      self.c1_pa_resume_frame = self.c1_pa_prep_tx_frame = None
      self.c1_pa_spoof, self.c1_pa_spoof_on, self.c1_pa_spoof_wait = self.c1_pa_spoof_sel, False, False
      self._c1_pa_go("prep", CS, f"hold latched {(self.frame - self.c1_pa_hold_frame) * DT_CTRL:.1f} s, spoof {self.c1_pa_spoof}")
    self.c1_pa_v_max = max(self.c1_pa_v_max, CS.out.vEgo)
    since = self.frame - self.c1_pa_frame
    why = self._c1_pa_abort(CC, CS, request_frames)
    if why is None and self.c1_pa_state == "prep":
      if not CS.out.standstill:
        why = "moving before the release"
      # a clear while still held (the ECM's hold flag up) is a lead flickering in and out of the camera's view, not the
      # camera driving off: route 7b holds 2/3 ended the window that way at 0.0 km/h, and the driver's Resume after the
      # lead left then found no window (the camera, without a target, keeps the car). volvo_c1.h never ended PREP on it
      elif since > CCP.C1_PA_PREP_MAX_FRAMES:
        why = "no Resume"
      elif not self.c1_pa_ecm_hold:
        self._c1_pa_go("release", CS, "the ECM left its hold")
        self.c1_pa_release_frame = self.c1_pa_rolled_frame = self.frame
        self.c1_pa_rolled = 0.
        self.c1_pa_spoof_wait = self.c1_pa_spoof != "off" and self.c1_pa_cap > 0
    if why is None and self.c1_pa_state == "release":
      if not getattr(CS, "c1_brake_hold", False):
        self._c1_pa_go("drive", CS, "the BCM let go")
        self.c1_pa_inc_frame = self.frame
      elif self.frame - self.c1_pa_frame > CCP.C1_PA_RELEASE_MAX_FRAMES:
        why = "no release: the BCM kept its hold"
    # never while the camera has a target (0x30 8f), as volvo_c1.h: one left over from the hold may clear just after the
    # release (route 7a w2: 63 ms), so the spoof waits for that; one that appears once it has started ends it
    cam_target = bool(getattr(CS, "c1_cam_target", False))
    if self.c1_pa_state in ("release", "drive"):
      self.c1_pa_rolled += max(CS.out.vEgo, 0.) * (self.frame - self.c1_pa_rolled_frame) * DT_CTRL
      self.c1_pa_rolled_frame = self.frame
    if why is None and self.c1_pa_spoof_wait and not cam_target:
      self.c1_pa_spoof_wait, self.c1_pa_spoof_on = False, True
    if why is None and (self.c1_pa_spoof_on or self.c1_pa_spoof_wait):
      # the override spoof's own bounds, each inside volvo_c1.h's (its window aborts end it with the window)
      spoof_end = ("the camera cleared its stopping bit" if request_frames and not any(int(f["Byte_0"]) & 0x08 for f in request_frames) else
                   "time" if self.frame - self.c1_pa_release_frame > CCP.C1_PA_SPOOF_MAX_FRAMES else
                   "speed" if v_kph >= CCP.C1_PA_SPOOF_MAX_KPH else
                   "the camera has a target" if self.c1_pa_spoof_on and cam_target else None)
      if spoof_end is not None:
        self.c1_pa_spoof_on = self.c1_pa_spoof_wait = False
        carlog.warning(f"volvo_c1_pullaway spoof {self.c1_pa_spoof} end ({spoof_end}) after "
                       f"{(self.frame - self.c1_pa_release_frame) * DT_CTRL:.2f} s at {v_kph:.1f} km/h, request {self.c1_pa_req:+d}")
    if why is None and self.c1_pa_spoof_wait and cam_target and self.c1_pa_rolled >= CCP.C1_PA_SPOOF_TARGET_MAX_M:
      # route 81 at 282/566 s: a kerb-side parked car kept 8f past the camera's ~0.53 m, no spoof, 0x08 cancel
      why = f"spoof never started: camera target at {CCP.C1_PA_SPOOF_TARGET_MAX_M:.2f} m"
    if why is None and self.c1_pa_state == "drive":
      since = self.frame - self.c1_pa_frame
      step = self.frame - self.c1_pa_inc_frame >= CCP.C1_PA_REQ_STEP_FRAMES
      if request_frames and not any(int(f["Byte_0"]) & 0x08 for f in request_frames):
        why = "the camera cleared its stopping bit (it drives itself)"  # hand it the car: its own 0x160/0x280 from now
      elif self.c1_pa_cap == 0:
        # P1: no drive mode; the request eases to 0 and the window ends while the car only creeps
        if step and self.c1_pa_req > 0:
          self.c1_pa_req, self.c1_pa_inc_frame = self.c1_pa_req - 1, self.frame
        if since >= CCP.C1_PA_P1_FRAMES or v_kph >= CCP.C1_PA_P1_MAX_KPH:
          why = "P1 done"
      else:
        end_kph = self.c1_pa_cap - CCP.C1_PA_TAPER_KPH
        req_max = float(np.interp(v_kph, [0.5 * end_kph, end_kph], [CCP.C1_PA_REQ_MAX, 0.]))
        target = int(min(max(CC.actuators.accel / 0.08 + 1e-6, 0.), req_max))
        braking = (CC.actuators.longControlState not in (LongCtrlState.stopping, LongCtrlState.starting) and
                   CS.out.vEgo > CCP.C1_PA_SPOOF_BRAKE_V and CC.actuators.accel < CCP.C1_PA_SPOOF_BRAKE_ACCEL)
        if self.c1_pa_spoof_on and not braking:
          # while the spoof runs don't wait for the planner's accel to rise, so the car is past the camera's ~4.2 km/h
          # within the spoof's 2 s. Also not through openpilot's stopping/starting states: their accel (-2.0) held the
          # request at 0 for 0.5-1.25 s after the release in route 79 (2 of 6 ran out of time). Holding +5 instead wasn't
          # enough: the car doesn't move at +5 (route 7a: still for 0.8-1.2 s, moving only from +6/+7 once the planner
          # rose; w2 cleared at 1.86 s). So it ramps from the release, unless openpilot sees a lead: then it keeps +5 and
          # waits for the planner. Only a planner braking a moving car in pid drops it
          floor = CCP.C1_PA_PREP_REQ if CC.hudControl.leadVisible else CCP.C1_PA_REQ_MAX
          target = max(target, min(floor, int(req_max)))
        elif self.c1_pa_spoof_wait and not braking:
          target = max(target, min(CCP.C1_PA_PREP_REQ, int(req_max)))  # +5 while it waits for the camera's target to clear
        # the panda times its +1 per 40 ms from the first frame that carried the last increase, so the step counts from
        # there too: timed from the increase itself, OP's next one could go out <40 ms after it (the 20 ms camera frames,
        # route 75 at 390.03/436.32: refused twice -> the panda's 50 ms gap ended the window at 2-3 km/h)
        if target > self.c1_pa_req and step and self.c1_pa_sent_req == self.c1_pa_req:
          self.c1_pa_req += 1
        elif target < self.c1_pa_req:
          self.c1_pa_req = target
        if v_kph >= min(self.c1_pa_cap, CCP.C1_PA_MAX_KPH) or (v_kph >= end_kph and self.c1_pa_req == 0):
          why = "stage cap"
        elif since > CCP.C1_PA_DRIVE_MAX_FRAMES:
          why = "time"
    if why is not None:
      self._c1_pa_go("done", CS, why)
      return []
    self.c1_pa_req_peak = max(self.c1_pa_req_peak, self.c1_pa_req)
    sends = [create_c1_pullaway_request(self.packer, f, self.c1_pa_req) for f in request_frames]
    if request_frames and self.c1_pa_state == "prep" and self.c1_pa_prep_tx_frame is None:
      self.c1_pa_prep_tx_frame = self.frame
    if request_frames:
      if self.c1_pa_state == "drive" and self.c1_pa_req > self.c1_pa_sent_req:
        self.c1_pa_inc_frame = self.frame
      self.c1_pa_sent_req = self.c1_pa_req
    if self.c1_pa_spoof_on:
      name, frames = ("ECM4", CS.c1_ecm4_frames) if self.c1_pa_spoof == "28c" else ("PedalandBrake", CS.c1_pedal_frames)
      sends += [create_c1_pa_spoof(self.packer, name, f, CCP.C1_PA_SPOOF_PEDAL) for f in frames]
    drive = self.c1_pa_state == "drive" and self.c1_pa_cap > 0
    accel = min(self.c1_pa_req, self.c1_pa_sent_req) * 0.08
    sends += [create_c1_acc_mode(self.packer, f, accel, LongMode.DRIVE) if drive else create_c1_acc_mode(self.packer, f)
              for f in mode_frames]
    return sends

  @staticmethod
  def _c1_pa_spoof_flag() -> str:
    """The override spoof's signal from its file: "28c", "55" or "off"; missing = "28c", anything else = "off"."""
    try:
      with open(CarControllerParams.C1_OP_PULLAWAY_SPOOF_FLAG) as f:
        text = f.read().strip().lower()
    except OSError:
      return "28c"
    return text if text in CarControllerParams.C1_PA_SPOOFS else "off"

  @staticmethod
  def _c1_pullaway_flag():
    """(armed, the stage's speed cap): the flag file, at the fixed C1_PA_STAGE (the retired stage files aren't read)."""
    CCP = CarControllerParams
    if not os.path.exists(CCP.C1_OP_PULLAWAY_FLAG):
      return False, 0
    return True, CCP.C1_PA_STAGE

  def _c1_resync(self, CC, CS, can_sends):
    """eucd_p3 / the V60's EUCD_CAM_SET_FRAMES: after the takeover's launch, a Set to the camera only (bus 2) above
    C1_RESYNC_SPEED re-engages its ACC, so the camera (its AEB) and OP long on its frames come back on their own. Up to
    C1_RESYNC_TRIES bursts C1_RESYNC_RETRY_FRAMES apart; volvo_c1.h allows it only while the takeover runs (no pedal)."""
    CCP = CarControllerParams
    if not (self.c1_tko_scoped and self.c1_tko_standby):
      self.c1_resync_set, self.c1_resync_tries, self.c1_resync_last = 0, 0, None
      return
    ready = (self.c1_tko_launch_frame is None and self.c1_fs_stage == 0 and CC.longActive and
             CS.out.vEgo > CCP.C1_RESYNC_SPEED and not CS.out.gasPressed and not CS.out.brakePressed)
    retry = self.c1_resync_last is None or self.frame - self.c1_resync_last >= CCP.C1_RESYNC_RETRY_FRAMES
    if self.c1_resync_set == 0 and ready and retry and self.c1_resync_tries < CCP.C1_RESYNC_TRIES:
      self.c1_resync_set, self.c1_resync_last = CCP.C1_RESYNC_SET_FRAMES, self.frame
      self.c1_resync_tries += 1
      carlog.warning(f"volvo_c1_tko resync Set {self.c1_resync_tries} at {CS.out.vEgo * 3.6:.1f} km/h")
      # the C3 masks drop with the burst's first Set (_c1_takeover queued this frame's before it started): the panda then lets
      # the car's own ECM frames (ff) through, so the camera gets the Set and then the engaged ECM, as at a driver's Set
      can_sends[:] = [m for m in can_sends if not (m[2] == 2 and m[0] in (0x145, 0x2B5, 0x2C5))]
    if self.c1_resync_set > 0 and getattr(CS, "c1_button_frames", None):
      self.c1_resync_set -= 1
      can_sends += [create_c1_set(self.packer, f, bus=2) for f in CS.c1_button_frames]

  def _c1_tko_update(self, CC, CS, cam_active: bool) -> None:
    """The takeover episode's start and end, before the ECM-led exit can return the frame early (its end must reach
    CarState's c1_tko_hold the same frame the panda drops the controls)."""
    CCP = CarControllerParams
    # Scoped entry: only OP's own stop approach below C1_SCOPED_ENTER_SPEED (the camera's AEB stays on above; volvo_c1.h
    # enforces it at 27 km/h). Once the camera is in standby the episode ends only with the resync (the camera back), the
    # driver, the ECM's drop or the takeover's bounds (C1_TKO_TPL_MAX_FRAMES, C1_TKO_MAX_SPEED: the ECM-led exit)
    entry = (self.c1_tko_armed and not self.c1_tko_scoped and CC.longActive and self.c1_fs_stage in (1, 2) and
             CS.out.vEgo < CCP.C1_SCOPED_ENTER_SPEED and self.c1_ecm_engaged and bool(self.c1_tpl_160s))
    cam_target = bool(getattr(CS, "c1_cam_target", False))
    if entry and cam_target:
      # route 9e at 450.66: never cancel the camera while it tracks a car (0x30 8f: the ECM dropped ACC 1.2 s after that
      # Cancel). The stop goes on with the camera active; the takeover starts later if the camera loses its target below
      # C1_SCOPED_ENTER_SPEED. No leadVisible gate here: a vision-only lead with the camera at 8e (route 9a at 115.2 / 192.97)
      # took over and held fine; the 0.5 s no-lead debounce is on the solo stop's start (_c1_no_lead, fullstop 0->1)
      if not self.c1_tko_gate_logged:
        self.c1_tko_gate_logged = True
        carlog.warning(f"volvo_c1_tko_gate waits at {CS.out.vEgo * 3.6:.1f} km/h, stage {self.c1_fs_stage}: " +
                       "the camera tracks a target (0x30 8f)")
      entry = False
    if entry:
      self.c1_tko_scoped = True
      carlog.warning(f"volvo_c1_tko start at {CS.out.vEgo * 3.6:.1f} km/h, stage {self.c1_fs_stage}: the camera cancelled" +
                     (" (the gate had waited)" if self.c1_tko_gate_logged else ""))
    elif self.c1_tko_scoped:
      standby = self.c1_tko_standby
      tpl_old = self.c1_tpl_frame is None or self.frame - self.c1_tpl_frame > CCP.C1_TKO_TPL_MAX_FRAMES
      # A genuine driver brake lights the brake light (0x0F5); OP's own takeover braking only raises 0x1B0 BrakePress0, which
      # trips brakePressed (a ~75-100 pressure threshold, not a switch) as a SIDE-EFFECT once the ECM drops ACC and the accel
      # grace ends (route a5 441.30/499.10: ECM 0x145 b7 ff->fe, then brakePressed 4 ms later, brake light OFF the whole time).
      # So a brakePressed with the light off is not a pedal: attribute it to the real cause (the ECM drop) first, and only call
      # it "brake" when the light confirms a pedal. The end frames are unchanged (brakePressed still ends the takeover either
      # way, via the ECM-drop reason or the trailing brake fallback) - this is a logging accuracy fix only (handoff 0.71.2).
      driver_brake = CS.out.brakePressed and bool(getattr(CS, "c1_brake_light", False))
      why = ("gas" if CS.out.gasPressed else "brake" if driver_brake else "disengaged" if not CC.longActive else
             "resynced: the camera is back" if standby and cam_active else
             "the stop ended before the camera's standby" if not standby and self.c1_fs_stage == 0 and
             CS.out.vEgo > CCP.C1_SCOPED_EXIT_SPEED else
             "the ECM dropped ACC" if not self.c1_ecm_engaged else
             "brake" if CS.out.brakePressed else  # ECM still engaged, no brake light: a bare pressure trip, still end as before
             "no resync by the takeover's top speed" if standby and CS.out.vEgo > CCP.C1_TKO_MAX_SPEED else
             "template age" if standby and tpl_old else None)
      if why is not None:
        if why == "template age" and self.c1_fs_stage in (3, 4):
          self._c1_fs_go(5, CS, "the takeover's template age")  # the hold hands over: BRAKE, the ECM-led exit
        clean = why in ("resynced: the camera is back", "the ECM dropped ACC", "the stop ended before the camera's standby")
        if standby and not clean and self.c1_ecm_engaged and self.c1_ecm_exit_frame is None:
          # the camera is in standby and the ECM still engaged (the gas, the brake, the bounds; volvo_c1.h opens the same
          # window): the ECM must drop ACC before it sees the camera's standby (route 60), moving or not
          carlog.warning(f"volvo_c1_ecm_exit start ({why}) at {CS.out.vEgo * 3.6:.1f} km/h: the ECM still has ACC engaged")
          self.c1_ecm_exit_frame, self.c1_ecm_exit_fast = self.frame, True
        self._c1_tko_end(CS, why)

  def _c1_tko_end(self, CS, why: str) -> None:
    carlog.warning(f"volvo_c1_tko end ({why}) at {CS.out.vEgo * 3.6:.1f} km/h, stage {self.c1_fs_stage}, " +
                   f"resync tries {self.c1_resync_tries}")
    self._c1_launch_mark_set(False, CS, "the takeover ended")
    self.c1_tko_scoped = self.c1_tko_standby = False
    self.c1_tko_go_frame = self.c1_tko_launch_frame = None
    self.c1_tko_go_driver = self.c1_tko_stop_guard = False
    self.c1_tko_marker = self.c1_tko_rehold_cue = False
    CS.c1_tko_hold = False
    self.c1_resync_set, self.c1_resync_tries, self.c1_resync_last = 0, 0, None
    self.c1_tko_cancel_first = self.c1_tko_cancel_frame = None
    self.c1_tko_c3 = False

  def _c1_tko_launch(self, CC, CS) -> float | None:
    """The takeover's launch after OP's Resume (C1_TKO_LAUNCH_*): the request in m/s^2, None once OP's long has the car."""
    CCP = CarControllerParams
    if self.c1_tko_launch_frame is None:
      return None
    since = self.frame - self.c1_tko_launch_frame
    hold = bool(getattr(CS, "c1_brake_hold", False))
    self.c1_tko_launch_free = self.c1_tko_launch_free or not hold
    if CS.out.vEgo < CCP.C1_FULLSTOP_CREEP and (self.c1_ecm_hold or (self.c1_tko_launch_free and hold)):
      # the re-hold (route 93 at 134.46: the ECM back in b9 0.44 s after a1, the BCM holding again 50 ms later, the car never
      # moved): back to the takeover's hold frames at once (stage 3 -> 4, -1 / flag B / stopping bit, as the ECM's b9 wants), so
      # nothing sends +12 into a BCM hold, and the "press gas" cue once the BCM holds (_c1_press_gas)
      carlog.warning(f"volvo_c1_tko launch failed: the ECM re-held after {since * DT_CTRL:.2f} s at {CS.out.vEgo * 3.6:.1f} km/h, " +
                     f"request {self.c1_tko_launch_req:+d}, ECM {'b9' if self.c1_ecm_hold else 'a1'}, BrakeHold {int(hold)}")
      self.c1_tko_launch_frame = None
      self.c1_tko_marker = False
      self.c1_tko_rehold_cue = True
      self._c1_fs_go(3, CS, "re-held")
      return None
    planner_left_stop = CC.actuators.longControlState not in (LongCtrlState.stopping, LongCtrlState.starting)
    braking = planner_left_stop and CS.out.vEgo > CCP.C1_PA_SPOOF_BRAKE_V and CC.actuators.accel < CCP.C1_PA_SPOOF_BRAKE_ACCEL
    # route 95 (107.63 / 157.73): stopBraking stays on for ~1.5 s after the Resume with the planner still stopping (-2.00, the
    # stop line the car is standing at), so "a stop" ended both launches at 1.1-1.2 km/h. Only a stop the planner has left its
    # stopping state for ends the launch; a lead it brakes for (or radar's closing lead) ends it at once, as the driver does
    why = ("speed" if CS.out.vEgo >= CCP.C1_TKO_LAUNCH_END_SPEED else "time" if since > CCP.C1_TKO_LAUNCH_MAX_FRAMES else
           "disengaged" if not CC.longActive or CS.out.gasPressed or CS.out.brakePressed else
           "a lead" if CC.hudControl.leadVisible and CC.hudControl.leadBraking and CS.out.vEgo > CCP.C1_PA_SPOOF_BRAKE_V else
           "the planner brakes" if braking else
           "a stop" if CC.hudControl.stopBraking and planner_left_stop and CS.out.vEgo > CCP.C1_PA_SPOOF_BRAKE_V else None)
    if why is not None:
      carlog.warning(f"volvo_c1_tko launch end ({why}) after {since * DT_CTRL:.2f} s at {CS.out.vEgo * 3.6:.1f} km/h, " +
                     f"request {self.c1_tko_launch_req:+d}")
      self.c1_tko_launch_frame = None
      self.c1_long_was_active = True  # OP's long ramps on from the launch's request
      return None
    if self.c1_tko_launch_req < CCP.C1_PA_REQ_MAX and self.frame - self.c1_tko_launch_inc >= CCP.C1_PA_REQ_STEP_FRAMES:
      self.c1_tko_launch_req += 1
      self.c1_tko_launch_inc = self.frame
    return self.c1_tko_launch_req * 0.08

  def _c1_fsm5_active(self, CS) -> list:
    """FSM5 active replay: one 0x355 per camera frame (its 10 Hz cadence) with the captured active byte 0 and byte 5
    alternating 0x55/0xAA, only while the ECM has ACC engaged; once it drops, the camera's own 0x355 follows as in stock.
    In the ECM's hold (b9) byte 0 carries bit 2 (0xCF), as the active camera's own does from the b9 to the resume (8e 475.66 /
    484.37, route 77)."""
    if not self.c1_ecm_engaged or self.c1_tpl_fsm5_b0 is None:
      return []
    b0 = self.c1_tpl_fsm5_b0 | (0x04 if self.c1_ecm_hold else 0)
    out = []
    for f in getattr(CS, "c1_fsm5_frames", []):
      recent = self.c1_fsm5_frame is not None and self.frame - self.c1_fsm5_frame <= CarControllerParams.C1_FSM5_PARITY_FRAMES
      # continue OP's own alternation; at the start, the other value than the camera's frame the car last saw
      last = self.c1_fsm5_parity if recent else int(f["NEW_SIGNAL_5"])
      self.c1_fsm5_parity = 0xAA if last == 0x55 else 0x55
      self.c1_fsm5_frame = self.frame
      out.append(create_c1_fsm5_active(self.packer, f, b0, self.c1_fsm5_parity))
    return out

  def _c1_tpl_hygiene(self, CS) -> None:
    """The captured active templates belong to this engagement (C1_TPL_MAX_FRAMES). With stock ACC off and no OP hold
    (C2/C3) or ECM-led exit still replaying them, they all go; a 0x30 variant older than the panda's 200 s goes too.
    Run once per frame after _c1_longitudinal: when the camera drops to standby still rolling (stage 2) CarState reports
    ACC off before c1_c2_hold is set, and only the stage machine's c1_c2 = True later that frame keeps the hold's template."""
    if not CS.out.cruiseState.enabled and not self.c1_c2 and self.c1_ecm_exit_frame is None:
      self.c1_tpl_160 = self.c1_tpl_280 = self.c1_tpl_fsm0 = self.c1_tpl_fsm5_b0 = None
      self.c1_tpl_fsm0s, self.c1_tpl_fsm0s_frame = {}, {}
      self.c1_tpl_160s, self.c1_tpl_frame = {}, None
      return
    for k in [k for k, f in self.c1_tpl_fsm0s_frame.items() if self.frame - f > CarControllerParams.C1_TPL_MAX_FRAMES]:
      del self.c1_tpl_fsm0s[k], self.c1_tpl_fsm0s_frame[k]

  def _c1_fsm0_hold_src(self, CS) -> list:
    """The captured clean active 0x30s for the hold, one per live frame (the camera's cadence), each in the live frame's byte 4
    variant (0x00 or 0x5c, the standby's 0x20 bit aside), so the car sees the camera's own 60/40 alternation; the other variant
    if only one was captured, the live frames if none. Stateless: in a stop it runs twice a frame (the full-stop block, then
    the takeover's), and a flip advanced per call sent route 8f's 15 s hold a single variant."""
    live = getattr(CS, "c1_fsm0_frames", [])
    if not self.c1_tpl_fsm0s:
      return [self.c1_tpl_fsm0] * len(live) if self.c1_tpl_fsm0 is not None else live
    return [self.c1_tpl_fsm0s.get((int(f["Byte_4_b6_0"]) & ~0x20) != 0, next(iter(self.c1_tpl_fsm0s.values()))) for f in live]

  def _c1_takeover(self, CC, CS, sends):
    """The takeover (C1_OP_TAKEOVER_FLAG, param 114, c1v40noaeb): from OP's stop approach below C1_SCOPED_ENTER_SPEED the
    camera is cancelled (bus 2 only) and, once it shows standby, the car keeps seeing an active camera (the captured clean
    active 0x30, OP's 0x160/0x280 on the active templates, the 0x270 cancel pulse masked, 0x355 active) while the camera sees
    the ECM's ACC off (C3), as the V60 port shows its camera ACC standby while OP owns the ECM. CarState keeps ACC active for
    openpilot (c1_tko_hold). The resync's Set burst (_c1_resync) goes out without the Cancel and the C3 masks, so the camera
    sees the engaged ECM as at a driver's Set."""
    CCP = CarControllerParams
    CS.c1_tko_hold = True
    buttons = getattr(CS, "c1_button_frames", [])
    if getattr(CS, "c1_cam_acc_active", True):
      if self.c1_tko_standby:
        return sends  # the camera back (the resync): the episode ends in _c1_longitudinal
      # the approach, the camera still active: a camera-only Cancel press (again each C1_TKO_CANCEL_RETRY_FRAMES while it
      # stays active, so volvo_c1.h's window stays open for its drop), then the ECM's standby to the camera as at a driver's
      # Cancel (handoff 0.34), from OP's braking (its 0x30 relay keeps the camera's first standby frame off the car)
      if self.c1_tko_cancel_frame is None or self.frame - self.c1_tko_cancel_frame >= CCP.C1_TKO_CANCEL_RETRY_FRAMES:
        self.c1_tko_cancel_frame = self.frame
        if self.c1_tko_cancel_first is None:
          self.c1_tko_cancel_first = self.frame
      out = list(sends)
      if self.frame - self.c1_tko_cancel_frame < CCP.C1_TKO_CANCEL_FRAMES:
        out += [create_c1_cancel(self.packer, f, bus=2) for f in buttons]
      if not self.c1_tko_c3 and self.c1_bt_flags and self.frame - self.c1_tko_cancel_first >= CCP.C1_TKO_C3_DELAY_FRAMES:
        self.c1_tko_c3 = True
        carlog.warning(f"volvo_c1_tko the ECM's standby to the camera at {CS.out.vEgo * 3.6:.1f} km/h, stage {self.c1_fs_stage}")
      if self.c1_tko_c3:
        if not any(a == 0x2C5 and b == 2 for a, _, b in out):
          out += self._c1_c3_frames(CS)
        if not any(a == 0x270 and b == 0 for a, _, b in out):
          out += [create_c1_fsm3_clean(self.packer, f) for f in getattr(CS, "c1_fsm3_frames", [])]
        if not any(a == 0x355 and b == 0 for a, _, b in out):
          out += self._c1_fsm5_active(CS)
      return out
    if not self.c1_tko_standby:
      self.c1_tko_standby = True
      carlog.warning(f"volvo_c1_tko the camera is in standby at {CS.out.vEgo * 3.6:.1f} km/h, stage {self.c1_fs_stage}: OP owns ACC")
    # never the camera's live (standby) 0x30 to the car, e.g. the braking relay's copy: the lockout signal (route 60)
    out = [(a, d, b) for a, d, b in sends if not (a == 0x30 and b == 0)]
    if self.c1_resync_set == 0:
      # no Cancel in standby (the car's own buttons reach the camera, as in stock standby); the C3 masks drop for the
      # resync's Set burst, so the camera sees the engaged ECM (fe -> ff) with the Set, as at a driver's Set
      if not any(a == 0x2C5 and b == 2 for a, _, b in out):
        out += self._c1_c3_frames(CS)
      if CS.out.vEgo < CarControllerParams.C1_C3_TAIL_MAX_SPEED:
        self.c1_c3_frame = self.frame  # a hand-back at a stop keeps the camera's view masked a few seconds (the C3 tail)
    if not any(a == 0x270 and b == 0 for a, _, b in out):
      out += [create_c1_fsm3_clean(self.packer, f) for f in getattr(CS, "c1_fsm3_frames", [])]
    if not any(a == 0x355 and b == 0 for a, _, b in out):
      out += self._c1_fsm5_active(CS)
    if not any(a == 0x1B0 and b == 2 for a, _, b in out):
      # the BCM's hold masked from the camera for the whole standby, not only while OP brakes or holds: route 93's failed
      # launch stopped the relay, the panda forwarded the car's 0x1B0 and the standby camera saw BrakeHold (e0) for 3.24 s
      # with the ECM's ACC off (C3), the FSM's fault, and the next Set hit the f9 lockout (handoff 0.39)
      out += [create_c1_brake_relay(self.packer, f) for f in getattr(CS, "c1_brake_msg_frames", [])]
    out += [create_c1_fsm0_hold(self.packer, f) for f in self._c1_fsm0_hold_src(CS)]
    return out
