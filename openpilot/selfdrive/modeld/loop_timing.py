import os
import time


class CatalogInferenceTiming:
  phases = ('host_inputs', 'warp_submit', 'policy_submit', 'output_readback', 'parse_outputs')

  def __init__(self):
    self.samples: list[tuple[float, float]] = []
    self.last_wall = self.last_cpu = 0.
    self.start_wait_ns: int | None = None
    try:
      self.schedstat = open('/proc/thread-self/schedstat', 'rb', buffering=0)
    except OSError:
      self.schedstat = None

  def runnable_wait_ns(self) -> int | None:
    if self.schedstat is None:
      return None
    try:
      return int(os.pread(self.schedstat.fileno(), 128, 0).split()[1])
    except (OSError, IndexError, ValueError):
      return None

  def start(self):
    self.samples.clear()
    self.start_wait_ns = self.runnable_wait_ns()
    self.last_wall, self.last_cpu = time.perf_counter(), time.thread_time()

  def mark(self):
    wall, cpu = time.perf_counter(), time.thread_time()
    self.samples.append((wall - self.last_wall, cpu - self.last_cpu))
    self.last_wall, self.last_cpu = wall, cpu

  def snapshot(self):
    wait_ns = self.runnable_wait_ns()
    # A consistently zero counter can also mean that kernel schedstats are disabled.
    runnable_ms = ((wait_ns - self.start_wait_ns) / 1e6
                   if self.start_wait_ns is not None and wait_ns is not None and wait_ns >= self.start_wait_ns and wait_ns > 0 else None)
    return tuple(self.samples), runnable_ms


class ModelLoopTiming:
  def __init__(self, report):
    self.report = report
    self.previous = None
    self.previous_catalog = None
    self.last_publication = None
    self.next_drop_report = self.next_overrun_report = 0.

  def observe(self, frame_id, extra_frame_id, eof_ns, dropped, published, started, received,
              inference_start, inference_end, finished, inference_cpu, *, warmed_up, catalog=None):
    gap = finished - self.last_publication if self.last_publication is not None else 0.
    missed_frame = bool(dropped or gap >= .075)
    overrun = finished - received >= .050
    if warmed_up and (missed_frame and finished >= self.next_drop_report or
                      not missed_frame and overrun and finished >= self.next_overrun_report):
      # Keep evidence for actual gaps even during a stream of ordinary overruns.
      if missed_frame:
        self.next_drop_report = finished + 1.
      else:
        self.next_overrun_report = finished + 10.
      self.report(
        'modeld.deadline_miss', error=True, frame_id=frame_id, extra_frame_id=extra_frame_id, eof_ns=eof_ns,
        dropped=dropped, published=published, since_publish_ms=round(gap * 1000., 2),
        phases_ms=self.phases(started, received, inference_start, inference_end, finished, inference_cpu),
        previous_phases_ms=self.phases(*self.previous) if self.previous is not None else None,
        catalog_inference=self.catalog_phases(catalog),
        previous_catalog_inference=self.catalog_phases(self.previous_catalog),
      )
    if published:
      self.last_publication = finished
    self.previous = (started, received, inference_start, inference_end, finished, inference_cpu)
    self.previous_catalog = catalog

  @staticmethod
  def catalog_phases(snapshot):
    if snapshot is None:
      return None
    samples, runnable_wait_ms = snapshot
    return {
      'phases_ms': {phase: {'wall': round(wall * 1000., 2), 'thread_cpu': round(cpu * 1000., 2)}
                    for phase, (wall, cpu) in zip(CatalogInferenceTiming.phases, samples, strict=True)},
      'thread_runnable_wait_ms': round(runnable_wait_ms, 2) if runnable_wait_ms is not None else None,
    }

  @staticmethod
  def phases(started, received, inference_start, inference_end, finished, inference_cpu):
    return {name: round(seconds * 1000., 2) for name, seconds in (
      ('receive', received - started),
      ('prepare', inference_start - received),
      ('inference_wall', inference_end - inference_start),
      ('inference_thread_cpu', inference_cpu),
      ('finish', finished - inference_end),
    )}
