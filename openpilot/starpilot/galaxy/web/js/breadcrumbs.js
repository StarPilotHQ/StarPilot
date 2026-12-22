import { destinationFor } from "./shortcuts.js"

const HOME = { path: "/", name: "Home" }
// Pages whose own heading differs from their menu name, or that no menu lists.
const NAMES = {
  "/navigation": "Navigation",
  "/theme_maker": "Colors & Layout", "/theme_maker/starport": "StarPort Layout",
  "/appearance": "Display", "/settings/vehicle": "Vehicle Settings", "/cameras/sentry-settings": "Sentry",
  "/model_laboratory": "Models", "/controls/page/sentry": "Sentry", "/controls/page/pip": "Adj Spot Camera", "/controls/page/vasm": "V-ASM Spot Monitoring",
}
const owns = (base, path) => path === base || path.startsWith(base + "/")
const CATEGORY = "/controls/category/"
// Older addresses that no category lists.
const CATEGORY_OF = { "/appearance": "visual", "/cameras/sentry-settings": "cameras", "/model_laboratory": "models", "/spotify": "sounds",
  "/settings/vehicle": "vehicle", "/driving": "driving", "/developer/connect": "system", "/troubleshoot": "system", "/manage_tmux": "system" }

// The settings category that holds a page, however it was opened.
export function categoryFor(path, options) {
  const crumb = path.startsWith(CATEGORY) ? { path } : parentsOf(path, options).find(item => item.path.startsWith(CATEGORY))
  return crumb?.path.slice(CATEGORY.length) || options.categories.find(category => category.tools.some(tool => owns(tool, path)))?.id ||
    CATEGORY_OF[Object.keys(CATEGORY_OF).find(base => owns(base, path))] || ""
}

// The pages above the current one, then the current page when it has a name. An open settings page sends its own title.
export function breadcrumbsFor(path, { title = "", ...options }) {
  const trail = parentsOf(path, options)
  if (!trail.length) return trail
  const name = title || NAMES[path] || options.destinations?.find(item => item.path === path)?.name
  return name && name !== trail.at(-1).name ? [...trail, { path, name, current: true }] : trail
}

function parentsOf(path, { nav = [], categories = [], sections = [], destinations = [] }) {
  if (!path || path === "/") return []
  const crumb = (category) => ({ path: "/controls/category/" + category.id, name: category.label })
  if (path.startsWith("/controls/category/")) return [HOME]
  if (path.startsWith("/controls/page/")) {
    const page = path.slice("/controls/page/".length)
    const owner = categories.find(category => category.tools.includes(path)) ||
      categories.find(category => category.groups.includes(sections.find(section => section.pages.includes(page))?.id))
    return owner ? [HOME, crumb(owner)] : [HOME]
  }
  if (owns("/navigation", path)) return path === "/navigation" ? [HOME] : [HOME, nav.find(item => item.path === "/navigation")]
  const tool = categories.flatMap(category => category.tools.map(tool => ({ tool, category })))
    .filter(({ tool }) => owns(tool, path)).sort((a, b) => b.tool.length - a.tool.length)[0]
  if (tool) {
    const trail = [HOME, crumb(tool.category)]
    const parent = destinations.find(item => item.path === tool.tool)
    return path === tool.tool || !parent ? trail : [...trail, { ...parent, name: NAMES[parent.path] || parent.name }]
  }
  const primary = nav.find(item => !["/", "/settings"].includes(item.path) && owns(item.path, path))
  if (primary) return path === primary.path ? [HOME] : [HOME, primary]
  const parent = destinationFor(path, destinations)
  return parent && parent.path !== path ? [HOME, parent] : [HOME]
}
