"""Hold normal update actions until Ground Control finishes a trial boot."""

import os
import stat


def trial_updates_allowed() -> bool:
  trial_socket = os.environ.get("GROUND_CONTROL_TRIAL_SOCKET")
  if trial_socket is None:
    return True
  marker = os.path.join(os.path.dirname(trial_socket), "complete")
  try:
    status = os.stat(marker, follow_symlinks=False)
  except OSError:
    return False
  return stat.S_ISREG(status.st_mode) and status.st_uid == 0 and status.st_mode & 0o022 == 0
