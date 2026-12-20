export function scrollBarsBlocked({ drawerOpen, navPinned }, document) {
  return (drawerOpen && !navPinned) || !!document.querySelector('.gx-searchbox.open, .gx-category-picker__list')
}

// Track the document scroll independently of whichever page is currently open.
export function createScrollBars(initialY = 0) {
  let anchor = Math.max(0, initialY)
  return {
    reset(y) { anchor = Math.max(0, y) },
    scroll(position, blocked, hidden) {
      const y = Math.max(0, position)
      if (y <= 24) { anchor = y; return false }
      if (blocked) { anchor = y; return hidden }
      const distance = y - anchor
      if (Math.abs(distance) < 12) return hidden
      anchor = y
      return distance > 0
    },
  }
}
