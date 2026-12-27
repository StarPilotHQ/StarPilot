# Honda Odyssey steering replay near 6 mph and 41–42 mph

## Scope

The Dec. 23 Odyssey logs report modified EPS identity `39990-THR,A020` and StarPilot testing revision `0bacf37729`, with the generic torque controller, friction 0.17, and factor 1.8775. This proposal targets stable at `b30674c9`. Its generic policy lacks the Odyssey-specific hands-off taper present in the logged revision. The StarPilot replay baseline comes from the testing logs.

The mvl-boston angle PID comes from `sp-honda-dev-202608` at `cf49ac511a` and its pinned opendbc revision `e2d413a4b0`. Its Odyssey gains are 0.28 proportional, 0.08 integral, and 0.00006 feedforward. Both implementations use a linear Odyssey CAN request map with magnitude up to 4096 counts.

## Results

Nine eight-second windows were replayed on recorded speed, curvature request, wheel angle, and vehicle model parameters. StarPilot command reconstruction RMSE was at most 0.0061 in normalized units. The sensitivity runs preserve the observed output shaping and estimate friction-related feedforward by subtracting nominal feedforward.

| Replay candidate | Near 6 mph (3 windows) | Near 41–42 mph (6 windows) |
|---|---:|---:|
| mvl angle PID 0.28 / 0.08 | 4.0× logged StarPilot command RMS | 2.5× |
| Angle PID 0.30 / 0.10 on the same mvl replay | 4.3× | 2.7× |
| StarPilot with 10% less estimated friction-related feedforward | 6.4% lower than rebuilt baseline | 6.3% lower |
| StarPilot with 10% less logged proportional contribution | 3.7% lower than rebuilt baseline | 3.5% lower |

RMS covers 2–5 Hz. The mvl replay reached the normalized limit for up to 12.5% of a low-speed window and 16.6% of a road-speed window. Fixed-input replay measures command variation. Wheel response and path tracking require separate validation.

## Proposed regression coverage

- Route 24 at 30:36 and route 26 at 10:20 and 24:04 capture near-6 mph hunting. Use these to isolate the actual friction contribution.
- Route 2a at 5:00 and route 24 at 7:24 cover roughly 41–42 mph. Command and wheel correlation differed, and reducing the estimated friction-related term raised peak request in some windows. Evaluate these separately.
- Capture nominal feedforward, applied friction, the error and jerk feeding friction, and the output command in the existing lateral telemetry. Record the output taper when the tested revision has one.
- Score command RMS, peak request, and time at the command limit offline. Keep private rlogs local and verify wheel response and tracking before proposing a runtime tune.
