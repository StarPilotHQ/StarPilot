"""One compact update tile backed by the existing checked updater actions."""

from time import monotonic
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import _engaged_confirmation_click
from openpilot.system.ui.lib.application import gui_app


class UpdateTile(BigButton):
  def __init__(self, owner, page):
    self.owner = owner
    self.page = page
    self.wait_until = None
    self.scope = None
    self.previous_id = None
    self.started = 0.0
    self.pressed_action = None
    super().__init__('Check for updates', '', gui_app.texture('icons_mici/settings/device/update.png', 64, 75))

  def target(self):
    installed = (self.owner.status or {}).get('installed', {})
    return self.owner.branch, installed.get('commit')

  def state(self):
    o = self.owner
    target = self.target()
    request = o.operations.get('request') or {}
    updater = (o.status or {}).get('updater', {})
    progress = o.operations.get('progress') or {}
    action = request.get('action')
    if request.get('state') == 'pending' and action in ('update', 'fast', 'install') and request.get('target') == target[0]:
      pc = progress.get('percent')
      return 'Updating', f'{pc:g}%' if isinstance(pc, (int, float)) else '', None
    if self.scope != target:
      return 'Check for updates', '', 'check'
    if o.error or (request.get('id') != self.previous_id and request.get('state') == 'failed'):
      return 'Retry check', 'Check failed', 'check'
    if (
      action in ('update', 'fast', 'install')
      and request.get('state') == 'complete'
      and request.get('id') != self.previous_id
      and request.get('target') == target[0]
    ):
      if request.get('outcome') == 'up_to_date':
        return 'Up to date', '', 'check'
      return 'Update complete', '', 'check'
    fresh = (
      request.get('id') not in (None, self.previous_id)
      and action in ('check', 'versions')
      and request.get('target') == target[0]
      and request.get('state') == 'complete'
    )
    if not fresh:
      if monotonic() - self.started > 95:
        return 'Retry check', 'Check timed out', 'check'
      return 'Checking…', '', None
    if o.prepared_commit:
      return 'Fast update', 'Ready to install', 'install'
    installed = (o.status or {}).get('installed', {})
    head = o.recent.get('head') if action == 'versions' else None
    changed = (
      (target[0] != installed.get('branch') or head != target[1])
      if head
      else (updater.get('targetChangeFound') if updater.get('targetBranch') == target[0] else None)
    )
    if changed is True:
      return 'Fast update', target[0], 'update'
    if changed is False and target[0] == installed.get('branch'):
      return 'Up to date', '', 'check'
    return 'Retry check', 'No result', 'check'

  def cold(self):
    return self.owner.status is None and self.owner.permitted() and not self.owner.busy

  def start_check(self):
    previous = (self.owner.operations.get('request') or {}).get('id')
    target = self.target()
    if self.owner.available('check') and self.owner.submit('check'):
      self.scope, self.previous_id, self.started = target, previous, monotonic()

  def hide_event(self):
    self.wait_until = None
    self.pressed_action = None
    super().hide_event()

  def _update_state(self):
    super()._update_state()
    self.owner.refresh()
    if self.wait_until is not None:
      if (
        not self.owner.permitted()
        or self.owner.error
        or monotonic() >= self.wait_until
        or gui_app.get_active_widget() is not self.page
        or self.page.is_dismissing
      ):
        self.wait_until = None
      elif self.owner.status is not None:
        self.wait_until = None
        self.start_check()
    title, detail, action = self.state()
    if self.wait_until is not None:
      title, detail, action = 'Reading updater status…', '', None
    self.set_text(title)
    self.set_value(detail)
    self.disabled_reason = "Wait for the updater to finish." if action is None else self.owner.disabled_reason
    self.set_enabled(action is not None and (self.owner.available(action) or action == 'check' and self.cold()))

  def _handle_mouse_press(self, pos):
    super()._handle_mouse_press(pos)
    self.pressed_action = (None if self.cold() else self.target(), self.state()[2])

  def _handle_mouse_release(self, pos):
    pressed, self.pressed_action = self.pressed_action, None
    target, action = self.target(), self.state()[2]
    if not pressed or not action or pressed[1] != action or pressed[0] not in (None, target):
      return
    if action == 'check':
      if self.cold():
        self.wait_until = monotonic() + 10
      else:
        self.start_check()
      return
    if not self.owner.available(action):
      return

    def confirmed():
      if self.target() == target and self.state()[2] == action and self.owner.available(action):
        previous = (self.owner.operations.get('request') or {}).get('id')
        if self.owner.submit(action, branch=target[0]):
          gui_app.push_widget(UpdateProgress(self.owner, target[0], previous))
          return
      from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog

      gui_app.push_widget(BigDialog('Update unavailable', 'Check again before updating.'))

    icon = self._txt_icon
    assert icon is not None
    _engaged_confirmation_click(confirmed, 'update and restart', icon, exit_on_confirm=True)


def paint_automatic(button, rect):
  from .menu_deck import paint
  from .menu_icons import texture
  from .umbra_controls import draw_state

  checked = button.owner.operations.get('automaticDownloads')
  value = ('On' if checked else 'Off') if isinstance(checked, bool) else ''
  paint(rect, 'Automatic updates', value, texture('automatic updates'), button.enabled, button.is_pressed, True)
  if isinstance(checked, bool):
    draw_state(checked, rect.x + rect.width - 54, rect.y + 10, button.enabled)


from math import cos, tau
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.starpilot.ui.raylib import rl
from .menu_theme import INK, MUTED, card, progress_bar
from .menu_deck import label


class UpdateProgress(NavWidget):
  def __init__(self, owner, branch, previous):
    super().__init__()
    self.owner, self.branch, self.previous = owner, branch, previous
    self.start = monotonic()
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))

  def status(self):
    o = self.owner
    req = o.operations.get('request') or {}
    matching = req.get('id') not in (None, self.previous) and req.get('action') in ('update', 'fast', 'install') and req.get('target') == self.branch
    progress = o.operations.get('progress') or {} if matching else {}
    stage = progress.get('stage')
    if o.error or matching and (req.get('state') == 'failed' or stage == 'error'):
      return 'Update stopped', 'Swipe down to return', None, False
    if not matching:
      if monotonic() - self.start >= 10:
        return 'Awaiting status', 'Swipe down to return', None, True
      return 'Starting update', 'Sending request…', None, True
    if req.get('state') == 'complete':
      if req.get('outcome') == 'up_to_date':
        return 'Up to date', 'Already on the latest build', None, False
      return 'Update complete', 'Waiting for restart', 100, False
    verbs = {
      'preparing': 'Preparing',
      'fetching': 'Downloading',
      'submodules': 'Downloading',
      'validating': 'Verifying build',
      'applying': 'Installing',
      'agnos': 'Updating system',
      'finalizing': 'Finishing',
      'rebooting': 'Restarting',
    }
    detail = verbs.get(stage, 'Preparing')
    percent = progress.get('percent')
    if not isinstance(percent, (int, float)) or type(percent) not in (int, float) or not 0 <= percent <= 100:
      percent = None
    return 'Update accepted', detail + (f' · {percent:g}%' if percent is not None else '…'), percent, True

  def _render(self, rect):
    self.owner.refresh()
    title, detail, pc, moving = self.status()
    x, y = rect.x, rect.y
    card(rl.Rectangle(x + 8, y + 8, 520, 224))
    label(title, 36, True, x + 268, y + 40, INK)
    label(detail, 24, False, x + 268, y + 95, MUTED)
    track = rl.Rectangle(x + 50, y + 163, 436, 11)
    phase = (1 - cos(tau * (monotonic() - self.start) / 2.2)) / 2 if moving else 0
    progress_bar(track, pc if moving or pc is not None else 0, phase)
    if moving and pc is not None:
      rl.draw_circle(int(x + 268), int(y + 196), 4, rl.Color(77, 232, 232, int(70 + 185 * phase)))
