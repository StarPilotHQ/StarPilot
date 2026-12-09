from openpilot.selfdrive.modeld.loop_timing import ModelLoopTiming


def test_model_timing_retains_predecessor_and_rate_limits_route_records():
  records = []
  timing = ModelLoopTiming(lambda event, **fields: records.append((event, fields)))

  def frame(start, *, spent=.047, dropped=0, published=True, warmed_up=True):
    timing.observe(100, 101, 2_000_000_000, dropped, published, start, start + .002,
                   start + .003, start + .003 + spent, start + .004 + spent, .004,
                   warmed_up=warmed_up)

  frame(1., spent=.080, warmed_up=False)
  frame(1.085)
  assert records == []
  frame(1.135, dropped=2, published=False)
  frame(1.235)
  assert len(records) == 1
  event, report = records[0]
  assert event == 'modeld.deadline_miss' and report['error']
  assert report['dropped'] == 2 and not report['published']
  assert report['previous_phases_ms'] == {
    'receive': 2., 'prepare': 1., 'inference_wall': 47., 'inference_thread_cpu': 4., 'finish': 1.,
  }
  frame(2.2)
  assert records[-1][1]['since_publish_ms'] == 965.
  frame(3.3, spent=.055)
  assert len(records) == 3
  assert records[-1][1]['phases_ms']['inference_wall'] == 55.


def test_real_drop_keeps_both_inference_breakdowns_after_an_overrun():
  records = []
  timing = ModelLoopTiming(lambda event, **fields: records.append(fields))
  prior = (tuple((.001, .0005) for _ in range(5)), .4)
  current = (((.001, .0005), (.002, .001), (.005, .004), (.038, .003), (.002, .002)), None)
  timing.observe(100, 100, 1_000_000_000, 0, True, 1., 1., 1.001, 1.052, 1.054, .009, warmed_up=True, catalog=prior)
  timing.observe(102, 102, 1_100_000_000, 1, True, 1.1, 1.101, 1.102, 1.150, 1.152, .010, warmed_up=True, catalog=current)
  assert len(records) == 2
  assert records[-1]['dropped'] == 1
  assert records[-1]['catalog_inference']['phases_ms']['output_readback'] == {'wall': 38., 'thread_cpu': 3.}
  assert records[-1]['catalog_inference']['thread_runnable_wait_ms'] is None
  assert records[-1]['previous_catalog_inference']['thread_runnable_wait_ms'] == .4
