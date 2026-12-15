import ctypes
import unittest

from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber


class TestDrawOps(unittest.TestCase):
  def test_replays_ops_with_the_ctypes_arguments(self):
    try:
      from openpilot.starpilot.ui.native import _draw_ops
    except ImportError:
      self.skipTest("op replayer not built")
    calls = []
    shape = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ber._CColor)
    strip = shape(lambda p, n, c: calls.append(("strip", p, n, (c.r, c.g, c.b, c.a))))
    fan = shape(lambda p, n, c: calls.append(("fan", p, n, (c.r, c.g, c.b, c.a))))
    colour = ctypes.CFUNCTYPE(None, *[ctypes.c_ubyte] * 4)(lambda *rgba: calls.append(("colour", rgba)))
    vertex = ctypes.CFUNCTYPE(None, ctypes.c_float, ctypes.c_float)(lambda x, y: calls.append(("vertex", x, y)))
    at = lambda f: ctypes.cast(f, ctypes.c_void_p).value  # noqa: E731
    _draw_ops.bind(strip, at(strip), fan, at(fan), colour, at(colour), vertex, at(vertex), ber._CColor, ctypes.Array)
    try:
      points = (ctypes.c_float * 8)(0, 1, 2, 3, 4, 5, 6, 7)
      ops = [(strip, points, 4, ber._CColor(1, 2, 3, 4)), (fan, ctypes.addressof(points) + 8, 3, ber._CColor(5, 6, 7, 8)),
             (lambda *a: calls.append(("other", a)), 1, 2), (ber._keep, points)]
      layer = [(colour, 9, 10, 11, 300), (vertex, 1.5, -2.25), (vertex, 3, 4.0)]
      _draw_ops.run(ops)
      _draw_ops.emit(layer)
      native = calls[:]
      calls.clear()
      for op in ops + layer:
        op[0](*op[1:])
      self.assertEqual(native, calls)
      self.assertEqual(len(native), 6)
    finally:
      ber._draw_ops = ber._bind_draw_ops()


if __name__ == "__main__":
  unittest.main()
