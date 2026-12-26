# Signal cheat-sheet (2026-12-13 analysis)

## Environment

- Python: `/Users/alexeya/Projects/StarPilot/.venv/bin/python`
- Data: `/Users/alexeya/Projects/StarPilot-device-data/comma-four/2026-12-13-msk/`
- Index: `route-index.json` (use **rlog file mtimes**, not directory mtimes)
- Windows: A `<21:50` alpha+radar; B `21:50–22:30` visual only; C `>22:30` alpha long off

## Speed / cruise SoT

| Signal | Meaning |
|--------|---------|
| `carState.vEgoCluster` | Speedometer / cluster speed (preferred ego speed) |
| `carState.vEgo` | Fused/wheel speed (often GPS-influenced) |
| `carState.vCruiseCluster` | Stock ACC set / display cruise (preferred cruise SoT) |
| `carState.vCruise` | Internal cruise (may differ from cluster) |
| `carState.cruiseState` | enabled / available / speed / standstill / nonAdaptive |
| `carState.buttonEvents` | Set+/Set-/cancel/resume/gap |

## Longitudinal plan

| Signal | Meaning |
|--------|---------|
| `longitudinalPlan.aTarget` | Requested accel |
| `longitudinalPlan.source` | lead0/lead1/cruise/e2e… |
| `longitudinalPlan.speeds` / `accels` | Trajectories |
| `radarState.leadOne` / `leadTwo` | dRel, vLead, vRel, aLeadK, modelProb, radar, status |
| `selfdriveState.enabled` / `active` / `personality` / `experimentalMode` | Engagement + profile |
| `carControl.actuators.accel` | Commanded accel |
| `carControl.enabled` / long active flags | Control authority |

## Speed limits / SLC

| Area | Look for |
|------|----------|
| `starpilot` custom / UI messages | vision speed limit, SLC state |
| Params | `SpeedLimitController`, `ShowSpeedLimits` |
| Code | `openpilot/starpilot/speed_limits/`, `cruise_ceiling.py`, `downhill_coast.py`, `slc_coast.py` |

## Lateral / faults

| Signal / log | Meaning |
|--------------|---------|
| `selfdriveState.alertText*` / events | Soft disengages, faults |
| `carState.steering*` / EPS faults | Stock lane/ESC disable |
| swaglog | ERROR/CRITICAL, lane, EPS, torque, lateral |

## WK2-specific

- Fingerprint: `JEEP_GRAND_CHEROKEE_2019_EU_CRD`
- Code: `openpilot/starpilot/car/chrysler/` (`aol.py`, `intent.py`, `radar.py`, `stationary_object.py`)
- Wheel: `openpilot/starpilot/controllers/wheel_actions.py`

## Analysis helpers

- `tools/diagnostics/longitudinal.py`
- Prefer sampling: long routes `0000002d`, `00000031`, `00000035`, `00000038` (A); `00000039` (B); `0000003b` (C)
