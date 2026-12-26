# T01 — Set+/Set− vs stock ACC set speed (desync)

Analyst: T01 only. No code edits. Evidence from rlog (button edges) + qlog (cross-check); scratch scripts in `/tmp/t01`.

## 1. Claim

Set+/Set− appears to use *current vehicle speed* as the base, so StarPilot's max/cruise speed desyncs from stock ACC's set speed (example: stock 80, current 60, Set+ ×5 → stock 85, StarPilot 65). Stock ACC / `vCruiseCluster` must be SoT; speedometer for current speed.

## 2. Evidence

### 2.0 Data used / stratification
| Window | Route(s) | Mode | Set± bursts analysed | Gap `carState.vCruise − stock set` after burst |
|---|---|---|---|---|
| A (alpha long + radar) | `0000002d`, `00000038` | `pcmCruise=False` | 6 + 12 | 0000002d: +10…+45 kph (6/6 ≥5); 00000038: 8/12 ≥5 (−25…+10) |
| B (visual only, alpha long still on) | `00000039` | `pcmCruise=False` | 14 | 12/14 ≥5 (−12…+31) |
| C (alpha long off) | `0000003b` | `pcmCruise=True` | 0 button events emitted (non-alpha path emits no Set±); 108k engaged samples | **vCruise == stock set 100% of samples** |

Notes: qlog `carState` is decimated to 10 Hz and drops most 10 ms button edges (e.g. 0000002d qlog had 1 accel press in 31k samples), so rlog `carState`+`carControl`+`can` were used for button/before-after analysis. Stock ACC active state read from raw CAN `DAS_4` (0x1F5) `ACC_STATE==4` (set) and `ACC_SET_SPEED_KPH`.

### 2.1 The claim reproduces exactly (window A, route `00000038`, seg 49–50, t≈2994–3004 s)
- Stock ACC re-set by driver: stock set = **84**, `vEgo` 77.4 kph (speedometer ≈ 84).
- `carState.vCruise`/`vCruiseCluster` = **70** (stale SP value restored on resume, see 3.3).
- Six Set+ taps: stock 84 → **90**, vCruise 70 → **76**. Offset −14 preserved; SP never adopted stock 84/85/…/90 (CAN `DAS_4` shows 84,85,…,90).

### 2.2 Window B (route `00000039`, seg 21, t≈1291–1295 s)
- stock 85 / vCruise 91 → 5× Set+ → stock 90 / vCruise 96 (offset −6 kept).
- Seg 23 t≈1399: first Set+ at wheel speed 85.7 kph → stock set **92**, SP **80** (SLC/other target, not stock). 8× Set+ → stock 99 / SP 88; then 10× Set+ → SP 100 while stock ends at 75 (stock re-snapped to speedometer mid-sequence).
- Seg 19 t≈1183 / seg 22 t≈1333: Set+ press moves stock 90→68 and 90→86 (stock re-snaps to speedometer), SP stays 90/96.

### 2.3 Window A route `0000002d` (very large offsets)
- Engage t≈1332 s seg 22: wheel speed 71.3, stock set 78 (first Set), SP initial **100** → +1,+1 taps: stock 80 / SP 102. Stock then 80 while SP 120 after a hold (seg 23).
- Hold at seg 37: stock 75→80→90→100 (5-snap then +10/0.5 s); SP 111→120→130→140→**145** (clamped at V_CRUISE_MAX). Stock never above 100 while SP 145 → persistent 45 kph gap.
- Standstill Set− (seg 48): stock 100→90; SP 145→**100** (re-init to floor, not stock). Engage/cancel cycles: stock and SP diverge each time.

### 2.4 Speedometer vs `vEgo` (answers "speedometer vs GPS?")
- Chrysler `carState.vEgo`/`vEgoRaw` = **wheel speed** (`SPEED_1`) through KF; **not GPS**.
- `carState.vEgoCluster` is never populated by Chrysler; `interfaces.py` copies `vEgo` into it. Verified: `vEgoCluster == vEgo` in every sampled row (A/B/C).
- True speedometer is on CAN: `UNKNOWN_340` (addr 0x340/832, byte 7 = `SPEED_DIGITAL`, kph on this EU Jeep despite "mph" label in DBC). Evidence:
  - 990 samples: `SPEED_DIGITAL / vEgo_kph` median **1.087** (p5 1.077, p95 1.104); mean +5.5 kph at 50–70 kph.
  - At 5 first-Set events (0x39 seg 5/7/23, 0x38 seg 6/17) `ACC_SET_SPEED_KPH == SPEED_DIGITAL` exactly (72/80/92/70/70) while `vEgo` = 66.3/74.1/85.8/64.6/64.1.
  - ⇒ stock set speed is in **speedometer units**; SP `vCruise` is compared against **wheel-speed** `vEgo` → even a "synced" number is ~8–9 % apart in physical terms.

### 2.5 Window C (control)
- `0000003b` (alpha long off): `carState.vCruise == cruiseState.speed×3.6` for 100 % of engaged samples; same for `vCruiseCluster`. No desync.

## 3. Mechanism (file:line)

1. **Chrysler WK2 alpha long forces software cruise.** `opendbc_repo/opendbc/car/chrysler/interface.py:106` `ret.pcmCruise = False`; `carstate.py:98-121` (`wk2_2019_long`): `cruiseState.enabled=False`, stock `ACC_ACTIVE` not the owner; `interface.py:28-38` `update_button_enable` engages on Set+/Set−/Res release.
2. **Stock set speed is parsed but ignored by SP's cruise helper.** `carstate.py:104` fills `cruiseState.speed` from `DAS_4.ACC_SET_SPEED_KPH`, but `openpilot/selfdrive/car/cruise.py:96-97,130-137`: for `not pcmCruise` and `stock_software=False` (only Subaru/Hyundai/Tesla), `v_cruise_kph` is **never** read from `cruiseState.speed`; it goes through `_update_v_cruise_non_pcm` (`cruise.py:205`) → `adjust_v_cruise` (`cruise.py:248`), purely SP-internal arithmetic. Only the `pcmCruise` branch (`cruise.py:137-138`) mirrors stock — that is why window C is in sync.
3. **Baseline sources (all ≠ stock set):**
   - Engage/re-init: `cruise.py:328` `v_cruise_kph = round(clip(CS.vEgo*3.6, floor, 145))` — **wheel speed** (not speedometer, not stock set); floor = `InitialCruiseSpeedKph` (default 40, `params_keys.h:286`; observed floors differ by route, e.g. 70 on 00000038).
   - Resume: `cruise.py:318` restores `v_cruise_kph_last` (SP's own last), not stock.
   - SLC adopt on engage (`card.py:911-935`, `slc_match_on_engage`) can also set a target unrelated to stock (e.g. 80 vs stock 92 in 0x39 seg 23).
4. **Step logic diverges:** `adjust_v_cruise` `cruise.py:258-266` uses `CruiseIntervals` (short 1, held 5 → partial-interval snap to multiples), `cruise_intervals.py:14-16`; stock Chrysler holds step 5-snap then +10/0.5 s. Taps (±1) match; holds do not.
5. **No pull from stock after the fact:** after any stock-only change (stock re-snaps to speedometer when Set is pressed with set<speedometer, cancel/re-Set, stock stalk ignored when stock not in state 4) SP is not corrected.
6. **Consumers use the SP value:** `longitudinal_planner.py:237` (`carState.vCruise`), `controlsd.py:589`, HUD `controlsd.py:912` (`vCruiseCluster`). So the planner ceiling and the displayed cruise speed follow the desynced value.
7. **Unit mismatch:** planner compares `vCruise` (kph, interpreted as true speed) with wheel-speed `vEgo`; stock set is speedometer kph (≈ +8.7 %). `vEgoCluster` is not fed from CAN 0x340, so no speedometer-based conversion is possible today (`chrysler/carstate.py:77-79` + `interfaces.py:242-243`).
8. `wheel_actions.py` is **not** in this path: it only handles configurable steering-wheel *action* buttons (Distance/LKAS/Mode/Star); no reference to Set±, `vCruise`, or `cruiseState`. (Set± reaches `cruise.py` via `carState.buttonEvents` only.)

## 4. Root cause

**Confirmed** (A/B windows, WK2 alpha long): SP `v_cruise_kph` on Chrysler alpha-long is an independent software state initialised from wheel-speed `vEgo`/`InitialCruiseSpeedKph`/SLC/last-SP value and then stepped by Set±; stock ACC's `DAS_4` set speed is never adopted, so every Set± preserves the initial offset. The "speedometer vs GPS" question: neither — base is **wheel-speed vEgo** (no GPS), while stock/dash numbers are speedometer (+~8.7 %).

**Not supported:** "Set+ uses vEgo as base on *each press*". Only the engage/re-init path (`cruise.py:328`) uses vEgo; later presses are relative to SP's own `v_cruise_kph` (e.g. 70→76 above), which is why desync persists rather than resets.

## 5. Severity

**High** for WK2 alpha-long users: cruise ceiling (and HUD set speed) silently differs from stock dash by up to 45 kph (A), 6–31 kph (B); safety-relevant expectation violation (car can exceed what driver sees on stock cluster, or be capped lower). 14/18 sampled Set± bursts in A and 12/14 in B had |gap| ≥5 kph. Zero impact in C (stock cruise active path).

## 6. Candidate fix (not implemented)

1. **Make stock ACC SoT for WK2 alpha long:** in `cruise.py` treat WK2 alpha-long like `stock_software` (or add a Chrysler hook): when `cruiseState.speed > 0` (stock state 3/4), set `v_cruise_kph`/`v_cruise_cluster_kph` from `cruiseState.speed×3.6` on engage, resume, and whenever stock set changes (not only at `not enabled`). Do not synthesise Set±/hold steps locally for this brand; mirror stock's step pattern (tap 1, hold 5-snap/10).
2. **Populate the speedometer:** parse `0x340` byte 7 (`SPEED_DIGITAL`, kph) into `vEgoCluster` (WK2 2019) with hysteresis; fallback to `vEgo×~1.087` only if absent.
3. **Unit bridge for the planner:** convert stock/cluster set speed → planner (true-speed) space using the live `vEgoCluster/vEgo` ratio before it enters `longitudinal_planner`, keeping `vCruiseCluster` in cluster units for HUD.
4. Engage when stock has a valid set speed: use it instead of `CS.vEgo` (`cruise.py:328`); only fall back to speedometer speed (not wheel speed) if stock set is 0.
5. Regression tests: replay `00000038` seg 49–50 and `00000039` seg 21/23 and assert `vCruiseCluster == cruiseState.speed` after every Set± burst.

## 7. Open questions

- Is stock ACC actually driving (state 4) while SP alpha long commands accel, or is SP the sole actuator? (`cruiseState.enabled` is forced False; CAN shows `ACC_STATE=4` in A/B bursts.) Determines whether stock set speed is also a *hard* ceiling.
- Why SP initial = 100 on 0000002d (SLC target vs `InitialCruiseSpeedKph`)? `InitialCruiseSpeedKph`/SLC params not in captured `tuning/params`.
- Does `0x340[7]` update rate/rounding match cluster in all gears/low speed (<20 kph)? Only sampled 30–90 kph.
- Why does stock not step in some A bursts (e.g. 0000002d seg 23 hold: stock stuck at 80 while SP 102→120)? Probably stock ACC not in state 4 (standby); not verified per-burst.
- Exact user-reported sequence (80/60/5 taps) not isolated verbatim; nearest equivalents are 2.1 and 2.2.

## 8. Non-findings

- GPS is not used for `vEgo`/cruise on this path (wheel speed KF); no evidence of GPS-derived base.
- `wheel_actions.py` has no Set±/cruise logic (not involved).
- Window C: no desync (pcmCruise mirrors DAS_4).
- Single-tap ±1 steps are consistent between SP and stock; differences come from baseline and hold-step logic.
- `vCruiseCluster` always equals `vCruise` in A/B (`cruise.py:279-280`, `cruise.py:299`), so it carries no independent stock information on this path.
