"""Best-effort mono alert tap from soundd's service loop to the StarPort media mixer."""
import socket

import numpy as np

# Linux abstract socket, automatically released when the projection session exits.
ADDRESS = b'\0starpilot.starport.alerts'
PREVIEW = b'test!'
MAX_FRAMES = 12000


class AlertTap:
  def __init__(self):
    self.sock = None
    self.cursor = 0
    self.sound = None

  def connected(self) -> bool:
    try:
      if self.sock is None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
      self.sock.connect(ADDRESS)
      return True
    except OSError:
      if self.sock is not None:
        self.sock.close()
        self.sock = None
      return False

  def capture(self, owner, *, muted=False):
    sound, end = owner.current_sound, owner.current_sound_frame
    start = self.cursor if self.sound == sound and self.cursor <= end else 0
    self.sound, self.cursor = sound, end
    if muted or end <= start or sound not in owner.loaded_sounds:
      return
    if not self.connected() or (sock := self.sock) is None:
      return
    try:
      samples = owner.loaded_sounds[sound]
      start = max(start, end - MAX_FRAMES)
      count = end - start
      offset = start % len(samples) if len(samples) else 0
      if offset + count <= len(samples):
        part = samples[offset:offset + count]
      else:
        part = samples.take(np.arange(offset, offset + count), mode='wrap')
      sock.send((part * 32768).clip(-32768, 32767).astype('<i2').tobytes())
    except OSError:
      if self.sock is not None:
        self.sock.close()
        self.sock = None


def should_mute_comma_speaker(tap: AlertTap, *, layout=None) -> bool:
  from openpilot.starpilot.soloist import paths, preferences
  if not paths.enabled(layout):
    return False
  prefs = preferences.load(layout)
  return (prefs.output == 'starport' and prefs.car_alerts and prefs.mute_comma_alerts
          and prefs.alert_volume > 0 and tap.connected())


class AlertMixer:
  def __init__(self, sock, preview):
    self.sock, self.preview = sock, preview
    self.pending = bytearray()
    self.testing = False

  @classmethod
  def open(cls):
    from pathlib import Path
    from openpilot.starpilot.audio.sound_pack import read_wav
    samples = read_wav(Path(__file__).resolve().parents[2] / 'selfdrive/assets/sounds/engage.wav')
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
      sock.setblocking(False)
      sock.bind(ADDRESS)
    except OSError:
      sock.close()
      raise
    return cls(sock, (samples * 32768).clip(-32768, 32767).astype('<i2').tobytes())

  def mix(self, music, volume, duck, duck_level=25, fill=0):
    for _ in range(16):
      try:
        packet = self.sock.recv(MAX_FRAMES * 2)
      except BlockingIOError:
        break
      if packet == PREVIEW:
        if self.testing or not self.pending:
          self.pending[:] = self.preview
          self.testing = True
      elif packet and len(packet) % 2 == 0:
        if self.testing:
          self.pending.clear()
          self.testing = False
        self.pending.extend(packet)
        del self.pending[:-MAX_FRAMES * 4]
    if volume and fill > len(music):
      fill = min(fill, len(self.pending) * 2)
      music += bytes(max(0, fill - fill % 4 - len(music)))
    count = min(len(music) // 4, len(self.pending) // 2)
    if not count:
      return music
    alert = np.frombuffer(self.pending[:count * 2], dtype='<i2').astype(np.float32)
    del self.pending[:count * 2]
    if not volume:
      return music
    stereo = np.frombuffer(music[:count * 4], dtype='<i2').reshape(-1, 2)
    gain = max(0, min(100, duck_level)) / 100 if duck else 1.0
    mixed = stereo * gain + alert[:, None] * (volume / 100)
    return mixed.clip(-32768, 32767).astype('<i2').tobytes() + music[count * 4:]
