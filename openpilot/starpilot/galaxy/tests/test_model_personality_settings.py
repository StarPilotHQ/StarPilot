"""The Driving Model section on the personality pages, through the real settings gateway."""

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from openpilot.common.params import Params
from openpilot.starpilot.galaxy.onroad_layout import OnroadLayoutOwner
from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsChanged, SettingsGateway
from openpilot.starpilot.galaxy.toggle_backup import ToggleBackup
from openpilot.starpilot.models import personality_inputs as personality_module
from openpilot.starpilot.models.personality_inputs import PARAM, Option
from openpilot.starpilot.models.tests.test_personality_inputs import ENTRY, MODEL

FEATURE = "openpilot.starpilot.ui.model_personality_feature."
PAGES = ("aggressive", "standard", "relaxed", "traffic")
LABEL = ENTRY.name


@pytest.fixture
def setup(tmp_path):
  params = Params(str(tmp_path))
  cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  current = SimpleNamespace(parked=True, cp=cp, raw=b"current-honda-cp", model=MODEL, entries=(ENTRY,))
  context = SimpleNamespace(sample=lambda: AuthorityContext(current.parked, current.cp, current.raw))
  with patch(FEATURE + "settings_model", side_effect=lambda: current.model), \
       patch(FEATURE + "personality_inputs", side_effect=lambda model: current.entries if model == MODEL else ()):
    yield params, current, SettingsGateway(params, Mock(wraps=context), clock=lambda: 10.0)


def find(gateway, name):
  page = gateway.page(name, "session", b"generation")
  index = next((index for index, row in enumerate(page["rows"]) if row["label"] == LABEL), None)
  return page, index, None if index is None else page["rows"][index]


def choose(gateway, name, value):
  page, index, _ = find(gateway, name)
  intent = gateway.preview(page["view"], index, 0, "session", b"generation", value=value)
  return gateway.confirm(intent["intent"], "session", b"generation")


def saved(params):
  return json.loads(Path(params.get_param_path(PARAM)).read_bytes())


def test_every_personality_page_offers_the_models_options(setup):
  _, _, gateway = setup
  for name in PAGES:
    page, index, row = find(gateway, name)
    default = f"Model default ({ENTRY.default(name).name})"
    assert row["value"] == row["defaultValue"] == default
    assert row["choices"] == [default, "Light Speed 2", "Light Speed"]
    assert row["available"] and row["level"] == "advanced"
    labels = [row["label"] for row in page["rows"]]
    assert labels[index - 1] == "Driving Model" and labels.index("Acceleration") > index


@pytest.mark.parametrize("model,entries", [(MODEL, ()), ("another_model", (ENTRY,)), (None, (ENTRY,))])
def test_no_section_without_options(setup, model, entries):
  _, current, gateway = setup
  current.model, current.entries = model, entries
  for name in PAGES:
    page, index, _ = find(gateway, name)
    assert index is None and "Driving Model" not in [row["label"] for row in page["rows"]]


def test_choice_is_saved_for_one_personality_and_model_default_removes_it(setup):
  params, current, gateway = setup
  Path(params.get_param_path(PARAM)).write_bytes(json.dumps({"other": {"longitudinal": {"standard": "kept"}}}).encode())
  assert choose(gateway, "standard", "Light Speed 2")
  current.parked = False
  assert choose(gateway, "traffic", "Light Speed")
  assert saved(params) == {"other": {"longitudinal": {"standard": "kept"}},
                           MODEL: {"longitudinal": {"standard": "light_speed_2", "traffic": "light_speed"}}}
  assert [find(gateway, name)[2]["value"] for name in PAGES] == [
    "Model default (Light Speed 2)", "Light Speed 2", "Model default (Light Speed)", "Light Speed"]
  assert choose(gateway, "standard", "Model default (Light Speed)")
  assert saved(params)[MODEL] == {"longitudinal": {"traffic": "light_speed"}}


@pytest.mark.parametrize("failing", range(6))
def test_a_failed_read_while_saving_never_drops_other_choices(setup, failing):
  params, _, gateway = setup
  kept = {"longitudinal": {"standard": "kept"}}
  Path(params.get_param_path(PARAM)).write_bytes(json.dumps({"other": kept}).encode())
  page, index, _ = find(gateway, "standard")
  intent = gateway.preview(page["view"], index, 0, "session", b"generation", value="Light Speed 2")
  reads = iter(range(100))
  read = personality_module.read_saved
  with patch.object(personality_module, "read_saved", side_effect=lambda *a: (b"", False) if next(reads) == failing else read(*a)):
    gateway.confirm(intent["intent"], "session", b"generation")
  assert saved(params)["other"] == kept


def test_damaged_saved_choice_shows_the_default_and_can_be_replaced(setup):
  params, _, gateway = setup
  Path(params.get_param_path(PARAM)).write_bytes(b"{damaged")
  assert find(gateway, "standard")[2]["value"] == "Model default (Light Speed)"
  assert choose(gateway, "standard", "Light Speed 2")
  assert saved(params) == {MODEL: {"longitudinal": {"standard": "light_speed_2"}}}


def test_oversized_saved_choice_is_left_alone(setup):
  params, _, gateway = setup
  Path(params.get_param_path(PARAM)).write_bytes(b"x" * 20000)
  page, index, row = find(gateway, "standard")
  assert not row["available"] and "cannot be read" in row["reason"]
  with pytest.raises(SettingsChanged):
    gateway.preview(page["view"], index, 0, "session", b"generation", value="Light Speed 2")


@pytest.mark.parametrize("change", ["model", "options", "saved"])
def test_confirm_rejects_a_choice_whose_model_or_source_changed(setup, change):
  params, current, gateway = setup
  page, index, _ = find(gateway, "standard")
  intent = gateway.preview(page["view"], index, 0, "session", b"generation", value="Light Speed 2")
  path = Path(params.get_param_path(PARAM))
  if change == "model":
    current.model = "another_model"
  elif change == "options":
    current.entries = (replace(ENTRY, options=(*ENTRY.options, Option("third", "Third", (0., 0., 1.)))),)
  else:
    path.write_bytes(b"{}")
  assert not gateway.confirm(intent["intent"], "session", b"generation")
  assert not path.exists() or path.read_bytes() == b"{}"


def test_backup_restores_choices_and_skips_ones_the_model_no_longer_offers(setup):
  params, current, gateway = setup
  backup = ToggleBackup(gateway, OnroadLayoutOwner(params, lambda: current.parked))
  identity = ("session", b"generation")
  assert choose(gateway, "standard", "Light Speed 2")
  payload = backup.export()
  key = f"model_input:{MODEL}:standard:longitudinal"
  assert {"page": "standard", "key": key, "value": "Light Speed 2"} in payload["settings"]
  assert choose(gateway, "standard", "Model default (Light Speed)")
  assert key not in backup.restore(payload, identity, authorized=lambda: True)["skipped"]
  assert saved(params) == {MODEL: {"longitudinal": {"standard": "light_speed_2"}}}
  current.entries = (replace(ENTRY, options=(replace(ENTRY.options[0], name="Light Speed II"), ENTRY.options[1])),)
  result = backup.restore(payload, identity, authorized=lambda: True)
  assert result["complete"] and key in result["skipped"]
  assert saved(params) == {MODEL: {"longitudinal": {"standard": "light_speed_2"}}}
