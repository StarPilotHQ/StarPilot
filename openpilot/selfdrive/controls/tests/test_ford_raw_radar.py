from types import SimpleNamespace as NS
from typing import cast

from openpilot.cereal.messaging import SubMaster

from opendbc.car.ford.radar_interface import RAW_RADAR_TRACK_ID_BASE
from opendbc.car.structs import car
from openpilot.selfdrive.controls.radard import RADAR_TO_CAMERA, RAW_HOLD_LOOSE_FRAMES, RAW_TRACK_MIN_CNT, RadarD

RAW = RAW_RADAR_TRACK_ID_BASE


class SM:
  def __init__(self):
    self.data = {}
    self.seen = {'modelV2': True, 'carState': True}
    self.recv_frame = {'carState': 0}
    self.logMonoTime = {'modelV2': 0}

  def __getitem__(self, key):
    return self.data[key]

  def all_checks(self):
    return True


def model_lead(prob=0., d=0., y=0., v=0.):
  return NS(prob=prob, x=[d + RADAR_TO_CAMERA] * 6, y=[-y] * 6, v=[v] * 6, a=[0.] * 6,
            xStd=[1.] * 6, yStd=[1.] * 6, vStd=[1.] * 6, aStd=[1.] * 6)


def radar_data(points):
  msg = car.RadarData.new_message()
  pts = msg.init('points', len(points))
  for dst, (track_id, d_rel, y_rel, v_rel) in zip(pts, points, strict=True):
    dst.trackId, dst.dRel, dst.yRel, dst.vRel = track_id, d_rel, y_rel, v_rel
  return msg.as_reader()


def run(points, lead=None, v_ego=20., frames=RAW_TRACK_MIN_CNT + 1, ford_raw=True, raw_lead=True):
  rd = RadarD(ford_raw_radar=ford_raw, ford_raw_lead=raw_lead)
  sm = SM()
  sm.data['carState'] = NS(vEgo=v_ego)
  sm.data['modelV2'] = NS(velocity=NS(x=[v_ego]), leadsV3=[lead or model_lead(), model_lead()])
  rr = radar_data(points)
  for _ in range(frames):
    sm.recv_frame['carState'] += 1
    rd.update(cast(SubMaster, sm), rr)
  return rd


def test_raw_ranges_a_vision_only_lead():
  lead = run([(RAW + 1, 60., 0.3, 0.)], model_lead(1., 50., 0.2, 20.)).radar_state.leadOne
  assert lead.present and lead.radar and lead.radarTrackId == RAW + 1 and abs(lead.dRel - 60.) < 1e-3


def test_held_raw_track_lets_go_when_vision_moves_to_another_car():
  rd = run([(RAW + 1, 52., 0., 0.)], model_lead(1., 50., 0., 20.))
  assert rd.radar_state.leadOne.radarTrackId == RAW + 1
  sm = SM()
  sm.data['carState'] = NS(vEgo=20.)
  sm.data['modelV2'] = NS(velocity=NS(x=[20.]), leadsV3=[model_lead(1., 80., 0., 20.), model_lead()])
  rr = radar_data([(RAW + 1, 52., 0., 0.)])
  held = []
  for _ in range(RAW_HOLD_LOOSE_FRAMES + 1):
    rd.update(sm, rr)
    held.append(rd.radar_state.leadOne.radar)
  assert all(held[:-1]) and not held[-1]
  assert abs(rd.radar_state.leadOne.dRel - 80.) < 1e-3


def test_raw_never_creates_a_lead():
  rd = run([(RAW + 1, 30., 0., 0.)])
  assert not rd.radar_state.leadOne.present and not rd.radar_state.leadTwo.present


def test_raw_never_feeds_the_low_speed_override():
  lead = run([(RAW + 1, 6., 0., -1.)], v_ego=1.).radar_state.leadOne
  assert not lead.present
  lead = run([(1, 6., 0., -1.)], v_ego=1.).radar_state.leadOne
  assert lead.present and lead.radarTrackId == 1


def test_ford_target_is_preferred_and_unchanged():
  lead = run([(1, 52., 0., 0.), (RAW + 1, 60., 0., 0.)], model_lead(1., 50., 0., 20.)).radar_state.leadOne
  assert lead.radarTrackId == 1 and abs(lead.dRel - 52.) < 1e-3


def test_raw_track_must_be_mature_and_beside_the_vision_lead():
  lead = run([(RAW + 1, 55., 0., 0.)], model_lead(1., 50., 0., 20.), frames=RAW_TRACK_MIN_CNT - 1).radar_state.leadOne
  assert lead.present and not lead.radar
  lead = run([(RAW + 1, 55., 3.0, 0.)], model_lead(1., 50., 0., 20.)).radar_state.leadOne
  assert lead.present and not lead.radar


def test_ford_target_in_the_same_direction_vetoes_a_disagreeing_raw_track():
  lead = run([(1, 80., 0.5, 0.), (RAW + 1, 55., 0., 0.)], model_lead(1., 50., 0., 20.)).radar_state.leadOne
  assert lead.present and not lead.radar


def test_without_raw_lead_raw_points_stay_out_of_leads_and_tracks():
  rd = run([(RAW + 1, 60., 0.3, 0.), (RAW + 2, 6., 0., -1.)], model_lead(1., 50., 0.2, 20.), raw_lead=False)
  lead = rd.radar_state.leadOne
  assert lead.present and not lead.radar and abs(lead.dRel - 50.) < 1e-3
  assert rd.raw_tracks == {} and all(i < RAW for i in rd.tracks)
  assert not run([(RAW + 2, 6., 0., -1.)], v_ego=1., raw_lead=False).radar_state.leadOne.present


def test_raw_lead_is_lightning_only():
  from opendbc.car.ford.radar_interface import raw_radar_enabled, raw_radar_lead_enabled
  from opendbc.car.ford.tests.test_raw_radar import params
  from opendbc.car.ford.values import CAR
  lightning, mach_e = params(CAR.FORD_F_150_LIGHTNING_MK1), params(CAR.FORD_MUSTANG_MACH_E_MK1)
  assert raw_radar_lead_enabled(lightning)
  assert raw_radar_enabled(mach_e) and not raw_radar_lead_enabled(mach_e)


def test_other_cars_are_unchanged():
  lead = run([(RAW + 1, 6., 0., -1.)], v_ego=1., ford_raw=False).radar_state.leadOne
  assert lead.present and lead.radarTrackId == RAW + 1
  assert run([(RAW + 1, 6., 0., -1.)], v_ego=1., ford_raw=False).raw_tracks == {}
