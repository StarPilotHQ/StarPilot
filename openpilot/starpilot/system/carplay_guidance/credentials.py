"""The user's accessory key and certificate: checked, installed privately, and used to sign."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.serialization import pkcs7

KEY_FILE = 'accessory.key'
CERTIFICATE_FILE = 'accessory.p7b'
MAX_FILE = 16 * 1024      # a P-256 key or a one-certificate bundle is one or two KB
CHALLENGE_SIZE = 32


class CredentialError(ValueError):
  """The message is safe to show: it never contains file contents."""


class NotInstalled(CredentialError):
  pass


class AccessoryCredentials:
  def __init__(self, key: bytes, certificate: bytes):
    self._key = _load_key(key)
    if _certificate_key(certificate) != _public_bytes(self._key.public_key()):
      raise CredentialError('The certificate does not belong to the key')
    self.certificate = certificate

  def sign(self, digest: bytes) -> bytes:
    if len(digest) != CHALLENGE_SIZE:
      raise CredentialError(f'Unsupported {len(digest)}-byte challenge')
    r, s = utils.decode_dss_signature(self._key.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256()))))
    return r.to_bytes(32, 'big') + s.to_bytes(32, 'big')


def _load_key(data: bytes) -> ec.EllipticCurvePrivateKey:
  loader = serialization.load_pem_private_key if data.lstrip().startswith(b'-----') else serialization.load_der_private_key
  try:
    key = loader(data, password=None)
  except Exception:
    raise CredentialError('The key is not a readable, unencrypted private key') from None
  if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
    raise CredentialError('The key is not a P-256 key')
  return key


def _certificate_key(data: bytes) -> bytes:
  try:
    certificates = pkcs7.load_der_pkcs7_certificates(data)
  except Exception:
    raise CredentialError('The certificate is not a DER PKCS#7 file') from None
  if len(certificates) != 1:
    raise CredentialError('The certificate file must hold exactly one certificate')
  try:
    return _public_bytes(certificates[0].public_key())
  except Exception:
    raise CredentialError('The certificate has no usable public key') from None


def _public_bytes(key) -> bytes:
  return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _read(path: Path, *, follow: bool = False) -> bytes:
  try:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (0 if follow else os.O_NOFOLLOW))
  except FileNotFoundError:
    raise NotInstalled(f'{path.name} is missing') from None
  except OSError:
    raise CredentialError(f'{path.name} cannot be read') from None
  with os.fdopen(fd, 'rb') as stream:
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
      raise CredentialError(f'{path.name} is not a regular file')
    data = stream.read(MAX_FILE + 1)
  if not 0 < len(data) <= MAX_FILE:
    raise CredentialError(f'{path.name} is empty or too large')
  return data


def load(directory: Path) -> AccessoryCredentials:
  return AccessoryCredentials(_read(directory / KEY_FILE), _read(directory / CERTIFICATE_FILE))


def fingerprint(directory: Path) -> str:
  """Changes when either file is replaced."""
  marks = []
  for name in (KEY_FILE, CERTIFICATE_FILE):
    try:
      info = os.stat(directory / name)
      marks.append((info.st_ino, info.st_size, info.st_mtime_ns))
    except OSError:
      marks.append(None)
  return hashlib.sha256(repr(marks).encode()).hexdigest()


def _is_key(data: bytes) -> bool:
  try:
    _load_key(data)
  except CredentialError:
    return False
  return True


def _bundle(data: bytes) -> bytes:
  """The one form the phone is sent, DER PKCS#7, from any usual certificate file."""
  for load_certificates in (pkcs7.load_der_pkcs7_certificates, pkcs7.load_pem_pkcs7_certificates, x509.load_pem_x509_certificates,
                            lambda raw: [x509.load_der_x509_certificate(raw)]):
    try:
      certificates = load_certificates(data)
    except Exception:
      continue
    if load_certificates is pkcs7.load_der_pkcs7_certificates:
      return data
    if len(certificates) != 1:
      raise CredentialError('The certificate file must hold exactly one certificate')
    return pkcs7.serialize_certificates(certificates, serialization.Encoding.DER)
  raise CredentialError('The certificate file is not a certificate StarPilot can read')


def prepare(key: bytes, certificate: bytes) -> tuple[bytes, bytes]:
  """Checks the pair and returns it in stored form. Files given in the wrong order are put right."""
  for data in (key, certificate):
    if not 0 < len(data) <= MAX_FILE:
      raise CredentialError('A file is empty or too large')
  if _is_key(certificate) and not _is_key(key):
    key, certificate = certificate, key
  _load_key(key)
  certificate = _bundle(certificate)
  AccessoryCredentials(key, certificate)
  return key, certificate


def install(directory: Path, key_source: Path, certificate_source: Path) -> None:
  save(directory, _read(key_source, follow=True), _read(certificate_source, follow=True))


def save(directory: Path, key: bytes, certificate: bytes) -> None:
  key, certificate = prepare(key, certificate)
  directory.mkdir(mode=0o700, parents=True, exist_ok=True)
  os.chmod(directory, 0o700)
  for name, data in ((KEY_FILE, key), (CERTIFICATE_FILE, certificate)):
    write_private(directory / name, data)


def remove(directory: Path) -> None:
  for name in (KEY_FILE, CERTIFICATE_FILE):
    (directory / name).unlink(missing_ok=True)


def write_private(path: Path, data: bytes) -> None:
  # mkstemp creates the file with mode 0600.
  fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
  try:
    with os.fdopen(fd, 'wb') as stream:
      stream.write(data)
      stream.flush()
      os.fsync(stream.fileno())
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)
