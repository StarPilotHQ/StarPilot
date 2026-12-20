// Saved centers are pixels in the unmirrored cabin frame. Invert changes only
// the displayed crop pixels; vehicle-side selection always uses source sides.
import { supportedCameraFormat } from "./camera-geometry.js"
export { FORMATS, sourcePoint } from "./camera-geometry.js"

export function displayPoint(center, width, invert) {
  return center === null ? null : [invert ? width - center[0] : center[0], center[1]]
}

const centerValid = (center, width, height, size) => center === null ||
  (Array.isArray(center) && center.length === 2 && center.every(Number.isInteger) &&
   center[0] - size / 2 >= 0 && center[0] + size / 2 <= width &&
   center[1] - size / 2 >= 0 && center[1] + size / 2 <= height)

export function maskDraft(width, height, cropSize, centerLeft, centerRight) {
  if (!supportedCameraFormat(width, height) ||
      !Number.isInteger(cropSize) || cropSize < 20 || cropSize > Math.min(width, height) ||
      (centerLeft === null && centerRight === null) ||
      !centerValid(centerLeft, width, height, cropSize) ||
      !centerValid(centerRight, width, height, cropSize)) return null
  return { width, height, crop_size: cropSize, center_left: centerLeft, center_right: centerRight }
}
