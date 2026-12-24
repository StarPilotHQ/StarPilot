import base64
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs7
import pytest

from openpilot.starpilot.galaxy.carplay_setup import CarplaySetup, SetupRejected
from openpilot.starpilot.system.carplay_guidance import credentials
from openpilot.starpilot.system.carplay_guidance.settings import Layout, enabled
from openpilot.starpilot.system.carplay_guidance.tests.fake_iphone import make_credentials


def encoded(data):
  return base64.b64encode(data).decode()


def save(key, certificate):
  return {'action': 'save', 'key': encoded(key), 'certificate': encoded(certificate)}


@pytest.fixture
def setup(tmp_path):
  return CarplaySetup(Layout(tmp_path / 'store', tmp_path / 'status.json'), hotspot=lambda: {'active': True, 'config': {'enabled': True}})


def test_save_enable_remove(setup):
  assert setup.snapshot() == {'enabled': False, 'running': False, 'now': None, 'lastConnection': None, 'hotspot': 'on', 'files': 'missing',
                              'filesError': ''}
  with pytest.raises(SetupRejected, match='first'):
    setup.action({'action': 'enable', 'enabled': True})
  key, certificate = make_credentials()
  saved = setup.action(save(key, certificate))
  assert saved['files'] == 'saved' and encoded(key)[:40] not in json.dumps(saved) and not saved['enabled']
  assert (setup.layout.credentials / credentials.KEY_FILE).stat().st_mode & 0o777 == 0o600
  assert setup.action({'action': 'enable', 'enabled': True})['enabled'] and enabled(setup.layout)
  (setup.layout.credentials / credentials.CERTIFICATE_FILE).write_bytes(b'damaged')
  assert setup.snapshot()['files'] == 'invalid' and setup.snapshot()['filesError']
  removed = setup.action({'action': 'remove'})
  assert removed['files'] == 'missing' and not removed['enabled'] and not list(setup.layout.credentials.iterdir())


def test_usual_file_forms_are_stored_alike(setup):
  key, bundle = make_credentials()
  certificate, = pkcs7.load_der_pkcs7_certificates(bundle)
  der_key = serialization.load_pem_private_key(key, None).private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                                                       serialization.NoEncryption())
  for pair in ((key, bundle), (bundle, key), (der_key, certificate.public_bytes(serialization.Encoding.DER)),
               (certificate.public_bytes(serialization.Encoding.PEM), der_key),
               (key, pkcs7.serialize_certificates([certificate], serialization.Encoding.PEM))):
    assert setup.action(save(*pair))['files'] == 'saved'
    assert credentials.load(setup.layout.credentials).certificate == bundle


def test_bad_files_change_nothing(setup):
  key, certificate = make_credentials()
  setup.action(save(key, certificate))
  other_key, other_certificate = make_credentials()
  locked = serialization.load_pem_private_key(key, None).private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                                      serialization.BestAvailableEncryption(b'secret'))
  for bad, message in ((save(other_key, certificate), 'does not belong'), (save(locked, certificate), 'unencrypted'),
                       (save(key, b'nonsense'), 'certificate'), (save(b'', certificate), 'empty'), (save(key, other_key), 'certificate'),
                       ({**save(key, certificate), 'key': '***'}, 'read'), ({'action': 'save', 'key': 1}, 'Invalid'),
                       ({'action': 'enable', 'enabled': 1}, 'Invalid'), ([], 'Invalid')):
    with pytest.raises(SetupRejected, match=message):
      setup.action(bad)
  assert credentials.load(setup.layout.credentials).certificate == certificate
