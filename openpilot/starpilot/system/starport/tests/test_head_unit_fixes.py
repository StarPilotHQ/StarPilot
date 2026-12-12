from dataclasses import replace
from pathlib import Path

import pytest

from openpilot.starpilot.system.starport import head_unit_fixes as hf
from openpilot.starpilot.system.starport.quirk_state import QuirkState, SessionOutcome

RULE = hf.RULES[0]
BOLT = dict(RULE.match)
CFG_ON = {"head_unit_experiments": True, "head_unit_experiment_rules": [RULE.id]}


def pick(config, labels=BOLT, transport="wired", q=None, key="bt:AA", car_type="builtin", profile="default"):
  return hf.select(config, labels, transport, q or QuirkState(Path("/nonexistent/q.json")),
                   key, car_type=car_type, profile=profile)


def test_shipped_rules_validate():
  assert hf.validate_rules() == []


@pytest.mark.parametrize("change", [{"head_unit_software_version": "W28E-*"}, {"car_year": ""}, {"extra": "x"}])
def test_validate_rejects_wide_rules(change):
  bad = replace(RULE, match={**RULE.match, **change})
  assert hf.validate_rules((bad,))


def test_validate_rejects_missing_evidence():
  bad = replace(RULE, evidence=hf.Evidence("", ()))
  assert hf.validate_rules((bad,))


POLESTAR = {"car_make": "Polestar", "car_model": "PS2", "car_year": "2022", "head_unit_make": "VolvoCars",
            "head_unit_model": "Polestar [AAR]",
            "head_unit_software_version": "AAR.301433653 (6.1 (aareceiver_20260609.02_RC11 RELEASE PROD 1004961323)) 1"}


def test_a_bracketed_head_unit_model_is_allowed():
  """Brackets are literal in an exact match, so they cannot widen a rule."""
  rule = replace(RULE, match=POLESTAR)
  assert hf.validate_rules((rule,)) == []
  assert hf.matches(rule, POLESTAR)
  assert not hf.matches(rule, {**POLESTAR, "head_unit_model": "Polestar [AAX]"})


@pytest.mark.parametrize("wildcard", ["AAR.*", "AAR.?01433653", "a|b", "^AAR", "AAR$"])
def test_wildcards_are_still_rejected(wildcard):
  bad = replace(RULE, match={**RULE.match, "head_unit_software_version": wildcard})
  assert hf.validate_rules((bad,))


@pytest.mark.parametrize("build", ["W46E-V164.3.1-MIHS21A-127", "W48E-V167.3.1-MIHS21A-131", "W59E-V176.5.2-MIHS21A-193", "<ip>", ""])
def test_other_builds_do_not_match(build):
  labels = {**BOLT, "head_unit_software_version": build}
  assert not hf.matches(RULE, labels)
  assert pick(CFG_ON, labels) is None


@pytest.mark.parametrize("field,value", [("car_year", "2020"), ("car_year", "2023"), ("head_unit_model", "MyLink"), ("car_make", "Buick")])
def test_other_cars_do_not_match(field, value):
  assert pick(CFG_ON, {**BOLT, field: value}) is None


def test_near_miss_only_for_same_model_other_build():
  assert hf.near_miss(RULE, {**BOLT, "head_unit_software_version": "W46E"})
  assert not hf.near_miss(RULE, BOLT)
  assert not hf.near_miss(RULE, {**BOLT, "car_year": "2020", "head_unit_model": "MyLink"})


def test_head_unit_labels_skip_redacted():
  assert hf.head_unit_labels({"2": ["Chevrolet"], "9": ["redacted"], "10": [""]}) == {"car_make": "Chevrolet"}


def test_match_is_case_insensitive_exact():
  assert hf.matches(RULE, {k: v.upper() for k, v in BOLT.items()})


def test_experimental_rule_needs_both_opt_ins_and_the_rule_toggle():
  assert pick({}) is None
  assert pick({"head_unit_experiments": True}) is None
  assert pick({"head_unit_experiments": False, "head_unit_experiment_rules": [RULE.id]}) is None
  sel = pick(CFG_ON)
  assert sel and sel.level == 1 and sel.actions == (hf.OPEN_BLUETOOTH,)


def test_experiments_off_beats_populated_state(tmp_path):
  q = QuirkState(tmp_path / "q.json")
  q.begin("bt:AA", BOLT, RULE.id)
  assert pick(CFG_ON, q=q) is not None
  assert pick({**CFG_ON, "head_unit_experiments": False}, q=q) is None


@pytest.mark.parametrize("kwargs", [{"car_type": "adapter"}, {"profile": "aawireless"}, {"profile": "unofficial"}, {"key": ""},
                                    {"transport": "app"}])
def test_gates_block_selection(kwargs):
  assert pick(CFG_ON, **kwargs) is None


def test_wired_selection_with_key():
  assert pick(CFG_ON, transport="wired", key="usb:x") is not None


def test_reverted_trial_stays_off(tmp_path):
  q = QuirkState(tmp_path / "q.json")
  trial = q.begin("bt:AA", BOLT, RULE.id)
  assert trial is not None
  trial["state"] = "off"
  assert pick(CFG_ON, q=q) is None


def test_suggestion_conditions(tmp_path):
  q = QuirkState(tmp_path / "q.json")
  cfg = {}
  early = SessionOutcome(video_seen=True, streamed_s=20, ended_by_car=True)
  assert hf.suggestion(cfg, BOLT, "wired", q, "bt:AA", car_type="builtin", profile="default") is None
  q.record("bt:AA", BOLT, early, now=1)
  assert hf.suggestion(cfg, BOLT, "wired", q, "bt:AA", car_type="builtin", profile="default") is None
  q.record("bt:AA", BOLT, early, now=2)
  s = hf.suggestion(cfg, BOLT, "wired", q, "bt:AA", car_type="builtin", profile="default")
  assert s and s["rule"] == RULE.id
  assert hf.suggestion({"head_unit_experiments": True}, BOLT, "wired", q, "bt:AA", car_type="builtin", profile="default") is not None
  assert hf.suggestion(cfg, BOLT, "wired", q, "bt:AA", car_type="adapter", profile="default") is None
  assert hf.suggestion(cfg, BOLT, "wired", q, "bt:AA", car_type="builtin", profile="aawireless") is None
  assert hf.suggestion(CFG_ON, BOLT, "wired", q, "bt:AA", car_type="builtin", profile="default") is None
  other = {**BOLT, "head_unit_software_version": "W46E"}
  assert hf.suggestion(cfg, other, "wired", q, "bt:AA", car_type="builtin", profile="default") is None
  q.dismiss("bt:AA", RULE.id)
  assert hf.suggestion(cfg, BOLT, "wired", q, "bt:AA", car_type="builtin", profile="default") is None


PAIRING = next(r for r in hf.RULES if r.id == "gm_mychevrolet_w28e_pairing")


def test_validated_bolt_rule_runs_over_wireless_without_any_toggle():
  sel = pick({}, transport="wireless")
  assert sel and sel.rule is PAIRING and sel.level == 3
  assert sel.actions == (hf.OPEN_SENSORS, hf.OPEN_BLUETOOTH, hf.REQUEST_BT_PAIRING)
  assert pick({"head_unit_experiments": False}, transport="wireless").rule is PAIRING
  assert pick({}, transport="wireless", key="").rule is PAIRING


def test_validated_rule_keeps_running_after_early_hang_ups(tmp_path):
  q = QuirkState(tmp_path / "q.json")
  early = SessionOutcome(video_seen=True, streamed_s=20, ended_by_car=True)
  for now in range(4):
    sel = pick({}, transport="wireless", q=q)
    q.record("bt:AA", BOLT, early, rule_id=sel.rule.id, ladder_len=len(sel.rule.ladder), trial_generation=sel.generation, now=now)
  assert pick({}, transport="wireless", q=q).level == 3
  assert q.trial("bt:AA", PAIRING.id) is None


@pytest.mark.parametrize("kwargs", [{"car_type": "adapter"}, {"profile": "aawireless"}, {"labels": {**BOLT, "head_unit_software_version": "W46E"}}])
def test_validated_rule_respects_the_gates(kwargs):
  assert pick({}, transport="wireless", **kwargs) is None



def test_manual_gm_pairing_scope_and_exact_rule_priority():
  config = {"head_unit_experiments": True, "head_unit_experiment_rules": [hf.GM_PAIRING.id]}
  labels = {"car_make": "GMC", "car_year": "2023"}
  assert hf.GM_PAIRING.id in hf.experiment_ids()
  assert any(entry["id"] == hf.GM_PAIRING.id for entry in hf.experimental_entries())
  assert pick(config, labels, "wireless").actions == PAIRING.ladder
  assert pick(config, BOLT, "wireless").rule is PAIRING
  assert pick({}, labels, "wireless") is None
  assert pick({**config, "head_unit_experiments": False}, labels, "wireless") is None
  assert pick(config, labels, "wired") is None
  assert pick(config, POLESTAR, "wireless") is None
  assert pick(config, labels, "wireless", car_type="adapter").rule is hf.GM_PAIRING
  assert pick(config, labels, "wireless", profile="unofficial").rule is hf.GM_PAIRING
  assert pick(config, BOLT, "wireless", car_type="adapter").rule is hf.GM_PAIRING


def test_manual_ford_pairing_runs_only_for_opted_in_wireless_fords():
  config = {"head_unit_experiments": True, "head_unit_experiment_rules": [hf.FORD_PAIRING.id]}
  f150 = {"car_make": "Ford", "car_model": "Ford F-150", "car_year": "2024", "head_unit_make": "Ford", "head_unit_model": "SYNC 4.0"}
  assert hf.FORD_PAIRING.id in hf.experiment_ids()
  assert any(entry["id"] == hf.FORD_PAIRING.id for entry in hf.experimental_entries())
  selection = pick(config, f150, "wireless")
  assert selection.rule is hf.FORD_PAIRING and selection.actions == (hf.OPEN_SENSORS, hf.OPEN_BLUETOOTH, hf.REQUEST_BT_PAIRING)
  assert pick({}, f150, "wireless") is None
  assert pick({**config, "head_unit_experiments": False}, f150, "wireless") is None
  assert pick(config, f150, "wired") is None
  assert pick(config, {"car_make": "GMC"}, "wireless") is None
  assert pick(config, f150, "wireless", car_type="adapter").rule is hf.FORD_PAIRING
  gm_only = {"head_unit_experiments": True, "head_unit_experiment_rules": [hf.GM_PAIRING.id]}
  assert pick(gm_only, f150, "wireless") is None
