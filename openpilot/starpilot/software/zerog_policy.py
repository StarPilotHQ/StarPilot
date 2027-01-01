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
RESTRICTED = "This package changes a protected StarPilot component."
CONNECTION = "Use Wi-Fi, Ethernet, a personal SIM or phone tethering on your comma to download ZeroG models."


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


# Classify authority changes while staging the verified payload, never on the driving loop.
VEHICLE_CODE = ("opendbc_repo/opendbc/car/", "openpilot/starpilot/car/", "openpilot/selfdrive/car/",
                "openpilot/starpilot/lateral/", "openpilot/starpilot/longitudinal/", "openpilot/selfdrive/controls/")
LIMIT_PATHS = (*VEHICLE_CODE, ".zerog-hooks/", ".zerog-extensions/")
LIMIT_NAME = re.compile(
  r"(?:[a-z0-9]+_)*(?:(?P<accel>(?:max|min)_(?:(?:lat(?:eral)?|long(?:itudinal)?)_)?accel|accel_(?:max|min)|accel_limits)|" +
  r"(?P<torque>steer_max|(?:steer_)?torque_max|max_(?:steer|steer_torque|torque))|" +
  r"steer_(?:delta_up|delta_down|driver_.*)|(?:steer_)?torque_min|min_torque|(?:steering|torque)_limits)(?:_.*)?$", re.I)
LIMIT_FUNCTIONS = {"get_pid_accel_limits", "apply_driver_steer_torque_limits", "apply_meas_steer_torque_limits"}
# Provider policy only. Vehicle command limits are set separately.
ACCEL_BOUND = 4.0  # m/s², either direction on either axis


# LongitudinalLimits stores raw CAN values. These are the release signal
# scales and offsets for the modes that use min_accel and max_accel.
CAN_ACCEL = {
  "ford": (.0039, -20), "volvo_eucd": (.04, 0),
  **dict.fromkeys(("tesla", "tesla_hw1", "tesla_raven"), (.04, -15)),
  **dict.fromkeys(("honda", "hyundai", "hyundai_canfd", "rivian"), (.01, 0)),
  **dict.fromkeys(("toyota", "volkswagen_meb", "volkswagen_mqb", "volkswagen_pq"), (.001, 0)),
}


def firmware_changes_limits(path, original, proposed):
  from collections import Counter, defaultdict, deque

  def limits(data):
    code = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', ' ', (data or b"").decode().replace("\\\n", ""), flags=re.S)
    defines = dict(re.findall(r"(?m)^[ \t]*#[ \t]*define[ \t]+(\w+)[ \t]+([^\n]+)", code))
    bounds = defaultdict(deque)

    def record(key, value):
      value = defines.get(value.strip(), value)
      bounds[key].append(re.sub(r"\s+", "", value))

    # Compare the output fields, independently of message lists, RX checks,
    # board initialization and the rest of the safety mode.
    for key, value in re.findall(r"\b(\w+)\s*=(?!=)\s*([^\s,;{}][^,;{}]*)", code):
      if LIMIT_NAME.fullmatch(key) or key in ("max_steer_power", "max_rate_up", "max_rate_down", "max_rt_delta", "max_gas", "min_gas", "max_brake"):
        record(key, value)
    for key, value in defines.items():
      if LIMIT_NAME.fullmatch(key):
        record(key, value)
    for value in re.findall(r"\.max_torque_lookup\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\})", code):
      record("max_torque_lookup", value)
    # Some modes supply maximum torque as the first argument of a limits macro.
    for key, torque in re.findall(r"\bTorqueSteeringLimits\s+(\w+)\s*=\s*\w+\s*\(\s*([^,]+),", code):
      record(key, torque)
    checks = Counter(re.findall(r"\b(steer_(?:torque|angle|curvature)_cmd_checks(?:_vm)?|longitudinal_(?:accel|gas|brake)_checks)\s*\(", code))
    return bounds, checks

  def number(value):
    if value and re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)[fFuUlL]*", value):
      return float(value.rstrip("fFuUlL"))
    return None

  mode = Path(path).stem
  before, old_checks = limits(original)
  after, checks = limits(proposed)
  if old_checks - checks:
    return True
  for key, values in after.items():
    for raw in values:
      old = before[key].popleft() if before[key] else None
      if old == raw:
        continue
      match = LIMIT_NAME.fullmatch(key)
      if key in ("min_gas", "max_gas") and mode == "ford":
        scale, offset = .01, -5
      elif match and match.lastgroup == "accel":
        scale, offset = CAN_ACCEL.get(mode, (1, 0)) if key in ("min_accel", "max_accel") else (1, 0)
      else:
        prior, value = number(old), number(raw)
        if prior is None or value is None or not (value >= prior if key == "min_gas" else 0 < value <= prior):
          return True
        continue
      # Some vehicles select between two literal limits at runtime.
      choices = raw.partition("?")[2].split(":") if "?" in raw else [raw]
      for choice in choices:
        value = number(choice)
        if value is None or not round((-ACCEL_BOUND - offset) / scale) <= value <= round((ACCEL_BOUND - offset) / scale):
          return True
  return any(before.values())


def firmware_source(path):
  return path.endswith((".c", ".h")) and path.startswith(("opendbc_repo/opendbc/safety/", "panda/", *VEHICLE_CODE))


def changes_limits(path, original, proposed):
  if original == proposed:
    return False
  if firmware_source(path):
    return firmware_changes_limits(path, original, proposed)
  if not path.endswith(".py") or not path.startswith(LIMIT_PATHS):
    return False
  import ast

  def number(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
      return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and (value := number(node.operand)) is not None:
      return -value
    return None

  def bound(n):
    return number(n.value if isinstance(n, (ast.Assign, ast.AnnAssign)) else n)

  def bounded_accel(node):
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
      node = node.value
    if isinstance(node, (ast.Tuple, ast.List)):
      return bool(node.elts) and all(bounded_accel(v) for v in node.elts)
    value = number(node)
    return value is not None and abs(value) <= ACCEL_BOUND

  def limit_key(name):
    # CarParams uses camelCase while controller constants use underscores.
    key = re.sub(r"([a-z])([A-Z])", r"\1_\2", name)
    return key if LIMIT_NAME.fullmatch(key) else None

  def definitions(data):
    for node in ast.walk(ast.parse(data or b"")):
      if isinstance(node, ast.FunctionDef) and node.name in LIMIT_FUNCTIONS:
        yield node.name, node
      elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
          for t in ast.walk(target):
            if isinstance(t, (ast.Name, ast.Attribute)) and isinstance(t.ctx, ast.Store):
              name = t.id if isinstance(t, ast.Name) else t.attr
              if key := limit_key(name):
                yield key, node
      elif isinstance(node, ast.Call):
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name in LIMIT_FUNCTIONS:
          # Changing the requested torque still passes through the same limiter.
          if name.startswith("apply_") and node.args:
            node.args = node.args[1:]
          yield name, node
        elif name == "setattr" and len(node.args) == 3 and isinstance(node.args[1], ast.Constant):
          field = node.args[1].value
          if isinstance(field, str) and (key := limit_key(field)):
            yield key, node.args[2]
        elif name in ("clip", "_clip") and len(node.args) == 3:
          request, low, high = node.args
          field = getattr(request, "attr", getattr(request, "id", ""))
          if field in ("accel", "accel_cmd", "apply_torque", "apply_steer", "steer_torque", "lat_accel", "lateral_accel"):
            # Compare the bounds, independently of the requested value.
            for side, bound in (("min", low), ("max", high)):
              yield side + "_" + field.removesuffix("_cmd"), bound

  # Compare each bound with its own release value. Never equate raw steering
  # torque units with m/s², or treat a removed or unknown limiter as a reduction.
  previous = {}
  for key, node in definitions(original):
    previous.setdefault(key, []).append(node)
  for key, node in definitions(proposed):
    old = previous[key].pop(0) if previous.get(key) else None
    if old and ast.dump(old) == ast.dump(node):
      continue
    if old is None and isinstance(node, ast.Call) and key in LIMIT_FUNCTIONS and len(node.args) <= 3 and not node.keywords:
      continue
    if key == "get_pid_accel_limits" and isinstance(node, ast.FunctionDef) and len(node.body) == 1:
      result = node.body[0]
      if isinstance(result, ast.Return) and isinstance(result.value, ast.Tuple) and len(result.value.elts) == 2 and bounded_accel(result.value):
        continue
    match = LIMIT_NAME.fullmatch(key)
    if match and match.lastgroup == "accel" and bounded_accel(node):
      continue
    if match and match.lastgroup == "torque" and old:
      before, after = bound(old), bound(node)
      if before is not None and after is not None and 0 <= after <= before:
        continue
    return True
  return any(previous.values())


def isolated(item):
  port = item.get("port", {})
  if not port:
    return False
  if item.get("outputLimits"):
    return True
  from openpilot.starpilot.software.zerog_extensions import BINDINGS
  ext = port.get("extension", {})
  for key in (*port.get("targets", {}), *ext.get("bindings", {}), *(p for paths in ext.get("aliases", {}).values() for p in paths)):
    module, _, method = BINDINGS.get(key, key).partition(":")
    path = ("opendbc_repo/" if module.startswith("opendbc.") else "") + module.replace(".", "/") + ".py"
    if path.startswith(VEHICLE_CODE) and method.partition("@")[0].split(".")[-1] in LIMIT_FUNCTIONS:
      return True
  return False


def required(item):
  if item.get("kind") == "Source":
    return None
  return "konik" if isolated(item) else item.get("requiredProvider")


def unmetered(device):
  return str(getattr(device, "networkType", "")) in ("wifi", "ethernet") and getattr(device, "networkMetered", True) is False


def network_status(device):
  """Return (online, using Prime). Tethering also appears as cellular in deviceState."""
  kind = str(getattr(device, "networkType", ""))
  if kind in ("wifi", "ethernet"):
    return True, False
  if kind not in ("cell2G", "cell3G", "cell4G", "cell5G"):
    return False, False
  from openpilot.common.esim.base import WEBBING_ICCID_PREFIX
  from openpilot.common.hardware import HARDWARE
  from openpilot.starpilot.galaxy.companion import phone_uplink_active
  try:
    sim = HARDWARE.get_sim_info()
    return True, sim["sim_id"].startswith(WEBBING_ICCID_PREFIX) and not phone_uplink_active()
  except (OSError, ValueError, TypeError, KeyError, AttributeError):
    return False, False


class Connection:
  """Subscribe on first transfer only. Invalidate the last observation after three seconds."""
  def __init__(self, *, uploads=False):
    self.uploads = uploads
    self.prime = False
    self.device = Path("/AGNOS").exists()
    self.sock = None
    self.until = 0.

  def allowed(self, *, allow_prime=False):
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
        self.until = 0.
        if msg.valid and 0 <= now - stamp < 3:
          if self.uploads:
            online = unmetered(msg.deviceState)
          else:
            online, self.prime = network_status(msg.deviceState)
          if online:
            self.until = stamp + 3
      return now < self.until and (allow_prime or not self.prime)
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError, TypeError):
      return False


def transfer_guard():
  import threading
  state = threading.local()

  def blocked():
    if not hasattr(state, "connection"):
      state.connection = Connection(uploads=True)
    return not state.connection.allowed()
  return blocked
