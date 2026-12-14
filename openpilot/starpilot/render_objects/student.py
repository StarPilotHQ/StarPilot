"""Display-only NV12 student encoder, packed head and matching camera regions."""
from functools import lru_cache
import numpy as np
from openpilot.starpilot.render_objects import detect
from openpilot.starpilot.render_objects.classes import CLASSES, TRAFFIC_LIGHT
from openpilot.starpilot.render_objects.detect import cv2

WIDTH, HEIGHT = 640, 384
INPUT = (1, 6, HEIGHT // 2, WIDTH // 2)
OUTPUT = (1, 5040, 16)
RED, GREEN = 10, 11  # light_red, light_green after pole, street_light, traffic_sign, construction


def encode(y, uv, dst):
  if cv2 is None:
    raise RuntimeError("student input requires OpenCV")
  h, w = y.shape
  scale = min(WIDTH / w, HEIGHT / h)
  width = max(2, round(w * scale) // 2 * 2)
  height = max(2, round(h * scale) // 2 * 2)
  lb = detect.Letterbox(width, height, width/w, height/h)
  prepare(y, uv, dst, lb, cv2)
  return lb


def decode(packed, lb, frame_h):
  if packed.shape != OUTPUT or packed.dtype != np.float32:
    raise ValueError("unexpected packed head")
  logits = packed[0, :, :12]
  threshold = np.log(detect.SCORE / (1 - detect.SCORE))
  # Keep the same argmax tie and nonfinite handling, on only plausible rows.
  if cv2 is not None and packed.flags.c_contiguous:
    peaks = cv2.reduce(logits, 1, cv2.REDUCE_MAX).ravel()
    candidates = np.flatnonzero(peaks >= threshold)
    if not candidates.size:
      return []
    logits = logits[candidates]
  else:
    candidates = np.arange(len(logits))
  best = logits.argmax(1)
  top = logits[np.arange(len(best)), best]
  # Signal classes merge before NMS and keep their colour on the box.
  lamps = np.where(best == RED, 1, np.where(best == GREEN, 2, 0)).astype(np.int8)
  best[lamps > 0] = TRAFFIC_LIGHT
  keep = np.isfinite(top) & (top >= threshold) & (best < len(CLASSES))
  if not keep.any():
    return []
  # Only expand distances for qualifying candidates.
  ids = candidates[keep]
  pts = detect.priors(WIDTH, HEIGHT)[ids]
  dist = packed[0, ids, 12:] * strides()[0, ids]
  return detect._boxes(best[keep], top[keep], slice(None), pts, dist, lb, frame_h, lamps[keep])


@lru_cache(maxsize=1)
def strides():
 s=np.repeat(np.array([8,16,32],np.float32),[3840,960,240])[None,:,None]
 s.flags.writeable=False
 return s

def prepare(y,uv,dst,lb,cv):
 h,w=y.shape
 H,W=lb.height,lb.width
 if y.dtype!=np.uint8 or uv.dtype!=np.uint8 or h%2 or w%2 or uv.shape!=(h//2,w//2,2):raise ValueError('NV12 frame')
 if dst.shape!=(1,6,192,320) or dst.dtype!=np.uint8 or not dst.flags.c_contiguous:raise ValueError('packed input')
 if not (0<H<=384 and 0<W<=640 and H%2==0 and W%2==0):raise ValueError('letterbox')
 z=dst[0]
 for half,pad in ((z[:4],114),(z[4:],128)):
  half[:,H//2:,:]=pad
  half[:,:H//2,W//2:]=pad
 yout=cv.resize(y,(W,H),interpolation=cv.INTER_AREA)
 z[:4,:H//2,:W//2].reshape(2,2,H//2,W//2)[:]=yout.reshape(H//2,2,W//2,2).transpose(1,3,0,2)
 z[4:,:H//2,:W//2]=cv.resize(uv,(W//2,H//2),interpolation=cv.INTER_AREA).transpose(2,0,1)


class Regions:
  def __init__(self, packed, lb):
    if packed.shape != (1,6,192,320) or packed.dtype != np.uint8 or not packed.flags.c_contiguous:
      raise ValueError("student input")
    if not (0 < lb.width <= 640 and 0 < lb.height <= 384 and not (lb.width | lb.height) & 1):
      raise ValueError("letterbox")
    self.pixels, self.lb = packed[0], lb
    self.previous = None

  def __getitem__(self, key):
    batch, channels, rows, cols = key
    if batch != 0 or channels != slice(None) or rows.step is not None or cols.step is not None:
      raise ValueError("region layout")
    x,y,r,b = cols.start, rows.start, cols.stop, rows.stop
    if not (0 <= x < r <= self.lb.width and 0 <= y < b <= self.lb.height):
      raise ValueError("outside image")
    if self.previous == key:
      return self.patch
    top,left = y//2,x//2
    planes = self.pixels[:,top:(b+1)//2,left:(r+1)//2]
    _,h,w = planes.shape
    luma = planes[:4].reshape(2,2,h,w).transpose(2,0,3,1).reshape(2*h,2*w)
    chroma = np.ascontiguousarray(planes[4:].transpose(1,2,0))
    pic = cv2.cvtColorTwoPlane(luma,chroma,cv2.COLOR_YUV2BGR_NV12)
    self.patch = pic[y%2:b-2*top,x%2:r-2*left].transpose(2,0,1)
    self.previous = key
    return self.patch
