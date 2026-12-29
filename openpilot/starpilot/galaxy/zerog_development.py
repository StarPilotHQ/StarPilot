"""Parked development uploads. Read regular files in place, never extract or run an archive."""
import hashlib
import io
import re
import stat
import zipfile

MAX_UPLOAD = 40 * 1024 * 1024


class Upload:
  def __init__(self, root):
    from openpilot.starpilot.galaxy.zerog import require
    path = root / "inbox.zip"
    try:
      require(stat.S_ISREG(path.lstat().st_mode) and 0 < path.stat().st_size <= MAX_UPLOAD, "Invalid development upload")
      raw = path.read_bytes()
      self.digest = hashlib.sha256(raw).hexdigest()
      self.archive = zipfile.ZipFile(io.BytesIO(raw))
      names = self.archive.namelist()
      require(0 < len(names) <= 512 and len(set(names)) == len(names) and "zerog.json" in names, "Invalid uploaded catalog")
      for entry in self.archive.infolist():
        require(entry.compress_type == zipfile.ZIP_STORED and not entry.flag_bits & 1 and entry.file_size == entry.compress_size and
                not stat.S_ISLNK(entry.external_attr >> 16) and re.fullmatch(r"[A-Za-z0-9_.\-/]+", entry.filename) and
                all(part not in ("", ".", "..") for part in entry.filename.split("/")), "Use the ZeroG development uploader")
    except (OSError, zipfile.BadZipFile) as error:
      raise ValueError("Missing or damaged development upload") from error

  def get(self, url, limit):
    from openpilot.starpilot.galaxy.zerog import require
    prefix = f"local://{self.digest}/"
    require(url.startswith(prefix), "The upload changed. Review the new version first.")
    name = url.removeprefix(prefix)
    try:
      require(self.archive.getinfo(name).file_size <= limit, "Development file exceeds its limit")
      return self.archive.read(name)
    except (KeyError, RuntimeError, zipfile.BadZipFile) as error:
      raise ValueError("A development file is missing or damaged") from error

  def catalog(self):
    from openpilot.starpilot.galaxy import zerog as zg
    source = {"host": "local", "project": "device/ZeroG", "branch": "development", "commit": self.digest,
              "id": zg.trust.key("local", "device/ZeroG", "development")}
    payload = self.get(zg.raw_url(source, "zerog.json"), 256 * 1024)
    return zg.read_catalog(source, zg.decode(payload), self.get)
