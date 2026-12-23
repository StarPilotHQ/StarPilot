// The filled part of a `gx-slider` track.
export function sliderFill(value, min, max) {
  const share = (Number(value) - Number(min)) / (Number(max) - Number(min))
  return { "--fill": Number.isFinite(share) ? Math.min(1, Math.max(0, share)) : 0 }
}
