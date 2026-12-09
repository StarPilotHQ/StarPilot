import json
import time

from openpilot.starpilot.system.phone_projection import carplay_guidance as cg
from openpilot.starpilot.system.phone_projection.bluez import IAP2_UUID
from openpilot.starpilot.system.phone_projection.guidance_status import read_status, write_status

SPOT = cg.Hotspot('Galaxy', 'secret123', 6, bytes(6))
IPHONE = {'path': '/dev', 'address': 'AA:BB:CC:DD:EE:FF', 'name': 'iPhone', 'paired': True, 'connected': True, 'uuids': [IAP2_UUID]}


class Bluez:
  def __init__(self, devices):
    self.list = devices

  def devices(self):
    return self.list

  def adapter_address(self):
    return '11:22:33:44:55:66'


class Server:
  def __init__(self, host, port, cfg, identity, pairings, mfi, sink, log):
    self.cfg = cfg
    self.closed = False

  def close(self):
    self.closed = True


def receiver(tmp_path, *, devices=(IPHONE,), mfi=object, spot=SPOT, audio=False, connect=None):
  statuses = []
  def load():
    if mfi is None:
      raise OSError('missing')
    return mfi()
  def refuse(address):
    raise OSError('no answer')
  unit = cg.GuidanceReceiver(bluez=Bluez(list(devices)), audio=lambda: audio, log=lambda m: None, mfi_loader=load,
                             connect=connect or refuse, hotspot_source=lambda: spot, server_factory=Server,
                             state_dir=tmp_path, status=lambda *args: statuses.append(args))
  return unit, statuses


def test_waits_for_key_hotspot_and_phone(tmp_path):
  unit, statuses = receiver(tmp_path, mfi=None)
  unit.attempt()
  assert statuses[-1][0] == 'needsKey'
  unit, statuses = receiver(tmp_path, spot=None)
  unit.attempt()
  assert statuses[-1][0] == 'waitingHotspot'
  unit, statuses = receiver(tmp_path, devices=[{**IPHONE, 'uuids': []}])
  unit.attempt()
  assert statuses[-1][0] == 'waitingPhone'


def test_asks_for_no_audio_unless_enabled(tmp_path):
  for audio in (False, True):
    unit, _ = receiver(tmp_path, audio=audio)
    try:
      unit.attempt()
    except OSError:
      pass
    assert unit.server.cfg.disable_audio is not audio
    assert unit.server_key == ('Galaxy', audio)


def test_video_and_audio_are_dropped(tmp_path):
  unit, _ = receiver(tmp_path)
  unit.on_video_config('h264', b'\x00')
  unit.on_video_frame(b'\x00' * 32)
  unit.on_audio('media', 48000, 2, b'\x00' * 32)
  unit.on_audio_stopped('media')


def test_status_file_round_trip(tmp_path):
  path = tmp_path / 'status.json'
  write_status('active', 'iPhone connected', 'iPhone', 'Waze', False, path=path)
  assert read_status(path) == {'state': 'active', 'message': 'iPhone connected', 'phone': 'iPhone', 'app': 'Waze', 'supported': False}
  path.write_text(json.dumps({'state': 'active', 'updated': time.monotonic() - 60}))
  assert read_status(path) is None
  assert read_status(tmp_path / 'missing.json') is None
