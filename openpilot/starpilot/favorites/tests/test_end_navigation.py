from openpilot.starpilot.favorites.actions import end_navigation_action
from openpilot.starpilot.navigation.owner import NavigationOwner


def test_end_navigation_clears_only_the_route_shown(tmp_path):
  owner = NavigationOwner(tmp_path / 'settings', transient_root=tmp_path / 'session', runtime_source=lambda: None)

  def allowed():
    return True

  assert not end_navigation_action(owner, allowed).available
  first = {'name': 'First', 'longitude': .01, 'latitude': 0.}
  second = {'name': 'Second', 'longitude': .02, 'latitude': 0.}
  owner.select(first, owner.read()['revision'], True)
  old_action = end_navigation_action(owner, allowed)
  assert old_action.available
  owner.select(second, owner.read()['revision'], True)
  assert not old_action.invoke()
  assert owner.read_routing()['destination']['name'] == 'Second'
  action = end_navigation_action(owner, allowed)
  assert action.available and action.token != old_action.token
  assert action.invoke()
  assert owner.read_routing()['destination'] is None
  assert {row['name'] for row in owner.read()['recents']} == {'First', 'Second'}
  assert not end_navigation_action(owner, allowed).available
