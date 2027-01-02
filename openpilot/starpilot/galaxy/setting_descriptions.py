"""Descriptions of existing settings; no preferences, defaults or runtime state.

Rows and their availability still come from the canonical feature owners.
This presentation catalog supplies the purpose before any genuine prerequisite.
"""
from openpilot.starpilot.ui.long_profile_feature import CATEGORY_HELP, VALUE_HELP
from openpilot.starpilot.galaxy.tesla_vehicle_text import WAKE_DESCRIPTION, alpha_long_description, is_tesla
from openpilot.starpilot.ui.feature_settings_state import SLC_OFFSET_KEYS

from openpilot.starpilot.longitudinal.enhanced_stop_hold import KEY as HOLD_KEY, DESCRIPTION as HOLD_DESCRIPTION, AUTO_RESUME_DESCRIPTION

DESCRIPTIONS = {
  'VolkswagenMuteClusterTakeover': 'Hides StarPilot’s takeover message and chime in the instrument cluster. StarPilot’s device alerts stay active.',
  HOLD_KEY: HOLD_DESCRIPTION,
  'GreenLightAlert': 'Chimes once when the model’s traffic-light stop prediction clears while you remain stopped.',
  'LeadDepartingAlert': 'Chimes once when the tracked vehicle ahead starts moving while you remain stopped.',
  'DriveModeProfiles': 'Matches acceleration and deceleration profiles to the vehicle’s Eco, Normal or Sport drive mode.',
  'DriveModeAcceleration': 'Matches the acceleration profile to the vehicle’s drive mode.',
  'DriveModeDeceleration': 'Matches the deceleration profile to the vehicle’s drive mode.',
  'AggressiveCoolingEnabled': 'Uses a stronger fan curve on supported devices to reduce temperature at the cost of fan noise.',
  'HighwaySmoothingLevel': 'Reduces small steering corrections on highways above about 40 mph. 0% is off; higher values add more smoothing.',
  'FordRearFogIndicator': 'Shows a movable amber telltale while the Ford rear fog light is on, using read-only vehicle status.',
  'DisengageOnAccelerator': 'When enabled, pressing the accelerator pedal will disengage openpilot.',
  'TurnByTurn:large': 'Shows the next maneuver on the comma screen without changing the StarPort layout.',
  'TurnByTurn:compact': 'Shows the next maneuver on the comma screen without changing the StarPort layout.',
  'TurnByTurnAutoHide:large': 'Keeps turn-by-turn as the turn icon on the comma screen until a turn, maneuver or lane change is coming up.',
  'TurnByTurnAutoHide:compact': 'Keeps turn-by-turn as the turn icon on the comma screen until a turn, maneuver or lane change is coming up.',
  'TurnByTurnPopout': 'Chooses what opens from the nav icon when a turn is coming up: the full card or a compact arrow and distance.',
  'ReduceMotion': 'Reduces interface animations for a steadier display.',
  'IsMetric': 'On displays speed and distance in kilometers; Off uses miles. Saved speed-limit offsets keep their physical values.',
  'IsRhdDetected': 'Sets the initial steering-wheel side used by driver monitoring. Applies next drive; automatic side detection continues.',
  'lane_change:automatic_turn_initiation': 'Allows the model to anticipate a signaled intersection turn.',
  'AlphaLongitudinalEnabled': ('Let StarPilot control acceleration and braking instead of factory ACC. ' +
                              'Takes effect next drive. May disable factory Automatic Emergency Braking.'),
  'lane_change:enabled': 'Enables lane-change assistance after you signal. With Automatic Lane Changes off, give the wheel a nudge to begin.',
  'lane_change:pace': 'Sets how quickly steering moves into the adjacent lane. Higher values change lanes more quickly; lower values make steering gentler.',
  'lane_change:speed': 'Sets the lowest speed at which lane-change assistance can begin.',
  'lane_change:one': 'Allows one assisted lane change until you release the turn signal.',
  'lane_change:require_cruise': ('Limits nudgeless lane changes to when factory cruise or openpilot speed control is engaged. ' +
    'With cruise off, use a wheel nudge. If cruise engages after signaling, release and reapply the signal. ' +
    'Off also allows automatic changes during lateral-only driving; lane and blindspot checks still apply.'),
  'lane_change:auto': 'Starts a lane change after the signal delay without a steering nudge, when the adjacent lane and blind spot are clear.',
  'lane_change:delay': 'Sets the waiting time after signaling before an automatic lane change can begin.',
  'lane_change:width': 'Sets the minimum detected width of the adjacent lane for an automatic lane change. Narrower or uncertain lanes need a nudge.',
  'lane_change:close_gap': 'Temporarily reduces following time during a lane change when the lane and lead gap are clear. Requires StarPilot speed control.',
  'lane_change:close_gap_seconds': 'Sets following time while Close lane-change gap is active. Higher values leave more space.',
  'lane_change:reset': 'Restores the default lane-change assistance, signal timing, pace and gap settings.',
  'LaneCentering': 'Uses detected lane lines to help keep the vehicle centered in its lane.',
  'LaneCenteringPauseOnSignal': 'Pauses lane-centering correction while a turn signal is on.',
  'LaneCenteringMinSpeedEnabled': 'Only add lane centering above a chosen speed. Normal steering assistance stays available below it.',
  'LaneCenteringMinSpeedMps': 'Lane centering fades in above this speed. The setting applies on all roads.',
  'LaneCenterOffset': 'Moves the lane-centering target left or right of the detected lane center.',
  'LaneCenteringE2EAuthority': 'Lets a confident driving-model path reduce lane-centering correction when the model path differs from the lane center.',
  'LaneCenteringStrength': 'Sets the strength of lane-centering correction. 100% is normal; higher values strengthen it.',
  'PauseLateralSpeed': 'Pauses steering assistance below this speed. Zero disables the speed-based pause.',
  'PauseLateralOnSignal': 'Limits the low-speed steering pause to times when a turn signal is on.',
  'LateralResumeDelay': 'Waits before resuming steering after signaling ends, if speed fell below half the steering-pause threshold.',
  'AlwaysOnLateral': 'Keeps steering assistance available independently of cruise control on supported vehicles.',
  'AolBrakePauseSpeedMps': 'Pauses Always On Lateral during braking below this speed. Zero disables this brake-speed pause.',
  'NostalgiaMode': 'Lets the Ioniq 5 or Ioniq 6 left paddle pause acceleration and braking while Always On Lateral keeps steering.',
  'TurnAssist': 'Uses steering-angle feedback to assist rolling low-speed turns above the vehicle minimum steering speed.',
  'LateralControllerSelection': 'Chooses the stock steering controller or the vehicle-specific StarPilot controller.',
  'ForceAutoTuneOff': ('StarPilot’s FLM tuning will attempt to automatically correct torque profiles as you drive. ' +
                       'On allows automatic learning; Off disables it. Manual FLM overrides lock only the settings you change.'),
  'torque_prepare_firestar': 'Prepares steering settings for a tuning-request recording. Turning it off restores the previous settings.',
  'SteerLatAccel': 'Sets the legacy lateral-acceleration-to-torque conversion. Review the vehicle-specific tuning profile before applying it.',
  'SteerFriction': 'Sets legacy steering friction compensation. Review the vehicle-specific tuning profile before applying it.',
  'steering_delay': 'Accounts for the time between a steering request and the car’s response.',
  'steering_delay_reset': 'Restores automatic actuator delay for this vehicle without changing other steering settings.',
  'UseStarPilotLongitudinalPlanner': 'Selects the StarPilot acceleration, braking and following planner. Off selects the upstream planner.',
  'CustomCruise': 'Sets how much a short cruise-button press changes the set speed.',
  'CustomCruiseLong': 'Sets how much holding a cruise button changes the set speed.',
  'ReverseCruise': 'Swaps the Toyota short-press and held-press cruise-speed increments.',
  'AutoResumeStopSigns': AUTO_RESUME_DESCRIPTION,
  'ForceStops': 'Improves stopping behavior at traffic lights and enables automatic stopping at detected stop signs. Resume manually by default.',
  'ForceStopDistanceOffset': 'Moves the planned stopping point. Positive values stop farther forward; negative values stop earlier.',
  'LeadApproachBuffer': 'Gradually adds following distance when approaching a slower or braking lead vehicle.',
  'RedneckCruise': 'Adjusts conventional factory cruise with Resume and Set after the next startup.',
  'LowSpeedCruiseOnSet': ('Uses the vehicle’s minimum engagement speed as the floor when pressing SET with StarPilot cruise. ' +
                         'SET uses your current speed when you are above that floor.'),
  'StandardPersonalityBoostStrength': 'Sets how strongly End to End accelerates on clear roads. 100% matches the Aggressive default.',
  'AggressivePersonalityBoostStrength': 'Sets how strongly End to End accelerates on clear roads. 100% matches the Aggressive default.',
  'RelaxedPersonalityBoostStrength': 'Sets how strongly End to End accelerates on clear roads. 100% matches the Aggressive default.',
  'TrafficPersonalityBoost': 'Scales clear-road End to End assistance in Traffic Mode. 200% is the default and 0% is off.',
  'ConvergeToSetSpeed': 'Encourages End to End to always reach the set speed.',
  'FasterLeadTakeoff': ('Improves launches from a stop and responds sooner when a lead starts moving. ' +
                        'Selected acceleration profiles, stop detection and vehicle limits still apply.'),
  'CustomPersonalities': 'Uses your following-time and jerk settings for the selected driving personality.',
  'profile:stopped_gap': 'Adds this distance to the following gap behind a stopped lead vehicle.',
  'profile:global_acceleration': 'Chooses the acceleration curve used by personalities set to Use global preset.',
  'profile:global_braking': 'Chooses the braking response used by personalities set to Use global preset.',
  'reset_profiles': 'Restores the default acceleration, braking and following curves and presets.',
  'CurveSpeedController': 'Adjusts cruise speed for curves ahead using available learned cornering preferences.',
  'GentleCurveSlowdown': 'Gently slows for curves in End to End when Curve Speed Controller has no speed target.',
  'CurveSpeedControllerNoLead': 'Pauses curve-speed adjustments while following a lead vehicle.',
  'ShowCSCStatus': 'Shows when Curve Speed Controller is adjusting speed on the driving screen.',
  'curve_reset': 'Deletes saved cornering learning so Curve Speed Controller can learn your preferences again.',
  'SpeedLimitController': 'Follows accepted limits plus offsets up to SET speed. Missing data uses the previous accepted limit.',
  'SLCVisionMinimumMPH': 'Ignores speed limits below this speed when detected by the camera. Off accepts all detected speeds.',
  'SLCOnEngage': ('Starts software cruise SET at the SLC limit plus offset. ' +
                  'A limit accepted this session remains available during data gaps. Previous-drive history does not initialize SET. ' +
                  'RES restores the previous SET. Redneck Cruise lowers the new SET only when a current limit is available.'),
  'SLCOverrideMode': ('Cruise uses this target when you lift off the accelerator. ' +
                      'Holding your speed uses the highest speed you reached, up to SET.'),
  'SLCWheelOverride': 'Press + to raise SET past the adjusted limit and use your new SET speed.',
  'ShowSpeedLimits': 'Shows recognized speed-limit signs on the driving screen.',
  'SLCConfirmationChime': 'Plays a chime when a new speed limit needs your confirmation. Automatic changes stay silent.',
  'SLCConfirmation': ('Off adopts new limits automatically. Both, Higher only, and Lower only prompt relative to the last accepted limit. ' +
                      '+ accepts and − declines within 30 seconds. Accepting a higher limit still respects your cruise SET ceiling.'),
  'SLCAdvanceHigherSeconds': ('Offers higher mapped limits early using road distance and current speed. ' +
                             'Existing adoption and confirmation settings still apply.'),
  'SLCAdvanceLowerSeconds': ('Offers lower mapped limits early using road distance and current speed. ' +
                            'Existing adoption and confirmation settings still apply.'),
  'SLCPriority1': "Chooses where SLC gets speed limits. SLC always uses the newest limit from any source. If two arrive at the same time, this one wins.",
  'SLCPriority2': "Chooses a second place SLC gets speed limits. Its new limits are used just like the primary source's. Choose Off to stop using it.",
  'SLCPriority3': "Chooses an optional third place SLC gets speed limits. Its new limits are used like the others. Choose Off to stop using it.",
  'slc_reset': 'Resets saved speed-limit offsets while retaining valid configured speed ranges.',
  'reset_calibration': 'Clears saved camera and steering calibration. The device recalibrates on the next drive.',
  'reset_driver_monitoring': 'Clear saved wheel-side detection. Automatic detection restarts on the next drive.',
  'AlwaysAllowUploads': 'Allows queued full logs and videos to upload over metered networks. This uses mobile data.',
  'StarPortUploads': ('Uploads only qlogs while StarPort is on the car screen. ' +
                      'Videos and other files wait until it closes or the drive ends. Off holds qlogs too.'),
  'RecordAudio': 'Records microphone audio with your drives. Uploaded dashcam videos can include conversations. Applies next drive.',
  'RecordFront': 'Records cabin video for upload to help improve driver monitoring. Applies next drive.',
  'UseVOACC': ('Use vision-only adaptive cruise control instead of radar-assisted lead detection. ' +
               'Requires StarPilot longitudinal control. Applies next drive; radar faults and safety checks remain active.'),
  'ToyotaAutoHold': ('Holds the brakes after you press the brake for over one second at a complete stop ' +
    'with cruise main on and cruise disengaged. Press the accelerator to release.'),
  'GMPedalLongitudinal': 'Uses a detected compatible pedal interceptor for StarPilot acceleration control.',
  'NavAutoDrive': ('Drives your route: steers through its turns, forks and exits, slows for them and prompts lanes and signals. ' +
    'Adds navigation driving models with an external GPU.'),
  'DisableOpenpilotLongitudinal': 'Turns off StarPilot acceleration and braking control for the supported Bolt configuration.',
  'VoltSNG': 'Assists automatic resume from a cruise-controlled stop when fresh lead and stopping information allow it.',
  'GMAutoHold': 'Holds the brakes at a stop with cruise main on. Press the accelerator or the supported regen paddle to release.',
  'VoltOnePedalMode': 'Slows and holds a Volt when you lift off the accelerator in Low or single-pedal mode, with cruise main on and cruise disengaged.',
  'LongPitch': 'Compensates acceleration and braking for road grade.',
  'CoastDownhills': 'Lets the car coast above set speed on descents within the configured allowance.',
  'DownhillSpeedSurplus': 'Sets how far above set speed downhill coasting can go.',
  'GMLongitudinalTune': 'Selects the supported vehicle speed-control response tune.',
  'TruckTuning': 'Softens small acceleration requests, reduces grade correction and smooths light braking on supported GM trucks.',
  'EVTuning': 'Selects EV acceleration curves for inherited acceleration presets.',
  'RemoteStartBootsComma': 'Wakes comma during GM remote start.',
  'HKGRemoteStartBootsComma': 'Wakes comma during Hyundai, Kia or Genesis remote climate operation.',
  'IgnoreIgnitionLine': 'Uses GM CAN ignition instead of the harness ignition signal.',
  'StarPortAllowHevc': 'Lets a car that offers only H.265 video receive H.265; a car with an H.264 mode keeps H.264.',
  'StarPortKeyframeTest': 'Sends every H.265 frame as a keyframe and logs the car\'s acknowledgments, to diagnose H.265-only cars.',
  'StarPortTallHevc': 'Uses the car\'s 1080x1920 H.265 screen mode instead of 720x1280, to diagnose H.265-only cars. Needs Allow H.265 video on.',
  'StarPortUnackedVideo': 'Sends video without waiting for the car\'s acknowledgments, on H.264 or H.265, for cars that show video but never acknowledge it.',
  'StarPortPatientConnect': 'Keeps trying for up to a minute when a wireless adapter hands over its Wi-Fi but refuses the connection.',
  'StarPortWiredHandsFree': 'Over USB, connects hands-free to the car and sends the Bluetooth pairing request before asking for the screen, as a phone does.',
  'StarPortUsbPhone': 'Over USB, presents the comma as an Android phone until the car asks for Android Auto, for cars that never start it otherwise.',
  'StarPortHeadUnitExperiments': 'Shows experimental fixes for specific cars and dongles, each with its own switch. Off is the standard connection.',
  'StarPortDedicatedWifi': "Joins the car's Wi-Fi on a second interface so the comma stays on its home Wi-Fi or phone hotspot.",
  'TeslaWakeOnCAN': WAKE_DESCRIPTION,
  'RadarRecoveryAlert': 'Play a chime and show a brief message when a radar fault clears. You must re-engage manually.',
  'ReduceBorderAnimations': 'Plays one sweep per change and keeps the border glow.',
  'DisablePostDriveStats': 'Skip the 15-second drive recap after parking.',
  'DisableBorderAnimations': 'Keeps the gradient without sweeps or glow. Overrides Reduce.',
  'CameraView': 'Chooses the camera view shown on the driving screen.',
  'DeveloperSidebar': 'Shows live developer metrics on the right of the Big driving screen. Off gives that space back to the road view.',
  'DriverCamera': 'Shows the driver camera while reversing.',
  'StockConfidenceBallWidget': 'Uses StarPilot driving widgets in place of the stock confidence ball.',
  'HidePersonalityAlerts': 'Hides the alert shown when the driving personality changes on the comma and Android Auto.',
  'WheelBrakeLights': 'Turns the wheel red when the car reports its brake lights are on. Replaces acceleration colors.',
  'ShowBrakeStatus': 'Colors the steering wheel to show braking and acceleration.',
  'HideLeadMarker': 'Shows lines on the driving path for the lead vehicle and for planned stops.',
  'LeadInfo': 'Shows the lead vehicle distance or speed below its line.',
  'SignalMetrics': 'Shows an amber border for turn signals on comma 4.',
  'BlindSpotMetrics': 'Shows a red border for blind-spot warnings on comma 4.',
  'StarPilotDisplayPreferencesEnabled': 'Uses your configured screen brightness and display timeouts.',
  'ScreenBrightness': 'Sets screen brightness while parked. Auto follows the normal brightness policy.',
  'ScreenBrightnessOnroad': 'Sets screen brightness while driving. Auto follows the normal brightness policy.',
  'ScreenTimeout': 'Sets how long the parked screen remains on after interaction.',
  'ScreenTimeoutOnroad': 'Sets the wait after interaction before returning to the driving view or turning off the screen if configured.',
  'OnroadScreenOffMinutes': 'Turns off the screen after this many minutes without a touch, an engagement change, or a new alert.',
  'RetainCameraSaturation': 'Keeps the road camera colors at the fully engaged grade in every on-road driving state.',
  'KeepScreenOnGpuLoading': 'Keeps the driving screen visible while an eGPU model loads. Manual Screen Off still works.',
  'TurnOffCommaScreen': 'Pauses comma UI rendering to reduce CPU and GPU use. Tap once to wake the screen.',
  'LoudBlindspotAlert': 'Chimes once for a vehicle in the blind spot on the side you’re signaling toward.',
  'LoudBlindspotAlertMuteAtStandstill': 'Mutes Blindspot Alert While Lateral Is Off when stopped or moving below 1 mph.',
  'LoudBlindspotAlertWhenDisengaged': ('Chimes once when signaling toward an occupied blind spot with steering assistance off or paused. ' +
                                      'Works independently of Loud Blindspot Alert.'),
  'SoundPack': 'Chooses the sounds used for driving alerts and chimes.',
  'WarningImmediateVolume': 'Sets the starting volume of immediate warnings. 0% mutes soft-disable sounds. Emergency warnings remain audible.',
  'WarningSoftVolume': 'Sets the starting volume of soft warnings. 0% mutes soft-disable sounds. Emergency warnings remain audible.',
  'RefuseVolume': 'Sets the volume of the engagement-refused sound.',
  'PromptDistractedVolume': 'Sets the volume of distracted-driver prompts.',
  'AolEngageVolume': 'Sets the chime volume when Always On Lateral turns on or off.',
  'AccEngageVolume': 'Sets the chime volume when adaptive cruise control is set or canceled.',
  'PromptVolume': 'Sets the volume of general prompts.',
  'PIPPreviewEnabled': 'Shows the configured Adj Spot Camera preview when fresh camera frames are available.',
  'PIPPreviewShowOnBlinker': 'Shows the Adj Spot Camera preview while a turn signal is on.',
  'PIPPreviewShowOnBSM': 'Shows the Adj Spot Camera preview during a blind-spot warning.',
  'PIPPreviewInvert': 'Mirrors the Adj Spot Camera crop horizontally.',
  'pip:mask:size': 'Sets the size of each camera-image crop shown in the preview.',
  'pip:mask:editor': 'Edits the source-image crop for the vehicle left and right camera views.',
  'pip:reset': 'Restores the default source-image camera crops.',
  'vasm:enabled': 'Shows a warning when a vehicle is detected in the selected window areas.',
  'vasm:confidence': 'Higher values may reduce false warnings but can miss some vehicles.',
  'vasm:smooth': 'Sets how long a vehicle must be detected before a warning appears. Longer waits may reduce false warnings.',
  'vasm:annotation': 'Annotate the window areas where the camera should look for vehicles.',
  'vasm:reset': 'Turns off visual spot monitoring and clears the selected window areas.',
  'sentry:enabled': 'Monitors parked motion and stores detected events when fresh parked sensor evidence is available.',
  'sentry:cabin': 'Buffers interior video and saves it with events. Anyone with access to Galaxy recordings can view it.',
  'sentry:person_score': 'Lower scores detect more people but can add false sightings. This also affects sightings saved with motion events.',
  'sentry:vehicle_score': 'Raise the minimum detection score to filter out uncertain vehicle sightings. This may miss some vehicles.',
  'sentry:growth': 'Sets how much taller a person must appear in the image before an approach alert.',
  'sentry:vehicle_growth': 'Sets how much taller a vehicle must appear before an approach alert. Passing traffic is filtered separately.',
  'sentry:obstruction_delay': 'Sets how long the wide camera must lose detail before an alert. Longer delays ignore brief lighting changes.',
  'sentry:duration': 'Sets how many seconds a person must remain nearby before an alert.',
  'sentry:threshold': 'Sets how hard a bump to the parked car must be to save an event. Lower it if light bumps set it off.',
  'sentry:vehicle': 'Alerts when a vehicle appears to move toward the camera. A vehicle sighting alone never indicates contact.',
  'sentry:obstruction': 'Alerts if the wide camera loses visible detail for several seconds. Darkness can also cause this.',
  'sentry:approach': 'Alerts when a tracked person grows larger in the wide camera, suggesting movement toward the vehicle.',
  'sentry:linger': 'Alerts when a person appears close to the car for the selected time.',
  'sentry:impact': 'Alerts on sustained sharp movement. The sensor cannot tell what caused it. Turning this off keeps the evidence.',
  'sentry:live': 'Keeps a rolling wide-camera recording while parked. Alerts can include a person seen up to 10 seconds before a bump. Uses more battery.',
  'sentry:sensitivity': 'Sets how small a movement of the parked car can save an event. Lower it if passing cars or wind set it off.',
  'sentry:cooldown': 'Sets how long to wait after an event before saving another. Strong bumps in Enhanced Sentry still save, as does ongoing movement once.',
  'sentry:warning': 'Sets how long detected motion must persist before a warning is recorded.',
  'sentry:reset': 'Turns off parked motion monitoring and restores its sensitivity and warning persistence defaults.',
  'conditional:reset': 'Restores the saved stop settings to defaults.',
  'conditional:cem:stop_lights': 'Lets Enhanced Stops use model-predicted stops at traffic lights.',
  'conditional:cem:model_stop_s': 'Sets how far ahead in time to look for a stop predicted by the driving model.',
  'FordPrefLateralControl': ('Chooses BluePilot Curvature, BluePilot Angle or StarPilot Controller. Mach-E and classic Explorer' +
    ' default to StarPilot; other supported Fords default to BluePilot Curvature. Lane centering and offset use the global' +
    ' StarPilot settings. Change while parked.'),
  'FordPrefSteerAngleCurvature': ('Measures curvature from the steering pinion angle instead of the yaw-rate sensor, in control and' +
    ' Panda safety. For Fords with a faulty yaw sensor.'),
  'enable_human_turn_detection_curv': 'Eases off steering while you turn the wheel through a turn yourself.',
  'lane_change_factor_high_curv': 'Scales steering during a lane change. Values under 1.0 soften it.',
  'custom_profile_curv': 'Uses the two predicted-curvature blend settings below instead of the built-in profile.',
  'pc_blend_ratio_low_C_UI_curv': 'Mixes predicted curvature into gentle curves: 0 follows the plan, 1 follows the prediction.',
  'pc_blend_ratio_high_C_UI_curv': 'Mixes predicted curvature into sharp curves: 0 follows the plan, 1 follows the prediction.',
  'FordLowSpeedFactor_ang': 'Scales the low-speed steering response in angle mode. 1.0 is the default feel.',
  'FordHighSpeedFactor_ang': 'Scales the high-speed steering response in angle mode. 1.0 is the default feel.',
  'FordHighSpeedDampening_ang': ('Tunes the straight-road response at highway speed in angle mode: lower it if the car oversteers,' +
    ' raise it if it understeers.'),
  'lane_change_factor_high_ang': 'Scales steering during a lane change in angle mode. Values over 1.0 strengthen it.',
}

# These are initialization explanations, not a second defaults table.
INITIALIZATION = {
  'VolkswagenMuteClusterTakeover': 'Applies after the next startup.',
  'LateralControllerSelection': ('Applies on the next drive. Saved tuning changes stay with the controller you used. ' +
    'Auto Learn requires torque steering.'),
  'UseStarPilotLongitudinalPlanner': 'Applies when the planner next starts: each choice runs a different planner process with its own subscriptions and state.',
  'TurnAssist': ('Applies when driving processes next start: the selected torque controller creates its ' +
    'low-speed feedback controller and filter state at initialization.'),
  'ToyotaAutoHold': 'Requires the next vehicle startup to configure the brake-hold permission in CarParams and Panda safety.',
  'NavAutoDrive': 'Applies next drive.',
  'DisableOpenpilotLongitudinal': 'Requires the next vehicle startup to rebuild cruise ownership and Panda safety configuration.',
  'GMAutoHold': 'First enable requires the next vehicle startup to configure the brake-hold safety permission. An already admitted hold can be disabled live.',
  'VoltOnePedalMode': ('First enable requires the next vehicle startup to configure the braking safety ' +
    'permission. An already admitted mode can be disabled live.'),
  'VoltSNG': 'Applies when the vehicle controller next starts: its fresh resume-plan input is created for the selected stop-and-go mode.',
  'RemoteStartBootsComma': 'Requires a device restart to load the matching Panda ignition firmware.',
  'HKGRemoteStartBootsComma': 'Requires a device restart to load the matching Panda ignition firmware.',
  'IgnoreIgnitionLine': 'Requires a device restart to load the matching Panda ignition firmware.',
  'TeslaWakeOnCAN': 'Applies after the next comma restart.',
  'FordPrefSteerAngleCurvature': 'Requires the next vehicle startup to configure the pinion measurement in Panda safety.',
}


FLM_DESCRIPTIONS = {
  'center_taper_max': (
    'Softens planned steering near straight ahead. Higher reduces small steering corrections more; lower keeps a ' +
    'firmer response. This can calm weaving, but too much can make centering less precise.'),
  'highway_center_taper_max': (
    'Adds straight-ahead softening at highway speeds. Higher softens small corrections more; lower keeps more ' +
    'steering response. This changes steering feel, not your target position in the lane.'),
  'low_speed_angle_assist_max_torque': (
    'Adds low-speed steering help when the wheels have not reached the requested turn angle. Higher allows more ' +
    'extra help; lower limits it. This is an extra-assistance limit, not the car’s overall steering limit.'),
  'curvy_speed_min': (
    'Sets the lower end of the curve-exit smoothing speed range. Higher starts the effect at faster speeds; lower ' +
    'extends it to slower speeds. This changes where steering smoothing applies, not cruise speed.'),
  'curvy_speed_max': (
    'Sets the upper end of the curve-exit smoothing speed range. Higher extends the effect to faster speeds; ' +
    'lower ends it at slower speeds. This changes where steering smoothing applies, not cruise speed.'),
  'curvy_turn_in_trim_speed_min': (
    'Sets the lower end of the curve-entry softening speed range. Higher starts the effect at faster speeds; ' +
    'lower extends it to slower speeds. This changes where Turn-in trim applies, not cruise speed.'),
  'curvy_turn_in_trim_speed_max': (
    'Sets the upper end of the curve-entry softening speed range. Higher extends the effect to faster speeds; ' +
    'lower ends it at slower speeds. This changes where Turn-in trim applies, not cruise speed.'),
  'center_deadband_crawl_deg': (
    'Ignores very small steering tracking errors at crawling speeds. Higher tolerates a larger error before ' +
    'correcting; lower reacts to smaller errors. This can reduce constant tiny corrections, but too much allows ' +
    'more tracking error. Blends with the neighboring speed settings.'),
  'center_deadband_low_deg': (
    'Ignores very small steering tracking errors at low speeds. Higher tolerates a larger error before ' +
    'correcting; lower reacts to smaller errors. This can reduce constant tiny corrections, but too much allows ' +
    'more tracking error. Blends with the neighboring speed settings.'),
  'center_deadband_mid_deg': (
    'Ignores very small steering tracking errors at medium speeds. Higher tolerates a larger error before ' +
    'correcting; lower reacts to smaller errors. This can reduce constant tiny corrections, but too much allows ' +
    'more tracking error. Blends with the neighboring speed settings.'),
  'center_deadband_fast_deg': (
    'Ignores very small steering tracking errors at higher speeds. Higher tolerates a larger error before ' +
    'correcting; lower reacts to smaller errors. This can reduce constant tiny corrections, but too much allows ' +
    'more tracking error. Blends with the neighboring speed settings.'),
  'center_deadband_highway_deg': (
    'Ignores very small steering tracking errors at highway speeds. Higher tolerates a larger error before ' +
    'correcting; lower reacts to smaller errors. This can reduce constant tiny corrections, but too much allows ' +
    'more tracking error. Blends with the neighboring speed settings.'),
  'ff_gain_left': (
    'Sets the extra planned steering effort in left curves, before tracking-error corrections. Higher adds more ' +
    'effort; lower adds less. Negative values reduce the baseline effort. This is the FF gain used by the ' +
    'entry-boost and unwind settings.'),
  'turn_in_boost_left': (
    'Strengthens the FF-gain adjustment while entering a left curve, mainly at lower speeds. Higher strengthens ' +
    'that adjustment; lower weakens it. A positive FF gain adds effort; a negative gain reduces it. No effect ' +
    'with FF gain at zero.'),
  'unwind_taper_left': (
    'Fades the FF-gain adjustment as a left turn straightens out. Higher fades it more; lower keeps more of it ' +
    'during the exit. No effect with FF gain at zero.'),
  'turn_in_threshold_reduction_left': (
    'Makes friction compensation respond sooner to small tracking errors when entering a left curve. Higher makes ' +
    'that response sharper; lower makes it more gradual. Changes the response ramp, not maximum friction ' +
    'compensation. Torque controllers only; no PID friction effect.'),
  'unwind_threshold_increase_left': (
    'Softens friction compensation while straightening out of a left curve, mainly at higher speeds. Higher ' +
    'builds compensation more gradually; lower responds more sharply. Changes the response ramp, not maximum ' +
    'friction compensation. Torque controllers only; no PID friction effect.'),
  'crawl_turn_in_ff_boost_left': (
    'Adds planned steering effort while starting a left turn at very low speeds. Higher adds more help; lower ' +
    'adds less. Unlike Turn-in boost, this can act with FF gain at zero.'),
  'curvy_turn_in_trim_left': (
    'Softens planned steering while entering a left curve within the Turn-in trim speed range. Higher softens the ' +
    'entry more; lower keeps more steering effort. Too much can make turn-in feel weak.'),
  'curvy_unwind_floor_relief_left': (
    'Allows the FF-gain adjustment to fade further when exiting a left curve within the curve-exit speed range. ' +
    'Higher allows more fading; lower retains a higher minimum. Works with Unwind taper or Curvy unwind extra ' +
    'reduction; no effect with FF gain at zero.'),
  'curvy_unwind_extra_reduction_left': (
    'Adds more fading of the FF-gain adjustment when exiting a left curve within the curve-exit speed range. ' +
    'Higher fades it more; lower keeps more. The fade can be limited by Curvy unwind floor relief. No effect with ' +
    'FF gain at zero.'),
  'ff_gain_right': (
    'Sets the extra planned steering effort in right curves, before tracking-error corrections. Higher adds more ' +
    'effort; lower adds less. Negative values reduce the baseline effort. This is the FF gain used by the ' +
    'entry-boost and unwind settings.'),
  'turn_in_boost_right': (
    'Strengthens the FF-gain adjustment while entering a right curve, mainly at lower speeds. Higher strengthens ' +
    'that adjustment; lower weakens it. A positive FF gain adds effort; a negative gain reduces it. No effect ' +
    'with FF gain at zero.'),
  'unwind_taper_right': (
    'Fades the FF-gain adjustment as a right turn straightens out. Higher fades it more; lower keeps more of it ' +
    'during the exit. No effect with FF gain at zero.'),
  'turn_in_threshold_reduction_right': (
    'Makes friction compensation respond sooner to small tracking errors when entering a right curve. Higher ' +
    'makes that response sharper; lower makes it more gradual. Changes the response ramp, not maximum friction ' +
    'compensation. Torque controllers only; no PID friction effect.'),
  'unwind_threshold_increase_right': (
    'Softens friction compensation while straightening out of a right curve, mainly at higher speeds. Higher ' +
    'builds compensation more gradually; lower responds more sharply. Changes the response ramp, not maximum ' +
    'friction compensation. Torque controllers only; no PID friction effect.'),
  'crawl_turn_in_ff_boost_right': (
    'Adds planned steering effort while starting a right turn at very low speeds. Higher adds more help; lower ' +
    'adds less. Unlike Turn-in boost, this can act with FF gain at zero.'),
  'curvy_turn_in_trim_right': (
    'Softens planned steering while entering a right curve within the Turn-in trim speed range. Higher softens ' +
    'the entry more; lower keeps more steering effort. Too much can make turn-in feel weak.'),
  'curvy_unwind_floor_relief_right': (
    'Allows the FF-gain adjustment to fade further when exiting a right curve within the curve-exit speed range. ' +
    'Higher allows more fading; lower retains a higher minimum. Works with Unwind taper or Curvy unwind extra ' +
    'reduction; no effect with FF gain at zero.'),
  'curvy_unwind_extra_reduction_right': (
    'Adds more fading of the FF-gain adjustment when exiting a right curve within the curve-exit speed range. ' +
    'Higher fades it more; lower keeps more. The fade can be limited by Curvy unwind floor relief. No effect with ' +
    'FF gain at zero.'),
}
FLM_DESCRIPTIONS.update({
  'friction_threshold_' + speed: (
    'Shapes small steering corrections at ' + label + '. Higher makes compensation build more gradually; ' +
    'lower makes it respond sooner. Auto Learn can refine an accepted finding.')
  for speed, label in (('crawl', 'crawling speeds'), ('low', 'low speeds'), ('mid', 'medium speeds'),
                       ('fast', 'higher speeds'), ('highway', 'highway speeds'))
})


def purpose(row):
  key = row.key
  if key.startswith("longdev:"):
    from openpilot.starpilot.longitudinal.developer_tuning import FIELDS, PREFIX
    field = FIELDS.get(key.removeprefix(PREFIX).removesuffix(":reset"))
    return field[-1] if field is not None else None
  if key == 'AlphaLongitudinalEnabled' and is_tesla((row.capability or ('',))[0]):
    return alpha_long_description(row.capability[0])
  if key in DESCRIPTIONS:
    return DESCRIPTIONS[key]
  if key.startswith(('wheel:', 'conditional:button:')):
    return f'Assigns the action performed by {row.label.lower()}.'
  if key.startswith('profile:'):
    parts = key.split(':')
    category = parts[2] if len(parts) >= 3 else None
    if category in CATEGORY_HELP:
      if len(parts) == 3:
        return CATEGORY_HELP[category]
      return {'following': 'Sets following time at this speed. Higher values leave more space.',
              'acceleration': 'Sets the acceleration limit at this speed. Higher values allow stronger acceleration.',
              'braking': 'Sets braking response at this speed. Higher values allow stronger braking.'}[category]
  if key.startswith(('Aggressive', 'Standard', 'Relaxed', 'Traffic')):
    if key == 'TrafficFollow':
      return 'Sets following time at low speeds in Traffic mode, blending toward Aggressive as speed rises.'
    suffix = next((name for name in VALUE_HELP if key.endswith(name)), None)
    value = VALUE_HELP.get(suffix)
    return value + ' Blends toward Aggressive as speed rises in Traffic mode.' if value and key.startswith('Traffic') else value
  if key in SLC_OFFSET_KEYS:
    return 'Adds or subtracts this offset from the accepted speed limit within the displayed speed range.'
  if key.startswith('model_input:'):
    return "Chooses which version of the driving model this personality uses. Model default follows the model's own choice."
  if key.startswith('sentry:wifi:'):
    return 'Keeps Sentry off while connected to this network. It arms again about 2½ minutes after the connection ends.'
  if key.startswith('long_repair:'):
    return 'Restores the default value of this invalid longitudinal setting.'
  if key.startswith('long_reset:'):
    return 'Restores the default following and jerk settings for this driving personality.'
  if key.startswith('display:auto:'):
    return 'Returns this brightness setting to the automatic display policy.'
  if key.startswith('sounds:auto:'):
    return 'Returns this alert volume to the ambient-sound policy.'
  if key.startswith('pip:format:'):
    return 'Selects camera crop dimensions matching the source camera image.'
  if key.startswith('pip:mask:'):
    return 'Moves the camera-image crop center along the indicated axis.'
  if key.startswith('torque:surface:'):
    return ('Clears accepted findings and manual overrides for this vehicle. Keeps Auto Learn history.'
            if key == 'torque:surface:reset' else
            FLM_DESCRIPTIONS.get(key.removeprefix('torque:surface:')))
  if key.startswith('torque:'):
    field = key.split(':')[1]
    return {'factor': 'Sets the lateral-acceleration-to-torque conversion for compatible steering controllers.',
            'friction': 'Sets steering friction compensation around changes in steering direction.',
            'gain': 'Sets how strongly the steering controller responds to tracking error.',
            'ratio': 'Sets the steering-wheel ratio used by the vehicle model.',
            'full_delay': 'Sets the full steering delay used to anticipate the vehicle response.',
            'automatic_delay': 'Chooses a learned or vehicle/custom steering delay.',
            'learning': 'Chooses whether compatible steering geometry and torque learning are used or overridden.',
            'geometry_reset': 'Restores the vehicle steering ratio and full delay.'}.get(field)
  if key in ('torque_adopt', 'torque_rebase', 'torque_gain_rebase', 'torque_reset', 'torque_reset_profile'):
    return {'torque_adopt': 'Keeps the existing steering adjustments in a vehicle-specific tuning profile.',
            'torque_rebase': 'Reviews the saved steering adjustments against the current vehicle tune.',
            'torque_gain_rebase': 'Reviews the saved steering response against the selected controller.',
            'torque_reset': 'Restores the default steering tuning profiles.',
            'torque_reset_profile': 'Restores the vehicle tuning for this model.'}[key]
  return None


def description(row):
  """Keep actual error/prerequisite information after the setting's purpose."""
  if row.key == 'DisableOpenpilotLongitudinal' and (row.capability or ())[1:2] == ('toyota',):
    return row.reason
  base = purpose(row)
  if base is None:
    return row.reason
  if row.key in ('RecordAudio', 'RecordFront') and row.reason:
    return f"{row.reason} {base}"
  suffix = INITIALIZATION.get(row.key, '')
  if row.key == 'steering_delay':
    suffix = row.reason.strip()
  if row.key.startswith('torque:surface:'):
    suffix = row.reason.strip()
    if row.key != 'torque:surface:reset':
      suffix = ('Zero keeps this stage’s original baseline. The % is an adjustment to this stage, ' +
                'not a percentage of overall steering strength. ' + suffix).strip()
  if row.key.startswith('torque:') and row.key.split(':')[1] in ('factor', 'friction', 'gain'):
    suffix = ('First activation of a manual tuning owner requires a driving-process restart. An ' +
      'already active owner refreshes saved adjustments during the drive.')
  if row.key == 'ForceAutoTuneOff':
    suffix = ('The native torque learner and controller eligibility are initialized when driving ' +
      'processes start; compatible live learning consumers also recheck the preference.')
  if row.key == 'AlwaysOnLateral' and 'Applies after the next startup' in row.reason:
    suffix = ('The pending vehicle configuration needs the next startup to admit its steering and ' +
      'native button permissions. An already admitted configuration refreshes the steering preference during the drive.')
  if row.key.startswith('wheel:'):
    suffix = ('Axis-pause and AOL assignments require the next vehicle startup to configure the ' +
      'native button permissions. Other actions refresh during the drive.')
  if row.key == 'GMLongitudinalTune':
    suffix = 'ACC Tune refreshes during the drive.'
  warning = row.reason.strip().removeprefix('Saved for this vehicle. ')
  # These owner reasons only repeat the purpose above while the row works.
  if row.available and (row.key.startswith('lane_change:') or row.key == 'StarPortTallHevc'):
    warning = ''
  related = any(word in warning.lower() for word in
    ('temporarily ignored', 'temporarily ignores', 'fixed torque conversion', 'inactive while', 'custom display is off',
     'require', 'needs', 'uses its vehicle tune', 'unavailable', 'paused'))
  actionable = warning and (related or (not row.available or row.repair_value) and any(word in warning.lower() for word in
    ('invalid', 'unreadable', 'cannot be read', 'unavailable', 'not supported', 'not available', 'turn on', 'repair', 'not detected', 'paused', 'required')))
  if actionable and warning not in base and warning not in suffix:
    suffix = (suffix + ' ' + warning).strip()
  return ' '.join(value for value in (base, suffix) if value)
