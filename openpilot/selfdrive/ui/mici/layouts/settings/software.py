from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import EngagedConfirmationButton
from openpilot.selfdrive.ui.mici.widgets.info import InfoLayoutMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle
from openpilot.selfdrive.ui.ui_state import ui_state, live_params
from openpilot.starpilot.ground_control import available as ground_control_available, launch as ground_control_launch
from openpilot.starpilot.ui.brand import DISPLAY_VERSION
from openpilot.system.ui.lib.application import gui_app, MousePos
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.software_options import SoftwareOptions


def _split_description(desc: str) -> tuple[str, str, str, str] | None:
  # UpdaterCurrentDescription/UpdaterNewDescription format: "version / branch / commit / date"
  parts = [p.strip() for p in desc.split(" / ")]
  if len(parts) != 4:
    return None
  version, branch, commit, date = parts
  return version, branch, commit, date


class SoftwareInfoLayoutMici(InfoLayoutMici):
  def __init__(self):
    super().__init__("version", "", "branch", "")

  def _update_state(self):
    super()._update_state()

    desc = _split_description(ui_state.params.get("UpdaterCurrentDescription") or "")
    if desc is not None:
      _, branch, commit, date = desc
      self.subtext1.set_text(f"{DISPLAY_VERSION} ({date})")
      self.subtext2.set_text(f"{branch} ({commit})")
    else:
      self.subtext1.set_text(DISPLAY_VERSION)
      self.subtext2.set_text(ui_state.params.get("GitBranch") or "N/A")


class CheckUpdateButton(BigButton):
  def __init__(self, owner):
    self.owner = owner
    self.disabled_reason = lambda: self.owner.disabled_reason()
    super().__init__('check for updates', '', gui_app.texture('icons_mici/settings/device/update.png', 64, 75))

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    self.owner.submit('check')

  def _update_state(self):
    super()._update_state()
    self.owner.refresh()
    self.set_enabled(self.owner.available('check'))
    self.set_value(self.owner.metadata_detail)


class TargetBranchButton(BigButton):
  def __init__(self, owner):
    super().__init__("target branch", ui_state.params.get("UpdaterTargetBranch") or "",
                     description="Select the software branch to download on the next update check.")
    self.owner = owner
    self.disabled_reason = lambda: self.owner.disabled_reason()
    self.set_click_callback(self._on_click)
    self.set_visible(True)
    self.set_enabled(lambda: ui_state.is_offroad())

  def _update_state(self):
    super()._update_state()

    self.set_enabled(self.owner.available("versions"))
    target = self.owner.branch
    if self.get_value() != target:
      self.set_value(target)

  def _on_click(self):
    SoftwareOptions(self.owner, compact=True).branch()

  def _on_select(self, branch: str):
    self.owner.choose_branch(branch)


class DirectUpdateButton(EngagedConfirmationButton):
  def __init__(self, owner, action):
    self.owner, self.action = owner, action
    self.disabled_reason = lambda: self.owner.disabled_reason()
    title = "restore previous version" if action == "rollback" else "update anyway" if action == "update-anyway" else "update selected branch"
    super().__init__(title, title, gui_app.texture("icons_mici/settings/device/update.png", 64, 75),
                     lambda: owner.submit('install' if action == 'update' and owner.available('install') else action), exit_on_confirm=False)

  def _update_state(self):
    super()._update_state()
    self.owner.refresh()
    self.set_enabled(self.owner.available(self.action))
    self.set_visible(ui_state.is_offroad() and (self.action != "update-anyway" or self.owner.available(self.action)))
    self.set_value('')


class SoftwareActionButton(BigButton):
  def __init__(self, owner, title, callback, enabled, value=lambda: ''):
    self.owner, self.allowed, self.value_source = owner, enabled, value
    self.disabled_reason = lambda: self.owner.disabled_reason()
    super().__init__(title, '')
    self.set_click_callback(callback)

  def _update_state(self):
    super()._update_state()
    self.owner.refresh()
    self.set_enabled(self.allowed())
    self.set_value(self.value_source())


class SoftwarePreferenceToggle(BigToggle):
  def __init__(self, owner, title, key, callback):
    self.owner, self.key = owner, key
    self.disabled_reason = lambda: self.owner.disabled_reason()
    super().__init__(title, toggle_callback=lambda enabled: callback())

  def _update_state(self):
    super()._update_state()
    self.owner.refresh()
    self.set_checked(self.owner.operations.get(self.key) is True)
    self.set_enabled(self.owner.available('preferences'))


class DownloadUpdateButton(SoftwareActionButton):
  VERBS = {'preparing': 'Preparing', 'fetching': 'Downloading', 'submodules': 'Downloading',
           'validating': 'Checking', 'applying': 'Applying', 'agnos': 'Updating',
           'finalizing': 'Preparing', 'rebooting': 'Restarting'}

  def __init__(self, owner):
    self.percent = None
    super().__init__(owner, 'update', lambda: owner.submit('download'),
                     lambda: owner.available('download'), self.status_label)

  def status_label(self):
    progress = self.owner.operations.get('progress') or {}
    stage = progress.get('stage')
    verb = self.VERBS.get(stage)
    percent = progress.get('percent')
    self.percent = percent if verb and isinstance(percent, (int, float)) and not isinstance(percent, bool) and 0 <= percent <= 100 else None
    if verb:
      return f'{verb} {self.percent:.0f}%' if self.percent is not None else verb
    if self.owner.error or stage == 'error' or (self.owner.operations.get('request') or {}).get('state') == 'failed':
      return 'Failed'
    return 'Ready' if self.owner.operations.get('preparedCommit') else ''

  def _draw_content(self, btn_y):
    super()._draw_content(btn_y)
    if self.percent is not None:
      width = self.rect.width - 2 * self.LABEL_HORIZONTAL_PADDING
      bar = rl.Rectangle(self.rect.x + self.LABEL_HORIZONTAL_PADDING, btn_y + self.rect.height - 12, width, 4)
      rl.draw_rectangle_rounded(bar, .5, 4, rl.Color(255, 255, 255, 45))
      if self.percent > 0:
        fill = rl.Rectangle(bar.x, bar.y, width * self.percent / 100, bar.height)
        rl.draw_rectangle_rounded(fill, .5, 4, rl.WHITE)


from openpilot.starpilot.ui.umbra.menu_deck import PagedActions

class SoftwareLayoutMici(PagedActions):
  def __init__(self, update=None):
    super().__init__()

    def uninstall_openpilot_callback():
      live_params(ui_state.params).put_bool("DoUninstall", True, block=True)

    uninstall_openpilot_btn = EngagedConfirmationButton("uninstall openpilot", "uninstall",
                                                        gui_app.texture("icons_mici/settings/device/uninstall.png", 64, 64),
                                                        uninstall_openpilot_callback, exit_on_confirm=False,
                                                        description="Remove openpilot from this device.",
                                                        description_icon=gui_app.texture("icons_mici/setup/factory_reset.png", 64, 64))

    from openpilot.starpilot.ui.software_update import NativeSoftwareUpdate
    direct_update = update if update is not None else NativeSoftwareUpdate(ui_state.is_offroad)
    options = SoftwareOptions(direct_update, compact=True)
    from openpilot.starpilot.ui.umbra.menu_update import UpdateTile,paint_automatic
    single=isinstance(self,PagedActions) and hasattr(self,'add_controls')
    check_update_btn = UpdateTile(direct_update,self) if single else CheckUpdateButton(direct_update)
    automatic = SoftwarePreferenceToggle(direct_update, 'automatic updates', 'automaticDownloads', options.automatic_downloads)
    ground_control = BigButton("Ground Control")
    ground_control.set_visible(ground_control_available)
    ground_control.set_enabled(ui_state.is_offroad)
    ground_control.set_click_callback(ground_control_launch)
    self._scroller.add_widgets([
      *([check_update_btn, automatic, SoftwareInfoLayoutMici()] if single else [SoftwareInfoLayoutMici(), check_update_btn]),
      *([] if single else [DownloadUpdateButton(direct_update)]),
      DirectUpdateButton(direct_update, "update-anyway"),
      DirectUpdateButton(direct_update, "rollback"),
      TargetBranchButton(direct_update),
      *([] if single else [automatic]),
      SoftwareActionButton(direct_update, 'restart device', options.restart, lambda: direct_update.available('restart')),
      ground_control,
      uninstall_openpilot_btn,
    ])
    self.update_tile = check_update_btn if isinstance(check_update_btn, UpdateTile) else None
    if single:
      automatic._render = lambda _: paint_automatic(automatic, _)

  def set_enabled(self,enabled):
    super().set_enabled(enabled)
    tile = getattr(self, 'update_tile', None)
    if enabled is False and tile is not None:
      tile.wait_until = None
      tile.pressed_action = None
