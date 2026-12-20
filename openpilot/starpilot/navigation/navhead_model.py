import math
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view as swv


def gelu(x):
  return 0.5 * x * (1 + _erf(x / math.sqrt(2)))


def _erf(x):
  s = np.sign(x)
  x = np.abs(x)
  t = 1 / (1 + 0.3275911 * x)
  y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-x * x)
  return s * y


def conv(x, w, b, stride, pad):
  x = np.pad(x, ((0, 0), (pad, pad), (pad, pad)))
  k = w.shape[-1]
  win = swv(x, (k, k), axis=(1, 2))[:, ::stride, ::stride]
  return np.einsum('chwij,ocij->ohw', win, w, optimize=True) + b[:, None, None]


class NavHead:
  def __init__(self, path):
    with np.load(path) as weights:
      self.w = {k: v.astype(np.float32) for k, v in weights.items()}

  def __call__(self, hid, mp, aux):
    w = self.w
    h = (hid - hid.mean()) / np.sqrt(hid.var() + 1e-5) * w['h_0_weight'] + w['h_0_bias']
    h = gelu(w['h_2_weight'] @ h + w['h_2_bias'])
    m = mp[None].astype(np.float32) / 255.0
    for i, (s, p) in zip((0, 2, 4, 6), ((2, 2), (2, 1), (2, 1), (2, 1)), strict=True):
      m = gelu(conv(m, w[f'm_{i}_weight'], w[f'm_{i}_bias'], s, p))
    m = gelu(w['m_9_weight'] @ m.reshape(-1) + w['m_9_bias'])
    x = gelu(w['x_0_weight'] @ aux + w['x_0_bias'])
    z = np.concatenate([h, m, x])
    z = gelu(w['t_0_weight'] @ z + w['t_0_bias'])
    z = gelu(w['t_3_weight'] @ z + w['t_3_bias'])
    path = (w['o_path_weight'] @ z + w['o_path_bias']).reshape(20, 3)
    return path, w['o_dir_weight'] @ z + w['o_dir_bias'], float((w['o_ds_weight'] @ z + w['o_ds_bias'])[0])


def aux_vec(v, lat_off, dhead_rad, valid):
  return np.array([v / 20, lat_off / 10, math.sin(dhead_rad), math.cos(dhead_rad) * valid, valid], np.float32)
