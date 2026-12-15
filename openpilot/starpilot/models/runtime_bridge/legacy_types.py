"""Type-only facets of the selected, pinned 9d runtime's legacy APIs."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
  from pickle import PickleBuffer
  from tinygrad.device import BufferSpec
  from tinygrad.dtype import DType
  from tinygrad.uop.ops import UOp


class LegacyBuffer(Protocol):
  @property
  def nbytes(self) -> int: ...
  def copy_from(self, src: LegacyBuffer) -> LegacyBuffer: ...
  def view(self, size: int, dtype: DType, offset: int) -> LegacyBuffer: ...
  def ensure_allocated(self) -> LegacyBuffer: ...
  def as_memoryview(self, allow_zero_copy: bool = False) -> memoryview: ...


class LegacyBufferFactory(Protocol):
  def __call__(self, device: str, size: int, dtype: DType, *, options: BufferSpec | None = None,
               initial_value: bytes | PickleBuffer | None = None, preallocate: bool = False) -> LegacyBuffer: ...


class LegacyUOpFactory(Protocol):
  def from_buffer(self, opaque: LegacyBuffer, device: str | tuple[str, ...] | None = None) -> UOp: ...


class LegacyCall(Protocol):
  def call(self, *srcs: UOp, ret_dtype: DType | None = None) -> UOp: ...


class LegacyHCQModule(Protocol):
  lower_and_compile: Callable[[UOp], UOp]


class LegacyJitModule(Protocol):
  def compile_linear(self, linear: UOp, *, beam: int, cache: bool, input_uops: list[UOp]) -> UOp: ...

  CapturedJit: Callable[[None, UOp, list[str | int], list], Callable[[list[UOp], dict[str, int]], None]]


class LegacyPersistentUnpickler(Protocol):
  persistent_load: Callable[[tuple[int, DType, int]], LegacyBuffer]
