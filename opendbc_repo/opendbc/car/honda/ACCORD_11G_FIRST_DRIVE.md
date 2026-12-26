# Accord 11G alpha long: first-drive test plan

What to check on an Accord 11G before relying on alpha long: the radar takeover, that the car returns to stock, the
stops, Always On Lateral and the dash, plus logs for tuning.

**Results so far (one car, 2023–2026 Accord 11G Hybrid, three drives on 2026-12-23/24):**

- **Stage 1:** the radar went silent ~0.1 s after the relay opened, and no takeover fault occurred.
- **Stage 5, lanes:** confirmed from the logs.
- **Stage 6:** confirmed on word 114.
- **Still to do:** stage 2, stage 4's final-stop check, and stage 5's lead car.
- **Stage 7:** a mostly-city drive, plus one hard slowdown at ~72 mph (−3.5 m/s² commanded, −3.4 to −3.6 m/s² achieved).

Work through the stages in order. Don't start a stage until the one before it has passed. Stop as soon as an abort
condition happens (see the end), and keep the route.

## Before the drive

1. **Read and save every stored fault code with a scan tool, before installing the device,** and again after the drive.
   openpilot never clears codes. At startup it reads the radar's, the camera's and the brake module's and logs them
   (`stored DTCs ...`), but the brake module may not answer on the buses the device can reach, so its codes need the
   scan tool.
2. Run a development build, not a prebuilt release: the 11G long profile is debug-only.
3. **Check that the Panda runs firmware with the 11G long safety.** The device uses the Panda firmware stored in the
   repo (`panda/board/obj`), not firmware built from source, and flashes it on the first start. In the log, find
   `Panda <serial> connected, version: DEV-xxxxxxxx-...-DEBUG`: `xxxxxxxx` must be the start of the hash of a commit
   that includes the 11G long safety in `honda.h`. If it doesn't, stop. The car would be running firmware without
   the 11G long safety (82/83, 114/115, the 2.0 m/s² cap).
4. Settings: `AlphaLongitudinalEnabled` on, `ExperimentalMode` as you prefer. Keep `AlwaysOnLateral` **off** until
   stage 6.
5. Make sure full logs (rlogs) are kept and can be uploaded or copied off the device.
6. Have a passenger to watch the dash and take notes or video, if you can. Use an empty car park for stages 3–5.

## What to record

For every stage, the route name and the approximate time of anything notable. The signals worth plotting:

| What | Where in the log |
|---|---|
| Takeover result | `logMessage`: `Honda CAN FD long: radar handover complete X s after the relay opened`, or `... radar handover fault: relay_closed / radar_active / radar_returned`, or `... brake module cruise fault X s after the radar handover` |
| Cruise fault | `carState.accFaulted`, `carState.cruiseState.available` |
| What openpilot asked for | `carControl.actuators.accel`, `carControl.actuators.longControlState`, `longitudinalPlan` targets |
| What the car did | `carState.vEgo`, `carState.aEgo` |
| Panda state | `pandaStates[0].safetyParam` (82/83, or 114/115 with Always On Lateral), `controlsAllowed`, `alternativeExperience` |
| Steering | `carControl.latActive`, `carState.steeringPressed`, EPS status |

## Stage 1: startup, parked (in P, engine on)

Turn the car on with the device installed and leave it in P for 30 s. Do this **three times**, with a full ignition
cycle (car off, doors closed, about 1 min) in between.

- **Pass:**
  - no cruise or brake-system warning on the dash
  - the `radar handover complete` line in every log, with its time
  - cruise is available once the handover completes
- **Collect:** the three handover times. The fault limits are 3 s from the relay opening to the radar going silent
  (`HANDOVER_TIMEOUT_FRAMES`) and 10 s for the relay (`RELAY_TIMEOUT_FRAMES`). Both are estimates: if the real time is
  anywhere near 3 s, stop and report it before driving.
- **If a fault appears:** note which it was. openpilot shows a cruise fault for the rest of that drive; don't count on
  stock cruise until the next start. If the fault came from the takeover and lasted 3 s, Alpha Longitudinal is now off
  in the settings, and the next start must be on Honda ACC and say so ("Using Honda ACC"). Check that too.
- **Codes must not build up:** compare the scan-tool codes after these starts, and again after several drives on
  different days, with the list from before. A lost-communication code for the radar means the takeover gap is noticed.

## Stage 2: back to stock

1. Turn `AlphaLongitudinalEnabled` off, then do an ignition cycle.
2. Do one more ignition cycle with the device unplugged.

- **Pass, both times:**
  - Honda ACC, collision mitigation braking and Road Departure Mitigation are all available
  - no warnings on the dash
  - the stock radar's lead car shows on the dash
- **This is the most important check:** it proves the radar isn't left switched off after an alpha-long drive. If
  anything is missing, stop testing and read the fault codes.

Turn alpha long back on for the rest of the plan.

## Stage 3: car park, no lead

Engage from about 20–30 km/h.

- Change the set speed up and down: smooth acceleration, no surge. Acceleration should top out around 2.0 m/s².
- Press the gas to override, then release: no lurch on release.
- Brake to disengage: openpilot lets go at once, and no gas is sent while braking.
- Come to a full stop and hold, then resume.
- Turn cruise main off and on.
- **Pass:** smooth throughout, with no cruise fault and no dash warning.

## Stage 4: stops behind a lead

Ideally use a helper car you can talk to, on an empty road or car park, at 30 km/h or less.

1. **Ordinary stop:** the lead brakes gently to a stop. openpilot's stop should be smooth, with no double stop and
   no surge near walking speed.
2. **Final-stop check, only if safe and with a helper:** start a gentle stop behind the lead. Once openpilot is
   clearly in its final stop, the lead brakes firmer.
   - **Pass:** openpilot brakes harder promptly, with no long lag.
   - **Expect:** a firmer onset, then smooth.
   - Note the time.
3. Stop-and-go: the lead pulls away, and openpilot follows.
4. **Queue creep (new in StarPilot, for all openpilot-long cars):** when stopped close behind the lead (2.5–6 m) and
   the lead edges forward slowly, openpilot may move off gently (planner target at most 0.18 m/s²). Expect a smooth
   start that stays well behind the lead. Note the time either way.

- **Collect:** times of every stop. The new final-stop rule uses starting values (`STOP_FOLLOW_*`,
  `STOP_RAMP_BYPASS_DROP` in `canfd_longitudinal.py`) that the logs will tune.
- Without a helper, skip step 2 and rely on ordinary traffic stops in stage 7.

## Stage 5: dash

While engaged, on a marked road or in a car park with lines:

- **Lanes:** shown while openpilot steers, following the road. Note whether they look too wide, too narrow,
  offset, or too short.
- **Lead car:** a marker in your lane while openpilot is following one. It should not flicker between positions
  and should be roughly where the car actually is.
- **When it's gone:** with openpilot disengaged, the lane and lead disappear (idle radar).
- Photos or a short video help most here: the encoding came from eyezenheim2's car.

## Stage 6: Always On Lateral

Turn `AlwaysOnLateral` on, then do an ignition cycle. `pandaStates[0].safetyParam` should now read 114 (or 115).

| Do | Expect |
|---|---|
| Cruise main on, without engaging | openpilot steers |
| LKAS button | steering on or off as with stock 11G Always On Lateral |
| Engage alpha long, then brake | speed control ends, steering continues |
| Cancel | speed control ends, steering continues |
| Reverse | steering stops; it comes back in Drive |
| Cruise main off | steering and speed control both end |

- **Pass:** every row as expected.
- Also confirm stage 1 still passes with Always On Lateral on. Steering waits for the handover to complete at
  startup.

## Stage 7: normal driving

Only after stages 1–6 pass: a normal mixed drive of at least 30 minutes, with highway, traffic and stops.

- Note anything uncomfortable: late braking, hard braking, slow follow, cut-ins handled badly.
- Keep the route for replay and tuning.

## Abort conditions

Disengage, pull over when safe, and note the time if any of these happens:

- a cruise fault, brake-system, collision-mitigation or steering warning on the dash
- unexpected acceleration, or braking much harder than the situation needs
- openpilot not letting go when you brake or press the gas
- any stage 2 check failing

## Send back

- route names, with times of anything notable
- the `Panda ... connected, version:` line
- the three stage-1 handover times, and any fault line
- the fault-code lists from before and after the drive
- dash photos or video
- pass or fail for each stage
