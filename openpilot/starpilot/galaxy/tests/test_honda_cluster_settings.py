from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from opendbc.car import structs
from opendbc.car.honda.cluster_profile import CLUSTER_KEY
from opendbc.car.honda.values import CAR, HondaFlags
from openpilot.common.params import Params
from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsChanged, SettingsGateway
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change


@pytest.fixture
def setup(tmp_path):
  cp = structs.CarParams.new_message(
    brand="honda", carFingerprint=CAR.HONDA_CIVIC_2022, fingerprintSource="fw", transmissionType="automatic",
    flags=int(HondaFlags.BOSCH | HondaFlags.BOSCH_RADARLESS | HondaFlags.HYBRID), openpilotLongitudinalControl=True,
    safetyConfigs=[{"safetyModel": "hondaBosch", "safetyParam": 10}],
  )
  return Params(str(tmp_path)), cp


def test_honda_cluster_native_owner_uses_parked_authority(setup):
  params, cp = setup
  parked = True
  owner = FeatureSettingsOwner(params, lambda group: group == "parked_preferences" and parked,
                               vehicle_params=lambda: cp, vehicle_fingerprint=lambda: cp.carFingerprint)

  def snapshot(page):
    return owner.snapshot(page, parked=parked, system_long=True, lateral_context=True, metric=False)

  row, = (row for row in snapshot(FeaturePage.VEHICLE).rows if row.key == CLUSTER_KEY)
  assert row.available and row.value == "Off"
  assert any(row.page == FeaturePage.VEHICLE for row in snapshot(FeaturePage.HUB).rows)
  request = row_change(row)
  assert request is not None
  parked = False
  assert not owner.apply(request)
  parked = True
  assert owner.apply(request) and params.get_bool(CLUSTER_KEY)
  assert not owner.apply(request)


@pytest.mark.parametrize("revocation", [None, "parked", "vehicle", "release"])
def test_honda_cluster_galaxy_checks_authority_at_confirmation(setup, revocation):
  params, cp = setup
  state = SimpleNamespace(parked=True, raw=b"current-cp")
  context = Mock()
  context.sample.side_effect = lambda: AuthorityContext(state.parked, cp, state.raw)
  gateway = SettingsGateway(params, context, clock=lambda: 10)

  def page():
    return gateway.page("vehicle", "session", b"generation")

  def row_index(view):
    i, = (i for i, row in enumerate(view["rows"]) if row["label"] == "Honda Instrument Cluster")
    return i

  view = page()
  index = row_index(view)
  assert view["rows"][index]["choices"] == ["Off", "On"]
  intent = gateway.preview(view["view"], index, 0, "session", b"generation", value="On")

  if revocation == "parked":
    state.parked = False
  elif revocation == "vehicle":
    state.raw = b"changed-cp"
  elif revocation == "release":
    params.put_bool("IsReleaseBranch", True, block=True)

  def confirm(pending):
    return gateway.confirm(pending["intent"], "session", b"generation")

  if revocation == "vehicle":
    with pytest.raises(SettingsChanged):
      confirm(intent)
  elif revocation in ("parked", "release"):
    assert not confirm(intent)
  else:
    assert confirm(intent) and params.get_bool(CLUSTER_KEY)
    view = page()
    assert confirm(gateway.preview(view["view"], row_index(view), 0, "session", b"generation", value="Off"))
  assert not params.get_bool(CLUSTER_KEY)
