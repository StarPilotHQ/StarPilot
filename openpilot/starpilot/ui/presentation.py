"""Bitmap typography for the two device layouts, independent of application state."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import os

import numpy as np
from PIL import Image
from openpilot.starpilot.ui.raylib import rl

from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, multilang, tr_display as tr
from openpilot.system.ui.lib.display_translation import native_text


class Profile(StrEnum):
  LARGE = "large"
  COMPACT = "compact"

  @property
  def size(self) -> tuple[int, int]:
    return (2160, 1080) if self == Profile.LARGE else (536, 240)

  @property
  def font_scale(self) -> float:
    return 1.242 if self == Profile.LARGE else 1.16


class FontRole(StrEnum):
  NORMAL = "normal"
  MEDIUM = "medium"
  BOLD = "bold"
  SEMI_BOLD = "semi_bold"
  BRAND = "brand"
  ROMAN = "roman"
  DISPLAY = "display"
  SPEED = "speed"
  SET_SPEED = "set_speed"
  FALLBACK = "fallback"


@dataclass(frozen=True)
class TextSize:
  width: float
  height: float


@lru_cache(maxsize=32)
def font_filename(profile: Profile, role: FontRole) -> str:
  if role == FontRole.NORMAL:
    return "Inter-Regular.fnt" if profile == Profile.LARGE else "Inter-Medium.fnt"
  return {
    FontRole.MEDIUM: "Inter-Medium.fnt",
    FontRole.BOLD: "Inter-Bold.fnt",
    FontRole.SEMI_BOLD: "Inter-SemiBold.fnt",
    FontRole.BRAND: "Sora-800.fnt",
    FontRole.ROMAN: "Inter-Regular.fnt",
    FontRole.DISPLAY: "Inter-Bold.fnt",
    FontRole.SET_SPEED: "DINish-Speed.fnt",
    FontRole.SPEED: "DINish-Speed.fnt" if profile == Profile.LARGE else "Inter-Bold.fnt",
    FontRole.FALLBACK: "unifont.fnt",
  }[role]


def default_font_directory() -> Path:
  return Path(__file__).parent / "assets/fonts"


def configured_font_directory(env: Mapping[str, str] | None = None) -> Path:
  configured = (os.environ if env is None else env).get("STARPILOT_UI_FONT_DIR")
  return Path(configured) if configured else default_font_directory()


def font_path(directory: Path, filename: str) -> Path:
  # Keep the supplied Sora wordmark pinned to its bundled asset. The other
  # fonts use the bundled directory by default or a validated caller override.
  return default_font_directory() / filename if filename in ("Sora-800.fnt", "DINish-Speed.fnt") else directory / filename


def validate_bitmap_font(path: Path) -> None:
  """Accept only reviewed descriptor/atlas bytes before the native BMFont parser.

  This manifest pins appearance as well as parser inputs. Changing either file
  requires an explicit asset review; accepting a partial descriptor grammar is
  insufficient to protect the native parser from malformed input.
  """
  manifest_name = {"Sora-800.fnt": "sora-brand-font.json", "DINish-Speed.fnt": "dinish-speed-font.json"}.get(path.name, "bitmap-fonts.json")
  manifest = json.loads(Path(__file__).with_name(manifest_name).read_text())
  expected = {entry["file"]: entry for entry in manifest["files"]}
  try:
    if path.suffix != ".fnt" or path.name not in expected:
      raise ValueError("descriptor is not in the reviewed font manifest")
    for asset in (path, path.with_suffix(".png")):
      record = expected[asset.name]
      with asset.open("rb") as stream:
        data = stream.read(record["bytes"] + 1)
      if len(data) != record["bytes"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
        raise ValueError(f"{asset.name} differs from the reviewed font manifest")
  except (OSError, KeyError, ValueError) as error:
    raise ValueError(f"Invalid bitmap font {path.name}: {error}") from error


def _is_valid_font(font: rl.Font, default_texture_id: int) -> bool:
  return font.texture.id not in (0, default_texture_id) and font.glyphCount > 0


def shared_gui_fonts(directory: Path | None = None) -> dict[str, rl.Font]:
  """Borrow Inter and Unifont handles already loaded by GuiApplication, if any."""
  if directory is not None and directory.resolve() != default_font_directory().resolve():
    return {}
  from openpilot.system.ui.lib.application import gui_app
  loaded = gui_app.loaded_fonts
  if not loaded:
    return {}
  default_texture_id = rl.get_font_default().texture.id
  return {
    f"{Path(weight.value).stem}.fnt": font
    for weight, font in loaded.items()
    if _is_valid_font(font, default_texture_id)
  }


# Each language's own script; the rest use Inter.
LANGUAGE_FONTS = {"ja": "NotoSansCJKjp-Regular.otf", "ko": "NotoSansCJKkr-Regular.otf",
                  "zh-CHS": "NotoSansCJKsc-Regular.otf", "zh-CHT": "NotoSansCJKtc-Regular.otf",
                  "th": "NotoSansThai-Regular.ttf"}


def language_font_file(code: str) -> str:
  return LANGUAGE_FONTS.get(code, "Inter-Regular.ttf")


class BitmapFonts:
  """Own font textures without changing global text APIs or loading device services.

  Construct after creating a native graphics context and close before destroying
  it. A caller chooses the fallback explicitly; the brand always retains its own
  glyphs. Raw draw calls avoid a second scale if an application installed its own
  text wrapper. Text containing emoji is outside this component's contract.
  """

  def __init__(self, profile: Profile, directory: Path, *, headless_context: bool = False,
               shared_fonts: Mapping[str, rl.Font] | None = None):
    if not (rl.is_window_ready() or headless_context):
      raise RuntimeError("Bitmap fonts require an initialized graphics context")
    self._headless_context = headless_context
    self.profile = Profile(profile)
    self._directory = directory
    self._fonts: dict[str, rl.Font] = {}
    self._borrowed_fonts: set[str] = set()
    self._language_fonts: dict[str, rl.Font] = {}
    self._language_chars: set[str] = set()
    self._language_glyphs: frozenset[int] = frozenset()
    self._language_name_fonts: dict[str, rl.Font] = {}
    self._resolved: dict[tuple, tuple[str, rl.Font, float, float]] = {}
    self._measurements: dict[tuple, TextSize] = {}
    self._vertical_ink: dict[tuple, tuple[float, float]] = {}
    self._horizontal_ink: dict[tuple, tuple[float, float]] = {}
    self._glyph_ink: dict[str, dict[int, tuple[int, int] | None]] = {}
    self._codepoints: dict[str, frozenset[int]] = {}
    default_texture_id = rl.get_font_default().texture.id
    try:
      for filename in dict.fromkeys(font_filename(self.profile, role) for role in FontRole):
        if shared_fonts and filename in shared_fonts:
          font = shared_fonts[filename]
          if not _is_valid_font(font, default_texture_id):
            raise RuntimeError(f"Unable to use shared font {filename}")
          self._borrowed_fonts.add(filename)
          self._fonts[filename] = font
          continue
        path = font_path(directory, filename)
        if not path.is_file():
          raise FileNotFoundError(path)
        validate_bitmap_font(path)
        font = rl.load_font(str(path))
        # Failed font/atlas loads may return Raylib's shared default resource.
        # Never accept it as a requested bitmap or take ownership of its texture.
        if not _is_valid_font(font, default_texture_id):
          raise RuntimeError(f"Unable to load bitmap font {filename}")
        self._fonts[filename] = font
        if filename != "unifont.fnt":
          rl.gen_texture_mipmaps(font.texture)
          rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
        rl.release_font_glyph_images(font)
    except Exception:
      self.close()
      raise

  def font(self, role: FontRole, *, fallback: bool = False) -> rl.Font:
    if not self._fonts:
      raise RuntimeError("Bitmap font resources are closed")
    if fallback and role != FontRole.BRAND:
      role = FontRole.FALLBACK
    return self._fonts[font_filename(self.profile, role)]

  def _text_font(self, text: str, role: FontRole, fallback: bool = False) -> rl.Font:
    if text.isascii() or role == FontRole.BRAND:
      return self.font(role, fallback=fallback)
    if not fallback and self._fonts and self.covers(text, role):
      return self.font(role)
    language = multilang.language
    fonts = self._language_fonts
    # Rebuild when text has characters outside the atlas, else Raylib draws them as "?".
    if language not in fonts or not self._language_chars.issuperset(text):
      filename = language_font_file(language)
      directory = Path(__file__).parents[2] / "selfdrive/assets/fonts"
      chars = set(map(chr, range(32, 127))) | set(text) | (self._language_chars if language in fonts else set())
      chars.update(TRANSLATIONS_DIR.joinpath(f"app_{language}.po").read_text(encoding="utf-8"))
      points = sorted(map(ord, chars))
      glyphs = np.array(points, dtype=np.int32)
      font = rl.load_font_ex(str(directory / filename), 64, glyphs, len(points))
      if not _is_valid_font(font, rl.get_font_default().texture.id):
        raise RuntimeError(f"Unable to load language font {filename}")
      if fonts and (rl.is_window_ready() or self._headless_context):
        rl.rl_draw_render_batch_active()  # draws already queued with the old atlas
      for previous in fonts.values():
        rl.unload_font(previous)
      fonts.clear()
      self._language_chars = chars
      self._resolved.clear()
      self._measurements.clear()
      self._vertical_ink.clear()
      self._horizontal_ink.clear()
      fonts[language] = font
      # Raylib drops codepoints the font file lacks, so the atlas lists what this font can draw.
      self._language_glyphs = frozenset(font.glyphs[index].value for index in range(font.glyphCount))
      rl.gen_texture_mipmaps(font.texture)
      rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
      rl.release_font_glyph_images(font)
    if not self._language_glyphs.issuperset(map(ord, text)):
      # Another language's name, such as 日本語 in an English UI, is outside this font's script.
      # Draw it with its own language's font instead of as "?".
      if text in multilang.languages:
        return self._language_name_font(multilang.languages[text])
      if self._fonts and self.covers(text, FontRole.FALLBACK):
        return self.font(FontRole.FALLBACK)
    return fonts[language]

  def _language_name_font(self, code: str) -> rl.Font:
    """One atlas per font file with every language name it draws, loaded the first time a name needs it."""
    filename = language_font_file(code)
    if filename not in self._language_name_fonts:
      names = "".join(name for name, other in multilang.languages.items() if language_font_file(other) == filename)
      points = sorted(map(ord, set(names) | set(" .")))  # "." for an elided name
      directory = Path(__file__).parents[2] / "selfdrive/assets/fonts"
      font = rl.load_font_ex(str(directory / filename), 64, np.array(points, dtype=np.int32), len(points))
      if not _is_valid_font(font, rl.get_font_default().texture.id):
        raise RuntimeError(f"Unable to load language name font {filename}")
      rl.gen_texture_mipmaps(font.texture)
      rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
      rl.release_font_glyph_images(font)
      self._language_name_fonts[filename] = font
    return self._language_name_fonts[filename]

  def _resolve(self, text: str, role: FontRole, fallback: bool = False) -> tuple[str, rl.Font, float, float]:
    """The drawn text, its font and optical style, cached per language until the atlas is rebuilt."""
    key = multilang.language, type(text), text, role, fallback  # final DisplayText equals its source string
    resolved = self._resolved.get(key)
    if resolved is None:
      shown = text if role == FontRole.BRAND else native_text(tr(text))
      font = self._text_font(shown, role, fallback)
      if len(self._resolved) >= 1024:
        self._resolved.clear()
      resolved = self._resolved[key] = (shown, font, *self._optical_style(role, fallback))
    return resolved

  def _optical_style(self, role: FontRole, fallback: bool = False) -> tuple[float, float]:
    if fallback:
      return 1., 0.
    if self.profile == Profile.LARGE and role == FontRole.SPEED:
      return 1.04, .85
    if self.profile == Profile.COMPACT and role == FontRole.SET_SPEED:
      return 1., .65
    return 1., 0.

  def measure(self, text: str, role: FontRole, size: float, *, spacing: float = 0, fallback: bool = False) -> TextSize:
    text, font, width_scale, weight = self._resolve(text, role, fallback)
    spacing = round(spacing, 4)
    key = font.texture.id, text, size, spacing, width_scale, weight
    if key not in self._measurements:
      measured = rl.measure_text_ex(font, text, size * self.profile.font_scale, spacing)  # noqa: TID251
      if len(self._measurements) >= 1024:
        self._measurements.clear()
      self._measurements[key] = TextSize(measured.x * width_scale + (weight if text else 0), measured.y)
    return self._measurements[key]

  def covers(self, text: str, role: FontRole) -> bool:
    """Whether the bitmap atlas has a glyph for every character."""
    filename = font_filename(self.profile, role)
    if filename not in self._codepoints:
      font = self.font(role)
      self._codepoints[filename] = frozenset(font.glyphs[index].value for index in range(font.glyphCount))
    return all(ord(char) in self._codepoints[filename] for char in text)

  def vertical_ink(self, text: str, role: FontRole, size: float) -> tuple[float, float]:
    """Visible glyph top/bottom, independent of the font's padded line box."""
    text, font, _, _ = self._resolve(text, role)
    key = (text, role, size)
    if key not in self._vertical_ink:
      glyphs = [rl.get_glyph_index(font, ord(char)) for char in text if not char.isspace()]
      scale = size * self.profile.font_scale / font.baseSize
      top = min((font.glyphs[index].offsetY for index in glyphs), default=0)
      bottom = max((font.glyphs[index].offsetY + font.recs[index].height for index in glyphs), default=0)
      if len(self._vertical_ink) >= 1024:
        self._vertical_ink.clear()
      self._vertical_ink[key] = (top * scale, bottom * scale)
    return self._vertical_ink[key]

  def horizontal_ink(self, text: str, role: FontRole, size: float) -> tuple[float, float]:
    """Visible glyph left/right from the draw x, without the font's side bearings."""
    text, font, width_scale, weight = self._resolve(text, role)
    key = (text, role, size)
    if key not in self._horizontal_ink:
      scale = size * self.profile.font_scale / font.baseSize
      left = right = None
      x = 0.
      columns = self._glyph_columns(role) if text.isascii() or role == FontRole.BRAND else {}
      for char in text:
        index = rl.get_glyph_index(font, ord(char))
        glyph, rec = font.glyphs[index], font.recs[index]
        # Fixed-width fonts (DINish-Speed) pad each glyph cell, so use the atlas's inked columns.
        ink = None if char.isspace() else columns.get(index, (0, rec.width - 1) if rec.width > 0 else None)
        if ink is not None:
          left = x + glyph.offsetX + ink[0] if left is None else min(left, x + glyph.offsetX + ink[0])
          right = x + glyph.offsetX + ink[1] + 1 if right is None else max(right, x + glyph.offsetX + ink[1] + 1)
        x += glyph.advanceX or rec.width
      if left is None or right is None:
        left = right = 0.
      if len(self._horizontal_ink) >= 1024:
        self._horizontal_ink.clear()
      # Match draw(): the optical width scale applies to the whole run and the weight pass shifts right.
      self._horizontal_ink[key] = (left * scale * width_scale, right * scale * width_scale + (weight if text else 0))
    return self._horizontal_ink[key]

  def _glyph_columns(self, role: FontRole) -> dict[int, tuple[int, int] | None]:
    """Measure the reviewed PNG, without GPU readback during a widget render.

    Texture readback depends on the graphics backend and can disturb the active
    framebuffer used for Galaxy's widget previews. The source atlas has the same
    pixels and works independently of the current render target.
    """
    filename = font_filename(self.profile, role)
    if filename in self._borrowed_fonts:
      return {}
    if filename not in self._glyph_ink:
      font = self.font(role)
      with Image.open(font_path(self._directory, filename).with_suffix('.png')) as atlas:
        alpha_channel = atlas.getchannel('A') if 'A' in atlas.getbands() else atlas.convert('RGBA').getchannel('A')
        alpha = np.asarray(alpha_channel)
      columns = {}
      for index in range(font.glyphCount):
        rec = font.recs[index]
        cell = alpha[int(rec.y):int(rec.y + rec.height), int(rec.x):int(rec.x + rec.width)]
        inked = np.flatnonzero(cell.max(0) > 40) if cell.size else []
        columns[index] = (int(inked[0]), int(inked[-1])) if len(inked) else None
      self._glyph_ink[filename] = columns
    return self._glyph_ink[filename]

  def draw(self, text: str, role: FontRole, size: float, x: float, y: float, color: rl.Color = rl.WHITE,
           *, spacing: float = 0, fallback: bool = False) -> None:
    text, font, width_scale, weight = self._resolve(text, role, fallback)
    draw = getattr(rl, "_orig_draw_text_ex", rl.draw_text_ex)
    if width_scale == 1. and weight == 0.:
      draw(font, text, rl.Vector2(x, y), size * self.profile.font_scale, spacing, color)
      return
    rl.rl_push_matrix()
    try:
      rl.rl_translatef(x, y, 0)
      rl.rl_scalef(width_scale, 1., 1.)
      draw(font, text, rl.Vector2(0, 0), size * self.profile.font_scale, spacing, color)
      if weight:
        draw(font, text, rl.Vector2(weight / width_scale, 0),
             size * self.profile.font_scale, spacing, color)
    finally:
      rl.rl_pop_matrix()

  def close(self) -> None:
    if rl.is_window_ready() or self._headless_context:
      for filename, font in self._fonts.items():
        if filename not in self._borrowed_fonts:
          rl.unload_font(font)
      for font in self._language_fonts.values():
        rl.unload_font(font)
      for font in self._language_name_fonts.values():
        rl.unload_font(font)
    self._fonts.clear()
    self._borrowed_fonts.clear()
    self._language_fonts.clear()
    self._language_name_fonts.clear()
    self._vertical_ink.clear()
    self._horizontal_ink.clear()
    self._glyph_ink.clear()
    self._codepoints.clear()
    self._measurements.clear()
    self._resolved.clear()

  def __enter__(self):
    return self

  def __exit__(self, *_):
    self.close()
