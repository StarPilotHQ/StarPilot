"""Hand the display and updater service to the signed Ground Control installer."""

import os
import subprocess
from pathlib import Path

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.starpilot.ground_control_trial import trial_updates_allowed

INSTALLER = Path(__file__).resolve().with_name("ground-control-installer")


def available() -> bool:
  return (Path("/AGNOS").exists() and trial_updates_allowed() and INSTALLER.is_file()
          and not INSTALLER.is_symlink() and os.access(INSTALLER, os.X_OK))


def launch() -> None:
  if not available() or not ui_state.is_offroad() or not ui_state.sm.all_checks(["deviceState"]):
    return
  subprocess.Popen([
    "/usr/bin/sudo", "-n", "/usr/bin/systemd-run", "--no-block", "--collect",
    "--unit=ground-control-installer", "--property=Conflicts=comma.service",
    "--property=After=comma.service",
    # Runs after any exit, and "fail" lets a pending shutdown or reboot win. OnSuccess= or OnFailure= would
    # leave the finished unit loaded through comma.service, and the next launch could not reuse its name.
    # Restore the session even after repeated fast installer failures hit the normal service start limit.
    ("--property=ExecStopPost=-/bin/sh -c '/usr/bin/systemctl reset-failed comma.service; "
     + "exec /usr/bin/systemctl --no-block --job-mode=fail start comma.service'"),
    str(INSTALLER),
  ])
