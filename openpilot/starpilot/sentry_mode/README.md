# Sentry motion events

This is the parked motion-event part of Sentry. Galaxy can list local event
metadata, images and clips at `#/cameras/events`. Galaxy supports browser push,
Discord, webhooks, ntfy, and optional Firebase app push through the companion relay.

The manager runs it only on device hardware when both
the vehicle is parked and a valid enabled `SentryMotionPreferences`
document is present. The same manager-owned
`sensord` supplies acceleration onroad and, under that explicit opt-in, while
parked. Sentry never starts another sensor, camera or power service.

The optional version-1 document contains `enabled`, `sensitivity` (0.005–1.0),
`warningTimeSeconds` (0.1–10.0) and optional switches `live`, `approach`,
`linger`, `vehicle`, `obstruction`, `cabin` and `impact`. Only `impact` defaults
to true. Enable Enhanced Sentry to reveal these controls.

| Control | Range | Default |
| --- | --- | --- |
| Minimum person score | 25–85% | 35% |
| Person approach size increase | 20–100% | 35% |
| Lingering time | 5–120 s | 15 s |
| Minimum vehicle score | 70–95% | 70% |
| Vehicle approach size increase | 50–100% | 50% |
| Limited visibility delay | 5–60 s | 8 s |
| Bump sensitivity | 1–10 (1.00–0.10 g) | 8 (0.20 g) |
| Cooldown between events | 0–60 min | 0 min |

After an event is saved, the cooldown holds back people, vehicle and new motion
events until it ends. One repeated-motion event still gets through, as do
limited visibility and, with Enhanced Sentry, strong bumps. None of them extends
a running cooldown, and a muted bump does not start one. Low battery warnings
ignore it.

`quietWifi` holds the networkd IDs of up to eight saved Wi-Fi networks. While the
comma is connected to one, Sentry disarms and its cameras stop. It arms again,
with the usual 90 seconds, once the connection has been gone for a minute or the
network is unselected. If networkd cannot be read, Sentry stays on. Networks are
matched by name, so a chosen open network can be imitated by anyone.

Galaxy shows motion `sensitivity` as a 1–10 slider where 10 reacts to the
smallest movements. Each step saves a threshold from 0.5 down to 0.02 m/s², and
the default of 0.04 is step 8. Other saved thresholds show as the closest step.

Lower scores admit more detections and may cause more false sightings.
Scores describe model output. They do not measure the likelihood of contact.
Older settings keep their shared approach limit for vehicles with a 50% floor.
Bump sensitivity is stored in hundredths of g, and higher levels detect smaller
bumps. Other saved values show as the closest level.

Missing, unreadable or malformed settings
disable observation without replacing the saved bytes. There is no automatic
adoption of historical Sentry settings. Galaxy exposes the saved choices at
`#/cameras/sentry-settings`, through Cameras. Each edit requires a one-time
confirmation and fresh parked evidence, then compares the complete saved source
again before replacement. Invalid readable settings require an explicit reset
to Off and defaults; unreadable settings remain untouched. Saving preferences
does not bypass arming checks. The shared settings page shows runtime
configuration blocks, a live arming countdown and motion-owner evidence failures.
Status expires after 1.5 seconds, is bound to the exact saved settings and boot,
and never grants sensor, camera or power authority. Heartbeats use namespace-local
shared memory on device hardware, not persistent event storage.

Arming requires 90 seconds of continuously fresh parked, ignition-off, power
and motion evidence. Observation runs at 10 Hz, preserving the magnitude-delta
threshold. A motion event requires the warning time's worth of qualifying deltas
within twice that time, so scattered shakes from passing cars do not add up. A
repeated-motion event (stored as `alarm`) also requires more than 25 qualifying
deltas and at least 30 seconds within a 60-second motion window. A stale or
repeated sample, sensor loss, owner-loop gap, system resume, settings change,
ignition or shutdown request disarms the policy. Recovery requires rearming.
A poll with no new sensor message keeps arming while the last sample is fresh.
Hardwared retains battery accounting and shutdown authority; Sentry neither
extends parked runtime nor clears shutdown requests.

Motion records include kind, generated event/session IDs,
monotonic/system-clock timestamps and optional person detection age. System time is not proof of an accurate wall
clock. Storage uses a private namespace-specific directory, at most 512 bounded
records, and atomic publication without overwriting an existing event. When full,
ordinary snapshot mode stops adding events. Continuous mode can rotate
unprotected motion events as described below. Authority and saved
settings are checked again immediately before publication. A publication whose
directory sync fails reports uncertain durability and is never blindly retried.

## Enhanced Sentry

Under Sentry motion settings, enable parked motion monitoring and switch on
**Enhanced Sentry**. It defaults off. Turning it off restores motion-triggered
snapshots. Turning off the parent monitor stops both modes. Changing settings
restarts the normal arming delay. No environment flag or restart is needed.

After arming, the motion owner renews a three-second manager lease for camerad
and the Live View encoder. The road camera stays off, and so does the cabin
camera unless cabin video is on. Watching or taking a snapshot from a camera
that is off restarts camerad with it, which leaves a gap of a few seconds in
the Sentry recording. It turns off again about a minute after the last use.
Starting the car always restarts camerad with every camera before other
processes launch. No WebRTC session is opened. The wide stream is buffered
continuously in RAM. Cabin video requires a separate opt-in and is never
used for detection. A VisionIPC consumer checks an 80 × 48 brightness thumbnail
up to five times per second. A scene change wakes the detector immediately.
Full scans run at 5 Hz during activity, 1 Hz while quiet, and 0.5 Hz after
ten quiet seconds. The video stream remains continuous. A low-battery
warning suspends continuous capture until voltage recovers.

The bundled `sentry.dlc` is the ready-made YOLOX-S network with its COCO
weights, quantized to 8 bits with SNPE 1.59. It reads a 640 × 384 picture and
keeps the person, car, motorcycle, bus, truck, light, hydrant and stop sign
classes.
The offroad SNPE runner checks ignition state through IsOffroad and runs
the network on the DSP. The CPU packs the picture and decodes person and optional vehicle boxes.
Tracking uses box overlap and relative size. It cannot measure distance or
identify people. Partial views, occlusion, camera motion and low light
can cause missed or false alerts.

- **Person approaching** requires growth of at least 35% by default and
  eight percentage points of frame height over one to four seconds.
- **Person lingering** requires a tracked person at least a quarter of
  frame height for 15 seconds by default.
- **Vehicle moving closer** requires at least six observations, growth of
  at least 50% or the configured growth if higher, and a large, central
  vehicle. Tracks moving too far sideways are rejected. Each of these
  three camera alerts has a separate one-minute cooldown.
- **Limited visibility** requires a previously detailed view to become
  nearly uniform for eight seconds by default. Lighting changes can cause this.
  The cooldown is five minutes.
- **Strong movement** uses a separate subscription to the same accelerometer.
  The 10 Hz owner drains individual samples (about 104 Hz).
  It compares acceleration magnitude with the median of up to 25 recent
  readings after at least 12 baseline readings. Three consecutive readings
  at least 0.20 g from baseline by default must span at least 15 ms.
  A gap over 35 ms resets the baseline. The cooldown is ten seconds.
  Muting these notifications keeps the evidence.

The sensor cannot determine what caused movement. A confirmed person in
the previous ten seconds can supply a timestamped still. A vehicle sighting
can also be listed separately when vehicle detection is enabled. Neither
establishes contact. The existing motion and repeated-motion policy still
runs. Delivery depends on notification settings and connectivity.

Settings show whether the buffers and detector have reported progress within
four seconds. Detection retries after failure. Stalled workers trigger a
capture restart. A clip save failure is reported separately.

Each stream retains up to 16 seconds before an event and grows to at most
46 seconds or 48 MiB while collecting footage. The target is 15 seconds
before and 30 seconds after the event. Startup, gaps, disarming and high
bitrates can shorten clips. Galaxy marks a clip as recording until its file is
saved, then offers authenticated inline playback of silent 20 fps MP4 clips and
raw H.264 downloads if packaging fails. Away from the comma's network, clips use
the same video channel as route footage and never the Galaxy tunnel, and play
while they load. MP4 chunks hold half a second because Safari loads a whole
chunk before playing it.

With cabin recording on, each event also saves a cabin photo. The phone apps
fetch the event photo through the Galaxy link when an alert arrives and show it
in the notification. Alerts without a photo or link stay text only.

Protect an event to keep it through bulk deletion and automatic cleanup.
Unprotect it before deleting it. Continuous mode can remove the oldest
unprotected motion events to stay within 512 records and reserve
2 GiB plus clip space. If reclaimable files cannot cover the space deficit,
cleanup avoids deleting them for space alone. New events may lack video.
