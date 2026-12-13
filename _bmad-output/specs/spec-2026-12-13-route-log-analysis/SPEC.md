---
title: 2026-12-13 MSK route log analysis
slug: 2026-12-13-route-log-analysis
companions:
  - signal-cheatsheet.md
  - research/follow-gap-baselines.md
  - route-index.json
sources: []
---

# SPEC — Today’s Routes Log Analysis & Fix Plan

## Why

Alexey observed ACC sync, engagement, gap, rubberbanding, SLC, and lateral faults on 2026-12-13 (MSK) Jeep WK2 drives. Logs are already downloaded. We need evidence-backed root causes and one compact, safety-first fix plan before any code changes.

## Capabilities

- **CAP-1** — Intent: Produce eleven independent topic findings from today’s routes. Success: each `topics/TNN-*/findings.md` has claim, evidence, mechanism, root-cause status, severity, candidate fix, and non-findings.
- **CAP-2** — Intent: Merge overlapping causes into one remediation plan. Success: `FIX-PLAN.md` collapses remediations, orders by safety, cites modules/tests, and is review-clean enough for later `bmad-build`.

## Constraints

- Safety first; performance and accuracy next; comfort only when safety-neutral.
- Stock ACC max (`vCruiseCluster` / factory set speed) is inviolate except downhill-coast surplus.
- Vehicle speedometer (`vEgoCluster`) is SoT for current speed where needed; GPS secondary.
- No code edits, Param writes, flashes, or re-downloads in this run.
- One agent per topic T01–T11; no cross-topic conclusions in Phase 1.
- Prefer qlog triage, rlog confirmation; stratify windows A/B/C.

## Non-goals

- Implementing or merging fixes in this run.
- Full-day video labeling beyond sampled T10 evidence.
- Changing FLM / lateral learning unless T03/T11 prove it is required.

## Success signal

Eleven findings files exist; `synthesis/overlap-matrix.md` and `FIX-PLAN.md` exist; `bmad-review` findings recorded; Alexey can approve or reject the fix plan without re-reading raw logs.
