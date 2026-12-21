"""Keep each browser module graph on one Galaxy build without touching authentication."""

from functools import lru_cache
import hashlib
from pathlib import Path
import re
import stat
from urllib.parse import unquote

from openpilot.starpilot.galaxy.http_server import static_asset


def _identity(info):
  return info.st_ino, info.st_mtime_ns, info.st_size


@lru_cache(maxsize=4)
def _revision(files):
  digest = hashlib.sha256()
  for relative, path, _identity in files:
    digest.update(relative.encode() + b'\0')
    digest.update(hashlib.sha256(Path(path).read_bytes()).digest())
  return digest.hexdigest()[:24]


class WebAssets:
  def __init__(self, root, *, live=False):
    self.root = Path(root).resolve()
    self.live = live
    self._snapshot = self._scan()

  def _scan(self):
    files = []
    for path in sorted(self.root.rglob('*')):
      if path.is_file() and path.resolve().is_relative_to(self.root):
        files.append((path.relative_to(self.root).as_posix(), str(path), _identity(path.stat())))
    return ({relative: identity for relative, _, identity in files}, '/_assets/' + _revision(tuple(files)) + '/')

  @property
  def identities(self):
    return self._snapshot[0]

  @property
  def prefix(self):
    return self._snapshot[1]

  def serve(self, handler, path):
    # Host live mode mirrors edits without restarting for frontend files. Refresh the
    # whole snapshot on navigation, while each individual graph remains versioned.
    if self.live and path == '/':
      try:
        self._snapshot = self._scan()
      except OSError:
        pass  # A concurrent edit can disappear during scanning; retain the last snapshot.
    identities, prefix = self._snapshot
    versioned = path.startswith('/_assets/')
    if versioned:
      if not path.startswith(prefix):
        handler.json(404, {'error': 'Galaxy was updated. Refresh this page.'})
        return
      relative = path[len(prefix):]
      if not relative.startswith(('js/', 'css/', 'vendor/', 'assets/')):
        handler.json(404, {'error': 'Page unavailable'})
        return
      path = '/' + relative
    try:
      target = (self.root / unquote(path).lstrip('/')).resolve()
      if path == '/':
        target = self.root / 'index.html'
      if not target.is_relative_to(self.root):
        raise FileNotFoundError
      info = target.stat()
      if not stat.S_ISREG(info.st_mode):
        raise FileNotFoundError
      identity = _identity(info)
      if versioned and identities.get(unquote(relative)) != identity:
        handler.json(404, {'error': 'Galaxy was updated. Refresh this page.'})
        return
      body, packed, content_type, plain_etag, packed_etag = static_asset(str(target), identity)
      if versioned and _identity(target.stat()) != identity:
        handler.json(404, {'error': 'Galaxy was updated. Refresh this page.'})
        return
      if path == '/':
        # Companion manifest downloads /index.html verbatim. Only browser navigation is rewritten.
        # Manifest and worker URLs stay stable so installed apps and push keep their identity.
        body = re.sub(rb'((?:src|href)="\./)(?=(?:js|css|vendor|assets)/)',
                      lambda match: match[1] + prefix.lstrip('/').encode(), body)
        handler.respond(200, body, content_type, cache_control='no-store')
        return
    except (OSError, ValueError):
      handler.json(404, {'error': 'Page unavailable'})
      return
    encodings = [entry.strip() for entry in handler.headers.get('Accept-Encoding', '').lower().split(',')]
    compressed = 'gzip' in encodings and packed is not body
    payload = packed if compressed else body
    etag = packed_etag if compressed else plain_etag
    headers = {'ETag': etag, 'Vary': 'Accept-Encoding'}
    if compressed:
      headers['Content-Encoding'] = 'gzip'
    unchanged = handler.headers.get('If-None-Match') == etag
    cache_control = 'private, max-age=31536000, immutable' if versioned else None
    handler.respond(304 if unchanged else 200, b'' if unchanged else payload, content_type,
                    asset_headers=headers, cache_control=cache_control)
