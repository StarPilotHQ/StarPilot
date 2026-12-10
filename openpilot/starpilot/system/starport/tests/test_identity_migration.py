import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from openpilot.starpilot.system.starport import identity


@pytest.mark.parametrize('outcome', ['moved', 'concurrent', 'denied'])
def test_existing_identity_survives_directory_migration(tmp_path, monkeypatch, outcome):
  legacy, current = tmp_path / 'android_auto', tmp_path / 'starport'
  legacy.mkdir()
  (legacy / 'certificate').write_bytes(b'existing identity')
  monkeypatch.delenv('STARPORT_DIR', raising=False)
  monkeypatch.delenv('ANDROID_AUTO_DIR', raising=False)
  monkeypatch.setattr(identity, 'Path', lambda value: tmp_path / Path(value).name)
  rename = Path.rename

  def migrate(source, destination):
    if outcome == 'denied':
      raise PermissionError('directory is not writable')
    rename(source, destination)
    if outcome == 'concurrent':
      raise FileNotFoundError('another process already moved the directory')

  monkeypatch.setattr(Path, 'rename', migrate)

  directory = identity._data_dir()

  assert directory == (legacy if outcome == 'denied' else current)
  assert (directory / 'certificate').read_bytes() == b'existing identity'


def test_remembered_version_replies_load_only_as_true_per_address(tmp_path):
  path = tmp_path / "config.json"
  path.write_text('{"config_version": 7, "modern_reply_cache": {"aa:bb:cc:dd:ee:01": true, "AA:BB:CC:DD:EE:02": false, "x": 1}}')
  assert identity.load_config(path)["modern_reply_cache"] == {"AA:BB:CC:DD:EE:01": True}
  path.write_text('{"config_version": 7}')
  assert identity.load_config(path)["modern_reply_cache"] == {}


def _write_cert(directory, expires):
  key = ec.generate_private_key(ec.SECP256R1())
  name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "phone")])
  cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(1).not_valid_before(expires - timedelta(days=365)).not_valid_after(expires).sign(key, hashes.SHA256()))
  (directory / identity.CERT_NAME).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
  return cert


def test_summary_has_fingerprint_dates_and_app_version_but_no_key(tmp_path):
  expires = datetime(2026, 12, 23, tzinfo=UTC)
  cert = _write_cert(tmp_path, expires)
  (tmp_path / identity.KEY_NAME).write_text("SECRET KEY")
  (tmp_path / "provenance.json").write_text(json.dumps({"app_version": "15.8.1", "imported": "2026-12-04T01:00:00+00:00"}))
  summary = identity.identity_summary(tmp_path, now=datetime(2026, 12, 5, tzinfo=UTC))
  assert summary == {"installed": True, "sha256": cert.fingerprint(hashes.SHA256()).hex()[:16], "expires": "2026-12-23",
                     "days_left": 18, "app_version": "15.8.1", "imported": "2026-12-04T01:00:00+00:00"}
  assert "SECRET" not in json.dumps(summary)


def test_summary_without_certificate(tmp_path):
  assert identity.identity_summary(tmp_path) == {"installed": False}

