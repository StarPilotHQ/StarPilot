import ipaddress
import json
import os
import tempfile

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

PORT = 5601
MODEL_MAX = 64


def announce_path() -> str:
  """What the phone last said it runs, for the display detector's logs. A small file in RAM, never read by driving code."""
  env = os.environ.get("STARPILOT_PHONE_ANNOUNCE_PATH")
  if env:
    return env
  root = "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
  return os.path.join(root, f"starpilot_phone_offload{os.environ.get('OPENPILOT_PREFIX', '')}.json")


def read_announce(path: str | None = None) -> dict:
  try:
    with open(path or announce_path()) as f:
      body = json.load(f)
    return body if isinstance(body, dict) else {}
  except (OSError, ValueError):
    return {}


def _model(value):
  if not isinstance(value, str):
    return None
  value = value.strip()[:MODEL_MAX]
  return value if value and value.isprintable() else None


def _address(value):
  host, sep, port = str(value).strip().partition(":")
  try:
    ip = ipaddress.IPv4Address(host)
    number = int(port) if sep else PORT
  except ValueError:
    raise ValueError("Phone address is invalid") from None
  if not (ip.is_private or ip.is_link_local) or ip.is_loopback or ip.is_unspecified or not 0 < number <= 65535:
    raise ValueError("Phone address must be on the local network")
  return f"{ip}:{number}"


class PhoneOffloadSettings:
  def __init__(self, params=None, announce=None):
    self._params = params
    self._announce = announce
    self.road_mask = None
    self.model = None

  def _remember(self, enabled, road, model):
    path = self._announce or announce_path()
    try:
      tmp = f"{path}.{os.getpid()}.tmp"
      with open(tmp, "w") as f:
        json.dump({"enabled": enabled, "roadMask": road, "model": model}, f)
      os.replace(tmp, path)
    except OSError:
      pass

  @property
  def params(self):
    if self._params is None:
      self._params = Params()
    return self._params

  def apply(self, payload, peer):
    if not isinstance(payload, dict) or type(payload.get("enabled")) is not bool:
      raise ValueError("Detector offload needs enabled true or false")
    road = payload.get("roadMask")
    road = road if type(road) is bool else None
    self.road_mask = road
    model = self.model = _model(payload.get("model"))
    params = self.params
    if not payload["enabled"]:
      cloudlog.info(f"phone offload announce: enabled False roadMask {road} model {model}")
      self._remember(False, road, model)
      if params.get_bool("PhoneOffload"):
        params.put_bool("PhoneOffload", False)
      return {"enabled": False, "host": (params.get("PhoneOffloadHost") or "").strip()}
    given = payload.get("host")
    source = "app" if given else "peer"
    host = _address(given if given else peer)
    if (params.get("PhoneOffloadHost") or "").strip() != host:
      params.put("PhoneOffloadHost", host)
    if not params.get_bool("PhoneOffload"):
      params.put_bool("PhoneOffload", True)
    cloudlog.info(f"phone offload announce: enabled True host {host} roadMask {road} model {model}")
    self._remember(True, road, model)
    out = {"enabled": True, "host": host, "source": source}
    if road is not None:
      out["roadMask"] = road
    if model is not None:
      out["model"] = model
    return out
