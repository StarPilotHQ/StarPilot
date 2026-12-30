"""Select the bundled QCOM graphs and downloaded native builds. Other artifacts keep their original runtime."""

import ctypes
import hashlib
import os
import importlib.machinery
from pathlib import Path
import sys

from openpilot.starpilot.models.catalog import SMALL_NAV, SMALL_NAV_SHA256
from openpilot.starpilot.models.runtime_bridge import bootstrap, runtime

REVISION = 'de04bef64717e64cbc1eb4cece95312c40bc61fc'
SOURCE_HASH = '16604fc498a0cf50959db937916b90ff7091f1b1c37ae895754b7d2846c1d547'
ARTIFACTS = {
  'dm-1344': ('monitoring', 'b33a7cf5436a60a625120878b0c1884247cd1c5a8883239a5f663d8c45461576'),
  'dm-1928': ('monitoring', '8cdd59364ae41cd01b7f15fb0c3c941457fd207875bc8c60a730a7ccc8009f87'),
  'road-1344': ('driving', 'b151348310c3f6ee2c5464f56fac94e78f56586fbb75d279c126289e338d87f7'),
  'road-1928': ('driving', 'e885cf5d41ab41acec2bf8ddab9d289c4285a5f0afe55927cb5a0378c2a54e52'),
  'dm': ('monitoring', '104e523b14daf45e0c721e18e1d2229ab6466c0c640d6f52bf3084f7d38a7eae'),
  'scarab': ('driving', 'd2db01e863570444467dc92cb4f62487544e010ebd57706b50789930e3c5cc30'),
}
# Downloaded graphs for this runtime, by catalog id. The digest is the published artifact's.
DOWNLOADED = {SMALL_NAV: SMALL_NAV_SHA256}
_role = None
_guard = None
_driving = 'scarab'
_download = None


class _VerifiedSource(importlib.machinery.SourceFileLoader):
  def get_code(self, fullname):
    return self.source_to_code(self.get_data(self.path), self.path)


class _SourceImports(bootstrap._PinnedSourceImports):
  def find_spec(self, fullname, path=None, target=None):
    spec = super().find_spec(fullname, path, target)
    if spec and isinstance(spec.loader, importlib.machinery.SourceFileLoader):
      spec.loader = _VerifiedSource(fullname, spec.loader.path)
    return spec


def source_hash(root: Path) -> str:
  digest = hashlib.sha256()
  for name in ('tinygrad', 'examples'):
    for path in sorted((root / name).rglob('*.py')):
      bootstrap._plain_path(path)
      digest.update(path.relative_to(root).as_posix().encode() + b'\0')
      digest.update(hashlib.sha256(path.read_bytes()).digest())
  return digest.hexdigest()


def activate(role: str, cache_root: Path | None = None) -> None:
  global _role, _guard
  if role not in ('driving', 'monitoring') or _role is not None or runtime.selected_legacy():
    raise ValueError("Invalid native runtime selection")
  if any(k == f or k.startswith(f + '.') for f in bootstrap.IMPORT_FAMILIES for k in sys.modules):
    raise RuntimeError("Select native runtime before tinygrad imports")
  runtime._verify_policy()
  root = Path(__file__).resolve().parents[4] / 'tinygrad_repo'
  if source_hash(root) != SOURCE_HASH:
    raise RuntimeError("Native runtime inventory changed")
  cache = (cache_root or runtime._inference_cache_root(role)) / REVISION / role / SOURCE_HASH
  bootstrap._private_cache(cache)
  bootstrap._private_cache(cache / 'xdg')
  os.environ.update(CACHEDB=str(cache / 'tinygrad.db'), XDG_CACHE_HOME=str(cache / 'xdg'), PYTHONDONTWRITEBYTECODE='1', DEV='QCOM', SCACHE='0')
  sys.dont_write_bytecode = True
  sys.pycache_prefix = None
  sys.modules['tinygrad_repo'] = bootstrap._namespace('tinygrad_repo', root)
  sys.modules['extra'] = bootstrap._namespace('extra', root / 'extra')
  sys.meta_path.insert(0, _SourceImports(root))
  for family in ('tinygrad', 'examples'):
    bootstrap._check_source_package(family, root / family / '__init__.py')
  from tinygrad.runtime.support.c import DLL

  _guard = ctypes.CDLL(str(runtime._library('libbounded_wait.so')))
  _guard.starpilot_wait_calls.restype = ctypes.c_uint64
  DLL._loaded_['starpilot_wait'] = _guard
  _role = role


def _verified(path: Path, expected: str):
  from openpilot.starpilot.models.receipt import PreparedArtifact, artifact_identity

  identity = artifact_identity(path)
  data = path.read_bytes()
  digest = hashlib.sha256(data).hexdigest()
  if digest != expected or artifact_identity(path) != identity:
    raise ValueError("Native artifact digest mismatch")
  return data, PreparedArtifact(identity, digest)


def selected_driving() -> str:
  """The graph this driving process was started for."""
  return _driving


def selected_download():
  """The downloaded build this process was started for, or None when it runs the bundled model."""
  return _download


def load_download(selection):
  from openpilot.starpilot.models.runtime_bridge import plan

  if _role != 'driving':
    raise ValueError("Wrong model role")
  data, receipt = _verified(selection.small_path, selection.small_sha256)
  return plan.load(data), receipt


def load(name: str):
  from tinygrad.device import Buffer
  import io
  import pickle
  import struct

  role, expected = ('driving', DOWNLOADED[name]) if name in DOWNLOADED else ARTIFACTS[name]
  if _role is None or role != _role:
    raise ValueError("Wrong model role")
  if name in DOWNLOADED:
    from openpilot.starpilot.models.manager import ROOT, artifact_path

    path = artifact_path(name, ROOT)
  else:
    path = Path(__file__).resolve().parent / 'graphs' / (name + '.pkl')
  if name == 'scarab':
    from openpilot.common.file_chunker import materialize_file_chunked

    path = materialize_file_chunked(path, expected_sha256=expected)
  bootstrap._plain_path(path)
  data, receipt = _verified(path, expected)
  end = 8 + struct.unpack_from('<q', data)[0]
  if not 8 < end <= len(data):
    raise ValueError("Invalid native envelope")
  arena = None
  if end < len(data):
    arena = Buffer("QCOM", len(data) - end, preallocate=True)
    host = arena.get_storage().host
    if host is None:
      raise RuntimeError("Missing QCOM host mapping")
    host[:] = memoryview(data)[end:]

  class GraphReader(pickle.Unpickler):
    def persistent_load(self, pid, /):
      if arena is None:
        raise ValueError("Native graph weights are missing")
      return arena.view(*pid)

  return GraphReader(io.BytesIO(data[8:end])).load(), receipt


def _fixed_small(root, prefs) -> bool:
  from openpilot.starpilot.models import jetlink_adapter, laboratory

  return (not prefs['big'] and not prefs['randomizer'] and not jetlink_adapter.link_on()
          and not laboratory.configuration(root)['enabled'])


def _legacy_monitoring(device, prefs) -> bool:
  return device == 'tizi' and prefs['small'] == 'chronos-1-1' and not prefs['big'] and not prefs['randomizer']


def native_driving(root) -> str | None:
  """The graph pinned here for the saved selection, or None when it needs another build or runtime."""
  from openpilot.starpilot.models import manager

  prefs = manager.preferences(root)
  if prefs['small'] not in (manager.DEFAULT_SMALL, *DOWNLOADED) or not _fixed_small(root, prefs):
    return None
  return 'scarab' if prefs['small'] == manager.DEFAULT_SMALL else prefs['small']


def _native_download(prefs):
  from openpilot.starpilot.models import jetlink_adapter, manager

  return None if jetlink_adapter.link_set() else manager.native_selection(prefs['small'], manager.ROOT)


def prepare(role: str) -> bool:
  global _driving, _download
  from openpilot.common.hardware import AGNOS, HARDWARE

  if not AGNOS or runtime.selected_legacy():
    runtime.prepare(role)
    return False
  if _role is not None:
    if _role != role:
      raise RuntimeError("Cannot switch model roles")
    return True
  if role == 'driving':
    from openpilot.starpilot.models import manager

    prefs = manager.preferences(manager.ROOT)
    fixed = _fixed_small(manager.ROOT, prefs)
    pinned = native_driving(manager.ROOT)
    _driving = pinned or 'scarab'
    if fixed and pinned is None:
      _download = _native_download(prefs)
    if pinned is None and _download is None:
      # Native monitoring uses KGSL priority 8 whatever else is selected, Jetlink included. At 12, it can preempt
      # catalog inference every frame.
      if not _legacy_monitoring(HARDWARE.get_device_type(), prefs) and os.environ.get('QCOM_PRIORITY') == '12':
        os.environ['QCOM_PRIORITY'] = '8'
      runtime.prepare(role)
      return False
  elif role == 'monitoring' and HARDWARE.get_device_type() == 'tizi':
    from openpilot.starpilot.models.manager import preferences

    if _legacy_monitoring('tizi', preferences()):
      runtime.prepare(role)
      return False
  activate(role)
  return True
