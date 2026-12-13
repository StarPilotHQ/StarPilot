from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from openpilot.system.ui.lib import application


def _make_app() -> application.GuiApplication:
  with patch.object(application, "PC", False), \
       patch.object(application.GuiApplication, "_set_log_callback"):
    return application.GuiApplication(width=2160, height=1080)


class TestApplicationFonts(unittest.TestCase):
  def test_load_fonts_uses_active_locale_covers_english_punctuation_and_releases_glyphs(self):
    app = _make_app()
    loaded: list[tuple[str, int, set[str]]] = []
    next_id = 1

    def fake_load(path, size, codepoints, count):
      nonlocal next_id
      assert count == len(codepoints)
      loaded.append((Path(path).name, size, set(map(chr, codepoints))))
      font = SimpleNamespace(texture=SimpleNamespace(id=next_id), glyphCount=count)
      next_id += 1
      return font

    fake_lang = SimpleNamespace(language="en", languages={"English": "en", "日本語": "ja"},
                                requires_font_fallback=lambda: False)
    with patch.object(application, "multilang", fake_lang), \
         patch.object(application.rl, "load_font_ex", side_effect=fake_load), \
         patch.object(application.rl, "gen_texture_mipmaps") as mipmaps, \
         patch.object(application.rl, "set_texture_filter") as set_filter, \
         patch.object(application.rl, "release_font_glyph_images") as release:
      app._load_fonts()

    self.assertEqual(len(loaded), len(application.FontWeight))
    inter_loads = [entry for entry in loaded if entry[0] != application.FontWeight.UNIFONT]
    unifont_loads = [entry for entry in loaded if entry[0] == application.FontWeight.UNIFONT]
    self.assertEqual(len(unifont_loads), 1)
    self.assertEqual(unifont_loads[0][1], 16)
    self.assertTrue(all(size == 200 for _, size, _ in inter_loads))
    # English UI punctuation & math glyphs must be present without loading German/Cyrillic/Vietnamese .po files.
    self.assertTrue(set("²·—’“”…→−") <= app.font_chars)
    self.assertNotIn("ä", app.font_chars)
    self.assertNotIn("Я", app.font_chars)
    self.assertEqual(mipmaps.call_count, len(inter_loads))
    self.assertEqual(set_filter.call_count, len(inter_loads))
    self.assertEqual(release.call_count, len(loaded))

  def test_live_language_switch_uses_fallback_atlas_without_leaking_and_returns_to_inter(self):
    app = _make_app()
    next_id = 1
    calls: list[tuple[str, int]] = []

    def fake_load(path, size, codepoints, count):
      nonlocal next_id
      calls.append((Path(path).name, size))
      font = SimpleNamespace(texture=SimpleNamespace(id=next_id), glyphCount=count)
      next_id += 1
      return font

    fake_lang = SimpleNamespace(language="en", languages={"English": "en", "Deutsch": "de", "Українська": "uk", "日本語": "ja"},
                                requires_font_fallback=lambda: fake_lang.language in application.NOTO_FONTS)
    with patch.object(application, "gui_app", app), \
         patch.object(application, "multilang", fake_lang), \
         patch.object(application.rl, "load_font_ex", side_effect=fake_load), \
         patch.object(application.rl, "gen_texture_mipmaps"), \
         patch.object(application.rl, "set_texture_filter"), \
         patch.object(application.rl, "release_font_glyph_images"), \
         patch.object(application.rl, "rl_draw_render_batch_active") as flush, \
         patch.object(application.rl, "unload_font") as unload:
      app._load_fonts()
      bold = app.font(application.FontWeight.BOLD)
      self.assertIs(application.font_fallback(bold), bold)

      # Switching to an uncovered Latin locale routes to a single 48px Inter fallback atlas.
      fake_lang.language = "de"
      de_font = application.font_fallback(bold)
      self.assertIsNot(de_font, bold)
      self.assertEqual(calls[-1], (application.FontWeight.NORMAL, 48))
      flush.assert_not_called()
      unload.assert_not_called()

      # Switching again flushes the batch and unloads the previous fallback (zero VRAM leak).
      fake_lang.language = "uk"
      uk_font = application.font_fallback(bold)
      self.assertIsNot(uk_font, de_font)
      self.assertEqual(calls[-1], (application.FontWeight.NORMAL, 48))
      flush.assert_called_once()
      unload.assert_called_once_with(de_font)

      # Switching to CJK routes to Noto and unloads the Ukrainian fallback.
      fake_lang.language = "ja"
      ja_font = application.font_fallback(bold)
      self.assertEqual(calls[-1], (application.NOTO_FONTS["ja"], 48))
      self.assertEqual(flush.call_count, 2)
      self.assertEqual(unload.call_args.args[0], uk_font)

      # Text the startup atlas draws (numbers, units, untranslated English) keeps its own weight in CJK;
      # only text with characters outside it uses the fallback atlas.
      self.assertIs(application.font_fallback(bold, "35 m"), bold)
      self.assertIs(application.font_fallback(bold, "Galaxy\nStable"), bold)
      self.assertIs(application.font_fallback(bold, "35 メートル"), ja_font)
      self.assertIs(application.font_fallback(bold), ja_font)
      # The language picker draws each name with its own language's font, one atlas per file, never swapped.
      loads = len(calls)
      names = {name: app.language_name_font(code) for name, code in fake_lang.languages.items()}
      self.assertEqual(calls[loads:], [(application.FontWeight.MEDIUM, 200), (application.NOTO_FONTS["ja"], 200)])
      self.assertIs(names["English"], names["Українська"])
      for name, font in names.items():
        self.assertIs(application.font_fallback(font, name), font, name)
        self.assertIs(application.font_fallback(font), font, name)

      # Switching back to startup locale returns immediately to the original 200px Inter weight.
      fake_lang.language = "en"
      self.assertIs(application.font_fallback(bold), bold)

      # Unloading assets frees textures, Inter/Unifont fonts, and active fallback font.
      texture = application.rl.Texture(id=77)
      app._textures["sample"] = texture
      with patch.object(application.rl, "unload_texture") as unload_texture:
        app.unload_assets()
      unload_texture.assert_called_once_with(texture)
      unloaded_fonts = [call.args[0] for call in unload.call_args_list]
      self.assertIn(bold, unloaded_fonts)
      self.assertIn(ja_font, unloaded_fonts)
      self.assertIn(names["日本語"], unloaded_fonts)
      self.assertFalse(app.is_language_name_font(names["日本語"]))
      self.assertEqual(app.loaded_fonts, {})
      self.assertEqual(app.font_chars, set())
      self.assertFalse(app.needs_language_fallback())


if __name__ == "__main__":
  unittest.main()
