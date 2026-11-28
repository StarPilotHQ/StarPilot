from openpilot.selfdrive.ui.ui_state import ui_state, live_params


def restart_needed_callback(_=None):
  live_params(ui_state.params).put_bool("OnroadCycleRequested", True)
