import os
from pathlib import Path
import re


def use_controller_paths(root):
  from importlib import import_module
  for package in ("car", "controls", "controls.lib", "selfdrived"):
    directory = root / "openpilot/selfdrive" / package.replace(".", "/")
    if directory.is_dir():
      module = import_module(f"openpilot.selfdrive.{package}")
      module.__path__ = [str(directory), *module.__path__]


if (slot := os.environ.get("STARPILOT_ZEROG_SLOT")) and re.fullmatch("[a-f0-9]{64}", slot):
  use_controller_paths(Path("/data/starpilot/zerog/ports") / slot)
