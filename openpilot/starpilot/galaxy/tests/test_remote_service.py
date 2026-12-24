"""The remote tunnel supervisor's config files."""

import threading
from types import SimpleNamespace

from openpilot.starpilot.galaxy.remote_service import supervise_tunnel


def test_configs_left_by_a_power_off_are_removed_when_the_supervisor_starts(tmp_path):
  for name in ('.frpc-old1.toml', '.frpc-old2.toml', 'remote-v1.json', 'frpc.toml'):
    (tmp_path / name).write_text('x')
  stop = threading.Event()
  stop.set()  # no loop pass: nothing is started
  supervise_tunnel(stop, SimpleNamespace(root=tmp_path, read=lambda: None))
  assert sorted(p.name for p in tmp_path.iterdir()) == ['frpc.toml', 'remote-v1.json']
