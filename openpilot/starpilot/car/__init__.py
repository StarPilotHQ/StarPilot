import os
from pathlib import Path
import re

if (slot := os.environ.get("STARPILOT_ZEROG_SLOT")) and re.fullmatch("[a-f0-9]{64}", slot):
  overlay = Path("/data/starpilot/zerog/ports") / slot / "openpilot/starpilot/car"
  if overlay.is_dir():
    __path__.insert(0, str(overlay))
