"""Umbra settings navigation. Actions remain owned by StarShellSession."""

from functools import lru_cache
from time import monotonic
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.settings_state import COMPACT_MENU, SettingsAction, SettingsActionKind
from openpilot.system.ui.widgets.nav_widget import NavWidget

GROUPS = {
  'Settings': ('Driving', 'Device', 'Updates', 'Drive state'),
  'Driving': ('Driving Controls', 'Driving Model', 'Vehicle', 'Preferences'),
  'Device': ('Connections', 'Galaxy', 'Visuals', 'System'),
  'System': ('Display', 'Privacy & units', 'Device tools', 'Developer'),
  'Connections': ('Wi-Fi & cellular', 'Bluetooth', 'Pair to Connect'),
}
SOURCE = {
  'Wi-Fi & cellular': 'Network',
  'Drive state': 'Force Drive State',
  'Updates': 'Software',
  'Device tools': 'Device',
  'Local Galaxy': 'Galaxy',
  'Remote Galaxy': 'Galaxy',
  'Preferences': 'Toggles',
  'Privacy & units': 'Toggles',
  'Display': 'Device',
}
ICONS = {'Driving': 'Driving Controls', 'Connections': 'Network', 'Drive state': 'Toggles', 'System': 'Device'}
MENU = {name: (destination, icon) for destination, name, icon, *_ in COMPACT_MENU}

from .menu_theme import page_lines, INK, MUTED, SURFACE as CARD, ICON_PURPLE, SECONDARY, card

DURATION = 0.22


def filter_preferences(panel, privacy_only):
  if not hasattr(panel, 'all_options'):
    panel.all_options = tuple(panel.controls)
  privacy = {w for key, w in panel._refresh_toggles if key in ('IsMetric', 'RecordAudio', 'RecordFront')}
  panel.controls[:] = [w for w in panel.all_options if (w in privacy) == privacy_only]
  panel.rebuild()
  panel._scroller.scroll_panel.set_offset(0)


_installed = False


def install():
  global _installed
  if _installed:
    return
  from openpilot.starpilot.ui import runtime_app as module

  cls = module.StarCompactSettings
  from openpilot.starpilot.ui.feature_settings_compact import FeatureSettingsCompact
  from openpilot.starpilot.ui.feature_settings_state import FeaturePage

  labels = {
    'Steering': ('aol', 'lane_change', 'lane', 'torque', 'torque/developer'),
    'Speed control': ('curve', 'slc', 'profiles', 'profiles/developer'),
    'Modes & profiles': ('conditional', 'personalities'),
    'Wheel & vehicle': ('wheel', 'vehicle'),
  }
  if 'Control groups' not in GROUPS:
    GROUPS['Control groups'] = tuple(labels)
    ICONS.update({'Steering': 'Driving Controls', 'Speed control': 'Software', 'Modes & profiles': 'Toggles', 'Wheel & vehicle': 'Vehicle'})
  from openpilot.starpilot.ui.appearance_compact import AppearanceCompact

  visual_groups = ('Widgets', 'Navigation', 'Camera', 'Border alerts')
  GROUPS['Visual groups'] = visual_groups
  GROUPS['Galaxy'] = ('Local Galaxy', 'Remote Galaxy')
  ICONS.update({'Local Galaxy': 'Network', 'Remote Galaxy': 'Galaxy'})
  ICONS.update({'Widgets': 'Visuals', 'Navigation': 'Driving Model', 'Camera': 'Device', 'Border alerts': 'Toggles'})
  open_visual = AppearanceCompact.open

  def visuals(self, page_name='appearance'):
    if page_name != 'appearance':
      return open_visual(self, page_name)
    child = cls(self.session)
    child.folder = 'Visual groups'
    module.gui_app.push_widget(child)

  AppearanceCompact.open = visuals

  def setup_hint(widget):
    widget._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))

  init = cls.__init__

  def init_settings(self, *args, **kwargs):
    init(self, *args, **kwargs)
    setup_hint(self)

  cls.__init__ = init_settings
  open_feature = FeatureSettingsCompact.open

  def open_features(self, page_name):
    if page_name != FeaturePage.HUB:
      return open_feature(self, page_name)
    child = cls(self.session)
    child.folder = 'Control groups'
    module.gui_app.push_widget(child)

  FeatureSettingsCompact.open = open_features

  def open_section(self, name):
    owner = FeatureSettingsCompact(self.session)
    known = {key for keys in labels.values() for key in keys}
    owner.hub_filter = lambda row: row.page in labels[name] or (name == 'Wheel & vehicle' and row.page not in known)
    open_feature(owner, FeaturePage.HUB)

  def location(self):
    return getattr(self, 'folder', 'Settings'), getattr(self, 'page_index', 0)

  def pages(name, state):
    return 1 if name == 'Connections' and state.paired else (len(GROUPS[name]) + 1) // 2

  def transition(self, dest):
    current = getattr(self, 'drag_page', None)
    if current is None:
      current = location(self)[1]
    self.drag_page = None
    self.motion = (current, monotonic()) if current != dest else None
    self.page_index = dest

  def progress_at(self, k):
    drag = getattr(self, 'drag_page', None)
    if drag is not None:
      return drag
    motion = getattr(self, 'motion', None)
    if motion is None:
      return k
    start, t = motion
    u = min(1, (monotonic() - t) / DURATION)
    position = k + (start - k) * (1 - u) ** 3
    if round(abs(position - k) * 536) == 0:
      self.motion = None
      return k
    return position

  @lru_cache(128)
  def metrics(fonts, text):
    size = 33
    while size > 22 and fonts.measure(text, FontRole.BOLD, size).width > 230:
      size -= 1
    return size, fonts.measure(text, FontRole.BOLD, size).width

  def page(self, state, location, x, y):
    name, k = location
    items = GROUPS[name]
    if name == 'Connections' and state.paired:
      items = items[:2]
    fonts = self.session.fonts
    for i, n in enumerate(items[2 * k : 2 * k + 2]):
      width = 520 if len(items[2 * k : 2 * k + 2]) == 1 else 256
      left = x + 8 + i * 264
      center = left + width / 2
      if left >= 536 or left + width <= 0:
        continue
      source = SOURCE.get(n, n)
      disabled = n == 'Drive state' and not state.destination(MENU[source][0]).available
      title = state.force_drive_label if n == 'Drive state' and not disabled else n
      press = getattr(self, 'umbra_press', None)
      held = (
        press is not None
        and getattr(self, 'drag_page', None) is None
        and not disabled
        and 8 <= press[1] < 224
        and 8 + i * 264 <= press[0] < 8 + i * 264 + width
      )
      card(rl.Rectangle(left, y + 8, width, 216), name in ("Device", "Connections", "System", "Visual groups", "Galaxy") or n == "Device", held)
      glyph = SECONDARY if name in ('Device', 'Connections', 'System', 'Visual groups', 'Galaxy') or n == 'Device' else ICON_PURPLE
      if n == 'Driving Controls':
        # Three adjustable rails distinguish the controls from the model/lane icon.
        for j, stop in enumerate((18, 45, 28)):
          ax, ay = left + 97, y + 68 + 18 * j
          rl.draw_rectangle_rounded(rl.Rectangle(ax, ay, 62, 4), 1, 6, MUTED)
          rl.draw_circle(ax + stop, ay + 2, 6, glyph)
      elif n == 'Steering':
        tex = module.gui_app.texture('icons_mici/wheel.png', 60, 60)
        rl.draw_texture_ex(tex, rl.Vector2(center - 30, y + 57), 0, 1, glyph)
      elif n == 'System':
        for i in range(3):
          rl.draw_rectangle_rounded(rl.Rectangle(center - 25, y + 67 + 15 * i, 50, 10), 0.5, 5, glyph)
          rl.draw_circle(int(center + 15), y + 72 + 15 * i, 2, CARD)
      elif n == 'Display':
        rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(center - 30, y + 66, 60, 37), 0.24, 8, 4, glyph)
        rl.draw_rectangle_rounded(rl.Rectangle(center - 12, y + 108, 24, 4), 1, 4, glyph)
      elif n == 'Privacy & units':
        rl.draw_ring(rl.Vector2(center, y + 78), 11, 15, 180, 360, 26, glyph)
        rl.draw_rectangle_rounded(rl.Rectangle(center - 23, y + 79, 46, 28), 0.28, 6, glyph)
        rl.draw_circle(int(center), y + 92, 4, CARD)
      elif n == 'Widgets':
        for dx, dy in ((-25, -25), (3, -25), (-25, 3), (3, 3)):
          rl.draw_rectangle_rounded(rl.Rectangle(center + dx, y + 87 + dy, 22, 22), 0.25, 5, glyph)
      elif n == 'Navigation':
        tip = rl.Vector2(center + 17, y + 59)
        rl.draw_triangle(tip, rl.Vector2(center - 24, y + 91), rl.Vector2(center - 2, y + 92), glyph)
        rl.draw_triangle(tip, rl.Vector2(center - 2, y + 92), rl.Vector2(center + 8, y + 114), glyph)
      elif n == 'Camera':
        rl.draw_rectangle_rounded(rl.Rectangle(center - 28, y + 69, 56, 38), 0.4, 8, glyph)
        rl.draw_rectangle_rounded(rl.Rectangle(center - 13, y + 63, 23, 12), 0.3, 6, glyph)
        rl.draw_circle(int(center), y + 88, 13, CARD)
        rl.draw_circle(int(center), y + 88, 7, glyph)
      elif n == 'Border alerts':
        rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(center - 30, y + 68, 60, 39), 0.4, 8, 4, glyph)
        rl.draw_rectangle_rounded(rl.Rectangle(center + 23, y + 74, 7, 27), 0.5, 4, glyph)
      elif n in ('Drive state', 'Speed control'):
        cx, cy = int(center), y + 86
        rl.draw_ring(rl.Vector2(cx, cy), 24, 29, 140, 400, 48, glyph if not disabled else MUTED)
        if n == 'Speed control':
          rl.draw_line_ex(rl.Vector2(cx, cy), rl.Vector2(cx + 13, cy - 13), 4, glyph)
          rl.draw_circle(cx, cy, 4, glyph)
        else:
          rl.draw_line_ex(rl.Vector2(cx - 12, cy), rl.Vector2(cx + 12, cy), 4, MUTED if disabled else glyph)
      else:
        from .menu_icons import draw_label

        draw_label(n, center - 28, y + 59, 56, glyph)
      size, w = metrics(fonts, title)
      fonts.draw(title, FontRole.BOLD, size, round(center - w / 2), y + 132, INK)
      if disabled:
        note = 'Unavailable'
        cw = fonts.measure(note, FontRole.MEDIUM, 20).width
        fonts.draw(note, FontRole.MEDIUM, 20, round(center - cw / 2), y + 174, MUTED)

  def render(self, rect):
    self.session._mode = self.mode
    state = self.session.snapshot(self.mode).settings
    self.displayed = state
    x, y = round(rect.x), round(rect.y)
    name, k = location(self)
    count = pages(name, state)
    if k >= count:
      k = self.page_index = count - 1
      self.motion = self.drag_page = None
    progress = progress_at(self, k)
    for index in range(count):
      offset = round((index - progress) * 536)
      if abs(offset) < 536:
        page(self, state, (name, index), x + offset, y)
    page_lines(rect, count, -progress * rect.width)
    if self.session.notice and monotonic() < self.session.notice_until:
      rl.draw_rectangle(x, y + 191, 536, 49, rl.BLACK)
      self.session.fonts.draw(self.session.notice, FontRole.MEDIUM, 20, x + 10, y + 197)

  def press(self, mouse_pos):
    state = self.session._settings_press_snapshot().settings
    self.umbra_press = None
    if state != getattr(self, "displayed", state):
      return
    k = location(self)[1]
    self.drag_anchor = progress_at(self, k)
    self.drag_page = self.drag_anchor if self.drag_anchor != k else None
    self.motion = None
    self.umbra_press = (mouse_pos.x - self.rect.x, mouse_pos.y - self.rect.y, state)

  def release(self, mouse_pos):
    start = getattr(self, 'umbra_press', None)
    self.umbra_press = None
    if start is None or getattr(self, "motion", None) or self.is_dismissing:
      return
    x, y = mouse_pos.x - self.rect.x, mouse_pos.y - self.rect.y
    px, py, state = start
    if self.session._settings_gesture_snapshot() is None or self.is_dismissing or abs(y - py) > max(40, abs(x - px) * 0.7):
      transition(self, location(self)[1])
      return
    name, k = location(self)
    items = GROUPS[name]
    if name == 'Connections' and state.paired:
      items = items[:2]
    count = (len(items) + 1) // 2
    if getattr(self, 'drag_page', None) is not None and abs(x - px) <= 40:
      return transition(self, k)
    if abs(x - px) > 40 or (y >= 224 and py >= 224):
      step = 1 if (x < px if abs(x - px) > 40 else x >= 268) else -1
      dest = max(0, min(count - 1, k + step))
      transition(self, dest)
      return
    for i, n in enumerate(items[2 * k : 2 * k + 2]):
      width = 520 if len(items[2 * k : 2 * k + 2]) == 1 else 256
      left = 8 + 264 * i
      if not (left <= x < left + width and left <= px < left + width and 8 <= y < 224 and 8 <= py < 224):
        continue
      if n in visual_groups:
        owner = AppearanceCompact(self.session)
        owner.visual_group = n
        return open_visual(owner, 'appearance')
      if n in labels:
        return open_section(self, n)
      if n in GROUPS:
        child = cls(self.session)
        child.folder = n
        module.gui_app.push_widget(child)
      else:
        dest = MENU[SOURCE.get(n, n)][0]
        current = self.session.snapshot(self.mode).settings.destination(dest)
        if not current.available or current != state.destination(dest):
          return
        if n == 'Display':
          from openpilot.starpilot.ui.display_compact import DisplayCompact

          return DisplayCompact(self.session).open()
        self.session._emit(module.ShellRequest("settings", SettingsAction(SettingsActionKind.REQUEST_DESTINATION, current)))
        if n in ('Local Galaxy', 'Remote Galaxy'):
          page = module.gui_app.get_active_widget()
          if hasattr(page, 'select_connection'):
            page.select_connection(n == 'Local Galaxy')
        if n in ('Privacy & units', 'Preferences'):
          from openpilot.selfdrive.ui.mici.layouts.settings.toggles import TogglesLayoutMici

          panel = module.gui_app.get_active_widget()
          if isinstance(panel, TogglesLayoutMici):
            filter_preferences(panel, n == 'Privacy & units')

  cls._render, cls._handle_mouse_press, cls._handle_mouse_release = render, press, release

  def event(self, mouse_event):
    NavWidget._handle_mouse_event(self, mouse_event)
    start = getattr(self, 'umbra_press', None)
    if start is None:
      return
    px, py, state = start
    x, y = mouse_event.pos.x - self.rect.x, mouse_event.pos.y - self.rect.y
    name, k = location(self)
    if mouse_event.left_released and not (0 <= x < 536 and 0 <= y < 240):
      self.umbra_press = None
      transition(self, k)
    elif mouse_event.left_down and not mouse_event.left_pressed and not self._dragging_down:
      dx = x - px
      if abs(dx) > max(8, abs(y - py)) or getattr(self, 'drag_page', None) is not None:
        self.drag_page = max(0, min(pages(name, state) - 1, self.drag_anchor - dx / 536))

  cls._handle_mouse_event = event
  cls._update_state = NavWidget._update_state
  from .menu_rows import install_rows
  from .umbra_controls import install as install_controls

  install_controls()
  install_rows()
  from .umbra_library import install as install_library

  install_library()
  from .umbra_dialogs import install as install_dialogs
  from .umbra_wifi import install as install_wifi
  from .umbra_bluetooth import install as install_bluetooth
  from .umbra_deep_settings import install as install_deep
  from .umbra_vehicle_tools import install as install_tools

  install_dialogs()
  install_wifi()
  install_bluetooth()
  install_deep()
  install_tools()
  from .umbra_connection_details import install as install_connections
  from .umbra_replay_menu import install as install_replay

  install_connections()
  install_replay()
  from .umbra_home import install_home

  install_home()
  _installed = True
