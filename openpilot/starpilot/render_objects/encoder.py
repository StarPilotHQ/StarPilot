import ctypes as ct
import numpy as np

class Encoder:
  def __init__(self, library):
    self.lib = ct.CDLL(str(library))
    self.call = self.lib.encode1814
    self.call.argtypes = [ct.c_void_p, ct.c_size_t]*4
    self.call.restype = ct.c_int
    self.scratch = np.empty((543,640),np.uint8)

  def encode(self, y, uv, out):
    arrays = y,uv,out,self.scratch
    if any(type(a) is not np.ndarray or a.dtype != np.uint8 for a in arrays):
      raise ValueError('uint8 arrays required')
    if y.shape != (760,1344) or uv.shape != (380,672,2) or y.strides[1:] != (1,) or uv.strides[1:] != (2,1):
      raise ValueError('camera layout')
    if not all(1344 <= a.strides[0] <= 16384 for a in (y,uv)):
      raise ValueError('camera stride')
    if out.shape != (1,6,192,320) or self.scratch.shape != (543,640):
      raise ValueError('output layout')
    for a in (out,self.scratch):
      if not a.flags.c_contiguous or not a.flags.writeable or any(np.may_share_memory(a,b) for b in arrays if b is not a):
        raise ValueError('buffer overlap or layout')
    if self.call(y.ctypes.data,y.strides[0],uv.ctypes.data,uv.strides[0],self.scratch.ctypes.data,self.scratch.nbytes,out.ctypes.data,out.nbytes):
      raise RuntimeError('encoder failed')
