from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import numpy as np
import pytest

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.starpilot.models.catalog import CATALOG_PATH, DEFAULT_SMALL
from openpilot.starpilot.models.chronos import ChronosModelState
from openpilot.starpilot.models.manager import atomic_json, catalog
from openpilot.starpilot.models.personality_inputs import (
  MANIFEST_KEY, PARAM, LivePersonalityInputs, edit_overrides, loaded_personality_inputs, parse_personality_inputs,
  personality_inputs, settings_model,
)
from openpilot.starpilot.models.receipt import logged_model_load

MODEL = "spz_polaris_thuban"
THUBAN = {
  "id": "longitudinal",
  "name": "Longitudinal Version",
  "input": "longitudinal_personality",
  "options": [
    {"id": "light_speed_2", "name": "Light Speed 2", "value": [1, 0, 0]},
    {"id": "light_speed", "name": "Light Speed", "value": [0, 1, 0]},
  ],
  "personalities": {
    "aggressive": "light_speed_2",
    "standard": "light_speed",
    "relaxed": "light_speed",
    "traffic": "light_speed_2",
  },
}
ENTRY, = parse_personality_inputs([THUBAN])
LATERAL = THUBAN | {"id": "lateral", "name": "Lateral Version", "input": "lateral_personality"}
SECOND = 1_000_000_000
NOW = 100 * SECOND


def changed(path, value):
  entry = deepcopy(THUBAN)
  target: Any = entry
  for key in path[:-1]:
    target = target[key]
  if value is None:
    del target[path[-1]]
  else:
    target[path[-1]] = value
  return entry


def write_catalog(root, value):
  document = json.loads(CATALOG_PATH.read_text())
  next(row for row in document["models"] if row["id"] == DEFAULT_SMALL)[MANIFEST_KEY] = value
  atomic_json(root / "catalog.json", document)


def test_manifest_example_maps_every_personality():
  assert [(option.id, option.name, option.value) for option in ENTRY.options] == [
    ("light_speed_2", "Light Speed 2", (1., 0., 0.)), ("light_speed", "Light Speed", (0., 1., 0.))]
  assert {name: ENTRY.default(name).id for name in ("aggressive", "standard", "relaxed", "traffic")} == THUBAN["personalities"]


def test_readme_shows_the_value_that_parses_as_the_example():
  readme = (Path(__file__).parents[1] / "README.md").read_text()
  assert json.loads("{" + readme.split("```json\n", 1)[1].split("```", 1)[0] + "}") == {MANIFEST_KEY: [THUBAN]}


def test_traffic_follows_aggressive_when_left_out():
  entry, = parse_personality_inputs([changed(("personalities", "traffic"), None)])
  assert entry.default("traffic") == entry.default("aggressive")


def test_unknown_fields_are_ignored():
  assert parse_personality_inputs([THUBAN | {"future": {"any": "thing"}}]) == (ENTRY,)


@pytest.mark.parametrize("bad", [
  None, 3, "text", [], {},
  *(changed((key,), None) for key in THUBAN),
  changed(("id",), "Not An Id"), changed(("name",), " "), changed(("name",), "x" * 41), changed(("name",), "two\nlines"),
  changed(("input",), "traffic_convention"), changed(("input",), "desire_pulse"), changed(("input",), ["longitudinal"]),
  changed(("options",), []), changed(("options",), THUBAN["options"][:1]), changed(("options",), {"a": 1}),
  changed(("options", 1, "id"), "light_speed_2"), changed(("options", 1, "name"), "Light Speed 2"),
  changed(("options", 1, "value"), [0, 1]), changed(("options", 1, "value"), []), changed(("options", 1, "value"), 1),
  changed(("options", 1, "value"), [0, True, 0]), changed(("options", 1, "value"), [0, "1", 0]),
  changed(("options", 1, "value"), [0, float("nan"), 0]), changed(("options", 1, "value"), [0, float("inf"), 0]),
  changed(("personalities", "relaxed"), None), changed(("personalities", "relaxed"), "warp"),
  changed(("personalities", "relaxed"), ["light_speed"]), changed(("personalities", "traffic"), "warp"),
  changed(("personalities",), ["aggressive"]),
])
def test_malformed_entry_is_dropped_without_affecting_others(bad):
  assert [entry.id for entry in parse_personality_inputs([bad, LATERAL])] == ["lateral"]


def test_entries_cannot_share_an_id_or_an_input():
  assert parse_personality_inputs([THUBAN, LATERAL | {"id": "longitudinal"}, LATERAL | {"input": "longitudinal_personality"}]) == (ENTRY,)


@pytest.mark.parametrize("value", [None, 7, "text", {}, {"id": "longitudinal"}, [], [None], [[THUBAN]]])
def test_unusable_key_keeps_the_model_list_and_offers_nothing(tmp_path, value):
  before = set(catalog(tmp_path))
  write_catalog(tmp_path, value)
  assert set(catalog(tmp_path)) == before and MANIFEST_KEY in catalog(tmp_path)[DEFAULT_SMALL]
  assert personality_inputs(DEFAULT_SMALL, root=tmp_path) == ()


def test_catalog_changes_are_picked_up_and_unreadable_catalogs_offer_nothing(tmp_path):
  assert personality_inputs(DEFAULT_SMALL, root=tmp_path) == ()
  write_catalog(tmp_path, [THUBAN])
  assert personality_inputs(DEFAULT_SMALL, root=tmp_path) == (ENTRY,)
  assert personality_inputs("another_model", root=tmp_path) == ()
  write_catalog(tmp_path, [THUBAN, LATERAL])
  assert [entry.id for entry in personality_inputs(DEFAULT_SMALL, root=tmp_path)] == ["longitudinal", "lateral"]
  with patch("openpilot.starpilot.models.manager.catalog", side_effect=ValueError("bad catalog")):
    write_catalog(tmp_path, [LATERAL])
    assert personality_inputs(DEFAULT_SMALL, root=tmp_path) == ()


def test_only_inputs_the_loaded_model_has_are_kept(tmp_path):
  write_catalog(tmp_path, [THUBAN, LATERAL])
  size = {"longitudinal_personality": np.zeros((1, 3)), "lateral_personality": np.zeros((1, 2))}
  assert loaded_personality_inputs(DEFAULT_SMALL, size, root=tmp_path) == (ENTRY,)
  assert loaded_personality_inputs(DEFAULT_SMALL, {}, root=tmp_path) == ()


def test_chronos_runner_fills_personality_inputs():
  runner = object.__new__(ChronosModelState)
  runner.personality_inputs = (ENTRY,)
  runner.has_road_context, runner.turn_frames, runner.turn_repulse = False, 0, 1
  runner.prev_desire, runner.light_transform = np.zeros(8), np.eye(3, dtype=np.float32)
  runner.npy = {"desire": np.zeros((1, 8)), "tfm": np.zeros((2, 3, 3)), "light_tfm": np.zeros((1, 3, 3)), "action_t": np.zeros((1, 2)),
                "traffic_convention": np.zeros((1, 2)), "longitudinal_personality": np.zeros((1, 3))}
  inputs = {"desire_pulse": np.zeros(8), "action_t": np.zeros(2), "traffic_convention": np.zeros(2)}
  frames = dict.fromkeys(("img", "big_img"))
  with patch.object(runner, "_camera"), patch.object(runner, "_infer", return_value={}):
    runner.run(frames, dict.fromkeys(frames, np.eye(3)), inputs)
    np.testing.assert_array_equal(runner.npy["longitudinal_personality"], [[0, 0, 0]])
    runner.run(frames, dict.fromkeys(frames, np.eye(3)), inputs | {"longitudinal_personality": np.array([[0, 1, 0]])})
  np.testing.assert_array_equal(runner.npy["longitudinal_personality"], [[0, 1, 0]])


class Messages:
  def __init__(self, personality="standard", traffic_age_ns=None):
    state = messaging.new_message("selfdriveState")
    state.selfdriveState.personality = personality
    slc = messaging.new_message("slcState")
    if traffic_age_ns is not None:
      traffic = slc.slcState.trafficMode
      traffic.version, traffic.effective, traffic.observedMonoTime = 1, True, NOW - traffic_age_ns
    self.data = {"selfdriveState": state.as_reader().selfdriveState, "slcState": slc.as_reader().slcState}
    self.seen = {"selfdriveState": True, "slcState": True}

  def __getitem__(self, service):
    return self.data[service]


@pytest.fixture
def live(tmp_path):
  params = Params(str(tmp_path))
  model = SimpleNamespace(model_id=MODEL, personality_inputs=(ENTRY,), npy={"longitudinal_personality": np.zeros((1, 3), dtype=np.float32)})
  return SimpleNamespace(params=params, model=model, inputs=LivePersonalityInputs(params))


def chosen(live, sm, now=NOW):
  value, = live.inputs.select(live.model, sm, now).values()
  assert value.shape == (1, 3) and value.dtype == np.float32
  return {(1, 0, 0): "light_speed_2", (0, 1, 0): "light_speed"}[tuple(value[0])]


def test_model_mapping_is_used_without_an_override(live):
  assert {name: chosen(live, Messages(name)) for name in ("aggressive", "standard", "relaxed")} == {
    "aggressive": "light_speed_2", "standard": "light_speed", "relaxed": "light_speed"}
  assert live.inputs.selection == {"modelId": MODEL, "personality": "relaxed",
                                   "options": {"longitudinal": {"option": "light_speed", "source": "model"}}}


def test_traffic_applies_only_while_the_planner_reports_it(live):
  assert chosen(live, Messages("standard", traffic_age_ns=SECOND // 5)) == "light_speed_2"
  assert live.inputs.selection["personality"] == "traffic"
  assert chosen(live, Messages("standard", traffic_age_ns=SECOND)) == "light_speed"


def test_models_without_the_key_and_unknown_personality_leave_inputs_alone(live):
  sm = Messages()
  assert live.inputs.select(SimpleNamespace(), sm, NOW) == {}
  sm.seen["selfdriveState"] = False
  assert live.inputs.select(live.model, sm, NOW) == {}
  sm.seen["selfdriveState"], sm.data["selfdriveState"] = True, SimpleNamespace(personality=7)
  assert live.inputs.select(live.model, sm, NOW) == {}
  assert not live.inputs.publish(Mock(), NOW)


def test_saved_override_applies_live_to_its_own_model_and_personality(live):
  assert chosen(live, Messages("standard")) == "light_speed"
  live.params.put(PARAM, {MODEL: {"longitudinal": {"standard": "light_speed_2"}}}, block=True)
  assert chosen(live, Messages("standard"), NOW + SECOND // 2) == "light_speed"
  assert chosen(live, Messages("standard"), NOW + SECOND) == "light_speed_2"
  assert live.inputs.selection["options"] == {"longitudinal": {"option": "light_speed_2", "source": "override"}}
  assert chosen(live, Messages("relaxed"), NOW + SECOND) == "light_speed"
  live.model.model_id = "another_model"
  assert chosen(live, Messages("standard"), NOW + SECOND) == "light_speed"
  live.model.model_id = MODEL
  assert chosen(live, Messages("standard"), NOW + SECOND) == "light_speed_2"


@pytest.mark.parametrize("raw", [b"{", b"[]", b"7", b"\xff", b"x" * 20000, json.dumps({MODEL: 7}).encode(),
                                 json.dumps({MODEL: {"longitudinal": []}}).encode(),
                                 json.dumps({MODEL: {"longitudinal": {"standard": "removed_option"}}}).encode(),
                                 json.dumps({MODEL: {"longitudinal": {"standard": {"id": 1}}}}).encode()])
def test_unusable_saved_choice_falls_back_to_the_model(live, raw):
  Path(live.params.get_param_path(PARAM)).write_bytes(raw)
  assert chosen(live, Messages("standard")) == "light_speed"


def test_a_read_that_overlaps_a_save_keeps_the_last_choice(live):
  live.params.put(PARAM, {MODEL: {"longitudinal": {"standard": "light_speed_2"}}}, block=True)
  assert chosen(live, Messages("standard")) == "light_speed_2"
  with patch("openpilot.starpilot.models.personality_inputs.read_overrides", return_value=(b"", False)):
    assert chosen(live, Messages("standard"), NOW + SECOND) == "light_speed_2"
  live.params.remove(PARAM)
  assert chosen(live, Messages("standard"), NOW + 2 * SECOND) == "light_speed"


def test_safe_mode_ignores_overrides(live):
  live.params.put(PARAM, {MODEL: {"longitudinal": {"standard": "light_speed_2"}}}, block=True)
  live.params.put_bool("SafeMode", True, block=True)
  assert chosen(live, Messages("standard")) == "light_speed"


def test_saved_choices_for_every_model_stay_out_of_the_logged_params():
  keys = (Path(__file__).parents[3] / "common/params_keys.h").read_text()
  assert f'{{"{PARAM}", {{PERSISTENT | DONT_LOG, JSON}}}}' in keys


def test_event_describes_only_the_running_model_on_change_and_repeated(live):
  publisher = Mock()
  live.params.put(PARAM, {"another_model": {"longitudinal": {"aggressive": "light_speed"}},
                          MODEL: {"longitudinal": {"aggressive": "light_speed", "relaxed": "light_speed_2"}}}, block=True)

  def published(sm, now):
    live.inputs.select(live.model, sm, now)
    return live.inputs.publish(publisher, now)

  assert published(Messages("standard"), NOW)
  assert not published(Messages("standard"), NOW + SECOND)
  assert published(Messages("aggressive"), NOW + 2 * SECOND)
  assert not published(Messages("aggressive"), NOW + 6 * SECOND)
  assert published(Messages("aggressive"), NOW + 7 * SECOND)
  service, message = publisher.send.call_args.args
  event = messaging.log_from_bytes(message.to_bytes())
  assert service == "modelIdentity" and event.valid and event.logMonoTime == NOW + 7 * SECOND
  assert json.loads(event.logMessage) == {"msg": {
    "event": "modeld.personality_inputs", "version": 1, "modelId": MODEL, "personality": "aggressive",
    "options": {"longitudinal": {"option": "light_speed", "source": "override"}}}}
  assert logged_model_load(event.logMessage) is None


def test_failed_event_never_reaches_the_model_loop(live):
  live.inputs.select(live.model, Messages(), NOW)
  assert not live.inputs.publish(Mock(send=Mock(side_effect=OSError("queue"))), NOW)


def test_clearing_an_override_keeps_other_models_entries_and_personalities():
  saved = {"other": {"longitudinal": {"standard": "a"}}, MODEL: {"lateral": {"relaxed": "b"}, "longitudinal": {"relaxed": "light_speed_2"}}}
  original = deepcopy(saved)
  edited = edit_overrides(saved, MODEL, ENTRY, "standard", ENTRY.option("light_speed_2"))
  assert edited[MODEL] == {"lateral": {"relaxed": "b"}, "longitudinal": {"relaxed": "light_speed_2", "standard": "light_speed_2"}}
  assert edit_overrides(edited, MODEL, ENTRY, "standard", None) == saved == original
  assert edit_overrides({MODEL: {"longitudinal": {"standard": "light_speed"}}}, MODEL, ENTRY, "standard", None) == {}


def test_settings_describe_the_running_model_then_the_next_one(tmp_path):
  module = "openpilot.starpilot.models."
  load = SimpleNamespace(pid=12, process_start_ticks=34, model_id=MODEL)
  with patch(module + "receipt.read_receipt", return_value=load) as receipt, patch(module + "receipt.read_pair_receipt", return_value=None) as pair, \
       patch(module + "receipt.process_start_ticks", return_value=34) as ticks, \
       patch("openpilot.selfdrive.modeld.helpers.chestnut_present", return_value=True) as chestnut, \
       patch(module + "laboratory.configuration", return_value={"enabled": True}) as laboratory:
    assert settings_model(root=tmp_path) == MODEL
    ticks.return_value = 35
    assert settings_model(root=tmp_path) is None
    laboratory.return_value = {"enabled": False}
    assert settings_model(root=tmp_path) == DEFAULT_SMALL
    laboratory.return_value, chestnut.return_value = {"enabled": True}, False
    assert settings_model(root=tmp_path) == DEFAULT_SMALL
    laboratory.return_value, ticks.return_value = {"enabled": False}, 34
    receipt.return_value, pair.return_value = None, load
    assert settings_model(root=tmp_path) is None
