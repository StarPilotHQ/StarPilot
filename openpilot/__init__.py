import os as _os

if _os.environ.get("STARPILOT_ZEROG_SLOT"):
  from openpilot.starpilot.software.zerog_hooks import install as _install
  _install(_os.environ["STARPILOT_ZEROG_SLOT"])
