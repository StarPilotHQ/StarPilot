import json
import tempfile
import unittest

from openpilot.starpilot.galaxy import relay_usage

DECEMBER, JANUARY = 1797120000, 1798761600


class RelayUsageTest(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.root = directory.name

  def write(self, content):
    with open(f'{self.root}/{relay_usage.FILE}', 'w') as stream:
      stream.write(content)

  def test_counts_with_overhead_and_resets_each_month(self):
    self.assertEqual(relay_usage.add(1000, self.root, DECEMBER), 1050)
    self.assertEqual(relay_usage.add(1000, self.root, DECEMBER), 2100)
    self.assertEqual(relay_usage.used(self.root, DECEMBER), 2100)
    self.assertEqual(relay_usage.used(self.root, JANUARY), 0)
    self.assertFalse(relay_usage.exhausted(self.root, DECEMBER))

  def test_missing_file_counts_nothing(self):
    self.assertEqual(relay_usage.used(self.root, DECEMBER), 0)

  def test_unreadable_count_fails_closed(self):
    for content in ('{not json', '[]', json.dumps({'month': relay_usage.month(DECEMBER), 'bytes': '5'}), json.dumps({'bytes': 5})):
      self.write(content)
      self.assertTrue(relay_usage.exhausted(self.root, DECEMBER), content)
    self.assertEqual(relay_usage.add(10, self.root, DECEMBER), relay_usage.CAP_BYTES + 10)

  def test_cap_reached(self):
    relay_usage.add(relay_usage.CAP_BYTES, self.root, DECEMBER)
    self.assertTrue(relay_usage.exhausted(self.root, DECEMBER))
    self.assertFalse(relay_usage.exhausted(self.root, JANUARY))


if __name__ == '__main__':
  unittest.main()
