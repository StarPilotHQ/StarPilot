"""What the detector is doing, as a few numbers the 3D view prints in a corner."""
from collections import deque
import json
import time

WINDOW_S = 2.0
NAME_MAX = 24


class Telemetry:
  def __init__(self, clock=time.monotonic):
    self.clock = clock
    self.times = deque()
    self.source = "gpu"
    self.why = ""
    self.run_ms = None
    self.rtt_ms = None
    self.lost = 0
    self.replies = 0
    self.model = ""
    self.switch = ""

  def published(self, source: str, run_ms=None) -> None:
    now = self.clock()
    self.source = source
    self.why = ""
    self.times.append(now)
    while self.times and now - self.times[0] > WINDOW_S:
      self.times.popleft()
    if run_ms is not None:
      self.run_ms = run_ms

  def phone(self, health: dict) -> None:
    self.rtt_ms = health.get("phone_rtt_ms")
    self.lost = health.get("phone_lost", 0)
    self.replies = health.get("phone_replies", 0)
    self.switch = str(health.get("phone_reason", ""))

  def set_model(self, receipt_bytes: bytes) -> None:
    try:
      name = str(json.loads(receipt_bytes)["source"])
    except (ValueError, KeyError, TypeError):
      return
    self.model = name.removesuffix(".onnx")[:NAME_MAX]

  def snapshot(self, objects: int = 0) -> dict:
    now = self.clock()
    while self.times and now - self.times[0] > WINDOW_S:
      self.times.popleft()
    fps = (len(self.times) - 1) / (self.times[-1] - self.times[0]) if len(self.times) > 1 and self.times[-1] > self.times[0] else 0.
    out = {"src": self.source, "fps": round(fps, 1), "n": int(objects), "why": self.why[:NAME_MAX]}
    if self.source == "phone":
      out.update(rtt=None if self.rtt_ms is None else round(float(self.rtt_ms), 1), lost=self.lost, rep=self.replies)
    elif self.run_ms is not None:
      out["run"] = round(float(self.run_ms), 1)
    if self.model:
      out["model"] = self.model
    if self.switch:
      out["sw"] = self.switch[:NAME_MAX]
    return out


def clean(raw) -> dict | None:
  """A stats object read from the channel file: only known keys, numbers and short strings."""
  if not isinstance(raw, dict):
    return None
  out = {}
  for key in ("src", "why", "model", "sw"):
    value = raw.get(key)
    if isinstance(value, str):
      out[key] = value[:NAME_MAX]
  for key, high in (("fps", 1000.), ("n", 1000.), ("rtt", 100000.), ("run", 100000.), ("lost", 1e9), ("rep", 1e9)):
    value = raw.get(key)
    if type(value) in (int, float) and 0 <= value <= high and value == value:
      out[key] = value
  if out.get("src") not in ("phone", "gpu"):
    return None
  return out


def lines(stats: dict) -> list[str]:
  where = "Phone" if stats.get("src") == "phone" else "Comma GPU"
  out = [f"Detector: {where}  {stats.get('fps', 0):.0f} fps  {int(stats.get('n', 0))} seen"]
  if stats.get("src") == "phone":
    rtt = stats.get("rtt")
    out.append(f"Round trip {'-' if rtt is None else f'{rtt:.0f}'} ms  replies {int(stats.get('rep', 0))}  lost {int(stats.get('lost', 0))}")
  elif "run" in stats:
    out.append(f"Run {stats['run']:.0f} ms")
  if stats.get("model"):
    out.append(f"Model {stats['model']}")
  if stats.get("sw"):
    out.append(f"Using {where.lower()}: {stats['sw']}")
  if stats.get("why"):
    out.append(f"Paused: {stats['why'].replace('_', ' ')}")
  return out
