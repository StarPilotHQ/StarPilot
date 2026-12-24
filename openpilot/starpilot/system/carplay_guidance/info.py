"""The ``/info`` property list."""
from __future__ import annotations

import struct
from typing import Any

from openpilot.starpilot.system.carplay_guidance import config

SCREEN, AUDIO = 1, 2
MAIN_SCREEN = 110


def touch_descriptor(width: int, height: int) -> bytes:
  """HID report descriptor (usage page 0x0D): one finger with a tip switch and absolute X and Y in pixels."""
  def axis(usage: int, size: int) -> bytes:
    return bytes((0x09, usage, 0x15, 0x00, 0x26)) + struct.pack('<H', size - 1) + bytes((0x75, 16, 0x95, 1, 0x81, 0x02))

  return (bytes((0x05, 0x0D, 0x09, 0x04, 0xA1, 0x01,                  # touch screen, application collection
                 0x09, 0x22, 0xA1, 0x02,                              # finger, logical collection
                 0x09, 0x42, 0x15, 0, 0x25, 1, 0x75, 1, 0x95, 1, 0x81, 0x02,   # tip switch
                 0x95, 7, 0x81, 0x03,                                 # padding
                 0x05, 0x01)) +                                       # generic desktop
          axis(0x30, width) + axis(0x31, height) + bytes((0xC0, 0xC0)))


def info(device_id: str, display_id: str, touch_id: str, bluetooth_address: str) -> dict[str, Any]:
  width, height = config.DISPLAY_PIXELS
  area = {'widthPixels': width, 'heightPixels': height, 'originXPixels': 0, 'originYPixels': 0}
  resource = {'transferType': 1, 'transferPriority': 100, 'takeConstraint': 100, 'borrowConstraint': 100, 'unborrowConstraint': 100}
  return {
    'sourceVersion': config.SOURCE_VERSION,
    'features': sum(1 << bit for bit in config.FEATURE_BITS),
    'statusFlags': config.STATUS_FLAGS,
    'model': config.MODEL,
    'manufacturer': config.MANUFACTURER,
    'name': config.NAME,
    'deviceID': device_id,
    'bluetoothIDs': [bluetooth_address] if bluetooth_address else [],
    'rightHandDrive': config.RIGHT_HAND_DRIVE,
    'keepAliveLowPower': False,
    'keepAliveSendStatsAsBody': False,
    'displays': [{
      'uuid': display_id,
      'type': MAIN_SCREEN,
      'maxFPS': config.DISPLAY_FPS,
      'widthPixels': width,
      'heightPixels': height,
      'widthPhysical': config.DISPLAY_MM[0],
      'heightPhysical': config.DISPLAY_MM[1],
      'features': config.DISPLAY_FEATURES,
      'primaryInputDevice': 1,
      'viewAreas': [{**area, 'safeArea': {**area, 'drawUIOutsideSafeArea': False}}],
      'initialViewArea': 0,
    }],
    'hidDevices': [{
      'hidProductID': config.HID_PRODUCT,
      'hidVendorID': config.HID_VENDOR,
      'hidCountryCode': 0,
      'uuid': touch_id,
      'name': config.NAME + ' Touch',
      'displayUUID': display_id,
      'hidDescriptor': touch_descriptor(width, height),
    }],
    'modes': {
      'resources': [{'resourceID': number, **resource} for number in (SCREEN, AUDIO)],
      'appStates': [{'appStateID': 2, 'state': False}, {'appStateID': 1, 'speechMode': -1}, {'appStateID': 3, 'state': False}],
    },
  }
