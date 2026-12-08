// Pixels and sprite locations come from the actual onroad renderer, not browser widget copies.
// X-Widget-Art preserves metadata when proxies strip PNG text chunks.
function headerMetadata(header) {
  try {
    const bytes = Uint8Array.from(atob(header), c => c.charCodeAt(0))
    return JSON.parse(new TextDecoder().decode(bytes))
  } catch { return null }
}

export async function widgetArtMetadata(blob, header = null) {
  const bytes = new Uint8Array(await blob.arrayBuffer())
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  if (bytes.length < 45 || bytes.length > 4 * 1024 * 1024 ||
      ![137,80,78,71,13,10,26,10].every((value, index) => bytes[index] === value)) throw new Error("Invalid widget art")
  const text = new TextDecoder(), signature = "starpilot-widget-art\0"
  let metadata = typeof header === "string" && header.length <= 12288 ? headerMetadata(header) : null
  const fromHeader = metadata !== null
  for (let offset = 8; offset + 12 <= bytes.length;) {
    const size = view.getUint32(offset), type = text.decode(bytes.subarray(offset + 4, offset + 8))
    if (size > bytes.length - offset - 12) throw new Error("Invalid widget art chunk")
    if (type === "tEXt") {
      const value = text.decode(bytes.subarray(offset + 8, offset + 8 + size))
      if (value.startsWith(signature)) {
        if (fromHeader) { offset += size + 12; continue }
        if (metadata || size > 8192) throw new Error("Invalid widget art metadata")
        metadata = JSON.parse(value.slice(signature.length))
      }
    }
    offset += size + 12
  }
  if (!metadata || metadata.version !== 1 || !Number.isInteger(metadata.width) || !Number.isInteger(metadata.height) ||
      metadata.width < 1 || metadata.width > 2048 || metadata.height < 1 || metadata.height > 1440 ||
      metadata.width !== view.getUint32(16) || metadata.height !== view.getUint32(20) ||
      !metadata.sprites || typeof metadata.sprites !== "object" || Array.isArray(metadata.sprites) ||
      Object.keys(metadata.sprites).length > 24) throw new Error("Invalid widget art metadata")
  for (const [id, rect] of Object.entries(metadata.sprites)) {
    const minX = id === "speed_limit" ? -192 : -2
    const minY = id === "cruise_limits" ? -20 : id === "speed_limit" ? -13 : -1
    const horizon = rect?.horizon === true && ["current_speed", "cruise_limits", "torque_bar", "steering_wheel", "driver_monitor", "following_distance", "max_speed", "speed_limit", "model_confidence", "conditional_mode", "weather"].includes(id)
    if (rect?.hitBands !== undefined && (!horizon || !Array.isArray(rect.hitBands) || rect.hitBands.length > 32 ||
        !rect.hitBands.every(b => Array.isArray(b) && b.length === 2 && b.every(Number.isInteger) && b[0] >= 0 && b[1] > 0 && b[0] + b[1] <= rect.width))) {
      throw new Error("Invalid widget hit area")
    }
    if (!/^[a-z_]+$/.test(id) || !rect || ![rect.x,rect.y,rect.width,rect.height].every(Number.isInteger) ||
        rect.x < 0 || rect.y < 0 || rect.width < 1 || rect.height < 1 ||
        rect.x + rect.width > metadata.width || rect.y + rect.height > metadata.height ||
        !Number.isFinite(rect.offsetX ?? 0) || (rect.offsetX ?? 0) < (horizon ? -2160 : minX) || (rect.offsetX ?? 0) > (horizon ? 2160 : 0) ||
        !Number.isFinite(rect.offsetY ?? 0) || (rect.offsetY ?? 0) < (horizon ? -1080 : minY) || (rect.offsetY ?? 0) > (horizon ? 1080 : 0) ||
        (rect.visible !== undefined && typeof rect.visible !== "boolean")) throw new Error("Invalid widget art rectangle")
  }
  return metadata
}
