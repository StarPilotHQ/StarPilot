// How Galaxy arranges a page's saved settings. Rows, values and availability still come from the device.
// A terse card explains its rows once, in its description. A card with `unless` gives its rows to a later card at that saved value.
const card = (key, title, icon, ids, extra = {}) => ({ key: "group:" + key, title, icon, ids, ...extra })

const CARDS = {
  sentry: [
    card("monitor", "Parked monitoring", "bi-shield-lock", ["sentry:enabled", "sentry:reset"], { terse: true }),
    card("motion", "Motion sensitivity", "bi-sliders", ["sentry:sensitivity", "sentry:warning"],
      { collapsed: true, unless: ["sentry:live", "On"] }),
    card("pauses", "Cooldown & Wi-Fi", "bi-pause-circle", ["sentry:cooldown", "sentry:wifi:*"], { collapsed: true }),
    card("enhanced", "Enhanced Sentry", "bi-camera-video", ["sentry:live"],
      { terse: true, desc: "Buffers video and checks for people while parked. Uses more battery." }),
    card("people", "People", "bi-person", ["sentry:approach", "sentry:linger", "sentry:person_score", "sentry:growth", "sentry:duration"], { collapsed: true }),
    card("vehicles", "Vehicles", "bi-car-front", ["sentry:vehicle", "sentry:vehicle_score", "sentry:vehicle_growth"], { collapsed: true }),
    card("movement", "Movement", "bi-activity", ["sentry:sensitivity", "sentry:warning", "sentry:impact", "sentry:threshold"], { collapsed: true }),
    card("recording", "Cameras & recording", "bi-camera-video", ["sentry:cabin", "sentry:obstruction", "sentry:obstruction_delay"], { collapsed: true }),
  ],
  display: [
    card("brightness", "Brightness & Timeouts", "bi-brightness-high", ["StarPilotDisplayPreferencesEnabled", "ScreenBrightness",
      "ScreenBrightnessOnroad", "ScreenTimeout", "ScreenTimeoutOnroad"]),
    card("sleep", "Screen Sleep", "bi-moon-stars", ["TurnOffCommaScreen", "OnroadScreenOffMinutes", "KeepScreenOnGpuLoading"]),
    card("driving", "Driving Screen & Indicators", "bi-window-fullscreen", ["CameraView", "DriverCamera", "HideLeadMarker", "LeadInfo",
      "ShowBrakeStatus", "WheelBrakeLights", "RetainCameraSaturation", "DeveloperSidebar", "StockConfidenceBallWidget", "HidePersonalityAlerts", "DisablePostDriveStats"]),
    card("border", "Border & Motion", "bi-border-outer", ["BlindSpotMetrics", "SignalMetrics", "DisableBorderAnimations", "ReduceBorderAnimations"],
      { collapsed: true, desc: "Colored border signals and how much they animate." }),
  ],
  slc: [
    card("signs", "Speed Limit Signs", "bi-signpost-split", ["ShowSpeedLimits"]),
    card("control", "Speed Limit Control", "bi-speedometer2", ["SpeedLimitController", "SLCOnEngage"]),
    card("prompts", "Limits & Prompts", "bi-chat-square-dots", ["SLCConfirmation", "SLCOverrideMode", "SLCWheelOverride",
      "SLCAdvanceHigherSeconds", "SLCAdvanceLowerSeconds"]),
    card("sources", "Sources", "bi-diagram-3", ["SLCPriority1", "SLCPriority2", "SLCPriority3", "SLCVisionMinimumMPH"]),
    card("offsets", "Offsets", "bi-sliders2", ["slc:offset:*", "slc_reset"],
      { terse: true, desc: "Drive this much above or below the accepted limit in each speed range." }),
  ],
  profiles: [
    card("stopping", "Stopping", "bi-sign-stop", ["ForceStops", "AutoResumeStopSigns", "ForceStopDistanceOffset", "conditional:cem:stop_lights",
      "conditional:cem:model_stop_s", "profile:stopped_gap"]),
    card("feel", "Driving Feel", "bi-speedometer", ["LeadApproachBuffer", "FasterLeadTakeoff", "ConvergeToSetSpeed", "CoastDownhills",
      "DownhillSpeedSurplus", "LowSpeedCruiseOnSet", "DisengageOnAccelerator"]),
    card("presets", "Global Presets", "bi-graph-up-arrow", ["profile:global_acceleration", "profile:global_braking"]),
    card("planner", "Planner Overrides", "bi-gear-wide-connected", ["UseStarPilotLongitudinalPlanner", "CustomPersonalities",
      "long_repair:*", "reset_profiles"]),
  ],
  sounds: [
    card("volumes", "Alert Volumes", "bi-volume-up", ["WarningImmediateVolume", "WarningSoftVolume", "RefuseVolume", "PromptDistractedVolume",
      "PromptVolume", "AolEngageVolume", "AccEngageVolume"], { desc: "Auto starts from a 50% baseline and follows cabin noise." }),
    card("alerts", "Optional Alerts", "bi-bell", ["GreenLightAlert", "LeadDepartingAlert", "LoudBlindspotAlert",
      "LoudBlindspotAlertWhenDisengaged"]),
    card("pack", "Sound Pack", "bi-music-note-list", ["SoundPack"]),
  ],
  lane_change: [
    card("general", "General", "bi-signpost-split", ["lane_change:enabled", "lane_change:one", "lane_change:speed", "lane_change:pace",
      "lane_change:automatic_turn_initiation", "lane_change:reset"]),
    card("auto", "Automatic Lane Changes", "bi-magic", ["lane_change:auto", "lane_change:require_cruise", "lane_change:delay", "lane_change:width"]),
    card("gap", "Gap Closing", "bi-arrows-collapse", ["lane_change:close_gap", "lane_change:close_gap_seconds"]),
  ],
  curve: [
    card("curve", "Curve Speed Control", "bi-bezier2", ["CurveSpeedController", "CurveSpeedControllerNoLead", "ShowCSCStatus", "GentleCurveSlowdown"]),
    card("learned", "Learned Calibration", "bi-mortarboard", ["curve_reset"],
      { collapsed: true, desc: "What StarPilot has learned about how you take curves." }),
  ],
  power: [
    card("parked", "Parked Power", "bi-moon-stars", ["power:*"]),
    card("cooling", "Cooling", "bi-fan", ["AggressiveCoolingEnabled"]),
  ],
}

// Child rows, and the parent value that makes them irrelevant.
const CHILDREN = {
  display: [
    ["StarPilotDisplayPreferencesEnabled", "Off", ["ScreenBrightness", "ScreenBrightnessOnroad", "ScreenTimeout", "ScreenTimeoutOnroad"]],
    ["TurnOffCommaScreen", "Off", ["OnroadScreenOffMinutes"]],
    ["HideLeadMarker", "Off", ["LeadInfo"]],
    ["DisableBorderAnimations", "On", ["ReduceBorderAnimations"]],
  ],
  // Sources stay: they are saved separately and the signs use them too.
  slc: [["SpeedLimitController", "Off", ["SLCOnEngage", "SLCConfirmation", "SLCOverrideMode", "SLCWheelOverride",
    "SLCAdvanceHigherSeconds", "SLCAdvanceLowerSeconds", "slc:offset:*", "slc_reset"]]],
  // Stop lights and Model stop time stay: conditional mode and takeoffs use them without Enhanced Stops.
  profiles: [["ForceStops", "Off", ["AutoResumeStopSigns", "ForceStopDistanceOffset"]], ["CoastDownhills", "Off", ["DownhillSpeedSurplus"]]],
  lane_change: [
    ["lane_change:auto", "Off", ["lane_change:require_cruise", "lane_change:delay", "lane_change:width"]],
    ["lane_change:close_gap", "Off", ["lane_change:close_gap_seconds"]],
  ],
  curve: [["CurveSpeedController", "Off", ["CurveSpeedControllerNoLead", "ShowCSCStatus"]]],
  power: [["power:enabled", "Stock", ["power:hours", "power:volts"]]],
  sentry: [["sentry:enabled", "Off", ["sentry:live", "sentry:sensitivity", "sentry:warning", "sentry:cooldown", "sentry:wifi:*"]],
    ["sentry:live", "Off", ["sentry:approach", "sentry:linger", "sentry:impact", "sentry:person_score", "sentry:vehicle_score",
      "sentry:vehicle_growth", "sentry:obstruction_delay", "sentry:growth", "sentry:duration", "sentry:threshold", "sentry:vehicle", "sentry:obstruction", "sentry:cabin"]]],
  starport_options: [["StarPortAllowHevc", "Off", ["StarPortTallHevc"]]],
}

// Long explanations that open from their first sentence. Never a row whose later text is a safety warning.
const BRIEF = new Set(["SLCOnEngage", "SLCConfirmation", "lane_change:require_cruise", "power:enabled"])

const matches = (ids, id) => ids.some(item => item === id || (item.endsWith("*") && id.startsWith(item.slice(0, -1))))

export const settingBrief = row => BRIEF.has(row?.id) && row.available !== false

// An unnamed status row belongs with the next named row, or the previous one at the end of the page.
function anchorId(rows, index) {
  if (rows[index]?.id) return rows[index].id
  return rows.slice(index).find(row => row.id)?.id || rows.slice(0, index).findLast(row => row.id)?.id || ""
}

export function settingParent(page, rows, index) {
  const id = anchorId(rows, index)
  const rule = id && CHILDREN[page]?.find(([, , ids]) => matches(ids, id))
  const parent = rule && rows.find(row => row.id === rule[0])
  if (!parent) return null
  // Keep a row that needs repair, or one that works while its parent is blocked: it may be what unblocks it.
  const row = rows[index]
  const needed = !!row.repairValue || (row.available && !parent.available)
  return { row: parent, hidden: parent.value === rule[1] && !needed }
}

export function groupSettings(page, rows, entries) {
  const layout = CARDS[page]?.filter(({ unless }) => !unless || !rows.some(row => row.id === unless[0] && row.value === unless[1]))
  if (!layout || rows.some(row => row.heading)) return null
  const cards = layout.map(({ key, title, icon, desc, collapsed }) => ({ key, title, icon, desc, collapsible: !!collapsed, open: !collapsed, entries: [] }))
  const place = rows.map((row, index) => {
    const id = anchorId(rows, index)
    return layout.findIndex(({ ids }) => matches(ids, id))
  })
  // A setting this table doesn't know yet stays beside the row before it.
  place.forEach((at, index) => { if (at < 0) place[index] = index ? place[index - 1] : 0 })
  const order = entry => {
    const at = layout[place[entry.index]].ids.findIndex(item => matches([item], anchorId(rows, entry.index)))
    return at < 0 ? Infinity : at
  }
  for (const entry of entries) {
    const at = place[entry.index]
    const quiet = layout[at].terse && entry.row.id && entry.row.available && !entry.row.repairValue && !entry.row.confirm
    cards[at].entries.push(quiet ? { ...entry, row: { ...entry.row, reason: "" } } : entry)
  }
  for (const item of cards) {
    const ranks = new Map()
    let last = 0
    for (const entry of item.entries) {
      const rank = order(entry)
      last = rank === Infinity ? last : rank
      ranks.set(entry, last)
    }
    item.entries.sort((a, b) => ranks.get(a) - ranks.get(b) || a.index - b.index)
  }
  return cards.filter(item => item.entries.length)
}
