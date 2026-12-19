export const FORMATS = [[1928, 1208], [1344, 760]]

export const supportedCameraFormat = (width, height) => FORMATS.some(([w, h]) => w === width && h === height)

export function sourcePoint(clientX, clientY, rect, width, height, invert) {
  if (!(rect?.width > 0 && rect.height > 0) || typeof invert !== "boolean" ||
      !supportedCameraFormat(width, height)) return null
  const x = (clientX - rect.left) / rect.width
  const y = (clientY - rect.top) / rect.height
  if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || x > 1 || y < 0 || y > 1) return null
  return [Math.round((invert ? 1 - x : x) * width), Math.round(y * height)]
}
