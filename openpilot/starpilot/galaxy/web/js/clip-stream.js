// Plays a saved Sentry clip while it is still arriving. Browsers only accept pieces of a clip as MP4 fragments, so the
// file's own frame tables (sentry_mode/mp4.py) are used to wrap each second of it without touching the video.
const FRAGMENT_SECONDS = 1
const BUFFER_AHEAD = 30
const KEEP_BEHIND = 5
const mediaSources = () => [globalThis.MediaSource, globalThis.ManagedMediaSource].filter(Source => typeof Source === "function")

const words = (...values) => { const view = new DataView(new ArrayBuffer(values.length * 4)); values.forEach((value, i) => view.setUint32(i * 4, value)); return new Uint8Array(view.buffer) }
const join = parts => { const all = new Uint8Array(parts.reduce((sum, part) => sum + part.length, 0)); let at = 0; for (const part of parts) { all.set(part, at); at += part.length } return all }
const box = (kind, ...parts) => { const body = join(parts); return join([words(body.length + 8), Uint8Array.from(kind, c => c.charCodeAt(0)), body]) }
const u32 = (bytes, at) => new DataView(bytes.buffer, bytes.byteOffset + at, 4).getUint32(0)

function* boxes(bytes) {
  for (let at = 0; at + 8 <= bytes.length;) {
    const size = u32(bytes, at)
    if (size < 8) throw new Error("Unreadable clip")
    yield { kind: String.fromCharCode(...bytes.subarray(at + 4, at + 8)), size, complete: at + size <= bytes.length, raw: bytes.subarray(at, at + size), body: bytes.subarray(at + 8, at + size) }
    at += size
  }
}
const children = bytes => Object.fromEntries([...boxes(bytes)].map(child => [child.kind, child]))
const table = (child, skip) => Array.from({ length: (child.body.length - skip) / 4 }, (_, i) => u32(child.body, skip + i * 4))

// The clip's frame layout, or null when its header isn't all here or isn't one this can split.
export function clipLayout(bytes) {
  try { return readLayout(bytes) } catch { return null }
}
function readLayout(bytes) {
  const top = children(bytes)
  if (!top.moov?.complete) return null
  const moov = children(top.moov.body), trak = children(moov.trak.body), mdia = children(trak.mdia.body), minf = children(mdia.minf.body), stbl = children(minf.stbl.body)
  const sizes = table(stbl.stsz, 12), keys = new Set(table(stbl.stss, 8)), rate = u32(mdia.mdhd.body, 12)
  const avcC = stbl.stsd.body.subarray(8 + 86 + 8)
  const codec = "avc1." + [...avcC.subarray(1, 4)].map(value => value.toString(16).padStart(2, "0")).join("")
  const empty = kind => box(kind, words(0, 0))
  const init = join([top.ftyp.raw, box("moov", moov.mvhd.raw, box("trak", trak.tkhd.raw, box("mdia", mdia.mdhd.raw, mdia.hdlr.raw,
    box("minf", minf.vmhd.raw, minf.dinf.raw, box("stbl", stbl.stsd.raw, empty("stts"), empty("stsc"), box("stsz", words(0, 0, 0)), empty("stco"))))),
    box("mvex", box("trex", words(0, 1, 1, 0, 0, 0))))])
  const fragments = []
  let offset = u32(stbl.stco.body, 8)
  sizes.forEach((size, i) => {
    let last = fragments.at(-1)
    if (!last || keys.has(i + 1) && i - last.first >= rate * FRAGMENT_SECONDS) fragments.push(last = { first: i, sizes: [], keys: [], from: offset, to: offset })
    last.sizes.push(size); last.keys.push(keys.has(i + 1)); last.to = offset += size
  })
  for (const fragment of fragments) Object.assign(fragment, { start: fragment.first / rate, end: (fragment.first + fragment.sizes.length) / rate })
  return { init, codec, fragments, duration: sizes.length / rate }
}

export function clipFragment(bytes, fragment) {
  const samples = fragment.sizes.flatMap((size, i) => [1, size, fragment.keys[i] ? 0x02000000 : 0x01010000])
  const header = offset => box("moof", box("mfhd", words(0, fragment.first + 1)),
    box("traf", box("tfhd", words(0x020000, 1)), box("tfdt", words(0, fragment.first)), box("trun", words(0x000701, fragment.sizes.length, offset, ...samples))))
  return join([header(header(0).length + 8), box("mdat", bytes.subarray(fragment.from, fragment.to))])
}

export class ClipStream {
  // Null when this browser cannot play a clip in pieces; the caller then waits for the whole file.
  static open(layout, options) {
    const mime = `video/mp4; codecs="${layout.codec}"`
    const Source = mediaSources().find(Source => Source.isTypeSupported(mime))
    return Source ? new ClipStream(new Source(), mime, layout, options) : null
  }
  constructor(source, mime, layout, { video, failed }) {
    Object.assign(this, { source, layout, video, failed, bytes: new Uint8Array(), received: 0, last: null, closed: false })
    source.addEventListener("sourceopen", () => this.run(() => {
      if (this.buffer) return
      this.buffer = source.addSourceBuffer(mime)
      for (const event of ["updateend", "bufferedchange"]) this.buffer.addEventListener(event, () => this.pump())
      this.buffer.addEventListener("error", () => this.fail())
      this.buffer.appendBuffer(layout.init)
    }))
    this.url = URL.createObjectURL(source)
  }
  receive(bytes, received) { this.bytes = bytes; this.received = received; this.pump() }
  run(step) { if (!this.closed) try { step() } catch { this.fail() } }
  fail() { if (!this.closed) { this.close(); this.failed() } }
  buffered(time) {
    const ranges = this.buffer.buffered
    for (let i = 0; i < ranges.length; i++) if (ranges.start(i) <= time && time < ranges.end(i)) return true
    return false
  }
  // Adds the next missing second near the playhead. The browser may drop video at any time, so this asks what it still has.
  pump() {
    this.run(() => {
      if (!this.buffer || this.buffer.updating || this.source.readyState === "closed") return
      if (this.source.readyState === "open" && this.source.duration !== this.layout.duration) this.source.duration = this.layout.duration
      const now = this.video()?.currentTime || 0
      const next = this.layout.fragments.find(fragment => fragment.end > now && !this.buffered((fragment.start + fragment.end) / 2))
      if (!next) { if (this.source.readyState === "open") this.source.endOfStream(); return }
      if (next.start > now + BUFFER_AHEAD || next.to > this.received) return
      if (this.last === next && now === this.lastTime) return
      try { this.buffer.appendBuffer(clipFragment(this.bytes, next)) }
      catch (error) {
        if (error.name !== "QuotaExceededError") throw error
        if (now > KEEP_BEHIND) this.buffer.remove(0, now - KEEP_BEHIND)
        return
      }
      this.last = next; this.lastTime = now
    })
  }
  close() { this.closed = true; URL.revokeObjectURL(this.url) }
}
