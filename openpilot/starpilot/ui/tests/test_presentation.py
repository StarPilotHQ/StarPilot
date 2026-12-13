from contextlib import ExitStack, contextmanager
from enum import StrEnum
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from typing import cast
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.presentation import (
  BitmapFonts,
  FontRole,
  Profile,
  configured_font_directory,
  default_font_directory,
  font_filename,
  font_path,
  shared_gui_fonts,
  validate_bitmap_font,
)


@contextmanager
def _patched_bitmap_load(load_side_effect):
  default_font = SimpleNamespace(texture=SimpleNamespace(id=99), glyphCount=95)
  with ExitStack() as stack:
    stack.enter_context(patch("openpilot.starpilot.ui.presentation.rl.is_window_ready", return_value=True))
    stack.enter_context(patch("openpilot.starpilot.ui.presentation.validate_bitmap_font"))
    stack.enter_context(patch("openpilot.starpilot.ui.presentation.rl.get_font_default", return_value=default_font))
    stack.enter_context(patch.object(Path, "is_file", return_value=True))
    load = stack.enter_context(patch("openpilot.starpilot.ui.presentation.rl.load_font", side_effect=load_side_effect))
    stack.enter_context(patch("openpilot.starpilot.ui.presentation.rl.gen_texture_mipmaps"))
    stack.enter_context(patch("openpilot.starpilot.ui.presentation.rl.set_texture_filter"))
    release = stack.enter_context(patch("openpilot.starpilot.ui.presentation.rl.release_font_glyph_images"))
    unload = stack.enter_context(patch("openpilot.starpilot.ui.presentation.rl.unload_font"))
    yield SimpleNamespace(load=load, release=release, unload=unload, default=default_font)


class TestBitmapFonts(unittest.TestCase):
  def test_supplied_sora_brand_is_pinned_and_independent_of_external_font_bundle(self):
    filename = font_filename(Profile.COMPACT, FontRole.BRAND)
    self.assertEqual(filename, "Sora-800.fnt")
    path = font_path(Path("/unavailable-external-fonts"), filename)
    self.assertEqual(path.parent.name, "fonts")
    validate_bitmap_font(path)
    metadata = json.loads(path.parents[2].joinpath("sora-brand-font.json").read_text())
    self.assertEqual((metadata["source"]["axis"], metadata["source"]["value"]), ("wght", 800))

  def test_invalid_descriptor_is_rejected_before_native_parser(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / "font.fnt"
      path.write_text("not a bitmap font\n")
      with self.assertRaisesRegex(ValueError, "Invalid bitmap font"):
        validate_bitmap_font(path)

  def test_changed_atlas_is_rejected_even_with_reviewed_descriptor(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / "Inter-Regular.fnt"
      descriptor, atlas = b'reviewed descriptor', b'reviewed atlas'
      path.write_bytes(descriptor)
      path.with_suffix('.png').write_bytes(atlas)
      manifest = {'files': [{'file': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                            for name, data in ((path.name, descriptor), (path.with_suffix('.png').name, atlas))]}
      with patch.object(Path, 'read_text', return_value=json.dumps(manifest)):
        validate_bitmap_font(path)
        path.with_suffix('.png').write_bytes(b'corrupt atlas')
        with self.assertRaisesRegex(ValueError, 'reviewed font manifest'):
          validate_bitmap_font(path)

  def test_requires_context_before_native_allocation(self):
    with patch("openpilot.starpilot.ui.presentation.rl.is_window_ready", return_value=False), \
         patch("openpilot.starpilot.ui.presentation.rl.load_font") as load:
      with self.assertRaisesRegex(RuntimeError, "graphics context"):
        BitmapFonts(Profile.LARGE, Path("unused"))
      load.assert_not_called()

  def test_failed_resource_load_releases_previously_loaded_fonts(self):
    allocated = SimpleNamespace(texture=SimpleNamespace(id=1), glyphCount=1)
    with _patched_bitmap_load([allocated, RuntimeError("broken asset")]) as mocks:
      with self.assertRaisesRegex(RuntimeError, "broken asset"):
        BitmapFonts(Profile.LARGE, Path("unused"))
      mocks.unload.assert_called_once_with(allocated)

  def test_failed_load_cannot_adopt_or_unload_the_shared_default_font(self):
    default = SimpleNamespace(texture=SimpleNamespace(id=99), glyphCount=95)
    with patch("openpilot.starpilot.ui.presentation.rl.is_window_ready", return_value=True), \
         patch("openpilot.starpilot.ui.presentation.validate_bitmap_font"), \
         patch("openpilot.starpilot.ui.presentation.rl.get_font_default", return_value=default), \
         patch.object(Path, "is_file", return_value=True), \
         patch("openpilot.starpilot.ui.presentation.rl.load_font", return_value=default), \
         patch("openpilot.starpilot.ui.presentation.rl.unload_font") as unload:
      with self.assertRaisesRegex(RuntimeError, "Unable to load bitmap font"):
        BitmapFonts(Profile.LARGE, Path("unused"))
      unload.assert_not_called()

  def test_drawing_does_not_double_apply_an_application_text_scale(self):
    fonts = object.__new__(BitmapFonts)
    fonts.profile = Profile.COMPACT
    fonts._fonts = {"Inter-Regular.fnt": cast("rl.Font", SimpleNamespace(texture=SimpleNamespace(id=1)))}
    fonts._resolved = {}
    with patch("openpilot.starpilot.ui.presentation.rl._orig_draw_text_ex", create=True) as raw_draw, \
         patch("openpilot.starpilot.ui.presentation.rl.draw_text_ex") as scaled_draw:
      fonts.draw("sample", FontRole.ROMAN, 36, 10, 20)
      scaled_draw.assert_not_called()
      self.assertAlmostEqual(raw_draw.call_args.args[3], 36 * 1.16)

  def test_shared_fonts_are_borrowed_never_reloaded_sliced_or_unloaded(self):
    shared = {
      name: cast("rl.Font", SimpleNamespace(texture=SimpleNamespace(id=idx), glyphCount=100))
      for idx, name in enumerate(("Inter-Regular.fnt", "Inter-Medium.fnt", "Inter-Bold.fnt", "Inter-SemiBold.fnt", "unifont.fnt"), start=1)
    }
    owned = {
      "Sora-800.fnt": SimpleNamespace(texture=SimpleNamespace(id=10), glyphCount=10),
      "DINish-Speed.fnt": SimpleNamespace(texture=SimpleNamespace(id=11), glyphCount=17),
    }
    with _patched_bitmap_load(lambda path: owned[Path(path).name]) as mocks, \
         patch("openpilot.starpilot.ui.presentation.Image.open") as open_image:
      fonts = BitmapFonts(Profile.LARGE, Path("unused"), shared_fonts=shared)
      self.assertEqual(mocks.load.call_count, 2)
      self.assertCountEqual([call.args[0] for call in mocks.release.call_args_list], list(owned.values()))
      self.assertIs(fonts.font(FontRole.NORMAL), shared["Inter-Regular.fnt"])
      self.assertIs(fonts.font(FontRole.BRAND), owned["Sora-800.fnt"])
      self.assertIs(fonts.font(FontRole.SPEED), owned["DINish-Speed.fnt"])
      self.assertEqual(fonts._glyph_columns(FontRole.NORMAL), {})
      open_image.assert_not_called()
      fonts.close()
      self.assertCountEqual([call.args[0] for call in mocks.unload.call_args_list], list(owned.values()))

  def test_mixed_borrowed_and_owned_failure_unloads_only_owned_fonts(self):
    borrowed = SimpleNamespace(texture=SimpleNamespace(id=1), glyphCount=100)
    owned = SimpleNamespace(texture=SimpleNamespace(id=2), glyphCount=10)
    with _patched_bitmap_load([owned, RuntimeError("boom")]) as mocks:
      with self.assertRaisesRegex(RuntimeError, "boom"):
        BitmapFonts(Profile.LARGE, Path("unused"), shared_fonts={"Inter-Regular.fnt": cast("rl.Font", borrowed)})
      mocks.unload.assert_called_once_with(owned)

  def test_invalid_shared_font_is_rejected_without_unloading_borrowed_handles(self):
    valid = SimpleNamespace(texture=SimpleNamespace(id=1), glyphCount=100)
    invalid = SimpleNamespace(texture=SimpleNamespace(id=0), glyphCount=0)
    with patch("openpilot.starpilot.ui.presentation.rl.is_window_ready", return_value=True), \
         patch("openpilot.starpilot.ui.presentation.rl.get_font_default", return_value=SimpleNamespace(texture=SimpleNamespace(id=99))), \
         patch("openpilot.starpilot.ui.presentation.rl.unload_font") as unload:
      with self.assertRaisesRegex(RuntimeError, "Unable to use shared font"):
        BitmapFonts(Profile.LARGE, Path("unused"),
                    shared_fonts={"Inter-Regular.fnt": cast("rl.Font", valid), "Inter-Medium.fnt": cast("rl.Font", invalid)})
      unload.assert_not_called()

  def test_configured_and_shared_gui_fonts_map_valid_weights_and_respect_overrides(self):
    class FakeWeight(StrEnum):
      NORMAL = "Inter-Regular.ttf"
      MEDIUM = "Inter-Medium.ttf"
      BOLD = "Inter-Bold.ttf"
      SEMI_BOLD = "Inter-SemiBold.ttf"
      UNIFONT = "unifont.otf"
      BROKEN = "Broken.ttf"
    good = [SimpleNamespace(texture=SimpleNamespace(id=i), glyphCount=100) for i in range(1, 6)]
    default_font = SimpleNamespace(texture=SimpleNamespace(id=99), glyphCount=95)
    weights = (FakeWeight.NORMAL, FakeWeight.MEDIUM, FakeWeight.BOLD, FakeWeight.SEMI_BOLD, FakeWeight.UNIFONT)
    fake_app = SimpleNamespace(loaded_fonts={**dict(zip(weights, good, strict=True)), FakeWeight.BROKEN: default_font})
    self.assertEqual(configured_font_directory({}), default_font_directory())
    self.assertEqual(configured_font_directory({"STARPILOT_UI_FONT_DIR": "/custom-fonts"}), Path("/custom-fonts"))
    with patch.dict(sys.modules, {"openpilot.system.ui.lib.application": SimpleNamespace(gui_app=fake_app)}), \
         patch("openpilot.starpilot.ui.presentation.rl.get_font_default", return_value=default_font):
      self.assertEqual(shared_gui_fonts(Path("/custom-override-fonts")), {})
      mapped = shared_gui_fonts(default_font_directory())
      fake_app.loaded_fonts = {}
      self.assertEqual(shared_gui_fonts(default_font_directory()), {})
    self.assertEqual(mapped, {
      "Inter-Regular.fnt": good[0],
      "Inter-Medium.fnt": good[1],
      "Inter-Bold.fnt": good[2],
      "Inter-SemiBold.fnt": good[3],
      "unifont.fnt": good[4],
    })

  def test_loaded_font_covers_non_ascii_and_falls_back_when_uncovered_or_explicit(self):
    borrowed = SimpleNamespace(texture=SimpleNamespace(id=5), glyphCount=4,
                               glyphs=[SimpleNamespace(value=ord(c)) for c in "Café"])
    fallback_atlas = SimpleNamespace(texture=SimpleNamespace(id=6), glyphCount=7,
                                     glyphs=[SimpleNamespace(value=ord(c)) for c in "Caféホーム"])
    fonts = object.__new__(BitmapFonts)
    fonts.profile = Profile.LARGE
    fonts._fonts = {"Inter-SemiBold.fnt": cast("rl.Font", borrowed)}
    fonts._borrowed_fonts = {"Inter-SemiBold.fnt"}
    fonts._headless_context = False
    fonts._codepoints = {}
    fonts._language_fonts = {}
    fonts._language_chars = set()
    fonts._resolved = {}
    fonts._measurements = {}
    fonts._vertical_ink = {}
    fonts._horizontal_ink = {}
    with patch("openpilot.starpilot.ui.presentation.multilang") as language, \
         patch("openpilot.starpilot.ui.presentation.rl.load_font_ex", return_value=fallback_atlas) as load, \
         patch("openpilot.starpilot.ui.presentation.rl.get_font_default", return_value=SimpleNamespace(texture=SimpleNamespace(id=99))), \
         patch("openpilot.starpilot.ui.presentation.rl.gen_texture_mipmaps"), \
         patch("openpilot.starpilot.ui.presentation.rl.set_texture_filter"), \
         patch("openpilot.starpilot.ui.presentation.rl.release_font_glyph_images"):
      language.language = "ja"
      self.assertIs(fonts._text_font("Café", FontRole.SEMI_BOLD), borrowed)
      load.assert_not_called()
      self.assertIs(fonts._text_font("Café", FontRole.SEMI_BOLD, fallback=True), fallback_atlas)
      self.assertEqual(load.call_count, 1)
      self.assertIs(fonts._text_font("ホーム", FontRole.SEMI_BOLD), fallback_atlas)

  def test_bundled_font_atlases_use_white_luminance_alpha_pngs(self):
    for name in ("DINish-Speed.png", "Sora-800.png"):
      with Image.open(default_font_directory() / name) as atlas:
        self.assertEqual(atlas.mode, "LA", name)
        self.assertTrue(np.all(np.asarray(atlas.getchannel("L")) == 255), name)


class TestLocalizedPresentation(unittest.TestCase):
  def test_measure_and_draw_use_the_same_translated_text_and_font(self):
    fonts = object.__new__(BitmapFonts)
    fonts.profile = Profile.COMPACT
    fonts._measurements = {}
    fonts._resolved = {}
    font = SimpleNamespace(texture=SimpleNamespace(id=44))
    with patch('openpilot.starpilot.ui.presentation.tr', side_effect=lambda text: {'Home': 'ホーム'}.get(text, text)), \
         patch.object(fonts, '_text_font', return_value=font) as select, \
         patch('openpilot.starpilot.ui.presentation.rl.measure_text_ex', return_value=SimpleNamespace(x=80, y=24)) as measure, \
         patch('openpilot.starpilot.ui.presentation.rl._orig_draw_text_ex', create=True) as draw:
      assert fonts.measure('Home', FontRole.NORMAL, 20).width == 80
      fonts.draw('Home', FontRole.NORMAL, 20, 10, 20)
      assert measure.call_args.args[1] == draw.call_args.args[1] == 'ホーム'
      assert select.call_args.args[:2] == ('ホーム', FontRole.NORMAL)
      fonts.draw('StarPilot', FontRole.BRAND, 20, 10, 20)
      assert draw.call_args.args[1] == 'StarPilot'

  def test_resolved_text_is_cached_per_language_and_never_retranslates_display_text(self):
    from openpilot.system.ui.lib.display_translation import DisplayText
    fonts = object.__new__(BitmapFonts)
    fonts.profile = Profile.LARGE
    fonts._resolved = {}
    font = SimpleNamespace(texture=SimpleNamespace(id=7))
    calls = []
    def translate(text):
      calls.append(text)
      return text if isinstance(text, DisplayText) else DisplayText({'Home': 'ホーム'}.get(text, text))
    with patch('openpilot.starpilot.ui.presentation.tr', side_effect=translate), \
         patch.object(fonts, '_text_font', return_value=font) as select, \
         patch('openpilot.starpilot.ui.presentation.multilang') as language:
      language.language = 'ja'
      assert fonts._resolve('Home', FontRole.NORMAL) == ('ホーム', font, 1., 0.)
      assert fonts._resolve('Home', FontRole.NORMAL)[0] == 'ホーム'
      assert calls == ['Home'] and select.call_count == 1
      # Final text equal to a cached source string keeps its own value.
      assert fonts._resolve(DisplayText('Home'), FontRole.NORMAL)[0] == 'Home'
      assert fonts._resolve('⠿ Grip', FontRole.NORMAL)[0] == ':: Grip'
      assert fonts._resolve('StarPilot', FontRole.BRAND)[0] == 'StarPilot'
      assert fonts._resolve('88', FontRole.SPEED)[2:] == (1.04, .85)
      assert fonts._resolve('88', FontRole.SPEED, fallback=True)[2:] == (1., 0.)
      before = len(calls)
      language.language = 'en'
      fonts._resolve('Home', FontRole.NORMAL)
      assert calls[before:] == ['Home']

  def test_native_language_font_uses_bundled_noto_and_releases_previous(self):
    fonts = object.__new__(BitmapFonts)
    old = SimpleNamespace(texture=SimpleNamespace(id=22), glyphCount=1)
    new = SimpleNamespace(texture=SimpleNamespace(id=23), glyphCount=5, glyphs=[SimpleNamespace(value=ord(c)) for c in 'ホーム保存'])
    fonts.profile = Profile.LARGE
    fonts._fonts = {}
    fonts._borrowed_fonts = set()
    fonts._language_fonts = {'vi': cast('rl.Font', old)}
    fonts._language_chars = set()
    fonts._headless_context = False
    fonts._measurements = {}
    fonts._vertical_ink = {}
    fonts._horizontal_ink = {}
    fonts._resolved = {}
    with patch('openpilot.starpilot.ui.presentation.multilang') as language, \
         patch('openpilot.starpilot.ui.presentation.rl.load_font_ex', return_value=new) as load, \
         patch('openpilot.starpilot.ui.presentation.rl.get_font_default', return_value=SimpleNamespace(texture=SimpleNamespace(id=99))), \
         patch('openpilot.starpilot.ui.presentation.rl.unload_font') as unload, \
         patch('openpilot.starpilot.ui.presentation.rl.gen_texture_mipmaps'), \
         patch('openpilot.starpilot.ui.presentation.rl.set_texture_filter'), \
         patch('openpilot.starpilot.ui.presentation.rl.release_font_glyph_images'):
      language.language = 'ja'
      assert fonts._text_font('ホーム', FontRole.NORMAL) is new
      assert load.call_args.args[0].endswith('NotoSansCJKjp-Regular.otf')
      unload.assert_called_once_with(old)
      assert fonts._language_fonts == {'ja': new}
      assert fonts._text_font('保存', FontRole.NORMAL) is new
      load.assert_called_once()

  def test_language_font_grows_when_later_text_has_new_characters(self):
    fonts = object.__new__(BitmapFonts)
    first, grown = (SimpleNamespace(texture=SimpleNamespace(id=i), glyphCount=len(chars), glyphs=[SimpleNamespace(value=ord(c)) for c in chars])
                    for i, chars in ((30, '72°F'), (31, 'Lead—72°F m/s²')))
    fonts.profile = Profile.LARGE
    fonts._fonts, fonts._borrowed_fonts = {}, set()
    fonts._language_fonts, fonts._language_chars, fonts._headless_context = {}, set(), False
    fonts._measurements, fonts._vertical_ink, fonts._horizontal_ink, fonts._resolved = {}, {}, {}, {}
    with patch('openpilot.starpilot.ui.presentation.multilang') as language, \
         patch('openpilot.starpilot.ui.presentation.rl.load_font_ex', side_effect=[first, grown]) as load, \
         patch('openpilot.starpilot.ui.presentation.rl.get_font_default', return_value=SimpleNamespace(texture=SimpleNamespace(id=99))), \
         patch('openpilot.starpilot.ui.presentation.rl.is_window_ready', return_value=True), \
         patch('openpilot.starpilot.ui.presentation.rl.rl_draw_render_batch_active') as flush, \
         patch('openpilot.starpilot.ui.presentation.rl.unload_font') as unload, \
         patch('openpilot.starpilot.ui.presentation.rl.gen_texture_mipmaps'), \
         patch('openpilot.starpilot.ui.presentation.rl.set_texture_filter'), \
         patch('openpilot.starpilot.ui.presentation.rl.release_font_glyph_images'):
      language.language = 'en'
      assert fonts._text_font('72°F', FontRole.NORMAL) is first
      fonts._resolved['72°F'] = ('72°F', first, 1., 0.)
      assert fonts._text_font('Lead — 2 m/s²', FontRole.NORMAL) is grown
      assert fonts._resolved == {}, 'cached text must not keep the unloaded atlas'
      codepoints = set(load.call_args.args[2].tolist())
      assert {ord('°'), ord('—'), ord('²')} <= codepoints
      flush.assert_called_once()
      unload.assert_called_once_with(first)
      assert fonts._text_font('— 72°F', FontRole.NORMAL) is grown
      assert load.call_count == 2

  def test_language_names_outside_the_language_font_use_their_own_font(self):
    def atlas(texture_id, chars):
      return SimpleNamespace(texture=SimpleNamespace(id=texture_id), glyphCount=len(chars),
                             glyphs=[SimpleNamespace(value=ord(c)) for c in chars])
    ascii_chars = ''.join(map(chr, range(32, 127)))
    inter, unifont = atlas(40, ascii_chars), atlas(41, ascii_chars + 'ภาษา')
    fonts = object.__new__(BitmapFonts)
    fonts.profile = Profile.LARGE
    fonts._fonts = {'Inter-Regular.fnt': inter, 'Inter-SemiBold.fnt': inter, 'unifont.fnt': unifont}
    fonts._borrowed_fonts, fonts._codepoints = set(), {}
    fonts._language_fonts, fonts._language_chars, fonts._headless_context = {}, set(), False
    fonts._language_name_fonts = {}
    fonts._measurements, fonts._vertical_ink, fonts._horizontal_ink, fonts._resolved = {}, {}, {}, {}
    # Raylib leaves codepoints the file lacks out of the atlas: Inter has no CJK/Thai, Noto JP no Thai or Cyrillic.
    files = {'Inter-Regular.ttf': ascii_chars + 'Українська', 'NotoSansCJKjp-Regular.otf': ascii_chars + 'ї日本語',
             'NotoSansCJKkr-Regular.otf': ascii_chars + '한국어', 'NotoSansThai-Regular.ttf': ascii_chars + 'ไทยภาษ',
             'NotoSansCJKtc-Regular.otf': ascii_chars + '中文（繁體）', 'NotoSansCJKsc-Regular.otf': ascii_chars + '中文（简体）'}
    loaded = iter(range(42, 99))
    file_of = {}

    def load_font_ex(path, size, codepoints, count):
      filename = path.rsplit('/', 1)[-1]
      font = atlas(next(loaded), ''.join(chr(c) for c in codepoints.tolist() if chr(c) in files[filename]))
      file_of[font.texture.id] = filename
      return font

    with patch('openpilot.starpilot.ui.presentation.multilang') as language, \
         patch('openpilot.starpilot.ui.presentation.rl.load_font_ex', side_effect=load_font_ex) as load, \
         patch('openpilot.starpilot.ui.presentation.rl.get_font_default', return_value=SimpleNamespace(texture=SimpleNamespace(id=99))), \
         patch('openpilot.starpilot.ui.presentation.rl.is_window_ready', return_value=False), \
         patch('openpilot.starpilot.ui.presentation.rl.unload_font'), \
         patch('openpilot.starpilot.ui.presentation.rl.gen_texture_mipmaps'), \
         patch('openpilot.starpilot.ui.presentation.rl.set_texture_filter'), \
         patch('openpilot.starpilot.ui.presentation.rl.release_font_glyph_images'):
      language.languages = {'English': 'en', 'Українська': 'uk', 'ไทย': 'th', '中文（繁體）': 'zh-CHT',
                            '中文（简体）': 'zh-CHS', '한국어': 'ko', '日本語': 'ja'}

      def drawn_with(text):
        font = fonts._text_font(text, FontRole.SEMI_BOLD)
        assert font is not unifont, text
        assert font.glyphCount and {g.value for g in font.glyphs} >= set(map(ord, text)), text
        return file_of[font.texture.id]

      language.language = 'en'
      assert drawn_with('日本語') == 'NotoSansCJKjp-Regular.otf'
      assert drawn_with('한국어') == 'NotoSansCJKkr-Regular.otf'
      assert drawn_with('ไทย') == 'NotoSansThai-Regular.ttf'
      assert drawn_with('中文（繁體）') == 'NotoSansCJKtc-Regular.otf'
      assert drawn_with('中文（简体）') == 'NotoSansCJKsc-Regular.otf'
      assert drawn_with('Українська') == 'Inter-Regular.ttf'
      loads = load.call_count
      assert drawn_with('日本語') == 'NotoSansCJKjp-Regular.otf'
      assert load.call_count == loads  # loaded once
      # text that is not a language name still falls back to unifont
      assert fonts._text_font('ภาษา', FontRole.NORMAL) is unifont

      language.language = 'ja'
      assert drawn_with('日本語') == 'NotoSansCJKjp-Regular.otf'
      assert fonts._text_font('日本語', FontRole.NORMAL) is fonts._language_fonts['ja']
      assert drawn_with('ไทย') == 'NotoSansThai-Regular.ttf'
      assert drawn_with('Українська') == 'Inter-Regular.ttf'

  def test_home_statistics_use_shared_localized_measurement_and_drawing(self):
    from unittest.mock import Mock
    from openpilot.starpilot.ui.home_stats import DriveStatsDashboard
    from openpilot.starpilot.ui.home_state import DriveStatsData, DriveSummary
    fonts = Mock(spec=BitmapFonts, font=Mock(side_effect=[object(), object(), object()]),
                 measure=Mock(return_value=SimpleNamespace(width=80, height=24)), draw=Mock())
    data = DriveStatsData(DriveSummary(), DriveSummary(), DriveSummary(), (), ())
    dashboard = DriveStatsDashboard(fonts, data)
    measured = dashboard._measure(dashboard._font_bold, 'PERSONAL RECORDS', 20)
    assert (measured.x, measured.y) == (80, 24)
    dashboard._draw_text(dashboard._font_bold, 'PERSONAL RECORDS', SimpleNamespace(x=10, y=20), 20, 0, 'color')
    fonts.measure.assert_called_once_with('PERSONAL RECORDS', FontRole.BOLD, 20)
    fonts.draw.assert_called_once_with('PERSONAL RECORDS', FontRole.BOLD, 20, 10, 20, 'color', spacing=0)


if __name__ == "__main__":
  unittest.main()
