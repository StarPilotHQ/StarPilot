"""Native software request routing for the StarPilot runtime shell."""

from typing import Any

from openpilot.starpilot.ui.software_state import SoftwareAction


def deliver_software(self: Any, request: SoftwareAction, *, shell_mode, destination, clock, software_request, download_label) -> bool:
  from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
  fresh = self.star.adapter.build(shell_mode.SETTINGS, destination.SOFTWARE, now_ns=clock.monotonic_ns()).software
  if request.request not in fresh.available_actions:
    return False
  owner = self._panel_owner(PanelType.SOFTWARE)
  if request.request == software_request.SET_AUTOMATIC_UPDATES:
    if type(request.desired_enabled) is not bool:
      return False
    return owner._direct_update.submit('preferences', automaticDownloads=request.desired_enabled,
                                       expectedAutomaticDownloads=owner._direct_update.operations.get('automaticDownloads'))
  if request.request in (software_request.CHECK_FOR_UPDATES, software_request.DOWNLOAD_UPDATE):
    expected = download_label.DOWNLOAD if request.request == software_request.DOWNLOAD_UPDATE else download_label.CHECK
    owner._update_state()
    action = 'download' if expected == download_label.DOWNLOAD else 'check'
    if fresh.download_label != expected or not owner._direct_update.available(action):
      return False
    owner._on_download_update(action)
  elif request.request in (software_request.FAST_UPDATE, software_request.ROLLBACK):
    owner._update_state()
    owner._confirm_direct_update("rollback" if request.request == software_request.ROLLBACK else "update")
  elif request.request == software_request.OPEN_BRANCH_CHOOSER:
    owner._on_select_branch(self._confirmed_offroad)
  elif request.request == software_request.OPEN_UNINSTALL_CONFIRMATION:
    owner._on_uninstall(self._confirmed_offroad)
  elif request.request == software_request.OPEN_ERROR_LOG:
    owner._on_error_log()
  else:
    return False
  return True

