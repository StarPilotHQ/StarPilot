from dataclasses import dataclass, field
from enum import IntFlag
from opendbc.car.structs import CarParams
from opendbc.car import DT_CTRL, Bus, CarSpecs, DbcDict, PlatformConfig, Platforms, uds
from opendbc.car.lateral import AngleSteeringLimits
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.docs_definitions import CarDocs, CarHarness, CarParts
from opendbc.car.fw_query_definitions import FwQueryConfig, Request, p16

# C1 support is adapted from the original dragonpilot V40 port:
# https://github.com/dragonpilot/dragonpilot/commit/773dce507082d931236b64dca8024dce9625446f
# V60 (EUCD) support is adapted from sunnypilot's volvo_oplong port.
Ecu = CarParams.Ecu


class VolvoSafetyFlags(IntFlag):
  C1 = 2
  EUCD = 8
  C1_LONG = 16  # V40 experimental OP longitudinal, with C1
  C1_BRAKE_TEST = 32  # test branch only, with C1_LONG: OP's own braking for the button-triggered brake test
  C1_TAKEOVER = 64  # with C1_BRAKE_TEST (param 114, c1v40noaeb): the camera (FSM AEB) in standby for OP's low-speed stop and launch
  C1_PULLAWAY = 128  # test, with C1_BRAKE_TEST and never C1_TAKEOVER: OP's drive-off from a camera-led no-lead hold


# V40 distance (time gap) buttons: the car keeps a tap's bit on about 1.7 s (route 0000003a: two taps, 1.69 s each), so
# StarPilot's 0.5 s long press fired for every tap. A press that ends within C1_GAP_TAP_S is a tap (a short press);
# held longer, it is a press from C1_GAP_TAP_S on (long 0.5 s and very long 2.5 s later). A release counts after
# C1_GAP_RELEASE_FRAMES without the bit.
C1_GAP_TAP_S = 1.8
C1_GAP_RELEASE_FRAMES = 5


class CarControllerParams:
  ANGLE_ERROR_BP = [5., 10., 15., 20., 25.]  # Sized for about 0.7 m/s^2 of lateral accel (m/s)
  ANGLE_ERROR_V = [20., 15., 8., 4.7, 3.]    # max commanded-vs-actual steering angle error (deg)
  ANGLE_ERROR_OVERRIDE = 3.0  # deg while driver is turning the wheel
  ANGLE_ERROR_RAMP = 35.0     # deg/s, ~0.5 s from the override error to the low speed table value
  LCA_AUTH_MAX = 614  # signal saturation
  LCA_AUTH_PLATEAU_COUNTER = 130  # counter-arm magnitude during sustained override
  LCA_AUTH_OVERRIDE_ENTER = 5  # trigger threshold
  LCA_AUTH_OVERRIDE_EXIT = 3  # trigger threshold
  LCA_AUTH_LIGHT_THRESH = 3  # min |drv| to consider as contact
  LCA_AUTH_LIGHT_RISE_DELTA = 1.0  # min per-frame increase in |drv| to count as rising contact
  LCA_AUTH_LIGHT_HOLD_FRAMES = 15  # ~150 ms of yield on fresh light contact
  LCA_AUTH_LIGHT_COOLDOWN_FRAMES = 30  # ~300 ms quiet-time on real_override before light contact re-arms
  LCA_AUTH_YIELD_BASE = 60        # yield-arm magnitude at the override threshold
  LCA_AUTH_YIELD_SLOPE = 8        # counts of yield reduction per unit |drv torque| above threshold
  LCA_AUTH_YIELD_MIN = 0          # yield authority without crossing the safety sign boundary
  LCA_AUTH_YIELD_LP_ALPHA = 0.04  # LP-filter coefficient on |drv| for yield calc (~250 ms tau)
  LCA_AUTH_SPLIT = 200            # symmetric → asymmetric handover
  LCA_AUTH_REBUILD_RATE = 230     # counts/s (≈ 2.7 s rebuild from 0 to 614)
  LCA_AUTH_COLLAPSE_RATE = 2500   # counts/s base (scales with |drv|/THRESH for sharper pothole jolts)

  ANGLE_LIMITS: AngleSteeringLimits = AngleSteeringLimits(
    540, # deg - 1.5 turns to lock
    ([0., 5., 25.], [2.5, 1.5, .2]),  # rate up limits at different speeds
    ([0., 5., 25.], [5., 2., .3]),    # rate down limits at different speeds
  )
  # limit per send against the last sent angle at twice the per-frame rates.
  LCA_5_ANGLE_LIMITS: AngleSteeringLimits = AngleSteeringLimits(
    540,
    ([0., 5., 25.], [5., 3., .4]),
    ([0., 5., 25.], [10., 4., .6]),
  )

  RACK_ECHO_GRACE_FRAMES = 50    # 0.5 s after openpilot starts steering (20-80 ms observed)
  RACK_ECHO_REFUSED_FRAMES = 20  # 0.2 s of echo 0 after the grace period
  RACK_ECHO_FAULT_FRAMES = 100   # hold the fault 1 s, then let openpilot try again

  C1_STEER_NO = 0
  C1_STEER = 3
  C1_N_ZERO_TORQUE = 12
  C1_ANGLE_ERROR = 20.0
  C1_ANGLE_DELTA_BP = [0.0, 8.33, 13.89, 19.44, 25.0, 30.55, 36.1]
  C1_ANGLE_DELTA_UP = [2.0, 1.2, 0.25, 0.20, 0.15, 0.10, 0.10]
  C1_ANGLE_DELTA_DOWN = [2.0, 1.2, 0.25, 0.20, 0.15, 0.10, 0.10]
  C1_ANGLE_LIMITS = AngleSteeringLimits(359.9, (C1_ANGLE_DELTA_BP, C1_ANGLE_DELTA_UP), (C1_ANGLE_DELTA_BP, C1_ANGLE_DELTA_DOWN))
  # volvo_c1.h volvo_c1_angle_cmd_checks (VOLVO_C1_ANGLE_STEERING_LIMITS): its rate table, m/s -> deg per FSM1 frame, and
  # its window, +-455 counts (20 deg) around the measured angle. A command outside the window must step back toward the
  # wheel by at least the relaxed rate (this table at speed + 1 m/s, minus a count) and at most the normal one (at speed
  # - 1 m/s, plus a count), or the panda blocks the frame. Route a3 at 372.2 and 430.8 s: the driver unwound a turn faster
  # than OP's rate, OP's 1.55 deg/frame was under the panda's 1.93, 157 FSM1 frames were blocked, and the PSCM dropped LKA
  # and locked out ~5 s (handoff 0.64). OP's own C1_ANGLE_DELTA_* stay at or under this table (test_c1_steer).
  C1_PANDA_ANGLE_RATE_BP = [7.0, 17.0, 36.0]
  C1_PANDA_ANGLE_RATE_V = [2.0, 0.25, 0.1]
  C1_ANGLE_CAN_SCALE = 0.04395  # deg per FSM1/PSCM1 angle count (volvo_c1.h VOLVO_C1_ANGLE_DEG_TO_CAN = 1 / this)
  C1_ANGLE_ERROR_COUNTS = 455  # the panda's window around the measured angle (it allows 456 around min/max of 6 samples)
  # PSCM1 LKAActive bit 1: set (15) while the rack steers, clear (13) when it refuses. Commanding with it clear this long is
  # a temporary steer fault, held C1_RACK_LOCKOUT_FRAMES: after an abort the PSCM refuses for 4.9-5.4 s (routes a3, 9c)
  C1_RACK_ACTIVE_BIT = 0x2
  C1_RACK_REFUSED_FRAMES = 30
  C1_RACK_LOCKOUT_FRAMES = 520
  # Engagement blend (handoff 0.70 L1): for this long after OP starts steering, the command goes from the measured angle to
  # the controller's in a straight line. Route a4 at 1016.0 s: OP handed the rack the model's whole 4 deg step at once, the
  # PSCM's own torque ramp moved the wheel only 0.28 s later, and the car swung 0.25 m past the lane centre
  C1_ENGAGE_BLEND_FRAMES = int(0.8 / DT_CTRL)
  # Fix C (handoff 0.64/0.70 L2): once lateral drops with the brake pressed (AOL's brake pause, OP's brake disengage), it comes
  # back only with the wheel within this of centre. Route a4: 102.7, 608.1, 1044.8 s re-engaged at -134 to -308 deg (the
  # pauses began near straight; the driver turned during them), the model wanting the wheel unwound while the driver turned
  C1_CENTER_GATE_DEG = 35.0
  # V40 stop and go: Resume held this many frames at a held standstill, one burst per hold. volvo_c1.h lets 40 through.
  C1_RESUME_HOLD_FRAMES = int(0.3 / DT_CTRL)
  C1_RESUME_REARM_FRAMES = int(2.0 / DT_CTRL)  # no second burst this soon after one, even if the hold flickers
  # V40 longitudinal encoders (0x160/0x280), fit to 7 stock-ACC routes
  C1_ACCEL_REQUEST_MIN = -5.12  # 0x160 ACC_AccelRequest field range, 7 bits at 0.08
  C1_ACCEL_REQUEST_MAX = 5.04
  # 0x280 traction is 93 * request in drive and coast, no offset (MAE 4.8 / 3.5 counts; the V60's 97/94 fit worse)
  C1_TRACTION_GAIN = 93.
  # Mode from the request alone, with the camera's hysteresis: brake below -0.6 until the request is positive,
  # drive above zero until it goes negative. Agrees with the stock 0x280 mode in 89% of ACC frames (V60's: 84%).
  C1_BRAKE_ENTER = -0.60  # m/s^2
  C1_BRAKE_EXIT = 0.04
  C1_DRIVE_ENTER = 0.04
  C1_DRIVE_EXIT = -0.04
  # V40 OP longitudinal: drive and coast only, the camera keeps all braking. Step 2a's own hydraulic braking (brake
  # mode and both flags while the camera only coasted) set the brake status to ACC braking but built no pressure, and
  # after about 1.5 s stock ACC shut down as unavailable until an ignition cycle (route 7c7d3d5e5ff31d51/00000013,
  # 205.6-207.1 s). Until the missing piece is found, OP never sends brake mode or the flags. Whenever the camera
  # brakes, or the car is at a standstill, its frames go out unchanged. volvo_c1.h allows -0.56 to +2.0.
  C1_LONG_ACCEL_MIN = -0.48  # m/s^2; below it the camera's frames go out unchanged
  C1_LONG_ACCEL_MAX = 1.0
  C1_LONG_JERK_UP = 2.0  # m/s^3
  C1_LONG_JERK_DOWN = 4.0
  # First drives: never more accel than the camera's own request, so OP can only be gentler than stock ACC
  C1_LONG_CAMERA_CAP = True
  # Stop handoff: OP never finishes a stop the camera isn't making. If OP brought the car to a standstill while the
  # camera still asks to drive (no lead, below the set speed), the camera's frames would go out at the standstill and
  # pull away. So below this speed, while OP asks to slow down and the camera isn't braking but asks to accelerate,
  # OP cancels stock ACC: the driver gets openpilot's disengage alert, the car coasts and the driver brakes. Until ACC
  # is off, OP's own frames keep going out, also at a standstill.
  C1_LONG_HANDOFF_SPEED = 14 * CV.KPH_TO_MS
  # Only while moving: at a standstill the camera holds the car and OP's planner sits at its stopping accel (-2.0), so
  # a lead pulling away (camera asking to go) looked like a stop to hand over (route 00000025 at 333.9 s).
  C1_LONG_HANDOFF_MIN_SPEED = 2 * CV.KPH_TO_MS
  # The handoff's cancels stop after this long if ACC is still on (route 00000025: 194 cancels over 19 s, all ignored)
  C1_LONG_HANDOFF_MAX_FRAMES = 100
  # Route 00000027 at 33.97 s: right after the camera's hard braking OP's controller output, still catching up, crossed
  # C1_LONG_HANDOFF_ACCEL for a moment (its plan wanted -0.08) as the lead pulled away, and the handoff cancelled ACC.
  # The handoff now needs the stop wish to last C1_LONG_HANDOFF_PERSIST_FRAMES, and none within
  # C1_LONG_HANDOFF_CAM_GRACE_FRAMES of the camera's own braking. A real stop (a stopped car, a red light, step 5's
  # stops) keeps OP's wish there for seconds, so it still hands over, 0.5 s later.
  C1_LONG_HANDOFF_PERSIST_FRAMES = 50
  C1_LONG_HANDOFF_CAM_GRACE_FRAMES = 100
  # m/s^2: OP really wants to stop. -0.3 cancelled ACC on route 00000020 at 109.6 s: 6 km/h behind a lead pulling away,
  # the camera rightly asking to go, OP's planner still lagging at -0.46. Stopping for something the camera ignores
  # (a stopped car, a red light) needs -1.5 or more at that speed.
  C1_LONG_HANDOFF_ACCEL = -0.8
  # Brake test (test branch only): with the flag file on the device, flipping the LKA switch with OP long active, above
  # C1_BRAKE_TEST_MIN_SPEED, no lead shown and the camera not braking sends a fixed brake request the way the camera
  # brakes (brake mode, traction 0, both hydraulic flags) until the speed has dropped C1_BRAKE_TEST_DROP or
  # C1_BRAKE_TEST_MAX_S has passed. Gas, brake, a lead, the camera braking or OP long ending stop it at once.
  C1_BRAKE_TEST_FLAG = "/data/volvo_c1_brake_test"
  C1_BRAKE_TEST_ACCEL = -1.0  # m/s^2; the camera's -1.0 gave about -0.8 and pressure ~35 (route 00000016)
  C1_BRAKE_TEST_MIN_SPEED = 30 * CV.KPH_TO_MS
  C1_BRAKE_TEST_DROP = 15 * CV.KPH_TO_MS
  # Step 2c stage 1: the flag file holds the depth ("1.0", "1.5" or "2.0"; empty is 1.0): (accel, speed drop, max time).
  # Route 00000028: at -2.0 the pressure often came only after 2.2-2.4 s and the 4 s test ended while it still built,
  # so -2.0 runs up to 6 s or 30 km/h. Every test also ends below C1_BRAKE_TEST_END_SPEED.
  C1_BRAKE_TEST_DEPTHS = {"1.0": (-1.0, 15 * CV.KPH_TO_MS, 4.0), "1.5": (-1.5, 20 * CV.KPH_TO_MS, 4.0),
                          "2.0": (-2.0, 30 * CV.KPH_TO_MS, 6.0)}
  C1_BRAKE_TEST_END_SPEED = 25 * CV.KPH_TO_MS
  # 0x280 byte 5, the speed OP's braking aims for, stays this far below the current speed (the panda's floor is 17 km/h)
  C1_BRAKE_TARGET_DROP = 15 * CV.KPH_TO_MS
  C1_FLAG_LAG_MAX_S = 6.0  # carlog volvo_c1_flag_lag gives up after this long without BrakePress0
  C1_BRAKE_TEST_MAX_S = 4.0
  C1_BRAKE_TEST_FLAG_CHECK_FRAMES = 100  # look for the flag file once a second
  # Test 2: while OP brakes (and this long after), OP relays the car's 0x1B0 to the camera with BrakeStatus and both
  # pressures zeroed whenever the car reports ACC braking (status 5); volvo_c1.h allows this 0.3 s after its last braking 0x160
  C1_BRAKE_TEST_RELAY_TAIL_FRAMES = 20
  # Test 3: with the camera no longer faulting the brake module ramped past OP's request (route 0000001b: -0.96 asked,
  # -2.4 reached). OP drops its hydraulic flags while the car brakes this much harder than asked, and brakes again
  # once it's back within C1_BRAKE_TEST_REAPPLY of the request. Pressure released within ~0.6 s when the flags dropped.
  C1_BRAKE_TEST_OVERSHOOT = 0.3  # m/s^2
  C1_BRAKE_TEST_REAPPLY = 0.1  # m/s^2
  # Test 4: on the camera's own braking the car decelerates ~0.25-0.3 m/s^2 less than the 0x160 request (actual =
  # 0.084 * count + 0.28, routes 00000012/13/16), so the request comes from this table of actual decel -> request,
  # like the V60's FSM4 brake target table. Ramped in like the camera does rather than stepped (a step wound the brake
  # module up: pressure 1.5-3 s late, then -1.5 for -0.96 asked), and eased off by up to C1_BRAKE_TEST_EASE when the
  # car brakes harder than the target. It never asks for more than the table.
  C1_BRAKE_ACCEL_BP = [-2.0, -1.5, -1.0, -0.75, -0.45, -0.1, 0.0]
  C1_BRAKE_REQUEST_V = [-2.2, -1.75, -1.25, -0.96, -0.76, -0.40, -0.32]
  C1_BRAKE_TEST_RAMP = 1.0  # m/s^3 into the brake request
  # Test 6 (route 0000001d): pressure only starts ~0.4-0.5 s after the request passes ~-1.1, so most of the ~1.9 s
  # onset was the 1 m/s^3 ramp from cruising. Down to C1_BRAKE_TEST_FAST_UNTIL, where the car only engine-brakes
  # anyway, the request ramps at C1_BRAKE_TEST_FAST_RAMP; below it at C1_BRAKE_TEST_RAMP. Easing harder (gain 1.0, was
  # 0.6) keeps the overshoot under the limiter so the flags rarely drop.
  C1_BRAKE_TEST_FAST_UNTIL = -0.5  # m/s^2
  # Smoothing (route 00000029, -2.0 "grabby"): spikes to -2.6..-3.0 and 2-3 flag releases per test. The ease-off and
  # the overshoot release scale with the depth (C1_BRAKE_DEPTH_SCALED: per m/s^2 of target, never below the fixed
  # values), so a deep target is eased off by lowering the request instead of dropping the brakes, and the flags only
  # drop on a large overshoot. Past C1_BRAKE_SLOW_FROM (the table's request for -1.5) the request builds at
  # C1_BRAKE_SLOW_RAMP. -1.0 is unchanged: 0.5 ease, 0.3 release, 0.1 reapply.
  C1_BRAKE_EASE_PER_MPS2 = 0.5
  C1_BRAKE_OVERSHOOT_PER_MPS2 = 0.3
  C1_BRAKE_REAPPLY_PER_MPS2 = 0.1
  C1_BRAKE_SLOW_FROM = -1.75  # request
  C1_BRAKE_SLOW_RAMP = 0.5  # m/s^3
  C1_BRAKE_TEST_FAST_RAMP = 3.5  # m/s^3
  C1_BRAKE_TEST_EASE_GAIN = 1.0
  # Step 2b: OP's own planner brakes with the brake test's path (table, ramps, easing, limiter, relays), only with the
  # flag file on the device, OP long active, a lead shown and the planner slowing for it (route 00000021: not for the
  # set speed or the FSM's speed sign), above C1_OP_BRAKE_MIN_SPEED, no pedal and the camera not
  # braking, once the planner asks for less than C1_OP_BRAKE_ENTER. Never deeper than C1_OP_BRAKE_ACCEL_MIN actual.
  # When the need ends (or a condition fails) the request ramps back to coasting at C1_LONG_JERK_UP. Stops stay the
  # camera's (and the stop handoff's); the panda rules are the brake test's (C1_BRAKE_TEST flag).
  C1_OP_BRAKE_FLAG = "/data/volvo_c1_op_braking"
  # m/s^2 actual. Step 2c stage 2: -1.5 (was -1.0), after LKA tests at -1.5 held about -1.35 with no faults (route
  # 00000028). The camera still takes over whenever it brakes.
  C1_OP_BRAKE_ACCEL_MIN = -1.5
  C1_OP_BRAKE_ENTER = -0.55  # m/s^2: the planner wants more than coasting gives
  C1_OP_BRAKE_EXIT = -0.4  # m/s^2: the planner is back to coasting
  C1_OP_BRAKE_MIN_SPEED = 20 * CV.KPH_TO_MS
  # Step 5 phase B (test): with its own flag file ("OP Braking for stops") OP's planner may also brake, the same way
  # and to the same cap, while controlsd says the plan slows for a stop (hudControl.stopBraking: conditional mode's
  # cem_stop or a Force Stop episode), down to C1_OP_STOP_BRAKE_MIN_SPEED. Below it the stop is the driver's: the
  # stop handoff (C1_LONG_HANDOFF_SPEED) cancels stock ACC with openpilot's alert if OP still wants to stop.
  C1_OP_STOP_BRAKE_FLAG = "/data/volvo_c1_op_stop_braking"
  # Stage B, opt-in: while the camera brakes, OP may deepen its request in the camera's own frame (volvo_c1.h), never
  # lessen it (routes 0000003e/37: the camera's gentle braking for a stopped car or after a set speed cut locked OP's
  # firmer braking out). OP's request moves down from the camera's at C1_DEEPEN_RAMP.
  C1_OP_DEEPEN_FLAG = "/data/volvo_c1_op_deepen"
  C1_DEEPEN_RAMP = 1.0  # m/s^3
  # The camera's 0x160 is 50 Hz, the controller 100 Hz: a cycle without a camera frame carries the last frame's hydraulic
  # flags this many frames (route a3 at 356.7 s: without it stage B ended and restarted every cycle, 168 times in 3.35 s,
  # and never ramped past its first step)
  C1_DEEPEN_FRAME_GAP = 4
  # Phase C, opt-in: OP stops fully for a stop (no lead) and the brake module holds, as the camera does at its own
  # standstill (route 00000035 at 144.7 s): below C1_FULLSTOP_BIT_SPEED flags A and B with the "stopping" bit (0x160
  # byte 0 bit 3) and a request easing to C1_FULLSTOP_STOP_ACCEL; at the standstill request 0, flag A off after
  # C1_FULLSTOP_FLAG_A_FRAMES; the 0x1B0 hold bit then has C1_FULLSTOP_HOLD_WAIT_FRAMES to show. Held until the gas;
  # anything unexpected (no hold, creeping past C1_FULLSTOP_CREEP) keeps the brakes on and hands over. Never drives off.
  C1_OP_FULLSTOP_FLAG = "/data/volvo_c1_op_fullstop"
  C1_FULLSTOP_BIT_SPEED = 3 * CV.KPH_TO_MS
  C1_FULLSTOP_STOP_ACCEL = -0.4  # m/s^2
  # Creep clamp (routes 00000059/5a: the automatic's torque-converter creep balanced OP's gentle -0.4/0 near 0, so the car
  # hung at ~0.4 km/h or crept back up and the brake module never saw a clean standstill to latch). While stage 2-4 is not
  # yet latched and the car still rolls (> C1_FULLSTOP_CLAMP_RELEASE), brake firmly here to drive it to a true 0; below that
  # OP eases so the latch sequence (request 0, flag A off) lands. The clamp also re-stops the car if the latch later lifts.
  C1_FULLSTOP_CLAMP_ACCEL = -2.0  # m/s^2 (within the panda's -2.24 brake-test request floor)
  C1_FULLSTOP_CLAMP_RELEASE = 0.1 * CV.KPH_TO_MS
  C1_FULLSTOP_FLAG_A_FRAMES = 100
  C1_FULLSTOP_HOLD_WAIT_FRAMES = 80  # with FLAG_A within openpilot's 2 s controls-mismatch tolerance
  C1_FULLSTOP_CREEP = 1 * CV.KPH_TO_MS
  C1_FULLSTOP_FALLBACK_ACCEL = -1.5
  # the latched hold (stage 4) asks for -1 count with flag B, as the camera's own holds do (route 77: 102 s; 8e with a lead -2);
  # every OP hold that asked for exactly 0 was dropped by the ECM after 6-15 s (60/65/67/8f, handoff 0.31). volvo_c1.h
  # VOLVO_C1_HOLD_REQUEST_MIN
  C1_FULLSTOP_HOLD_ACCEL = -0.08
  # Route 00000040 (stops at 92.4 s and 137.1 s): OP stopped the car and the hold came on, but 0.6 s after the standstill
  # the camera faulted (0x30 byte 3 0x10, as at the roundabout): it won't keep a stop it didn't command. Phase C2 (as the
  # V60 port's no-target stop): at the standstill OP cancels the camera only (bus 2), and once it shows standby OP tells
  # the car ACC is still active (0x30 with ACCStatusActive, volvo_c1.h) and keeps the hold frames: held until the gas
  # (the camera can't re-engage below 30 km/h, so the driver drives off and sets ACC again), at most C1_C2_MAX_FRAMES.
  # Anything unexpected ends it with the BRAKE alert; openpilot stays engaged C1_C2_END_FRAMES for that.
  # Without C1_FULLSTOP_HOLD: the clean handoff at the standstill (both brake flags on, Cancel, BRAKE).
  # Off: routes 00000041/42, the camera ignored the camera-only Cancel (sent 0.5 s from the standstill, accepted by the
  # panda) and faulted 0.64 s after the standstill as before, and this time the fault latched until an ignition cycle.
  C1_FULLSTOP_HOLD = False
  # AEB-on hold (v40aeb0): enables the standstill hold like C1_FULLSTOP_HOLD but WITHOUT the whole-drive takeover, so the
  # camera stays active through the approach (FSM collision warning / auto-brake ON while moving) and only the standstill
  # is bridged (volvo_c1.h fs_standstill_hold). The camera still self-faults ~90 ms after the stop; the bridge keeps the
  # brake-module latch past it. City Safety (CVM, independent module) is unaffected by the FSM state.
  C1_OP_FULLSTOP_HOLD_FLAG = "/data/volvo_c1_fullstop_hold"
  # Takeover (VolvoSafetyFlags.C1_TAKEOVER, param 114; branch c1v40noaeb, 2026-12-18): read at car start (interface.py). The
  # camera (its FSM AEB) is cancelled to standby only for OP's own stop approach below C1_SCOPED_ENTER_SPEED, OP holds the
  # car itself (the C2 hold frames, no early Cancel), launches it with a Resume to the ECM (Resume Assist's lead-moved or the
  # green light's request) and gives ACC back to the camera with a Set above C1_RESYNC_SPEED. CVM City Safety is untouched.
  # Never together with the pull-away (volvo_c1.h: PULLAWAY needs !TAKEOVER): with this file the param is 114, not 178.
  C1_OP_TAKEOVER_FLAG = "/data/volvo_c1_takeover"
  # Pull-away (VolvoSafetyFlags.C1_PULLAWAY, v40_pullaway_spec.md): in a camera-led no-lead stock hold OP clears the
  # camera's 0x160 stopping bit so a Resume releases the brake module, then ramps a small drive request while it shows the
  # camera the ECM's override, until the camera clears its own stopping bit (~4.2 km/h) and drives itself. Read at car start
  # (interface.py).
  C1_OP_PULLAWAY_FLAG = "/data/volvo_c1_pullaway"
  # The stage (v40_pullaway_spec.md §4), the speed cap in km/h: 0 = P1 (release only), 5 = P2, 15 = P3, 32 = P4. Fixed at P3
  # since routes 79/7a: the camera takes the car at ~4.2 km/h, and 15 km/h is only the window's cap should it not
  C1_PA_STAGE = 15
  # Retired bench stage files (the stage file and the P2/P3 toggles): deleted at car start, never read. The device's stage
  # file said 0 (P1) under the P3 toggle, so reading it without the toggle would silently fall back to P1
  C1_OP_PULLAWAY_STAGE_FLAG = "/data/volvo_c1_pullaway_kph"
  C1_OP_PULLAWAY_P2_FLAG = "/data/volvo_c1_pullaway_p2"
  C1_OP_PULLAWAY_P3_FLAG = "/data/volvo_c1_pullaway_p3"
  # Override spoof (routes 77/78, handoff §0.06): with no driver override the camera cancels (0x08, "lead vehicle required")
  # after ~0.5 m rolled under its stopping bit; with the pedal it clears that bit at ~4.2 km/h and drives itself. From the
  # release OP shows the camera only (bus 2) the ECM's override: the file's text picks the signal for the A/B bench test,
  # "28c" (0x28C byte 1 bit 6, the ECM's flag) or "55" (0x55 AccPedal at C1_PA_SPOOF_PEDAL), "off" none. Missing = "28c".
  # Latched when a window opens; any change needs no firmware build (volvo_c1.h allows either).
  C1_OP_PULLAWAY_SPOOF_FLAG = "/data/volvo_c1_pa_spoof"
  C1_PA_SPOOFS = ("28c", "55", "off")
  # Stop-sign 2 s auto-resume, SHADOW (controls/lib/volvo_stop_sign_shadow.py): with this file controlsd logs when a Resume
  # would go 2 s after a stop-sign hold's window armed. Nothing is sent. The car side's part is C1_PA_STATUS_FILE: the
  # window's state and the camera/BCM gates controlsd can't see, written while the flag is on
  C1_SS2S_FLAG = "/data/volvo_c1_ss2s"
  # reserved for the actuation (OP's own Resume, after a chime), once ~20 stop signs pass the video review. NOTHING reads it
  # to send yet: the shadow only logs whether it exists
  C1_SS2S_ACTUATE_FLAG = "/data/volvo_c1_ss2s_actuate"
  # Green-light virtual Resume (handoff §0.25, OFF by default): with this file controlsd turns the pull-away shadow's
  # planner_would_go (nothing blocking, no lead at all) into Resume Assist's Resume request, and the car side sends that burst
  # only in the pull-away's PREP, never in release/drive/done/idle. A sub-toggle of the pull-away, separate from Resume Assist
  C1_GREEN_RESUME_FLAG = "/data/volvo_c1_green_resume"
  # controlsd writes its CLOCK_MONOTONIC here before each cycle whose Resume request is the green light's alone, so the car
  # side tells it from Resume Assist's lead-moved request: a green-only request never goes out outside PREP, and in PREP only
  # while this file is fresh. A missing file never makes a Resume Assist request a green one (it just isn't sent in PREP)
  C1_GREEN_RESUME_FILE = "/dev/shm/volvo_c1_green_resume"
  C1_GREEN_RESUME_MAX_AGE_S = 0.5
  # Auto Brake Hold (handoff 0.48, OFF by default): stopped in D with ACC on in standby and the foot on the brake, OP presses Set
  # for the driver so the stock hold (ECM b9/ff, BrakeHold) latches, as the driver's own Set at 0 km/h with the brake on does
  # (routes 5d-99: 219 of 229 engaged). Leaving it is stock: the gas (the brake module lets go in ~30 ms) or a brake tap (the
  # ECM drops ACC 0.55 s after the light). One Set per stop, re-armed only above C1_AUTO_HOLD_REARM_SPEED, so leaving the hold
  # with the brake (or Cancel) never latches it again at the same stop. volvo_c1.h (VOLVO_C1_AUTO_SET_MAX_FRAMES) enforces the
  # same; brake test permission only (114 or 178). Never with OP's own stop, hold, takeover or pull-away window
  C1_AUTO_HOLD_FLAG = "/data/volvo_c1_auto_hold"
  C1_AUTO_HOLD_STILL_FRAMES = int(0.4 / DT_CTRL)  # 0.0 km/h with the brake light on this long before the Set
  C1_AUTO_HOLD_SET_FRAMES = int(0.2 / DT_CTRL)  # the press (the panda allows 0.3 s per stop)
  C1_AUTO_HOLD_CONFIRM_FRAMES = int(1.0 / DT_CTRL)  # the ECM engaged within this of the press, or it's logged as refused
  C1_AUTO_HOLD_REARM_SPEED = 1.5 / 3.6  # m/s, volvo_c1.h's VOLVO_C1_AUTO_SET_REARM_KPH
  C1_AUTO_HOLD_FLAG_CHECK_FRAMES = 100
  # Its gas exit (handoff 0.49 I): the gas releases the hold but the ECM keeps ACC (routes 9a/9b, then the 28 km/h pull), so
  # for a hold OP's Set latched OP presses Cancel on the gas's rising edge, below this speed, at most this long, stopping
  # once the ECM drops ACC (OP's stock Cancel: 0.04-0.10 s on 9a/9b)
  C1_AUTO_HOLD_CANCEL_MAX_SPEED = 10 / 3.6  # m/s
  C1_AUTO_HOLD_CANCEL_FRAMES = int(0.2 / DT_CTRL)
  # Out of D with the stock standstill hold latched (Auto Brake Hold or the driver's Set at 0; handoff 0.70 G1/G2): CarState
  # reads ACC off from the first non-D gear frame and OP presses a stock Cancel at most this long, stopping once the camera
  # drops ACC. Route a4: the car drops ACC itself 0.08-0.48 s after D, but the gear reached R first in 5 of 6 shifts and
  # openpilot, still engaged, showed TAKE CONTROL IMMEDIATELY / Reverse Gear
  C1_GEAR_EXIT_CANCEL_FRAMES = int(0.2 / DT_CTRL)
  # volvo_c1.h's VOLVO_C1_PA_PREP_RESUME_US (200 ms): it refuses OP's Resume until PREP has been open this long, counted from
  # the first accepted PREP 0x160. The car side counts from its own first PREP 0x160 and waits this plus a margin for loop
  # jitter, so no 0x10 frame of the burst is refused
  C1_PA_PREP_RESUME_FRAMES = int(0.2 / DT_CTRL)
  C1_PA_PREP_RESUME_MARGIN_FRAMES = 2
  C1_PA_STATUS_FILE = "/dev/shm/volvo_c1_pa_status"  # JSON, CLOCK_MONOTONIC "t"; on a change and every 1 s
  C1_PA_STATUS_REFRESH_FRAMES = int(1.0 / DT_CTRL)
  C1_PA_SPOOF_MAX_FRAMES = int(2.4 / DT_CTRL)  # after the ECM left its hold (panda 2.5 s); route 7b cleared at up to 1.86 s
  C1_PA_SPOOF_MAX_KPH = 5.5  # the camera cleared its stopping bit at 4.1-4.3 km/h with the driver's pedal (panda 6.0)
  C1_PA_SPOOF_PEDAL = 80  # 0x55 AccPedal in 0.1 %: 8.0 % (the ECM's flag came on at 0.7-8 %; panda at most 10.0 %)
  # the spoof waits for the camera's target (0x30 8f) to clear, and the launch rolls on meanwhile (a kerb-side parked car
  # leaves the camera's path that way: route 81 cleared at 0.0-0.46 m in 6 of 8). Still set this far from the release:
  # the window ends before the camera's 0x08 (~0.53 m rolled without the override; route 81 at 282/566 s: 0.51/0.54 m).
  # Route 86 at 488.99 s: the window ended at 0.40 m and the 0x08 still came at 0.53 m (the car can't stop in the last
  # ~0.13 m), so 0.30 m; it keeps route 81's clears at 0.15-0.20 m (644/667/685 s)
  C1_PA_SPOOF_TARGET_MAX_M = 0.30
  # the spoof's ramp from the release drops only for a planner braking a moving car: after the release openpilot's
  # controller sits in stopping (accel -2.0) until shouldStop flips, 0.5-1.25 s (routes 79/7a), and that is no reason to wait
  C1_PA_SPOOF_BRAKE_V = 0.3  # m/s
  C1_PA_SPOOF_BRAKE_ACCEL = -0.2  # m/s^2
  C1_PA_STAGES = (0, 5, 15, 32)
  # Every limit sits inside volvo_c1.h's (VOLVO_C1_PA_*), so the panda never has to refuse one of OP's frames: the window opens
  # after a longer hold, OP gives up earlier, ramps slower and ends sooner.
  C1_PA_HOLD_MIN_FRAMES = int(1.2 / DT_CTRL)  # the stock hold latched this long (panda 1.0 s)
  C1_PA_PREP_REQ = 5  # counts of 0.08 m/s^2: +0.40, the camera's own before its release in route 6d (panda: exactly this)
  C1_PA_REQ_MAX = 12  # +0.96 m/s^2 (panda 12)
  C1_PA_REQ_STEP_FRAMES = 5  # +1 count at most every 50 ms (panda 40 ms)
  C1_PA_PREP_MAX_FRAMES = int(119. / DT_CTRL)  # no Resume within this: give up (panda 120 s; Sydney reds ~90 s average)
  C1_PA_RELEASE_MAX_FRAMES = int(0.9 / DT_CTRL)  # the ECM left its hold, the BCM didn't let go: H1 failed (panda 1.0 s)
  C1_PA_DRIVE_MAX_FRAMES = int(11. / DT_CTRL)  # panda 12 s
  C1_PA_P1_FRAMES = int(1.5 / DT_CTRL)  # P1: the window ends this long after the release ...
  C1_PA_P1_MAX_KPH = 3.  # ... or at this speed
  C1_PA_TAPER_KPH = 3.  # P2-P4: the request is back to 0 by the stage's cap less this (P2: 2 km/h, P4: 29 km/h)
  C1_PA_MAX_KPH = 31.  # the window ends here whatever the stage (panda 32, no increase from 28)
  C1_PA_REARM_KPH = 6.  # one window per stop: the next only after this speed (panda 5)
  C1_PA_BRAKE_LIGHT_FRAMES = int(0.6 / DT_CTRL)  # the brake light counts this long after it was on (panda 0.5 s)
  C1_PA_RX_MAX_AGE_FRAMES = 6  # 0x0F5, 0x30, 0x160 and 0x145 older than this: give up (panda 100 ms)
  # volvo_c1.h never opens the window within VOLVO_C1_C2_ARM_US (1.5 s) of an accepted OP 0x160 with the stopping bit set (OP's
  # own stop), and OP long's copies of the camera's hold frames carry that bit. So in a hold the window could open in, OP sends
  # no 0x160/0x280 (the panda forwards the camera's own, the same frames) and opens it only this long after its last one.
  C1_PA_STOPBIT_GAP_FRAMES = int(1.7 / DT_CTRL)
  C1_PA_QUIET_FRAMES = 8  # after a window OP sends no 0x160/0x280 this long, so the panda's window has closed (its 50 ms gap)
  # Scoped takeover (eucd_p3, the V60 full-stop approach): the camera is held in standby only below
  # C1_SCOPED_ENTER_SPEED while approaching a stop, so stock AEB / City Safety stays on at normal speeds. Latched from
  # that low-speed approach through the hold until the drive-off (the gas), exited above C1_SCOPED_EXIT_SPEED.
  C1_SCOPED_ENTER_SPEED = 25 * CV.KPH_TO_MS
  C1_SCOPED_EXIT_SPEED = 28 * CV.KPH_TO_MS
  # Route 9e at 450.66 (handoff 0.54 C): a lead turning left out of the path dropped leadVisible for 108 ms (radar leadOne
  # 99 ms) at 24.7 km/h inside an e2e stop, so OP's solo stop and the takeover's camera Cancel started in that gap, with the
  # camera still tracking that car (0x30 8f). The ECM dropped ACC 1.2 s later (no alert). OP's solo stop (fullstop 0->1) now
  # needs leadVisible off this long without a break, and the takeover the camera without a target (0x30 byte 7 bit 0, 8e not
  # 8f): the camera keeps its own stop behind a car it tracks. (A lead that shows up later in the stop still doesn't end it or
  # gate the takeover: route 9a at 115.2 / 192.97, a vision-only lead with the camera at 8e, took over and held fine.)
  C1_SOLO_NO_LEAD_FRAMES = int(0.5 / DT_CTRL)
  # Resync (eucd_p3, the V60's EUCD_CAM_SET_FRAMES): after a scoped stop and the drive-off, OP sends the camera a Set
  # above C1_RESYNC_SPEED to re-engage its ACC, so OP long + lateral come back on their own (no button). Only within
  # C1_RESYNC_MAX_FRAMES of the drive-off and if the brake wasn't pressed since (the driver didn't mean to take over).
  C1_RESYNC_SPEED = 33 * CV.KPH_TO_MS  # a margin above the panda's 29 km/h so the windowed speed is clearly over it
  C1_RESYNC_SET_FRAMES = 30  # the Set burst, 0.3 s like a real press
  C1_RESYNC_MAX_FRAMES = int(12. / DT_CTRL)  # give up this long after the drive-off (the driver can Set themselves)
  C1_RESYNC_RETRY_FRAMES = int(2. / DT_CTRL)  # the camera not back this long after a burst: another (EUCD_GO_RETRY_TIME)
  C1_RESYNC_TRIES = 3
  # Handoff 0.34 Part B: the camera follows the ECM, not the button (all 6 real Cancels: 0x145 byte 7 to fe/fa, then 0x2B5,
  # then its clean standby 10-40 ms later; 8f's camera-only Cancel, held 21 s, left it active 5 s). So the takeover presses
  # Cancel for the camera like a driver, then shows it the ECM's stock standby (C3, create_c1_ecm_acc_off standby=True)
  C1_TKO_CANCEL_FRAMES = 30  # the camera-only Cancel, 0.3 s like a real press
  C1_TKO_CANCEL_RETRY_FRAMES = int(1. / DT_CTRL)  # the camera still active: another press, inside volvo_c1.h's 1.5 s window
  C1_TKO_C3_DELAY_FRAMES = 6  # the ECM's standby to the camera this long after the press (stock: 60-70 ms)
  # The takeover's own bounds, each inside volvo_c1.h's: OP gives ACC back (the ECM-led exit, then the driver) this long
  # after the camera's last clean active template (panda: VOLVO_C1_TKO_MAX_US 190 s, its replay ceiling VOLVO_C1_C2_MAX_US
  # 200 s; the V40's own service-brake hold limit is 240 s), or at this speed with no resync (panda 45 km/h)
  C1_TKO_TPL_MAX_FRAMES = int(185. / DT_CTRL)
  C1_TKO_MAX_SPEED = 43 * CV.KPH_TO_MS
  C1_TKO_EXIT_MAX_SPEED = 48 * CV.KPH_TO_MS  # the ECM-led exit after a takeover (panda: VOLVO_C1_TKO_MAX_KPH + 5)
  # OP's Resume in its own hold: the hold (stage 4) this long first, the ECM in its hold (0x145 byte 0 bit 4, b9) and the
  # brake light off this long (OP's own standstill squeeze lights it, route 86; panda VOLVO_C1_BRAKE_LIGHT_HOLD_US 0.5 s)
  C1_TKO_RESUME_MIN_FRAMES = int(1.0 / DT_CTRL)
  C1_TKO_LIGHT_OFF_FRAMES = int(0.6 / DT_CTRL)
  # ...and OP's own launch request (Resume Assist, the green light) only once the ECM has been in b9 this long: route 99 L2
  # (544.02) launched 0.34 s into the ECM's b9 (it comes 3.1 s after every standstill), and the ECM answered with 12 b9/a1
  # re-holds in 0.76 s and dropped ACC at 2.9 km/h; L1/L3/L4 came 2.2-9.7 s into b9 and launched cleanly. Handoff 0.46
  C1_TKO_ECM_HOLD_MIN_FRAMES = int(1.0 / DT_CTRL)
  # The launch after the Resume (as the pull-away's DRIVE, v40_pullaway_spec.md): the request ramps C1_PA_PREP_REQ ->
  # C1_PA_REQ_MAX at one count per C1_PA_REQ_STEP_FRAMES (openpilot's own long sits in stopping/starting at a standstill),
  # then OP's long takes over at this speed or after this long; a planner braking a moving car ends it at once
  C1_TKO_LAUNCH_END_SPEED = 5 * CV.KPH_TO_MS
  C1_TKO_LAUNCH_MAX_FRAMES = int(6. / DT_CTRL)
  C1_TKO_RELEASE_MAX_FRAMES = int(1.5 / DT_CTRL)  # the Resume sent, the ECM still in its hold: no launch (stays held)
  # The launch's Resume marker (0x160 byte 0 bit 5, handoff 0.39): the active camera's ~0.3 s from a Resume (route 92 #5), only
  # while volvo_c1.h's VOLVO_C1_TKO_MARKER_US (2.0 s from the press) still allows it
  C1_TKO_MARKER_FRAMES = int(0.3 / DT_CTRL)
  C1_TKO_MARKER_PRESS_FRAMES = int(1.8 / DT_CTRL)
  # Where the full stop ends: below C1_FULLSTOP_PLAN_SPEED the planner's braking alone (the model's stop point, with
  # StarPilot's Stop Distance Adjustment), not the stop decel and C1_OP_STOP_BRAKE_FLOOR, which stopped the car 4-5 m short
  # (routes 00000040-42). The brake flags stay on (at least C1_FULLSTOP_MIN_WANT): the brake module ignored their return
  # after a release (route 0000003f).
  C1_FULLSTOP_PLAN_SPEED = 20 * CV.KPH_TO_MS
  C1_FULLSTOP_MIN_WANT = -0.1
  # ... except below C1_FULLSTOP_COMMIT_SPEED, where hudControl.stopDecel is the committed stop (volvo_stop_braking.COMMIT_V:
  # a distance that only shrinks, FULL_STOP_MARGIN_M, no 0.8 floor) and the planner can't ease it: route 7b at 512/636 s the
  # planner went positive at 5-7 km/h and OP let go 9-15 m before the line
  C1_FULLSTOP_COMMIT_SPEED = 15 * CV.KPH_TO_MS
  # Route 7c at 304.1 s (16.5 km/h, a stop sign): braking at -2.2 for a -0.24 want, the overshoot easing lifted OP's request
  # to +0.08, past C1_BRAKE_EXIT; brake mode and both flags went, and the brake module ignored their return 0.66 s later
  # (as route 0000003f): the car coasted at 13-9 km/h until the driver braked at the line. In a full stop the request never
  # rises above this, so the mode and the flags stay on through the whole stop, whatever the overshoot.
  C1_FULLSTOP_REQUEST_MAX = -0.08  # m/s^2: one 0x160 count below 0, under C1_BRAKE_EXIT
  # Route 7c at 392-397 s: the stop's request reached -1.6 at 36 km/h and the pressure built ~35/s for 4 s, to -3.3 m/s^2
  # with the request eased to -0.1: the car stopped ~25 m before the line. Routes 7b-7d, flags on, 25-60 km/h, median build:
  # request below -1.4 ~30/s, -1.4..-1.0 ~10/s, -1.0..-0.6 ~5/s; below 25 km/h it keeps building ~10-30/s whatever the
  # request, so a later ease can't take the pressure back. A full stop asks no deeper than this for the stop itself (the
  # planner wanting more for a lead, or a deep stop, still gets through).
  C1_FULLSTOP_REQUEST_MIN = -1.0  # m/s^2 request
  # C3 (its own flag file, a car park test): instead of the Cancel the camera sees the ECM's ACC state as off from OP's
  # stopping frames on (0x2C5 SpeedTargetACC 0, 0x2B5 byte 4 bit 0 clear; routes 00000041/42 active vs standby), as the
  # V60 port shows its camera ACC off, so it may take the stop as the driver's instead of faulting. Then the C2 hold.
  C1_OP_C3_FLAG = "/data/volvo_c1_c3"
  # C3 tail: after the hold ends (stage 5/0, controls dropped) OP keeps masking the ECM's ACC state (0x2C5/0x2B5/0x145) and
  # relaying 0x1B0 to the camera for this long. Routes 5e/5f: the ECM raised 0x145 byte0 bit 4 (0xB1) as the hold dropped and
  # kept it ~3 s; unmasked, the camera stored 0x30 byte3 = 0x08 and refused ACC for the rest of the drive (route 5d, which
  # only saw 0xA9, stayed resumable). volvo_c1.h allows it VOLVO_C1_C3_TAIL_US after OP's last C3 frame in the hold.
  C1_C3_TAIL_FRAMES = int(5. / DT_CTRL)
  C1_C3_TAIL_MAX_SPEED = 4 * CV.KPH_TO_MS  # under the panda's VOLVO_C1_FULLSTOP_KPH (5 km/h)
  # ECM-led exit (route 00000060): 0x145 byte 7 bits 1-0 are the ECM's own ACC state (0b11 engaged). The ECM is the ACC master
  # and in stock always drops ACC ~40 ms before the camera's 0x30 follows. The hold held 12.8 s, then the gas ended it and the
  # camera's standby reached the ECM while it was still engaged -> it refused the next Set for the drive ("ACC unavailable").
  # So when OP's standby hold ends with the ECM engaged, OP keeps the car's view of an active camera (the captured active 0x30,
  # the camera's 0x160 with its standby markers cleared, the hold's brake-mode 0x280) and presses Cancel until the ECM drops
  # ACC, at most this long or this fast. volvo_c1.h allows it VOLVO_C1_ECM_EXIT_US (1 s) / VOLVO_C1_ECM_EXIT_MAX_KPH (15 km/h).
  C1_ECM_EXIT_FRAMES = int(0.8 / DT_CTRL)
  C1_ECM_EXIT_MAX_SPEED = 12 * CV.KPH_TO_MS
  C1_ECM3_MAX_AGE_FRAMES = 10  # 0x145 is 50 Hz: older than this, the ECM's state is unknown (not engaged)
  # Early ECM hand-back (its own flag file, routes 64-68): in every hold the ECM either drops ACC (ff -> fe) before the camera's
  # own cancel ~1.2-1.6 s after the BCM latch (64/66: Set worked) or, still engaged, goes to b9 at latch +2.6 s and refuses the
  # next Set for the drive (65/67/68). The 0x270/0x355 masks didn't change that. In 64/66 the driver's light brake touch
  # (0x0F5 byte 3 bit 7, the brake light) made the ECM drop 0.55-0.59 s later. So OP presses the stock Cancel this long after
  # the latch, until the ECM drops ACC or for at most C1_EARLY_CANCEL_MAX_FRAMES, ending well before +1.2 s. Not when the brake
  # light is already on (the driver's touch does it). Hands-free, the BCM then lets go ~40 ms after the ECM's drop
  # (route 69; route 64's 3.04 s was the driver's foot).
  C1_OP_EARLY_CANCEL_FLAG = "/data/volvo_c1_early_cancel"
  C1_EARLY_CANCEL_DELAY_FRAMES = int(0.3 / DT_CTRL)
  C1_EARLY_CANCEL_MAX_FRAMES = int(0.5 / DT_CTRL)
  # Route 7c at 398.3 s: the only early Cancel of seven (routes 69, 7b, 7c, 7d) the ECM ignored, and the only one with a
  # lead at the hold (radar, 21 m, prob 0.88; the camera had no target): b9 at latch +2.58 s and Set refused for the drive.
  # The others dropped ACC 0.04-0.09 s into the Cancel. Still engaged this long into it, OP raises "tap the brake" (the
  # brake light makes the ECM drop 0.55-0.59 s later, routes 64/66); with a lead at the hold, from the Cancel's start.
  C1_EARLY_CANCEL_ALERT_FRAMES = int(0.2 / DT_CTRL)
  C1_TAP_BRAKE_MAX_FRAMES = int(2.5 / DT_CTRL)  # past the b9 at latch +2.6 s the alert has nothing left to save
  # how the car side tells selfdrived (another process) to show it: the file exists while the alert is on
  C1_TAP_BRAKE_ALERT_FILE = "/dev/shm/volvo_c1_tap_brake"
  # OP's own stop (_c1_fullstop stage 1 on, the start in CLOCK_MONOTONIC): selfdrived's "Hold the Brake / OP stopped at the
  # line" is for OP's stops only. Route 7f showed it through every stock hold (Set at 0 with the brake), and the driver read
  # it as the tap-the-brake alert
  C1_OP_STOP_FILE = "/dev/shm/volvo_c1_op_stop"
  # Route 7f at 465.5 s: the driver's Resume in a stock hold no pull-away window had opened in (the camera kept hydraulic flag
  # B the whole 18 s hold, so it never armed). The ECM left its hold, the camera's stopping bit kept the BCM's, and nothing
  # told the driver. Still held this long after a Resume pressed outside a window (a stock release takes ~0.1 s, route 6d),
  # OP shows "press gas to move" until the gas, motion, the hold's end or C1_PRESS_GAS_MAX_FRAMES
  C1_PRESS_GAS_DELAY_FRAMES = int(0.5 / DT_CTRL)
  C1_PRESS_GAS_MAX_FRAMES = int(4.0 / DT_CTRL)
  C1_PRESS_GAS_MOVING = 0.3  # m/s
  C1_PRESS_GAS_ALERT_FILE = "/dev/shm/volvo_c1_press_gas"
  # Route 9e at 424.42 (handoff 0.54 D): the driver's Resume launched OP's takeover off a stop sign the planner still stopped for
  # (stopBraking, longControlState stopping at -2.01), and selfdrived's stop handoff took the car not slowing at 2-15 km/h for
  # a stalled stop: "BRAKE! Risk of Collision" 1.0 s in. The car side keeps this file (its start in CLOCK_MONOTONIC) from the
  # takeover's launch until the stop it left is behind: the takeover's end, a new stop stage, C1_LAUNCH_MARK_END_SPEED (the
  # handoff's top), the planner out of that stop for C1_LAUNCH_MARK_LEFT_FRAMES, or C1_LAUNCH_MARK_MAX_FRAMES. selfdrived
  # skips the stall check meanwhile
  C1_LAUNCH_FILE = "/dev/shm/volvo_c1_launch"
  C1_LAUNCH_MARK_END_SPEED = 15 * CV.KPH_TO_MS
  C1_LAUNCH_MARK_MAX_FRAMES = int(15.0 / DT_CTRL)
  C1_LAUNCH_MARK_LEFT_FRAMES = int(0.5 / DT_CTRL)  # out of the stop this long without a break (9e: stopping through 425.4)
  # The camera's own ACC cancel while the car rolls (handoff 0.46): its 0x30 ACCStatusActive drops with a cancel code in byte 3
  # (0x10, or 0x08) above this speed. Routes 70-99: 24 such drops at 1.9-25.8 km/h, every one a real ACC drop (ECM fe), most
  # the no-target creep after a Resume (98 at 335.6, 99 at 408.2) that showed only as a quiet disengage. 0x08 without the
  # drop (17 times, the camera staying 8e/8f) is not a cancel. "TAKE CONTROL" until the brake, the gas, a standstill or the
  # max; never in OP's takeover (its own camera-only Cancel, b3 00) or with the driver already on the gas
  C1_CAM_CANCEL_MIN_SPEED = 1. * CV.KPH_TO_MS
  C1_CAM_CANCEL_CODES = 0x18  # 0x30 byte 3 bits 4 and 3 (the DBC's Byte_3_b7_2 holds bits 7-2: 0x06)
  C1_CAM_CANCEL_STOP_SPEED = 0.3  # m/s: stopped, the alert has nothing left to do
  C1_CAM_CANCEL_MAX_FRAMES = int(4.0 / DT_CTRL)
  C1_CAM_CANCEL_ALERT_FILE = "/dev/shm/volvo_c1_cam_cancel"
  # hold diagnostics (carcontroller _c1_hold_diag, logging only): a rise of the BCM's hold pressure (0x1B0 BrakePress0) this
  # far above its settled level, C1_HOLD_DIAG_SETTLE_FRAMES into the hold (route 92: holds flat at 0x70-0x8f, the pedal's
  # ramp +30-50 per 20 ms)
  C1_HOLD_DIAG_SETTLE_FRAMES = int(1.0 / DT_CTRL)
  C1_HOLD_DIAG_RISE = 48
  # FSM5 active replay: OP keeps its own 0x355 byte 5 alternation (0x55/0xAA) for this long after its last copy, longer than the
  # panda's VOLVO_C1_FSM5_MAX_GAP_US (0.25 s), so a copy the panda checks against OP's previous one always alternates
  C1_FSM5_PARITY_FRAMES = 100
  # Commanded stop test (its own flag file): a double-tap of the dash LKA switch, while OP long is active at
  # C1_CMD_STOP_MIN_KPH..C1_CMD_STOP_MAX_KPH with feet off and no lead, makes OP brake smoothly to a standstill and hold
  # (the full-stop stages + C3 double logic), independent of the planner's stop detection. It exists to test the latch
  # deterministically: the 3 drives on 2026-12-10 never reached standstill (planner dropped the stop / driver intervened),
  # so the hold never armed. Driver-commanded, so no phantom braking; gas, brake, a lead or another double-tap ends it.
  # Back on the vehicle page (op_cmd_stop_settings, handoff 0.36): retired in 27eec3b1b2, so route 91's double-taps did nothing
  C1_OP_CMD_STOP_FLAG = "/data/volvo_c1_cmd_stop"
  # Handoff 0.61: the validated V40 longitudinal / stop-and-go behaviour is ON whenever Alpha Longitudinal is on (the C1 car
  # side only runs with OP long + the brake-test permission), no flag files and no separate toggles: OP braking behind a lead
  # and for stops, deepening the camera's braking, OP's full stop + hold (camera AEB on the approach), the early ECM Cancel,
  # the <= 25 km/h scoped takeover (param 114) with its 33 km/h resync, and the green-light Resume launch. Their old flag
  # files are ignored (left on the device only for a rollback). Every other C1 flag file is a dormant dev hook with no UI.
  # Resume Assist with the E4 gates (handoff 0.62): a Resume in a traffic (stock) hold when the car queued right in front pulls
  # away, the same radar track still in view, the driver attentive, no stop ahead, and the camera locked on a target (0x30 8f
  # + a 0x270 lead) for the WHOLE hold (carcontroller._c1_ra_camera_ok)
  C1_RESUME_ASSIST_FLAG = "/data/volvo_c1_resume_assist"
  C1_ALPHA_LONG_CORE = frozenset((C1_OP_BRAKE_FLAG, C1_OP_STOP_BRAKE_FLAG, C1_OP_DEEPEN_FLAG, C1_OP_FULLSTOP_FLAG,
                                  C1_OP_FULLSTOP_HOLD_FLAG, C1_OP_EARLY_CANCEL_FLAG, C1_OP_TAKEOVER_FLAG, C1_GREEN_RESUME_FLAG,
                                  C1_RESUME_ASSIST_FLAG))
  # the flag files of the retired test toggles, deleted at every car start (interface.py) so none lingers without a switch
  C1_RETIRED_FLAGS = (C1_OP_PULLAWAY_STAGE_FLAG, C1_OP_PULLAWAY_P2_FLAG, C1_OP_PULLAWAY_P3_FLAG)
  C1_OP_NO_CLAMP_FLAG = "/data/volvo_c1_no_clamp"  # A/B test: disable only the creep clamp (does the firm end-braking make the camera fault?)
  C1_CMD_STOP_DECEL = -1.3  # m/s^2: the commanded decel on the approach (below C1_FULLSTOP_PLAN_SPEED the stop-point logic takes over)
  C1_CMD_STOP_MIN_KPH = 30.
  C1_CMD_STOP_MAX_KPH = 45.
  C1_LKA_DOUBLETAP_FRAMES = int(1.5 / DT_CTRL)  # two LKA-switch edges within this count = a double-tap
  C1_C2_CANCEL_FRAMES = 50  # the camera-only Cancel, while the camera is still active
  C1_C2_MAX_FRAMES = int(195. / DT_CTRL)  # OP ends the hold here, before the panda's 200 s, inside the 240 s factory limit
  # Template hygiene (as EUCD 9ca7a2a's fresh FSM3 template per engagement): the captured active 0x160/0x280/0x30/0x355
  # templates are this engagement's only. They're dropped once stock ACC is off with no OP hold or ECM-led exit running,
  # and a 0x30 byte 4 variant not seen for this long is dropped (volvo_c1.h refuses a replay older than VOLVO_C1_C2_MAX_US).
  C1_TPL_MAX_FRAMES = int(200. / DT_CTRL)
  C1_C2_END_FRAMES = 100
  C1_OP_STOP_BRAKE_MIN_SPEED = 15 * CV.KPH_TO_MS
  # Steady stop braking (route 0000002e: stops felt late): for a stop OP brakes at least at the steady decel that stops
  # at the line (hudControl.stopDecel, from the model's horizon), never gentler than C1_OP_STOP_BRAKE_FLOOR, still
  # within C1_OP_BRAKE_ACCEL_MIN. It also starts at the stop signal rather than waiting for the planner's -0.55.
  C1_OP_STOP_BRAKE_FLOOR = 0.8  # m/s^2
  # ... but a stop on its own (no lead braking, no commanded stop) only starts once hudControl.stopDecel or the planner
  # reaches C1_OP_STOP_ONSET_DECEL; until then the planner coasts. Starting at the first stop signal (75-82 m out, stopDecel
  # 0.89-0.95) stopped 20-37 m short of the line (routes 7c 392, 7f 283, 82 at 153/213: the horizon was right, the brake
  # module's own build set the distance, 37-57 m from 33-39 km/h). Replayed on those four: 1.3 leaves the gentlest build
  # (82 at 153, 0.94 m/s^2 average) ~3 m short, 1.4 reaches the line. Once started, the floor and the caps above apply.
  # stopDecel alone opens it: the controller's wound-up accel no longer does (routes 88-8c, handoff 0.28).
  C1_OP_STOP_ONSET_DECEL = 1.3  # m/s^2 of hudControl.stopDecel (v^2 / 2 (horizon - 6 m - v * 1 s))
  # ... with the stop C1_OP_STOP_ONSET_EXTRA_M nearer for the onset only (a 9 m margin instead of 6): ch3's horizon ends ~10 m
  # past where the car stops at the onset point (routes 8e-90), so at ~30 km/h stopDecel never reached 1.3 before the driver
  # did (8e at 126.9 s: a stop sign, 1.20 at most; with 9 m it starts at 128.8 s, 36 m out, 2.9 s before the driver). Once
  # braking, stopDecel keeps its 6 m: OP's full stops already end short of the line (8f 124.6, 8e 544 qcamera). 12 m would
  # bring back the night's 77-79 m onsets (88 at 323 s, 8c at 43 s; handoff 0.31 B3).
  C1_OP_STOP_ONSET_EXTRA_M = 3.
  C1_OP_STOP_MIN_DISTANCE = 5.  # m, volvo_stop_braking.MIN_STOP_DISTANCE_M
  # A stop on its own that OP already brakes for, below C1_OP_STOP_LATCH_SPEED, carries on when its signal drops out
  # (hudControl.stopBraking False): route 83 at 515.3 s the model's horizon jumped 54 -> 73-85 m at 30 km/h, StarPilot's
  # light detector let go, Enhanced Stop's model stop cleared (light_cleared, 0.5 s) and CEM fell to cem_hold, at 21.4 km/h
  # ~4 m from the line; OP let go and only the driver's brake stopped the car (the same sign at 393 s kept its signal and
  # stopped 1.7 m short). The floor and the full stop's logic stay on; gas, brake, Cancel, camera braking, a lead taking
  # over or the signal's return end it, and C1_OP_STOP_LATCH_FRAMES bounds it (0.8 m/s^2 stops from 30 km/h in ~4.2 s).
  C1_OP_STOP_LATCH_SPEED = 30 * CV.KPH_TO_MS
  C1_OP_STOP_LATCH_FRAMES = int(6. / DT_CTRL)
  # ... and only while still rolling: at a standstill the signal dropping is the light turning green, not a dropout (route 9c
  # at 487.47 latched at -0.0 km/h in OP's hold, handoff 0.51 D2). The hold itself never needed the latch
  C1_OP_STOP_LATCH_MIN_SPEED = 0.5 * CV.KPH_TO_MS
  # Once braking, OP keeps on below C1_OP_BRAKE_MIN_SPEED / C1_OP_STOP_BRAKE_MIN_SPEED down to C1_LONG_HANDOFF_MIN_SPEED
  # (route 00000030 at 378.7 s: OP let go at 18.8 km/h behind a slowing car while the camera asked to accelerate; FCW,
  # the driver braked hard). Below C1_LONG_HANDOFF_SPEED the handoff hands a stop the camera won't make to the driver.
  # Deeper braking, to C1_OP_BRAKE_DEEP_MIN (tested in 2c stage 1, "firm"), for the rest of that braking once a stop
  # needs more than C1_OP_STOP_DEEP_FROM (route 00000030 at 283 s: seen 61 m out at 40 km/h) or the planner wants more
  # than C1_OP_BRAKE_DEEP_MIN (route 00000030 at 378 s: -2.6 wanted).
  C1_OP_BRAKE_DEEP_MIN = -2.0  # m/s^2
  C1_OP_STOP_DEEP_FROM = 1.5  # m/s^2 of hudControl.stopDecel
  # Handback: the camera drops its brake flags while its request still eases up from below C1_LONG_ACCEL_MIN (engine
  # braking). If OP may brake and wants at least C1_OP_TAKEOVER_MARGIN more than that request, OP brakes at once
  # instead of waiting for the camera's request to rise (route 00000031 at 387.5 s: pressure fell to 0 for 0.7 s with
  # OP's plan at -2.4 behind a slowing car).
  C1_OP_TAKEOVER_MARGIN = 0.2  # m/s^2
  # ... but never within this long of the camera's own hydraulic braking ending. Route 00000035 at 848.6 s: as the camera
  # released (its flags and ACCStatusTracking off for a frame before OP's relay set it again) OP's braking carried on; the
  # brake module had ended the ACC braking (0x1B0 status 5 -> 1, pressure to 0) and ignored it, the ECM flagged (0xB0
  # byte 2 bit 2) and the camera cancelled with its fault (FSM0 byte 3 0x10), ACC unavailable until an ignition cycle.
  # The brake module was back to idle (status 0) 1.3 s after the release. OP may still engine-brake meanwhile.
  C1_CAM_RELEASE_GUARD_FRAMES = 150
  # Easing in: OP's braking from cruising builds pressure 1.4-2.5 s after its request, but 0.26-0.5 s once the car
  # already slows (routes 2e-31; the camera engine-brakes first, then adds its flags). So once the plan expects braking
  # behind a lead (hudControl.planAccelAhead below C1_EASE_IN_FROM), OP engine-brakes first: brake mode without the
  # hydraulic flags at C1_LONG_ACCEL_MIN, as the camera does. No brake lights; it ends once the plan clears C1_EASE_IN_EXIT.
  # Routes 0000003b/3c: at -0.4 the look-ahead hovered on the threshold in traffic and the ease-in switched 45 times in
  # 2 min, at times while the plan accelerated (+0.4), flipping 0x280 between brake, coast and drive (28 a minute, jerky
  # braking and accel). It starts below C1_EASE_IN_FROM with the plan not accelerating, lasts at least
  # C1_EASE_IN_MIN_FRAMES and ends once the look-ahead has been above C1_EASE_IN_EXIT for C1_EASE_IN_CLEAR_FRAMES.
  C1_EASE_IN_FROM = -0.6  # m/s^2
  C1_EASE_IN_MIN_FRAMES = 100
  C1_EASE_IN_CLEAR_FRAMES = 50
  # ... and ahead of a mapped traffic light (hudControl.signalAhead, OpenStreetMap on the device): with OP Braking for
  # stops, no lead, within C1_SIGNAL_EASE_M of the light and the plan starting to slow (look-ahead below
  # C1_SIGNAL_EASE_FROM, a hint the model sees a stop), engine braking before the stop signal comes (routes 37/38/3e:
  # red lights seen 4-5 s out, the brakes then 2-3 s late). Green lights don't slow the plan.
  C1_SIGNAL_EASE_M = 150.
  C1_SIGNAL_EASE_FROM = -0.3  # m/s^2
  C1_SIGNAL_EASE_EXIT = -0.1
  # OP braking's overshoot limiter drops the hydraulic flags only this much past the target. Below it the request is only
  # eased: route 00000032 at 230.5 s, flags dropped at 0.36 past -1.14 vented the pressure (65 -> 0) and it took 2 s
  # to come back with OP asking -1.6 to -1.9. The LKA brake test keeps C1_BRAKE_TEST_OVERSHOOT.
  C1_OP_BRAKE_OVERSHOOT = 0.8  # m/s^2 (route 0000001b: -0.96 asked, -2.4 reached)
  C1_EASE_IN_EXIT = -0.3
  # OP's braking follows the long controller's accel, but never more than this below the plan's own target
  # (hudControl.planAccel). Above the set speed OP may only coast, so the controller winds up (routes 00000037/38: set
  # speed 33-42 km/h at 50-54 km/h after the gas, -2.8 to -3.5 commanded against a -1.2 plan); a red light's stop braking
  # then started at the -2.0 cap ("deep") instead of the steady stop decel the stop signs used (route 00000031 at 166 s).
  C1_PLAN_WINDUP_MARGIN = 0.3  # m/s^2
  # Stopped lead (hudControl.stoppedLeadDecel): behind a lead OP brakes at least at the steady decel that brings the car to
  # 30 km/h 35 m before it, for the FSM to finish the stop and hold, while the plan agrees (below C1_STOPPED_LEAD_PLAN)
  # so a parked car the model doesn't stop for is left alone. Deeper than -1.5 as for stops (C1_OP_STOP_DEEP_FROM).
  C1_STOPPED_LEAD_PLAN = -0.3  # m/s^2
  # Lead braking carries on through a lead dropout this long while the plan still wants to brake (route 00000037 at
  # 122.8 s: cars queued at a red light lost for a moment, OP let go just as the pressure came)
  C1_OP_LEAD_HOLD_FRAMES = 150
  # City Safety: the camera's collision warning (FSM0 byte 3 bits 1-0) hands its frames back for this long (volvo_c1.h
  # VOLVO_C1_CAM_ALERT_HOLD_US refuses OP's meanwhile)
  C1_CAM_ALERT_FRAMES = 300
  C1_BRAKE_TEST_EASE = 0.5  # m/s^2
  C1_BRAKE_TEST_PRESSURE_SEEN = 10  # 0x1B0 BrakePress0 counts: pressure has started building
  # Test 5: while the camera brakes, 0x280 byte 5 (SpeedTarget) is the speed it brakes towards (about the lead's speed,
  # 0 when stopping hard; routes 13/16) instead of its cruising target. OP's brake frames send the test's end speed.
  # volvo_c1.h never lets it go below the current speed - 17 km/h.


@dataclass
class VolvoCarDocs(CarDocs):
  package: str = "Pilot Assist & Adaptive Cruise Control"
  car_parts: CarParts = field(default_factory=CarParts.common([CarHarness.custom]))


@dataclass
class VolvoSPAPlatformConfig(PlatformConfig):
  dbc_dict: DbcDict = field(default_factory=lambda: {
    Bus.main: 'volvo_mid_1',
    Bus.party: 'volvo_mid_1',
    Bus.pt: 'volvo_front_1_spa',
  })


@dataclass
class VolvoC1PlatformConfig(PlatformConfig):
  # Delphi ESR tracks (0x500..0x53F, 20 Hz) are on bus 1; read-only, nothing is sent to the radar.
  dbc_dict: DbcDict = field(default_factory=lambda: {
    Bus.pt: 'volvo_v40_2017_pt',
    Bus.cam: 'volvo_v40_2017_pt',
    Bus.radar: 'ESR',
  })


@dataclass
class VolvoEUCDPlatformConfig(PlatformConfig):
  dbc_dict: DbcDict = field(default_factory=lambda: {Bus.pt: 'volvo_v60_2015_pt', Bus.radar: 'ESR'})


class CAR(Platforms):
  VOLVO_V40 = VolvoC1PlatformConfig(
    [VolvoCarDocs("Volvo V40 2013-19")],
    CarSpecs(
      mass=1610,
      wheelbase=2.647,
      steerRatio=14.7,
      centerToFrontRatio=0.44,
      minSteerSpeed=1.0 * CV.KPH_TO_MS,
    ),
  )

  VOLVO_XC40_RECHARGE = VolvoSPAPlatformConfig(
    [VolvoCarDocs("Volvo XC40 Recharge 2021-23")],
    CarSpecs(
      mass=2170,
      wheelbase=2.702,
      steerRatio=15.8,
      centerToFrontRatio=0.52,
    ),
  )

  VOLVO_S60_RECHARGE = VolvoSPAPlatformConfig(
    [VolvoCarDocs("Volvo S60 Recharge 2024")],
    CarSpecs(
      mass=2020,
      wheelbase=2.872,
      steerRatio=16.2,
      centerToFrontRatio=0.516,
    ),
  )

  POLESTAR_2 = VolvoSPAPlatformConfig(
    [VolvoCarDocs("Polestar 2 2020-25")],
    CarSpecs(
      mass=2123,
      wheelbase=2.735,
      steerRatio=15.8,
      centerToFrontRatio=0.52,
    ),
  )

  VOLVO_V60 = VolvoEUCDPlatformConfig(
    [VolvoCarDocs("Volvo V60 2010-18")],
    # minSteerSpeed stays 0: EUCD_MIN_STEER_SPEED is the port's limit, above 0 an alert fires at every first stop
    CarSpecs(mass=1750, wheelbase=2.776, steerRatio=15.0, centerToFrontRatio=0.44, minSteerSpeed=0.),
  )

# The V60's CAN fingerprint is not exhaustive: it is identified by its engine FW. The others by CAN only.
VOLVO_VERSION_REQUEST = bytes([uds.SERVICE_TYPE.READ_DATA_BY_IDENTIFIER]) + p16(0xf1a2)
VOLVO_VERSION_RESPONSE = bytes([uds.SERVICE_TYPE.READ_DATA_BY_IDENTIFIER + 0x40]) + p16(0xf1a2)
FW_QUERY_CONFIG = FwQueryConfig(
  requests=[Request([VOLVO_VERSION_REQUEST], [VOLVO_VERSION_RESPONSE], bus=0, brand_query_only=True)],
  fw_version_regex=br"[0-9]{8} [A-Z]{2}\x00{13}",
)

DBC = CAR.create_dbc_map()


def volvo_c1_aol_allowed(lka_state: bool, acc_on: bool) -> bool:
  # Always on lateral needs the dash LKA switch on and stock ACC switched on (standby or active, FSM0 ACCStatusOnOff).
  # With the ignition on and ACC still off (0x30 byte 7 = 0x88) the LKA bit alone is not enough.
  return lka_state and acc_on


def volvo_c1_stock_acc_owns_cruise(car_fingerprint, pcm_cruise: bool, controls_enabled: bool) -> bool:
  # V40 is lateral-only: stock ACC owns speed, so OP never needs to cancel it. A cancel sent after OP disengages
  # (for example when stock ACC braking trips the brake-pressure bits) can drop stock ACC.
  # A driver brake still drops stock ACC by itself.
  return car_fingerprint == CAR.VOLVO_V40 and pcm_cruise and not controls_enabled


# CCButtons (0x10) signals other than the button bits in byte 7: the CEM's own bytes 0-6. A Resume that repeats them
# looks like a real press; the panda only lets it through if they equal the last stock frame it saw.
C1_BUTTON_STOCK_SIGNALS = ("byte0", "byte1", "byte2", "byte3", "byte4", "byte5", "byte6",
                           "ACCMinusBtn", "TimeGapIncreaseBtn", "TimeGapDecreaseBtn")


def volvo_c1_acc_owns_brake(brake_status: int, brake_hold: bool, acc_active: bool) -> bool:
  """True while stock ACC (not the driver) is braking or holding the car, so the 0x55 pressure bits are not a pedal.
  Mirrors volvo_c1_update_brake_pressed() in volvo_c1.h.
  0x1B0 byte 2: 0xA5 = ACC braking (status 5, always ACC), 0xA1 = just before/after a braking event (status 1),
  0xE0/0xE1 = ACC holding at standstill (hold bit). 0xA1 and the hold bit only count while ACC is active (0x30 byte 7 bit 2)."""
  return brake_status == 5 or (acc_active and (brake_status == 1 or brake_hold))


# After ACC braking ends its pressure bleeds off for up to ~0.7 s: while ACC stays active the pressure bits keep counting
# as ACC's this long (100 Hz frames) after ACC last owned the brake. Mirrors VOLVO_C1_ACC_BRAKE_GRACE_US in volvo_c1.h.
C1_ACC_BRAKE_GRACE_FRAMES = 100


def volvo_c1_feature_on(path: str, alpha_long: bool = True) -> bool:
  """A C1 feature: the Alpha Longitudinal core (CarControllerParams.C1_ALPHA_LONG_CORE) is on with OP long, anything else
  only with its dev flag file."""
  if path in CarControllerParams.C1_ALPHA_LONG_CORE:
    return alpha_long
  import os
  return os.path.exists(path)
