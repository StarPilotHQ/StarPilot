from types import SimpleNamespace

from opendbc.car.hyundai.canfd_owner import STOCK_SLC_MARKER
from opendbc.car.hyundai.canfd_stock_aol import stock_slc_owner, stock_slc_selected
from opendbc.car.hyundai.values import CAR
from opendbc.car.structs import CarParams


def i30_cp(param, *, long=False, pcm=True, experience=0):
  safety = SimpleNamespace(safetyModel=CarParams.SafetyModel.hyundai, safetyParam=param)
  return SimpleNamespace(brand='hyundai', carFingerprint=CAR.HYUNDAI_I30_2026, pcmCruise=pcm,
                         openpilotLongitudinalControl=long, alternativeExperience=experience, safetyConfigs=[safety])


def test_i30_stock_slc_owner_and_selection():
  assert stock_slc_owner(i30_cp(0x6200)) == 0
  assert not stock_slc_selected(i30_cp(0x6200))
  assert stock_slc_owner(i30_cp(0x6200 | STOCK_SLC_MARKER)) == 0
  assert stock_slc_selected(i30_cp(0x6200 | STOCK_SLC_MARKER))
  for cp in (i30_cp(0x6200, long=True), i30_cp(0x6200, pcm=False), i30_cp(0x6200, experience=32), i30_cp(0x6201)):
    assert stock_slc_owner(cp) is None
    assert not stock_slc_selected(cp)
