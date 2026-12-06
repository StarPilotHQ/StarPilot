class ModelLoopTiming:
  def __init__(self, report):
    self.report = report
    self.previous = None
    self.last_publication = None
    self.next_report = 0.

  def observe(self, frame_id, extra_frame_id, eof_ns, dropped, published, started, received,
              inference_start, inference_end, finished, inference_cpu, *, warmed_up):
    gap = finished - self.last_publication if self.last_publication is not None else 0.
    if (warmed_up and finished >= self.next_report and
        (dropped or finished - received >= .050 or gap >= .075)):
      self.next_report = finished + 1.
      self.report(
        'modeld.deadline_miss', error=True, frame_id=frame_id, extra_frame_id=extra_frame_id, eof_ns=eof_ns,
        dropped=dropped, published=published, since_publish_ms=round(gap * 1000., 2),
        phases_ms=self.phases(started, received, inference_start, inference_end, finished, inference_cpu),
        previous_phases_ms=self.phases(*self.previous) if self.previous is not None else None,
      )
    if published:
      self.last_publication = finished
    self.previous = (started, received, inference_start, inference_end, finished, inference_cpu)

  @staticmethod
  def phases(started, received, inference_start, inference_end, finished, inference_cpu):
    return {name: round(seconds * 1000., 2) for name, seconds in (
      ('receive', received - started),
      ('prepare', inference_start - received),
      ('inference_wall', inference_end - inference_start),
      ('inference_thread_cpu', inference_cpu),
      ('finish', finished - inference_end),
    )}
