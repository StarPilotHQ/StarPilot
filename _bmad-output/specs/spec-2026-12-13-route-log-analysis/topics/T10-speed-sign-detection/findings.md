# T10 — Speed-limit sign detection (vision SLC source)

Scope: topic T10 only. No code edits. No cross-topic conclusions.
Data: `comma-four/2026-12-13-msk` — 308 segments (≈5.1 h logged, ≈3.4 h moving >10 km/h), device swaglog, params.
Note: `route-index.json` from the brief does not exist in this folder; routes were derived from segment names.

## 1. Claim and verdict

Claim: "traffic speed-limit sign detection may not be working; check success rate."

Verdict: **On this device, on this day, the vision speed-limit source produced zero usable readings.**

- 0 `valid` speed observations in 22,233 `slcVisionObservation` messages (308 segments).
- 0 `vision` readings of kind `valid` in 332,601 `slcState` frames. The accepted limit came from `map` in 100% of accepted frames.
- The device-side vision log (`vision.ru_smoke.speed`) shows 4,422 forwards, every one `speed_kph=0, confidence=0.0`.
- The video clearly contains Russian round red-ring speed signs (20/30/40/50/70). An offline replay found ≥ 20 distinct readable signs that the device did not report.

Success rate (device, as logged): **0 of ≥ 20 verifiably visible signs ≈ 0 %.** The real denominator (all signs passed) is unknown; see §7.

## 2. Data and method

1. rlog (all 308 segments): counted `slcVisionObservation` (status, speed, confidence, stop boxes) and `slcState` (selected source, per-source readings, status, accepted limit), plus `carState` (vEgo) and `slcCruiseEvent`. Scripts: `scripts/t10_scan.py`, `scripts/t10_scan2.py`.
2. swaglog (456 files): `vision_slc` daemon events (`vision.ru_smoke.*`, `vision.session_reset`). Script: `scripts/t10_swag.py`.
3. Params: `tuning/params/ShowSpeedLimits = 1`, `SpeedLimitController = 1`.
4. Code reading: `openpilot/starpilot/speed_limits/vision/{producer,observation,traffic_signs,model}.py`.
5. Offline video replay (fcamera = the stream the producer prefers; 1344×760): the workspace's `TrafficSignModelCore` was run on 228 moving segments at 5 fps (66,443 frames, ≈3.7 h of video). Then `observe()` was run on the 33 segments with hits (a) at 5 fps and (b) at one frame per 3.8 s, the cadence the device log implies. Scripts: `scripts/t10_replay.py`, `scripts/t10_obs.py`, `scripts/t10_crops.py`.
6. Hand-labelled the 77 hit crops (`evidence/hits_0..2.jpg`).

Replay was run with OpenCV 5.1.0 on macOS in a throw-away `--target` dir (`/tmp/t10cv`); the repo `.venv` has no `cv2`, and nothing in the repo or venv was modified. The device uses OpenCV 4.11 on ARM64.

## 3. What the device logs show

### 3.1 Producer output (rlog, `slcVisionObservation`)

| Item | Value |
|---|---|
| Messages | 22,233 (stream `road` 22,226, `unknown` 7) |
| `status=unknown` (no confirmed sign) | 22,161 (99.7 %) |
| `status=unavailable` | 68 |
| `status=stale` | 4 |
| `status=valid` | **0** |
| Segments with any vision message | 289 of 308 |
| `modelId` | matches `observation.MODEL_ID` (`be6f47…:6e3c59…`) |
| Message rate | ≈1.2 Hz overall (4069 msgs in 53 segments for the busiest route) |
| Gaps between messages | p50 0.21 s, p90 1.86 s, p99 2.0 s, max 2.99 s; 39 % of gaps > 1 s |

STOP side-channel (separate head): 22,161 frames carried STOP evidence, 99 contained ≥ 1 box (confidence 0.601–0.728, i.e. all below the 0.7 confirmation level except a few). Not analysed further here.

### 3.2 Device-side vision log (swaglog, `vision_slc`)

- Running code is branch `local/wk2-smoke-71-2026-12-09`, commit `3594ac673cee…`, with `openpilot/starpilot/speed_limits/vision/ru_smoke.py`. **Neither the commit nor `ru_smoke.py` exists in this workspace** (`feature/jeep-wk2-2019-alpha-long`). Device code could not be audited.
- `vision.ru_smoke.speed`: 4,422 events across 13 producer processes. **All have `speed_kph=0`, `confidence=0.0`.** Parameters: `imgsz=256`, `windows=1`, `budget_s=1.45`.
- `forward_ms`: p50 1,166 ms, p90 1,254 ms, max 1,545 ms (offline replay of the workspace detector on a Mac: ≈70 ms mean/frame, different model/hardware, not comparable).
- Cadence: e.g. 861 forwards in 54.5 min = one forward per ≈3.8 s. This fits the producer's own back-off (`processing_interval = min(3 s, 2.5 × processing time)`, `producer.py`). At 50 km/h that is one sampled frame per ≈52 m; at 90 km/h per ≈95 m.
- `vision.ru_smoke.stop`: 180 events, all `stops=0`.
- `vision.session_reset` ×73: `camera_stream_changed` 23, `camera_reconnect` 23, `admission_driving_model_unready` 16, `camera_stream_unavailable` 7, `completion_clock_or_age` 4. Normal start-up churn; 16 `SIGINT` kills by manager at route ends. No inference exceptions logged.

### 3.3 Producer absent for part of the driving

Routes `2e` (≈257 s moving) and `36` (≈505 s moving, 163 s > 50 km/h) have ≤ 2 vision messages. The swaglog producer process ended at 16:12 and 17:24 and the next one starts 16:16 / 20:44. ≈760 s (≈6 % of moving time) had no vision output at all. Cause not determined from the available logs.

## 4. Did the controller consume detections?

No — nothing arrived to consume. The gating itself is not what blocked it:

- Vision source enabled: `slcState.sourceReadings[vision].enabled = True` in 19,445 / 19,445 change rows. Dashboard source disabled. `slcState.enabled = True` in 17,812 rows, `displayOnly` in 1,633.
- `vision_observation()` (`observation.py`) would accept the messages (modelId and stream match; receipt age ≤ 1 s) but only for `status == valid` with speed 1–55 m/s. None existed.
- `slcState` source readings, 332,601 frames: vision `unknown` 247,355 (74 %), `stale` 85,246 (26 %), `valid` 0. Stale = last message older than 1 s (see the p90 gap above); it is irrelevant while there is no valid result, but would drop a valid sign if heartbeats were not renewed.
- `slcState.source` / `acceptedSource`: `map` 176,740 frames, `none` 155,861. Vision never selected, never accepted.
- Map reported 6 limits (40/50/60/70/80/90) with 40 valid→valid changes; `driver_adopt` 10 frames; `accepted` 91,989 frames. All limit behaviour on this day came from map data.

## 5. Offline replay of the video (does a sign-reading model work on these frames?)

Setup: workspace `TrafficSignModelCore` (US MUTCD-trained detector + classifier, `right_roi` mode, `is_metric=True`) on `fcamera.hevc`, 228 segments, 5 fps.

### 5.1 Per-frame reads

- 77 hit frames (0.12 % of 66,443) in 32 of 228 segments. Concentrated in routes `2b` (20), `35` (11), `3b` (26), `2d` (7), `38` (5).
- Value histogram of hits: 40 ×42, 30 ×9, 70 ×6, 20 ×6, 35 ×3, 45 ×3, 80 ×3, 50 ×2, 55 ×1, 60 ×1.
- Hand-labelled (`evidence/hits_*.jpg`; blur and darkness make a few uncertain):

| Outcome | Frames | Share |
|---|---|---|
| Correct numeral on a real speed sign | 54 | 70 % |
| Not a speed sign (false positive) | 16 | 21 % |
| Real speed sign, wrong numeral | 4 | 5 % |
| Cannot judge | 3 | 4 % |

- False-positive modes: pedestrian-crossing / bump signs read as 40 or 45 (confidence 0.86–0.95); headlight glare read as 80 for three consecutive frames; billboards (0.49–0.57); bare snow/trees read as 35. Values 35, 45, 55 do not exist as Russian limits.
- Real signs correctly read include 20, 30, 40, 50 (yellow roadwork), 70. Wrong-value examples: a 20 read as 40 at 0.926 (`2c--0`, 35.0 s); an 80 plate read as 40.

### 5.2 After temporal confirmation (`observe()`)

| Mode | Published changes | Notes |
|---|---|---|
| 5 fps (fast device) | 44 changes, ≈27 distinct episodes | ≈ 19 plausible correct, ≈ 8 wrong (35/45 on non-signs, 80 glare, 40 on a pedestrian sign, one wrong numeral). |
| One frame per 3.8 s (device cadence) | **2** | one `35` (false positive), one `30` (plausible). |

At the device's observed cadence the workspace model would have confirmed ~1 true sign out of ≥ 20 visible. The device actually confirmed none.

### 5.3 Visual spot checks (ground truth)

`evidence/crops.png`, `evidence/m_h.jpg`: four frames with clear Russian round signs (40, 20, 40, 40). Replay read 40 ✓, 40 for the "20" sign ✗, 40 ✓, a neighbouring 30 plate ✓ (the 40 beside it unread). Signs here are 25–45 px across in a 1344 px frame, dim (dusk/night, snow), often under a yellow warning plate.

### 5.4 Recall proxy via map limit changes

40 map valid→valid limit changes while moving; replay had a hit within ±20 s of only 2 (5 %). The proxy is weak: map boundaries are not sign positions and many urban 60 km/h zones have no sign. Not a recall figure. A hand check of `38--7` at 3 s shows a triangle + round sign pair that is unreadable from motion blur at night.

## 6. FP / FN indicators

| Indicator | Evidence |
|---|---|
| FN (device) | Strong: 0 valid reads vs ≥ 20 visible, readable signs in replay (e.g. 2b--5 @39 s, 2b--12 @3 s, 2d--17 @39 s, 35--6 @45 s, 3b--11 @28 s). |
| FP (device) | None observed on device (no valid output at all). |
| FP (workspace model, offline) | 21 % non-sign frames, 8 / 27 confirmed episodes wrong. Systematic triggers: pedestrian signs, glare, impossible values. |
| Latency/cadence | 1.17 s per forward, one inference per ≈3.8 s → one sample per 50–95 m of road; a sign is readable for only a few seconds. |
| Lighting | ≈ 75 % of moving time is after dusk (Moscow, mid-December); readable hits are rare in dark/snow frames. |
| Availability | `unavailable`/`stale` 72 msgs, 73 session resets; producer silent for ≈760 s of driving (§3.3). |

## 7. Limits of this analysis

- Device code not auditable (`ru_smoke.py`, commit `3594ac67…` not in the repo), so the cause of "always 0" is unknown. Candidate causes visible from evidence: a smoke/diagnostic recogniser that outputs 0 by design or fails on Russian round signs, and the ≈1 s forward / 3.8 s cadence. These are hypotheses, not findings.
- Replay used the workspace model (US MUTCD plates), not the device's `ru_smoke` path; OpenCV 5.1 vs 4.11. It shows what the frames contain and what a reference model can read, not what the device model would read.
- Ground truth is partial: no exhaustive sign inventory. Precision is from 77 hand-labelled crops (labels uncertain for ~10 blurry ones). Recall is bounded below (≥ 20 visible signs missed) but the true total is unknown.
- Replay at 5 fps of fcamera only; ecamera (wide) not replayed. No per-frame alignment between rlog vision messages and replay frames (both agree there was never a valid result).
- `IsMetric` taken as true (Russian car, km/h); the param is not in the exported params.
- `route-index.json` absent.

## 8. Evidence index

- `evidence/hits_0.jpg`, `hits_1.jpg`, `hits_2.jpg` — 77 labelled hit crops (header = read value @ confidence).
- `evidence/crops.png`, `evidence/m_h.jpg` — four ground-truth sign frames.
- `evidence/hit-crops-meta.json` — segment, time, read, proposal box for each crop.
- `scripts/` — scan, replay, observe, crop and swaglog scripts (run with `.venv/bin/python`; the replay scripts need `PYTHONPATH` to a `cv2`).
- Raw counts used above: `/tmp/t10_scan.json`, `/tmp/t10_scan2.json`, `/tmp/t10_rep/*.json`, `/tmp/t10_obs/*.json` (temporary, not kept).
- Code references: `openpilot/starpilot/speed_limits/vision/producer.py` (cadence and status logic), `observation.py` (consumer gate), `model.py` (`US_DETECTOR_CLASSES`, `_confirm_detection`), `openpilot/starpilot/feature_runtime.py` (`requested(... 'vision')`), `openpilot/cereal/custom.capnp` (`StarPilotModelDataV2.VisionObservation`, `SlcState`).
