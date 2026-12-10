"""Car-specific fixes: rules for one exact head-unit build, each a ladder of small actions tried one level at a time."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openpilot.starpilot.system.starport.quirk_state import MATCH_FIELDS, QuirkState

EXPERIMENTAL, VALIDATED = "experimental", "validated"

# Actions a rule's ladder may use. Each opens or sends one thing, or changes one thing about how video is sent, and nothing else.
OPEN_BLUETOOTH = "open_bluetooth"          # open the car's Bluetooth channel, without a pairing request
OPEN_PHONE_STATUS = "open_phone_status"    # open the car's phone-status channel
OPEN_SENSORS = "open_sensors"              # open the car-data channel (driving status and night only)
OPEN_VENDOR = "open_vendor"                # open the car's vendor channel; nothing is sent on it
REQUEST_BT_PAIRING = "request_bt_pairing"  # send the Bluetooth pairing request with this comma's own address
UNACKED_VIDEO = "unacked_video"            # send video without waiting for acknowledgments; the car's pings show it is there
ACTIONS = (OPEN_BLUETOOTH, OPEN_PHONE_STATUS, OPEN_SENSORS, OPEN_VENDOR, REQUEST_BT_PAIRING, UNACKED_VIDEO)

# ServiceDiscoveryResponse field numbers (JSON turns them into strings).
SDR_LABELS = {"2": "car_make", "3": "car_model", "4": "car_year", "7": "head_unit_make", "8": "head_unit_model",
              "9": "head_unit_software_build", "10": "head_unit_software_version"}

WIRELESS, WIRED = "wireless", "wired"


@dataclass(frozen=True)
class Evidence:
  failure: str                    # what the car does
  sessions: tuple[str, ...]       # where it was seen


@dataclass(frozen=True)
class Rule:
  id: str
  label: str                      # shown next to the toggle
  match: dict[str, str]           # every MATCH_FIELDS entry, compared as a whole string
  transports: tuple[str, ...]
  status: str
  evidence: Evidence
  ladder: tuple[str, ...]         # one action per level, cumulative
  validated_level: int = 0        # for a validated rule: how many ladder steps the tested sequence uses
  summary: str = ""               # one sentence for the setup suggestion
  setting_path: str = "Settings → Developer → StarPort → Try experimental fixes"


GM_W28E = {"car_make": "Chevrolet", "car_model": "myChevrolet", "car_year": "2021", "head_unit_make": "Chevrolet",
           "head_unit_model": "myChevrolet", "head_unit_software_version": "W28E-V155.3.8-MIHS21A-107"}

GM_MAKES = frozenset({"gm", "general motors", "chevrolet", "gmc", "buick", "cadillac"})
FORD_MAKES = frozenset({"ford"})
PAIRING_ACTIONS = (OPEN_SENSORS, OPEN_BLUETOOTH, REQUEST_BT_PAIRING)


@dataclass(frozen=True)
class ManualFix:
  id: str
  label: str
  description: str
  ladder: tuple[str, ...]
  makes: frozenset[str]           # wireless sessions from these car makes only


GM_PAIRING = ManualFix("gm_wireless_pairing", "GM wireless Bluetooth pairing",
                       "Try this if your GM head unit disconnects shortly after wireless projection starts.", PAIRING_ACTIONS, GM_MAKES)
FORD_PAIRING = ManualFix("ford_wireless_pairing", "Ford wireless Bluetooth pairing",
                         "Try this if your Ford SYNC screen goes back to its own screen about 20 seconds after wireless projection starts.",
                         PAIRING_ACTIONS, FORD_MAKES)
MANUAL_FIXES = (GM_PAIRING, FORD_PAIRING)


RULES: tuple[Rule, ...] = (
  Rule(id="gm_mychevrolet_w28e", label="2021 Chevrolet myChevrolet (W28E build)",
       match=GM_W28E, transports=(WIRED,), status=EXPERIMENTAL,
       evidence=Evidence("The car ends every session 10-25 s after video starts (shutdown reason 1), wired and wireless.",
                         ("2026-10-12 sessions 5-8", "2026-11-08 sessions 1, 2, 4")),
       ladder=(OPEN_BLUETOOTH, OPEN_PHONE_STATUS, OPEN_SENSORS, OPEN_VENDOR, REQUEST_BT_PAIRING),
       summary="This car's screen keeps ending after about 25 seconds."),
  Rule(id="gm_mychevrolet_w28e_pairing", label="2021 Chevrolet myChevrolet (W28E build), wireless",
       match=GM_W28E, transports=(WIRELESS,), status=VALIDATED,
       evidence=Evidence("The AAWireless profile sent the comma’s Bluetooth address and streamed for five minutes.",
                         ("2026-12-01 session 9",)),
       ladder=PAIRING_ACTIONS, validated_level=3,
       summary="This car's screen keeps ending after about 25 seconds."),
  Rule(id="polestar_ps2_aar_301433653", label="2022 Polestar 2 (AAR.301433653 build)",
       match={"car_make": "Polestar", "car_model": "PS2", "car_year": "2022", "head_unit_make": "VolvoCars",
              "head_unit_model": "Polestar [AAR]",
              "head_unit_software_version": "AAR.301433653 (6.1 (aareceiver_20260609.02_RC11 RELEASE PROD 1004961323)) 1"},
       transports=(WIRELESS, WIRED), status=EXPERIMENTAL,
       evidence=Evidence("The car shows every frame but never acknowledges one, so the comma gives up after 2.5 s; unacked it ran 100 s.",
                         ("2026-11-16 sessions 1-15",)),
       ladder=(UNACKED_VIDEO,),
       summary="This car shows a still picture for a few seconds, then reconnects, over and over."),
)


@dataclass(frozen=True)
class BootstrapFix:
  """A Wi-Fi setup tweak for whichever receiver is chosen, run only when its experimental toggle is on."""
  id: str
  label: str
  experiment: str                 # the bootstrap experiment it switches on
  evidence: Evidence
  status: str = EXPERIMENTAL


BOOTSTRAP_FIXES: tuple[BootstrapFix, ...] = (
  BootstrapFix(id="phone_ping", label="Dongle Wi-Fi setup: ping like a phone", experiment="phone_ping",
               evidence=Evidence("A Mavlou dongle never sends its Wi-Fi start request to the comma. A phone pings it once a second after its version reply.",
                                 ("2026-11-03 phone capture", "2026-11-07 sessions 5, 19, 24"))),
)


def rule_ids() -> tuple[str, ...]:
  return tuple(rule.id for rule in RULES)


def experiment_ids() -> tuple[str, ...]:
  return rule_ids() + tuple(fix.id for fix in MANUAL_FIXES) + tuple(fix.id for fix in BOOTSTRAP_FIXES)


def experimental_entries() -> list[dict]:
  """Every experimental fix the settings page lists: the car rules, then the device tweaks."""
  return ([{"id": rule.id, "label": rule.label, "evidence": rule.evidence.failure} for rule in RULES if rule.status == EXPERIMENTAL] +
          [{"id": fix.id, "label": fix.label, "evidence": fix.description} for fix in MANUAL_FIXES] +
          [{"id": fix.id, "label": fix.label, "evidence": fix.evidence.failure} for fix in BOOTSTRAP_FIXES if fix.status == EXPERIMENTAL])


def bootstrap_experiment(config: dict) -> str:
  """The Wi-Fi setup experiment to add, or "". Needs the master switch, the experiments switch and its own toggle."""
  if not config.get("head_unit_experiments"):
    return ""
  chosen = config.get("head_unit_experiment_rules") or []
  return next((fix.experiment for fix in BOOTSTRAP_FIXES if fix.id in chosen), "")


def validate_rules(rules: tuple[Rule, ...] = RULES) -> list[str]:
  """Problems that would let a rule match more than the one build it was written for."""
  problems = []
  seen: set[str] = set()
  for rule in rules:
    if rule.id in seen:
      problems.append(f"{rule.id}: duplicate id")
    seen.add(rule.id)
    if set(rule.match) != set(MATCH_FIELDS):
      problems.append(f"{rule.id}: match must name exactly {MATCH_FIELDS}")
    for key, value in rule.match.items():
      # Brackets are allowed: the Polestar 2 reports its model as "Polestar [AAR]".
      if not value.strip() or any(char in value for char in "*?|^$\\"):
        problems.append(f"{rule.id}: {key} must be a plain, non-empty string")
    if not rule.evidence.failure or not rule.evidence.sessions:
      problems.append(f"{rule.id}: evidence is required")
    if not rule.transports or not set(rule.transports) <= {WIRELESS, WIRED}:
      problems.append(f"{rule.id}: transports")
    if not rule.ladder or not set(rule.ladder) <= set(ACTIONS) or len(set(rule.ladder)) != len(rule.ladder):
      problems.append(f"{rule.id}: ladder must use known actions once each")
    if rule.status == VALIDATED and not 1 <= rule.validated_level <= len(rule.ladder):
      problems.append(f"{rule.id}: validated rules need a validated_level")
    if rule.status not in (EXPERIMENTAL, VALIDATED):
      problems.append(f"{rule.id}: status")
  return problems


def head_unit_labels(described: dict[str, Any]) -> dict[str, str]:
  """The identifying text of a discovery response, by label, from its numbered fields (keys are numbers or their JSON strings)."""
  labels = {}
  for number, label in SDR_LABELS.items():
    values = described.get(number, described.get(int(number)))
    if isinstance(values, list) and values and isinstance(values[0], str) and values[0] and values[0] != "redacted":
      labels[label] = values[0][:80]
  return labels


def matches(rule: Rule, labels: dict[str, str]) -> bool:
  return all(labels.get(key, "").casefold() == value.casefold() for key, value in rule.match.items())


def near_miss(rule: Rule, labels: dict[str, str]) -> bool:
  """The same car and head-unit model on a build the rule wasn't written for: nothing applies, but it is worth a log line."""
  return (not matches(rule, labels) and all(labels.get(key, "").casefold() == rule.match[key].casefold()
                                            for key in ("car_make", "car_model", "head_unit_make", "head_unit_model")))


@dataclass(frozen=True)
class Selection:
  rule: Rule | ManualFix
  level: int
  actions: tuple[str, ...]
  generation: int


def _opted_in(config: dict, rule_id: str) -> bool:
  return bool(config.get("head_unit_experiments")) and rule_id in (config.get("head_unit_experiment_rules") or [])


def _enabled(config: dict, rule: Rule) -> bool:
  """A validated rule always runs. An experimental one needs Try experimental fixes and its own toggle."""
  return rule.status == VALIDATED or _opted_in(config, rule.id)


def eligible(car_type: str, profile: str) -> bool:
  """A rule never applies behind an adapter, or on top of a car profile the owner or the fingerprint picked."""
  return car_type != "adapter" and profile == "default"


def select(config: dict, labels: dict[str, str], transport: str, quirks: QuirkState, key: str, *, car_type: str,
           profile: str) -> Selection | None:
  """The fix to run for this session, or None. Starts a trial the first time a rule applies to a car."""
  if not eligible(car_type, profile):
    return None
  for rule in RULES:
    if not matches(rule, labels) or transport not in rule.transports or not _enabled(config, rule):
      continue
    if rule.status == VALIDATED:
      return Selection(rule, rule.validated_level, rule.ladder[:rule.validated_level], quirks.generation)
    if not key:
      return None
    trial = quirks.trial(key, rule.id) or quirks.begin(key, labels, rule.id)
    if trial is None or trial["state"] == "off":
      return None
    level = trial["level"]
    if not 1 <= level <= len(rule.ladder):
      return None
    return Selection(rule, level, rule.ladder[:level], trial["generation"])
  if transport != WIRELESS:
    return None
  make = labels.get("car_make", "").strip().casefold()
  fix = next((fix for fix in MANUAL_FIXES if make in fix.makes and _opted_in(config, fix.id)), None)
  return Selection(fix, len(fix.ladder), fix.ladder, quirks.generation) if fix is not None else None


def suggestion(config: dict, labels: dict[str, str], transport: str, quirks: QuirkState, key: str, *, car_type: str,
               profile: str) -> dict | None:
  """Advice for the setup screen: a fix made for this exact build exists and this car has shown the failure. Advice only."""
  if not eligible(car_type, profile) or not key:
    return None
  for rule in RULES:
    if rule.status != EXPERIMENTAL or not matches(rule, labels) or transport not in rule.transports:
      continue
    if _enabled(config, rule) or quirks.dismissed(key, rule.id):
      continue
    trial = quirks.trial(key, rule.id)
    if trial is not None and trial["state"] == "off":
      continue
    if quirks.early_shutdowns(key) < 2:
      continue
    return {"rule": rule.id, "title": rule.summary, "label": rule.label, "path": rule.setting_path,
            "detail": f"{rule.summary} A setting made for this exact car might help: {rule.setting_path}, then {rule.label}. It's experimental."}
  return None
