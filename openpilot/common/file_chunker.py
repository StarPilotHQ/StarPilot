"""Dom-compatible numbered model parts, with verified atomic disk materialization.

The count-only .chunkmanifest format remains readable. New packages include an
integrity sidecar; model compilers and tinygrad's disk-backed loader stay unchanged.
"""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

CHUNK_SIZE = 45 * 1024 * 1024


def get_chunk_name(name, idx, num_chunks):
  return f'{name}.chunk{idx + 1:02d}of{num_chunks:02d}'


def get_manifest_path(name):
  return f'{name}.chunkmanifest'


def get_existing_chunks(path):
  path = Path(path)
  manifest = Path(get_manifest_path(path))
  if not manifest.exists() and path.is_file():
    return [path]
  text = manifest.read_text().strip()
  if not text.isdecimal() or not 1 <= int(text) <= 1024:
    raise ValueError('invalid model part count')
  count = int(text)
  parts = [path.with_name(get_chunk_name(path.name, i, count)) for i in range(count)]
  for i, part in enumerate(parts):
    size = part.stat().st_size
    if not 0 < size <= CHUNK_SIZE or (i < count - 1 and size != CHUNK_SIZE):
      raise ValueError('invalid model part size')
  return [manifest, *parts]


def file_chunked_exists(path):
  try:
    get_existing_chunks(path)
    return True
  except (OSError, ValueError):
    return False


def _digest_file(path):
  with open(path, 'rb') as inp:
    return hashlib.file_digest(inp, 'sha256').hexdigest()


def _verify_parts(parts, metadata, expected, out=None):
  """Hash the exact blocks written to the private staging file, or verify without writing."""
  digest, total = hashlib.sha256(), 0
  buffer = memoryview(bytearray(256 * 1024))
  for i, part in enumerate(parts):
    # A one-part package has the same part and aggregate digest. Still check both declarations.
    part_hash = hashlib.sha256() if metadata is not None and len(parts) > 1 else None
    part_size = 0
    with part.open('rb') as inp:
      while size := inp.readinto(buffer):
        if part_size + size > CHUNK_SIZE:
          raise ValueError('invalid model part size')
        block = buffer[:size]
        if out is not None and out.write(block) != size:
          raise OSError('short write while materializing model')
        digest.update(block)
        if part_hash is not None:
          part_hash.update(block)
        part_size += size
    total += part_size
    if metadata is not None:
      checksum = (part_hash if part_hash is not None else digest).hexdigest()
      if metadata['parts'][i] != {'bytes': part_size, 'sha256': checksum}:
        raise ValueError('model part digest mismatch')
  actual = digest.hexdigest()
  if expected is not None and actual != expected:
    raise ValueError('model digest mismatch')
  if metadata is not None and total != metadata['bytes']:
    raise ValueError('model size mismatch')
  return actual, total


def materialize_file_chunked(path, expected_sha256=None):
  """Return a regular file for tinygrad OOB reads; refuse invalid packages.

  Cache publication uses os.replace so concurrent readers never see partial data.
  Legacy count-only packages can supply an externally pinned expected_sha256.
  """
  path = Path(path)
  entries = get_existing_chunks(path)
  if entries == [path]:
    if expected_sha256 is not None and _digest_file(path) != expected_sha256:
      raise ValueError('model digest mismatch')
    return path
  sidecar = Path(f'{path}.chunksha256')
  metadata = json.loads(sidecar.read_text()) if sidecar.exists() else None
  if metadata is not None:
    if set(metadata) != {'sha256', 'bytes', 'parts'} or len(metadata['parts']) != len(entries) - 1:
      raise ValueError('invalid model integrity manifest')
    if expected_sha256 is not None and metadata['sha256'] != expected_sha256:
      raise ValueError('model digest mismatch')
    expected_sha256 = metadata['sha256']
  cache = Path(f'{path}.unchunked')
  # Revalidate the source even on cache hits. Without a digest, retain the
  # independent first pass to detect a change between verification and copying.
  reusable = not cache.is_symlink() and cache.is_file()
  if reusable or expected_sha256 is None:
    expected_sha256, total = _verify_parts(entries[1:], metadata, expected_sha256)
    if reusable and cache.stat().st_size == total and _digest_file(cache) == expected_sha256:
      return cache
  fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
  try:
    with os.fdopen(fd, 'wb') as out:
      _verify_parts(entries[1:], metadata, expected_sha256, out)
    os.replace(temporary, cache)
    return cache
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)


def read_file_chunked(path, expected_sha256=None):
  return materialize_file_chunked(path, expected_sha256).read_bytes()


def open_file_chunked(path, expected_sha256=None):
  return materialize_file_chunked(path, expected_sha256).open('rb')


def package_file(path, destination):
  """Package a compiled artifact without deleting the compiler's original output."""
  path, destination = Path(path), Path(destination)
  source_stat = path.stat()
  size = source_stat.st_size
  if size <= 0:
    raise ValueError('empty model artifact')
  count = (size + CHUNK_SIZE - 1) // CHUNK_SIZE
  if count > 1024:
    raise ValueError('model exceeds part count limit')
  destination.parent.mkdir(parents=True, exist_ok=True)
  digest, parts = hashlib.sha256(), []
  # Keep the currently published parts intact until the compiler output is verified.
  with tempfile.TemporaryDirectory(prefix=f'.{destination.name}.', dir=destination.parent) as temp:
    pending = Path(temp) / destination.name
    names = [get_chunk_name(destination.name, i, count) for i in range(count)]
    with path.open('rb') as inp:
      for name in names:
        block = inp.read(CHUNK_SIZE)
        digest.update(block)
        pending.with_name(name).write_bytes(block)
        parts.append({'bytes': len(block), 'sha256': digest.hexdigest() if count == 1 else hashlib.sha256(block).hexdigest()})
        del block
    final_stat = path.stat()
    unchanged = (source_stat.st_size, source_stat.st_mtime_ns, source_stat.st_ino) == (final_stat.st_size, final_stat.st_mtime_ns, final_stat.st_ino)
    # Same-length rewrites can share a timestamp on the device filesystem.
    if not unchanged or sum(part['bytes'] for part in parts) != size or _digest_file(path) != digest.hexdigest():
      raise ValueError('compiled model changed while packaging')
    sidecar = Path(f'{pending}.chunksha256')
    sidecar.write_text(json.dumps({'bytes': size, 'sha256': digest.hexdigest(), 'parts': parts}, indent=2) + '\n')
    manifest = Path(get_manifest_path(pending))
    manifest.write_text(str(count))
    for name in [*names, sidecar.name, manifest.name]:
      os.replace(pending.with_name(name), destination.with_name(name))
  active = set(names)
  for old in destination.parent.glob(destination.name + '.chunk*of*'):
    if old.name not in active and re.fullmatch(re.escape(destination.name) + r'\.chunk[0-9]{2,}of[0-9]{2,}', old.name):
      old.unlink()
  return digest.hexdigest()
