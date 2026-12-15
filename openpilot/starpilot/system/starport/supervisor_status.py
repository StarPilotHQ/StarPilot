"""User-facing StarPort connection states and progress labels."""

STATE_LABELS = {
  "idle": "Off", "connecting_bluetooth": "Connecting to car", "discovering": "Finding Android Auto",
  "rfcomm": "Starting wireless setup", "wifi_start": "Waiting for car", "wifi_info": "Getting car Wi-Fi",
  "joining_wifi": "Joining car Wi-Fi", "connecting_tcp": "Connecting", "authenticating": "Authenticating",
  "negotiating": "Negotiating video", "streaming": "Projecting", "suspended": "Car showing its own screen",
  "backoff": "Retrying", "stopping": "Stopping", "error": "Error",
  "waiting_for_usb": "Plug into the car's USB", "usb_accessory": "Starting USB",
  "waiting_for_ipad": "Open HeadunitPad on the iPad", "waiting_for_tablet": "Open Open Headunit on the tablet",
  "dongle_restart": "Waiting for the dongle to restart",
}
STAGE_STEPS = {"connecting_bluetooth": "Calling it over Bluetooth", "discovering": "Looking up its Android Auto service",
               "rfcomm": "Opening the Android Auto channel"}
