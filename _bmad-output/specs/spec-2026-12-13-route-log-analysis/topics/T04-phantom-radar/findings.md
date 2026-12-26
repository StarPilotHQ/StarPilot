# T04 — Phantom radar returns / slowdowns / refusal to accelerate

Analyst: T04 only. No code edits, Param writes, or re-downloads. No cross-topic conclusions.
Date of analysis: 2026-12-13. Fingerprint: `JEEP_GRAND_CHEROKEE_2019_EU_CRD`, branch `local/wk2-smoke-71-2026-12-09` @ `3594ac673` (same commit all day).

## 1. Claim

> Slowdowns / refusals to accelerate, possibly due to phantom radar returns.

Testable restatement:

1. Does openpilot (A: radar assist ON) decelerate or hold back acceleration more than visual-only (B), in a way tied to radar-only objects?
2. Do any deceleration episodes occur with no real (vision-confirmed) lead?
3. Which code paths could let a radar return act on the plan? Only two exist:
   - `Wk2LeadPolicy` (`radar.py`): refines a vision lead with a matching radar track. It never creates a lead (needs `lead_prob > 0.5`).
   - `StationaryObjectCap` (`stationary_object.py`): caps `aTarget` from a persistent stationary radar track in the model path. This is the only place a radar-only object can affect the plan.

## 2. Method, data, stratification

**Data.** `rlog.zst` for all 308 segments (all 19 routes), parsed at `longitudinalPlan` rate (~20 Hz, 351,583 frames). Per frame I extracted `longitudinalPlan` (`aTarget`, source, `shouldStop`, `fcw`), `radarState` leadOne/leadTwo (`present`, `dRel`, `vLead`, `modelProb`, `radar`, `radarTrackId`), `carState`, `carControl`, `selfdriveState`, `modelV2` (`leadsV3[0]`, path), and `radarTracks`. Swaglog `jeep_stationary_cap` events were used to validate a replay.

**Replay.** I ran the repo's own `StationaryObjectCap.update()` and `match_track()` on every frame, using `STOP_DISTANCE` from `follow_distance.py`.
- Validation on A: replay gives 167 state transitions; swaglog has 166 `jeep_stationary_cap` events.
- Time per state agrees within about 10%: confirmed brake 63.0 s replay vs 63.7 s logged; unconfirmed hold 4.8 s vs 5.1 s.
- So the replay is a faithful stand-in for the cap.
- On B it is a counterfactual ("what the cap would have done"). B has no logged cap events.

**"Engaged" frames:** `longActive && selfdriveState.enabled && !gas && !brake`.

**Stratification.** `route-index.json` labels route windows by time only. The CarParams in the rlogs show the labels are not homogeneous, so I re-stratified:

| Stratum | Routes | Frames | Engaged long time | Distance | Notes |
|---|---|---|---|---|---|
| **A** (alpha long + radar assist) | `28`, `29`, `2b`, `2c`, `2d`, `31`, `33`, `35`, `38` (`radarUnavailable=false`, `openpilotLongitudinalControl=true`) | 259k | **1.378 h** | **66.1 km** | `28`, `29` and most of `2b` were not engaged |
| **A-nolong** (labelled A, but not alpha long) | `2e`, `2f`, `32`, `36`, `37` (`radarUnavailable=true`, long off) | 21k | 0 | n/a | No `radarTracks`. Stock ACC active 0.19 h / 9.3 km |
| **B** (visual only) | `39` | 38.6k | **0.252 h** | **15.7 km** | See evidence of radar-off below |
| **C** (alpha long off) | `3a`, `3b` | 33k | 0 | n/a | Stock ACC, 0.29 h / 14.9 km. `aTarget` is not applied; `3b` has `radarUnavailable=true` |

**Evidence B really is radar-off.**
- `leadOne.radar` is true in 0 of 22.6k B lead frames. In A, 85% of lead frames are radar-matched.
- `radarTracks` is still published in B (about 4 points per frame), so the toggle is downstream of radard input.
- Swaglog has 0 `jeep_stationary_cap` events in B. The replay says the cap would have produced 33 transitions in B, so the cap was also off.
- Mechanism of the toggle: not visible in swaglog (no log line; same commit/branch all day). Taken as given from the window definition.

**Caveats.**
- **B is small:** 0.25 h, 15.7 km, 38 deceleration episodes. Most B driving is above 60 km/h.
- **C and A-nolong are stock ACC.** Their radar and internal decisions are not logged, so phantom radar cannot be classified there. They serve only as an ego-deceleration baseline.
- **Early swaglog clock is bogus.** Lines before the clock sync carry October timestamps. All cap events used here fall on 2026-12-13 15:16–21:25 MSK.
- **Scripts.** Scripts are in `evidence/`. They read intermediate extracts from `/tmp/t04/seg` and `/tmp/t04/rep`, which are ephemeral. Re-run `extract.py` and `replay.py` first (`PYTHONPATH=openpilot:.`).

## 3. Evidence

### 3.1 Deceleration episodes (`aTarget`) — A vs B

Episode = engaged `aTarget` below threshold for at least 0.5 s (gaps up to 0.25 s merged). Class is taken at the episode's minimum.

| | A | B | B/A per km (approx. 95% CI) |
|---|---|---|---|
| Engaged time / distance | 1.378 h / 66.1 km | 0.252 h / 15.7 km | n/a |
| Episodes with `aTarget` < −0.5 | 141 (102/h, **2.13/km**) | 38 (151/h, **2.42/km**) | 1.14 (0.80–1.62) |
| Episodes with `aTarget` < −1.0 | 45 (32.7/h, **0.68/km**) | 10 (39.8/h, **0.64/km**) | 0.94 (0.47–1.87) |
| …with a vision lead present at the minimum | 140 of 141 | 37 of 38 | n/a |
| …with no lead (source `cruise`) | 1 | 1 | n/a |
| Of the lead-present episodes, `leadOne.radar=true` | 112 of 140 | 0 of 37 | n/a |
| Lead decel episodes with headway > 2.2 s and `vRel` > −0.5 (unjustified-looking) | **1 of 140** (3.75 m, near-stopped, 0.8 s) | 0 of 37 | n/a |
| Median closing speed at minimum | −1.5 m/s | −1.2 m/s | n/a |
| Median `aTarget` minimum | −0.89 | −0.80 | n/a |

- Per-km deceleration rates are statistically indistinguishable between A and B.
- Per-hour rates differ (102/h vs 151/h) only because of route mix: B is mostly above 60 km/h (0.19 of 0.25 h). The speed-stratified per-hour comparison is still noisy (B at or below 60 km/h has 0.06 h).

**Matched conditions** (engaged, lead prob > 0.9, `vEgo` > 3 m/s). Mean `aTarget` (fraction below −0.5) for A vs B:

| Headway / `vRel` bin | A | B |
|---|---|---|
| 1.2–1.8 s, `vRel` −2 to −0.5 | −0.56 (53%) | −0.58 (50%) |
| 1.8–2.5 s, `vRel` −2 to −0.5 | −0.32 (21%) | −0.30 (23%) |
| 1.8–2.5 s, `vRel` −0.5 to 0.5 | −0.04 (1.6%) | +0.02 (1.3%) |
| 2.5–3.5 s, `vRel` −0.5 to 0.5 | +0.15 (0.9%) | +0.22 (0.7%) |
| 1.8–2.5 s, `vRel` < −2 (fast closing) | **−1.03** (84%) | −0.57 (60%) |
| 1.2–1.8 s, `vRel` < −2 | −1.37 | −0.94 |

- Where A and B differ, A brakes harder on fast-closing leads at close headway. Sample is small (B ≈ 10 s per cell).
- This is the opposite of a phantom signature: the lead is real and closing.
- No bin shows A braking more on non-closing or opening leads.

### 3.2 No real lead, or weak lead, but deceleration

| Check | A | B |
|---|---|---|
| Frames with no leadOne, engaged | 267 s | 58 s |
| …with `aTarget` < −0.5 | 2.6 s (1.0%) | 0.85 s (1.5%) |
| …of which any radar track in path (`nstat`), cap active, or radar involvement | **none** (`nstat`=0, 1–2 tracks) | **none** |
| `leadOne.radar=true` with `modelProb` ≤ 0.5 | **0 frames** | n/a |
| Weak-prob (< 0.8) lead frames | 110 s, `aTarget` < −0.5 for 0.55 s (0.5%) | 64 s, 0 s |
| `leadOne` present but `modelV2` lead0 prob < 0.5 (filter lag) | 15.2 s | 6.1 s |
| `aTarget` < −0.5 while lead pulling away (`vRel` > 0.5) | 3.65 s (radar-flagged 44%) | 0.55 s |

The only meaningful no-lead decelerations:
- **A:** route `38`, seg 35, 2.5 s, `aTarget` −0.99, source `cruise`, 85 km/h with set speed 100 km/h, no in-path radar tracks.
- **B:** route `39`, seg 22, 0.8 s, `aTarget` −1.19, source `cruise`, 79 km/h with set speed 96 km/h.

Neither involves radar. Their cause is in the cruise-source path (other topics), not here. FCW frames: 0 in A and B.

### 3.3 Stationary-object cap (only radar-only actor on accel)

Time per cap state, engaged. "Binding" means `|aTarget − cap|` < 0.03.

| Cap state (A, from replay) | Active | Binding |
|---|---|---|
| Vision-confirmed brake (cap about −0.6 to 0) | 63.0 s | 29.8 s |
| Vision-confirmed creep | 21.8 s | 9.9 s |
| Vision-confirmed hold | 1.9 s | 1.4 s |
| **Unconfirmed (radar-only) hold, cap = 0** | **4.8 s** | **3.8 s** |
| **Unconfirmed (radar-only) creep, cap 0.3–0.8 m/s²** | **19.3 s** | **4.8 s** |
| Unconfirmed brake | 0 | 0 |

- Unconfirmed cap that actually bound `aTarget` in A: **8.6 s of 4960 s engaged (0.17%, about 6 s/h).**
- Unconfirmed cap active (any) in A: 24.1 s in 24 episodes (17/h).
- B counterfactual: 10.1 s in 12 episodes, binding 0.3 s. B actual: not applied.

All 24 A unconfirmed episodes share these traits:
- A vision lead (prob ≈ 1) was present in every frame.
- In 20 of 24 the stationary object was beyond the lead (median gap +12 m, up to +45 m).
- Ego speed was low (median 4.6 m/s; maximum 13.4 m/s in one 0.2 s episode).
- The lead already governed `aTarget`, which was often negative.
- The cap added "no throttle beyond about 0.6 m/s²" or "hold 0" for 0.1–2.9 s.

The 4 episodes where the object was nearer than or level with the lead:
- Two are at standstill (route `2c` seg 3, object 2.2 m vs lead 6.8 m, 0.75 s; route `2d` seg 49, object 7.1 m vs lead 8.5 m, 2.9 s).
- **Two are the closest thing to a real phantom in the data:** route `35` seg 26, at 8–9 m/s, a radar-only object 16.6 and 19.9 m ahead sits inside a vision lead at 26.6 and 28.7 m that was moving at 8–10 m/s. The lead was driving through that spot, so the object is not an obstacle. It held `aTarget` at ≤ 0 for 0.15 s and 0.25 s (0.4 s total), so the effect was negligible.

Longest cluster: route `31` seg 15, 16:32:09–16:32:40 MSK.
- 17 successive track IDs (4742 to 4944) at 17–48 m, one after another as ego advanced, with a taxi lead at 10 m.
- The qcamera frame shows a road tunnel with side niches and pillars, so these are probably structure clutter inside the lateral gate.
- Evidence: `evidence/tunnel_route31_seg15_t38s.jpg`. Visual confirmation is limited to qcamera at night.

Route `38` seg 38 (21:23, `d_rel` 57 m) and route `35` seg 12 (17:06, 32.8 m) are urban queues. They are probably real stationary traffic ahead. Frames in `evidence/`.

**Cap state chatter.** At a stop distance of about 2.5 m the cap value is about 1e-20 to 1e-45 and its sign flips. The logged state alternates brake↔creep every 0.1–0.3 s.
- Examples: 17:01:35–17:01:44 (about 30 transitions) and 21:25:21–21:25:23.
- Control impact is nil (cap ≈ 0), but it inflates the swaglog event count (166 events) and hides real transitions.

### 3.4 Radar vs vision lead (`Wk2LeadPolicy`) — handoff steps

- Radar-matched engaged frames in A: 3,811 s.
- Radar minus vision `dRel`: median **+1.19 m** (radar reads further; relative median +3.8%, 5–95% = −2.4 to +4.7 m). `vLead` difference: median 0, 5–95% = −1.5 to +1.7 m/s.
- **Radar minus vision is not pessimistic.** A radar `dRel` shorter than vision by more than 2 m occurs in 6% of frames, and `aTarget` there averages +0.13 (2.4% below −0.5).
- Radar `vLead` lower than vision by more than 1.5 m/s: 201 s, `aTarget` mean −0.11, 8.7% below −0.5, 1.9% below −1.0. This is the worst-case slice and is a real closing-speed disagreement, not a phantom.
- **Radar↔vision flips on leadOne: 2,286 in 4,693 s of lead time** (about 1 per 2 s).
  - Concentrated in routes `38` (873), `35` (533), `31` (457).
  - Typical radar→vision step: `dRel` median −4.6 m (IQR −5.9 to −1.8), `vLead` 5–95% = ±2.3 m/s.
  - 301 flips have |`dvLead`| > 2 m/s in one frame.
  - Effect on the plan is modest: within 1 s after a flip, 6.2% of flips show an `aTarget` drop of at least 0.5, against 3.2% for non-flip frames. Mean `aTarget` shift is −0.026.
- `radarTrackId` switches: 81/h in A. `|ΔvLead|` > 1.5 m/s per frame: 440/h in A vs 30/h in B.
- In B, vision-only `dRel` is much noisier: |Δ`dRel`| > 1.5 m per frame is 12,598/h, against 2,670/h in A.
- Counterfactual B: `match_track` would have matched a radar track in 81% of B lead frames (A actual: 85%). The cap and match in B are therefore representative of A's environment.
- `leadTwo` is identical to `leadOne` in distance in 99% of A frames and 97% of B frames.
  - Plan `source` (`lead0`/`lead1`) is therefore a tie-break artifact: `lead1` is 11% of lead-sourced time in A and 74% in B. It is not evidence of a different lead.

### 3.5 "Refusal to accelerate"

- **Free-road hold-back episodes** (no lead or headway > 3.5 s, headroom to set speed > 3 m/s, `aTarget` < 0.2 for at least 3 s): A 28 (20/h), B 6 (24/h).
  - In A, 8 of 28 had the cap active, all with a vision lead present (5–60 m, low speed). 0 had no lead.
  - The others are lead-limited, cruise-source or low-speed; none involves radar tracks in path.
- Plan wants but car does not (`aTarget` > 0.5 and `accelCmd` < 0.1): A 0.25 s total, B 0.1 s. There is no loss between plan and command.
- No-lead `aTarget` < 0.3 with in-path stationary tracks (`nstat` > 0): 0 s in A and B. The cap needs a lead-present context to bind in this data.

### 3.6 Ego deceleration (`aEgo` < −0.8 for at least 1 s, ACC/long on, `vEgo` > 3)

| Stratum | Episodes / km | Episodes | Notes |
|---|---|---|---|
| A | **1.06** | 70 over 65.9 km | 1 no-lead episode |
| B | **0.57** | 9 over 15.7 km | 0 no-lead; B/A ratio 0.54 (CI 0.27–1.1) |
| A-nolong (stock ACC) | 1.07 | 10 over 9.3 km | |
| C (stock ACC) | 1.07 | 16 over 14.9 km | |

- Stratified by speed:
  - At or below 60 km/h: A 1.44/km vs B 2.73/km (B 6 episodes over 2.2 km).
  - Above 60 km/h: A 0.63/km (17 episodes) vs B 0.30/km (4 episodes).
  - The above-60 km/h episodes in A: 15 of 17 are lead-closing (`vRel` −0.5 to −5 m/s, prob ≈ 1) and 13 of 17 are radar-matched; one is the no-lead cruise-source case and one has a non-closing lead (`vRel` +0.3).
- Stock ACC (A-nolong, C) matches A's ego deceleration rate (1.07/km), so A is not elevated relative to the factory system.
- B's lower rate is inside sampling noise.

## 4. Mechanism

1. **Phantom lead creation is structurally blocked.** `Wk2LeadPolicy.lead()` returns `present: False` unless `lead_prob > 0.5`. A radar track can only replace the range/speed of a vision lead if it matches within the range/lateral/speed gates. Data agree: 0 radar-flagged lead frames with `modelProb` ≤ 0.5, and 1 no-lead cruise-source deceleration per window, both with no in-path radar tracks.
2. **Radar can still act without vision agreement through the stationary cap**, but only as an acceleration limit.
   - Cap = hold/creep while the object's in-path persistence is at least 10 frames and its travel time is at least 2 s.
   - Brake needs vision confirmation (`vision_confirms` → `match_track`).
   - Observed: unconfirmed objects (tunnel structure, roadside or queue objects beyond a nearer lead) cap acceleration at 0–0.8 m/s² for short intervals. In A this bound the plan for only about 8.6 s in 1.38 h.
3. **Radar↔vision handoff discontinuity.** Radar and vision `dRel` disagree by up to ±5 m. The match gate (15% range) flips frequently, so `dRel`/`vLead` jump. The plan's reaction is small but measurable (double the baseline probability of an `aTarget` drop of at least 0.5 s within 1 s).
4. **Closing-speed asymmetry.** Radar `vLead` is more responsive on fast-closing leads, so A brakes harder than B on identical headway/closing bins (§3.1). This is a real-lead effect, not a phantom effect.

## 5. Root-cause status

| Item | Status |
|---|---|
| Phantom radar *lead* causing slowdowns | **Not supported** by the logs (A and B). No radar-only lead path; 0 frames with a radar lead at `modelProb` ≤ 0.5; deceleration episodes are lead-justified (1 of 140 questionable, a near-stopped queue). |
| Stationary cap throttling acceleration on radar-only objects | **Confirmed mechanism, low prevalence.** About 8.6 s binding in 1.38 h (0.17%). Always with a vision lead present (object beyond the lead in 20 of 24 episodes); tunnel structure is the likely clutter source at one site. Not shown to cause a driver-visible slowdown on its own. |
| Radar↔vision handoff steps | **Confirmed mechanism, small effect.** Real `dRel` steps of about 5 m; 6.2% vs 3.2% chance of a 0.5 m/s² drop after a flip. |
| A vs B difference in deceleration rate | **No significant difference per km** (2.13 vs 2.42 and 0.68 vs 0.64). B has low statistical power (0.25 h). |
| Alexey's perceived slowdowns/refusals | **Not attributable to phantom radar from this data.** Candidates are lead-closing (real), cruise-source (`aTarget` −0.99 at 85 km/h, no lead) and low-speed lead-limited holding. These belong to other topics; not concluded here. |

## 6. Severity

- Phantom-radar-induced slowdown: **Low** (no instance found).
- Stationary cap unconfirmed hold/creep: **Low** (comfort and drivability only; cap never brakes without vision confirmation; 0.17% of engaged time).
- Handoff steps: **Low–Medium** (comfort; rate is high, effect small).
- Cap state chatter: **Low** (observability only).

## 7. Candidate fixes (no edits made)

1. **Observability first.** Log the stationary-cap state and value into a per-frame message (for example a debug field next to `longitudinalPlan`), not only edge-triggered swaglog. The cap is invisible in rlog except through a lower `aTarget`, which is why a replay was needed here. Also debounce the sign-flip chatter at the stop gap (clamp |cap| < 1e-3 to 0 or apply hysteresis).
2. **Do not apply creep/hold for unconfirmed objects that are beyond a nearer vision lead, and drop an unconfirmed object that a moving vision lead has already driven through (object inside the lead's range while the lead is moving).** This removes 20 of 24 A unconfirmed episodes (objects beyond the lead) plus the 2 moving-lead cases, without touching the confirmed-brake cases.
3. **Tunnel/structure clutter.** For radar-only objects, require range-rate consistency over a longer persistence (more than 10 frames) or a lateral spread check, and skip creep entirely inside the unconfirmed 2 s travel-time floor when ego is below about 10 m/s and a lead is present.
4. **Smooth the radar↔vision handoff** in `Wk2LeadPolicy`: add hysteresis (hold the radar match for N frames after the gate fails) and compensate the systematic +1.2 m radar-vision offset before gating.
5. **Add an A/B test route** for B-style visual-only with at least 1 h engaged, including a tunnel, to give the A vs B comparison statistical power.

## 8. Non-findings and limits

- **No** radar-flagged lead with `modelProb` ≤ 0.5 (0 frames), **no** radar-only brake (unconfirmed brake = 0 s), **no** FCW, **no** plan-vs-command loss.
- **No** evidence that the cap caused a visible stop-and-go "refusal" at highway speed: it is limited to 60 km/h by design, and all unconfirmed episodes are at or below about 9 m/s.
- **No** A vs B difference in deceleration per km beyond noise. B power is low (0.25 h).
- A-labelled routes `2e`, `2f`, `32`, `36`, `37` have no radar (`radarUnavailable=true`), and C is stock ACC. They contribute nothing to the A vs B radar question and were excluded from rates.
- Speed-limit, set-speed, curve and cruise-source decelerations (for example `aTarget` −0.99 at 85 km/h with no lead) are outside T04 and not analysed.
- Visual confirmation of "tunnel clutter" is one qcamera frame at night; treat it as likely, not proven. Radar track kinematics in B counterfactuals use `vRel + carState.vEgo`, not radard's Kalman-filtered `vLead`.
- The B window toggle mechanism was not found in swaglog; it is inferred from `leadOne.radar=false` and the absence of cap events.
