"""Phone notification toast for the car screen, polled away from Android Auto's drawing thread."""
from dataclasses import dataclass
import os
import threading
import unicodedata

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.system.starport import phone_notifications

TEXT_LIMIT = 80
PUNCTUATION = str.maketrans({'‘': "'", '’': "'", '‚': "'", '‛': "'", '“': '"', '”': '"',
                             '„': '"', '–': '-', '—': '-', '…': '...', ' ': ' '})


def plain(value, limit):
  """ASCII the bitmap fonts can draw, on one line, cut to limit characters with an ellipsis."""
  value = unicodedata.normalize('NFKD', value.translate(PUNCTUATION))
  value = ' '.join(''.join(c for c in value if c.isascii() and (c.isprintable() or c.isspace())).split())
  return value if len(value) <= limit else value[:limit - 3].rstrip() + '...'


@dataclass(frozen=True)
class Toast:
  sequence: int
  observed: int
  app: str
  sender: str
  text: str
  hide_while_moving: bool


def toast_from(value, settings):
  if value is None or not settings['enabled']:
    return None
  sender, text = plain(value['sender'], 60), plain(value['text'], TEXT_LIMIT)
  if not sender and not text:
    text = 'New message'
  return Toast(value['sequence'], value['observed'], plain(value['appName'], 40) or plain(value['app'], 40), sender, text,
               settings['hideWhileMoving'])


class ProjectionNotificationFeed:
  """Polls the handoff and settings about four times a second; the renderer only takes the finished toast."""
  def __init__(self, read=None, settings_path=None, start=True):
    self.read = read or phone_notifications.current
    self.settings_path = settings_path or phone_notifications.SETTINGS_PATH
    self._settings_key = None
    self._settings = {**phone_notifications.DEFAULTS, 'apps': {}}
    self._lock = threading.Lock()
    self._stop = threading.Event()
    self._value = None
    self._failed = False
    self._thread = None
    if start:
      self._thread = threading.Thread(target=self._run, name='aa-notifications', daemon=True)
      self._thread.start()

  def _read_settings(self):
    try:
      stat = os.stat(self.settings_path)
      key = stat.st_mtime_ns, stat.st_size, stat.st_ino
    except OSError:
      key = None
    if key != self._settings_key:
      self._settings = phone_notifications.read_settings(self.settings_path)
      self._settings_key = key
    return self._settings

  def poll(self):
    try:
      value = toast_from(self.read(), self._read_settings())
      self._failed = False
    except (OSError, ValueError):
      if not self._failed:
        cloudlog.exception('phone notification read failed')
      self._failed, value = True, None
    with self._lock:
      self._value = value

  def snapshot(self):
    with self._lock:
      return self._value

  def _run(self):
    while not self._stop.is_set():
      self.poll()
      self._stop.wait(0.25)

  def close(self):
    self._stop.set()
    if self._thread is not None:
      self._thread.join(timeout=2)


def fit(fonts, role, size, text, width):
  """The longest prefix of text (with an ellipsis when cut) that measures within width."""
  if fonts.measure(text, role, size).width <= width:
    return text
  low, high = 0, len(text)
  while low < high:
    middle = (low + high + 1) // 2
    if fonts.measure(text[:middle].rstrip() + '...', role, size).width <= width:
      low = middle
    else:
      high = middle - 1
  return text[:low].rstrip() + '...' if low else ''


def wrap(fonts, role, size, text, width, lines=2):
  """Word wrap into at most lines rows, the last one cut to fit."""
  rows, rest = [], text
  while rest and len(rows) < lines - 1:
    if fonts.measure(rest, role, size).width <= width:
      break
    words, row = rest.split(' '), ''
    for word in words:
      candidate = f'{row} {word}' if row else word
      if fonts.measure(candidate, role, size).width > width:
        break
      row = candidate
    if not row:
      break
    rows.append(row)
    rest = rest[len(row):].lstrip()
  if rest:
    rows.append(fit(fonts, role, size, rest, width))
  return tuple(rows)


def toast_visible(toast, now_ns, *, started, speed):
  if toast is None or not 0 < toast.observed <= now_ns <= toast.observed + phone_notifications.TOAST_NS:
    return False
  if toast.hide_while_moving and started and (speed is None or speed > 0.5):
    return False
  return True


class ToastPainter:
  """Draw a content-height notification inside its saved layout footprint."""
  def __init__(self):
    self._layout = None

  def draw(self, rl, fonts, roles, toast, screen_width, screen_height, position=None):
    from openpilot.starpilot.ui.onroad_customization import NOTIFICATION_WIDTH
    if position and not position["enabled"]:
      return
    scale = min(1, screen_width / NOTIFICATION_WIDTH, screen_height / 222)
    width = NOTIFICATION_WIDTH * scale
    pad = 28 * scale
    app_size, sender_size, body_size = 21 * scale, 32 * scale, 27 * scale
    key = toast.sequence, toast.observed, scale
    if self._layout is None or self._layout[0] != key:
      inner = width - 2 * pad
      app = fit(fonts, roles.MEDIUM, app_size, toast.app, inner)
      sender = fit(fonts, roles.BOLD, sender_size, toast.sender, inner)
      lines = wrap(fonts, roles.MEDIUM, body_size, toast.text, inner)
      self._layout = (key, app, sender, lines)
    _, app, sender, lines = self._layout
    content_height = (40 if sender else 0) + 34 * len(lines)
    height = (76 + content_height) * scale
    x, y = (screen_width - width) / 2, 24 * scale
    if position:
      x = max(0, min(position["x"], screen_width - width))
      y = max(0, min(position["y"], screen_height - height))

    def surface(dx, dy, w, h, radius, color):
      rect = rl.Rectangle(x + dx * scale, y + dy * scale, w * scale, h * scale)
      rl.draw_rectangle_rounded(rect, min(1, 2 * radius / min(w, h)), 16, rl.Color(*color))

    h = height / scale
    surface(0, 3, NOTIFICATION_WIDTH, h, 30, (12, 13, 16, 72))
    surface(0, 0, NOTIFICATION_WIDTH, h, 30, (44, 45, 49, 255))
    accent = (197, 193, 246, 255)
    fonts.draw(app, roles.MEDIUM, app_size, x + pad, y + 18 * scale, rl.Color(*accent))
    text_y = y + 54 * scale
    if sender:
      fonts.draw(sender, roles.BOLD, sender_size, x + pad, text_y, rl.Color(245, 244, 248, 255))
      text_y += 40 * scale
    for line in lines:
      fonts.draw(line, roles.MEDIUM, body_size, x + pad, text_y, rl.Color(218, 217, 225, 255))
      text_y += 34 * scale
