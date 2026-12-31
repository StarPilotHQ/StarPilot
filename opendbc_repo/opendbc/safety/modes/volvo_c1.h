#pragma once
#include "opendbc/safety/declarations.h"
// The V40 powertrain bus is bus 0 and its forward-camera bus is bus 2; bus 1 is unused by this port.
// 7.1.2 names them VOLVO_C1_PT_BUS / VOLVO_C1_CAM_BUS. The C1 code here still uses VOLVO_MAIN_BUS / VOLVO_PARTY_BUS,
// which volvo_cma.h (included after this file) redefines as exactly `0U` / `2U`. Keep both, and keep these literal:
// a different token sequence (even VOLVO_C1_PT_BUS) is a redefinition error under -Werror.
#define VOLVO_C1_PT_BUS 0U  // powertrain bus
#define VOLVO_C1_CAM_BUS 2U  // forward-camera bus
#define VOLVO_C1_BUTTONS 0x10U
#define VOLVO_C1_FSM_0 0x30U
#define VOLVO_C1_FSM_1 0xD0U
#define VOLVO_C1_PSCM_1 0x125U
#define VOLVO_C1_PEDAL_AND_BRAKE 0x55U
#define VOLVO_C1_SPEED 0x150U
#define VOLVO_C1_TCM_0 0x40U
#define VOLVO_C1_BRAKE_MESSAGES 0x1B0U  // BrakeMessages: byte 2 = BrakeStatus (bits 0-2) + hold flag (bit 6)
#define VOLVO_C1_CEM_0 0x210U  // CEM0, dash LKA switch
#define VOLVO_C1_ACC_REQUEST 0x160U  // camera ACC accel request and hydraulic brake flags
#define VOLVO_C1_ACC_MODE 0x280U  // camera ACC mode and traction
#define VOLVO_C1_FSM_3 0x270U  // camera FSM3: byte 6 bit 0 = the camera's own ACC cancel (see volvo_c1_fsm3_mask_on)
#define VOLVO_C1_FSM_5 0x355U  // camera FSM5: byte 0 bit 2 = ACC on but not engaged (see volvo_c1_fsm5_mask_on)
#define VOLVO_C1_PARAM_LONG 16U  // experimental OP longitudinal, drive and coast only
#define VOLVO_C1_PARAM_BRAKE_TEST 32U  // test branch only, with LONG: OP's own light braking for the button-triggered brake test
#define VOLVO_C1_PARAM_TAKEOVER 64U  // c1v40noaeb, with BRAKE_TEST: the camera (FSM AEB) in standby for OP's low-speed stop and launch
#define VOLVO_C1_PARAM_PULLAWAY 128U  // test, with BRAKE_TEST and not TAKEOVER: OP's drive-off from a camera-led no-lead hold
#define VOLVO_C1_BRAKE_LIGHT 0xF5U  // wheelspeed0: byte 3 bit 7 = BrakeLight, bit 6 its inverse
#define VOLVO_C1_ECM4 0x28CU  // ECM4: byte 1 bit 6 = the ECM's driver override (pedal demand above ACC's, routes 77/78)
#define VOLVO_MAIN_BUS 0U
#define VOLVO_PARTY_BUS 2U
_Static_assert((VOLVO_MAIN_BUS == VOLVO_C1_PT_BUS) && (VOLVO_PARTY_BUS == VOLVO_C1_CAM_BUS), "C1 bus aliases drifted");
#define VOLVO_C1_ANGLE_DEG_TO_CAN 22.753128F
#define VOLVO_C1_MAX_ANGLE_CAN 8189
#define VOLVO_C1_RELAY_ANGLE_TOLERANCE 2
static int volvo_c1_pscm_angle(const CANPacket_t *msg) {
  const uint32_t raw_angle = ((uint32_t)msg->data[5] << 8U) | (uint32_t)msg->data[6];
  return (int)raw_angle - 32768;
}

static int volvo_c1_fsm_angle(const CANPacket_t *msg) {
  const uint32_t raw_angle = (((uint32_t)msg->data[4] & 0x3FU) << 8U) | (uint32_t)msg->data[5];
  return (int)raw_angle - 8192;
}

static uint8_t volvo_c1_fsm_checksum(const CANPacket_t *msg) {
  const unsigned int angle_raw = (((unsigned int)msg->data[4] & 0x3FU) << 8U) | (unsigned int)msg->data[5];
  const unsigned int direction = (unsigned int)msg->data[7] & 0x3U;
  const unsigned int checksum_sum = ((unsigned int)msg->data[3] + direction + angle_raw + (angle_raw >> 8U)) & 0xFFU;
  const unsigned int inverted_checksum = checksum_sum ^ 0xFFU;
  return (uint8_t)inverted_checksum;
}

// Stock ACC braking, and its standstill hold, trip the same pressure bits in 0x55 as the driver's
// pedal. 0x1B0 byte 2 tells them apart: 0xA5 (BrakeStatus 5) is ACC braking and never appears for the
// pedal; 0xA1 (status 1) is just before/after a braking event and 0xE0/0xE1 (bit 6, the hold flag) is
// ACC holding the car at standstill, both only while stock ACC is active (0x30 byte 7 bit 2). The
// pressure bits are ignored while ACC owns the brake. When the driver taps the pedal, ACC cancels and the
// state clears within about a frame, which brings the pedal back at once. 0x1B0 is in the rx checks, so
// losing it invalidates controls instead of leaving the mask stuck. Mirrors volvo_c1_acc_owns_brake().
// The pressure ACC built bleeds off for up to ~0.7 s after the status clears (route 0000001b at 89.3 s: status 0 with
// pressure 125). While ACC stays active the pressure bits keep counting as ACC's for VOLVO_C1_ACC_BRAKE_GRACE_US after
// ACC last owned the brake. A driver's tap cancels ACC, which ends the grace at once.
#define VOLVO_C1_ACC_BRAKE_GRACE_US 1000000U
static bool volvo_c1_pressure_bits = false;
static unsigned int volvo_c1_brake_status = 0U;
static bool volvo_c1_brake_hold = false;
static uint32_t volvo_c1_brake_hold_ts = 0U;  // the hold's rising edge
static bool volvo_c1_acc_active = false;
static bool volvo_c1_cam_clean_raw = false;  // the camera's last 0x30: ACC active, byte 3 (cancel reason) zero
static uint32_t volvo_c1_cam_clean_ts = 0U;
// Phase C2 hold (brake test permission only): the camera faults ~0.5 s after a standstill it didn't command (route
// 00000040). After OP's own full stop it is cancelled (Cancel to it only) and, while it shows standby, OP tells the car
// ACC is still active and holding (0x30 with ACCStatusActive, the hold frames), as the V60 port shows its camera standby
// for OP's stop. Entered only on the camera's drop to standby within VOLVO_C1_C2_ARM_US of OP's stopping frames at a
// standstill; ends for good on the gas, any movement, the collision warning, OP's frames stopping, the camera back on, or
// VOLVO_C1_C2_MAX_US. Controls stay allowed meanwhile (openpilot stays engaged); at the end they drop.
#define VOLVO_C1_C2_ARM_US 1500000U
#define VOLVO_C1_C2_MAX_US 200000000U  // 200 s hold cap, within the V40's 240 s factory service-brake limit (no electric-PB takeover)
static bool volvo_c1_fullstop_sent = false;
static uint32_t volvo_c1_fullstop_ts = 0U;
static bool volvo_c1_c2_hold = false;
static uint32_t volvo_c1_c2_ts = 0U;
static bool volvo_c1_c2_stopped = false;  // the car has been at a standstill in the hold (C3 enters it just before)
static bool volvo_c1_acc_braked = false;

static bool volvo_c1_tko_active = false;  // see VOLVO_C1_PARAM_TAKEOVER

static void volvo_c1_update_brake_pressed(void) {
  static uint32_t volvo_c1_acc_brake_ts = 0U;
  // the takeover's own stop and hold too: OP owns ACC there with the camera in standby (c1v40noaeb: without it the BCM's
  // hold read as the driver's pedal and ended the takeover at the latch)
  const bool acc_owns_brake = (volvo_c1_brake_status == 5U) ||
                              ((volvo_c1_acc_active || volvo_c1_c2_hold || volvo_c1_tko_active) &&
                               ((volvo_c1_brake_status == 1U) || volvo_c1_brake_hold));
  if (acc_owns_brake) {
    volvo_c1_acc_braked = true;
    volvo_c1_acc_brake_ts = microsecond_timer_get();
  }
  const bool grace = (volvo_c1_acc_active || volvo_c1_tko_active) && volvo_c1_acc_braked &&
                     (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_acc_brake_ts) <= VOLVO_C1_ACC_BRAKE_GRACE_US);
  safety.brake_pressed = volvo_c1_pressure_bits && !acc_owns_brake && !grace;
}

// Resume button (0x10 byte 7 = 0x20) for stop and go. Stock ACC holds the car at standstill (0x1B0 hold flag)
// and waits for the driver's Resume once the lead has been gone a while. A Resume frame is only let through
// while stock ACC is active and holding, the car is stationary, controls are allowed and the driver is not on
// the pedals, and at most VOLVO_C1_RESUME_MAX_FRAMES per hold. The budget is restored when the hold ends, the
// car moves or ACC drops, so one hold gets one burst.
#define VOLVO_C1_RESUME_MAX_FRAMES 40U  // 0.4 s at 100 Hz, the car side sends 0.3 s
static unsigned int volvo_c1_resume_budget = 0U;

// Auto Brake Hold (brake test permission, the car side's /data/volvo_c1_auto_hold): the driver stops in D with ACC on in
// standby and keeps the foot on the brake; OP presses Set for them, as the driver's own Set at 0 km/h with the brake on latches
// the stock hold (routes 5d-99: 219 of 229 such presses engaged into b9/ff, 10 ignored, never f9). Only Set (0x10 byte 7 =
// 0x80) with the stock frame's bytes, at a standstill, the brake light on, in D, the ECM in plain standby, nothing of OP's own
// stop, hold, takeover or pull-away running, no pedal but the brake. One press per stop: VOLVO_C1_AUTO_SET_MAX_FRAMES, spent
// for good once the ECM engages or holds at the stop, restored only above VOLVO_C1_AUTO_SET_REARM_KPH, so a driver who leaves
// the hold with the brake (ECM fe 0.55 s after the light) or Cancel isn't put back into it at the same stop.
#define VOLVO_C1_AUTO_SET_MAX_FRAMES 30U  // 0.3 s at 100 Hz, the car side sends 0.2 s
#define VOLVO_C1_AUTO_SET_REARM_KPH 1.5f
static unsigned int volvo_c1_auto_set_budget = 0U;

// Brake light (0x0F5 byte 3 bit 7; bit 6 is its inverse, 50 Hz on routes 6d/71). In ACC's standstill hold the pressure bits
// count as ACC's (volvo_c1_update_brake_pressed), so brake_pressed can't see a foot on the pedal there; the brake light can
// (routes 6d/70: off through the stock hold with the feet off). It counts as on for VOLVO_C1_BRAKE_LIGHT_HOLD_US after a
// frame that shows it on or is implausible (bit 7 == bit 6), and while its frames are missing.
#define VOLVO_C1_BRAKE_LIGHT_HOLD_US 500000U
#define VOLVO_C1_BRAKE_LIGHT_MAX_AGE_US 100000U
static bool volvo_c1_brake_light_seen = false;  // any 0x0F5 frame
static uint32_t volvo_c1_brake_light_rx_ts = 0U;
static bool volvo_c1_brake_light_on = false;  // a frame with the light on (or implausible)
static uint32_t volvo_c1_brake_light_ts = 0U;
static bool volvo_c1_brake_light_now = false;  // the last frame: light on and plausible (bit 6 its inverse), Auto Brake Hold

static bool volvo_c1_brake_light_recent(void) {
  const uint32_t now = microsecond_timer_get();
  const bool stale = !volvo_c1_brake_light_seen ||
                     (safety_get_ts_elapsed(now, volvo_c1_brake_light_rx_ts) > VOLVO_C1_BRAKE_LIGHT_MAX_AGE_US);
  const bool on = volvo_c1_brake_light_on &&
                  (safety_get_ts_elapsed(now, volvo_c1_brake_light_ts) <= VOLVO_C1_BRAKE_LIGHT_HOLD_US);
  return stale || on;
}

// Pull-away window states (see volvo_c1_pa_update). Declared here for the Resume rule.
#define VOLVO_C1_PA_IDLE 0U
#define VOLVO_C1_PA_PREP 1U
#define VOLVO_C1_PA_RELEASE 2U
#define VOLVO_C1_PA_DRIVE 3U
#define VOLVO_C1_PA_DONE 4U
#define VOLVO_C1_PA_PREP_RESUME_US 200000U  // PREP frames before OP's own Resume
static bool volvo_c1_pullaway = false;
static uint8_t volvo_c1_pa_state = VOLVO_C1_PA_IDLE;
static uint32_t volvo_c1_pa_ts = 0U;  // the current phase's start

static void volvo_c1_resume_rearm(void) {
  if (!volvo_c1_brake_hold || !(volvo_c1_acc_active || volvo_c1_tko_active) || safety.vehicle_moving) {
    volvo_c1_resume_budget = VOLVO_C1_RESUME_MAX_FRAMES;
  }
}

static bool volvo_c1_tko_resume_ok(void);

static bool volvo_c1_resume_allowed(void) {
  // in the pull-away's PREP only after the camera's stopping bit has been off the car for a while
  const bool pa_ok = (volvo_c1_pa_state != VOLVO_C1_PA_PREP) ||
                     (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_pa_ts) >= VOLVO_C1_PA_PREP_RESUME_US);
  // a stock hold (the camera active) or the takeover's own hold (volvo_c1_tko_resume_ok: the ECM engaged and holding)
  const bool owner_ok = volvo_c1_acc_active || volvo_c1_tko_resume_ok();
  const bool ok = safety.controls_allowed && owner_ok && volvo_c1_brake_hold && !safety.vehicle_moving &&
                  !safety.gas_pressed && !safety.brake_pressed && !volvo_c1_brake_light_recent() && pa_ok && (volvo_c1_resume_budget > 0U);
  if (ok) {
    volvo_c1_resume_budget--;
  }
  return ok;
}

// The last stock CCButtons frame the CEM sent on the car side. A Resume built from it looks like a real button
// press on the bus (the stream keeps its own bytes and only byte 7 changes). Bytes 1-6 must equal this frame when the
// Resume carries stock bytes; byte 0 toggles a bit every few frames and byte 7 is the button itself. Read through the
// optional RX hook, so it is not an rx check and cannot invalidate controls.
static uint8_t volvo_c1_buttons_stock[8] = {0};
static bool volvo_c1_buttons_stock_valid = false;

static bool volvo_c1_buttons_match_stock(const CANPacket_t *msg) {
  bool match = volvo_c1_buttons_stock_valid;
  for (unsigned int i = 1U; i < 7U; i++) {
    match = match && (msg->data[i] == volvo_c1_buttons_stock[i]);
  }
  return match;
}

// Optional V40 always on lateral profile: lateral without ACC engaged, with the driver's LKA switch on and stock ACC
// switched on (standby or active), in drive. Host requests never create permission: they only narrow it.
#define VOLVO_C1_AOL_GEAR_MAX_AGE_US 300000U
static bool volvo_c1_long = false;  // param flag 16, experimental OP longitudinal
static bool volvo_c1_aol_enabled = false;
static bool volvo_c1_aol_lka_on = false;
static bool volvo_c1_aol_drive = false;
static bool volvo_c1_aol_gear_seen = false;
static uint32_t volvo_c1_aol_gear_ts = 0U;

static void volvo_c1_aol_reset(void) {
  volvo_c1_aol_lka_on = false;
  volvo_c1_aol_drive = false;
  volvo_c1_aol_gear_seen = false;
  volvo_c1_aol_gear_ts = 0U;
}

static uint8_t volvo_c1_aol_request(void) {
  uint8_t request = 0U;
  if (safety.heartbeat_engaged && aol_rx_healthy() && !safety.safety_rx_checks_invalid && !safety.relay_malfunction &&
      (safety_get_ts_elapsed(microsecond_timer_get(), safety.aol_host_request_ts) <= AOL_HOST_REQUEST_TIMEOUT_US)) {
    request = safety.aol_host_axis_mask;
  }
  return request;
}

static uint8_t volvo_c1_aol_permission(void) {
  const uint8_t request = volvo_c1_aol_request();
  uint8_t permission = 0U;
  const bool drive = volvo_c1_aol_gear_seen && volvo_c1_aol_drive &&
    (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_aol_gear_ts) <= VOLVO_C1_AOL_GEAR_MAX_AGE_US);
  // Engaged stock ACC keeps steering as before; without it the LKA switch and the ACC main are both needed.
  if (drive && (safety.controls_allowed || (safety.acc_main_on && volvo_c1_aol_lka_on))) {
    permission = request & 1U;
    // The longitudinal axis only with OP long and engaged stock ACC (route 00000024: without it openpilot never ran
    // OP long once AOL was on). It only reports eligibility: OP's ACC frames still need volvo_c1_long_allowed.
    if (volvo_c1_long && safety.controls_allowed) {
      permission |= request & 2U;
    }
  }
  return permission;
}

// Experimental OP longitudinal (param flag 16), drive and coast only. Stock ACC stays engaged and keeps the brakes.
// OP's 0x160/0x280 must be one of the camera's frames from the last 100 ms with only the request (0x160 byte 7 bits
// 6-0) or the mode and traction (0x280 byte 6 bits 1-0, byte 7) replaced, so the hydraulic brake flags and the masked
// copies always come from the camera. While the camera brakes (0x160 brake flags, 0x280 brake mode) only its frame,
// unchanged, may go out. The camera's frames stop at the panda only while OP may send its own.
#define VOLVO_C1_CAM_FRAMES 5U
#define VOLVO_C1_CAM_FRAME_MAX_AGE_US 100000U
#define VOLVO_C1_LONG_REQUEST_MIN (-7)  // counts from 64 at ~0.08 m/s^2: -0.56, short of the camera's brake mode
#define VOLVO_C1_LONG_REQUEST_MAX 25    // +2.0 m/s^2
// Brake test (param flag 32): OP may also send brake mode (traction 0) and both hydraulic flags, together and only with
// a request at or below zero, down to VOLVO_C1_BRAKE_TEST_REQUEST_MIN, and still only while the camera isn't braking.
// -16 counts (-1.28) is about -1.0 m/s^2 actual on the camera's own braking (0.084/count + 0.28, routes 12/13/16).
// Step 2c stage 1 (v40op2c): -28 counts (-2.24), the brake table's -2.2 request for -2.0 actual, the deepest test.
#define VOLVO_C1_BRAKE_TEST_REQUEST_MIN (-28)
#define VOLVO_C1_FULLSTOP_KPH 5.0f   // Phase C: OP's stopping bit only below this
// the hold's request with flag B only (the standstill): the camera's own holds send -1 (route 77, 102 s, no lead) or -2 counts
// (8e, a lead), never 0; every OP hold that sent exactly 0 was dropped by the ECM after 6-15 s (60/65/67/8f, handoff 0.31)
#define VOLVO_C1_HOLD_REQUEST_MIN (-2)
// OP's braking target (0x280 byte 5) is never below the current speed less this (the car code sends start speed - 15;
// 2 km/h margin for speed jitter), so a bug can't send the camera's hard-stop target of 0-2
#define VOLVO_C1_BRAKE_TARGET_MAX_DROP_KPH 17
#define VOLVO_C1_LONG_TRACTION_MAX 186U  // drive traction for +2.0 m/s^2 (93 per m/s^2)
typedef struct {
  uint8_t data[VOLVO_C1_CAM_FRAMES][8];
  uint32_t ts[VOLVO_C1_CAM_FRAMES];
  bool valid[VOLVO_C1_CAM_FRAMES];
  uint8_t index;
} VolvoC1CamFrames;
static bool volvo_c1_brake_test = false;
// PoC (VOLVO_C1_PARAM_TAKEOVER): leomonde's V60 method. The FSM faults on a standstill it didn't command while ACC is
// active, so OP keeps the camera in standby for the WHOLE drive (the driver "disables ACC"); the camera then never sees
// ACC-active-and-stopped and never faults. Stock emergency braving (City Safety/AEB) is in that camera, so it is OFF the
// whole drive, like openpilot longitudinal on Honda/Acura (CMBS). OP owns ACC: it sends the car 0x30 ACCStatusActive and
// generates the 0x160/0x280 commands, validated by numeric limits (no live active template, the camera being standby).
// Controls are held by volvo_c1_tko_active (not the camera's ACC status) and drop on the pedals, the camera waking, the
// collision warning, OP's frames stopping, or VOLVO_C1_TKO_MAX_US.
// c1v40noaeb (2026-12-18) scopes it as eucd_p3 does, here in the firmware and not only the car side: the takeover arms only
// below VOLVO_C1_TKO_ARM_KPH and within VOLVO_C1_TKO_CANCEL_US of OP's camera-only Cancel, so the camera (FSM AEB) is in
// standby only from OP's own low-speed stop approach, through the hold and the launch, to the camera's Set (resync) above
// VOLVO_C1_RESYNC_KPH. CVM City Safety (0x260) is another module on bus 0 and nothing here touches it.
// While it lasts OP's 0x160/0x280 must be the camera's captured clean ACTIVE frames (volvo_c1_tko_tpl_*) with only the
// request, flags, stopping bit, mode and traction OP's: routes 45-47 crept with frames built from the standby frame.
// The 200 s template ceiling: OP's 0x30 replay (volvo_c1_fsm0_hold_ok), its 0x355 replay and these templates are refused
// VOLVO_C1_C2_MAX_US after the camera's last clean active frame. The takeover ends itself VOLVO_C1_TKO_MAX_US after that
// frame, 10 s earlier, and opens the ECM-led exit so the ECM drops ACC before it could see the camera's standby (route 60).
// Every resync (the camera active again) captures fresh templates, so the ceiling is per stop, never per drive; and per
// stop it sits inside the V40's 240 s factory service-brake hold anyway.
static bool volvo_c1_takeover = false;
static uint32_t volvo_c1_tko_ts = 0U;
#define VOLVO_C1_TKO_MAX_US 190000000U  // from the camera's last clean active 0x30: 10 s inside VOLVO_C1_C2_MAX_US
#define VOLVO_C1_TKO_ARM_KPH 27.0f  // the car side arms at 25 km/h (C1_SCOPED_ENTER_SPEED)
#define VOLVO_C1_TKO_CANCEL_US 1500000U  // the camera's drop to standby within this of OP's camera-only Cancel
#define VOLVO_C1_TKO_MAX_KPH 45.0f  // no resync by here: the takeover ends (car side gives up at C1_TKO_MAX_SPEED)
#define VOLVO_C1_RESYNC_KPH 29.0f   // eucd_p3: a Set to the camera re-engages its ACC only above this (it needs ~30 km/h)
static bool volvo_c1_tko_cancel_sent = false;  // OP's camera-only Cancel under the takeover
// The Resume marker (0x160 byte 0 bit 5): an active camera sets it for ~0.3 s from a Resume in its hold (route 92 #5: b0 98 -> b8
// 40 ms after the press, before the ECM's b9 -> a1), and the pull-away carried it on the camera's live frame (route 79). In the
// takeover the camera is in standby and its templates never have it, so the launch's frames went out without it (route 93). OP
// may set it (never clear it) only while the takeover runs, within VOLVO_C1_TKO_MARKER_US of a Resume on the car side (the
// driver's press, or OP's own accepted Resume), with a positive request, no hydraulic flags and no stopping bit (handoff 0.39)
#define VOLVO_C1_TKO_MARKER_US 2000000U
static bool volvo_c1_tko_resume_seen = false;
static uint32_t volvo_c1_tko_resume_ts = 0U;
static uint32_t volvo_c1_tko_cancel_ts = 0U;
static bool volvo_c1_ecm_exit_fast = false;  // the ECM-led exit opened by the takeover's end: up to VOLVO_C1_TKO_MAX_KPH
// Brake test: the stock ACC camera faults ~1.5 s after OP's own braking starts (routes 00000013/18/19), most likely on
// the brake status it gets from the car (0x1B0 BrakeStatus 5, ACC braking) while it isn't braking itself. While OP
// brakes, OP may relay 0x1B0 to the camera (bus 2) with the status and both pressures zeroed, as the V60 does with its
// camera's brake messages. Each relayed frame must be one of the car's recent 0x1B0 frames, unchanged or with only
// those fields zeroed, and zeroing only while the car reports ACC braking (status 5), so a driver's braking is never
// hidden. Relaying is allowed only shortly after a braking 0x160 from OP; while OP relays, the car's own 0x1B0 isn't
// forwarded to the camera.
#define VOLVO_C1_BRAKE_RELAY_WINDOW_US 300000U  // after OP's last braking 0x160
#define VOLVO_C1_BRAKE_RELAY_HOLD_US 25000U     // forwarding pauses this long after each relayed frame (0x1B0 is 50 Hz)

// City Safety / collision warning lockout. The camera's FSM0 (0x30) byte 3 bits 1-0 (FCWSomething) are set while it
// warns of a collision (route 00000030 at 379.1 s, the car's red warning lights; never set otherwise, while a
// self-cancel shows as 0x10). Its automatic braking follows the warning, and we have never logged which bits of
// 0x160/0x280 it uses. So from the warning on, for VOLVO_C1_CAM_ALERT_HOLD_US, the camera's own 0x160, 0x280 and FSM0
// reach the car untouched, and the car's 0x1B0 the camera: OP's frames and relays are refused and nothing is blocked.
#define VOLVO_C1_CAM_ALERT_BITS 0x03U
#define VOLVO_C1_CAM_ALERT_HOLD_US 3000000U
static bool volvo_c1_cam_alert = false;
static uint32_t volvo_c1_cam_alert_ts = 0U;
static VolvoC1CamFrames volvo_c1_brake_frames;
static bool volvo_c1_op_braked = false;
static bool volvo_c1_relayed = false;
static uint32_t volvo_c1_relay_ts = 0U;
// Test 3: with the brake status hidden the camera no longer faults, but the brake module kept ramping pressure past
// OP's request (route 0000001b: -0.96 asked, -2.4 reached). The camera sets FSM0 (0x30) byte 7 bit 0
// (ACCStatusTracking) in every frame while it brakes and OP's copies didn't. While OP brakes, OP may relay FSM0 to
// the car (bus 0) with only that bit set, and only while the camera reports ACC active (byte 7 bit 2). While OP
// relays it, the camera's own FSM0 isn't forwarded to the car.
static VolvoC1CamFrames volvo_c1_fsm0_frames;
// The camera's last clean ACTIVE 0x30 (route 00000057: in the hold OP must replay this, not the live standby frame whose
// byte 4 reads 0x5c and makes the brake module let go). Captured while the camera reports ACC active with no cancel/fault.
// Byte 4 toggles 0x00/0x5c frame to frame even while active, so one frame of each (slot 0: byte 4 zero, slot 1: not):
// route 0000005d kept only the last, OP's copy was the other one and its hold frames were refused once the live active
// frames aged out -> the camera's standby 0x30 reached the car and the brake module let go.
static uint8_t volvo_c1_fsm0_active[2][8];
static bool volvo_c1_fsm0_active_valid[2] = {false, false};
static uint32_t volvo_c1_fsm0_active_ts[2] = {0U, 0U};
// C3: the ECM's ACC state for the camera, as the V60 port shows its camera ACC off for OP's stop. The car's 0x2C5 (ACC:
// SpeedTargetACC, 0 while ACC is off) and 0x2B5 (ECM7, byte 4 bit 0 set while ACC is active), routes 00000041/42.
#define VOLVO_C1_ECM_ACC 0x2C5U
#define VOLVO_C1_ECM7 0x2B5U
#define VOLVO_C1_ECM3 0x145U  // ECM3 byte0 = the standstill-hold flag (0xA1 normal -> 0xA9/0xB9); C3 masks it off the camera
static VolvoC1CamFrames volvo_c1_ecm_acc_frames;
static VolvoC1CamFrames volvo_c1_ecm7_frames;
static VolvoC1CamFrames volvo_c1_ecm3_frames;
static bool volvo_c1_c3_sent = false;
static uint32_t volvo_c1_c3_ts = 0U;
// C3 tail: after the hold ends (c2 hold over, controls dropped) the ECM keeps its standstill-hold flag (0x145 byte0 bit 4,
// 0xB1) up ~3 s. Unmasked, the camera in standby stored 0x30 byte3 = 0x08 and refused ACC for the rest of the drive (routes
// 5e/5f). So for VOLVO_C1_C3_TAIL_US after OP's last C3 frame of the stop, OP may still send the camera the masked ECM
// frames and the 0x1B0 relay, without controls; it ends on the camera's ACC back on, the collision warning or moving off.
// Only the camera's view changes: the car side gets nothing from OP in the tail.
#define VOLVO_C1_C3_TAIL_US 5500000U
static bool volvo_c1_c3_live = false;  // OP sent C3 inside the stop or hold (the tail's start)
static uint32_t volvo_c1_c3_live_ts = 0U;
// ECM-led exit (route 00000060): the ECM is the ACC master. 0x145 byte 7 bits 1-0 are its own ACC state (0b11 engaged: ff/fb;
// fe/fa main on, not engaged; fd main off; f9 just switched off from engaged), and in stock it always drops ACC first, the
// camera's 0x30 following ~40 ms later. When the camera's standby reached the ECM while the ECM was still engaged (the
// gas ended the hold, 82.99 s: the panda dropped the controls and forwarded the camera's 0x160/0x30 at once), the ECM
// refused the next Set (fa -> f9, "ACC unavailable") until an ignition cycle. So when the standby hold ends with the ECM
// engaged, OP may keep the car's view of an active camera without controls until the ECM drops ACC (OP's Cancel makes it):
// the captured active 0x30, the camera's own 0x160 with only its two standby markers cleared (no hydraulic flags) and the
// hold's brake mode 0x280 (no traction). Ends for good on the ECM's drop, VOLVO_C1_ECM_EXIT_US, the camera's ACC back on,
// the collision warning, VOLVO_C1_ECM_EXIT_MAX_KPH, or the ECM's 0x145 going quiet.
#define VOLVO_C1_ECM_EXIT_US 1000000U
#define VOLVO_C1_ECM_EXIT_MAX_KPH 15.0f
#define VOLVO_C1_ECM3_MAX_AGE_US 100000U  // 0x145 is 50 Hz
static bool volvo_c1_ecm_engaged_raw = false;
static bool volvo_c1_ecm_hold_raw = false;  // 0x145 byte 0 bit 4, the ECM's standstill hold
static bool volvo_c1_ecm_standby_raw = false;  // 0x145 byte 7 bits 1-0 = 0b10: main on, not engaged (fe/fa; not fd off, f9)
static uint32_t volvo_c1_ecm3_ts = 0U;
static bool volvo_c1_ecm_exit = false;
static uint32_t volvo_c1_ecm_exit_ts = 0U;
static bool volvo_c1_fsm0_relayed = false;
static uint32_t volvo_c1_fsm0_relay_ts = 0U;
static VolvoC1CamFrames volvo_c1_cam_request;
static VolvoC1CamFrames volvo_c1_cam_mode;
// FSM3 cancel mask: 0x270 byte 6 bit 0 is never set in 6 stock drives; the camera sets it only with its own cancel (0x30
// byte 3 = 0x10) going to standby. Forwarded raw to an ECM that still had ACC engaged it came before every ACC lockout (5e,
// 5f, 60), and never in the drives where Set worked (5d: the ECM had dropped ACC first; 64: never set). 0x270 has no counter
// or checksum. So in the stop, the hold and the ECM-led exit OP may send the camera's own 0x270 with only that bit cleared.
static VolvoC1CamFrames volvo_c1_fsm3_frames;
static bool volvo_c1_fsm3_sent = false;
static uint32_t volvo_c1_fsm3_ts = 0U;
// FSM5 active replay (routes 5e/5f/60/65): 0x355 (10 Hz) byte 0 goes 0xCB -> 0xCF (bit 2) when the camera's ACC is on but not
// engaged; byte 2 is the vehicle speed, byte 5 alternates 0x55/0xAA frame to frame. In stock the ECM always drops ACC first
// and 0x355 follows 60-120 ms later. In all 4 lockouts the camera's 0xCF reached the ECM while it still had ACC engaged (65:
// with the FSM3 mask working); in the 3 holds where Set worked (5d, 64, 66) the ECM had dropped first. So in the stop, the
// hold and the ECM-led exit, and only while the ECM is engaged, OP may send the camera's own 0x355 with byte 0 = the camera's
// last ACTIVE byte 0 and byte 5 alternating; the camera's frame is held back only while OP's copy flows (fails open).
#define VOLVO_C1_FSM5_PARITY_A 0x55U
#define VOLVO_C1_FSM5_PARITY_B 0xAAU
#define VOLVO_C1_FSM5_MAX_GAP_US 250000U  // 0x355 is 10 Hz: OP's copy may lag the camera's frame by up to ~2 periods
static VolvoC1CamFrames volvo_c1_fsm5_frames;
static uint8_t volvo_c1_fsm5_active_b0 = 0U;
static bool volvo_c1_fsm5_active_valid = false;
static uint32_t volvo_c1_fsm5_active_ts = 0U;
static bool volvo_c1_fsm5_sent = false;
static uint32_t volvo_c1_fsm5_ts = 0U;
static uint8_t volvo_c1_fsm5_parity = 0U;  // byte 5 of OP's last copy

static void volvo_c1_cam_frames_clear(VolvoC1CamFrames *frames) {
  frames->index = 0U;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    frames->valid[i] = false;
  }
}

static void volvo_c1_cam_frames_store(VolvoC1CamFrames *frames, const CANPacket_t *msg) {
  for (uint8_t byte = 0U; byte < 8U; byte++) {
    frames->data[frames->index][byte] = msg->data[byte];
  }
  frames->ts[frames->index] = microsecond_timer_get();
  frames->valid[frames->index] = true;
  frames->index = (frames->index + 1U) % VOLVO_C1_CAM_FRAMES;
}

static bool volvo_c1_cam_frame_fresh(const VolvoC1CamFrames *frames, uint8_t i) {
  return frames->valid[i] &&
         (safety_get_ts_elapsed(microsecond_timer_get(), frames->ts[i]) <= VOLVO_C1_CAM_FRAME_MAX_AGE_US);
}

static bool volvo_c1_long_allowed(void) {
  return volvo_c1_long && safety.controls_allowed && !safety.gas_pressed_prev;
}

// The takeover's templates: the camera's clean ACTIVE 0x160 (each type: byte 0 bit 7 set, and the masked copy every 5th
// frame) and 0x280, captured while it reports ACC active with no cancel reason, no hydraulic flags and no standby markers.
// OP's frames in the takeover must be one of these (volvo_c1_tko_request_ok / volvo_c1_tko_mode_ok), never older than
// VOLVO_C1_C2_MAX_US. Several of each, so the car side's copy from the frame boundary at the camera's drop still matches.
static VolvoC1CamFrames volvo_c1_tko_tpl_req;  // type 1 (byte 0 bit 7)
static VolvoC1CamFrames volvo_c1_tko_tpl_req_masked;  // type 0, the masked copy
static VolvoC1CamFrames volvo_c1_tko_tpl_mode;

static bool volvo_c1_tko_tpl_fresh(const VolvoC1CamFrames *frames, uint8_t i) {
  return frames->valid[i] && (safety_get_ts_elapsed(microsecond_timer_get(), frames->ts[i]) <= VOLVO_C1_C2_MAX_US);
}

// a 0x160 in the takeover: a fresh template of the same type with only the request (byte 7 bits 6-0), the hydraulic flags
// (byte 2/5 bit 5) and the stopping bit (byte 0 bit 3, the caller's fullstop rule) OP's; the standby markers (byte 2 bit 1,
// byte 3 bit 7) stay the template's, which never has them. ACC_MeasuredAccel (byte 3 bits 2-0 + byte 4, the camera's
// measured-accel feedback) is the camera's live value from one of its recent frames, never the template's: route 8f held
// the moving capture's -0.9 m/s^2 frozen through a 15 s standstill, while the camera's own holds report ~0 (route 77)
static bool volvo_c1_tko_measured_live(const CANPacket_t *msg) {
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_cam_request, i)) {
      const uint8_t *cam = volvo_c1_cam_request.data[i];
      ok = ok || (((msg->data[3] & 0x07U) == (cam[3] & 0x07U)) && (msg->data[4] == cam[4]));
    }
  }
  return ok;
}

// the launch's Resume marker (VOLVO_C1_TKO_MARKER_US): set on a positive request without flags or stopping bit, within the window
static int volvo_c1_decode_request(uint8_t byte) {
  const uint8_t raw = byte & 0x7FU;
  return (int)raw - 64;
}

static bool volvo_c1_tko_marker_ok(const CANPacket_t *msg) {
  const int request = volvo_c1_decode_request(msg->data[7]);
  const bool recent = volvo_c1_tko_resume_seen &&
                      (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_tko_resume_ts) <= VOLVO_C1_TKO_MARKER_US);
  return volvo_c1_tko_active && recent && (request > 0) && ((msg->data[0] & 0x08U) == 0U) && ((msg->data[2] & 0x20U) == 0U) &&
         ((msg->data[5] & 0x20U) == 0U);
}

static bool volvo_c1_tko_request_ok(const CANPacket_t *msg) {
  const VolvoC1CamFrames *frames = ((msg->data[0] & 0x80U) != 0U) ? &volvo_c1_tko_tpl_req : &volvo_c1_tko_tpl_req_masked;
  const bool marker = ((msg->data[0] & 0x20U) != 0U) && volvo_c1_tko_marker_ok(msg);
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_tko_tpl_fresh(frames, i)) {
      const uint8_t *tpl = frames->data[i];
      bool same = (msg->data[7] & 0x80U) == (tpl[7] & 0x80U);
      // byte 0: the stopping bit OP's (the caller's fullstop rule), and the Resume marker OP's only where the template lacks it
      const uint8_t keep0 = (marker && ((tpl[0] & 0x20U) == 0U)) ? 0xD7U : 0xF7U;
      for (uint8_t byte = 0U; byte < 7U; byte++) {
        const uint8_t keep = (byte == 0U) ? keep0 : (((byte == 2U) || (byte == 5U)) ? 0xDFU : (byte == 3U) ? 0xF8U :
                             (byte == 4U) ? 0x00U : 0xFFU);
        same = same && ((msg->data[byte] & keep) == (tpl[byte] & keep));
      }
      ok = ok || same;
    }
  }
  return ok && volvo_c1_tko_measured_live(msg);
}

// a 0x280 in the takeover: a fresh template with only the mode (byte 6 bits 1-0) and traction (byte 7) OP's, and in brake
// mode the SpeedTarget (byte 5) at most the template's and never below VOLVO_C1_BRAKE_TARGET_MAX_DROP_KPH under the speed
static bool volvo_c1_tko_mode_ok(const CANPacket_t *msg) {
  const bool brake_mode = (msg->data[6] & 0x3U) == 0U;
  const bool floor_ok = (((int)msg->data[5] + VOLVO_C1_BRAKE_TARGET_MAX_DROP_KPH) * 10000) >= (vehicle_speed.max * 36);
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_tko_tpl_fresh(&volvo_c1_tko_tpl_mode, i)) {
      const uint8_t *tpl = volvo_c1_tko_tpl_mode.data[i];
      bool same = (msg->data[6] & 0xFCU) == (tpl[6] & 0xFCU);
      for (uint8_t byte = 0U; byte < 5U; byte++) {
        same = same && (msg->data[byte] == tpl[byte]);
      }
      const bool target_ok = (msg->data[5] == tpl[5]) || (brake_mode && (msg->data[5] <= tpl[5]) && floor_ok);
      ok = ok || (same && target_ok);
    }
  }
  return ok;
}

static bool volvo_c1_acc_request_tx_ok(const CANPacket_t *msg) {
  const int request = volvo_c1_decode_request(msg->data[7]);
  const int request_min = volvo_c1_brake_test ? VOLVO_C1_BRAKE_TEST_REQUEST_MIN : VOLVO_C1_LONG_REQUEST_MIN;
  // Signals: ACC_BrakeRequest (byte 2 bit 5), ACC_BrakeRequest_B (byte 5 bit 5)
  const bool op_brake = (msg->data[2] & 0x20U) != 0U;
  const bool op_brake_b = (msg->data[5] & 0x20U) != 0U;
  // Phase C full stop (with the brake test permission): below VOLVO_C1_FULLSTOP_KPH OP may set the camera's "stopping" bit
  // (byte 0 bit 3, set by the camera itself ~1.5 s before its own standstill) with flag B on and a request at or below 0;
  // at a standstill it may then drop flag A and keep B with a request of 0 down to VOLVO_C1_HOLD_REQUEST_MIN, the camera's hold
  // pattern (route 00000035: 0x1B0 then shows the brake hold). Nothing else in byte 0 may differ from the camera's.
  const bool stopping_bit = (msg->data[0] & 0x08U) != 0U;
  const bool fullstop_ok = volvo_c1_brake_test && stopping_bit && op_brake_b && (request <= 0) &&
                           (vehicle_speed.max < (VOLVO_C1_FULLSTOP_KPH * VEHICLE_SPEED_FACTOR / 3.6f));
  const bool hold_flags = fullstop_ok && !op_brake && !safety.vehicle_moving && (request >= VOLVO_C1_HOLD_REQUEST_MIN);
  const bool brake_ok = ((op_brake == op_brake_b) && (!op_brake || (volvo_c1_brake_test && (request <= 0)))) || hold_flags;
  const bool in_limits = (request >= request_min) && (request <= VOLVO_C1_LONG_REQUEST_MAX) && brake_ok;
  // without the brake test the flags are part of the camera's bytes OP must copy
  const unsigned int flag_keep = volvo_c1_brake_test ? 0xDFU : 0xFFU;
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_cam_request, i)) {
      const uint8_t *cam = volvo_c1_cam_request.data[i];
      bool same = (msg->data[7] & 0x80U) == (cam[7] & 0x80U);
      bool same_but_flags = same;
      for (uint8_t byte = 0U; byte < 7U; byte++) {
        unsigned int keep = ((byte == 2U) || (byte == 5U)) ? flag_keep : 0xFFU;
        if ((byte == 0U) && fullstop_ok && ((cam[0] & 0x08U) == 0U)) {
          keep = 0xF7U;  // the stopping bit, set by OP only (above)
        }
        if ((byte == 2U) && fullstop_ok && ((msg->data[2] & 0x02U) == 0U)) {
          // byte 2 bit 1 is the camera's ACC-not-active marker (never set in 29.5k active/holding frames over 6 drives):
          // in the full stop OP may clear it, never set it (route 0000005d: the camera set it going to standby in the hold,
          // OP's copy carried it to the car and the brake module dropped the hold 70 ms later)
          keep &= 0xFDU;
        }
        if ((byte == 3U) && fullstop_ok && ((msg->data[3] & 0x80U) == 0U)) {
          // byte 3 bit 7: another camera standby marker (never set in 70k active/holding frames); the same rule as byte 2
          // bit 1 (routes 5e/5f: OP's copy carried it into the hold and the brake module let go 90-110 ms later)
          keep &= 0x7FU;
        }
        same = same && (msg->data[byte] == cam[byte]);
        same_but_flags = same_but_flags && ((msg->data[byte] & keep) == (cam[byte] & keep));
      }
      const bool cam_brakes = ((cam[2] & 0x20U) != 0U) || ((cam[5] & 0x20U) != 0U);
      const bool unchanged = same && (msg->data[7] == cam[7]);
      // Stage B: while the camera brakes, OP may deepen its request (never lessen it), in the camera's frame with its
      // brake flags as sent (routes 0000003e/37: the camera's gentle braking for a stopped car or after a set speed cut
      // locked OP's firmer braking out, then released short of the car). Only with the brake test permission.
      const int cam_request = volvo_c1_decode_request(cam[7]);
      const bool deeper = volvo_c1_brake_test && cam_brakes && same && (request <= cam_request) &&
                          (request >= VOLVO_C1_BRAKE_TEST_REQUEST_MIN);
      ok = ok || unchanged || (same_but_flags && in_limits && !cam_brakes) || deeper;
    }
  }
  if (volvo_c1_tko_active) {
    // the camera is standby: OP's request within limits on one of its captured clean ACTIVE frames (never the standby frame,
    // routes 45-47), the stopping bit only under the full-stop rule
    ok = in_limits && volvo_c1_tko_request_ok(msg) && (!stopping_bit || fullstop_ok);
  }
  return ok;
}

// the camera's latest 0x160 asks for hydraulic braking (either flag)
static bool volvo_c1_cam_hydraulic(void) {
  const uint8_t last = (volvo_c1_cam_request.index + VOLVO_C1_CAM_FRAMES - 1U) % VOLVO_C1_CAM_FRAMES;
  const uint8_t *cam = volvo_c1_cam_request.data[last];
  return !volvo_c1_cam_frame_fresh(&volvo_c1_cam_request, last) || ((cam[2] & 0x20U) != 0U) || ((cam[5] & 0x20U) != 0U);
}

static bool volvo_c1_acc_mode_tx_ok(const CANPacket_t *msg) {
  // Signals: ACC_Mode (byte 6 bits 1-0: 0 brake, 1 coast, 2 drive), ACC_TractionRequest (byte 7, signed in coast)
  const unsigned int mode = (unsigned int)msg->data[6] & 0x3U;
  const unsigned int traction = msg->data[7];
  const bool coast_ok = (mode == 1U) && (traction >= 0x81U);  // -127 to -1: engine drag only
  const bool drive_ok = (mode == 2U) && (traction <= VOLVO_C1_LONG_TRACTION_MAX);
  const bool brake_ok = volvo_c1_brake_test && (mode == 0U) && (traction == 0U);
  bool ok = false;
  if (volvo_c1_tko_active) {
    const bool numeric = (mode == 0U) ? (traction == 0U) : (mode == 1U) ? (traction >= 0x81U) : (traction <= VOLVO_C1_LONG_TRACTION_MAX);
    ok = numeric && (mode != 3U) && volvo_c1_tko_mode_ok(msg);
  } else {
    for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
      if (volvo_c1_cam_frame_fresh(&volvo_c1_cam_mode, i)) {
        const uint8_t *cam = volvo_c1_cam_mode.data[i];
        bool same_but_target = (msg->data[6] & 0xFCU) == (cam[6] & 0xFCU);
        for (uint8_t byte = 0U; byte < 5U; byte++) {
          same_but_target = same_but_target && (msg->data[byte] == cam[byte]);
        }
        const bool same = same_but_target && (msg->data[5] == cam[5]);
        // Test 5: in its brake mode OP may lower byte 5 (SpeedTarget), the speed the braking aims for, below the camera's:
        // the camera drops it to the lead's speed, or 0, while it brakes, and OP's copies kept its cruising value
        const bool target_floor_ok = (((int)msg->data[5] + VOLVO_C1_BRAKE_TARGET_MAX_DROP_KPH) * 10000) >= (vehicle_speed.max * 36);  // kph vs (m/s * 1000)
        const bool target_ok = brake_ok && (msg->data[5] <= cam[5]) && target_floor_ok;
        const bool cam_brakes = (cam[6] & 0x3U) == 0U;
        const bool unchanged = same && (msg->data[6] == cam[6]) && (msg->data[7] == cam[7]);
        // the target may change also while the camera only engine-brakes (brake mode without its hydraulic flags)
        ok = ok || unchanged || (same && !cam_brakes && (coast_ok || drive_ok || brake_ok)) ||
             (same_but_target && target_ok && !volvo_c1_cam_hydraulic());
      }
    }
  }
  return ok;
}

static bool volvo_c1_recent(bool seen, uint32_t ts, uint32_t max_us) {
  return seen && (safety_get_ts_elapsed(microsecond_timer_get(), ts) <= max_us);
}

static bool volvo_c1_cam_alert_active(void) {
  return volvo_c1_recent(volvo_c1_cam_alert, volvo_c1_cam_alert_ts, VOLVO_C1_CAM_ALERT_HOLD_US);
}

static bool volvo_c1_fullstop_recent(void) {
  return volvo_c1_recent(volvo_c1_fullstop_sent, volvo_c1_fullstop_ts, VOLVO_C1_C2_ARM_US);
}

// Resume (and Cancel) relay to the camera. OP's Resume goes out on the car side (bus 0) only, and the car's own CCButtons keep
// reaching the camera unpressed: on route 00000024 the hold released, the car pulled away and the camera dropped
// ACC 1.4 s later (FSM0 byte 3 = 0x10), while a driver's Resume, which the camera sees pressed, never did. While OP
// sends Resume, the car's CCButtons aren't forwarded to the camera, and OP may relay them with the Resume bit set:
// byte 7 = 0x20 only, bytes 1-6 the stock frame's, and only within VOLVO_C1_BUTTON_RELAY_WINDOW_US of a Resume the
// car side accepted. Forwarding resumes VOLVO_C1_BUTTON_RELAY_HOLD_US after the last one, so the camera then sees
// the button released (the CEM sends 0x10 in pairs about every 80 ms).
#define VOLVO_C1_BUTTON_RELAY_WINDOW_US 50000U
#define VOLVO_C1_BUTTON_RELAY_HOLD_US 100000U
static bool volvo_c1_resume_sent = false;  // a Resume or a Cancel press the car side accepted (relayed to the camera)
static uint32_t volvo_c1_resume_ts = 0U;
static uint8_t volvo_c1_relay_button = 0U;  // its byte 7: 0x20 Resume, 0x10 Cancel

// Fail safe: the camera's 0x160/0x280 are held back only while OP actually sends its own. Route 00000026: card crashed
// at the engage, OP sent nothing, the panda kept blocking the camera's frames because OP *could* send, and the camera
// latched its ACC fault after 1 s without them. OP sends one copy per camera frame (0x160 50 Hz, 0x280 40 Hz), so
// after this long without one the camera's own frames reach the car again.
#define VOLVO_C1_OP_FRAME_MAX_GAP_US 50000U
static bool volvo_c1_op_request_sent = false;
static uint32_t volvo_c1_op_request_ts = 0U;
static bool volvo_c1_op_mode_sent = false;
static uint32_t volvo_c1_op_mode_ts = 0U;

// the ECM reports its ACC engaged (0x145 byte 7 bits 1-0 = 0b11) in a recent frame
static bool volvo_c1_ecm_engaged(void) {
  return volvo_c1_recent(volvo_c1_ecm_engaged_raw, volvo_c1_ecm3_ts, VOLVO_C1_ECM3_MAX_AGE_US);
}

// Ends the ECM-led exit for good (see VOLVO_C1_ECM_EXIT_US)
static void volvo_c1_ecm_exit_update(void) {
  if (volvo_c1_ecm_exit) {
    const bool timed_out = safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_ecm_exit_ts) > VOLVO_C1_ECM_EXIT_US;
    // the takeover may end moving (no resync by VOLVO_C1_TKO_MAX_KPH, the gas, the brake): its exit up to 5 km/h above that
    const float max_kph = volvo_c1_ecm_exit_fast ? (VOLVO_C1_TKO_MAX_KPH + 5.0f) : VOLVO_C1_ECM_EXIT_MAX_KPH;
    const bool too_fast = vehicle_speed.max >= (max_kph * VEHICLE_SPEED_FACTOR / 3.6f);
    if (!volvo_c1_ecm_engaged() || timed_out || too_fast || volvo_c1_acc_active || volvo_c1_cam_alert_active()) {
      volvo_c1_ecm_exit = false;
      volvo_c1_ecm_exit_fast = false;
    }
  }
}

// the ECM-led exit window, its end conditions checked now (TX and forwarding also run between RX frames)
static bool volvo_c1_ecm_exit_on(void) {
  volvo_c1_ecm_exit_update();
  return volvo_c1_ecm_exit;
}

// Pull-away (VOLVO_C1_PARAM_PULLAWAY, v40_pullaway_spec.md). In a camera-led stock hold with no lead a Resume releases nothing
// (route 70 at 470.8/697.2: the ECM leaves its hold, 0x145 byte 0 b9 -> a1, but the camera's 0x160 keeps its stopping bit and
// the brake module keeps the car). With a lead (route 6d at 328) the camera had cleared that bit and the brake module let go
// 20-42 ms after the ECM. So in such a hold OP may send the camera's own 0x160 with the stopping bit cleared and a request of
// +5 (PREP). A Resume then takes the ECM out of its hold (RELEASE), and once the brake module drops its hold OP may ramp a
// small drive request and 0x280 drive mode (DRIVE). Everything else stays the camera's: any sign of the driver, the camera
// braking or leaving ACC, the ECM dropping ACC, OP's frames stopping or the caps end the window (DONE) and the camera's own
// frames reach the car again at once. One window per stop: DONE lasts until the car has done VOLVO_C1_PA_REARM_KPH.
#define VOLVO_C1_PA_HOLD_MIN_US 1000000U  // latched hold before arming
#define VOLVO_C1_PA_PREP_MAX_US 120000000U  // PREP without a Resume (long reds; the stock hold and its 240 s limit are the car's)
#define VOLVO_C1_PA_RELEASE_MAX_US 1000000U  // ECM a1 -> BrakeHold 0 (stock: 20-42 ms)
#define VOLVO_C1_PA_DRIVE_MAX_US 12000000U
#define VOLVO_C1_PA_PREP_REQ 5  // +0.40 m/s^2, the camera's own in route 6d before its release
#define VOLVO_C1_PA_REQ_MAX 12  // +0.96 m/s^2
#define VOLVO_C1_PA_REQ_STEP_US 40000U  // +1 count per 40 ms = 2.0 m/s^3
#define VOLVO_C1_PA_TRACTION_MAX 100  // ~1.07 m/s^2 at 93 per m/s^2
#define VOLVO_C1_PA_TAPER_KPH 28.0f
#define VOLVO_C1_PA_MAX_KPH 32.0f
#define VOLVO_C1_PA_REARM_KPH 5.0f
static int volvo_c1_pa_last_req = 0;
static uint32_t volvo_c1_pa_inc_ts = 0U;  // OP's last request increase

static bool volvo_c1_pa_open(void) {
  return (volvo_c1_pa_state == VOLVO_C1_PA_PREP) || (volvo_c1_pa_state == VOLVO_C1_PA_RELEASE) ||
         (volvo_c1_pa_state == VOLVO_C1_PA_DRIVE);
}

static bool volvo_c1_pa_spoof_done = false;  // the override spoof ended in this window (latched until the next PREP)
static bool volvo_c1_pa_spoof_started = false;  // the override spoof has been allowed in this window (see volvo_c1_cam_target)
static bool volvo_c1_cam_target = false;  // the camera's last 0x30 has a target (ACCStatusTracking, byte 7 bit 0: 8f, not 8e)
static uint32_t volvo_c1_pa_release_ts = 0U;  // the window's PREP -> RELEASE (the spoof's clock)
static void volvo_c1_pa_set(uint8_t state) {
  volvo_c1_pa_state = state;
  volvo_c1_pa_ts = microsecond_timer_get();
  if (state == VOLVO_C1_PA_PREP) {
    volvo_c1_pa_spoof_done = false;
    volvo_c1_pa_spoof_started = false;
  } else if (state == VOLVO_C1_PA_RELEASE) {
    volvo_c1_pa_release_ts = volvo_c1_pa_ts;
  } else if (state != VOLVO_C1_PA_DRIVE) {
    volvo_c1_pa_spoof_done = true;
  } else {
  }
}

static bool volvo_c1_kph_at_least(float kph) {
  return vehicle_speed.max >= (kph * VEHICLE_SPEED_FACTOR / 3.6f);
}

// the ECM's standstill-hold flag (0x145 byte 0 bit 4: b9/b1 holding, a1/a9 released) in a recent frame
static bool volvo_c1_ecm_hold(void) {
  return volvo_c1_recent(volvo_c1_ecm_hold_raw, volvo_c1_ecm3_ts, VOLVO_C1_ECM3_MAX_AGE_US);
}

// OP's Resume in the takeover's own hold: the ECM engaged and in its hold (0x145 byte 0 bit 4, b9/ff, as in the stock hold
// a Resume releases), the camera in standby; the rest is volvo_c1_resume_allowed's (BCM hold, standstill, pedals, brake
// light, one burst per hold)
static bool volvo_c1_tko_resume_ok(void) {
  return volvo_c1_takeover && volvo_c1_tko_active && !volvo_c1_acc_active && volvo_c1_ecm_engaged() && volvo_c1_ecm_hold();
}

// the camera reports ACC active with no cancel reason (0x30 byte 3) in a recent frame
static bool volvo_c1_cam_clean(void) {
  return volvo_c1_recent(volvo_c1_cam_clean_raw, volvo_c1_cam_clean_ts, VOLVO_C1_CAM_FRAME_MAX_AGE_US);
}

// none of the camera's recent 0x160 asks for hydraulic braking (byte 2 bit 5, byte 5 bit 5) or shows a standby marker
// (byte 2 bit 1, byte 3 bit 7), and none of its recent 0x270 carries its cancel (byte 6 bit 0): the camera always wins
static bool volvo_c1_pa_cam_calm(void) {
  bool calm = true;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_cam_request, i)) {
      const uint8_t *cam = volvo_c1_cam_request.data[i];
      calm = calm && ((cam[2] & 0x22U) == 0U) && ((cam[3] & 0x80U) == 0U) && ((cam[5] & 0x20U) == 0U);
    }
    if (volvo_c1_cam_frame_fresh(&volvo_c1_fsm3_frames, i)) {
      calm = calm && ((volvo_c1_fsm3_frames.data[i][6] & 0x01U) == 0U);
    }
  }
  return calm;
}

// conditions shared by arming and staying open
static bool volvo_c1_pa_conditions(void) {
  return volvo_c1_long_allowed() && !safety.gas_pressed && !volvo_c1_brake_light_recent() && !volvo_c1_cam_alert_active() &&
         volvo_c1_cam_clean() && volvo_c1_pa_cam_calm() && volvo_c1_ecm_engaged();
}

// IDLE -> PREP: a camera-led stock hold (never OP's own stop) latched long enough, the driver off the pedals
static bool volvo_c1_pa_can_arm(void) {
  const bool hold_latched = volvo_c1_brake_hold &&
    (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_brake_hold_ts) >= VOLVO_C1_PA_HOLD_MIN_US);
  return volvo_c1_pullaway && (volvo_c1_pa_state == VOLVO_C1_PA_IDLE) && volvo_c1_pa_conditions() && hold_latched &&
         !safety.vehicle_moving && (vehicle_speed.max == 0) && volvo_c1_ecm_hold() && !volvo_c1_c2_hold && !volvo_c1_tko_active &&
         !volvo_c1_ecm_exit_on() && !volvo_c1_fullstop_recent() && !safety.gas_pressed_prev && !safety.brake_pressed && !safety.brake_pressed_prev;
}

// Ends the window for good (until the re-arm): the camera's own 0x160/0x280 reach the car at once (volvo_c1_fwd_hook)
static void volvo_c1_pa_end(void) {
  volvo_c1_pa_set(VOLVO_C1_PA_DONE);
  volvo_c1_op_request_sent = false;
  volvo_c1_op_mode_sent = false;
}

// Override spoof (routes 77/78): with its stopping bit set and no driver override, the camera cancels (0x30 byte 3 0x08,
// "Below 30 km/h, lead vehicle required") once the car has rolled ~0.5 m; with the driver's pedal it clears its own
// stopping bit at ~4.2 km/h and drives on to the set speed. So from the ECM's release OP may show the CAMERA ONLY (bus 2)
// the ECM's 0x28C with the override bit set or its 0x55 with a small pedal, every other byte the car's own frame from the
// last 100 ms. The car (bus 0) never sees a modified frame. Once per window, until the camera clears its stopping bit,
// VOLVO_C1_PA_SPOOF_MAX_US after the release or VOLVO_C1_PA_SPOOF_MAX_KPH, and off for good on any failed condition.
#define VOLVO_C1_PA_SPOOF_MAX_US 2500000U  // route 7b: the camera cleared at up to 1.86 s, the powertrain needs 0.8-1.1 s to move
#define VOLVO_C1_PA_SPOOF_MAX_KPH 6.0f
#define VOLVO_C1_PA_SPOOF_PEDAL_MAX 100U  // 10.0 % (0x55 AccPedal, 0.1 %)
static VolvoC1CamFrames volvo_c1_ecm4_frames;
static VolvoC1CamFrames volvo_c1_pedal_frames;
static bool volvo_c1_ecm4_sent = false;
static uint32_t volvo_c1_ecm4_ts = 0U;
static bool volvo_c1_pedal_sent = false;
static uint32_t volvo_c1_pedal_ts = 0U;

// the camera's latest 0x160 is fresh and has its stopping bit (byte 0 bit 3)
static bool volvo_c1_cam_stopping(void) {
  const uint8_t last = (volvo_c1_cam_request.index + VOLVO_C1_CAM_FRAMES - 1U) % VOLVO_C1_CAM_FRAMES;
  return volvo_c1_cam_frame_fresh(&volvo_c1_cam_request, last) && ((volvo_c1_cam_request.data[last][0] & 0x08U) != 0U);
}

// every bound but the latch: released (RELEASE or DRIVE), the camera still stopping and calm, no warning, no brake light
static bool volvo_c1_pa_spoof_bounds(void) {
  const bool released = (volvo_c1_pa_state == VOLVO_C1_PA_RELEASE) || (volvo_c1_pa_state == VOLVO_C1_PA_DRIVE);
  return volvo_c1_pullaway && released && volvo_c1_cam_stopping() && !volvo_c1_cam_hydraulic() && volvo_c1_pa_cam_calm() &&
         !volvo_c1_cam_alert_active() && !volvo_c1_brake_light_recent() && !volvo_c1_kph_at_least(VOLVO_C1_PA_SPOOF_MAX_KPH) &&
         (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_pa_release_ts) <= VOLVO_C1_PA_SPOOF_MAX_US);
}

// Never while the camera has a target (0x30 8f): the override could suppress its braking for it. A target left over from
// the hold may clear just after the release (route 7a w2: 63 ms; route 79 w1), so the spoof waits for that, its clock still
// counted from the release; a target that appears once it has started ends it for the window
static bool volvo_c1_pa_spoof_on(void) {
  return !volvo_c1_pa_spoof_done && volvo_c1_pa_spoof_bounds() && !volvo_c1_cam_target;
}

static void volvo_c1_pa_update(void) {
  if (!volvo_c1_pa_spoof_done && ((volvo_c1_pa_state == VOLVO_C1_PA_RELEASE) || (volvo_c1_pa_state == VOLVO_C1_PA_DRIVE))) {
    if (!volvo_c1_pa_spoof_bounds() || (volvo_c1_cam_target && volvo_c1_pa_spoof_started)) {
      volvo_c1_pa_spoof_done = true;
    } else if (!volvo_c1_cam_target) {
      volvo_c1_pa_spoof_started = true;
    } else {
    }
  }
  if (volvo_c1_pa_open()) {
    const uint32_t in_phase = safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_pa_ts);
    const bool prep = volvo_c1_pa_state == VOLVO_C1_PA_PREP;
    const bool release = volvo_c1_pa_state == VOLVO_C1_PA_RELEASE;
    const bool drive = volvo_c1_pa_state == VOLVO_C1_PA_DRIVE;
    const bool op_frames = volvo_c1_recent(volvo_c1_op_request_sent, volvo_c1_op_request_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US);
    const bool abort = !volvo_c1_pa_conditions() || !op_frames || volvo_c1_kph_at_least(VOLVO_C1_PA_MAX_KPH) ||
                       (prep && (safety.vehicle_moving || (in_phase > VOLVO_C1_PA_PREP_MAX_US))) ||
                       (release && (in_phase > VOLVO_C1_PA_RELEASE_MAX_US)) ||
                       (drive && (in_phase > VOLVO_C1_PA_DRIVE_MAX_US));
    if (abort) {
      volvo_c1_pa_end();
    } else if (prep && !volvo_c1_ecm_hold()) {
      volvo_c1_pa_set(VOLVO_C1_PA_RELEASE);  // the Resume took the ECM out of its hold, still engaged
    } else if (release && !volvo_c1_brake_hold) {
      volvo_c1_pa_set(VOLVO_C1_PA_DRIVE);  // the brake module let go
      volvo_c1_pa_inc_ts = microsecond_timer_get();
    } else {
    }
  } else if ((volvo_c1_pa_state == VOLVO_C1_PA_DONE) && volvo_c1_kph_at_least(VOLVO_C1_PA_REARM_KPH)) {
    volvo_c1_pa_state = VOLVO_C1_PA_IDLE;  // a new stock hold may arm it again
  } else {
  }
}

// The window's 0x160 (both frame types): one of the camera's recent frames of the same type with only the stopping bit
// (byte 0 bit 3) cleared and the request (byte 7 bits 6-0) replaced, no hydraulic flags and no standby markers. The request
// is +5 until the brake module lets go, then 0..VOLVO_C1_PA_REQ_MAX, up by at most one count per VOLVO_C1_PA_REQ_STEP_US and
// never up from VOLVO_C1_PA_TAPER_KPH.
static bool volvo_c1_pa_request_ok(const CANPacket_t *msg) {
  const int request = volvo_c1_decode_request(msg->data[7]);
  const bool clean = ((msg->data[0] & 0x08U) == 0U) && ((msg->data[2] & 0x22U) == 0U) && ((msg->data[3] & 0x80U) == 0U) &&
                     ((msg->data[5] & 0x20U) == 0U);
  bool request_ok = request == VOLVO_C1_PA_PREP_REQ;  // PREP, RELEASE, or the frame that opens the window
  if (volvo_c1_pa_state == VOLVO_C1_PA_DRIVE) {
    const bool step_ok = (request <= volvo_c1_pa_last_req) ||
                         ((request == (volvo_c1_pa_last_req + 1)) &&
                          (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_pa_inc_ts) >= VOLVO_C1_PA_REQ_STEP_US));
    const bool taper_ok = !volvo_c1_kph_at_least(VOLVO_C1_PA_TAPER_KPH) || (request <= volvo_c1_pa_last_req);
    request_ok = (request >= 0) && (request <= VOLVO_C1_PA_REQ_MAX) && step_ok && taper_ok;
  }
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_cam_request, i)) {
      const uint8_t *cam = volvo_c1_cam_request.data[i];
      bool same = ((msg->data[7] & 0x80U) == (cam[7] & 0x80U)) && ((msg->data[0] & 0xF7U) == (cam[0] & 0xF7U));
      for (uint8_t byte = 1U; byte < 7U; byte++) {
        same = same && (msg->data[byte] == cam[byte]);
      }
      ok = ok || same;
    }
  }
  return clean && request_ok && ok;
}

// The window's 0x280: one of the camera's recent frames unchanged, or in DRIVE with only the mode set to drive (byte 6
// bits 1-0 = 2) and a traction (byte 7) within the bound for OP's request
static bool volvo_c1_pa_mode_ok(const CANPacket_t *msg) {
  const int traction_max = SAFETY_MIN(VOLVO_C1_PA_TRACTION_MAX, (8 * SAFETY_MAX(volvo_c1_pa_last_req, 0)) + 8);
  const bool drive = (volvo_c1_pa_state == VOLVO_C1_PA_DRIVE) && ((msg->data[6] & 0x3U) == 2U) &&
                     ((int)msg->data[7] <= traction_max);
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_cam_mode, i)) {
      const uint8_t *cam = volvo_c1_cam_mode.data[i];
      bool same_but_mode = (msg->data[6] & 0xFCU) == (cam[6] & 0xFCU);
      for (uint8_t byte = 0U; byte < 6U; byte++) {
        same_but_mode = same_but_mode && (msg->data[byte] == cam[byte]);
      }
      const bool unchanged = same_but_mode && (msg->data[6] == cam[6]) && (msg->data[7] == cam[7]);
      ok = ok || unchanged || (same_but_mode && drive);
    }
  }
  return ok;
}

// The override spoof's copy for the camera (bus 2 only): one of the car's 0x28C from the last 100 ms with only byte 1 bit 6
// set, or one of its 0x55 with only AccPedal (byte 1 bits 1-0, byte 2) replaced by at most VOLVO_C1_PA_SPOOF_PEDAL_MAX
static bool volvo_c1_pa_spoof_tx_ok(const CANPacket_t *msg) {
  const bool ecm4 = msg->addr == VOLVO_C1_ECM4;
  const VolvoC1CamFrames *frames = ecm4 ? &volvo_c1_ecm4_frames : &volvo_c1_pedal_frames;
  const unsigned int pedal = (((unsigned int)msg->data[1] & 0x3U) << 8U) | (unsigned int)msg->data[2];
  bool ok = false;
  for (uint8_t i = 0U; (msg->bus == VOLVO_PARTY_BUS) && volvo_c1_pa_spoof_on() && (i < VOLVO_C1_CAM_FRAMES); i++) {
    if (volvo_c1_cam_frame_fresh(frames, i)) {
      const uint8_t *car = frames->data[i];
      bool same = true;
      for (uint8_t byte = 0U; byte < 8U; byte++) {
        if (ecm4) {
          same = same && (msg->data[byte] == ((byte == 1U) ? (uint8_t)(car[1] | 0x40U) : car[byte]));
        } else if (byte == 1U) {
          same = same && ((msg->data[1] & 0xFCU) == (car[1] & 0xFCU));
        } else if (byte != 2U) {
          same = same && (msg->data[byte] == car[byte]);
        } else {
        }
      }
      ok = ok || same;
    }
  }
  return ok && (ecm4 || (pedal <= VOLVO_C1_PA_SPOOF_PEDAL_MAX));
}

// Ends the hold for good (and the controls with it, the camera being in standby) once a condition fails
static void volvo_c1_c2_update(void) {
  if (volvo_c1_c2_hold) {
    const bool op_frames = volvo_c1_recent(volvo_c1_op_request_sent, volvo_c1_op_request_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US);
    const bool timed_out = safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_c2_ts) > VOLVO_C1_C2_MAX_US;
    volvo_c1_c2_stopped = volvo_c1_c2_stopped || !safety.vehicle_moving;
    const bool too_fast = vehicle_speed.max >= (VOLVO_C1_FULLSTOP_KPH * VEHICLE_SPEED_FACTOR / 3.6f);
    if ((safety.vehicle_moving && volvo_c1_c2_stopped) || too_fast || safety.gas_pressed || volvo_c1_cam_alert_active() ||
        volvo_c1_acc_active || timed_out ||
        (!op_frames && (safety_get_ts_elapsed(microsecond_timer_get(), volvo_c1_c2_ts) > VOLVO_C1_OP_FRAME_MAX_GAP_US))) {
      volvo_c1_c2_hold = false;
      volvo_c1_fullstop_sent = false;
      safety.controls_allowed = false;
      // the camera is still in standby: if the ECM still has ACC engaged, it must drop it before it sees the camera's
      // standby (route 00000060), so the exit window opens (a camera back on or the collision warning need none)
      if (volvo_c1_ecm_engaged() && !volvo_c1_acc_active && !volvo_c1_cam_alert_active()) {
        volvo_c1_ecm_exit = true;
        volvo_c1_ecm_exit_ts = microsecond_timer_get();
      }
    }
  }
  volvo_c1_ecm_exit_update();
}

// The takeover ends on the pedals, the collision warning, OP's frames stopping, VOLVO_C1_TKO_MAX_US after the camera's last
// clean active 0x30, VOLVO_C1_TKO_MAX_KPH, or the camera's ACC back on. The camera back on and clean (OP's resync Set) is the
// takeover's normal end and hands ACC back to the camera with the controls kept, as the driver's Set would; every other end
// drops the controls and, with the ECM still engaged, opens the ECM-led exit so the ECM drops ACC before the camera's standby
// can reach it (route 60's lockout)
static void volvo_c1_tko_update(void) {
  if (volvo_c1_tko_active) {
    const uint32_t now = microsecond_timer_get();
    const bool op_frames = volvo_c1_recent(volvo_c1_op_request_sent, volvo_c1_op_request_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US * 2U);
    uint32_t tpl_age = 0xFFFFFFFFU;  // the camera's newest clean active 0x30 (either byte 4 variant)
    for (uint8_t i = 0U; i < 2U; i++) {
      if (volvo_c1_fsm0_active_valid[i]) {
        tpl_age = SAFETY_MIN(tpl_age, safety_get_ts_elapsed(now, volvo_c1_fsm0_active_ts[i]));
      }
    }
    const bool timed_out = (tpl_age > VOLVO_C1_TKO_MAX_US) || (safety_get_ts_elapsed(now, volvo_c1_tko_ts) > VOLVO_C1_TKO_MAX_US);
    const bool too_fast = volvo_c1_kph_at_least(VOLVO_C1_TKO_MAX_KPH);
    const bool resynced = volvo_c1_acc_active && volvo_c1_cam_clean_raw;
    // the ECM dropping ACC (the driver's brake light, 0.55 s) ends it too: OP never feeds a disengaged ECM active frames
    if (!volvo_c1_takeover || safety.gas_pressed || safety.brake_pressed || volvo_c1_cam_alert_active() || volvo_c1_acc_active ||
        timed_out || too_fast || !op_frames || !volvo_c1_ecm_engaged()) {
      volvo_c1_tko_active = false;
      const bool clean_handback = resynced && !safety.gas_pressed && !safety.brake_pressed && !volvo_c1_cam_alert_active();
      if (!clean_handback) {
        safety.controls_allowed = false;
        if (volvo_c1_ecm_engaged() && !volvo_c1_acc_active && !volvo_c1_cam_alert_active()) {
          volvo_c1_ecm_exit = true;
          volvo_c1_ecm_exit_fast = true;
          volvo_c1_ecm_exit_ts = now;
        }
      }
    }
  }
}

// OP's 0x30 for the car in the hold: the camera's standby frame with only ACCStatusActive set and its cancel reason
// (byte 3) cleared
static bool volvo_c1_fsm0_frame_match(const CANPacket_t *msg, const uint8_t *cam) {
  // OP's hold frame = a camera ACTIVE 0x30 (byte 7 bit 1 on) with ACCStatusActive (bit 2) set and the cancel reason
  // (byte 3) cleared; every other byte identical, so it carries the active byte 4 = 0, not the standby 0x5c. Byte 7 bit 4
  // may be cleared, never set: the camera shows it (0x9e/0x9f) around its stop for ~1-5 s and holds with it clear (route 77:
  // 5.2 s after the ECM's b9, then 87 s clear), while the captured frame is often its last one before standby (0x9e) and
  // every OP hold that replayed it for the whole hold was dropped after 6-15 s (60/65/67/8f)
  const uint8_t b7 = cam[7] | 0x04U;
  bool same = (msg->data[3] == 0U) && ((msg->data[7] == b7) || (msg->data[7] == (b7 & 0xEFU))) && ((cam[7] & 0x02U) != 0U);
  for (uint8_t byte = 0U; byte < 7U; byte++) {
    same = same && ((byte == 3U) || (msg->data[byte] == cam[byte]));
  }
  return same;
}

static bool volvo_c1_fsm0_hold_ok(const CANPacket_t *msg) {
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_fsm0_frames, i)) {
      ok = ok || volvo_c1_fsm0_frame_match(msg, volvo_c1_fsm0_frames.data[i]);
    }
  }
  // also accept the captured clean ACTIVE 0x30 (route 00000057): in the hold the live frames have gone to standby, so OP
  // replays the active one and the brake module keeps the latch. Bounded to VOLVO_C1_C2_MAX_US since the last active frame.
  for (uint8_t i = 0U; i < 2U; i++) {
    if (volvo_c1_recent(volvo_c1_fsm0_active_valid[i], volvo_c1_fsm0_active_ts[i], VOLVO_C1_C2_MAX_US)) {
      ok = ok || volvo_c1_fsm0_frame_match(msg, volvo_c1_fsm0_active[i]);
    }
  }
  return ok;
}

// The ECM-led exit's 0x160: one of the camera's recent frames with at most its standby markers (byte 2 bit 1, byte 3 bit 7)
// cleared, never set, and nothing else changed: the camera's own request, no hydraulic flags
static bool volvo_c1_ecm_exit_request_ok(const CANPacket_t *msg) {
  const bool no_flags = ((msg->data[2] & 0x20U) == 0U) && ((msg->data[5] & 0x20U) == 0U);
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_cam_request, i)) {
      const uint8_t *cam = volvo_c1_cam_request.data[i];
      bool same = (((msg->data[2] & 0x02U) == 0U) || ((cam[2] & 0x02U) != 0U)) &&
                  (((msg->data[3] & 0x80U) == 0U) || ((cam[3] & 0x80U) != 0U));
      for (uint8_t byte = 0U; byte < 8U; byte++) {
        const uint8_t keep = (byte == 2U) ? 0xFDU : ((byte == 3U) ? 0x7FU : 0xFFU);
        same = same && ((msg->data[byte] & keep) == (cam[byte] & keep));
      }
      ok = ok || same;
    }
  }
  return no_flags && ok;
}

// The ECM-led exit's 0x280: the hold's brake mode with no traction (volvo_c1_acc_mode_tx_ok checks the rest)
static bool volvo_c1_ecm_exit_mode_ok(const CANPacket_t *msg) {
  return ((msg->data[6] & 0x3U) == 0U) && (msg->data[7] == 0U) && volvo_c1_acc_mode_tx_ok(msg);
}

// Handoff 0.34 Part B: the takeover between OP's camera-only Cancel and the camera's drop. The camera follows the ECM, not
// the button: at all 6 real Cancels (8e/8f/90) the ECM's 0x145 byte 7 went ff/fb -> fe/fa, then 0x2B5's active markers, and
// the camera went to a clean standby (byte 3 zero, no 0x270 pulse) 10-40 ms later. Route 8f's camera-only Cancel left the ECM
// engaged on bus 2 and the camera stayed active 5 s, to its own no-lead drop at the standstill (byte 3 0x10). In this window OP
// may show the camera the ECM's standby (C3), mask its 0x270/0x355 and relay the 0x1B0, as from the drop on.
static bool volvo_c1_tko_arming(void) {
  return volvo_c1_takeover && safety.controls_allowed && volvo_c1_acc_active && volvo_c1_ecm_engaged() &&
         !volvo_c1_kph_at_least(VOLVO_C1_TKO_ARM_KPH) &&
         volvo_c1_recent(volvo_c1_tko_cancel_sent, volvo_c1_tko_cancel_ts, VOLVO_C1_TKO_CANCEL_US);
}

// C3 inside the stop: while OP stops (VOLVO_C1_FULLSTOP_KPH, its stopping frames) or holds
// and the whole takeover (c1v40noaeb): the camera, cancelled by OP, must see the ECM's ACC off (and its 0x270 cancel pulse /
// "ACC on, not engaged" 0x355 must not reach the engaged ECM) from the cancel to the resync, as the V60 port shows its camera
// ACC standby for as long as OP owns the ECM
static bool volvo_c1_c3_in_stop(void) {
  return volvo_c1_brake_test && (volvo_c1_c2_hold || volvo_c1_tko_active || (safety.controls_allowed && volvo_c1_fullstop_recent() &&
         (vehicle_speed.max < (VOLVO_C1_FULLSTOP_KPH * VEHICLE_SPEED_FACTOR / 3.6f))));
}

// the C3 tail (VOLVO_C1_C3_TAIL_US): ended for good by the camera's ACC back on, the collision warning or moving off
static bool volvo_c1_c3_tail(void) {
  const bool slow = vehicle_speed.max < (VOLVO_C1_FULLSTOP_KPH * VEHICLE_SPEED_FACTOR / 3.6f);
  if (volvo_c1_acc_active || volvo_c1_cam_alert_active() || !slow) {
    volvo_c1_c3_live = false;
  }
  return volvo_c1_brake_test && volvo_c1_recent(volvo_c1_c3_live, volvo_c1_c3_live_ts, VOLVO_C1_C3_TAIL_US);
}

// the FSM3 cancel mask's window (see volvo_c1_fsm3_frames): OP's stop or hold, or the ECM-led exit; never in the collision
// warning, when the camera's frames always reach the car
static bool volvo_c1_fsm3_mask_on(void) {
  return (volvo_c1_c3_in_stop() || volvo_c1_tko_arming() || volvo_c1_ecm_exit_on()) && !volvo_c1_cam_alert_active();
}

// the FSM3 cancel mask's 0x270: one of the camera's recent frames with at most byte 6 bit 0 cleared, never set
static bool volvo_c1_fsm3_tx_ok(const CANPacket_t *msg) {
  bool ok = false;
  for (uint8_t i = 0U; volvo_c1_fsm3_mask_on() && (i < VOLVO_C1_CAM_FRAMES); i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_fsm3_frames, i)) {
      const uint8_t *cam = volvo_c1_fsm3_frames.data[i];
      bool same = ((msg->data[6] & 0x01U) == 0U);
      for (uint8_t byte = 0U; byte < 8U; byte++) {
        const uint8_t keep = (byte == 6U) ? 0xFEU : 0xFFU;
        same = same && ((msg->data[byte] & keep) == (cam[byte] & keep));
      }
      ok = ok || same;
    }
  }
  return ok;
}

// the FSM5 active replay's window (see volvo_c1_fsm5_frames): the FSM3 mask's window, and only while the ECM has ACC engaged,
// so the camera's own 0x355 follows the ECM's drop as in stock
static bool volvo_c1_fsm5_mask_on(void) {
  return volvo_c1_fsm3_mask_on() && volvo_c1_ecm_engaged();
}

// the FSM5 active replay's 0x355: one of the camera's recent frames with byte 0 = its last active byte 0 (bit 2 clear) and
// byte 5 = 0x55/0xAA, the other one than OP's previous copy; every other byte the camera's. While the ECM holds (0x145 byte 0
// bit 4, b9) byte 0 may carry bit 2 as well: the active camera itself goes 0xCB -> 0xCF within 30 ms of the ECM's b9 and back
// at the resume (8e 475.66 / 484.37; route 77's 102 s hold is 0xCF throughout), so 0xCB in a b9 hold is OP's invention
static bool volvo_c1_fsm5_tx_ok(const CANPacket_t *msg) {
  const bool b0_ok = (msg->data[0] == volvo_c1_fsm5_active_b0) ||
                     (volvo_c1_ecm_hold() && (msg->data[0] == (volvo_c1_fsm5_active_b0 | 0x04U)));
  const bool active_b0 = volvo_c1_recent(volvo_c1_fsm5_active_valid, volvo_c1_fsm5_active_ts, VOLVO_C1_C2_MAX_US) && b0_ok;
  const bool parity = ((msg->data[5] == VOLVO_C1_FSM5_PARITY_A) || (msg->data[5] == VOLVO_C1_FSM5_PARITY_B)) &&
                      (!volvo_c1_recent(volvo_c1_fsm5_sent, volvo_c1_fsm5_ts, VOLVO_C1_FSM5_MAX_GAP_US) ||
                       (msg->data[5] != volvo_c1_fsm5_parity));
  bool ok = false;
  for (uint8_t i = 0U; volvo_c1_fsm5_mask_on() && active_b0 && parity && (i < VOLVO_C1_CAM_FRAMES); i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_fsm5_frames, i)) {
      const uint8_t *cam = volvo_c1_fsm5_frames.data[i];
      bool same = true;
      for (uint8_t byte = 1U; byte < 8U; byte++) {
        same = same && ((byte == 5U) || (msg->data[byte] == cam[byte]));
      }
      ok = ok || same;
    }
  }
  return ok;
}

// C3: the car's ECM frame for the camera with only its ACC-active state cleared (0x2C5 SpeedTargetACC, byte 0 bit 0 and
// byte 1; 0x2B5 byte 4 bit 0; 0x145 byte0 bits 3/4), in the stop or hold, or in the tail after it. The takeover's (handoff
// 0.34) is the ECM's stock standby: also from OP's camera-only Cancel (volvo_c1_tko_arming), 0x145 byte 7 bit 0 cleared
// (ff -> fe, fb -> fa, as the ECM's own drop; no checksum covers it, bytes 5-6 are its counter/check) and 0x2C5 unchanged
// (stock standby keeps the set speed in byte 1)
static bool volvo_c1_c3_tx_ok(const CANPacket_t *msg) {
  const bool when = volvo_c1_c3_in_stop() || volvo_c1_c3_tail() || volvo_c1_tko_arming();
  const VolvoC1CamFrames *frames = (msg->addr == VOLVO_C1_ECM_ACC) ? &volvo_c1_ecm_acc_frames :
                                   ((msg->addr == VOLVO_C1_ECM3) ? &volvo_c1_ecm3_frames : &volvo_c1_ecm7_frames);
  bool ok = false;
  for (uint8_t i = 0U; when && (i < VOLVO_C1_CAM_FRAMES); i++) {
    if (volvo_c1_cam_frame_fresh(frames, i)) {
      const uint8_t *car = frames->data[i];
      bool same = true;
      bool standby = volvo_c1_takeover;
      for (uint8_t byte = 0U; byte < 8U; byte++) {
        uint8_t want = car[byte];
        uint8_t want_standby = car[byte];
        if ((msg->addr == VOLVO_C1_ECM3) && (byte == 0U)) {
          want_standby = (uint8_t)(car[0] & 0xE7U);
        } else if ((msg->addr == VOLVO_C1_ECM3) && (byte == 7U)) {
          want_standby = (uint8_t)(car[7] & 0xFEU);
        } else if ((msg->addr == VOLVO_C1_ECM7) && (byte == 4U)) {
          want_standby = (uint8_t)(car[4] & 0xFEU);
        } else if ((msg->addr == VOLVO_C1_ECM7) && (byte == 2U)) {
          want_standby = (uint8_t)(car[2] & 0xBFU);
        } else {
        }
        standby = standby && (msg->data[byte] == want_standby);
        // C3 double logic: 0x2C5 (ACC) SpeedTargetACC zeroed (byte0 bit0 + byte1=0); 0x2B5 (ECM7) BOTH active markers
        // cleared - byte4 bit0 AND byte2 bit6 (the old C3 cleared only byte4 -> half-standby/half-active -> fault).
        if (msg->addr == VOLVO_C1_ECM_ACC) {
          want = (byte == 0U) ? (uint8_t)(car[0] & 0xFEU) : ((byte == 1U) ? 0U : car[byte]);
        } else if (msg->addr == VOLVO_C1_ECM3) {
          // 0x145: only the standstill-hold flag (byte0 bits 3/4) cleared; counter/checksum/status replayed unchanged
          want = (byte == 0U) ? (uint8_t)(car[0] & 0xE7U) : car[byte];
        } else if (byte == 4U) {
          want = (uint8_t)(car[4] & 0xFEU);
        } else if (byte == 2U) {
          want = (uint8_t)(car[2] & 0xBFU);
        } else {
        }
        same = same && (msg->data[byte] == want);
      }
      ok = ok || same || standby;
    }
  }
  return ok;
}

static bool volvo_c1_brake_relay_ok(const CANPacket_t *msg) {
  // Fields OP may zero: BrakePress0 (byte 0 bits 1-0, byte 1), BrakeStatus (byte 2 bits 2-0), the hold flag (byte 2 bit 6),
  // BrakePress1 (byte 4 bits 1-0, byte 5). byte 2 keep is 0xB8 (was 0xF8): bit 6 is now zeroable so OP can hide the hold.
  static const uint8_t keep[8] = {0xFCU, 0x00U, 0xB8U, 0xFFU, 0xFCU, 0x00U, 0xFFU, 0xFFU};
  bool zeroed = true;
  for (uint8_t byte = 0U; byte < 8U; byte++) {
    zeroed = zeroed && ((msg->data[byte] & (uint8_t)(~keep[byte])) == 0U);
  }
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_brake_frames, i)) {
      const uint8_t *car = volvo_c1_brake_frames.data[i];
      bool unchanged = true;
      bool same_kept = true;
      for (uint8_t byte = 0U; byte < 8U; byte++) {
        unchanged = unchanged && (msg->data[byte] == car[byte]);
        same_kept = same_kept && ((msg->data[byte] & keep[byte]) == (car[byte] & keep[byte]));
      }
      // OP may mask the car's frame while it is ACC braking (status 5) OR the brake module is holding (byte 2 bit 6): both
      // are states the camera never commanded in OP's stop, so hiding them keeps the FSM from faulting on the hold.
      const bool acc_braking = ((car[2] & 0x7U) == 5U) || ((car[2] & 0x40U) != 0U);
      ok = ok || unchanged || (same_kept && zeroed && acc_braking);
    }
  }
  return ok;
}

static bool volvo_c1_fsm0_relay_ok(const CANPacket_t *msg) {
  bool ok = false;
  for (uint8_t i = 0U; i < VOLVO_C1_CAM_FRAMES; i++) {
    if (volvo_c1_cam_frame_fresh(&volvo_c1_fsm0_frames, i)) {
      const uint8_t *cam = volvo_c1_fsm0_frames.data[i];
      bool same = (msg->data[7] & 0xFEU) == (cam[7] & 0xFEU);
      for (uint8_t byte = 0U; byte < 7U; byte++) {
        same = same && (msg->data[byte] == cam[byte]);
      }
      // Signals: ACCStatusTracking (byte 7 bit 0), ACCStatusActive (byte 7 bit 2)
      const bool unchanged = same && (msg->data[7] == cam[7]);
      const bool tracking_set = same && ((msg->data[7] & 0x1U) != 0U) && ((cam[7] & 0x4U) != 0U);
      ok = ok || unchanged || tracking_set;
    }
  }
  return ok;
}

static void volvo_c1_rx_hook(const CANPacket_t *msg) {
  if (msg->bus == VOLVO_MAIN_BUS) {
    if (msg->addr == VOLVO_C1_PSCM_1) {
      update_sample(&safety.angle_meas, volvo_c1_pscm_angle(msg));
    }

    if (msg->addr == VOLVO_C1_CEM_0) {
      // Signal: LKA_State (CEM0 byte 0 bit 2), the driver's LKA on/off
      volvo_c1_aol_lka_on = GET_BIT(msg, 2U);
    }

    if (msg->addr == VOLVO_C1_SPEED) {
      const uint16_t speed_raw = ((uint16_t)msg->data[6] << 8U) | msg->data[7];
      const float speed = ((float)speed_raw * 0.01f) / 3.6f;
      safety.vehicle_moving = speed > 0.1f;
      UPDATE_VEHICLE_SPEED(speed);
      volvo_c1_resume_rearm();
      if (speed > (VOLVO_C1_AUTO_SET_REARM_KPH / 3.6f)) {
        volvo_c1_auto_set_budget = VOLVO_C1_AUTO_SET_MAX_FRAMES;
      }
    }

    if (msg->addr == VOLVO_C1_PEDAL_AND_BRAKE) {
      const unsigned int gas_raw = (((unsigned int)msg->data[1] & 0x3U) << 8U) | (unsigned int)msg->data[2];
      safety.gas_pressed = gas_raw > 50U;  // DBC factor 0.1: greater than 5 percent
      if (volvo_c1_pullaway && (GET_LEN(msg) == 8U)) {
        volvo_c1_cam_frames_store(&volvo_c1_pedal_frames, msg);  // the override spoof's template
      }
      volvo_c1_pressure_bits = GET_BIT(msg, 24U) || GET_BIT(msg, 38U);
      volvo_c1_update_brake_pressed();
    }

    if (msg->addr == VOLVO_C1_BRAKE_MESSAGES) {
      if (volvo_c1_brake_test && (GET_LEN(msg) == 8U)) {
        volvo_c1_cam_frames_store(&volvo_c1_brake_frames, msg);
      }
      volvo_c1_brake_status = (unsigned int)msg->data[2] & 0x7U;
      const bool hold = GET_BIT(msg, 22U);
      if (hold && !volvo_c1_brake_hold) {
        volvo_c1_brake_hold_ts = microsecond_timer_get();
      }
      volvo_c1_brake_hold = hold;
      volvo_c1_update_brake_pressed();
      volvo_c1_resume_rearm();
    }

    if (msg->addr == VOLVO_C1_BRAKE_LIGHT) {
      // Signal: BrakeLight (byte 3 bit 7); bit 6 is its inverse, so equal bits are implausible and count as on
      const bool light = GET_BIT(msg, 31U);
      volvo_c1_brake_light_seen = true;
      volvo_c1_brake_light_rx_ts = microsecond_timer_get();
      volvo_c1_brake_light_now = light && !GET_BIT(msg, 30U);
      if (light || (light == GET_BIT(msg, 30U))) {
        volvo_c1_brake_light_on = true;
        volvo_c1_brake_light_ts = volvo_c1_brake_light_rx_ts;
      }
    }
  }

  if ((msg->bus == VOLVO_PARTY_BUS) && (msg->addr == VOLVO_C1_FSM_0) && volvo_c1_brake_test && (GET_LEN(msg) == 8U)) {
    volvo_c1_cam_frames_store(&volvo_c1_fsm0_frames, msg);
  }
  if ((msg->bus == VOLVO_PARTY_BUS) && (msg->addr == VOLVO_C1_FSM_0)) {
    if ((msg->data[3] & VOLVO_C1_CAM_ALERT_BITS) != 0U) {
      volvo_c1_cam_alert = true;
      volvo_c1_cam_alert_ts = microsecond_timer_get();
    }
    // Signals: ACCStatusTracking (bit 56), ACCStatusOnOff (bit 57), ACCStatusActive (bit 58)
    volvo_c1_cam_target = GET_BIT(msg, 56U);
    if (volvo_c1_cam_target) {
      // A pending camera-only Cancel must not arm takeover after a target appears.
      volvo_c1_tko_cancel_sent = false;
    }
    safety.acc_main_on = GET_BIT(msg, 57U);
    const bool active = GET_BIT(msg, 58U);
    if (active && safety.acc_main_on && (msg->data[3] == 0U)) {  // capture a clean active 0x30 to replay in the hold (byte4=0)
      const uint8_t slot = (msg->data[4] != 0U) ? 1U : 0U;
      for (uint8_t b = 0U; b < 8U; b++) { volvo_c1_fsm0_active[slot][b] = msg->data[b]; }
      volvo_c1_fsm0_active_valid[slot] = true;
      volvo_c1_fsm0_active_ts[slot] = microsecond_timer_get();
    }
    const bool slow = vehicle_speed.max < (VOLVO_C1_FULLSTOP_KPH * VEHICLE_SPEED_FACTOR / 3.6f);
    // the takeover first (it owns the stop, the hold and the launch; the C2 hold, which ends on moving, never arms with it):
    // only the camera's drop right after OP's camera-only Cancel, below VOLVO_C1_TKO_ARM_KPH, with the ECM engaged
    if (volvo_c1_takeover && safety.controls_allowed && volvo_c1_acc_active && !active && volvo_c1_ecm_engaged() &&
        !volvo_c1_kph_at_least(VOLVO_C1_TKO_ARM_KPH) &&
        volvo_c1_recent(volvo_c1_tko_cancel_sent, volvo_c1_tko_cancel_ts, VOLVO_C1_TKO_CANCEL_US)) {
      volvo_c1_tko_active = true;  // OP owns ACC, controls held by the latch (not the camera)
      volvo_c1_tko_ts = microsecond_timer_get();
    }
    if (volvo_c1_acc_active && !active && volvo_c1_brake_test && safety.controls_allowed && slow && volvo_c1_fullstop_recent() &&
        !volvo_c1_tko_active) {
      volvo_c1_c2_hold = true;  // the camera in standby right after OP's own stop: OP holds (see VOLVO_C1_C2_MAX_US)
      volvo_c1_c2_ts = microsecond_timer_get();
      volvo_c1_c2_stopped = !safety.vehicle_moving;
    }
    volvo_c1_acc_active = active;
    volvo_c1_cam_clean_raw = active && (msg->data[3] == 0U);
    volvo_c1_cam_clean_ts = microsecond_timer_get();
    volvo_c1_update_brake_pressed();
    volvo_c1_resume_rearm();
    volvo_c1_c2_update();
    volvo_c1_tko_update();
    if (!volvo_c1_c2_hold && !volvo_c1_tko_active) {
      pcm_cruise_check(volvo_c1_acc_active);
    }
  }
  volvo_c1_c2_update();
  volvo_c1_tko_update();
  volvo_c1_pa_update();
}

static void volvo_c1_optional_rx(const CANPacket_t *msg) {
  if (volvo_c1_long && (msg->bus == VOLVO_PARTY_BUS) && (GET_LEN(msg) == 8U)) {
    // the takeover's templates (volvo_c1_tko_tpl_*): the camera active with no cancel reason, never while the takeover runs
    const bool tpl_capture = volvo_c1_takeover && !volvo_c1_tko_active && volvo_c1_cam_clean();
    if (msg->addr == VOLVO_C1_ACC_REQUEST) {
      volvo_c1_cam_frames_store(&volvo_c1_cam_request, msg);
      // no hydraulic flags (byte 2/5 bit 5), no standby markers (byte 2 bit 1, byte 3 bit 7), no stopping bit (byte 0 bit 3)
      const bool clean = ((msg->data[0] & 0x08U) == 0U) && ((msg->data[2] & 0x22U) == 0U) && ((msg->data[3] & 0x80U) == 0U) &&
                         ((msg->data[5] & 0x20U) == 0U);
      if (tpl_capture && clean) {
        volvo_c1_cam_frames_store(((msg->data[0] & 0x80U) != 0U) ? &volvo_c1_tko_tpl_req : &volvo_c1_tko_tpl_req_masked, msg);
      }
    }
    if (msg->addr == VOLVO_C1_ACC_MODE) {
      volvo_c1_cam_frames_store(&volvo_c1_cam_mode, msg);
      if (tpl_capture && !volvo_c1_cam_hydraulic() && ((msg->data[6] & 0x3U) != 3U)) {
        volvo_c1_cam_frames_store(&volvo_c1_tko_tpl_mode, msg);
      }
    }
    if (volvo_c1_brake_test && (msg->addr == VOLVO_C1_FSM_3)) {
      volvo_c1_cam_frames_store(&volvo_c1_fsm3_frames, msg);
    }
    if (volvo_c1_brake_test && (msg->addr == VOLVO_C1_FSM_5)) {
      volvo_c1_cam_frames_store(&volvo_c1_fsm5_frames, msg);
      if (volvo_c1_acc_active && ((msg->data[0] & 0x04U) == 0U)) {  // the camera's last ACTIVE byte 0 (0xCB)
        volvo_c1_fsm5_active_b0 = msg->data[0];
        volvo_c1_fsm5_active_valid = true;
        volvo_c1_fsm5_active_ts = microsecond_timer_get();
      }
    }
  }

  if (msg->bus == VOLVO_MAIN_BUS) {
    // C3: the ECM's ACC state frames (not rx checks: they can't invalidate controls)
    if (volvo_c1_brake_test && (GET_LEN(msg) == 8U)) {
      if (msg->addr == VOLVO_C1_ECM_ACC) {
        volvo_c1_cam_frames_store(&volvo_c1_ecm_acc_frames, msg);
      }
      if (msg->addr == VOLVO_C1_ECM7) {
        volvo_c1_cam_frames_store(&volvo_c1_ecm7_frames, msg);
      }
      if (volvo_c1_pullaway && (msg->addr == VOLVO_C1_ECM4)) {
        volvo_c1_cam_frames_store(&volvo_c1_ecm4_frames, msg);
      }
      if (msg->addr == VOLVO_C1_ECM3) {
        volvo_c1_cam_frames_store(&volvo_c1_ecm3_frames, msg);
        volvo_c1_ecm_engaged_raw = (msg->data[7] & 0x03U) == 0x03U;  // the ECM's ACC state (see VOLVO_C1_ECM_EXIT_US)
        volvo_c1_ecm_hold_raw = (msg->data[0] & 0x10U) != 0U;
        volvo_c1_ecm_standby_raw = (msg->data[7] & 0x03U) == 0x02U;
        volvo_c1_ecm3_ts = microsecond_timer_get();
        if ((volvo_c1_ecm_engaged_raw || volvo_c1_ecm_hold_raw) && !safety.vehicle_moving) {
          volvo_c1_auto_set_budget = 0U;  // ACC engaged at this stop (Auto Brake Hold's Set or the driver's): spent until it moves
        }
        volvo_c1_ecm_exit_update();
      }
    }
    if ((msg->addr == VOLVO_C1_BUTTONS) && (GET_LEN(msg) == 8U)) {
      for (unsigned int i = 0U; i < 8U; i++) {
        volvo_c1_buttons_stock[i] = msg->data[i];
      }
      volvo_c1_buttons_stock_valid = true;
      if (volvo_c1_tko_active && (msg->data[7] == 0x20U)) {
        volvo_c1_tko_resume_seen = true;  // the driver's Resume in the takeover (VOLVO_C1_TKO_MARKER_US)
        volvo_c1_tko_resume_ts = microsecond_timer_get();
      }
    }

    if ((volvo_c1_aol_enabled || volvo_c1_brake_test) && (msg->addr == VOLVO_C1_TCM_0)) {
      volvo_c1_aol_gear_seen = GET_LEN(msg) == 8U;
      if (volvo_c1_aol_gear_seen) {
        volvo_c1_aol_gear_ts = microsecond_timer_get();
        // Signal: GearShifter (byte 5 bits 6:5: 0 P, 1 R, 2 N, 3 D)
        volvo_c1_aol_drive = (((unsigned int)msg->data[5] >> 5) & 0x3U) == 0x3U;
      }
    }
  }
  volvo_c1_pa_update();
}
// Auto Brake Hold's Set (see VOLVO_C1_AUTO_SET_MAX_FRAMES); spends one frame of the stop's budget when it allows one
static bool volvo_c1_auto_set_allowed(void) {
  const uint32_t now = microsecond_timer_get();
  const bool light_on = volvo_c1_brake_light_seen && volvo_c1_brake_light_now &&
                        (safety_get_ts_elapsed(now, volvo_c1_brake_light_rx_ts) <= VOLVO_C1_BRAKE_LIGHT_MAX_AGE_US);
  const bool drive = volvo_c1_aol_gear_seen && volvo_c1_aol_drive &&
                     (safety_get_ts_elapsed(now, volvo_c1_aol_gear_ts) <= VOLVO_C1_AOL_GEAR_MAX_AGE_US);
  const bool ecm_standby = volvo_c1_recent(volvo_c1_ecm_standby_raw, volvo_c1_ecm3_ts, VOLVO_C1_ECM3_MAX_AGE_US) &&
                           !volvo_c1_ecm_hold() && !volvo_c1_ecm_engaged();
  const bool op_owns = volvo_c1_acc_active || volvo_c1_tko_active || volvo_c1_tko_arming() || volvo_c1_c2_hold ||
                       volvo_c1_c3_in_stop() || volvo_c1_c3_tail() || volvo_c1_ecm_exit_on() || volvo_c1_pa_open();
  const bool ok = volvo_c1_brake_test && light_on && drive && ecm_standby && !op_owns && !safety.vehicle_moving &&
                  (vehicle_speed.max == 0) && !safety.gas_pressed && !volvo_c1_cam_alert_active() && (volvo_c1_auto_set_budget > 0U);
  if (ok) {
    volvo_c1_auto_set_budget--;
  }
  return ok;
}

// C1 retains its measured-angle EPS envelope; the shared angle API no longer supplies it.
static bool volvo_c1_angle_cmd_checks(int desired_angle, bool steer_control_enabled, const AngleSteeringLimits limits) {
  bool violation = false;

  if (lateral_controls_allowed() && steer_control_enabled) {
    // convert floating point angle rate limits to integers in the scale of the desired angle on CAN,
    // add 1 to not false trigger the violation. also fudge the speed by 1 m/s so rate limits are
    // always slightly above openpilot's in case we read an updated speed in between angle commands
    // TODO: this speed fudge can be much lower, look at data to determine the lowest reasonable offset
    const float fudged_speed = (vehicle_speed.min / VEHICLE_SPEED_FACTOR) - 1.;
    int delta_angle_up = (safety_interpolate(limits.angle_rate_up_lookup, fudged_speed) * limits.angle_deg_to_can) + 1.;
    int delta_angle_down = (safety_interpolate(limits.angle_rate_down_lookup, fudged_speed) * limits.angle_deg_to_can) + 1.;

    // allow down limits at zero since small floats from openpilot will be rounded to 0
    // TODO: openpilot should be cognizant of this and not send small floats
    int highest_desired_angle = safety.desired_angle_last + ((safety.desired_angle_last > 0) ? delta_angle_up : delta_angle_down);
    int lowest_desired_angle = safety.desired_angle_last - ((safety.desired_angle_last >= 0) ? delta_angle_down : delta_angle_up);

    // check that commanded angle value isn't too far from measured, used to limit torque for some safety modes
    // ensure we start moving in direction of meas while respecting relaxed rate limits if error is exceeded
    if (((vehicle_speed.values[0] / VEHICLE_SPEED_FACTOR) > 0.0F)) {
      // flipped fudge to avoid false positives
      const float fudged_speed_error = (vehicle_speed.max / VEHICLE_SPEED_FACTOR) + 1.;
      const int delta_angle_up_relaxed = (safety_interpolate(limits.angle_rate_up_lookup, fudged_speed_error) * limits.angle_deg_to_can) - 1.;
      const int delta_angle_down_relaxed = (safety_interpolate(limits.angle_rate_down_lookup, fudged_speed_error) * limits.angle_deg_to_can) - 1.;

      // the minimum and maximum angle allowed based on the measured angle
      const int lowest_desired_angle_error = safety.angle_meas.min - 455 - 1;
      const int highest_desired_angle_error = safety.angle_meas.max + 455 + 1;

      // the MAX is to allow the desired angle to hit the edge of the bounds and not require going under it
      if (safety.desired_angle_last > highest_desired_angle_error) {
        const int delta = (safety.desired_angle_last >= 0) ? delta_angle_down_relaxed : delta_angle_up_relaxed;
        highest_desired_angle = SAFETY_MAX(safety.desired_angle_last - delta, highest_desired_angle_error);

      } else if (safety.desired_angle_last < lowest_desired_angle_error) {
        const int delta = (safety.desired_angle_last <= 0) ? delta_angle_down_relaxed : delta_angle_up_relaxed;
        lowest_desired_angle = SAFETY_MIN(safety.desired_angle_last + delta, lowest_desired_angle_error);

      } else {
        // already inside error boundary, don't allow commanding outside it
        highest_desired_angle = SAFETY_MIN(highest_desired_angle, highest_desired_angle_error);
        lowest_desired_angle = SAFETY_MAX(lowest_desired_angle, lowest_desired_angle_error);
      }

      // don't enforce above the max steer
      // TODO: this should always be done
      lowest_desired_angle = SAFETY_CLAMP(lowest_desired_angle, -limits.max_angle, limits.max_angle);
      highest_desired_angle = SAFETY_CLAMP(highest_desired_angle, -limits.max_angle, limits.max_angle);
    }

    // check for violation;
    violation |= safety_max_limit_check(desired_angle, highest_desired_angle, lowest_desired_angle);
  }
  safety.desired_angle_last = desired_angle;

  // Angle should be close to current angle while not steering
  if (!steer_control_enabled) {
    violation |= steer_angle_cmd_inactive_check(desired_angle, limits.max_angle);
  }

  // No angle control allowed when controls are not allowed
  if (!lateral_controls_allowed()) {
    violation |= steer_control_enabled;
  }

  // reset to current angle if either controls is not allowed or there's a violation
  if (violation || !lateral_controls_allowed()) {
    safety.desired_angle_last = SAFETY_CLAMP(safety.angle_meas.values[0], -limits.max_angle, limits.max_angle);
  }

  return violation;
}

static bool volvo_c1_tx_hook(const CANPacket_t *msg) {
  static uint32_t volvo_c1_op_brake_ts = 0U;
  static const AngleSteeringLimits VOLVO_C1_ANGLE_STEERING_LIMITS = {
    .max_angle = VOLVO_C1_MAX_ANGLE_CAN,
    .angle_deg_to_can = VOLVO_C1_ANGLE_DEG_TO_CAN,
    .angle_rate_up_lookup = {
      {7.0f, 17.0f, 36.0f},
      {2.0f, 0.25f, 0.1f},
    },
    .angle_rate_down_lookup = {
      {7.0f, 17.0f, 36.0f},
      {2.0f, 0.25f, 0.1f},
    },
    .frequency = 50U,
  };
  bool tx = true;
  volvo_c1_pa_update();
  if (msg->addr == VOLVO_C1_FSM_1) {
    const int desired_angle = volvo_c1_fsm_angle(msg);
    const uint8_t direction = msg->data[7] & 0x3U;
    const bool steer_control_enabled = direction != 0U;
    tx &= SAFETY_ABS(desired_angle) <= VOLVO_C1_MAX_ANGLE_CAN;
    tx &= !volvo_c1_angle_cmd_checks(desired_angle, steer_control_enabled, VOLVO_C1_ANGLE_STEERING_LIMITS);
    tx &= (direction == 0U) || (direction == 3U);
    tx &= (msg->data[0] == 0xE3U) && (msg->data[1] == 0xB4U) && (msg->data[2] == 0x08U);
    tx &= (msg->data[3] == 0x80U) && ((msg->data[4] & 0xC0U) == 0x80U) && ((msg->data[7] & 0xFCU) == 0x94U);
    tx &= msg->data[6] == volvo_c1_fsm_checksum(msg);
  }

  if (msg->addr == VOLVO_C1_PSCM_1) {
    const int relayed_angle = volvo_c1_pscm_angle(msg);
    const uint32_t torque_raw = (((uint32_t)msg->data[1] & 0x0FU) << 8U) | (uint32_t)msg->data[2];
    tx &= torque_raw == 2000U;
    tx &= (msg->data[1] & 0x20U) == 0U;
    const int measured_max = safety.angle_meas.max + VOLVO_C1_RELAY_ANGLE_TOLERANCE;
    const int measured_min = safety.angle_meas.min - VOLVO_C1_RELAY_ANGLE_TOLERANCE;
    tx &= !safety_max_limit_check(relayed_angle, measured_max, measured_min);
  }

  // Only ACC cancel (byte 7 = 0x10) and, at a held standstill, Resume (byte 7 = 0x20) may be synthesized.
  // Other bytes: all zero, or, for Resume only, the stock frame's own bytes 1-6 (what a real press carries).
  if ((msg->addr == VOLVO_C1_BUTTONS) && (msg->bus == VOLVO_PARTY_BUS)) {
    // the camera's copy of the press the car side just got: the same button, the stock bytes
    const bool relay = (volvo_c1_relay_button != 0U) && (msg->data[7] == volvo_c1_relay_button) && volvo_c1_buttons_match_stock(msg) &&
                       volvo_c1_recent(volvo_c1_resume_sent, volvo_c1_resume_ts, VOLVO_C1_BUTTON_RELAY_WINDOW_US);
    // C2: a Cancel for the camera only, at OP's own standstill, so it goes to standby instead of faulting. The takeover's:
    // only below VOLVO_C1_TKO_ARM_KPH (its scope: the camera's AEB stays on above), or to keep it in standby while it runs
    const bool tko_cancel = volvo_c1_takeover && volvo_c1_long_allowed() && volvo_c1_ecm_engaged() &&
                            (volvo_c1_tko_active || (volvo_c1_acc_active && !volvo_c1_kph_at_least(VOLVO_C1_TKO_ARM_KPH)));
    const bool c2_cancel = !volvo_c1_cam_target && (msg->data[7] == 0x10U) && volvo_c1_buttons_match_stock(msg) && volvo_c1_brake_test &&
                           safety.controls_allowed && ((volvo_c1_acc_active && !safety.vehicle_moving && volvo_c1_fullstop_recent()) ||
                                                tko_cancel);
    // eucd_p3 resync: a Set for the camera only, above ~30 km/h while it is in standby, to re-engage its ACC (a Set only
    // engages ACC, which hands control back to the camera as the driver's would). Only while OP still owns ACC (the
    // takeover running, no pedal): never after the driver has taken over
    const bool c2_set = (msg->data[7] == 0x80U) && volvo_c1_buttons_match_stock(msg) && volvo_c1_takeover &&
                        volvo_c1_tko_active && safety.controls_allowed && !safety.gas_pressed && !safety.brake_pressed &&
                        !volvo_c1_acc_active && safety.vehicle_moving &&
                        (vehicle_speed.min > (VOLVO_C1_RESYNC_KPH * VEHICLE_SPEED_FACTOR / 3.6f));
    tx &= relay || c2_cancel || c2_set;
    if (tx && c2_cancel && volvo_c1_takeover) {
      volvo_c1_tko_cancel_sent = true;
      volvo_c1_tko_cancel_ts = microsecond_timer_get();
    }
    if (tx && (c2_cancel || c2_set)) {
      volvo_c1_resume_sent = true;  // the car's own button frames stay off the camera meanwhile
      volvo_c1_resume_ts = microsecond_timer_get();
      volvo_c1_relay_button = 0U;  // camera-only presses never authorize a second press as a car-side relay
    }
  } else if (msg->addr == VOLVO_C1_BUTTONS) {
    bool zero_shape = msg->data[6] == 0U;
    for (unsigned int i = 0U; i < 6U; i++) {
      zero_shape = zero_shape && (msg->data[i] == 0U);
    }
    const bool cancel_or_none = (msg->data[7] & 0xEFU) == 0U;
    bool resume_ok = false;
    if (tx && (msg->data[7] == 0x20U)) {
      resume_ok = (zero_shape || volvo_c1_buttons_match_stock(msg)) && volvo_c1_resume_allowed();
    }
    // Auto Brake Hold: Set only with the stock frame's bytes, as the driver's press carries them
    bool auto_set_ok = false;
    if (tx && (msg->data[7] == 0x80U)) {
      auto_set_ok = volvo_c1_buttons_match_stock(msg) && volvo_c1_auto_set_allowed();
    }
    // Cancel may also carry the stock bytes, like a real press (route 0000002e: the car ignored the all-zero Cancel at
    // 10.5 km/h). Cancelling only ever hands ACC back to the driver.
    const bool stock_cancel = (msg->data[7] == 0x10U) && volvo_c1_buttons_match_stock(msg);
    tx &= (zero_shape && cancel_or_none) || resume_ok || stock_cancel || auto_set_ok;
    if (tx && (resume_ok || auto_set_ok || (msg->data[7] == 0x10U))) {
      volvo_c1_resume_sent = true;
      volvo_c1_resume_ts = microsecond_timer_get();
      volvo_c1_relay_button = msg->data[7];
    }
    if (resume_ok && volvo_c1_tko_active) {
      volvo_c1_tko_resume_seen = true;  // OP's own Resume in the takeover (VOLVO_C1_TKO_MARKER_US)
      volvo_c1_tko_resume_ts = microsecond_timer_get();
    }
  } else {
    // Other frames do not update button state.
  }

  if ((msg->addr == VOLVO_C1_ACC_REQUEST) || (msg->addr == VOLVO_C1_ACC_MODE) ||
      ((msg->addr == VOLVO_C1_BRAKE_MESSAGES) && (msg->bus == VOLVO_PARTY_BUS)) ||
      ((msg->addr == VOLVO_C1_FSM_0) && (msg->bus == VOLVO_MAIN_BUS))) {
    tx &= !volvo_c1_cam_alert_active();
  }

  // the pull-away never masks the camera from the car or the car from the camera
  if ((((msg->addr == VOLVO_C1_FSM_0) || (msg->addr == VOLVO_C1_FSM_3) || (msg->addr == VOLVO_C1_FSM_5)) && (msg->bus == VOLVO_MAIN_BUS)) ||
      (((msg->addr == VOLVO_C1_BRAKE_MESSAGES) || (msg->addr == VOLVO_C1_ECM_ACC) || (msg->addr == VOLVO_C1_ECM7) ||
        (msg->addr == VOLVO_C1_ECM3)) && (msg->bus == VOLVO_PARTY_BUS))) {
    tx &= !volvo_c1_pa_open();
  }

  if (msg->addr == VOLVO_C1_ACC_REQUEST) {
    bool op_ok = volvo_c1_long_allowed() && volvo_c1_acc_request_tx_ok(msg);
    if (volvo_c1_c2_hold && !volvo_c1_tko_active) {
      // in the hold only the hold: the stopping bit, flag B, no positive request
      op_ok = op_ok && ((msg->data[0] & 0x08U) != 0U) && ((msg->data[5] & 0x20U) != 0U) && ((volvo_c1_decode_request(msg->data[7])) <= 0);
    }
    // the ECM-led exit (no controls needed), or its first frames while the hold is still on and the ECM engaged
    // (the takeover's too: the car side hands back before VOLVO_C1_TKO_MAX_US, its exit's first frames come while it still runs;
    // there with both standby markers cleared, so the camera's unchanged standby 0x160, route 60's lockout signal, never passes)
    const bool markers_clear = ((msg->data[2] & 0x02U) == 0U) && ((msg->data[3] & 0x80U) == 0U);
    const bool exit_ok = (volvo_c1_ecm_exit_on() || (volvo_c1_c2_hold && volvo_c1_ecm_engaged()) ||
                          (volvo_c1_tko_active && volvo_c1_ecm_engaged() && markers_clear)) && volvo_c1_ecm_exit_request_ok(msg);
    // the pull-away: while its window is open only its frames, the first of them opens it
    const bool pa_open = volvo_c1_pa_open();
    const bool pa_ok = (pa_open || volvo_c1_pa_can_arm()) && volvo_c1_pa_request_ok(msg);
    tx &= pa_open ? pa_ok : (op_ok || exit_ok || pa_ok);
    if (tx && pa_ok) {
      const int request = volvo_c1_decode_request(msg->data[7]);
      if (!pa_open) {
        volvo_c1_pa_set(VOLVO_C1_PA_PREP);
      }
      if (request > volvo_c1_pa_last_req) {
        volvo_c1_pa_inc_ts = microsecond_timer_get();
      }
      volvo_c1_pa_last_req = request;
    }
    if (tx && ((msg->data[0] & 0x08U) != 0U)) {
      volvo_c1_fullstop_sent = true;
      volvo_c1_fullstop_ts = microsecond_timer_get();
    }
    if (tx) {
      volvo_c1_op_request_sent = true;
      volvo_c1_op_request_ts = microsecond_timer_get();
    }
    if (tx && volvo_c1_brake_test && ((msg->data[2] & 0x20U) != 0U)) {
      volvo_c1_op_braked = true;
      volvo_c1_op_brake_ts = microsecond_timer_get();
    }
  }
  if ((msg->addr == VOLVO_C1_BRAKE_MESSAGES) && (msg->bus == VOLVO_PARTY_BUS)) {
    // relay allowed while OP braked recently OR through the standstill hold (c2): the hold mask must cover the whole stop,
    // not just the ~0.3 s brake-relay window, so the camera never sees the brake module's hold (byte 2 bit 6) and faults
    // and in the C3 tail without controls (the camera keeps a consistent view while the ECM's hold flag clears)
    // the takeover's too from OP's camera-only Cancel (volvo_c1_tko_arming): routes 8e/8f had a ~0.7 s hole between stage 3's
    // last flag A frame (+0.3 s) and the camera's drop that arms tko_active, and the camera got the BCM's raw hold (handoff 0.34)
    const bool relay_stop = volvo_c1_long_allowed() &&
                            (volvo_c1_recent(volvo_c1_op_braked, volvo_c1_op_brake_ts, VOLVO_C1_BRAKE_RELAY_WINDOW_US) ||
                             volvo_c1_c2_hold || volvo_c1_tko_active || volvo_c1_tko_arming());
    tx &= volvo_c1_brake_test && (relay_stop || volvo_c1_c3_tail()) && volvo_c1_brake_relay_ok(msg);
    if (tx) {
      volvo_c1_relayed = true;
      volvo_c1_relay_ts = microsecond_timer_get();
    }
  }
  if ((msg->addr == VOLVO_C1_FSM_0) && (msg->bus == VOLVO_MAIN_BUS)) {
    // v40aeb0: assert ACCStatusActive during a validated full-stop standstill, BEFORE the camera faults, so the brake
    // module never sees the camera drop active (route 00000051: the hold latched then released 90 ms later when the
    // camera went 0x8e->0x8a; c2_hold/tko_active arm on that same transition, one frame too late). Bounded: brake test,
    // controls allowed, recently full-stopping, stopped; the hold frame still passes volvo_c1_fsm0_hold_ok.
    const bool fs_standstill_hold = volvo_c1_brake_test && volvo_c1_fullstop_recent() && !safety.vehicle_moving;
    const bool c2_status = (volvo_c1_c2_hold || volvo_c1_tko_active || fs_standstill_hold) && volvo_c1_long_allowed() && volvo_c1_fsm0_hold_ok(msg);
    // the ECM-led exit: the same active replay after the hold, without controls, until the ECM drops ACC
    const bool exit_status = volvo_c1_ecm_exit_on() && volvo_c1_fsm0_hold_ok(msg);
    // never the braking relay in the takeover: its copy of the camera's live (standby) 0x30 is the lockout signal (route 60)
    tx &= c2_status || exit_status || (volvo_c1_brake_test && volvo_c1_long_allowed() && !volvo_c1_c2_hold && !volvo_c1_tko_active &&
          volvo_c1_recent(volvo_c1_op_braked, volvo_c1_op_brake_ts, VOLVO_C1_BRAKE_RELAY_WINDOW_US) && volvo_c1_fsm0_relay_ok(msg));
    if (tx) {
      volvo_c1_fsm0_relayed = true;
      volvo_c1_fsm0_relay_ts = microsecond_timer_get();
    }
  }
  if (((msg->addr == VOLVO_C1_ECM_ACC) || (msg->addr == VOLVO_C1_ECM7) || (msg->addr == VOLVO_C1_ECM3)) && (msg->bus == VOLVO_PARTY_BUS)) {
    const bool in_stop = volvo_c1_c3_in_stop();
    tx &= volvo_c1_c3_tx_ok(msg) && !volvo_c1_cam_alert_active();
    if (tx) {
      volvo_c1_c3_sent = true;
      volvo_c1_c3_ts = microsecond_timer_get();
    }
    if (tx && in_stop) {
      volvo_c1_c3_live = true;  // (re)starts the tail window
      volvo_c1_c3_live_ts = microsecond_timer_get();
    }
  }
  if ((msg->addr == VOLVO_C1_FSM_3) && (msg->bus == VOLVO_MAIN_BUS)) {
    // the FSM3 cancel mask, without controls in the ECM-led exit (like its 0x30/0x160/0x280)
    tx &= volvo_c1_brake_test && volvo_c1_fsm3_tx_ok(msg);
    if (tx) {
      volvo_c1_fsm3_sent = true;
      volvo_c1_fsm3_ts = microsecond_timer_get();
    }
  }
  if ((msg->addr == VOLVO_C1_FSM_5) && (msg->bus == VOLVO_MAIN_BUS)) {
    // the FSM5 active replay, without controls in the ECM-led exit (like the FSM3 mask)
    tx &= volvo_c1_brake_test && volvo_c1_fsm5_tx_ok(msg);
    if (tx) {
      volvo_c1_fsm5_sent = true;
      volvo_c1_fsm5_ts = microsecond_timer_get();
      volvo_c1_fsm5_parity = msg->data[5];
    }
  }
  if (msg->addr == VOLVO_C1_ACC_MODE) {
    const bool op_ok = volvo_c1_long_allowed() && volvo_c1_acc_mode_tx_ok(msg) &&
                       (volvo_c1_tko_active || !volvo_c1_c2_hold || (((unsigned int)msg->data[6] & 0x3U) == 0U));  // brake mode only in the c2 hold
    const bool exit_ok = (volvo_c1_ecm_exit_on() || (volvo_c1_tko_active && volvo_c1_ecm_engaged())) && volvo_c1_ecm_exit_mode_ok(msg);
    tx &= volvo_c1_pa_open() ? (volvo_c1_long_allowed() && volvo_c1_pa_mode_ok(msg)) : (op_ok || exit_ok);
    if (tx) {
      volvo_c1_op_mode_sent = true;
      volvo_c1_op_mode_ts = microsecond_timer_get();
    }
  }
  if ((msg->addr == VOLVO_C1_ECM4) || (msg->addr == VOLVO_C1_PEDAL_AND_BRAKE)) {
    // the override spoof, to the camera only (the TX list has no bus 0 entry for either)
    tx &= (msg->bus == VOLVO_PARTY_BUS) && volvo_c1_long_allowed() && volvo_c1_pa_spoof_tx_ok(msg);
    if (tx && (msg->addr == VOLVO_C1_ECM4)) {
      volvo_c1_ecm4_sent = true;
      volvo_c1_ecm4_ts = microsecond_timer_get();
    }
    if (tx && (msg->addr == VOLVO_C1_PEDAL_AND_BRAKE)) {
      volvo_c1_pedal_sent = true;
      volvo_c1_pedal_ts = microsecond_timer_get();
    }
  }
  return tx;
}

static bool volvo_c1_fwd_hook(int bus_num, int addr) {
  const bool op_sends = (((unsigned int)addr == VOLVO_C1_ACC_REQUEST) &&
                         volvo_c1_recent(volvo_c1_op_request_sent, volvo_c1_op_request_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US)) ||
                        (((unsigned int)addr == VOLVO_C1_ACC_MODE) &&
                         volvo_c1_recent(volvo_c1_op_mode_sent, volvo_c1_op_mode_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US));
  const bool relayed_brake = ((unsigned int)bus_num == VOLVO_MAIN_BUS) && ((unsigned int)addr == VOLVO_C1_BRAKE_MESSAGES) &&
                             volvo_c1_brake_test && volvo_c1_recent(volvo_c1_relayed, volvo_c1_relay_ts, VOLVO_C1_BRAKE_RELAY_HOLD_US);
  const bool relayed_fsm0 = ((unsigned int)bus_num == VOLVO_PARTY_BUS) && ((unsigned int)addr == VOLVO_C1_FSM_0) &&
                            volvo_c1_brake_test && volvo_c1_recent(volvo_c1_fsm0_relayed, volvo_c1_fsm0_relay_ts, VOLVO_C1_BRAKE_RELAY_HOLD_US);
  const bool relayed_buttons = ((unsigned int)bus_num == VOLVO_MAIN_BUS) && ((unsigned int)addr == VOLVO_C1_BUTTONS) &&
                               volvo_c1_recent(volvo_c1_resume_sent, volvo_c1_resume_ts, VOLVO_C1_BUTTON_RELAY_HOLD_US);
  // C3: while OP sends the camera the ECM's ACC state, the car's own frames stay off the camera (and get through again
  // within VOLVO_C1_OP_FRAME_MAX_GAP_US of OP's last one)
  const bool c3_ecm = ((unsigned int)bus_num == VOLVO_MAIN_BUS) &&
                      (((unsigned int)addr == VOLVO_C1_ECM_ACC) || ((unsigned int)addr == VOLVO_C1_ECM7) ||
                       ((unsigned int)addr == VOLVO_C1_ECM3)) &&
                      volvo_c1_recent(volvo_c1_c3_sent, volvo_c1_c3_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US * 2U);
  // the FSM3 cancel mask: the camera's 0x270 held back only while OP sends its masked copy inside the window, so it gets
  // through again as soon as the window ends or OP's frames stop
  const bool fsm3_masked = ((unsigned int)bus_num == VOLVO_PARTY_BUS) && ((unsigned int)addr == VOLVO_C1_FSM_3) &&
                           volvo_c1_brake_test && volvo_c1_fsm3_mask_on() &&
                           volvo_c1_recent(volvo_c1_fsm3_sent, volvo_c1_fsm3_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US * 2U);
  // the FSM5 active replay: the camera's 0x355 held back only while OP sends its copy inside the window (the ECM engaged)
  const bool fsm5_masked = ((unsigned int)bus_num == VOLVO_PARTY_BUS) && ((unsigned int)addr == VOLVO_C1_FSM_5) &&
                           volvo_c1_brake_test && volvo_c1_fsm5_mask_on() &&
                           volvo_c1_recent(volvo_c1_fsm5_sent, volvo_c1_fsm5_ts, VOLVO_C1_FSM5_MAX_GAP_US);
  // the override spoof: the car's own 0x28C/0x55 held back from the camera only while the spoof is on and OP sends that
  // frame's copy, so the real one gets through again the moment any bound fails
  const bool spoofed = ((unsigned int)bus_num == VOLVO_MAIN_BUS) && volvo_c1_pa_spoof_on() &&
                       ((((unsigned int)addr == VOLVO_C1_ECM4) && volvo_c1_recent(volvo_c1_ecm4_sent, volvo_c1_ecm4_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US * 2U)) ||
                        (((unsigned int)addr == VOLVO_C1_PEDAL_AND_BRAKE) && volvo_c1_recent(volvo_c1_pedal_sent, volvo_c1_pedal_ts, VOLVO_C1_OP_FRAME_MAX_GAP_US)));
  const bool lockout = volvo_c1_cam_alert_active() && ((op_sends && ((unsigned int)bus_num == VOLVO_PARTY_BUS)) || relayed_brake || relayed_fsm0);
  // in the ECM-led exit OP's 0x160/0x280 keep the camera's standby frames off the car without controls
  return !lockout && ((((unsigned int)bus_num == VOLVO_PARTY_BUS) && op_sends && (volvo_c1_long_allowed() || volvo_c1_ecm_exit_on())) ||
         relayed_brake || relayed_fsm0 || relayed_buttons || c3_ecm || fsm3_masked || fsm5_masked || spoofed);
}
static safety_config volvo_c1_init(uint16_t param) {
  volvo_c1_long = GET_FLAG(param, VOLVO_C1_PARAM_LONG);
  volvo_c1_brake_test = volvo_c1_long && GET_FLAG(param, VOLVO_C1_PARAM_BRAKE_TEST);
  volvo_c1_takeover = volvo_c1_brake_test && GET_FLAG(param, VOLVO_C1_PARAM_TAKEOVER);
  volvo_c1_pullaway = volvo_c1_brake_test && GET_FLAG(param, VOLVO_C1_PARAM_PULLAWAY) && !volvo_c1_takeover;
  volvo_c1_pa_state = VOLVO_C1_PA_IDLE;
  volvo_c1_pa_last_req = 0;
  volvo_c1_pa_spoof_done = true;
  volvo_c1_pa_spoof_started = false;
  volvo_c1_cam_target = false;
  volvo_c1_cam_frames_clear(&volvo_c1_ecm4_frames);
  volvo_c1_cam_frames_clear(&volvo_c1_pedal_frames);
  volvo_c1_ecm4_sent = false;
  volvo_c1_pedal_sent = false;
  volvo_c1_brake_light_seen = false;
  volvo_c1_brake_light_on = false;
  volvo_c1_brake_light_now = false;
  volvo_c1_cam_clean_raw = false;
  volvo_c1_ecm_hold_raw = false;
  volvo_c1_ecm_standby_raw = false;
  volvo_c1_auto_set_budget = 0U;  // armed only once the car has moved (a car started at a standstill isn't a stop)
  volvo_c1_cam_frames_clear(&volvo_c1_cam_request);
  volvo_c1_cam_frames_clear(&volvo_c1_cam_mode);
  volvo_c1_cam_frames_clear(&volvo_c1_brake_frames);
  volvo_c1_cam_frames_clear(&volvo_c1_fsm0_frames);
  volvo_c1_fsm0_active_valid[0] = false;
  volvo_c1_fsm0_active_valid[1] = false;
  volvo_c1_fsm0_relayed = false;
  volvo_c1_fullstop_sent = false;
  volvo_c1_c2_hold = false;
  volvo_c1_c2_stopped = false;
  volvo_c1_tko_active = false;
  volvo_c1_tko_cancel_sent = false;
  volvo_c1_tko_resume_seen = false;
  volvo_c1_ecm_exit_fast = false;
  volvo_c1_cam_frames_clear(&volvo_c1_tko_tpl_req);
  volvo_c1_cam_frames_clear(&volvo_c1_tko_tpl_req_masked);
  volvo_c1_cam_frames_clear(&volvo_c1_tko_tpl_mode);
  volvo_c1_c3_sent = false;
  volvo_c1_c3_live = false;
  volvo_c1_ecm_engaged_raw = false;
  volvo_c1_ecm_exit = false;
  volvo_c1_cam_frames_clear(&volvo_c1_fsm3_frames);
  volvo_c1_fsm3_sent = false;
  volvo_c1_cam_frames_clear(&volvo_c1_fsm5_frames);
  volvo_c1_fsm5_active_valid = false;
  volvo_c1_fsm5_sent = false;
  volvo_c1_cam_frames_clear(&volvo_c1_ecm_acc_frames);
  volvo_c1_cam_frames_clear(&volvo_c1_ecm7_frames);
  volvo_c1_cam_frames_clear(&volvo_c1_ecm3_frames);
  volvo_c1_cam_alert = false;
  volvo_c1_op_braked = false;
  volvo_c1_relayed = false;
  volvo_c1_pressure_bits = false;
  volvo_c1_brake_status = 0U;
  volvo_c1_brake_hold = false;
  volvo_c1_acc_active = false;
  volvo_c1_acc_braked = false;
  volvo_c1_resume_budget = VOLVO_C1_RESUME_MAX_FRAMES;
  volvo_c1_buttons_stock_valid = false;
  volvo_c1_resume_sent = false;
  volvo_c1_relay_button = 0U;
  volvo_c1_op_request_sent = false;
  volvo_c1_op_mode_sent = false;
  volvo_c1_aol_reset();
  volvo_c1_aol_enabled = (unsigned int)safety.alternative_experience == 32U;
  if (volvo_c1_aol_enabled) {
    static const AolSafetyPolicy policy = {
      .reset = volvo_c1_aol_reset,
      .request_mask = volvo_c1_aol_request,
      .permission_mask = volvo_c1_aol_permission,
      .rx_invalid = volvo_c1_aol_reset,
    };
    aol_policy = &policy;
  }
  static const CanMsg VOLVO_C1_TX_MSGS[] = {
    {VOLVO_C1_FSM_1, VOLVO_MAIN_BUS, 8, .check_relay = true},
    {VOLVO_C1_PSCM_1, VOLVO_PARTY_BUS, 8, .check_relay = true},
    {VOLVO_C1_BUTTONS, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_BUTTONS, VOLVO_PARTY_BUS, 8, .check_relay = false},
  };
  // check_relay off: the camera's own frames reach the car whenever OP may not send
  static const CanMsg VOLVO_C1_LONG_TX_MSGS[] = {
    {VOLVO_C1_FSM_1, VOLVO_MAIN_BUS, 8, .check_relay = true},
    {VOLVO_C1_PSCM_1, VOLVO_PARTY_BUS, 8, .check_relay = true},
    {VOLVO_C1_BUTTONS, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_BUTTONS, VOLVO_PARTY_BUS, 8, .check_relay = false},
    {VOLVO_C1_ACC_REQUEST, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_ACC_MODE, VOLVO_MAIN_BUS, 8, .check_relay = false},
  };
  static const CanMsg VOLVO_C1_BRAKE_TEST_TX_MSGS[] = {
    {VOLVO_C1_FSM_1, VOLVO_MAIN_BUS, 8, .check_relay = true},
    {VOLVO_C1_PSCM_1, VOLVO_PARTY_BUS, 8, .check_relay = true},
    {VOLVO_C1_BUTTONS, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_BUTTONS, VOLVO_PARTY_BUS, 8, .check_relay = false},
    {VOLVO_C1_ACC_REQUEST, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_ACC_MODE, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_BRAKE_MESSAGES, VOLVO_PARTY_BUS, 8, .check_relay = false},
    {VOLVO_C1_FSM_0, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_ECM_ACC, VOLVO_PARTY_BUS, 8, .check_relay = false},
    {VOLVO_C1_ECM7, VOLVO_PARTY_BUS, 8, .check_relay = false},
    {VOLVO_C1_ECM3, VOLVO_PARTY_BUS, 8, .check_relay = false},
    {VOLVO_C1_FSM_3, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_FSM_5, VOLVO_MAIN_BUS, 8, .check_relay = false},
    {VOLVO_C1_ECM4, VOLVO_PARTY_BUS, 8, .check_relay = false},
    {VOLVO_C1_PEDAL_AND_BRAKE, VOLVO_PARTY_BUS, 8, .check_relay = false},
  };
  static RxCheck volvo_c1_rx_checks[] = {
    {.msg = {{VOLVO_C1_PSCM_1, VOLVO_MAIN_BUS, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{VOLVO_C1_FSM_0, VOLVO_PARTY_BUS, 8, 100U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{VOLVO_C1_PEDAL_AND_BRAKE, VOLVO_MAIN_BUS, 8, 100U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{VOLVO_C1_SPEED, VOLVO_MAIN_BUS, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{VOLVO_C1_BRAKE_MESSAGES, VOLVO_MAIN_BUS, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{VOLVO_C1_CEM_0, VOLVO_MAIN_BUS, 8, 40U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{VOLVO_C1_BRAKE_LIGHT, VOLVO_MAIN_BUS, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
  };
  safety_config ret = BUILD_SAFETY_CFG(volvo_c1_rx_checks, VOLVO_C1_TX_MSGS);
  if (volvo_c1_brake_test) {
    ret = BUILD_SAFETY_CFG(volvo_c1_rx_checks, VOLVO_C1_BRAKE_TEST_TX_MSGS);
  } else if (volvo_c1_long) {
    ret = BUILD_SAFETY_CFG(volvo_c1_rx_checks, VOLVO_C1_LONG_TX_MSGS);
  } else {
    // lateral only: steering, the relayed PSCM frame and cancel/resume
  }
  return ret;
}
const safety_hooks volvo_c1_hooks = {.init = volvo_c1_init, .rx = volvo_c1_rx_hook, .tx = volvo_c1_tx_hook};
