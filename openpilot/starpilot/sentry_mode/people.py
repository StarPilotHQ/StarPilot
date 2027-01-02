"""Parked-only YOLOX-S person and vehicle detection using the bundled DSP runner."""
from contextlib import contextmanager
import os
import subprocess
import time

import numpy as np

from openpilot.starpilot.vision_dsp import BUNDLED_DIRECTORY, ReplayNet

DIGEST = "f44e385389c2c7ccf532c492bec6b6fd43ac9319665dd40d703b166aa8cd3ac4"
WIDTH, HEIGHT = 640, 384
STRIDES = (8, 16, 32)
PERSON, VEHICLES = [0], [1, 2, 3, 4]  # Car, motorcycle, bus, truck. Lights, hydrants and stop signs follow.
OUTPUTS = {f"{name}_s{s}": ((HEIGHT // s) * (WIDTH // s), channels)
           for s in STRIDES for name, channels in (("reg", 4), ("obj", 1), ("cls", 8))}


@contextmanager
def person_net():
  runner = BUNDLED_DIRECTORY / "vision_runner"
  env = dict(os.environ, LD_LIBRARY_PATH=str(BUNDLED_DIRECTORY), ADSP_LIBRARY_PATH=f"{BUNDLED_DIRECTORY};/;/dsp/cdsp")
  listener = subprocess.Popen([runner, "--listener"], env=env, cwd=BUNDLED_DIRECTORY, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
  try:
    time.sleep(0.3)
    net = ReplayNet(runner, BUNDLED_DIRECTORY / "sentry.dlc", DIGEST, (1, 12, HEIGHT // 2, WIDTH // 2), OUTPUTS, env=env)
    try:
      yield net
    finally:
      net.close()
  finally:
    listener.terminate()
    try:
      listener.wait(timeout=1)
    except subprocess.TimeoutExpired:
      listener.kill()
      listener.wait()


def detect_people(net, y, uv, *, vehicles=False, person_score=35, vehicle_score=70):
  import cv2
  h, w = y.shape
  scale = min(WIDTH / w, HEIGHT / h)
  width, height = round(w * scale / 2) * 2, round(h * scale / 2) * 2
  small = cv2.resize(y, (width, height), interpolation=cv2.INTER_AREA)
  chroma = cv2.resize(uv, (width // 2, height // 2), interpolation=cv2.INTER_AREA)
  image = np.full((HEIGHT, WIDTH, 3), 114, np.uint8)
  image[:height, :width] = cv2.cvtColorTwoPlane(small, chroma, cv2.COLOR_YUV2BGR_NV12)
  # The model takes the four interleaved BGR subimages, padded on the right and bottom.
  packed = np.concatenate([image[::2, ::2], image[1::2, ::2], image[::2, 1::2], image[1::2, 1::2]], axis=2).astype(np.float32)
  net.setInput(packed.transpose(2, 0, 1)[None])
  heads = net.forward(list(OUTPUTS))
  cars = decode(heads, width, height, VEHICLES, vehicle_score) if vehicles else []
  return decode(heads, width, height, PERSON, person_score), cars, small


def decode(heads, width, height, classes=PERSON, score=35):
  import cv2
  boxes, scores = [], []
  for stride, reg, obj, logits in zip(STRIDES, heads[::3], heads[1::3], heads[2::3], strict=True):
    best = logits.argmax(axis=1)
    found = 1 / ((1 + np.exp(-obj[:, 0])) * (1 + np.exp(-logits.max(axis=1))))
    ids = np.flatnonzero((found >= score / 100) & np.isin(best, classes))
    if not len(ids):
      continue
    row, col = np.divmod(ids, WIDTH // stride)
    x, y = (col + reg[ids, 0]) * stride, (row + reg[ids, 1]) * stride
    w, h = np.exp(reg[ids, 2:4]).T * stride
    x1, x2 = np.clip(np.array([x - w / 2, x + w / 2]) / width, 0, 1)
    y1, y2 = np.clip(np.array([y - h / 2, y + h / 2]) / height, 0, 1)
    valid = (x2 > x1) & (y2 - y1 >= 0.08)
    boxes.extend(np.stack((x1, y1, x2 - x1, y2 - y1), axis=1)[valid].tolist())
    scores.extend(found[ids[valid]].tolist())
  if not boxes:
    return []
  keep = cv2.dnn.NMSBoxes(boxes, scores, 0., 0.45)
  return [tuple(boxes[i]) for i in np.asarray(keep).flatten()[:16]]
