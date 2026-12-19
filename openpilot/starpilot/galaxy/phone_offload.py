import ipaddress

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

PORT = 5601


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
  def __init__(self, params=None):
    self._params = params
    self.road_mask = None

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
    params = self.params
    if not payload["enabled"]:
      cloudlog.info(f"phone offload announce: enabled False roadMask {road}")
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
    cloudlog.info(f"phone offload announce: enabled True host {host} roadMask {road}")
    out = {"enabled": True, "host": host, "source": source}
    if road is not None:
      out["roadMask"] = road
    return out
