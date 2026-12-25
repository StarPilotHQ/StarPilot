"""KiaPilot modular StarPort Android Auto UI for 2022 Kia EV6 (8:3 ultrawide)."""

from __future__ import annotations

import os
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
EV6_REAR_ASSET = ASSETS_DIR / "ev6_yacht_blue_rear.png"

# Enabled by default on the KiaPilot fork; set KIAPILOT_UI=0 to fall back to stock StarPort.
def kiapilot_ui_enabled() -> bool:
  return os.environ.get("KIAPILOT_UI", "1").strip().lower() not in ("0", "false", "no", "off")
