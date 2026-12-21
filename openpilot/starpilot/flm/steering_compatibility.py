"""Declared selected-steering closure, not the platform discovery/fitter tree.

CP, the actual selected types, baseline and persistent settings remain separate
scope fields. Brand-local sources are deliberately conservative: an encoder or
vehicle-interface change requires review even if a particular branch was idle.
"""
from pathlib import Path
import hashlib
import json

REVISION = 'selected-steering-compatibility-v1'
FLM = (
  'steering_compatibility', 'vehicle_identity', 'identity_transition', 'runtime_adapter_registry', 'canonical_surface_adapter', 'offroad_surface',
  'offroad_runtime', 'offroad_store', 'torque_stages', 'pid_stages', 'selected_effects', 'manual_coordinates',
  'live', 'torque_surface', 'global_runtime', 'adaptive_profile', 'torque_adapter', 'learning_wire', 'native_refinement_wire',
)
COMMON = ('constants', 'filter_simple', 'pid', 'realtime')


def source_paths(root, controller_file, brand_file):
  root = Path(root)
  brand = Path(brand_file).parent
  controller = Path(controller_file).parent
  paths = {Path(controller_file), Path(brand_file), root / 'openpilot/starpilot/flm/identity_transition.json'}
  paths.update(root / 'openpilot/starpilot/flm' / (name + '.py') for name in FLM)
  paths.update(root / 'openpilot/common' / (name + '.py') for name in COMMON)
  paths.update(p for p in controller.glob('*.py') if p.name.startswith(('latcontrol', 'vehicle_model', 'drive_helpers')))
  paths.update((root / 'openpilot/starpilot/lateral').glob('*.py'))
  paths.update(brand.glob('*.py'))
  paths.update((brand.parent / name) for name in ('__init__.py', 'interfaces.py', 'lateral.py', 'structs.py', 'vehicle_model.py'))
  paths.update((brand.parent / 'common').glob('*.py'))
  dbc = root / 'opendbc_repo/opendbc/dbc'
  paths.update((dbc / 'generator' / brand.name).rglob('*.dbc'))
  paths.update(p for p in dbc.glob(brand.name + '*.dbc') if not p.is_symlink())
  safety = root / 'opendbc_repo/opendbc/safety'
  paths.update(safety.glob('*.h'))
  paths.update((safety / 'modes').glob(brand.name + '*.h'))
  # Source data used by conversion/policy code, never other brands' discovery.
  paths.update(p for directory in (brand, root / 'openpilot/starpilot/lateral')
               for suffix in ('*.json', '*.toml') for p in directory.glob(suffix))
  return tuple(sorted(paths))


# The GM Card short-circuit changed source bytes without changing steering.
# Recognize only the reviewed source pair and the exact compatibility shim.
_PRIOR = {
  'steering_compatibility': '1312c2d93bc9d407268b596f428cfa0c8ff449f22d4e4da9b3b2e21a969bf594',
  'runtime_adapter_registry': '83e2acd4fae8a0f8c15ebe423bc531724c82b0f86aeb8036e202b1e95b2eaf6e',
  'offroad_runtime': '31ee5c6f9d0345f7dc052f0689684dc0f9a73d634c6c1547f0b565bcf677501c',
  'manual_coordinates': '2870047d370f3608811bbac6f65b070f83b0318be45136d27b4c3f5c30586101',
}
_GM_VALUES = 'opendbc_repo/opendbc/car/gm/values.py'
_GM_BEFORE = 'af55d929d70f7cfb1059fd73a7bfeabd75c88ccd8c588b55e7e9db0e8723f1d4'
_GM_AFTER = '417e0bc333affe4d3fb1dcbd8b0dc0d30570802912e0698cbaa8d66be96352cc'


def _reviewed(root, hashes):
  receipt = root / 'openpilot/starpilot/flm/gm_profile_transition.json'
  try:
    if receipt.is_symlink() or not 0 < receipt.stat().st_size <= 1024 or not receipt.is_file():
      return False
    return json.loads(receipt.read_bytes()) == {name: hashes[f'openpilot/starpilot/flm/{name}.py'] for name in _PRIOR}
  except (OSError, ValueError, RecursionError):
    return False


def revision(root, controller_file, brand_file, names, native, *, optimized_gm=False):
  root = Path(root).resolve()
  paths = source_paths(root, controller_file, brand_file)
  if not 10 <= len(paths) <= 512:
    raise ValueError('Selected steering source closure bound')
  hashes = {}
  for path in paths:
    if path.is_symlink() or not path.is_file() or not 0 <= path.stat().st_size <= 2 * 1024 * 1024:
      raise ValueError('Selected steering source unavailable: ' + str(path.relative_to(root)))
    hashes[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
  if _reviewed(root, hashes):
    for name, prior in _PRIOR.items():
      hashes[f'openpilot/starpilot/flm/{name}.py'] = prior
    if not optimized_gm and hashes.get(_GM_VALUES) == _GM_AFTER:
      hashes[_GM_VALUES] = _GM_BEFORE
  result = hashlib.sha256(repr((REVISION, names, native)).encode())
  for name, digest in hashes.items():
    result.update(name.encode())
    result.update(bytes.fromhex(digest))
  return REVISION + ':' + result.hexdigest()
