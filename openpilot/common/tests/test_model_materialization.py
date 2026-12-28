import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpilot.common import file_chunker as parts


class TestModelMaterialization(unittest.TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.source = self.root / 'source.pkl'
    self.model = self.root / 'model.pkl'
    self.source.write_bytes(bytes(range(256)) * 3 + b'last block')

  def test_one_read_per_part_on_first_verified_copy(self):
    original_open = Path.open
    for limit in (4096, 256):
      with self.subTest(limit=limit), patch.object(parts, 'CHUNK_SIZE', limit):
        target = self.root / f'model-{limit}.pkl'
        pin = parts.package_file(self.source, target)
        files = parts.get_existing_chunks(target)[1:]
        reads = []

        def track(path, *args, files=files, reads=reads, **kwargs):
          if path in files:
            reads.append(path)
          return original_open(path, *args, **kwargs)

        with patch.object(Path, 'open', track):
          result = parts.materialize_file_chunked(target, pin)
        self.assertEqual(result.read_bytes(), self.source.read_bytes())
        self.assertEqual(reads, files)

  def test_single_part_hash_and_size_checked_before_publication(self):
    pin = parts.package_file(self.source, self.model)
    sidecar = Path(f'{self.model}.chunksha256')
    info = json.loads(sidecar.read_bytes())
    cache = Path(f'{self.model}.unchunked')
    for key, bad in (('sha256', '0' * 64), ('bytes', 0)):
      with self.subTest(key=key):
        sidecar.write_text(json.dumps({**info, 'parts': [{**info['parts'][0], key: bad}]}))
        with self.assertRaisesRegex(ValueError, 'part digest'):
          parts.materialize_file_chunked(self.model, pin)
        self.assertFalse(cache.exists())
        self.assertFalse(list(self.root.glob('.model.pkl.*')))

  def test_incomplete_writes_do_not_publish(self):
    pin = parts.package_file(self.source, self.model)
    with patch.object(parts.os, 'replace', side_effect=OSError('write interrupted')):
      with self.assertRaises(OSError):
        parts.materialize_file_chunked(self.model, pin)
    self.assertFalse(Path(f'{self.model}.unchunked').exists())
    self.assertFalse(list(self.root.glob('.model.pkl.*')))

  def test_changed_compiler_output_keeps_previous_package(self):
    import os

    pin = parts.package_file(self.source, self.model)
    original = self.source.read_bytes()
    self.source.write_bytes(b'n' * len(original))
    stamp = self.source.stat()
    write_bytes = Path.write_bytes

    def change_after_first_part(path, data):
      result = write_bytes(path, data)
      if path.name == 'model.pkl.chunk01of01':
        write_bytes(self.source, b'x' * len(original))
        # Reproduce two same-size writes within one filesystem timestamp tick.
        os.utime(self.source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
      return result

    with patch.object(Path, 'write_bytes', change_after_first_part):
      with self.assertRaisesRegex(ValueError, 'changed while packaging'):
        parts.package_file(self.source, self.model)
    self.assertEqual(parts.materialize_file_chunked(self.model, pin).read_bytes(), original)

  def test_cache_does_not_follow_a_symlink(self):
    pin = parts.package_file(self.source, self.model)
    cache = Path(f'{self.model}.unchunked')
    cache.symlink_to(self.source)
    loaded = parts.materialize_file_chunked(self.model, pin)
    self.assertFalse(loaded.is_symlink())
    self.assertEqual(loaded.read_bytes(), self.source.read_bytes())
