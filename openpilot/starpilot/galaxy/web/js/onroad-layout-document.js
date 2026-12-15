import { LEAD_INFO } from "./projection-layout.js"

export const PROFILES = ["large", "compact"]
const COLORS = ["cardFill", "cardBorder", "text"]
export const ROAD_COLORS = ["path", "pathEdge", "laneLines"]
// "default" is a legacy saved value that now renders as acceleration colors.
export const PATH_MODES = ["default", "color", "rainbow", "acceleration"]
export const HEX = /^#[0-9a-fA-F]{8}$/
const keysEqual = (value, keys) => value && typeof value === "object" && !Array.isArray(value) &&
  Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key))
const largeWheel = (widget, profile, projection) => !projection && profile === "large" && widget?.kind === "steering_wheel"
export const wheelRotationAvailable = (widget, profile, projection) => largeWheel(widget, profile, projection) && widget.rotateToggle === true
const positive = (value) => Number.isFinite(value) && value > 0 && value <= 8192
const object = (value) => value && typeof value === "object" && !Array.isArray(value)
const frontmostOrder = (order, profile) => {
  const pinned = Object.entries(profile.widgets || {}).filter(([, widget]) => widget.frontmost === true).map(([id]) => id)
  return pinned.length <= 1 && (!pinned.length || order.at(-1) === pinned[0])
}

// Display preferences ride along in the draft but are not part of the rendered layout.
export const layoutDocument = ({ display, ...document }) => document
export const previewDocument = document => ({ ...layoutDocument(document), developerSidebar: document.display?.DeveloperSidebar === "On" })
// The device sends them beside the layout; the editor keeps them in its draft so Save, undo and reload cover them.
export const withDisplay = (data) => !object(data?.display) || !Array.isArray(data.display.rows) ? data : {
  ...data, display: data.display.rows,
  document: { ...data.document, display: { ...data.display.values } },
  defaults: { ...data.defaults, display: { ...data.display.defaults } }
}

export function orderedWidgetIds(document, metadata, profile) {
  return document.widgetOrder?.[profile] || metadata.profiles[profile].widgetOrder || Object.keys(metadata.profiles[profile].widgets)
}

export function widgetPalette(document, metadata, profile, id) {
  const colors = metadata.profiles[profile].widgets[id].colors
  return {
    ...Object.fromEntries(Object.entries(colors).map(([key, value]) => [key, value ?? document.palette[key]])),
    ...document.widgetColors[profile][id]
  }
}

export const withAlpha = (color, factor) => color.slice(0, 7) + Math.floor(parseInt(color.slice(7), 16) * factor).toString(16).padStart(2, "0")

// Steering wheels resize as a square ("size"); box widgets such as the Android Auto map take a width and height.
export function widgetSize(widget, position) {
  if (widget.iconSize && position?.display === "icons") return [widget.iconSize, widget.iconSize]
  if (widget.sizes && Array.isArray(widget.sizes[position?.size])) {
    // A widget with a size percentage (signal) scales its chosen style.
    const scale = widget.scale && Number.isInteger(position?.scale) ? position.scale / 100 : 1
    const [width, height] = widget.sizes[position.size]
    return [width, height + (widget.wifiNameHeight && position.wifiName === true ? widget.wifiNameHeight : 0)].map(side => Math.round(side * scale))
  }
  if (widget.scale && Number.isInteger(position?.scale)) return [Math.round(widget.width * position.scale / 100), Math.round(widget.height * position.scale / 100)]
  if (widget.kind === "uniden_alerts" && Number.isInteger(position?.scale)) return [Math.round(widget.width * position.scale / 100), Math.round(widget.height * position.scale / 100)]
  if (widget.box) return [position?.width ?? widget.width, position?.height ?? widget.height]
  if (widget.resizable) return [position?.size ?? widget.width, position?.size ?? widget.height]
  return [widget.width, widget.height]
}

export const speedDisplay = (document) => document?.hideCurrentSpeed === true ? "max" : document?.showMaxSpeed !== false ? "both" : "speed"

export function speedDisplayRect(widget, document) {
  return widget?.speedRects?.[document?.centerSpeedDisplay === true ? "centered" : "left"]?.[speedDisplay(document)] ?? null
}

// The speed widget's box is only as big as its Show choice draws.
export function withSpeedDisplay(profile, document) {
  const speed = profile?.widgets?.current_speed, rect = speedDisplayRect(speed, document)
  if (!rect) return profile
  return { ...profile, widgets: { ...profile.widgets, current_speed: { ...speed, width: rect[2], height: rect[3] } } }
}

export function placementLimits(profile, id, layout = null) {
  const widget = profile.widgets[id], bounds = widget.bounds || profile.bounds
  const [width, height] = widgetSize(widget, layout?.[id])
  const limits = {
    minX: bounds.x, maxX: bounds.x + bounds.width - width,
    minY: bounds.y, maxY: bounds.y + bounds.height - height
  }
  const confirmation = widget.confirmation
  if (confirmation && !(widget.kind === "cruise_limits" && widget.scale) && (layout?.[id]?.enabled ?? widget.default.enabled)) {
    limits.minX = Math.max(limits.minX, bounds.x - confirmation.x)
    limits.maxX = Math.min(limits.maxX, bounds.x + bounds.width - confirmation.x - confirmation.width)
    limits.minY = Math.max(limits.minY, bounds.y - confirmation.y)
    limits.maxY = Math.min(limits.maxY, bounds.y + bounds.height - confirmation.y - confirmation.height)
  }
  return limits
}

// The largest box that still fits from the widget's current corner, within its own limits.
export function clampBox(profile, id, position, width, height) {
  const widget = profile.widgets[id], box = widget.box, bounds = widget.bounds || profile.bounds
  if (!box || !Number.isFinite(width) || !Number.isFinite(height)) return null
  if (widget.aspectRatio) {
    const ratio = widget.aspectRatio
    const scale = width !== position.width ? width : height * ratio
    width = Math.max(box.minWidth, box.minHeight * ratio, Math.min(scale, box.maxWidth,
      box.maxHeight * ratio, bounds.x + bounds.width - position.x, (bounds.y + bounds.height - position.y) * ratio))
    height = width / ratio
  }
  return {
    width: Math.round(Math.max(box.minWidth, Math.min(box.maxWidth, bounds.x + bounds.width - position.x, width))),
    height: Math.round(Math.max(box.minHeight, Math.min(box.maxHeight, bounds.y + bounds.height - position.y, height)))
  }
}

export function clampPlacement(profile, id, x, y, layout = null) {
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Object.hasOwn(profile.widgets, id)) return null
  const { minX, maxX, minY, maxY } = placementLimits(profile, id, layout)
  const position = { x: Math.max(minX, Math.min(maxX, Math.round(x))), y: Math.max(minY, Math.min(maxY, Math.round(y))) }
  return overlapsReserved(profile, id, position.x, position.y, layout) ? null : position
}

export function overlapsReserved(profile, id, x, y, layout = null) {
  const widget = profile.widgets[id]
  const owner = Object.keys(profile.widgets).find(key => profile.widgets[key].confirmation)
  const positions = layout || Object.fromEntries(Object.entries(profile.widgets).map(([key, item]) => [key, item.default]))
  if (owner && positions[owner]?.enabled) {
    const at = positions[owner], ownerWidget = profile.widgets[owner]
    const [ownerWidth, ownerHeight] = widgetSize(ownerWidget, at)
    const area = owner === "cruise_limits" && ownerWidget.scale
      ? { x: 0, y: 0, width: ownerWidth, height: ownerHeight }
      : ownerWidget.confirmation
    const critical = owner === "speed_limit" ? ["max_speed", "torque_bar"] : ["torque_bar"]
    const ownerX = id === owner ? x : at.x, ownerY = id === owner ? y : at.y
    // At its default spot the Horizon HUD draws the cruise card at the top right, clear of the torque bar.
    const horizonHome = owner === "cruise_limits" && ownerWidget.horizonHome === true &&
      ownerX === ownerWidget.default.x && ownerY === ownerWidget.default.y
    const overlaps = (a, b) => a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y
    const panel = { x: (id === owner ? x : at.x) + area.x, y: (id === owner ? y : at.y) + area.y, width: area.width, height: area.height }
    if (ownerHeight > area.y + area.height) {
      panel.x = id === owner ? x : at.x
      panel.width = Math.max(area.x + area.width, ownerWidth)
      panel.height = ownerHeight - area.y
    }
    if (!horizonHome && critical.some(key => {
      if ((id !== owner && id !== key) || !positions[key]?.enabled) return false
      const [width, height] = widgetSize(profile.widgets[key], positions[key])
      const obstacle = profile.widgets[key].confirmationObstacle || { x: 0, y: 0, width, height }
      return overlaps(panel, {
        x: (id === key ? x : positions[key].x) + obstacle.x,
        y: (id === key ? y : positions[key].y) + obstacle.y, width: obstacle.width, height: obstacle.height
      })
    })) return true
  }
  const pair = profile.speedPair
  if (pair && (id === "current_speed" || id === "cruise_limits")) {
    const otherId = id === "current_speed" ? "cruise_limits" : "current_speed"
    const other = positions[otherId]
    if (other.enabled) {
      const [width, height] = widgetSize(widget, positions[id])
      const [otherWidth, otherHeight] = widgetSize(profile.widgets[otherId], other)
      const left = Math.max(profile.bounds.x, Math.min(x + pair[id], pair.right - width))
      const otherLeft = Math.max(profile.bounds.x, Math.min(other.x + pair[otherId], pair.right - otherWidth))
      if (left < otherLeft + otherWidth && otherLeft < left + width &&
          y < other.y + otherHeight && other.y < y + height) return true
    }
  }
  if (widget.layer === "underlay") return false
  const [width, height] = widgetSize(widget, layout?.[id])
  const intersects = (left, top, otherWidth, otherHeight) => x < left + otherWidth && x + width > left &&
    y < top + otherHeight && y + height > top
  return profile.reservedZones.some((zone) => intersects(zone.x, zone.y, zone.width, zone.height))
}

export function previewPoint(event, rect, profile) {
  if (!rect?.width || !rect?.height) return null
  return {
    x: (event.clientX - rect.left) * profile.width / rect.width,
    y: (event.clientY - rect.top) * profile.height / rect.height
  }
}

// Legacy saved layouts retain this field even though the paired speed widget uses fixed alignment.
export const SPEED_ALIGNMENTS = ["left", "center", "right"]
// The Developer page's "3D drive render" choice; the layout editor only carries it through a save.
// Fields the Developer page owns: the layout editor carries them through a save and "Reset to stock" keeps them.
export const DEVELOPER_FIELDS = ["driveRender", "blackWhileStreaming", "renderObjects"]
// Android Auto display switches, independent of the comma screen's preferences.
export const PROJECTION_DISPLAY_SWITCHES = ["blindSpotBorder", "signalBorder", "blindSpotCamera", "hidePersonalityAlerts", "wheelPedalFeedback", "leadIndicator", "mapNorthUp"]

export function validDocument(document, metadata) {
  if (!object(document)) return false
  const profiles = metadata?.projection === true ? ["large"] : PROFILES
  if (!keysEqual(document, ["version", "palette", "layouts", "widgetColors", "roadColors", ...(Object.hasOwn(document, "widgetOrder") ? ["widgetOrder"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "centerSpeedDisplay") ? ["centerSpeedDisplay"] : []), ...(Object.hasOwn(document, "hideCurrentSpeed") ? ["hideCurrentSpeed"] : []), ...(Object.hasOwn(document, "speedSources") ? ["speedSources"] : []), ...(Object.hasOwn(document, "speedSourcesCard") ? ["speedSourcesCard"] : []), ...(Object.hasOwn(document, "speedAlign") ? ["speedAlign"] : []), ...(Object.hasOwn(document, "clock24Hour") ? ["clock24Hour"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "blindSpotLaneShading") ? ["blindSpotLaneShading"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "mapNorthUp") ? ["mapNorthUp"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "autoHideWidgetBar") ? ["autoHideWidgetBar"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "navAutoHide") ? ["navAutoHide"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "navPopout") ? ["navPopout"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "reduceMotion") ? ["reduceMotion"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "borderWidth") ? ["borderWidth"] : []), ...(Object.hasOwn(document, "showMaxSpeed") ? ["showMaxSpeed"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "speedDisplayOffset") ? ["speedDisplayOffset"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "compactCluster") ? ["compactCluster"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "compactBoard") ? ["compactBoard"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "deskMode") ? ["deskMode"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "driveRender") ? ["driveRender"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "blackWhileStreaming") ? ["blackWhileStreaming"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "renderObjects") ? ["renderObjects"] : []), ...(metadata?.projection !== true && Object.hasOwn(document, "display") ? ["display"] : []), ...(metadata?.projection === true && Object.hasOwn(document, "largeUiGammaTrial") ? ["largeUiGammaTrial"] : []), ...(metadata?.projection === true ? PROJECTION_DISPLAY_SWITCHES.filter(key => Object.hasOwn(document, key)) : []), ...(metadata?.projection === true && Object.hasOwn(document, "leadInfo") ? ["leadInfo"] : [])]) || (metadata?.projection === true ? document.version !== 8 : document.version !== 21) ||
    (Object.hasOwn(document, "centerSpeedDisplay") && typeof document.centerSpeedDisplay !== "boolean") ||
    (Object.hasOwn(document, "mapNorthUp") && typeof document.mapNorthUp !== "boolean") ||
    (Object.hasOwn(document, "hideCurrentSpeed") && typeof document.hideCurrentSpeed !== "boolean") ||
    (Object.hasOwn(document, "speedSources") && typeof document.speedSources !== "boolean") ||
    (Object.hasOwn(document, "speedSourcesCard") && typeof document.speedSourcesCard !== "boolean") ||
    (Object.hasOwn(document, "speedAlign") && !SPEED_ALIGNMENTS.includes(document.speedAlign)) ||
    (Object.hasOwn(document, "clock24Hour") && typeof document.clock24Hour !== "boolean") ||
    (Object.hasOwn(document, "borderWidth") && (!Number.isInteger(document.borderWidth) || document.borderWidth < 50 ||
      document.borderWidth > 100 || document.borderWidth % 5 !== 0)) ||
    (Object.hasOwn(document, "blindSpotLaneShading") && typeof document.blindSpotLaneShading !== "boolean") ||
    (Object.hasOwn(document, "autoHideWidgetBar") && typeof document.autoHideWidgetBar !== "boolean") ||
    (Object.hasOwn(document, "navAutoHide") && typeof document.navAutoHide !== "boolean") ||
    (Object.hasOwn(document, "compactCluster") && typeof document.compactCluster !== "boolean") ||
    (Object.hasOwn(document, "compactBoard") && typeof document.compactBoard !== "boolean") ||
    (Object.hasOwn(document, "deskMode") && typeof document.deskMode !== "boolean") ||
    (Object.hasOwn(document, "navPopout") && !["card", "pill"].includes(document.navPopout)) ||
    (Object.hasOwn(document, "reduceMotion") && typeof document.reduceMotion !== "boolean") ||
    (Object.hasOwn(document, "showMaxSpeed") && typeof document.showMaxSpeed !== "boolean") ||
    (Object.hasOwn(document, "speedDisplayOffset") && (!Number.isFinite(document.speedDisplayOffset) || document.speedDisplayOffset < -5 || document.speedDisplayOffset > 5)) ||
    (Object.hasOwn(document, "driveRender") && typeof document.driveRender !== "boolean") ||
    (Object.hasOwn(document, "blackWhileStreaming") && typeof document.blackWhileStreaming !== "boolean") ||
    (Object.hasOwn(document, "renderObjects") && typeof document.renderObjects !== "boolean") ||
    (Object.hasOwn(document, "display") && (!object(document.display) || !Object.values(document.display).every((value) => typeof value === "string"))) ||
    (Object.hasOwn(document, "largeUiGammaTrial") && typeof document.largeUiGammaTrial !== "boolean") ||
    PROJECTION_DISPLAY_SWITCHES.some(key => Object.hasOwn(document, key) && typeof document[key] !== "boolean") ||
    (Object.hasOwn(document, "leadInfo") && !LEAD_INFO.includes(document.leadInfo)) ||
    !keysEqual(document.palette, COLORS) || !COLORS.every((key) => HEX.test(document.palette[key])) ||
    !keysEqual(document.layouts, profiles) || !keysEqual(document.widgetColors, profiles) || !keysEqual(document.roadColors, profiles)) return false
  if (Object.hasOwn(document, "widgetOrder") && (!object(document.widgetOrder) ||
    !Object.entries(document.widgetOrder).every(([name, order]) => profiles.includes(name) && Array.isArray(order) &&
      order.length === Object.keys(metadata.profiles[name].widgets).length && new Set(order).size === order.length &&
      order.every(id => typeof id === "string" && Object.hasOwn(metadata.profiles[name].widgets, id)) &&
      frontmostOrder(order, metadata.profiles[name])))) return false
  return profiles.every((name) => {
    const profile = withSpeedDisplay(metadata.profiles[name], document), layout = document.layouts[name]
    const road = document.roadColors[name]
    if (!object(road) || !Object.entries(road).every(([key, value]) => key === "pathMode" ? PATH_MODES.includes(value) :
      (ROAD_COLORS.includes(key) || key === "leadMarker") &&
      typeof value === "string" && HEX.test(value))) return false
    const colors = document.widgetColors[name]
    if (!object(colors) || !Object.entries(colors).every(([id, overrides]) => {
      const fields = profile.widgets[id]?.colors
      return fields && Object.keys(fields).length > 0 && object(overrides) && Object.entries(overrides).every(([key, value]) =>
        Object.hasOwn(fields, key) && typeof value === "string" && HEX.test(value))
    })) return false
    return keysEqual(layout, Object.keys(profile.widgets)) && Object.entries(layout).every(([id, position]) => {
      const widget = profile.widgets[id], limits = placementLimits(profile, id, layout)
      if (name === 'large' && id === 'current_speed' && metadata?.projection !== true &&
          widget.anchorShift && !document.centerSpeedDisplay) {
        limits.minX = profile.bounds.x
        limits.maxX = profile.bounds.x + (widget.bounds || profile.bounds).width - widgetSize(widget, position)[0]
      }
      const resizable = widget.resizable, box = widget.box, opacity = widget.opacity
      const rotate = wheelRotationAvailable(widget, name, metadata?.projection === true) && object(position) && Object.hasOwn(position, "rotate")
      return keysEqual(position, ["x", "y", "enabled", ...(resizable ? ["size"] : []), ...(box ? ["width", "height"] : []),
        ...(widget.kind === "uniden_alerts" ? ["transparency", "hide_when_no_alert", "scale"] : []), ...(opacity ? ["opacity"] : []), ...(widget.iconSize || widget.displayModes ? ["display"] : []), ...(widget.backgroundToggle ? ["background"] : []), ...(widget.collapseToggle ? ["collapse"] : []), ...(widget.bluetoothToggle ? ["bluetooth"] : []), ...(widget.wifiNameHeight ? ["wifiName"] : []), ...(widget.sizes ? ["size"] : []), ...(widget.scale ? ["scale"] : []), ...(rotate ? ["rotate"] : [])]) &&
        (!rotate || typeof position.rotate === "boolean") &&
        (widget.kind !== "uniden_alerts" || (Number.isInteger(position.transparency) && position.transparency >= 0 &&
          position.transparency <= 100 && typeof position.hide_when_no_alert === "boolean" &&
          Number.isInteger(position.scale) && position.scale >= 50 && position.scale <= 150)) &&
        (!widget.iconSize || ["words", "icons"].includes(position.display)) &&
        (!widget.displayModes || widget.displayModes.includes(position.display)) &&
        (!widget.backgroundToggle || typeof position.background === "boolean") &&
        (!widget.collapseToggle || typeof position.collapse === "boolean") &&
        (!widget.bluetoothToggle || typeof position.bluetooth === "boolean") &&
        (!widget.wifiNameHeight || typeof position.wifiName === "boolean") &&
        (!widget.sizes || Object.hasOwn(widget.sizes, position.size)) &&
        (!widget.scale || (Number.isInteger(position.scale) && position.scale >= widget.scale.min && position.scale <= widget.scale.max)) &&
        (!opacity || (Number.isInteger(position.opacity) && position.opacity >= opacity.min && position.opacity <= opacity.max)) &&
        (!resizable || (Number.isInteger(position.size) && position.size >= resizable.min && position.size <= resizable.max)) &&
        (!box || (Number.isInteger(position.width) && position.width >= box.minWidth && position.width <= box.maxWidth &&
          Number.isInteger(position.height) && position.height >= box.minHeight && position.height <= box.maxHeight)) &&
        (!widget.aspectRatio || Math.abs(position.height - position.width / widget.aspectRatio) <= 1) &&
        typeof position.enabled === "boolean" && (!widget.required || position.enabled === true) &&
        Number.isFinite(position.x) && Number.isFinite(position.y) &&
        position.x >= limits.minX && position.x <= limits.maxX && position.y >= limits.minY && position.y <= limits.maxY &&
        (!position.enabled || !overlapsReserved(profile, id, position.x, position.y, layout))
    })
  })
}

export function validSnapshot(data) {
  const projection = data?.projection === true && data?.metadata?.projection === true
  if ((data?.projection === true) !== (data?.metadata?.projection === true)) return false
  const profiles = projection ? ["large"] : PROFILES
  if (!data || typeof data.revision !== "string" || !data.revision || typeof data.editable !== "boolean" ||
    typeof data.valid !== "boolean" || !keysEqual(data.metadata?.profiles, profiles) ||
    !Array.isArray(data.metadata.paletteFields) || data.metadata.paletteFields.length !== COLORS.length ||
    new Set(data.metadata.paletteFields.map((field) => field.id)).size !== COLORS.length ||
    !data.metadata.paletteFields.every((field) => COLORS.includes(field.id) && typeof field.label === "string" && HEX.test(field.default)) ||
    !Array.isArray(data.metadata.roadColorFields) || data.metadata.roadColorFields.length !== ROAD_COLORS.length ||
    new Set(data.metadata.roadColorFields.map((field) => field.id)).size !== ROAD_COLORS.length ||
    !data.metadata.roadColorFields.every((field) => ROAD_COLORS.includes(field.id) && typeof field.label === "string" && HEX.test(field.default)) ||
    (data.activeProfile != null && !profiles.includes(data.activeProfile))) return false
  for (const [name, profile] of Object.entries(data.metadata.profiles)) {
    if (profile.widgetOrder != null && (!Array.isArray(profile.widgetOrder) ||
      profile.widgetOrder.length !== Object.keys(profile.widgets || {}).length ||
      new Set(profile.widgetOrder).size !== profile.widgetOrder.length ||
      !profile.widgetOrder.every(id => typeof id === "string" && Object.hasOwn(profile.widgets, id)) ||
      !frontmostOrder(profile.widgetOrder, profile))) return false
    if (profile.runtimePreviewWidgets != null && (!Array.isArray(profile.runtimePreviewWidgets) ||
      new Set(profile.runtimePreviewWidgets).size !== profile.runtimePreviewWidgets.length ||
      !profile.runtimePreviewWidgets.every(id => typeof id === "string" && Object.hasOwn(profile.widgets, id)))) return false
    if (profile.quickSelectShelves != null && (!object(profile.bounds) || !Array.isArray(profile.quickSelectShelves) || profile.quickSelectShelves.length !== 2 ||
      profile.quickSelectShelves.some(zone => !object(zone) || typeof zone.id !== 'string' || typeof zone.label !== 'string' ||
        !Number.isFinite(zone.x) || !Number.isFinite(zone.y) || !positive(zone.width) || !positive(zone.height) ||
        zone.x < profile.bounds.x || zone.y < profile.bounds.y || zone.x + zone.width > profile.bounds.x + profile.bounds.width ||
        zone.y + zone.height > profile.bounds.y + profile.bounds.height))) return false
    const bounds = profile.bounds
    if (projection && (profile.widgets?.car_exit?.kind !== "car_exit" || profile.widgets.car_exit.required !== true)) return false
    if (!positive(profile.width) || !positive(profile.height) || typeof profile.label !== "string" ||
      !bounds || !Number.isFinite(bounds.x) || !Number.isFinite(bounds.y) || bounds.x < 0 || bounds.y < 0 ||
      !positive(bounds.width) || !positive(bounds.height) || bounds.x + bounds.width > profile.width ||
      bounds.y + bounds.height > profile.height || !profile.widgets || Array.isArray(profile.widgets) ||
      Object.keys(profile.widgets).length > 32 || !Array.isArray(profile.reservedZones) || profile.reservedZones.length > 32) return false
    for (const zone of profile.reservedZones) {
      if (typeof zone.label !== "string" || !Number.isFinite(zone.x) || !Number.isFinite(zone.y) ||
        !positive(zone.width) || !positive(zone.height) || zone.x < bounds.x || zone.y < bounds.y ||
        zone.x + zone.width > bounds.x + bounds.width || zone.y + zone.height > bounds.y + bounds.height) return false
    }
    for (const widget of Object.values(profile.widgets)) {
      if (widget.hidden != null && (widget.kind !== "rear_fog" || typeof widget.hidden !== "boolean")) return false
      for (const area of [widget.confirmation, widget.confirmationObstacle]) {
        if (area != null && (!keysEqual(area, ["x", "y", "width", "height"]) ||
          !Number.isFinite(area.x) || Math.abs(area.x) > profile.width ||
          !Number.isFinite(area.y) || Math.abs(area.y) > profile.height ||
          !positive(area.width) || !positive(area.height))) return false
      }
      if (widget.available != null && (!projection || widget.kind !== "jetlink_status" || typeof widget.available !== "boolean")) return false
      const area = widget.bounds || bounds
      if (widget.visualInsetTop != null && (!Number.isFinite(widget.visualInsetTop) || widget.visualInsetTop < 0 || widget.visualInsetTop > area.height)) return false
      if (!object(widget.colors) || !Object.entries(widget.colors).every(([key, value]) =>
        COLORS.includes(key) && (value === null || (typeof value === "string" && HEX.test(value))))) return false
      if (!Number.isFinite(area.x) || !Number.isFinite(area.y) || area.x < (widget.expandable ? -300 : 0) || area.y < 0 ||
        !positive(area.width) || !positive(area.height) || area.x + area.width > profile.width ||
        area.y + area.height > profile.height || typeof widget.label !== "string" || typeof widget.kind !== "string" ||
        !positive(widget.width) || !positive(widget.height) || widget.width > area.width || widget.height > area.height) return false
      if (widget.box && (!(["nav_map", "birds_eye"].includes(widget.kind) || projection && ["nav_card", "pip_camera"].includes(widget.kind)) ||
        (["nav_map", "birds_eye"].includes(widget.kind) ? !object(widget.opacity) : !positive(widget.aspectRatio)) ||
        ![widget.box.minWidth, widget.box.maxWidth, widget.box.minHeight, widget.box.maxHeight].every(Number.isInteger) ||
        widget.box.minWidth < 24 || widget.box.minHeight < 24 || widget.box.minWidth > widget.box.maxWidth ||
        widget.box.minHeight > widget.box.maxHeight || widget.box.maxWidth > area.width || widget.box.maxHeight > area.height)) return false
      if (widget.aspectRatio != null && (!projection || !widget.box || !["nav_card", "pip_camera"].includes(widget.kind) ||
        !positive(widget.aspectRatio) || widget.aspectRatio !== widget.width / widget.height)) return false
      if (widget.opacity && (!(["nav_map", "jetlink_status", "network_signal", "cruise_limits"].includes(widget.kind) || projection && widget.kind === "birds_eye" || projection && ["nav_home", "nav_work", "bookmark", "car_exit", "now_playing"].includes(widget.kind) || widget.kind === "current_speed" && name === "large") ||
        !object(widget.opacity) || ![widget.opacity.min, widget.opacity.max, widget.opacity.default].every(Number.isInteger) ||
        widget.opacity.min < 0 || widget.opacity.max > 100 || widget.opacity.min > widget.opacity.default ||
        widget.opacity.default > widget.opacity.max)) return false
      if (widget.displayModes != null && (!projection || widget.kind !== "birds_eye" || !Array.isArray(widget.displayModes) ||
        widget.displayModes.length < 2 || !widget.displayModes.every(mode => ["overlay", "full"].includes(mode)) ||
        !widget.displayModes.includes(widget.default?.display))) return false
      if (Object.hasOwn(widget, "rotateToggle") && !wheelRotationAvailable(widget, name, projection)) return false
      if (widget.collapseToggle != null && (!projection || widget.kind !== "now_playing" || widget.collapseToggle !== true)) return false
      if (widget.bluetoothToggle != null && (widget.kind !== "network_signal" || widget.bluetoothToggle !== true)) return false
      if (widget.wifiNameHeight != null && (widget.kind !== "network_signal" || !positive(widget.wifiNameHeight))) return false
      if (widget.sizes != null && (!(projection && widget.kind === "now_playing" || widget.kind === "network_signal") || !object(widget.sizes) ||
        !Object.values(widget.sizes).every(size => Array.isArray(size) && size.length === 2 && size.every(positive) &&
          size[0] <= area.width && size[1] <= area.height))) return false
      if (widget.scale != null && (!(["network_signal", "cruise_limits"].includes(widget.kind) || widget.kind === "current_speed" && name === "large") || (widget.kind === "network_signal" && !widget.sizes) || !object(widget.scale) ||
        ![widget.scale.min, widget.scale.max, widget.scale.default].every(Number.isInteger) || widget.scale.min < 10 ||
        widget.scale.max > (["cruise_limits", "current_speed"].includes(widget.kind) ? 150 : 100) || widget.scale.min > widget.scale.default || widget.scale.default > widget.scale.max)) return false
      if (widget.backgroundToggle != null && (!projection || !["nav_home", "nav_work", "bookmark", "car_exit"].includes(widget.kind) ||
        widget.backgroundToggle !== true || !widget.opacity)) return false
      if (widget.resizable && (!["steering_wheel", "driver_monitor"].includes(widget.kind) || !Number.isInteger(widget.resizable.min) ||
        !Number.isInteger(widget.resizable.default) || !Number.isInteger(widget.resizable.max) ||
        widget.resizable.default !== widget.width || widget.width !== widget.height ||
        widget.resizable.min < 24 || widget.resizable.max > area.width || widget.resizable.max > area.height ||
        widget.resizable.min > widget.resizable.default || widget.resizable.default > widget.resizable.max)) return false
      if (widget.iconSize != null && (!projection || !["nav_home", "nav_work", "bookmark"].includes(widget.kind) ||
        !Number.isInteger(widget.iconSize) || widget.iconSize < 44 || widget.iconSize > Math.min(widget.width, widget.height))) return false
      if (widget.required != null && (!projection || widget.kind !== "car_exit" || widget.required !== true)) return false
      if (widget.frontmost != null && (!projection || widget.kind !== "car_exit" || widget.frontmost !== true)) return false
      if (widget.kind === "car_exit" && (widget.required !== true || widget.frontmost !== true)) return false
    }
  }
  return validDocument(data.document, data.metadata) && validDocument(data.defaults, data.metadata)
}
