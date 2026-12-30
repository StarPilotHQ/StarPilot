"""Release-owned admission checks. Never trust a catalog's description of its scope."""
from pathlib import Path
import re
import time

PROTECTED = (
  "openpilot/selfdrive/monitoring/", "openpilot/selfdrive/modeld/dmonitoring", "openpilot/selfdrive/selfdrived/",
  "openpilot/system/camerad/", "openpilot/system/loggerd/", "openpilot/system/athena/", "openpilot/system/hardware/",
  "openpilot/system/manager/process", "openpilot/system/manager/helpers", "openpilot/system/manager/build",
  "openpilot/starpilot/aol/dm.", "openpilot/starpilot/ui/onroad_dm", "openpilot/starpilot/connect/",
  "openpilot/common/api.", "openpilot/common/basedir.", "openpilot/cereal/services.", "openpilot/cereal/messaging/",
  "openpilot/starpilot/models/zerog_models.", "openpilot/starpilot/models/manager.", "openpilot/starpilot/galaxy/auth",
)
RESERVED = re.compile(rb"driverMonitoring|driverStateV2|dmonitoring|driver_monitor|DriverStatus|faceDetected|awarenessStatus|" +
                      rb"ConnectProvider|STARPILOT_CLOUD|STARPILOT_ZEROG|[.]cloud-provider|/starpilot/connect|" +
                      rb"AthenadUploadQueue|networkMetered|AlwaysOnDM|DriverCamera|MonitoringMode|DriverDistracted", re.I)
SCOPES = ("openpilot/selfdrive/controls/", "openpilot/selfdrive/car/", "openpilot/selfdrive/modeld/",
          "openpilot/starpilot/car/", "openpilot/starpilot/aol/", "openpilot/starpilot/flm/",
          "openpilot/starpilot/navigation/", "opendbc_repo/opendbc/car/", "opendbc_repo/opendbc/safety/", "panda/")
RESTRICTED = "This package changes a protected StarPilot component."
CONNECTION = "Connect to unmetered Wi-Fi or Ethernet and try again."


def protected(path):
  return path.startswith(PROTECTED) or path.endswith(("/driver_state.py", "/cabin_camera_dialog.py", "/dmonitoringmodeld.py"))


def review(path, original, proposed):
  if protected(path):
    raise ValueError(RESTRICTED)
  if path.endswith((".png", ".jpg", ".jpeg", ".wav")) or original == proposed:
    return
  # Require the same protected references, including their enclosing lines.
  def references(data):
    return [line for line in data.splitlines() if RESERVED.search(line)] if data and RESERVED.search(data) else []
  if references(original) != references(proposed):
    raise ValueError(RESTRICTED)


def isolated(item):
  port = item.get("port", {})
  if not port:
    return False
  ext = port.get("extension", {})
  if port.get("firmware") or port.get("safetyMode") or "driving" in ext.get("access", ()):
    return True
  if (port.get("platforms") and not port.get("dashcam") and not port.get("radar") and not port.get("system")):
    return True
  from openpilot.starpilot.software.zerog_extensions import BINDINGS
  for key in (*port.get("targets", {}), *ext.get("bindings", {}), *(p for paths in ext.get("aliases", {}).values() for p in paths)):
    name = BINDINGS.get(key, key).partition(":")[0].replace(".", "/") + ".py"
    if name.startswith(("opendbc/", *SCOPES)):
      return True
  return any(f["path"].startswith(SCOPES) and not (port.get("dashcam") and "/car/" in f["path"] and
             f["path"].endswith(("/values.py", "/interface.py", "/carstate.py", "/fingerprints.py", "/__init__.py")))
             for f in item.get("files", ()))


def required(item):
  if item.get("kind") == "Source":
    return None
  return "konik" if isolated(item) else item.get("requiredProvider")


def unmetered(device, *, allow_cellular=False):
  if getattr(device, "networkMetered", True) is not False:
    return False
  kind = str(getattr(device, "networkType", ""))
  return kind in ("wifi", "ethernet") or (allow_cellular and kind in ("cell2G", "cell3G", "cell4G", "cell5G"))


class Connection:
  """Subscribe on first transfer only. Invalidate the last observation after three seconds."""
  def __init__(self, *, allow_cellular=False):
    self.allow_cellular = allow_cellular
    self.device = Path("/AGNOS").exists()
    self.sock = None
    self.until = 0.

  def allowed(self):
    if not self.device:
      return True
    try:
      from openpilot.cereal import messaging
      if self.sock is None:
        self.sock = messaging.sub_sock("deviceState", conflate=True, timeout=1600)
        msg = messaging.recv_one(self.sock)
      else:
        msg = messaging.recv_one_or_none(self.sock)
      now = time.monotonic()
      if msg is not None:
        stamp = msg.logMonoTime / 1e9
        self.until = stamp + 3 if msg.valid and stamp <= now and unmetered(msg.deviceState, allow_cellular=self.allow_cellular) else 0.
      return now < self.until
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError, TypeError):
      return False


def transfer_guard():
  import threading
  state = threading.local()

  def blocked():
    if not hasattr(state, "connection"):
      state.connection = Connection()
    return not state.connection.allowed()
  return blocked
