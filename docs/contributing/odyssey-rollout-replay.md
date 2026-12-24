# Honda Odyssey Nidec interceptor — add rolling hesitation replay coverage

## Summary

Add offline replay coverage for low-speed hesitation behind a moving lead on the Nidec Odyssey with a pedal interceptor. Record the planner acceleration target, longitudinal-controller request, base gas input, rolling-assist contribution, final interceptor command, and measured acceleration together so we can isolate where the response falls short.

This draft documents the replay and proposes telemetry and regression coverage for review. It contains the comparison results and implementation criteria.

## Reproduction

Examples come from Dec. 23 StarPilot logs at commit `0bacf37729`. The speed and acceleration values below are window summaries. Pedal is the normalized interceptor output.

| Route and time | Speed | Planner target | Controller request | Measured acceleration | Recorded pedal |
|---|---:|---:|---:|---:|---:|
| `26` at 21:35 | 3.3 mph | 0.350 m/s² | 1.149 m/s² | 0.004 m/s² | 0.1075 |
| `2a` at 11:12 | 5.9 mph | 0.433 m/s² | 0.781 m/s² | 0.216 m/s² | 0.1036 |
| `26` at 15:04 | 8.8 mph | 0.182 m/s² | 0.705 m/s² | 0.225 m/s² | 0.1026 |
| `26` at 18:34 | 10.5 mph | 0.235 m/s² | 0.662 m/s² | 0.187 m/s² | 0.1019 |

A lead was present and the logged brake output was zero in each case. The planner target was modest, but the longitudinal controller was already requesting more acceleration than measured.

## Replay result

The interceptor implementation from StarPilot `802edc898c50` was run on recorded inputs at its 50 Hz update rate. The replay assumes nominal stored gas and wind factors of 1.0. Across five hesitation events, modeled pedal differed from logged pedal by 0.0011–0.0100 mean absolute normalized pedal units. Private rlogs stay local.

A bounded sensitivity calculation increased only the estimated existing rolling-assist contribution by 50%, subject to its current cap. Median added pedal ranged from 0.0006 to 0.0072. The 5.9 mph case had the largest median change, while the strongest hesitation near 3.3 mph barely changed. The earlier launch surge case still admitted a small additional command in some frames, so this experiment does not clear a live tune for use.

## mvl-boston comparison

Replay three separate changes on top of StarPilot's Odyssey interceptor: the mvl-boston base pedal map, that map plus its positive pedal rise limit, and the rise limit alone. The rate limit is 0.004 per 50 Hz update, equivalent to 0.20 normalized pedal units per second. Brake, driver override, and disengagement still pass through the existing StarPilot gating. This comparison holds StarPilot's planner inputs and learning logic fixed.

| Hesitation window | StarPilot modeled median pedal | mvl-boston map | Paired median change |
|---|---:|---:|---:|
| 3.3 mph | 0.1134 | 0.0930 | −0.0205 |
| 5.9 mph | 0.1068 | 0.0796 | −0.0272 |
| 8.8 mph | 0.1027 | 0.0757 | −0.0268 |
| 9.2 mph | 0.1355 | 0.1011 | −0.0344 |
| 10.5 mph | 0.1021 | 0.0772 | −0.0249 |

The mvl-boston map reduced pedal in every hesitation window. The rise limit alone left median pedal unchanged in all five. Include both as replay comparisons. Keep the proposed PR focused on capturing pedal response and reproducing the hesitation.

[mvl-boston pedal map and rise limiter](https://github.com/mvl-boston/opendbc/blob/e2d413a4b03a948937571edf6f774ac6de968a91/opendbc/sunnypilot/car/honda/gas_interceptor.py)

## What limits assistance in the replay

The 3.3 mph case is already at full acceleration shortfall weighting in every sampled frame. Its median rolling-assist contribution is 0.0244 out of the 0.025 maximum and it reaches that cap in 45% of the frames. This explains why multiplying the existing assist adds almost nothing there. The higher-demand extension has zero weight throughout this case, which is below its 2.3 m/s speed threshold.

The 8.8 and 10.5 mph cases are different. They never hit the assistance cap. The assist is already fading as speed approaches the 5 m/s end of the rolling-assist range. Keep those cases separate in the results so a change aimed at one mechanism cannot hide a regression in the other.

## Stable branch comparison

The base for this proposal is StarPilot stable at `b30674c9`. Its interceptor does not include the testing branch’s Odyssey-specific rolling assist or launch backoff. Applying the stable interceptor to the same recorded inputs produced the following median normalized pedal output.

| Speed | Stable | Testing |
|---|---:|---:|
| 3.3 mph | 0.1015 | 0.1134 |
| 5.9 mph | 0.0966 | 0.1068 |
| 8.8 mph | 0.1083 | 0.1027 |
| 9.2 mph | 0.1382 | 0.1355 |
| 10.5 mph | 0.1185 | 0.1021 |

In the historical launch-surge input, modeled peak pedal was 0.4283 on stable and 0.2476 on testing. These are fixed-input comparisons initialized with nominal learned factors. They do not predict the vehicle’s acceleration or establish that a tuning change is ready for stable.

## Implementation and acceptance criteria

- In the existing Odyssey interceptor path, capture the pre-shaping gas input, acceleration shortfall, assist before and after its cap, and final pedal command. Reuse the logged speed, planner target, controller request, brake output, and measured acceleration for comparison.
- Reproduce the five hesitation windows offline and include the historical surge as a separate regression input. Keep raw rlogs local. Include synthetic command-level fixtures for the cap-bound case and the speed-fade case so tests can run without the private logs.
- Verify zero interceptor command on driver gas, driver brake, commanded braking, and longitudinal disengagement. These four synthetic checks passed in the offline harness. Add coverage for transitions from an active command and for clean reset on re-engagement.
- Keep the diagnostics PR behavior-preserving. Evaluate any follow-up cap or speed-fade change separately, with measured evidence of better rolling acceleration and no increase in launch overshoot.
