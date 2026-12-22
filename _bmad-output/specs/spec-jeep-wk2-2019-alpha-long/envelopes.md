# WK2 2019 long envelopes

## Current (2026-11-28 routes `0000000b`, `0000000e`; ~76k stock-ACC-active DAS_3 frames)

- Braking mode (`ACC_DECEL_REQ=1`, 17,126 frames): `ACC_DECEL` −4.00 … +0.45 m/s² (p01 −2.17, median −0.75); −2.0 while held at standstill
- Not braking (`ACC_DECEL_REQ=0`, 58,893 frames): `ACC_DECEL` always raw 4094 (+4.0) = idle value, **not** an acceleration
- `ACC_DECEL_REQ` only ever 0/1; `ENGINE_TORQUE_REQUEST_MAX`=1 whenever not braking
- `ENGINE_TORQUE_REQUEST`: −49.2 … +381.5 Nm (p99 286, p99.9 339); braking phase −23 … −36 Nm
- Torque vs aEgo (+0.4 s, a>0.2): 0–8 m/s ≈ 101·a+56; 8–14 m/s ≈ 130·a+71; 14–20 m/s ≈ 165·a+124 Nm
- Stock aEgo under ACC: p99 1.78, max 3.0 m/s²
- `ACC_BRK_PREP` fires routinely before ordinary ACC braking (not an AEB indicator); `COLLISION_BRK_PREP` never set
- OEM FCW = 0x346 byte0 bit5 (0x33, latched 3.0 s); 0x13 = stock standstill-hold timeout. 1 Hz + on change

## OP clamps (code)

- Accel −3.5 … +2.0 m/s² (Nov 28 log fit); feedforward torque = base(v)+gain(v)·accel from the same fit (~454 Nm at +2 m/s² / 20 m/s)
- Torque **ceiling** is powertrain-variant at fingerprint: EU CRD Overland air **570 Nm** (OEM MultiJet peak; shadow ACC never reached it), gasoline **353 Nm**. Panda allows up to 570. Not the ~381 Nm ACC log peak.
- One DAS_3 per stock radar frame, sent on the next 10 ms cycle (inter-frame gap). Panda: ≥2 ms after the stock frame, one TX per stock counter, counter stock+2 only
- Braking: `DECEL_REQ=1`, `ACC_DECEL`=accel (panda: raw 2558 … 3378), torque ≤ 0, MAX bit 0
- Not braking: `DECEL_REQ=0`, `ACC_DECEL` raw 4094, torque = feedforward clamped to the variant ceiling, MAX bit 1
- Hysteresis: enter braking < −0.1, leave > +0.1
- Standstill hold −2.0; `ACC_STANDSTILL`=stopping; `ACC_GO`=starting + RESUME every 10 frames
- Yield (no TX) on OEM FCW, `COLLISION_BRK_PREP`, `ACC_FAULTED`, `DECEL_REQ`>1, stock braking < −3.5, or bus-0 CAN health degradation
- While moving, stock ACC braking firmer than −1.0 is a floor on the OP request
- Mass at fingerprint: EU CRD Overland air curb 2522 kg (+STD_CARGO); US 3.6 gasoline curb 2153 kg (+STD_CARGO)

## Superseded (`00000004` segs 3–7)

- `ACC_DECEL` −1.79 … +4.00 (the +4.00 was the idle value misread as accel); torque −52 … +268 Nm
