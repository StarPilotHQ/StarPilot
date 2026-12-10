"""Save the sign detector inputs the CPU reader builds from road-camera video, for DLC quantization.

Usage: python tools/dsp/sign_calibration.py VIDEO_DIR OUT_DIR STRIDE SEGMENT [SEGMENT ...]
VIDEO_DIR holds <segment>.hevc copies of fcamera.hevc; each segment writes <segment>.npz with uint8 NHWC detector inputs.
"""
import argparse
from pathlib import Path

import cv2
import numpy as np

from openpilot.starpilot.speed_limits.vision.traffic_signs import TrafficSignModelCore


class Recorder:
  def __init__(self, net, inputs):
    self.net = net
    self.inputs = inputs

  def setInput(self, blob, *args):
    self.inputs.append(np.round(blob[0].transpose(1, 2, 0) * 255).clip(0, 255).astype(np.uint8))
    return self.net.setInput(blob, *args)

  def forward(self, *args):
    return self.net.forward(*args)

  def __getattr__(self, name):
    return getattr(self.net, name)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("video_dir", type=Path)
  parser.add_argument("out_dir", type=Path)
  parser.add_argument("stride", type=int, help="use every STRIDE-th frame")
  parser.add_argument("segments", nargs="+")
  args = parser.parse_args()
  args.out_dir.mkdir(parents=True, exist_ok=True)
  cv2.setNumThreads(1)
  core = TrafficSignModelCore(is_metric=False)
  inputs = []
  core.net.net = Recorder(core.net.net, inputs)
  for segment in args.segments:
    inputs.clear()
    capture = cv2.VideoCapture(str(args.video_dir / f"{segment}.hevc"))
    index = 0
    try:
      while True:
        ok, frame = capture.read()
        if not ok:
          break
        if index % args.stride == 0:
          core.reset()
          core.infer_signs(frame)
        index += 1
    finally:
      capture.release()
    np.savez(args.out_dir / f"{segment}.npz", detector=np.array(inputs, np.uint8))
    print(segment, index, "frames,", len(inputs), "detector inputs", flush=True)


if __name__ == "__main__":
  main()
