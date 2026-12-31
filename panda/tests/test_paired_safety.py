from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("mcu", ["STM32F4", "STM32H7"])
def test_paired_safety(tmp_path, mcu):
  panda = Path(__file__).resolve().parents[1]
  flags = ["cc", "-DALLOW_DEBUG", f"-D{mcu}", "-I.", "-I../opendbc_repo", "-O2", "-fsingle-precision-constant", "-fno-builtin"]
  secondary = tmp_path / "secondary.o"
  test = tmp_path / "paired"
  subprocess.run([*flags, "-c", "board/secondary.c", "-o", secondary], cwd=panda, check=True)
  subprocess.run(["objcopy", "--keep-global-symbol=dual_secondary", secondary], check=True)
  subprocess.run([*flags, "tests/paired_safety.c", secondary, "-o", test], cwd=panda, check=True)
  for case in ("ordinary", "radar", "bolt", "state", "ford", "setup", "speed", "speed2", "curvature", "pinion"):
    subprocess.run([test, case], check=True)
