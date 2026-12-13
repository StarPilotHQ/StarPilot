# Follow-gap baselines (Deep Recon — technical)

**Decision this supports:** Critique Alexey’s Aggressive/Standard/Relaxed/Traffic gap & accel suggestions and speed-dependent gap curve (topics T06/T07). Not log truth.

**Access date:** 2026-12-13

## Industry / standards

| Source | Claim | Cite |
|--------|-------|------|
| ISO 15622:2018 | Min selectable time gap ≥ 0.8 s; at least one setting in 1.5–2.2 s above 8 m/s | ISO 15622 sample PDF |
| Ford ACC (owner manual table @ 100 km/h) | Gaps ≈ 1.0 / 1.4 / 1.8 / 2.2 s (sport→comfort) | Ford ACC gap table |
| Commercial ACC field study (Delft) | Short/Med/Long ≈ 1.1 / 1.7 / 2.2 s @ 97 km/h; long gaps → frequent cut-ins | Transportation Research Record paper |
| FHWA CACC human factors | Manual comfort ~1.1–1.7 s; drivers often pick shortest ACC gap (~1.1 s) when available | FHWA report 13045 |

## openpilot / StarPilot native

| Personality | Upstream `get_T_FOLLOW` (s) | StarPilot named following presets |
|-------------|----------------------------|-----------------------------------|
| Aggressive | 1.25 | `close`: (1.25 @ ~45 mph, 1.0 @ ~70 mph) |
| Standard | 1.45 | `medium`: (1.45, 1.2) |
| Relaxed | 1.75 | `far`: (1.6, 1.4) |
| Traffic (StarPilot) | n/a upstream | `traffic`: (0.75 @ 0, 1.6 @ ~25/0.447 mph breakpoint pair) |

Also: `STOP_DISTANCE = 6.0 m`, comfort brake 2.5 m/s²; safe obstacle distance ≈ `v²/(2a) + t_follow*v + STOP_DISTANCE` (not raw bumper gap).

Device snapshot 2026-12-13: `LongitudinalPersonality=2` (relaxed), custom profiles **disabled** (`enabled: false`), all profiles on `dom_default` following → runtime uses native/DOM defaults rather than Alexey’s proposed ratios.

## Critique of user suggestions

User proposal (from Aggressive base):

- Aggressive ≈ stock ACC lowest gap
- Standard = 150% gap, −10% accel/brake
- Relaxed = 200% gap, −20% accel/brake
- Traffic = 70% gap, −20% accel/brake

**Better framing (time-headway, not percent of unknown stock meters):**

1. Treat **Aggressive** as ~stock shortest gap ≈ **1.0–1.1 s** time gap (Ford sport / Delft short), not a free “percent of length.”
2. **Standard** ≈ **1.35–1.45 s** (~1.25–1.4× aggressive), not 1.5× — 150% of 1.1 s = 1.65 s which is already “long” and known to invite cut-ins.
3. **Relaxed** ≈ **1.6–1.75 s** (~1.5–1.6× aggressive), not 2.0× (2.2 s is ISO “long/comfort” and cut-in prone in urban EU traffic).
4. **Traffic** ≈ **0.7–0.9 s** with **higher** jerk/accel authority than relaxed (user’s −20% accel fights stop-and-go); StarPilot already has a `traffic` following preset — tighten low-speed end, keep a floor ≥ ~0.6–0.7 s for safety.
5. Accel/brake: prefer **jerk cost / max accel curves** already in personality profiles over blanket ±% of “force.” Aggressive: higher accel + lower jerk cost; Standard: baseline; Relaxed: lower accel + higher jerk cost; Traffic: moderate accel, **tighter** follow, not weaker accel.

## Speed-dependent gap (user car-length ideas)

User: &lt;30 km/h → 1 length; stop-go → 0.5; 80+ → 2; 100+ → 3 (≈4.5 m length).

Equivalent rough time gaps (length/v): at 30 km/h (8.3 m/s) 1 length ≈ **0.54 s**; at 80 km/h 2 lengths ≈ **0.40 s**; at 100 km/h 3 lengths ≈ **0.49 s**. Those highway figures are **far below ISO τmin 0.8 s** and unsafe as steady-state targets.

**Recommended continuous policy (time gap, then convert to distance):**

- `t_follow(v) = clip(t0 + k*v, t_min, t_max)` or piecewise linear on the existing 0–90 mph following curve grid.
- Suggested Aggressive curve anchors (time gap): 0 mph stop buffer via `STOP_DISTANCE`; **15 km/h → 0.85 s**; **30 → 0.95 s**; **50 → 1.05 s**; **80 → 1.15 s**; **100 → 1.25 s**; **130 → 1.35 s**.
- Standard = Aggressive + ~0.20 s; Relaxed = Aggressive + ~0.40 s; Traffic = Aggressive − ~0.25 s with `t_min ≥ 0.65 s` and extra stop gap in stop-and-go.
- Car-length UI can be derived from `t_follow * v + stop_buffer` for display, but **control must stay in seconds + stop distance**, not raw lengths.

## Sources

1. ISO 15622:2018 (sample) — time gap minima  
2. Ford Adaptive Cruise Control gap table — 1.0/1.4/1.8/2.2 s  
3. Delft ACC field test (TRR) — 1.1/1.7/2.2 s; cut-ins on long gap  
4. FHWA CACC report 13045 — human/ACC gap preferences  
5. comma openpilot `long_mpc.get_T_FOLLOW` — 1.25/1.45/1.75 s  
6. StarPilot `profile_document.FOLLOWING_PRESET_CURVES` — close/medium/far/traffic
