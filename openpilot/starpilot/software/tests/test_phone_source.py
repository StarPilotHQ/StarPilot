import pytest

from openpilot.starpilot.software.phone_source import PhoneUpdateSource, proxy_environment

PAYLOAD = {'port': 18080, 'protocol': 1, 'user': 'u' * 20, 'pass': 'p' * 24}


class Clock:
  now = 100.0

  def __call__(self):
    return self.now


def test_lease_expires_and_builds_proxy_environment(tmp_path):
  clock = Clock()
  source = PhoneUpdateSource(tmp_path / 'lease', clock)
  assert source.environment() == {}
  assert source.heartbeat(PAYLOAD, '172.31.254.5', parked=True)['active'] is True
  env = proxy_environment(tmp_path / 'lease', clock)
  assert env['https_proxy'] == f"http://{'u' * 20}:{'p' * 24}@172.31.254.5:18080"
  clock.now += 16
  assert proxy_environment(tmp_path / 'lease', clock) == {}


def test_rejects_non_hotspot_peer_bad_fields_and_second_phone(tmp_path):
  source = PhoneUpdateSource(tmp_path / 'lease', Clock())
  with pytest.raises(ValueError):
    source.heartbeat(PAYLOAD, '192.168.1.5', parked=True)
  with pytest.raises(ValueError):
    source.heartbeat({**PAYLOAD, 'port': 80}, '172.31.254.5', parked=True)
  with pytest.raises(ValueError):
    source.heartbeat({**PAYLOAD, 'extra': 1}, '172.31.254.5', parked=True)
  source.heartbeat(PAYLOAD, '172.31.254.5', parked=True)
  with pytest.raises(FileExistsError):
    source.heartbeat(PAYLOAD, '172.31.254.6', parked=True)


def test_not_parked_refuses_and_drops_lease(tmp_path):
  source = PhoneUpdateSource(tmp_path / 'lease', Clock())
  source.heartbeat(PAYLOAD, '172.31.254.5', parked=True)
  with pytest.raises(PermissionError):
    source.heartbeat(PAYLOAD, '172.31.254.5', parked=False)
  assert source.lease() is None


def test_release(tmp_path):
  source = PhoneUpdateSource(tmp_path / 'lease', Clock())
  source.heartbeat(PAYLOAD, '172.31.254.5', parked=True)
  assert source.heartbeat({'release': True}, '172.31.254.5', parked=False)['active'] is False
  assert source.lease() is None


def test_other_phone_cannot_release(tmp_path):
  source = PhoneUpdateSource(tmp_path / 'lease', Clock())
  source.heartbeat(PAYLOAD, '172.31.254.5', parked=True)
  source.heartbeat({'release': True}, '172.31.254.6', parked=False)
  assert source.lease() is not None
  with pytest.raises(PermissionError):
    source.heartbeat(PAYLOAD, '172.31.254.6', parked=False)
  assert source.lease() is not None
