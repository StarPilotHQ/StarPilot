import os

from openpilot.starpilot.system.starport.frame_source import FORMAT_NV12, FrameConsumer, FrameProducer, FrameRequest, luma_summary


def test_retained_views_survive_reuse_and_restart(tmp_path):
  path = str(tmp_path / "frames")
  request = FrameRequest(16, 16, 0, 0, 33333)
  consumer = FrameConsumer(path, borrow_frames=True)
  producer = FrameProducer(path)
  consumer.configure(request)
  consumer.demand()
  assert producer.pending_request() == request

  def publish(value):
    return producer.publish(request, bytes([value]) * 384, value, FORMAT_NV12)

  held = []
  for value in range(3):
    assert publish(value)
    frame = consumer.latest()
    assert luma_summary(frame, 0, 0, 16, 16)["mean"] == value  # ty: ignore[invalid-argument-type]
    held.append(frame.data[:])  # ty: ignore[missing-union-attribute]

  assert not publish(3)
  del held[0]
  assert consumer.latest() is None
  assert publish(4)
  assert all(view == bytes([value]) * 384 for value, view in enumerate(held, 1))
  replacement = FrameConsumer(path, borrow_frames=True)
  consumer.close()
  replacement.configure(request)
  replacement.demand()
  producer.close()
  producer = FrameProducer(path)
  assert producer.pending_request() == request
  assert publish(9)
  assert replacement.latest().data == bytes([9]) * 384  # ty: ignore[missing-union-attribute]
  assert held[0] == bytes([1]) * 384
  producer.close()
  replacement.close()


def test_a_second_close_leaves_a_reused_descriptor_open(tmp_path):
  consumer = FrameConsumer(str(tmp_path / "frames"), borrow_frames=True)
  number = consumer.fd
  consumer.close()
  other = os.open(tmp_path, os.O_RDONLY)
  try:
    assert other == number
    consumer.close()
    os.fstat(other)
  finally:
    os.close(other)
