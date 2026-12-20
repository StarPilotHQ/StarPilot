"""Galaxy-equivalent software choices presented with each native UI's widgets."""

from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.keyboard import Keyboard
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from openpilot.starpilot.ui.umbra.menu_rows import ReadingPage as NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigInputDialog, SettingDescriptionDialog


class SoftwareChoicePage(NavScroller):
  def __init__(self, rows, callback, current=None):
    super().__init__()
    for label, value, enabled in rows:
      button = BigButton(label, '', scroll=True) if value == 'other:' else BigToggle(label, initial_state=value == current)
      button.disabled_reason = "Already selected. Choose another option." if value == current else "This version is unavailable. Choose another version."
      button.set_enabled(enabled and value != current)
      button.set_click_callback(lambda value=value: self.dismiss(lambda: callback(value)))
      self._scroller.add_widgets([button])


class SoftwareOptions:
  def __init__(self, owner, *, compact=False):
    self.owner = owner
    self.compact = compact
    owner.enable_history()

  def choose(self, title, rows, current, callback):
    if self.compact:
      gui_app.push_widget(SoftwareChoicePage(rows, callback, current))
      return
    labels = {label: value for label, value, enabled in rows if enabled}
    current_label = next((label for label, value, _ in rows if value == current), '')
    def confirmed(result):
      if result == DialogResult.CONFIRM and dialog.selection in labels:
        callback(labels[dialog.selection])
    dialog = MultiOptionDialog(title, [label for label, _, _ in rows], current_label, callback=confirmed)
    for button, (_, _, enabled) in zip(dialog.option_buttons, rows, strict=True):
      button.disabled_reason = "This version is unavailable. Choose another version."
      button.set_enabled(enabled)
    gui_app.push_widget(dialog)

  def information(self, title, detail):
    gui_app.push_widget(SettingDescriptionDialog(title, detail) if self.compact else
                        ConfirmDialog(detail, 'OK', cancel_text='', rich=False))

  def confirm(self, message, callback, label='Install'):
    if self.compact:
      gui_app.push_widget(BigConfirmationDialog(message, gui_app.texture('icons_mici/settings/device/update.png', 64, 75), callback))
    else:
      gui_app.push_widget(ConfirmDialog(message, label, callback=lambda result: callback() if result == DialogResult.CONFIRM else None))

  def input(self, title, value, callback):
    if self.compact:
      gui_app.push_widget(BigInputDialog(title, value, minimum_length=1, confirm_callback=callback))
    else:
      keyboard = Keyboard(max_text_size=128, min_text_size=1)
      keyboard.set_title(title)
      keyboard.set_text(value)
      keyboard.set_callback(lambda result: callback(keyboard.text) if result == DialogResult.CONFIRM else None)
      gui_app.push_widget(keyboard)

  def branch(self, guard=lambda: True):
    if not self.owner.available('versions'):
      return
    choices = self.owner.branches
    rows = [(row['label'], row['name'], row['available']) for row in choices['primary']]
    custom = self.owner.branch not in {row['name'] for row in choices['primary']}
    if custom:
      rows.append((self.owner.branch, self.owner.branch, True))
    rows.append(('Other…', 'other:', True))
    def selected(value):
      if not guard() or not self.owner.permitted():
        return
      if value == 'other:':
        current = self.owner.branch if custom else ''
        def entered(branch):
          if guard() and self.owner.permitted():
            branch = branch.strip()
            if branch not in self.owner.operations.get('availableBranches', []):
              self.information('Branch unavailable', 'Branch not found in available branches, press Check for updates to refresh.')
              return
            self.owner.choose_branch(branch)
        self.input('Other branch name', current, entered)
      else:
        self.owner.choose_branch(value)
    self.choose('Branch', rows, self.owner.branch, selected)

  def versions(self):
    self.owner.enable_history()
    rows = self.owner.versions
    if not rows:
      self.owner.submit('versions', branch=self.owner.branch)
      self.information('Versions', 'Checking version metadata. Return to the version list when the check finishes.')
      return
    def selected(sha):
      if any(row['hash'] == sha for row in self.owner.versions):
        self.owner.selected_commit = sha
    self.choose('Select version', [(self.owner.version_label(row), row['hash'], True) for row in rows],
                (self.owner.selected_version or {}).get('hash'), selected)

  def install_ready(self):
    if self.owner.available('install'):
      self.confirm('Restart and install the downloaded update?', lambda: self.owner.submit('install'))

  def install_selection(self):
    payload = self.owner.selection_payload()
    if payload:
      row = self.owner.selected_version
      self.confirm(f"Install {row['subject']} ({row['hash'][:7]}) and restart?",
                   lambda: self.owner.submit(**payload))

  def download_selection(self):
    payload = self.owner.selection_payload(download_only=True)
    if payload:
      self.owner.submit(**payload)

  def notes(self):
    self.information('Release notes', self.owner.release_notes or 'Release notes are not available for this version.')

  def automatic_downloads(self):
    old = self.owner.operations.get('automaticDownloads')
    self.owner.submit('preferences', automaticDownloads=old is not True, expectedAutomaticDownloads=old)

  def restart(self):
    if self.owner.available('restart'):
      self.confirm('Restart the device now?', lambda: self.owner.submit('restart', confirmed=True), label='Restart')

  def previous(self):
    previous = self.owner.history.get('previous')
    if previous:
      self.owner.draft_branch = previous.get('branch') or (self.owner.status or {}).get('installed', {}).get('branch')
      self.owner.selected_commit = previous['hash']
