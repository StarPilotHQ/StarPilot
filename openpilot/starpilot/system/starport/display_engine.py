"""The display engine's free pipeline as the software car view's compositor, off the CPU and the GPU.

The SDM845's display engine has a second pipeline (CRTC) and a writeback connector the comma's own screen leaves
free. The car view then draws only its UI on the CPU, into Raylib's screen buffer cleared to transparent. The display
engine scales and converts the camera video on its YUV planes, lays the static top shade and that UI over
them, and writes the finished frame back as the NV12 the encoder takes: no pass over the video or the frame on the CPU.

Raylib's software 2D drawing (rcpu) blends premultiplied over all four channels, so the UI drawn over transparent
holds premultiplied color with true coverage, which the planes blend exactly as the CPU would have.
"""

from __future__ import annotations

import ctypes as C
import errno
import fcntl
import json
import math
import importlib.metadata
import mmap
import os
import re
import select
import socket
import struct
import time
import threading
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np

SOCKET_PATH = "/tmp/drmfd.sock"
CARD = "/dev/dri/card0"
WRITEBACK_STATUS = Path("/sys/class/drm/card0-Virtual-1/status")
LOCK_PATH = "/tmp/starpilot_starport_display_engine.lock"
SOFTWARE_RAYLIB_POST = 115
FENCE_TIMEOUT_MS = 100
MAX_VIDEO_BUFFERS = 48  # camerad cycles 18 buffers a stream; room for a stream switch
REFIT_S = 2.0  # the camera's color conversion follows the scene this often
MAX_MISSES = 5  # frames in a row the engine may miss before the car view draws on the CPU
MAX_STAGES = 11  # layers the writeback blends in one commit, the UI included; a twelfth is refused
# Smaller pictures cost about as much to put on a plane as to blend on the CPU, and each layer adds to the commit.
MIN_PLANE_PIXELS = 50_000
IDLE_BUFFER_S = 3.0  # a video buffer no frame came in for this long is let go

_OBJ_CRTC, _OBJ_CONNECTOR, _OBJ_PLANE = 0xcccccccc, 0xc0c0c0c0, 0xeeeeeeee
_CONNECTOR_VIRTUAL = 15
_NONBLOCK, _ALLOW_MODESET = 0x200, 0x400
_ROTATE_0, _REFLECT_X, _REFLECT_Y = 1, 1 << 4, 1 << 5
_BLEND_OPAQUE, _BLEND_PREMULTIPLIED = 1, 2
_ION_HEAP_SYSTEM, _ION_FLAG_CACHED = 25, 1
_ION_IOC_ALLOC, _ION_IOC_FREE, _ION_IOC_SHARE, _ION_IOC_CUSTOM = 0xC0204900, 0xC0044901, 0xC0084904, 0xC0104906
_ION_INV_CACHES = 0xC0184D01
_GEM_CLOSE = 0x40086409


def fourcc(code: str) -> int:
  return sum(ord(c) << (8 * i) for i, c in enumerate(code))


AB24, NV12 = fourcc("AB24"), fourcc("NV12")  # AB24 is R, G, B, A in memory: Raylib's screen buffer order


FAILED_PATH = Path("/tmp/starpilot_starport_display_engine_failed")  # /tmp: cleared by the next boot
RECOVERY_S = 30.0  # after a failure the engine is tried again this long later, doubling with each failure in a row
MAX_RECOVERIES = 4  # tries after 30, 60, 120 and 240 s; the next failure leaves the CPU path on until boot
STABLE_S = 300.0  # an engine that composes this long after its retry starts the count over


def _failure() -> dict | None:
  """The last failure since boot ({"failures", "retry_at" on time.monotonic, or None for never}), or None."""
  try:
    record = json.loads(FAILED_PATH.read_text())
  except FileNotFoundError:
    return None
  except (OSError, ValueError):
    record = None
  if not isinstance(record, dict) or not isinstance(record.get("failures"), int) or \
      not isinstance(record.get("retry_at"), (int, float, type(None))):
    return {"failures": MAX_RECOVERIES + 1, "retry_at": None}  # unreadable: off until boot
  return record


def record_failure(reason: str, now: float) -> float | None:
  """Note a failure at now (time.monotonic) and return when to try again, or None when the engine stays off."""
  previous = _failure()
  failures = 1
  if previous is not None and (previous["retry_at"] is None or now - previous["retry_at"] < STABLE_S):
    failures = previous["failures"] + 1
  retry_at = now + RECOVERY_S * 2 ** (failures - 1) if failures <= MAX_RECOVERIES else None
  try:
    FAILED_PATH.write_text(json.dumps({"reason": reason, "failures": failures, "retry_at": retry_at}))
  except OSError:
    pass
  return retry_at


def recovery_due(now: float) -> bool:
  """The engine has not failed since boot, or its next try is due."""
  record = _failure()
  return record is None or (record["retry_at"] is not None and now >= record["retry_at"])


def gave_up() -> bool:
  """The engine failed MAX_RECOVERIES times in a row: the CPU path until boot."""
  record = _failure()
  return record is not None and record["retry_at"] is None


def available() -> bool:
  """The platform has the display engine, whatever its recent failures. Only what cannot change before reboot: a
  writeback not connected yet, or no DRM master socket yet, is tried again on the backoff."""
  # On by default; STARPORT_DISPLAY_ENGINE=0 keeps the car view on the CPU path.
  if os.environ.get("STARPORT_DISPLAY_ENGINE", "1") != "1" or not WRITEBACK_STATUS.exists():
    return False
  try:
    match = re.search(r"post(\d+)", importlib.metadata.version("comma-deps-raylib"))
  except (OSError, importlib.metadata.PackageNotFoundError):
    return False
  return match is not None and int(match.group(1)) >= SOFTWARE_RAYLIB_POST


# ---- color

def csc_blob(matrix, offsets) -> C.Array:
  """A plane's YUV-to-RGB conversion (SDE csc_v1): rgb = matrix @ (y, u - 128, v - 128) + offsets, in 8-bit units.

  Coefficients are S31.32. Biases are 16-bit two's complement in 10-bit units (0xfe00 is -128), clamps 10-bit."""
  coefficients = [round(float(v) * (1 << 32)) for v in np.asarray(matrix, np.float64).ravel()]
  pre = (0, -512 & 0xffff, -512 & 0xffff)
  post = [max(-511, min(511, round(float(o) * 4))) & 0xffff for o in offsets]
  values = struct.pack("<9q3I3I6I6I", *coefficients, *pre, *post, *(0, 0x3ff) * 3, *(0, 0x3ff) * 3)
  return C.create_string_buffer(values, len(values))


def _rcpu_index(y, u, v, saturation: int) -> np.ndarray:
  """rl.cpu.nv12's curve index per channel for frame pixels (y, u, v): limited range BT.601 with the chroma scaled."""
  u, v = (u - 128) * saturation, (v - 128) * saturation
  luma = 512 + (((y - 16) * 298) >> 8)
  return np.stack([luma + ((409 * v) >> 16), luma - ((100 * u + 208 * v) >> 16), luma + ((516 * u) >> 16)], -1)


def _rcpu_rgb(y, u, v, curve: np.ndarray, saturation: int) -> np.ndarray:
  """What rl.cpu.nv12 draws for frame pixels (y, u, v): each channel's index through curve."""
  return curve[np.clip(_rcpu_index(y, u, v, saturation), 0, len(curve) - 1)].astype(np.float64)


@cache
def _grid() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
  """Every color a frame can hold, coarsely, and the near-neutral ones a road scene is mostly made of, densely."""
  y, u, v = (g.ravel() for g in np.meshgrid(np.arange(16, 236, 6), np.arange(64, 193, 8), np.arange(64, 193, 8), indexing="ij"))
  ny, nu, nv = (g.ravel() for g in np.meshgrid(np.arange(16, 236, 3), np.arange(112, 145, 4), np.arange(112, 145, 4), indexing="ij"))
  return np.concatenate([y, ny]), np.concatenate([u, nu]), np.concatenate([v, nv])


def fit_csc(curve: np.ndarray, saturation: int, samples: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None):
  """(matrix, offsets) of the plane conversion closest to rl.cpu.nv12 with this curve, over samples (y, u, v arrays
  from the frame itself) or every color. Exact for linear curves; for the camera's
  looks, whose gamma no plane conversion can bend, the scene's own colors decide where the line fits best."""
  y, u, v = (np.asarray(a, np.int64) for a in (samples if samples is not None else _grid()))
  if samples is not None:
    gy, gu, gv = _grid()
    y, u, v = np.concatenate([y, gy[::16]]), np.concatenate([u, gu[::16]]), np.concatenate([v, gv[::16]])  # keeps it sane
  lut = np.ascontiguousarray(curve, np.uint8)
  # Colors past black or white clip on the CPU and in the plane's clamp alike; fitting them would bend the rest.
  target = _rcpu_rgb(y, u, v, lut, saturation)
  inside = ((target > 0) & (target < 255)).all(axis=1)
  if inside.sum() < 16:
    inside[:] = True
  y, u, v, target = y[inside], u[inside], v[inside], target[inside]
  design = np.stack([y, u - 128, v - 128, np.ones_like(y)], -1).astype(np.float64)
  solution, *_ = np.linalg.lstsq(design, target, rcond=None)
  return solution[:3].T, solution[3]


def frame_samples(data, stride: int, uv_offset: int, width: int, height: int, count: int = 3000):
  """About count (y, u, v) pixels spread over an NV12 frame."""
  step = max(2, int((width * height / count) ** 0.5)) & ~1
  rows, cols = np.arange(0, height - 1, step), np.arange(0, width - 1, step)
  frame = np.frombuffer(data, np.uint8)
  y = frame[(rows[:, None] * stride + cols[None, :]).ravel()]
  chroma = (uv_offset + (rows[:, None] // 2) * stride + (cols[None, :] & ~1)).ravel()
  return y, frame[chroma], frame[chroma + 1]


# ---- geometry

@dataclass(frozen=True)
class Rect:
  x: float
  y: float
  width: float
  height: float


@dataclass(frozen=True)
class VideoPlacement:
  source: Rect   # frame pixels to fetch
  pixels: Rect   # where they land in the content, in output pixels
  mirror: bool


def video_placement(frame_width: int, frame_height: int, src: Rect, dst: Rect, clip: Rect | None,
                    scale: float, offset_x: float, offset_y: float, target_width: int, target_height: int,
                    clip_pixels: Rect | None = None) -> VideoPlacement | None:
  """The visible part of a frame drawn from src into dst (drawing units), clipped to clip (drawing units), the
  scissor (clip_pixels, target pixels) and the content."""
  if dst.width <= 0 or dst.height <= 0 or scale <= 0 or src.height <= 0 or src.width == 0:
    return None
  bounds = [Rect(-offset_x / scale, -offset_y / scale, target_width / scale, target_height / scale), dst]
  if clip is not None:
    bounds.append(clip)
  x0, y0 = max(r.x for r in bounds), max(r.y for r in bounds)
  x1, y1 = min(r.x + r.width for r in bounds), min(r.y + r.height for r in bounds)
  px0, py0 = max(0, round(offset_x + x0 * scale)), max(0, round(offset_y + y0 * scale))
  px1, py1 = min(target_width, round(offset_x + x1 * scale)), min(target_height, round(offset_y + y1 * scale))
  if clip_pixels is not None:
    px0, py0 = max(px0, int(clip_pixels.x)), max(py0, int(clip_pixels.y))
    px1, py1 = min(px1, int(clip_pixels.x + clip_pixels.width)), min(py1, int(clip_pixels.y + clip_pixels.height))
  if px1 - px0 < 2 or py1 - py0 < 2:
    return None
  lx0, ly0 = (px0 - offset_x) / scale, (py0 - offset_y) / scale
  lx1, ly1 = (px1 - offset_x) / scale, (py1 - offset_y) / scale
  fx0, fx1 = (lx0 - dst.x) / dst.width, (lx1 - dst.x) / dst.width
  fy0, fy1 = (ly0 - dst.y) / dst.height, (ly1 - dst.y) / dst.height
  mirror = src.width < 0
  src_x, src_width = src.x, abs(src.width)  # Raylib flips a negative width in place
  sx0 = src_x + (1.0 - fx1 if mirror else fx0) * src_width
  source = Rect(max(0.0, sx0), max(0.0, src.y + fy0 * src.height),
                min(float(frame_width), (fx1 - fx0) * src_width), min(float(frame_height), (fy1 - fy0) * src.height))
  return VideoPlacement(source, Rect(px0, py0, px1 - px0, py1 - py0), mirror)


def even_source(placement: VideoPlacement, frame_width: int, frame_height: int, right: int, bottom: int,
                left: int = 0, top: int = 0) -> tuple[Rect, Rect]:
  """(source, target) for a placement on an NV12 plane, whose source must start and end on even pixels.

  The source grows outward to even pixels and the target with it at the same scale, so a frame drawn one pixel per
  pixel stays unscaled (the plane would otherwise resample all of it); the few pixels past the clip lie under the UI
  drawn before the video. Where growing would leave the output (left, top, right, bottom), it shrinks instead."""
  source, pixels = placement.source, placement.pixels

  def axis(start: float, length: float, limit: int, at: float, size: float, low: int, high: int, flip: bool) -> tuple[float, float, float, float]:
    ratio = size / length
    first, last = math.floor(start / 2) * 2, min(limit, math.ceil((start + length) / 2) * 2)
    before, after = (start - first) * ratio, (last - start - length) * ratio
    if flip:
      before, after = after, before
    begin, end = round(at - before), round(at + size + after)
    if begin < low or end > high:
      first, last = math.ceil(start / 2) * 2, math.floor((start + length) / 2) * 2
      return float(first), float(max(0, last - first)), float(round(at)), float(round(size))
    return float(first), float(last - first), float(begin), float(end - begin)

  sx, sw, tx, tw = axis(source.x, source.width, frame_width, pixels.x, pixels.width, left, right, placement.mirror)
  sy, sh, ty, th = axis(source.y, source.height, frame_height, pixels.y, pixels.height, top, bottom, False)
  return Rect(sx, sy, sw, sh), Rect(tx, ty, tw, th)


# ---- DRM and ION

class _Mode(C.Structure):
  _fields_ = [("clock", C.c_uint32)] + \
            [(n, C.c_uint16) for n in "hdisplay hsync_start hsync_end htotal hskew vdisplay vsync_start vsync_end vtotal vscan".split()] + \
            [("vrefresh", C.c_uint32), ("flags", C.c_uint32), ("type", C.c_uint32), ("name", C.c_char * 32)]


class _Resources(C.Structure):
  _fields_ = [("count_fbs", C.c_int), ("fbs", C.POINTER(C.c_uint32)), ("count_crtcs", C.c_int), ("crtcs", C.POINTER(C.c_uint32)),
              ("count_connectors", C.c_int), ("connectors", C.POINTER(C.c_uint32)), ("count_encoders", C.c_int),
              ("encoders", C.POINTER(C.c_uint32)), ("min_width", C.c_uint32), ("max_width", C.c_uint32),
              ("min_height", C.c_uint32), ("max_height", C.c_uint32)]


class _Connector(C.Structure):
  _fields_ = [("id", C.c_uint32), ("encoder_id", C.c_uint32), ("type", C.c_uint32), ("type_id", C.c_uint32), ("connection", C.c_int),
              ("mm_width", C.c_uint32), ("mm_height", C.c_uint32), ("subpixel", C.c_int), ("count_modes", C.c_int),
              ("modes", C.POINTER(_Mode)), ("count_props", C.c_int), ("props", C.POINTER(C.c_uint32)),
              ("prop_values", C.POINTER(C.c_uint64)), ("count_encoders", C.c_int), ("encoders", C.POINTER(C.c_uint32))]


class _Encoder(C.Structure):
  _fields_ = [("id", C.c_uint32), ("type", C.c_uint32), ("crtc_id", C.c_uint32), ("possible_crtcs", C.c_uint32), ("possible_clones", C.c_uint32)]


class _PlaneResources(C.Structure):
  _fields_ = [("count_planes", C.c_uint32), ("planes", C.POINTER(C.c_uint32))]


class _Plane(C.Structure):
  _fields_ = [("count_formats", C.c_uint32), ("formats", C.POINTER(C.c_uint32)), ("id", C.c_uint32), ("crtc_id", C.c_uint32),
              ("fb_id", C.c_uint32), ("crtc_x", C.c_uint32), ("crtc_y", C.c_uint32), ("x", C.c_uint32), ("y", C.c_uint32),
              ("possible_crtcs", C.c_uint32), ("gamma_size", C.c_uint32)]


class _ObjectProperties(C.Structure):
  _fields_ = [("count_props", C.c_uint32), ("props", C.POINTER(C.c_uint32)), ("prop_values", C.POINTER(C.c_uint64))]


class _PropertyBlob(C.Structure):
  _fields_ = [("id", C.c_uint32), ("length", C.c_uint32), ("data", C.c_void_p)]


class _Property(C.Structure):
  _fields_ = [("id", C.c_uint32), ("flags", C.c_uint32), ("name", C.c_char * 32)]


def _libdrm():
  lib = C.CDLL("libdrm.so.2", use_errno=True)
  for name, restype in (("drmModeGetResources", _Resources), ("drmModeGetConnector", _Connector), ("drmModeGetEncoder", _Encoder),
                        ("drmModeGetPlaneResources", _PlaneResources), ("drmModeGetPlane", _Plane),
                        ("drmModeObjectGetProperties", _ObjectProperties), ("drmModeGetProperty", _Property),
                        ("drmModeGetPropertyBlob", _PropertyBlob)):
    getattr(lib, name).restype = C.POINTER(restype)
  lib.drmModeAtomicAlloc.restype = C.c_void_p
  lib.drmModeAtomicCommit.argtypes = [C.c_int, C.c_void_p, C.c_uint32, C.c_void_p]
  lib.drmModeAtomicFree.argtypes = [C.c_void_p]
  return lib


class IonBuffer:
  """An ION buffer the display engine and the CPU share. Cached buffers are read by the CPU after the engine writes
  them (invalidate first); uncached ones are written by the CPU and read by the engine."""

  def __init__(self, ion: int, size: int, cached: bool = True):
    self._ion, self.size = ion, size
    alloc = bytearray(struct.pack("QQIIi4x", size, 4096, 1 << _ION_HEAP_SYSTEM, _ION_FLAG_CACHED if cached else 0, 0))
    fcntl.ioctl(ion, _ION_IOC_ALLOC, alloc)
    self._handle = struct.unpack("QQIIi4x", alloc)[4]
    share = bytearray(struct.pack("ii", self._handle, 0))
    fcntl.ioctl(ion, _ION_IOC_SHARE, share)
    self.fd = struct.unpack("ii", share)[1]
    self.map = mmap.mmap(self.fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
    self.address = C.addressof(C.c_char.from_buffer(self.map))

  def array(self, shape) -> np.ndarray:
    if self.map is None:
      raise RuntimeError("Display buffer is closed")
    return np.frombuffer(self.map, np.uint8, int(np.prod(shape))).reshape(shape)

  def invalidate(self) -> None:
    flush = C.create_string_buffer(struct.pack("iiQII", self._handle, self.fd, self.address, 0, self.size), 24)
    fcntl.ioctl(self._ion, _ION_IOC_CUSTOM, bytearray(struct.pack("IIQ", _ION_INV_CACHES, 0, C.addressof(flush))))

  def close(self) -> None:
    if self.map is None:
      return
    self.address = 0
    try:
      self.map.close()
    except BufferError:
      pass  # a view still points into it; the mapping goes with the process
    self.map = None
    os.close(self.fd)
    fcntl.ioctl(self._ion, _ION_IOC_FREE, bytearray(struct.pack("i", self._handle)))


@dataclass(frozen=True)
class Layer:
  plane: int
  framebuffer: int
  source: Rect          # buffer pixels
  target: Rect          # output pixels
  rotation: int = _ROTATE_0
  blend: int = _BLEND_PREMULTIPLIED
  csc: int = 0          # address of a csc_blob, for video planes


def _lock_writeback(fd: int) -> None:
  """Allow a retiring renderer to finish, without waiting indefinitely for a wedged driver."""
  deadline = time.monotonic() + 0.5
  while True:
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      return
    except BlockingIOError as error:
      if time.monotonic() >= deadline:
        raise BlockingIOError(error.errno, "previous renderer still holds the display engine lock") from error
      time.sleep(0.025)


class DisplayEngine:
  """The display engine's free pipeline; commits use magic.py's DRM master, buffers stay on our own fd."""

  def __init__(self, width: int, height: int):
    self.width, self.height = width, height
    self._lib = _libdrm()
    # Keep the GIL for in-memory property appends, release it for the commit and fence.
    append = C.PYFUNCTYPE(C.c_int, C.c_void_p, C.c_uint32, C.c_uint32, C.c_uint64)
    self._add_property = append(("drmModeAtomicAddProperty", self._lib))
    self._closers: list = []
    self._props: dict[tuple[int, str], int] = {}
    self._fence, self._active = -1, False
    self._shown: set[int] = set()
    self.last_error = 0
    self._socket = self._master = self._fd = self._ion = None
    self.video_planes: list[int] = []
    self.rgb_planes: list[int] = []
    self.scalers: list[int] = []
    # An RGB pipe's second rectangle (its own plane id), keyed by the pipe's first. It shows only beside its pipe's
    # first plane in the same commit: alone, or left on after the first goes off, the commit is refused.
    self.second_rects: dict[int, int] = {}
    self._lock = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
      _lock_writeback(self._lock)
      self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
      self._socket.settimeout(2.0)
      self._socket.connect(SOCKET_PATH)
      _, ancillary, _, _ = self._socket.recvmsg(1, socket.CMSG_SPACE(4))
      if not ancillary:
        raise RuntimeError("magic.py sent no display fd")
      self._master = struct.unpack("i", ancillary[0][2][:4])[0]
      self._fd = os.open(CARD, os.O_RDWR | os.O_CLOEXEC)
      magic = C.c_uint()
      if self._lib.drmGetMagic(self._fd, C.byref(magic)) or self._lib.drmAuthMagic(self._master, magic):
        raise RuntimeError("display fd authentication failed")
      for fd in (self._fd, self._master):
        if self._lib.drmSetClientCap(fd, 2, C.c_uint64(1)) or self._lib.drmSetClientCap(fd, 3, C.c_uint64(1)):
          raise RuntimeError("atomic display access unavailable")
      self._discover()
      self._ion = os.open("/dev/ion", os.O_RDWR | os.O_CLOEXEC)
      self.reset()
    except BaseException:
      self.close()
      raise

  def _primary_plane(self, plane: int) -> int | None:
    """The plane whose pipe this one is the second rectangle of, or None for a pipe's first plane."""
    lib, fd = self._lib, self._fd
    props = lib.drmModeObjectGetProperties(fd, plane, _OBJ_PLANE)
    try:
      for i in range(props.contents.count_props):
        prop = lib.drmModeGetProperty(fd, props.contents.props[i])
        try:
          if prop.contents.name != b'capabilities':
            continue
          blob = lib.drmModeGetPropertyBlob(fd, int(props.contents.prop_values[i]))
          if blob:
            try:
              capabilities = C.string_at(blob.contents.data, blob.contents.length)
            finally:
              lib.drmModeFreePropertyBlob(blob)
            for line in capabilities.replace(b'|', b'\n').split(b'\n'):
              name, _, value = line.strip().strip(b'\0').partition(b'=')
              if name == b'primary_smart_plane_id' and value.isdigit():
                return int(value)
            return None
        finally:
          lib.drmModeFreeProperty(prop)
    finally:
      lib.drmModeFreeObjectProperties(props)
    return None

  def _discover(self) -> None:
    lib, fd = self._lib, self._fd
    resources = lib.drmModeGetResources(fd).contents
    crtcs = [resources.crtcs[i] for i in range(resources.count_crtcs)]
    busy, writeback = set(), None
    for i in range(resources.count_connectors):
      connector = lib.drmModeGetConnector(fd, resources.connectors[i]).contents
      if connector.type == _CONNECTOR_VIRTUAL:
        writeback = connector
      elif connector.encoder_id:
        busy.add(lib.drmModeGetEncoder(fd, connector.encoder_id).contents.crtc_id)
    if writeback is None:
      raise RuntimeError("no writeback connector")
    free = [index for index, crtc in enumerate(crtcs) if crtc not in busy]
    if not free:
      raise RuntimeError("no free display pipeline")
    # AGNOS 4.9's writeback check looks up every connected display. Acquire those CRTCs
    # during property parsing, where DRM can back off and retry a lock conflict. The
    # driver's later clone-mode check assumes every lookup succeeded. A null fence
    # pointer adds the CRTC state without requesting a fence or changing its mode.
    self._display_locks = [(crtc, _OBJ_CRTC, "OUT_FENCE_PTR", 0) for crtc in crtcs if crtc in busy]
    self._crtc_index = free[-1]
    self.crtc, self.connector = crtcs[self._crtc_index], writeback.id
    self._mode = self._mode_for(writeback)
    planes = lib.drmModeGetPlaneResources(fd).contents
    seconds = {}
    for i in range(planes.count_planes):
      plane = lib.drmModeGetPlane(fd, planes.planes[i]).contents
      if not plane.possible_crtcs & (1 << self._crtc_index) or plane.crtc_id not in (0, self.crtc) or plane.fb_id:
        continue
      if (primary := self._primary_plane(plane.id)) is not None:
        seconds[primary] = plane.id
        continue
      formats = {plane.formats[j] for j in range(plane.count_formats)}
      if NV12 in formats:
        self.video_planes.append(plane.id)
        if AB24 in formats:
          self.scalers.append(plane.id)
      elif AB24 in formats:
        self.rgb_planes.append(plane.id)
    if not self.video_planes or not self.rgb_planes:
      raise RuntimeError("no free display planes")
    # Only the RGB pipes': a video pipe's second rectangle is refused beside the NV12 video its first plane carries.
    self.second_rects = {primary: second for primary, second in seconds.items() if primary in self.rgb_planes}
    blob = C.c_uint32()
    if lib.drmModeCreatePropertyBlob(fd, C.byref(self._mode), C.sizeof(_Mode), C.byref(blob)):
      raise RuntimeError("display mode unavailable")
    self._mode_blob = blob.value

  def _mode_for(self, connector) -> _Mode:
    modes = [connector.modes[i] for i in range(connector.count_modes)]
    fits = [m for m in modes if m.hdisplay >= self.width and m.vdisplay >= self.height]
    if not fits:
      raise RuntimeError(f"no writeback mode fits {self.width}x{self.height}")
    chosen = min(fits, key=lambda m: (m.hdisplay * m.vdisplay, -m.vrefresh))
    mode = _Mode.from_buffer_copy(chosen)
    mode.hdisplay, mode.vdisplay = self.width, self.height
    mode.name = f"{self.width}x{self.height}".encode()
    return mode

  def buffer(self, size: int, cached: bool = True) -> IonBuffer:
    if self._ion is None:
      raise RuntimeError("display engine closed")
    buffer = IonBuffer(self._ion, (size + 4095) // 4096 * 4096, cached)
    self._closers.append(buffer.close)
    return buffer

  def discard(self, buffer: IonBuffer, framebuffer: int, handle: int) -> None:
    self.release(framebuffer, handle)
    self._closers.remove(buffer.close)
    buffer.close()

  def handle(self, dmabuf: int) -> int:
    handle = C.c_uint32()
    if self._lib.drmPrimeFDToHandle(self._fd, dmabuf, C.byref(handle)):
      raise RuntimeError("display buffer import failed")
    return handle.value

  def release(self, framebuffer: int, handle: int) -> None:
    """Drop a framebuffer, and the buffer's handle unless it is 0 (another framebuffer of the buffer still uses it)."""
    if framebuffer:
      self._lib.drmModeRmFB(self._fd, framebuffer)
    if handle and self._fd is not None:
      fcntl.ioctl(self._fd, _GEM_CLOSE, bytearray(struct.pack("II", handle, 0)))

  def framebuffer(self, handle: int, width: int, height: int, fourcc_code: int, pitches: list[int], offsets: list[int]) -> int:
    words = C.c_uint32 * 4
    framebuffer = C.c_uint32()
    planes = len(pitches)
    if self._lib.drmModeAddFB2(self._fd, width, height, fourcc_code, words(*([handle] * planes + [0] * (4 - planes))),
                               words(*(pitches + [0] * (4 - planes))), words(*(offsets + [0] * (4 - planes))), C.byref(framebuffer), 0):
      raise RuntimeError(f"display framebuffer failed: errno {C.get_errno()}")
    return framebuffer.value

  def _prop(self, obj: int, kind: int, name: str) -> int:
    key = (obj, name)
    if key not in self._props:
      props = self._lib.drmModeObjectGetProperties(self._fd, obj, kind).contents
      for i in range(props.count_props):
        prop = self._lib.drmModeGetProperty(self._fd, props.props[i]).contents
        self._props[(obj, prop.name.decode())] = props.props[i]
    return self._props[key]

  def _commit(self, items, flags: int) -> int:
    request = self._lib.drmModeAtomicAlloc()
    try:
      for obj, kind, name, value in self._display_locks + items:
        result = self._add_property(request, obj, self._prop(obj, kind, name), value)
        if result < 0:
          raise OSError(-result, f"could not add display property {obj}.{name}")
      deadline = time.monotonic() + FENCE_TIMEOUT_MS / 1000
      while True:
        if self._lib.drmModeAtomicCommit(self._master, request, flags, None) == 0:
          return 0
        error = C.get_errno()
        # The last commit is still finishing after its writeback fence signaled, or a signal interrupted this one.
        if error not in (errno.EBUSY, errno.EINTR, errno.EAGAIN) or time.monotonic() > deadline:
          self.last_error = error
          return -error
        time.sleep(0.0005)
    finally:
      self._lib.drmModeAtomicFree(request)

  def _off(self, plane: int) -> list:
    items = [(plane, _OBJ_PLANE, "FB_ID", 0), (plane, _OBJ_PLANE, "CRTC_ID", 0)]
    if plane in self.video_planes:
      items.extend((plane, _OBJ_PLANE, name, 0) for name in ("csc_v1", "h_decimate", "v_decimate"))
    return items

  def _layer(self, layer: Layer, zpos: int) -> list:
    plane, source, target = layer.plane, layer.source, layer.target
    fixed = [round(v * 65536) for v in (source.x, source.y, source.width, source.height)]
    items = [(plane, _OBJ_PLANE, "FB_ID", layer.framebuffer), (plane, _OBJ_PLANE, "CRTC_ID", self.crtc),
             (plane, _OBJ_PLANE, "SRC_X", fixed[0]), (plane, _OBJ_PLANE, "SRC_Y", fixed[1]),
             (plane, _OBJ_PLANE, "SRC_W", fixed[2]), (plane, _OBJ_PLANE, "SRC_H", fixed[3]),
             (plane, _OBJ_PLANE, "CRTC_X", int(target.x)), (plane, _OBJ_PLANE, "CRTC_Y", int(target.y)),
             (plane, _OBJ_PLANE, "CRTC_W", int(target.width)), (plane, _OBJ_PLANE, "CRTC_H", int(target.height)),
             (plane, _OBJ_PLANE, "zpos", zpos), (plane, _OBJ_PLANE, "blend_op", layer.blend),
             (plane, _OBJ_PLANE, "rotation", layer.rotation)]
    if plane in self.video_planes:
      items.append((plane, _OBJ_PLANE, "csc_v1", layer.csc))
      for name, ratio in (("h_decimate", source.width / target.width), ("v_decimate", source.height / target.height)):
        items.append((plane, _OBJ_PLANE, name, max(0, math.ceil(math.log2(ratio / 4)))))
    return items

  def valid(self, layers: list[Layer]) -> bool:
    """Layers one commit can show: within the blend stages, and no second rectangle without its pipe's first plane."""
    shown = {layer.plane for layer in layers}
    return len(layers) <= MAX_STAGES and all(first in shown for first, second in self.second_rects.items() if second in shown)

  def write(self, output: int, layers: list[Layer]) -> bool:
    """Start composing layers, bottom first, into the output framebuffer. wait() for it to finish."""
    if not self.valid(layers):
      self.last_error = errno.EINVAL
      return False
    if not self.wait():
      return False
    items = [(self.connector, _OBJ_CONNECTOR, "CRTC_ID", self.crtc), (self.connector, _OBJ_CONNECTOR, "FB_ID", output),
             (self.connector, _OBJ_CONNECTOR, "DST_X", 0), (self.connector, _OBJ_CONNECTOR, "DST_Y", 0),
             (self.connector, _OBJ_CONNECTOR, "DST_W", self.width), (self.connector, _OBJ_CONNECTOR, "DST_H", self.height)]
    shown = set()
    for zpos, layer in enumerate(layers):
      items += self._layer(layer, zpos)
      shown.add(layer.plane)
    for plane in self._shown - shown:
      items += self._off(plane)
    if not self._active:
      items += [(self.crtc, _OBJ_CRTC, "ACTIVE", 1), (self.crtc, _OBJ_CRTC, "MODE_ID", self._mode_blob)]
      if self._commit(items, _ALLOW_MODESET):
        return False
      self._active, self._shown = True, shown
      return True
    fence = C.c_int32(-1)
    error = self._commit(items + [(self.crtc, _OBJ_CRTC, "OUT_FENCE_PTR", C.addressof(fence))], _NONBLOCK)
    if error == -errno.EINVAL:
      # Something turned the pipeline off (a removed framebuffer it showed, another master): turn it on again.
      items += [(self.crtc, _OBJ_CRTC, "ACTIVE", 1), (self.crtc, _OBJ_CRTC, "MODE_ID", self._mode_blob)]
      error = self._commit(items, _ALLOW_MODESET)
      if not error:
        self._shown = shown
        return True
    if error:
      return False
    self._fence, self._shown = fence.value, shown
    return True

  def ready(self) -> bool:
    if self._fence < 0:
      return True
    poller = select.poll()
    poller.register(self._fence, select.POLLIN)
    return bool(poller.poll(0))

  def wait(self, timeout_ms: int = FENCE_TIMEOUT_MS) -> bool:
    if self._fence < 0:
      return True
    poller = select.poll()
    poller.register(self._fence, select.POLLIN)
    signaled = bool(poller.poll(timeout_ms))
    os.close(self._fence)
    self._fence = -1
    return signaled

  def reset(self) -> None:
    """Turn the pipeline off, including what a renderer that died left on."""
    self.wait()
    seconds = list(self.second_rects.values())
    if seconds and self._active and self._shown.intersection(seconds):
      # Detach active second rectangles before their pipes. The final commit also
      # clears both together if this preliminary commit was refused.
      self._commit([item for plane in seconds for item in self._off(plane)], _ALLOW_MODESET)
    items = [(self.crtc, _OBJ_CRTC, "ACTIVE", 0), (self.crtc, _OBJ_CRTC, "MODE_ID", 0),
             (self.connector, _OBJ_CONNECTOR, "CRTC_ID", 0), (self.connector, _OBJ_CONNECTOR, "FB_ID", 0)]
    for plane in self.video_planes + self.rgb_planes + seconds:
      items += self._off(plane)
    result = self._commit(items, _ALLOW_MODESET)
    if result:
      raise OSError(-result, "could not disable display writeback")
    self._active, self._shown = False, set()

  def close(self) -> None:
    if self._master is not None and self._active:
      try:
        self.reset()
      except (OSError, KeyError):
        pass
    for closer in reversed(self._closers):
      try:
        closer()
      except OSError:
        pass
    self._closers.clear()
    for name in ("_ion", "_fd", "_master"):
      fd = getattr(self, name)
      if fd is not None:
        os.close(fd)
        setattr(self, name, None)
    if self._socket is not None:
      self._socket.close()
      self._socket = None
    if self._lock is not None:
      os.close(self._lock)
      self._lock = None


class VideoBuffers:
  """Framebuffers for the video buffers camerad shares, imported once and kept while they cycle.

  An imported buffer stays allocated while it is registered, so buffers a stream stopped using are let go."""

  def __init__(self, engine: DisplayEngine, clock=time.monotonic):
    self.engine, self.clock = engine, clock
    self._frames: dict[tuple, tuple[int, float]] = {}  # least recently used first

  def framebuffer(self, frame) -> int:
    # The handle names the buffer itself; fd numbers can come back for new buffers after a reconnect.
    handle = self.engine.handle(frame.fd)
    key = (handle, frame.width, frame.height, frame.stride, frame.uv_offset)
    entry = self._frames.pop(key, None)
    framebuffer = entry[0] if entry is not None else \
        self.engine.framebuffer(handle, frame.width, frame.height, NV12, [frame.stride, frame.stride], [0, frame.uv_offset])
    self._frames[key] = (framebuffer, self.clock())
    return framebuffer

  def evict(self, shown: set[int]) -> None:
    """Let go of buffers past the limit or idle, never one on a plane: removing a framebuffer the display engine
    shows turns its plane, and with it the pipeline, off."""
    now = self.clock()
    handles = {key[0] for key, (framebuffer, _) in self._frames.items() if framebuffer in shown}
    for key, (framebuffer, used) in list(self._frames.items()):
      if len(self._frames) <= MAX_VIDEO_BUFFERS and now - used <= IDLE_BUFFER_S:
        break  # least recently used first: the rest are newer
      if framebuffer in shown:
        continue
      del self._frames[key]
      self.engine.release(framebuffer, 0 if key[0] in handles or any(k[0] == key[0] for k in self._frames) else key[0])

  def close(self) -> None:
    for (handle, *_), (framebuffer, _) in self._frames.items():
      self.engine.release(framebuffer, handle)
    self._frames.clear()


class Compositor:
  """One car-view frame at a time: video and shade layers collected while the UI draws, then the UI on top."""

  def __init__(self, engine: DisplayEngine, left: int, top: int, content_width: int, content_height: int,
               margin_color=(6, 6, 15, 255)):
    self.engine = engine
    self.left, self.top, self.content_width, self.content_height = left, top, content_width, content_height
    width, height = engine.width, engine.height
    # The UI layer covers the whole frame: the margins are painted once, the content copied in every frame.
    self._ui = engine.buffer(width * height * 4, cached=False)
    self._ui_fb = engine.framebuffer(engine.handle(self._ui.fd), width, height, AB24, [width * 4], [0])
    ui = self._ui.array((height, width, 4))
    ui[:] = margin_color
    # Raylib keeps its rows bottom first. They are copied as they are and the UI plane shows the layer upside down, so
    # the content sits as far from the bottom of the buffer as it shows from the top of the frame.
    self._ui_content = ui[height - top - content_height:height - top, left:left + content_width]
    self._outputs = []
    for _ in range(2):
      buffer = engine.buffer(width * height * 3 // 2, cached=True)
      self._outputs.append((buffer, engine.framebuffer(engine.handle(buffer.fd), width, height, NV12, [width, width], [0, width * height])))
    self._next = 0
    self._written: IonBuffer | None = None
    self._submitted_video: set[int] = set()
    self._videos = VideoBuffers(engine)
    self._shades: dict[tuple, tuple[int, np.ndarray]] = {}
    self._scratch: dict = {}
    self._retired: list = []
    self._uploaded: dict = {}
    self.promoted: set[str] = set()
    self.pip_targets: dict[str, Rect] = {}
    self.overlays = True
    self.min_pixels = MIN_PLANE_PIXELS
    self.camera_pending = True
    # Each overlay that asked for planes this frame and last and could have had them: its area, the planes it needs
    # (two when it keeps what is under it) and whether its picture needs a scaling plane.
    self._asked: dict[str, tuple[int, int, bool]] = {}
    self._asked_before: dict[str, tuple[int, int, bool]] = {}
    self.layers: list[Layer] = []
    self._blobs: dict[int, C.Array] = {}  # each video plane's conversion, alive until its next commit
    self._conversions: dict[tuple, tuple[float, C.Array]] = {}
    self.last_target: Rect | None = None  # content pixels the last video plane covers, a pixel or two past its clip
    self.failures = 0

  @property
  def frame_bytes(self) -> int:
    return self.engine.width * self.engine.height * 3 // 2

  def begin(self) -> None:
    self.layers = []
    self.promoted.clear()
    self.pip_targets.clear()
    self.camera_pending = True
    self._asked_before, self._asked = self._asked, {}

  @property
  def video_count(self) -> int:
    return sum(1 for layer in self.layers if layer.csc)

  def conversion(self, frame, curve: np.ndarray, saturation: int, now: float, adapt: bool = True) -> C.Array:
    """The plane conversion for frames drawn with curve, refit to the scene every REFIT_S when adapt."""
    key = (id(curve), int(saturation), adapt)
    cached = self._conversions.get(key)
    if cached is None or (adapt and now - cached[0] >= REFIT_S):
      samples = frame_samples(frame.data, frame.stride, frame.uv_offset, frame.width, frame.height) if adapt else None
      cached = (now, csc_blob(*fit_csc(curve, saturation, samples)))
      self._conversions[key] = cached
    return cached[1]

  def video(self, frame, placement: VideoPlacement, csc: C.Array) -> bool:
    """A frame on a video plane under the UI, False when every video plane is taken."""
    used = {layer.plane for layer in self.layers}
    plane = next((p for p in self.engine.video_planes if p not in used), None)
    if plane is None or self.room() < 1:
      return False
    source, target = even_source(placement, frame.width, frame.height, self.engine.width - self.left, self.engine.height - self.top,
                                 -self.left, -self.top)
    if source.width < 2 or source.height < 2:
      return True
    self.last_target = target
    framebuffer = self._videos.framebuffer(frame)
    self.layers.append(Layer(plane, framebuffer, source,
                             Rect(target.x + self.left, target.y + self.top, target.width, target.height),
                             _ROTATE_0 | (_REFLECT_X if placement.mirror else 0), _BLEND_OPAQUE, C.addressof(csc)))
    self._blobs[plane] = csc
    return True

  def shade_picture(self, key, width: int, height: int, draw) -> tuple[int, np.ndarray]:
    """A static premultiplied picture (draw fills a (height, width, 4) array) and its framebuffer, made once per key."""
    cached = self._shades.get(key)
    if cached is None:
      buffer = self.engine.buffer(width * height * 4, cached=False)
      picture = np.zeros((height, width, 4), np.uint8)
      draw(picture)
      buffer.array((height, width, 4))[:] = picture
      cached = (self.engine.framebuffer(self.engine.handle(buffer.fd), width, height, AB24, [width * 4], [0]), picture)
      self._shades[key] = cached
    return cached

  def scratch(self, key, width: int, height: int) -> tuple[int, np.ndarray]:
    """A premultiplied (height, width, 4) picture the CPU fills every frame, and its framebuffer, kept per key."""
    cached = self._scratch.get(key)
    if cached is None or cached[1].shape[:2] != (height, width):
      if cached is not None:
        self._retired.append((cached[2], cached[0], cached[3]))
        del self._scratch[key]
        self._uploaded.pop(key, None)
      buffer = self.engine.buffer(width * height * 4, cached=False)
      handle = self.engine.handle(buffer.fd)
      try:
        fb = self.engine.framebuffer(handle, width, height, AB24, [width * 4], [0])
      except (OSError, RuntimeError):
        self.engine.discard(buffer, 0, handle)
        raise
      cached = (fb, buffer.array((height, width, 4)), buffer, handle)
      self._scratch[key] = cached
    return cached[0], cached[1]

  def room(self) -> int:
    """Layers this frame can still add under the UI."""
    return MAX_STAGES - 1 - len(self.layers)

  def free_graphics(self) -> tuple[list[int], list[int]]:
    """Planes free for pictures: RGB ones (second rectangles of pipes already showing a picture or the UI first, as
    they cost no pipe), and video planes that can scale, one kept back while the camera is still to come."""
    used = {layer.plane for layer in self.layers}
    rgb = [p for p in self.engine.rgb_planes[:-1] if p not in used]
    pictures = {layer.plane for layer in self.layers if not layer.csc} | {self.engine.rgb_planes[-1]}
    rgb = [second for first, second in self.engine.second_rects.items() if first in pictures and second not in used] + rgb
    scalers = [p for p in self.engine.scalers if p not in used]
    if self.camera_pending and scalers:
      scalers.pop()
    room = max(0, self.room())
    return rgb[:room], scalers[:room]

  def capacity(self, rgb: list[int], scalers: list[int]) -> int:
    """Layers this frame can still add on the free planes: no more than the planes, nor than the blend stages left."""
    return min(max(0, self.room()), len(rgb) + len(scalers))

  def _scaling_possible(self) -> bool:
    """A scaling plane no video holds, nor kept back for the camera: smaller pictures on one could give it up."""
    video = {layer.plane for layer in self.layers if layer.csc}
    return len([p for p in self.engine.scalers if p not in video]) > int(self.camera_pending)

  def reserved(self) -> int:
    return len(self.pip_targets) + int(bool(self.pip_targets))

  def _ranked_reserve(self, key: str, area: int) -> tuple[int, int]:
    """Layers (each a plane and a blend stage) and scaling planes held for bigger pictures that asked last frame and are
    still to come: they save the CPU more blending, so a smaller one drawn before them does not take what they need."""
    bigger = [(need, scaled) for other, (size, need, scaled) in self._asked_before.items()
              if size > area and other != key and other not in self._asked and other not in self.promoted and
              other not in self.pip_targets]
    return sum(need for need, _ in bigger), sum(1 for _, scaled in bigger if scaled)

  def overlay(self, key: str, picture: np.ndarray, target: Rect, under: np.ndarray, *, immutable=False, opaque=False,
              backdrop: Rect | None = None) -> bool:
    import cv2
    if not self.overlays or key in self.promoted:
      return False
    h, w = picture.shape[:2]
    scaled = (w, h) != (target.width, target.height)
    area = int(target.width * target.height)
    if area < self.min_pixels and key not in self.pip_targets:
      return False
    if scaled and not self._scaling_possible():
      return False  # never on a plane this frame: it holds none back from the others
    preserve = not opaque and bool(under.view(np.uint32).any())
    need = 2 if preserve else 1
    self._asked[key] = (area, need, scaled)
    rgb, scalers = self.free_graphics()
    available = rgb + scalers
    if (scaled and not scalers) or len(available) < need:
      return False
    plane = scalers[0] if scaled else available[0]
    available.remove(plane)
    # What is left once this picture (and what is under it) has its planes must still cover the bigger pictures to come
    # (planes, blend stages, scaling planes) and the blind-spot bubbles.
    taken = {plane, *available[:need - 1]}
    layers_held, scalers_held = self._ranked_reserve(key, area)
    layers_held += 0 if key in self.pip_targets else self.reserved()
    if min(self.room(), len(rgb) + len(scalers)) - need < layers_held or len(set(scalers) - taken) < scalers_held:
      return False
    dest = replace(target, x=target.x + self.left, y=target.y + self.top)
    layers = []
    try:
      if preserve:
        height, width = under.shape[:2]
        fb, prior = self.scratch(('under', key), width, height)
        cv2.flip(under, 0, dst=prior)
        area = backdrop or target
        behind = Rect(area.x + self.left, area.y + self.top, width, height)
        layers.append(Layer(available[0], fb, Rect(0, 0, width, height), behind))
      fb, pixels = self.scratch(key, w, h)
      if not immutable or self._uploaded.get(key) is not picture:
        pixels[:] = picture
        self._uploaded[key] = picture if immutable else None
    except (OSError, RuntimeError, ValueError):
      return False
    layers.append(Layer(plane, fb, Rect(0, 0, w, h), dest))
    if not self.engine.valid([*self.layers, *layers, Layer(self.engine.rgb_planes[-1], self._ui_fb, dest, dest)]):
      return False
    self.layers.extend(layers)
    self.promoted.add(key)
    if preserve or opaque:
      under[:] = 0
    return True

  def shade(self, framebuffer: int, source: Rect, pixels: Rect) -> bool:
    """A premultiplied picture (part of a shade, a layer of the UI) as a plane over the video and under the UI,
    False when no plane is left for it."""
    rgb, _ = self.free_graphics()
    if not rgb:
      return False
    self.layers.append(Layer(rgb[0], framebuffer, source,
                             Rect(pixels.x + self.left, pixels.y + self.top, pixels.width, pixels.height)))
    return True

  def compose(self, screen: np.ndarray) -> bool:
    """Copy the UI (Raylib's screen buffer, bottom row first) into its layer and start the frame."""
    np.copyto(self._ui_content, screen)
    ui = Layer(self.engine.rgb_planes[-1], self._ui_fb, Rect(0, 0, self.engine.width, self.engine.height),
               Rect(0, 0, self.engine.width, self.engine.height), _ROTATE_0 | _REFLECT_Y)
    ok = self._write(self.layers, ui)
    if not ok and self.promoted:
      self.overlays = False
    return ok

  def _write(self, layers: list[Layer], ui: Layer) -> bool:
    buffer, output = self._outputs[self._next]
    if not self.engine.write(output, [*layers, ui]):
      self.failures += 1
      return False
    self._written = buffer
    self._submitted_video = {layer.framebuffer for layer in layers if layer.csc}
    self._next ^= 1
    return True

  def close(self) -> None:
    # Removing a framebuffer while it is still scanned out can disable its plane.
    self.engine.reset()
    self._videos.close()

  def finish(self) -> memoryview | None:
    """The finished NV12 frame, or None when the engine did not finish it."""
    buffer, self._written = self._written, None
    if buffer is None or not self.engine.wait():
      self.failures += buffer is not None
      return None
    if buffer.map is None:
      return None
    # The previous frame can still be on a plane until the new writeback fence signals.
    self._videos.evict(self._submitted_video)
    if self._retired:
      shown = {layer.framebuffer for layer in self.layers}
      for retired in self._retired.copy():
        if retired[1] not in shown:
          self.engine.discard(*retired)
          self._retired.remove(retired)
    buffer.invalidate()
    self.failures = 0
    return memoryview(buffer.map)[:self.frame_bytes]


SCISSOR: list[Rect | None] = [None]  # the scissor Raylib clips to, in content pixels (install_scissor_tracking)


def install_scissor_tracking(rl) -> None:
  """Keep SCISSOR up to date: video planes are clipped where Raylib would have clipped the frame."""
  name = "_orig_begin_scissor_mode" if hasattr(rl, "_orig_begin_scissor_mode") else "begin_scissor_mode"
  begin, end = getattr(rl, name), rl.end_scissor_mode

  def begin_scissor_mode(x, y, width, height):
    SCISSOR[0] = Rect(int(x), int(y), int(width), int(height))
    return begin(x, y, width, height)

  def end_scissor_mode():
    SCISSOR[0] = None
    return end()

  setattr(rl, name, begin_scissor_mode)
  rl.end_scissor_mode = end_scissor_mode


def rgba_to_nv12(rgba: np.ndarray, out: np.ndarray) -> None:
  """The encoder's conversion on the CPU (BT.601 limited range), for frames the display engine could not compose."""
  import cv2
  height, width = rgba.shape[:2]
  planar = cv2.cvtColor(rgba, cv2.COLOR_RGBA2YUV_I420)
  out[:width * height] = planar[:height].reshape(-1)
  chroma = out[width * height:].reshape(height // 2, width // 2, 2)
  chroma[..., 0] = planar[height:height + height // 4].reshape(height // 2, width // 2)
  chroma[..., 1] = planar[height + height // 4:].reshape(height // 2, width // 2)


class ComposedReadback:
  """Compose video and UI into NV12, falling back to software if the display engine fails."""

  asynchronous = False
  converter = "display engine"

  def __init__(self, compositor: Compositor | None, software, rl, clock=time.monotonic, *, origin=(0, 0), log=print):
    """Without a compositor, the frames are drawn on the CPU until the engine opens (open_now, or on its backoff)."""
    self.compositor: Any = compositor  # None only while broken
    self.software, self.rl, self.clock = software, rl, clock
    self.origin, self.log = origin, log
    self.engine = compositor.engine if compositor is not None else None
    self._screen = software._screen
    self.pending = False
    self.broken = compositor is None
    self.misses = 0
    self._retry_at: float | None = None  # when a broken engine is tried again (None: never)
    self._probation = False  # trying again after a failure: the first miss counts as a failure
    self._open_failures = 0  # opens that failed in a row in this renderer
    self._opening: tuple[threading.Thread, dict] | None = None  # an open in progress, and what it opened
    self._composing = False
    self._last: memoryview | None = None
    self._fallback: np.ndarray | None = None
    if compositor is not None:
      self.size = compositor.frame_bytes
    else:
      height, width = software._frame.shape[:2]
      self.size = width * height * 3 // 2

  @property
  def direct(self) -> bool:
    return True

  def target(self) -> None:
    self.software.target()

  def clear(self) -> None:
    """Start a frame: an empty layer list and a transparent UI, or opaque black once drawing on the CPU."""
    if self.broken:
      self._recover()
    if self.compositor is not None:
      self.compositor.begin()
    if self.broken:
      self._screen[:] = (0, 0, 0, 255)
      return
    self._screen[:] = 0

  def _on_screen(self) -> bool:
    from openpilot.starpilot.ui.render_target import active_software_framebuffer
    return not self.broken and active_software_framebuffer() == 0

  def _erase(self, pixels: Rect, target: Rect | None = None) -> None:
    """Nothing drawn before a video plane shows through it: clear its area of the UI, as the opaque video covers it.

    Past the clip, where the plane reaches a pixel or two further (target), the UI is made opaque instead: what it
    drew there stays, over black, as over the CPU's black clear."""
    self.rl.rl_draw_render_batch_active()
    height, width = self._screen.shape[:2]
    x, y, w, h = int(pixels.x), int(pixels.y), int(pixels.width), int(pixels.height)
    if target is not None:
      tx0, ty0 = max(0, int(target.x)), max(0, int(target.y))
      tx1, ty1 = min(width, int(target.x + target.width)), min(height, int(target.y + target.height))
      for sx0, sy0, sx1, sy1 in ((tx0, ty0, tx1, y), (tx0, y + h, tx1, ty1), (tx0, y, x, y + h), (x + w, y, tx1, y + h)):
        if sx1 > sx0 and sy1 > sy0:
          self._screen[height - sy1:height - sy0, sx0:sx1, 3] = 255
    self._screen[height - y - h:height - y, x:x + w] = 0

  def video(self, frame, src, dst, curve, saturation: int, adapt: bool) -> bool:
    """Put a frame Raylib would draw from src into dst on a video plane instead; False leaves it to the CPU."""
    from openpilot.starpilot.ui.render_target import modelview_transform
    if not self._on_screen() or getattr(frame, "fd", -1) < 0:
      return False
    scale_x, scale_y, offset_x, offset_y = modelview_transform()
    if scale_x <= 0 or abs(scale_x - scale_y) > 1e-4:
      return False
    height, width = self._screen.shape[:2]
    placement = video_placement(frame.width, frame.height, Rect(src.x, src.y, src.width, src.height),
                                Rect(dst.x, dst.y, dst.width, dst.height), None, scale_x, offset_x, offset_y, width, height, SCISSOR[0])
    if placement is None:
      return True
    try:
      csc = self.compositor.conversion(frame, curve, saturation, self.clock(), adapt)
      self.compositor.last_target = None
      if not self.compositor.video(frame, placement, csc):
        return False
    except (OSError, RuntimeError, ValueError):
      return False
    self._erase(placement.pixels, self.compositor.last_target)
    return True

  def overlay(self, key, picture, position, *, immutable=False, opaque=False) -> bool:
    if not self._on_screen():
      return False
    x, y, w, h = position
    height, width = self._screen.shape[:2]
    if x < 0 or y < 0 or x + w > width or y + h > height or min(w, h, *picture.shape[:2]) < 2:
      return False
    self.rl.rl_draw_render_batch_active()
    target = Rect(*position)
    pending = self.compositor.pip_targets
    area = target
    if key in pending and len(pending) > 1:
      # Both bubbles can share the same layer of earlier drawing.
      left = min(x, *(p.x for p in pending.values()))
      top = min(y, *(p.y for p in pending.values()))
      right = max(x + w, *(p.x + p.width for p in pending.values()))
      bottom = max(y + h, *(p.y + p.height for p in pending.values()))
      area = Rect(left, top, right - left, bottom - top)
    x, y, w, h = map(int, (area.x, area.y, area.width, area.height))
    under = self._screen[height - y - h:height - y, x:x + w]
    ok = self.compositor.overlay(key, picture, target, under, immutable=immutable, opaque=opaque, backdrop=area)
    pending.pop(key, None)
    return ok

  def shade(self, x: int, y: int, width: int, bands) -> bool:
    """The top shade (bands of (top, height, upper color, lower color) below y): a plane of its own over the video it
    darkens and what was drawn over the video before it, blended into the UI by the CPU only where no video lies under
    it (the borders around the camera)."""
    from openpilot.starpilot.ui.render_target import modelview_transform
    if not bands or not self._on_screen():
      return False
    if self.compositor.pip_targets:
      rgb, scalers = self.compositor.free_graphics()
      if len(rgb) < 2 or self.compositor.capacity(rgb, scalers) < self.compositor.reserved() + 2:
        return False
    scale_x, scale_y, offset_x, offset_y = modelview_transform()
    if scale_x <= 0 or scale_y <= 0:
      return False
    x0, x1 = offset_x + x * scale_x, offset_x + (x + width) * scale_x
    y0 = offset_y + (y + bands[0][0]) * scale_y
    y1 = offset_y + (y + bands[-1][0] + bands[-1][1]) * scale_y
    screen_height, screen_width = self._screen.shape[:2]
    left, top = max(0, math.floor(x0)), max(0, math.floor(y0))
    right, bottom = min(screen_width, math.ceil(x1)), min(screen_height, math.ceil(y1))
    if right - left < 2 or bottom - top < 2:
      return True
    ox, oy = self.compositor.left, self.compositor.top
    videos = [Rect(layer.target.x - ox, layer.target.y - oy, layer.target.width, layer.target.height)
              for layer in self.compositor.layers if layer.csc]
    if not videos:
      return False
    # The video under most of the shade.
    def overlap(video: Rect) -> tuple[int, int, int, int]:
      return (max(left, int(video.x)), max(top, int(video.y)),
              min(right, int(video.x + video.width)), min(bottom, int(video.y + video.height)))
    ix0, iy0, ix1, iy1 = max((overlap(video) for video in videos), key=lambda r: max(0, r[2] - r[0]) * max(0, r[3] - r[1]))
    if ix1 - ix0 < 2 or iy1 - iy0 < 2:
      return False
    rl = self.rl

    def draw(picture: np.ndarray) -> None:
      rl.cpu.target(picture, picture.shape[1], picture.shape[0], picture.shape[1] * 4)
      try:
        for band_top, band_height, upper, lower in bands:
          row = offset_y + (y + band_top) * scale_y - top
          rl.cpu.rect(x0 - left, row, x1 - left, row + band_height * scale_y, upper, upper, lower, lower)
      finally:
        rl.cpu.target_raylib()

    key = (left, top, right, bottom, id(bands), x0, y0, scale_y)
    self.rl.rl_draw_render_batch_active()
    import cv2
    over = Rect(ix0, iy0, ix1 - ix0, iy1 - iy0)
    try:
      framebuffer, picture = self.compositor.shade_picture(key, right - left, bottom - top, draw)
      # Over the video, the UI holds only what was drawn after it (the model's path and lanes): moved to a plane of
      # its own between the video and the shade, the display engine darkens it as the CPU would have.
      drawn, pixels = self.compositor.scratch("under shade", ix1 - ix0, iy1 - iy0)
      if not self.compositor.shade(drawn, Rect(0, 0, over.width, over.height), over) or \
          not self.compositor.shade(framebuffer, Rect(ix0 - left, iy0 - top, over.width, over.height), over):
        if self.compositor.layers and not self.compositor.layers[-1].csc and self.compositor.layers[-1].framebuffer == drawn:
          self.compositor.layers.pop()
        return False
    except (OSError, RuntimeError, ValueError):
      return False
    under = self._screen[screen_height - iy1:screen_height - iy0, ix0:ix1]
    cv2.flip(under, 0, dst=pixels)
    under[:] = 0
    # The rest, around the video, over what the UI drew there before the shade.
    for sx0, sy0, sx1, sy1 in ((left, top, right, iy0), (left, iy1, right, bottom), (left, iy0, ix0, iy1), (ix1, iy0, right, iy1)):
      if sx1 > sx0 and sy1 > sy0:
        part = picture[sy0 - top:sy1 - top, sx0 - left:sx1 - left][::-1]
        under = self._screen[screen_height - sy1:screen_height - sy0, sx0:sx1]
        keep = 255 - part[..., 3:4].astype(np.uint16)
        under[:] = part + ((under * keep + 127) // 255).astype(np.uint8)
    return True

  def start(self, regions) -> None:
    if self.pending:
      raise RuntimeError("Previous frame was not finished")
    self.pending = True
    if self.broken:
      return
    self._composing = self.compositor.compose(self._screen)
    if not self._composing:
      error = self.compositor.engine.last_error
      layers = "; ".join(f"plane {layer.plane} src {layer.source} to {layer.target} rot {layer.rotation}" for layer in self.compositor.layers)
      self._missed(f"compose failed ({os.strerror(error) if error else 'fence timeout'}) with {layers or 'the UI alone'}")

  def ready(self) -> bool:
    return self.pending and (not self._composing or self.compositor.engine.ready())

  def gpu_finish(self) -> None:
    pass

  def finish(self) -> memoryview:
    if not self.pending:
      raise RuntimeError("No frame to finish")
    if not self.broken:
      pixels = self.compositor.finish() if self._composing else None
      if pixels is not None:
        self.misses, self._last = 0, pixels
        if self._probation:
          self._probation = False
          print("display engine recovered: the car view composes on the display engine again", flush=True)
        return pixels
      if self._composing:
        self._missed("frame did not finish")
      if not self.broken and self._last is not None:
        return self._last  # a frame missed now and then repeats the last one
    # The CPU path: this frame's UI (its video lost, the first time), every frame after it whole.
    import cv2
    cv2.flip(self._screen, 0, dst=self.software._visible)
    if self._fallback is None:
      self._fallback = np.empty(self.size, np.uint8)
    rgba_to_nv12(self.software._frame, self._fallback)
    return memoryview(self._fallback)

  def _missed(self, reason: str) -> None:
    """A frame the engine did not compose; MAX_MISSES in a row and the session gives up on it."""
    self.misses += 1
    if self.misses == 1:
      print(f"display engine missed a frame: {reason}", flush=True)
    if self._probation or self.misses >= MAX_MISSES:
      self._failed(reason)

  def _build(self) -> tuple[DisplayEngine, Compositor]:
    """Open the engine and a compositor over it; raises when the engine is not ready."""
    if WRITEBACK_STATUS.read_text().strip() != "connected":
      raise OSError(errno.ENODEV, "display writeback is not connected")
    height, width = self.software._frame.shape[:2]
    engine = DisplayEngine(width, height)
    try:
      visible_height, visible_width = self.software._visible.shape[:2]
      return engine, Compositor(engine, *self.origin, visible_width, visible_height)
    except BaseException:
      engine.close()
      raise

  def _adopt(self, engine: DisplayEngine, compositor: Compositor) -> None:
    self.compositor, self.engine = compositor, engine
    self.broken, self.misses, self._last = False, 0, None

  def _open_failed(self, error: BaseException) -> None:
    """Back off from an engine that would not open. Kept in this renderer, not FAILED_PATH: a renderer restarting while
    the last one lets go of the engine is not a broken engine."""
    self._open_failures += 1
    failures = self._open_failures
    self._retry_at = self.clock() + RECOVERY_S * 2 ** (failures - 1) if failures <= MAX_RECOVERIES else None
    after = "for this session" if self._retry_at is None else f"for {self._retry_at - self.clock():.0f} s"
    self.log(f"display engine unavailable ({error}): the car view draws on the CPU {after}")

  def open_now(self) -> bool:
    """Open the engine for a readback made without one, on this thread (before the first frame)."""
    try:
      self._adopt(*self._build())
    except Exception as error:
      self._open_failed(error)
      return False
    return True

  def wait_for_engine(self, retry_at: float | None) -> None:
    """Start on the CPU and open the engine at retry_at (None: never)."""
    self._retry_at = retry_at

  def _start_opening(self) -> None:
    """Open the engine on a thread of its own: its socket, lock, buffers and framebuffers can take a while, and a frame
    must not wait for them."""
    result: dict = {}

    def run() -> None:
      try:
        result["opened"] = self._build()
      except Exception as error:
        result["error"] = error

    thread = threading.Thread(target=run, name="display-engine-open", daemon=True)
    self._opening = (thread, result)
    thread.start()

  def _recover(self) -> None:
    """Between frames, once the backoff since the last failure has passed, compose on the engine again."""
    if self._opening is not None:
      thread, result = self._opening
      if thread.is_alive():
        return
      self._opening = None
      if "opened" in result:
        self._adopt(*result["opened"])
        self._probation = True
        print("display engine opened: the car view composes on it from this frame", flush=True)
      else:
        self._open_failed(result["error"])
      return
    now = self.clock()
    if self._retry_at is None or now < self._retry_at:
      return
    if self.compositor is None:
      self._start_opening()
      return
    self.broken, self._probation, self.misses, self._last = False, True, 0, None
    print("display engine: trying again after its failure", flush=True)

  def _failed(self, reason: str) -> None:
    if self.broken:
      return
    self.broken, self._probation = True, False
    self.asynchronous = False
    self._retry_at = record_failure(reason, self.clock())
    after = "until boot" if self._retry_at is None else f"for {self._retry_at - self.clock():.0f} s"
    print(f"display engine {reason}: the car view draws on the CPU {after}", flush=True)
    try:
      self.compositor.engine.reset()
    except (OSError, KeyError):
      pass

  def release(self) -> None:
    if self.pending and self._composing and self.compositor._written is not None:
      self.compositor.finish()
    self.pending = False

  def fall_back_to_sync(self) -> None:
    self.asynchronous = False
    self.release()

  def close(self) -> None:
    self.release()
    if self._opening is not None:
      thread, result = self._opening
      thread.join(timeout=3.0)
      self._opening = None
      if "opened" in result:
        self._adopt(*result["opened"])
    compositor, engine, self.compositor, self.engine = self.compositor, self.engine, None, None
    try:
      if compositor is not None:
        compositor.close()
    finally:
      if engine is not None:
        engine.close()


def compose_readback(software, left: int, top: int, rl, log=print, clock=time.monotonic) -> ComposedReadback | None:
  """A ComposedReadback over software's frame (content at left, top), or None when the engine cannot be used this boot.

  An engine that fails to open, or is still in its backoff, leaves the readback drawing on the CPU in NV12 and is tried
  again on the backoff, so a problem at startup does not cost the whole session the engine."""
  if not software.direct or not available() or gave_up():
    return None
  readback = ComposedReadback(None, software, rl, clock, origin=(left, top), log=log)
  record = _failure()
  if record is None or clock() >= record["retry_at"]:
    readback.open_now()
  else:
    readback.wait_for_engine(record["retry_at"])
    log(f"display engine failed recently: the car view draws on the CPU for {record['retry_at'] - clock():.0f} s")
  return readback
