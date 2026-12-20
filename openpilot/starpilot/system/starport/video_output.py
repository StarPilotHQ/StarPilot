from __future__ import annotations

import math
import time
from pathlib import Path

from openpilot.starpilot.system.starport.frame_source import FrameRequest

ENCODER_RECOVERIES = 3
ENCODER_RECOVERY_WINDOW = 10.0


def _encode(self, encoder, encode, data: bytes, keyframe: bool, recoveries: list[float]) -> tuple[bytes, bool] | None:
  """Encode one frame. When the hardware encoder fails (the shared VPU stalled past the
  deadline), reopen it and drop this frame instead of tearing down the whole session:
  the next frame is an IDR, and the car waits 3 s for video before taking its screen back.
  Repeated failures still end the attempt, which reconnects from scratch."""
  started = time.monotonic()
  try:
    return encode(data, keyframe=keyframe)
  except Exception as error:
    failed = time.monotonic()
    recent = sum(1 for at in recoveries if failed - at <= ENCODER_RECOVERY_WINDOW)
    reopen = getattr(encoder, "reopen", None)  # libx264 has nothing to reopen
    if reopen is None or recent >= ENCODER_RECOVERIES:
      self.log("encoder_failed", error=str(error), encode_ms=round((failed - started) * 1000), recent_recoveries=recent)
      raise
    try:
      reopen()
    except Exception as reopen_error:
      self.log("encoder_reopen_failed", error=str(error), reopen_error=str(reopen_error))
      raise error from reopen_error
    recoveries.append(failed)
    self.log("encoder_recovered", error=str(error), encode_ms=round((failed - started) * 1000),
             reopen_ms=round((time.monotonic() - failed) * 1000), recent_recoveries=recent + 1, total=len(recoveries))
    return None

@staticmethod
def _unavailable_frame(request: FrameRequest | None, text: str) -> bytes:
  assert request is not None
  try:
    from PIL import Image, ImageDraw, ImageFont
    from openpilot.common.basedir import BASEDIR

    base = Path(BASEDIR) / "openpilot"
    logo_path = base / "selfdrive" / "assets" / "images" / "starpilot_logo.png"
    brand_font_path = base / "starpilot" / "ui" / "assets" / "fonts" / "Sora[wght].ttf"  # the logo wordmark's font
    fallback_font_path = base / "selfdrive" / "assets" / "fonts" / "Inter-Black.ttf"  # if Sora cannot be set to weight 800

    bg_color = (10, 10, 22, 255)  # Cosmic void #0a0a16
    canvas = Image.new("RGBA", (request.width, request.height), bg_color)

    # Text is drawn at 4x and shrunk: at car-screen sizes Sora's round letters (S, a, o) dip about half a
    # pixel below the baseline, which renders as a 1 px step and makes the bottoms look crooked.
    supersample = 4
    font_size = max(18, min(64, int(request.height * 0.06)))
    try:
      font = ImageFont.truetype(str(brand_font_path), font_size * supersample)
      font.set_variation_by_axes([800])
    except Exception:
      font = None
    try:
      font = font or ImageFont.truetype(str(fallback_font_path), font_size * supersample)
    except Exception:
      font, supersample = ImageFont.load_default(), 1

    bbox = font.getbbox(text)
    text_w = math.ceil((bbox[2] - bbox[0]) / supersample)
    text_h = math.ceil((bbox[3] - bbox[1]) / supersample)

    gap = max(12, int(request.height * 0.04))
    target_logo_h = int(min(request.height * 0.42, request.width * 0.35))
    visible_top, visible_h = 0, request.height
    if request.content_top not in (None, request.margin_h // 2, request.margin_h - request.margin_h // 2):
      visible_top, visible_h = request.content_top, request.height - request.margin_h  # uneven margins: center in what the car shows

    if logo_path.exists() and target_logo_h > 20:
      logo = Image.open(logo_path).convert("RGBA")
      logo_w = int(logo.width * (target_logo_h / logo.height))
      logo_resized = logo.resize((logo_w, target_logo_h), Image.Resampling.LANCZOS)
      total_h = target_logo_h + gap + text_h
      start_y = visible_top + max(8, (visible_h - total_h) // 2)
      logo_x = (request.width - logo_w) // 2
      canvas.paste(logo_resized, (logo_x, int(start_y)), logo_resized)
      text_y = start_y + target_logo_h + gap
    else:
      text_y = visible_top + (visible_h - text_h) // 2

    text_x = (request.width - text_w) // 2
    layer = Image.new("RGBA", ((text_w + 1) * supersample, (text_h + 1) * supersample), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    origin = (-bbox[0], -bbox[1])
    draw.text((origin[0] + supersample, origin[1] + supersample), text, font=font, fill=(30, 20, 50, 180))  # 1 px shadow
    draw.text(origin, text, font=font, fill=(250, 248, 255, 255))
    layer = layer.resize((text_w + 1, text_h + 1), Image.Resampling.LANCZOS)
    canvas.alpha_composite(layer, (int(text_x), int(text_y)))
    return canvas.tobytes()
  except Exception:
    try:
      import cv2
      import numpy as np
      image = np.zeros((request.height, request.width, 4), np.uint8)
      image[..., 3] = 255
      scale = request.height / 480
      size = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, max(1, int(2 * scale)))[0]
      cv2.putText(image, text, ((request.width - size[0]) // 2, (request.height + size[1]) // 2), cv2.FONT_HERSHEY_SIMPLEX,
                  scale, (255, 255, 255, 255), max(1, int(2 * scale)), cv2.LINE_AA)
      return image.tobytes()
    except Exception:
      return bytes(request.width * request.height * 4)
