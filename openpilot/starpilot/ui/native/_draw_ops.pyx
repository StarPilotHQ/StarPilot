# distutils: language = c++
# cython: language_level=3
"""Replays op lists of raw raylib calls in C, with the same arguments the ctypes calls pass."""
from cpython.long cimport PyLong_AsUnsignedLongLongMask, PyLong_AsUnsignedLongMask
from libc.stdint cimport uintptr_t

cdef extern from *:
  """
  #include <string.h>
  typedef struct { unsigned char r, g, b, a; } DrawOpsColor;
  typedef void (*draw_ops_shape)(void *, int, DrawOpsColor);
  typedef void (*draw_ops_color)(unsigned char, unsigned char, unsigned char, unsigned char);
  typedef void (*draw_ops_vertex)(float, float);
  typedef struct { PyObject_HEAD char *b_ptr; } DrawOpsData;
  static inline void *draw_ops_buffer(PyObject *o) { return ((DrawOpsData *)o)->b_ptr; }
  static inline void draw_ops_shape_call(uintptr_t f, void *points, int count, PyObject *colour) {
    DrawOpsColor c;
    memcpy(&c, ((DrawOpsData *)colour)->b_ptr, sizeof c);
    ((draw_ops_shape)f)(points, count, c);
  }
  static inline void draw_ops_color_call(uintptr_t f, unsigned char r, unsigned char g, unsigned char b, unsigned char a) {
    ((draw_ops_color)f)(r, g, b, a);
  }
  static inline void draw_ops_vertex_call(uintptr_t f, float x, float y) { ((draw_ops_vertex)f)(x, y); }
  """
  void *draw_ops_buffer(object o)
  void draw_ops_shape_call(uintptr_t f, void *points, int count, object colour)
  void draw_ops_color_call(uintptr_t f, unsigned char r, unsigned char g, unsigned char b, unsigned char a)
  void draw_ops_vertex_call(uintptr_t f, float x, float y)

cdef object _strip = None
cdef object _fan = None
cdef object _color = None
cdef object _vertex = None
cdef object _colour_type = None
cdef object _array_type = None
cdef uintptr_t _strip_at = 0
cdef uintptr_t _fan_at = 0
cdef uintptr_t _color_at = 0
cdef uintptr_t _vertex_at = 0


def address(data) -> int:
  """The buffer address a ctypes object holds, as read here (checked against ctypes.addressof before use)."""
  return <uintptr_t>draw_ops_buffer(data)


def bind(strip, uintptr_t strip_at, fan, uintptr_t fan_at, color, uintptr_t color_at, vertex, uintptr_t vertex_at,
         colour_type, array_type) -> None:
  """The ctypes functions an op may name, their C addresses, the Color struct type and the point buffer type."""
  global _strip, _fan, _color, _vertex, _colour_type, _array_type, _strip_at, _fan_at, _color_at, _vertex_at
  _strip, _fan, _color, _vertex, _colour_type, _array_type = strip, fan, color, vertex, colour_type, array_type
  _strip_at, _fan_at, _color_at, _vertex_at = strip_at, fan_at, color_at, vertex_at


def run(list ops) -> None:
  """Each (function, *args) op in order: strip and fan calls in C, anything else through Python."""
  cdef object item, f, p
  cdef tuple op
  cdef void *points
  for item in ops:
    if type(item) is tuple and len(<tuple>item) == 4:
      op = <tuple>item
      f = op[0]
      if (f is _strip or f is _fan) and type(op[3]) is _colour_type and type(op[2]) is int:
        p = op[1]
        if type(p) is int:
          points = <void *><uintptr_t>PyLong_AsUnsignedLongLongMask(p)
        elif isinstance(p, _array_type):
          points = draw_ops_buffer(p)
        else:
          if f(*op[1:]):
            return
          continue
        draw_ops_shape_call(_strip_at if f is _strip else _fan_at, points, <int>PyLong_AsUnsignedLongMask(op[2]), op[3])
        continue
    if item[0](*item[1:]):
      return


def emit(list calls) -> None:
  """rlColor4ub and rlVertex2f calls in C, anything else through Python."""
  cdef object item, f
  cdef tuple op
  cdef Py_ssize_t n
  for item in calls:
    if type(item) is tuple and len(<tuple>item) > 0:
      op = <tuple>item
      n = len(op)
      f = op[0]
      if f is _vertex and n == 3 and type(op[1]) is float and type(op[2]) is float:
        draw_ops_vertex_call(_vertex_at, <float><double>op[1], <float><double>op[2])
        continue
      if f is _color and n == 5 and type(op[1]) is int and type(op[2]) is int and type(op[3]) is int and type(op[4]) is int:
        draw_ops_color_call(_color_at, <unsigned char>PyLong_AsUnsignedLongMask(op[1]), <unsigned char>PyLong_AsUnsignedLongMask(op[2]),
                            <unsigned char>PyLong_AsUnsignedLongMask(op[3]), <unsigned char>PyLong_AsUnsignedLongMask(op[4]))
        continue
    if item[0](*item[1:]):
      return
