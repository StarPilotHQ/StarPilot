import ast
import json
from pathlib import Path
import socket
import stat
from types import SimpleNamespace

import pytest

from openpilot.starpilot.system.carplay_guidance import __main__ as cli, bluetooth
from openpilot.starpilot.system.carplay_guidance.diagnostics import Diagnostics
from openpilot.starpilot.system.carplay_guidance.settings import Layout, enabled, set_enabled
from openpilot.starpilot.system.carplay_guidance.tests.fake_iphone import make_credentials

ROOT = Path(__file__).resolve().parents[5]


def test_off_by_default_and_robust(tmp_path):
  layout = Layout(tmp_path / 'store')
  assert not enabled(layout) and not layout.root.exists()
  set_enabled(True, layout)
  assert enabled(layout)
  for text in ('', '[]', '{"enabled": 1}', '{', '{"enabled": true}' + ' ' * 100_000):
    layout.settings.write_text(text)
    assert not enabled(layout)


def test_manager_admission(monkeypatch, tmp_path):
  tree = ast.parse((ROOT / 'openpilot/system/manager/process_config.py').read_text())
  predicate = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'carplay_guidance_enabled')
  scope: dict = {'COMMA_HARDWARE': True, 'platform': SimpleNamespace(system=lambda: 'Linux'), 'Params': object, 'car': SimpleNamespace(CarParams=object)}
  exec(compile(ast.Module(body=[predicate], type_ignores=[]), '<manager admission>', 'exec'), scope)
  layout = Layout(tmp_path)
  monkeypatch.setattr(Layout, 'default', classmethod(lambda cls: layout))
  admit = scope['carplay_guidance_enabled']
  assert not admit(True, None, None)
  set_enabled(True, layout)
  assert admit(False, None, None) and admit(True, None, None)
  scope['COMMA_HARDWARE'] = False
  assert not admit(True, None, None)
  process, = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and
              node.args[0].value == 'carplay_guidance']
  assert process.args[1].value == 'openpilot.starpilot.system.carplay_guidance.daemon' and process.args[2].id == 'carplay_guidance_enabled'
  assert 'arPlay' not in (ROOT / 'openpilot/common/params_keys.h').read_text()


def test_command_line(tmp_path, capsys, monkeypatch):
  status_path = tmp_path / 'status.json'
  monkeypatch.setattr(cli, 'Layout', lambda root: Layout(root, status_path))
  storage = ['--storage', str(tmp_path / 'store')]
  key, certificate = make_credentials()
  (tmp_path / 'my.key').write_bytes(key)
  (tmp_path / 'my.p7b').write_bytes(certificate)
  assert cli.main([*storage, 'enable']) == 0 and 'missing' in capsys.readouterr().out
  assert cli.main([*storage, 'install', str(tmp_path / 'my.p7b'), str(tmp_path / 'my.p7b')]) == 1
  assert cli.main([*storage, 'install', str(tmp_path / 'absent'), str(tmp_path / 'my.p7b')]) == 1
  assert cli.main([*storage, 'install', str(tmp_path / 'my.key'), str(tmp_path / 'my.p7b')]) == 0
  capsys.readouterr()
  Diagnostics(status_path, tmp_path / 'store' / 'last_connection.json').write(force=True)
  assert cli.main([*storage, 'status']) == 0
  shown = json.loads(capsys.readouterr().out)
  assert shown['enabled'] and shown['credentials'] == 'installed' and shown['running'] and shown['now']['state'] == 'starting'
  assert cli.main([*storage, 'disable']) == 0 and not enabled(Layout(tmp_path / 'store'))


def test_diagnostics_are_bounded_and_spaced(tmp_path):
  now = [0.]
  record = Diagnostics(tmp_path / 's.json', tmp_path / 'r.json', lambda: now[0])
  record.write()
  written = (tmp_path / 's.json').stat().st_mtime_ns
  for number in range(1000):
    record.stage(f'stage {number}')
    record.message('tunnel', number)
    record.refused('tunnel', ['1'] * 500, [1] * 500)
    record.observe('maneuver', number)
  record.write()
  assert (tmp_path / 's.json').stat().st_mtime_ns == written
  now[0] = 2.
  record.write()
  record.keep()
  assert len((tmp_path / 's.json').read_text()) < 40_000 and stat.S_IMODE((tmp_path / 'r.json').stat().st_mode) == 0o600


def objects(*devices, powered=True):
  result = {'/a': {'org.bluez.Adapter1': {'Powered': powered, 'Address': 'BB:BB:BB:BB:BB:BB'}}}
  for number, device in enumerate(devices):
    result[f'/d{number}'] = {'org.bluez.Device1': {'Paired': True, 'Address': f'AA:AA:AA:AA:AA:0{number}', **device}}
  return result


def test_finding_iphones():
  service = {'UUIDs': [str(bluetooth.ACCESSORY_SERVICE).upper()]}
  found = bluetooth.paired_iphones(objects(service, {**service, 'Connected': True}, {**service, 'Paired': False}, {'UUIDs': ['110b']},
                                           {'Modalias': 'bluetooth:v004Cp7200d0A00', 'Class': 0x7A020C},
                                           {'Modalias': 'bluetooth:v004Cp1d1', 'Class': 0x38010C}))
  assert [(phone.address[-1], phone.connected) for phone in found] == [('1', True), ('0', False), ('4', False)]
  for state in (objects(service, powered=False), {}):
    with pytest.raises(bluetooth.BluetoothError):
      bluetooth.paired_iphones(state)


def test_service_query():
  record = bytes.fromhex('3500') + b'\x19\x00\x03\x08\x05'
  ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
  with ours, theirs:
    half = len(record) // 2
    for part, rest in ((record[:half], b'\2zz'), (record[half:], b'\0')):
      body = len(part).to_bytes(2, 'big') + part + rest
      theirs.send(b'\x07\0\0' + len(body).to_bytes(2, 'big') + body)
    assert bluetooth.query_channel(ours) == 5
    assert bluetooth.ACCESSORY_SERVICE.bytes in theirs.recv(999) and theirs.recv(999).endswith(b'\2zz')
    theirs.send(b'\x07\0\0\0\5\0\2\x35\0\0')
    with pytest.raises(bluetooth.BluetoothError):
      bluetooth.query_channel(ours)


def test_connector_takes_turns(monkeypatch):
  from openpilot.starpilot.system.starport import bt_sockets
  service = {'UUIDs': [str(bluetooth.ACCESSORY_SERVICE)]}
  state = [objects(service, service)]
  closed, tried = [], []
  client = SimpleNamespace(_objects=lambda: state[0], close=lambda: closed.append(1))

  def away(address, *rest):
    tried.append(address[-1])
    raise TimeoutError

  monkeypatch.setattr(bt_sockets, 'connect_l2cap', away)
  connector = bluetooth.PhoneConnector(lambda: client)
  for _ in range(3):
    with pytest.raises(bluetooth.BluetoothError) as error:
      connector()
    assert error.value.state == 'phoneAway'
  assert tried == ['0', '1', '0'] and len(closed) == 3
  state[0] = objects()
  with pytest.raises(bluetooth.BluetoothError) as error:
    connector()
  assert error.value.state == 'noPhone'
