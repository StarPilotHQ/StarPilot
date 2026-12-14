from openpilot.starpilot.render_objects import student as s, detect, daemon
import numpy as np
import pytest

LB = detect.Letterbox(640, 384, 1., 1.)

def head():
  arr = np.full(s.OUTPUT, -30, np.float32)
  arr[:, :, 12:] = 1
  return arr

@pytest.mark.parametrize('c', range(12))
def test_classes_and_mapping(c):
  p = head()
  p[0, 80 * 25 + 40, c] = 4
  out = s.decode(p, LB, 384)
  if c in range(6, 10):
    assert not out
  else:
    assert len(out) == 1
    assert out[0].cls == (3 if c >= 10 else c)
    assert tuple(out[0][2:6]) == (312, 192, 328, 208)
    assert out[0].lamp == {10: 1, 11: 2}.get(c, 0)

def test_signals_merge_before_nms():
  p = head()
  p[0, 80 * 24 + 40, 10] = 5
  p[0, 3840 + 40 * 12 + 20, 11] = 4
  p[0, 3840 + 40 * 12 + 20, 12:] = .5
  p[0, 4800 + 20 * 6 + 10, 3] = 3
  p[0, 4800 + 20 * 6 + 10, 12:] = .25
  out = s.decode(p, LB, 384)
  assert len(out) == 1 and out[0].cls == 3
  assert s.strides().flags.writeable is False

def test_bad_data():
  p = head()
  p[0, 0, 3] = np.nan
  p[0, 100, 3] = np.inf
  p[0, 200, 3] = 4
  p[0, 200, 13] = np.nan
  assert not s.decode(p, LB, 384)
  for bad in (p.astype(np.float16), p[:, :-1], p[:, :, :-1]):
    with pytest.raises(ValueError):
      s.decode(bad, LB, 384)

@pytest.mark.parametrize('shape', [(760,1344), (384,640), (800,640)])
def test_padded_camera(shape):
  cv = pytest.importorskip('cv2')
  h, w = shape
  rng = np.random.default_rng(1812)
  y = rng.integers(0, 256, (h, w+64), dtype=np.uint8)[:, :w]
  uv = rng.integers(0, 256, (h//2, w//2+32, 2), dtype=np.uint8)[:, :w//2]
  dst = np.zeros(s.INPUT, np.uint8)
  lb = s.encode(y, uv, dst)
  ys = cv.resize(y, (lb.width,lb.height), interpolation=cv.INTER_AREA)
  uvs = cv.resize(uv, (lb.width//2,lb.height//2), interpolation=cv.INTER_AREA)
  view = s.Regions(dst, lb)
  bgr = cv.cvtColorTwoPlane(ys, uvs, cv.COLOR_YUV2BGR_NV12).transpose(2,0,1)
  np.testing.assert_array_equal(view[0,:,0:lb.height,0:lb.width], bgr)
  np.testing.assert_array_equal(view[0,:,3:14,11:27], bgr[:,3:14,11:27])
  with pytest.raises(ValueError):
    _ = view[0,:,-1:4,2:3]
  with pytest.raises(ValueError):
    s.encode(y, uv[:-1], dst)
  assert (dst[0,:4,lb.height//2:] == 114).all()
  assert (dst[0,4:,:,lb.width//2:] == 128).all()

def test_readback_dispatch():
  from types import SimpleNamespace
  value = lambda x: SimpleNamespace(numpy=lambda:x)
  runner = object.__new__(daemon.Runner)
  runner.values = dict(cls=value('cls'),reg=value('reg'),packed=value('packed'))
  runner.student=False
  assert runner.result() == ('cls','reg')
  runner.student=True
  assert runner.result() == ('packed',None)

from openpilot.starpilot.render_objects.timings import Receiver,CAP
from openpilot.starpilot.render_objects.channel import Frame
def feed(r,t,p=None):
 r.frame(p,t,True,False,False,.55,drawn_at=t)
def test_freshness():
 r=Receiver()
 a=Frame(1000000000,1,False,(),.15,())
 b=Frame(1450000000,2,True,(),.1,())
 for at,p in [(0.,None),(1.,a),(1.05,a),(1.15,a),(1.45,b),(2.7,None)]:
  feed(r,at,p)
 q=r.summary()
 assert q['object_packets']==q['empty_packets']==1
 assert q['object_fresh_250_pct']==33.3
 assert q['object_window_gap_ms']==1700
 r.reset()
 feed(r,2.8,a)
 feed(r,3.8)
 q=r.summary()
 assert q['object_packets']==0 and q['object_window_gap_ms']==1000 and q['object_fresh_250_pct']==0.
def test_packets_beyond_ring():
 r=Receiver()
 for i in range(1,1001):feed(r,i,Frame(i*10**9,i,False,(),.12,()))
 q=r.summary()
 assert q['new_packets_sampled']==CAP and q['object_packets']==1000
 assert q['object_window_gap_ms']==1000 and q['object_fresh_250_pct']==100.
def test_future_and_stale():
 r=Receiver()
 for i in range(1,4):feed(r,i,Frame((i+1)*10**9,i,False,(),.05,()))
 assert r.summary()['object_fresh_250_pct']==0

def test_draw_age_includes_repeated_frames():
 r=Receiver()
 p=Frame(10**9,1,False,(),.2,())
 for t in (0.9,1.,1.05,1.3):feed(r,t,p)
 feed(r,1.4,Frame(10**9,2,True,(),.1,()))
 feed(r,1.5)
 q=r.summary()
 assert q['object_draw_samples']==3 and q['object_draw_ms_p50_p95_max']==[250.,500.,500.]
 assert q['object_fresh_250_pct']==33.3
 r.reset()
 assert r.summary()['object_draw_ms_p50_p95_max'] is None
 for i in range(CAP+12):feed(r,1.0+i/1000,p)
 assert r.summary()['object_draw_samples']==CAP
 assert r.summary()['object_packets']==0
