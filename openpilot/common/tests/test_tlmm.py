import unittest
from unittest.mock import mock_open, patch

from openpilot.common import gpio


class TestTlmm(unittest.TestCase):
  def setUp(self):
    gpio.tlmm_base.cache_clear()
    self.addCleanup(gpio.tlmm_base.cache_clear)

  def test_legacy_tici_pins(self):
    with patch.object(gpio.glob, 'glob', return_value=[]), patch('builtins.open', mock_open(read_data='comma tici\x00')) as files:
      for pin in (30, 32, 33, 34, 124, 134):
        gpio.gpio_set(pin, True)
        files.assert_called_with(f'/sys/class/gpio/gpio{pin}/value', 'wb')
      self.check_interrupt('gpiochip0')

  def test_nonzero_sysfs_base(self):
    with patch.object(gpio.glob, 'glob', side_effect=[['/base'], ['/tlmm/gpiochip2']]), patch('builtins.open', mock_open(read_data='512')) as files:
      gpio.gpio_init(124, True)
      files.assert_called_with('/sys/class/gpio/gpio636/direction', 'wb')
      self.check_interrupt('gpiochip2')

  def check_interrupt(self, chip):
    with patch.object(gpio.os, 'open', return_value=10) as opened, patch.object(gpio.os, 'close') as close, \
         patch.object(gpio.fcntl, 'ioctl', side_effect=OSError) as ioctl, self.assertRaises(OSError):
      gpio.gpiochip_get_ro_value_fd('sensord', 84)
    opened.assert_called_once_with('/dev/' + chip, gpio.os.O_RDONLY)
    assert ioctl.call_args.args[2].lineoffset == 84
    close.assert_called_once_with(10)

  def test_missing_chip_on_newer_boards(self):
    for board in ('tizi', 'mici'):
      with patch.object(gpio.glob, 'glob', return_value=[]), patch('builtins.open', mock_open(read_data='comma ' + board)), \
           self.assertRaises(FileNotFoundError):
        gpio.tlmm_base()
