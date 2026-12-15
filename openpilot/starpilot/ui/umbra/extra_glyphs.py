"""C4 glyphs for transient radio, transfer, and model-management states."""

from .menu_icons import EXACT, SHAPES, design, texture


def install():
  SHAPES.update(
    {
      'handset': '7,2 17,2 19,4 19,20 17,22 7,22 5,20 5,4 7,2;9,5 15,5;10,19 14,19',
      'pinpad': '4,3 20,3 20,21 4,21 4,3;8,7 9,7;14,7 15,7;8,12 9,12;14,12 15,12;8,17 9,17;14,17 15,17',
      'search': '5,4 12,3 16,6 17,11 14,15 8,16 4,13 3,8 5,4;15,15 22,22',
      'hourglass': '4,3 20,3 18,7 13,12 18,17 20,21 4,21 6,17 11,12 6,7 4,3;8,18 16,18',
      'tray': '3,4 21,4 21,20 3,20 3,4;3,13 8,13 10,16 14,16 16,13 21,13',
      'simcard': '5,2 15,2 20,7 20,22 5,22 5,2;9,10 16,10 16,17 9,17 9,10;12,10 12,17;9,14 16,14',
      'speaker': '5,2 19,2 19,22 5,22 5,2;11,6 13,6;9,13 12,11 15,13 15,16 12,18 9,16 9,13',
    }
  )
  EXACT.update(
    {
      'pair phone': ('handset', 'pair'),
      'find other devices': ('search', 'bluetooth'),
      'stop search': ('search', 'stop'),
      'pairing request': ('bluetooth', 'bell'),
      'waiting': ('hourglass', 'bluetooth'),
      'code shown on this device': ('pinpad', 'eye'),
      'match this code': ('pinpad', 'pair'),
      'confirm match': ('pinpad', 'check'),
      'enter pin': ('pinpad', 'right'),
      'enter passkey': ('key', 'pinpad'),
      'allow pairing': ('bluetooth', 'plus'),
      'disconnect': ('bluetooth', 'stop'),
      'reject pairing': ('pair', 'stop'),
      'cancel pairing': ('pair', 'left'),
      'forget all app pairings': ('handset', 'trash'),
      'app pairings': ('handset', 'layers'),
      'your devices': ('bluetooth', 'layers'),
      'saved devices': ('bluetooth', 'save'),
      'adapter': ('bluetooth', 'port'),
      'service': ('bluetooth', 'wrench'),
      'power setting': ('bluetooth', 'battery'),
      'add profile': ('simcard', 'plus'),
      'delete model': ('chip', 'trash'),
      'remove favorite': ('star', 'slash'),
      'include in randomizer': ('fork', 'plus'),
      'set active small': ('leaf', 'check'),
      'set active big': ('spark', 'check'),
      'cancel download': ('download', 'stop'),
      'downloading': ('tray', 'down'),
      'verifying': ('tray', 'shield'),
      'installing': ('tray', 'wrench'),
      'device paired': ('bluetooth', 'check'),
      'device disconnected': ('bluetooth', 'slash'),
      'device found': ('bluetooth', 'search'),
      'app connected': ('handset', 'check'),
      'bluetooth speaker': ('speaker', 'bluetooth'),
    }
  )
  design.cache_clear()


def sync_icon(button):
  """Track only icons supplied by Umbra. The owner retains its own artwork."""
  previous = getattr(button, '_umbra_glyph', None)
  if button._txt_icon is not None and (previous is None or button._txt_icon is not previous[1]):
    return
  key = ' '.join(str(button.text).lower().split())
  value = str(button.value).lower()
  if value in ('connected', 'disconnected', 'app connected', 'tap to pair') and key not in EXACT:
    key = (
      'bluetooth speaker'
      if 'speaker' in key
      else {'connected': 'device paired', 'disconnected': 'device disconnected', 'app connected': 'app connected', 'tap to pair': 'device found'}[value]
    )
  if not key or (previous and previous[0] == key):
    return
  glyph = texture(key)
  button.set_icon(glyph)
  button._umbra_glyph = (key, glyph)


from functools import lru_cache

RADIO_TEXT = frozenset(
  (
    'pair phone',
    'pair a device',
    'find other devices',
    'stop search',
    'pairing request',
    'waiting',
    'code shown on this device',
    'match this code',
    'confirm match',
    'enter pin',
    'enter passkey',
    'allow pairing',
    'reject pairing',
    'cancel pairing',
    'forget all app pairings',
    'app pairings',
    'your devices',
    'saved devices',
    'adapter',
    'service',
    'power setting',
    'device paired',
    'device disconnected',
    'device found',
    'app connected',
    'bluetooth speaker',
    'connect',
    'disconnect',
    'forget device',
  )
)


@lru_cache(128)
def _radio_lines(title, value, width, height):
  from .menu_rows import lines

  for main, sub in ((39, 25), (36, 23), (33, 22), (30, 21), (27, 20), (24, 18), (22, 17)):
    headings = lines(title, main, True, width - 108)
    detail = lines(value, sub, False, width - 48) if value else ()
    body = len(headings) * (main + 1) + len(detail) * (sub + 2) + (9 if detail else 0)
    if body <= height - 30:
      return headings, detail, main, sub, body
  return None


def draw_radio_details(button, y):
  from .menu_theme import rl, INK, MUTED, ICON_PURPLE
  from openpilot.system.ui.lib.application import gui_app, FontWeight

  key = getattr(button, '_umbra_glyph', (str(button.text).lower(),))[0]
  if key not in RADIO_TEXT:
    return False
  r = button.rect
  layout = _radio_lines(str(button.text), str(button.value), round(r.width), round(r.height))
  if layout is None:
    return False
  headings, detail, main, sub, body = layout
  x = round(r.x + 23)
  pos = round(y + (r.height - body) / 2)
  ink = INK if button.enabled else MUTED
  icon = button._txt_icon
  if icon:
    rl.draw_texture_pro(
      icon,
      rl.Rectangle(0, 0, icon.width, icon.height),
      rl.Rectangle(r.x + r.width - 68, y + 18, 46, 46),
      rl.Vector2(0, 0),
      0,
      ICON_PURPLE if button.enabled else MUTED,
    )
  for line in headings:
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), line, rl.Vector2(x, pos), main, 0, ink)
    pos += main + 1
  pos += 9
  for line in detail:
    rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), line, rl.Vector2(x, pos), sub, 0, MUTED)
    pos += sub + 2
  return True
