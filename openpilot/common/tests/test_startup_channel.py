import pytest

from openpilot.common.version import build_metadata_from_dict


@pytest.mark.parametrize("origin, channel, expected", [
  ("https://github.com/StarPilotHQ/StarPilot.git", "stable", True),
  ("https://github.com/StarPilotHQ/openpilot.git", "stable", True),
  ("https://github.com/StarPilotHQ/openpilot", "testing", True),
  ("https://github.com/StarPilotHQ/StarPilot.git/", "stable", True),
  ("ssh://git@github.com/StarPilotHQ/StarPilot.git", "testing", True),
  ("https://gitlab.com/StarPilotHQ/starpilot.git", "stable", True),
  ("gitlab.com/starpilothq/starpilot", "testing", True),
  ("https://github.com/StarPilotHQ/openpilot.git", "feature", False),
  ("https://github.com/other/openpilot.git", "testing", False),
  ("https://github.com/StarPilotHQ/StarPilot.git", "testing", True),
  ("https://github.com/firestar5683/StarPilot.git", "stable", True),
  ("git@github.com:firestar5683/StarPilot.git", "testing", True),
  ("https://github.com/StarPilotHQ/StarPilot.git", "StarPilot", True),
  ("https://github.com/StarPilotHQ/StarPilot.git", "Dom", True),
  ("https://github.com/firestar5683/StarPilot.git", "StarPilot", True),
  ("https://github.com/firestar5683/StarPilot.git", "Dom", True),
  ("https://github.com/StarPilotHQ/StarPilot.git", "feature", False),
  ("https://github.com/StarPilotHQ/StarPilot.git", "HEAD", False),
  ("https://github.com/other/StarPilot.git", "stable", True),
  ("https://github.com/other/StarPilot.git", "testing", False),
  ("https://github.com/commaai/openpilot.git", "release-tizi", True),
  ("https://github.com/commaai/openpilot.git", "master", False),
  ("https://github.com/StarPilotHQ/StarPilot.git", "replay", False),
])
def test_standard_startup(origin, channel, expected):
  metadata = build_metadata_from_dict({"channel": channel, "openpilot": {"git_origin": origin}})
  assert metadata.standard_startup is expected


@pytest.mark.parametrize("origin", ["", "unknown", "/data/local-mirror", "https://backup.example.org/StarPilot.git"])
def test_stable_reminder_is_independent_of_release_trust(origin):
  metadata = build_metadata_from_dict({"channel": "stable", "openpilot": {"git_origin": origin}})
  assert metadata.standard_startup
  assert not metadata.tested_channel
  assert not metadata.release_channel
  assert not metadata.openpilot.comma_remote
