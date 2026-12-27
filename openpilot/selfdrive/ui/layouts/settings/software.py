import datetime
import html
from pathlib import Path
from collections.abc import Callable
from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.ui.ui_state import ui_state, live_params
from openpilot.starpilot.ground_control import available as ground_control_available, launch as ground_control_launch
from openpilot.starpilot.software.preferences import automatic_downloads
from openpilot.starpilot.ui.brand import home_description
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, trn
from openpilot.system.ui.widgets import Widget, DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.button import ButtonStyle
from openpilot.system.ui.widgets.list_view import button_item, text_item, toggle_item, ListItem, DualButtonAction
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.starpilot.ui.software_options import SoftwareOptions

def time_ago(date: datetime.datetime | None) -> str:
  if not date:
    return tr("never")

  if not system_time_valid():
    return date.strftime("%a %b %d %Y")

  now = datetime.datetime.now(datetime.UTC)
  if date.tzinfo is None:
    date = date.replace(tzinfo=datetime.UTC)

  diff_seconds = int((now - date).total_seconds())
  if diff_seconds < 60:
    return tr("now")
  if diff_seconds < 3600:
    m = diff_seconds // 60
    return trn("{} minute ago", "{} minutes ago", m).format(m)
  if diff_seconds < 86400:
    h = diff_seconds // 3600
    return trn("{} hour ago", "{} hours ago", h).format(h)
  if diff_seconds < 604800:
    d = diff_seconds // 86400
    return trn("{} day ago", "{} days ago", d).format(d)
  return date.strftime("%a %b %d %Y")


class UpdateActions(DualButtonAction):
  value = ''

  def get_width_hint(self):
    return 1000

  def set_value(self, value):
    self.value = value


class DownloadStatusItem(ListItem):
  def _update_state(self):
    super()._update_state()
    if self.description_visible:
      self._rect.height = self.get_item_height(self._font, int(self._rect.width - 40))


class SoftwareLayout(Widget):
  def __init__(self, update=None):
    super().__init__()

    self._onroad_label = ListItem(lambda: tr("Updates are only downloaded while the car is off."), action_item=None)
    self._auto_updates_toggle = toggle_item(
      lambda: tr("Automatic Updates"),
      lambda: tr("Download and install while parked. Restarts automatically."),
      initial_state=automatic_downloads(ui_state.params) is True, callback=self._on_auto_updates_toggle,
      enabled=ui_state.is_offroad,
    )
    from openpilot.starpilot.ui.software_update import NativeSoftwareUpdate
    self._direct_update = update if update is not None else NativeSoftwareUpdate(ui_state.is_offroad)
    self._options = SoftwareOptions(self._direct_update)
    self._conflict_btn = button_item(lambda: tr("Back up conflicting files"), lambda: tr("UPDATE ANYWAY"),
                                     callback=lambda: self._confirm_direct_update("update-anyway"))
    self._rollback_btn = button_item(lambda: tr("Restore previous version"), lambda: tr("RESTORE"), callback=lambda: self._confirm_direct_update("rollback"))
    self._version_item = text_item(lambda: tr("Current Version"), "")
    actions = UpdateActions(lambda: tr("Check for updates"), lambda: tr("UPDATE"),
                            left_callback=lambda: self._on_download_update('check'),
                            right_callback=lambda: self._on_download_update('download'))
    actions.left_button.set_button_style(ButtonStyle.LIST_ACTION)
    actions.right_button.set_button_style(ButtonStyle.LIST_ACTION)
    self._download_btn = DownloadStatusItem(lambda: tr("Update"), action_item=actions)
    self._restart_btn = button_item(lambda: tr('Restart device'), lambda: tr('RESTART'), callback=self._options.restart)
    # Branch switcher
    self._branch_btn = button_item(lambda: tr("Target Branch"), lambda: tr("SELECT"), callback=self._on_select_branch)
    self._branch_btn.set_visible(not ui_state.params.get_bool("IsTestedBranch"))
    self._branch_btn.action_item.set_value(ui_state.params.get("UpdaterTargetBranch") or "")
    self._uninstall_btn = button_item(lambda: tr("Uninstall"), lambda: tr("UNINSTALL"),
                                      callback=self._on_uninstall, enabled=ui_state.is_offroad)

    ground_control = button_item(lambda: tr("Ground Control"), lambda: tr("OPEN"),
                                 callback=ground_control_launch, enabled=ui_state.is_offroad)
    ground_control.set_visible(ground_control_available)
    self._scroller = self._child(Scroller([
      self._onroad_label,
      self._version_item,
      self._auto_updates_toggle,
      self._download_btn,
      self._conflict_btn,
      self._rollback_btn,
      self._branch_btn,
      self._restart_btn,
      ground_control,
      self._uninstall_btn,
      button_item(lambda: tr("Error Log"), lambda: tr("VIEW"), callback=self._on_error_log),
    ], line_separator=True, spacing=0))

  def _render(self, rect):
    self._scroller.render(rect)

  def _confirm_direct_update(self, action):
    if not self._direct_update.available(action):
      return
    if action == 'update' and self._direct_update.available('install'):
      self._options.install_ready()
      return
    text = (tr("Restore the previous installed version and restart? Automatic downloads will be disabled.")
            if action == "rollback" else tr("Download and install the selected branch, then restart?"))
    if action == "update-anyway":
      text = tr("Back up conflicting local files, install the update and restart?")
    gui_app.push_widget(ConfirmDialog(text, tr("RESTORE") if action == "rollback" else tr("UPDATE"),
                                     callback=lambda result: self._direct_update.submit(action) if result == DialogResult.CONFIRM else None))

  def _update_state(self):
    self._direct_update.refresh()
    self._rollback_btn.set_visible(ui_state.is_offroad())
    self._rollback_btn.action_item.set_enabled(self._direct_update.available("rollback"))
    self._conflict_btn.set_visible(self._direct_update.available("update-anyway"))
    detail = self._direct_update.error or self._direct_update.operation_detail
    # Show/hide onroad warning
    self._onroad_label.set_visible(ui_state.is_onroad())

    # Update current version and release notes
    current_desc = home_description(ui_state.params.get("UpdaterCurrentDescription") or "")
    current_release_notes = (ui_state.params.get("UpdaterCurrentReleaseNotes") or b"").decode("utf-8", "replace")
    self._version_item.action_item.set_text(current_desc)
    self._version_item.set_description(self._direct_update.metadata_detail or current_release_notes)
    operations = self._direct_update.operations
    automatic = operations.get('automaticDownloads')
    self._auto_updates_toggle.action_item.set_state(automatic is True)
    self._auto_updates_toggle.action_item.set_enabled(self._direct_update.available('preferences'))
    self._download_btn.set_visible(ui_state.is_offroad())
    action = 'download' if self._direct_update.download_available else 'check'
    self._download_btn.action_item.left_button.set_enabled(self._direct_update.available('check'))
    self._download_btn.action_item.right_button.set_enabled(self._direct_update.available('download'))
    updater = (self._direct_update.status or {}).get('updater', {})
    checked = updater.get('lastCheckedAt') or updater.get('lastSuccessAt')
    checked = datetime.datetime.fromisoformat(checked) if checked else None
    download_status = detail or operations.get('reason') or (
      tr('update available') if action == 'download' else tr('up to date, last checked {}').format(time_ago(checked)))
    self._download_btn.action_item.set_value(download_status)
    self._download_btn.set_description('<p>' + html.escape(download_status) + '</p>')
    self._branch_btn.action_item.set_value(self._direct_update.branch)
    self._branch_btn.set_visible(True)
    self._branch_btn.action_item.set_enabled(self._direct_update.available('versions'))
    self._restart_btn.action_item.set_enabled(self._direct_update.available('restart'))

  def _on_download_update(self, action=None):
    self._direct_update.submit(action or self._direct_update.download_action)

  def _on_uninstall(self, action_guard: Callable[[], bool] | None = None):
    if not ui_state.is_offroad():
      return
    def handle_uninstall_confirmation(result: DialogResult):
      if result == DialogResult.CONFIRM and ui_state.is_offroad() and (action_guard is None or action_guard()):
        live_params(ui_state.params).put_bool("DoUninstall", True, block=True)

    dialog = ConfirmDialog(tr("Are you sure you want to uninstall?"), tr("Uninstall"), callback=handle_uninstall_confirmation)
    gui_app.push_widget(dialog)

  def _on_auto_updates_toggle(self, enabled: bool):
    self._direct_update.submit('preferences', automaticDownloads=enabled,
                               expectedAutomaticDownloads=self._direct_update.operations.get('automaticDownloads'))

  def _on_error_log(self):
    error = ui_state.params.get("LastUpdateException") or ""
    if isinstance(error, bytes):
      error = error.decode("utf-8", "replace")
    if error:
      text = error[:4096]
    else:
      try:
        text = Path("/data/error_logs/error.txt").read_text(encoding="utf-8", errors="replace")
      except OSError:
        text = tr("No error log found.")
    gui_app.push_widget(ConfirmDialog(text, tr("OK"), cancel_text="", rich=not bool(error)))

  def _on_select_branch(self, action_guard: Callable[[], bool] | None = None):
    self._options.branch(action_guard or ui_state.is_offroad)
