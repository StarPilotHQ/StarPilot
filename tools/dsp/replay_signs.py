"""Compare CPU and DSP sign decisions on a time-ordered sequence of saved road frames."""

import argparse
import hashlib
import json
import resource
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter, process_time

import cv2

from openpilot.starpilot.speed_limits.vision.traffic_signs import TrafficSignModelCore
from replay_net import ReplayNet


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("manifest", type=Path)
  parser.add_argument("output", type=Path)
  parser.add_argument("frames", type=Path, nargs="+", help="images from one segment in sampling order")
  parser.add_argument("--interval", type=float, default=1.0, help="seconds between samples")
  parser.add_argument("--cpu-identity", action="store_true", help="isolate the DSP detector and numeric classifier")
  args = parser.parse_args()
  if args.interval <= 0:
    parser.error("Sample interval must be positive")
  root = args.manifest.resolve().parent
  models = json.loads(args.manifest.read_text())
  cv2.setNumThreads(1)
  cpu = TrafficSignModelCore(is_metric=False)
  dsp = TrafficSignModelCore(is_metric=False)
  decoder = root / models["decoder"]["file"]
  if hashlib.sha256(decoder.read_bytes()).hexdigest() != models["decoder"]["digest"]:
    raise ValueError("Unexpected detector decoder digest")
  children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
  with ExitStack() as stack:
    def worker(key, decoder_net=None):
      model = models[key]
      net = ReplayNet(root / "vision_runner", root / model["dlc"], model["digest"],
                      model["image"], model["outputs"], decoder=decoder_net)
      stack.callback(net.close)
      return net

    dsp.net.net = worker("detector", cv2.dnn.readNetFromONNX(str(decoder)))
    dsp.classifier_net = worker("classifier")
    if not args.cpu_identity:
      dsp._speed_face_filter.net = dsp._stop_face_filter.net = worker("identity")
    rows = []
    for index, path in enumerate(args.frames):
      if Path("/data/params/d/IsOffroad").read_bytes() != b"1":
        raise RuntimeError("Device went onroad")
      frame = cv2.imread(str(path))
      if frame is None:
        raise ValueError(f"Could not decode {path}")
      row = {"frame": str(path)}
      for backend, core in (("cpu", cpu), ("dsp", dsp)):
        start = perf_counter()
        host_start = process_time()
        observation = core.observe(frame, now=1 + index * args.interval)
        host_cpu = process_time() - host_start
        elapsed = perf_counter() - start
        row[backend] = {"observation": observation, "stop_boxes": [s.bbox for s in core.stop_detections],
                        "verifier": core._stop_face_filter.last_rows, "elapsed_ms": 1000 * elapsed, "host_cpu_ms": 1000 * host_cpu}
      rows.append(row)
  children_after = resource.getrusage(resource.RUSAGE_CHILDREN)
  worker_ms = 1000 * (children_after.ru_utime + children_after.ru_stime - children_before.ru_utime - children_before.ru_stime)
  host_ms = sum(r["dsp"]["host_cpu_ms"] for r in rows)
  baseline_ms = sum(r["cpu"]["host_cpu_ms"] for r in rows)
  print(f"{len(rows)} frames, OpenCV CPU {baseline_ms:.1f} ms, DSP host CPU {host_ms:.1f} ms, DSP worker CPU {worker_ms:.1f} ms")
  with args.output.open("x") as stream:
    json.dump(rows, stream, default=float)


if __name__ == "__main__":
  main()
