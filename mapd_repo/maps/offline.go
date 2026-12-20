package maps

import (
	"bytes"
	"errors"
	"io"
	"log/slog"
	"math"
	"os"
	"strings"
	"unicode/utf8"

	"pfeifer.dev/mapd/cereal/offline"
	m "pfeifer.dev/mapd/math"
	u "pfeifer.dev/mapd/utils"

	"capnproto.org/go/capnp/v3"
)

// The decoder's normal message limit is 64 MiB. Packed data can carry up to
// nine bytes per eight decoded bytes, plus framing. This also bounds reads
// before the streaming decoder sees an untrusted tile.
const maxOfflineMessageBytes = 64 << 20
const maxOfflinePackedBytes = 73 << 20
const maxOfflineValidationTraversalBytes = 256 << 20
const maxTurnTagBytes = 256
const maxTurnSlotBytes = 64

func ReadOffline(data []uint8) Offline {
	if len(data) > maxOfflinePackedBytes {
		return Offline{}
	}
	decoder := capnp.NewPackedDecoder(bytes.NewReader(data))
	decoder.MaxMessageSize = maxOfflineMessageBytes
	msg, err := decoder.Decode()
	if err != nil {
		slog.Warn("could not unmarshal offline data", "error", err)
		return Offline{}
	}
	if _, err := decoder.Decode(); !errors.Is(err, io.EOF) {
		slog.Warn("could not read offline message", "reason", "trailing packed data", "error", err)
		return Offline{}
	}
	// Validation touches every field, sometimes through repeated pointers.
	// Keep this phase finite and separate from the decoded-size ceiling.
	msg.ResetReadLimit(maxOfflineValidationTraversalBytes)
	offlineMaps, err := offline.ReadRootOffline(msg)
	if err != nil {
		slog.Warn("could not read offline message", "error", err)
		return Offline{Loaded: false}
	}
	if !offlineMaps.IsValid() {
		slog.Warn("could not read offline message", "reason", "root is not a struct")
		return Offline{Loaded: false}
	}
	if !validOfflineBounds(offlineMaps) {
		slog.Warn("could not read offline message", "reason", "invalid geographic bounds")
		return Offline{Loaded: false}
	}
	ways, err := offlineMaps.Ways()
	if err != nil {
		slog.Warn("Could not read ways from offline maps", "error", err)
		return Offline{Loaded: false}
	}
	if !ways.IsValid() {
		slog.Warn("could not read offline message", "reason", "ways is not a list")
		return Offline{Loaded: false}
	}
	if !validOfflineWays(ways) {
		slog.Warn("could not read offline message", "reason", "invalid nested way data")
		return Offline{}
	}
	for i := 0; i < ways.Len(); i++ {
		way := ways.At(i)
		if !way.HasTurnLanes() {
			continue
		}
		if _, ok := ReadTurnLanes(way); !ok {
			_ = way.SetTurnLanes(offline.TurnLanes{})
		}
	}
	// All reachable pointers and values have been traversed under the
	// bounded budget above. Curry-backed map operations revisit this same
	// immutable message indefinitely, so only this validated graph can
	// have its traversal budget reset for repeated reads.
	msg.ResetReadLimit(math.MaxUint64)
	o := Offline{offline: offlineMaps, waysRaw: ways, Loaded: true}
	o.Ways.Init(o._wayAt, ways.Len())
	o.buildWayIndexes()
	return o
}

func validCoordinate(lat, lon float64) bool {
	return !math.IsNaN(lat) && !math.IsInf(lat, 0) && lat >= -90 && lat <= 90 &&
		!math.IsNaN(lon) && !math.IsInf(lon, 0) && lon >= -180 && lon <= 180
}

func validSpeed(v float64) bool {
	return !math.IsNaN(v) && !math.IsInf(v, 0) && v >= 0 && v <= math.MaxFloat32
}

func validTextFields(s capnp.Struct, indices ...uint16) bool {
	for _, index := range indices {
		ptr, err := s.Ptr(index)
		if err != nil {
			return false
		}
		if !ptr.IsValid() {
			continue
		}
		list := ptr.List()
		if !list.IsValid() || list.Len() == 0 || ptr.TextBytes() == nil ||
			capnp.UInt8List(list).At(list.Len()-1) != 0 || !utf8.Valid(ptr.TextBytes()) {
			return false
		}
	}
	return true
}

func validTurnTags(way offline.Way, generic, forward, backward string) bool {
	var total uint8
	fwd := way.LanesForward()
	if way.OneWay() {
		total = way.Lanes()
		if fwd == 0 {
			fwd = total
		}
	}
	return validTurnTag(generic, total) && validTurnTag(forward, fwd) && validTurnTag(backward, way.LanesBackward())
}

func validTurnTag(tag string, count uint8) bool {
	if tag == "" {
		return true
	}
	if len(tag) > maxTurnTagBytes || (count != 0 && strings.Count(tag, "|")+1 != int(count)) {
		return false
	}
	for slot := range strings.SplitSeq(tag, "|") {
		if len(slot) > maxTurnSlotBytes {
			return false
		}
		if strings.Trim(slot, " ") == "" {
			continue
		}
		for token := range strings.SplitSeq(slot, ";") {
			switch strings.Trim(token, " ") {
			case "none", "through", "left", "right", "slight_left", "slight_right", "sharp_left", "sharp_right",
				"reverse", "merge_to_left", "merge_to_right":
			default:
				return false
			}
		}
	}
	return true
}

type TurnLaneTags struct {
	Generic, Forward, Backward string
}

func ReadTurnLanes(way offline.Way) (TurnLaneTags, bool) {
	turns, err := way.TurnLanes()
	s := capnp.Struct(turns)
	if err != nil || !turns.IsValid() || s.Size().DataSize != 0 || s.Size().PointerCount < 3 {
		return TurnLaneTags{}, false
	}
	var tags TurnLaneTags
	for i, dest := range []*string{&tags.Generic, &tags.Forward, &tags.Backward} {
		ptr, err := s.Ptr(uint16(i))
		if err != nil {
			return TurnLaneTags{}, false
		}
		if ptr.IsValid() {
			raw := ptr.TextBytes()
			if raw == nil || len(raw) > maxTurnTagBytes {
				return TurnLaneTags{}, false
			}
			*dest = string(raw)
		}
	}
	if !validTurnTags(way, tags.Generic, tags.Forward, tags.Backward) {
		return TurnLaneTags{}, false
	}
	return tags, true
}

func validOfflineWays(ways offline.Way_List) bool {
	for i := 0; i < ways.Len(); i++ {
		way := ways.At(i)
		waySize := capnp.Struct(way).Size()
		// The original road fields through ID occupy 80 data bytes and four
		// pointers (name, ref, nodes, hazard). Conditional text pointers were
		// appended later and must remain optional for older offline tiles.
		if !way.IsValid() || waySize.DataSize < 80 || waySize.PointerCount < 4 ||
			way.Id() <= 0 || way.HighwayClass() > offline.HighwayClass_livingStreet ||
			!validSpeed(way.MaxSpeed()) || !validSpeed(way.MaxSpeedForward()) ||
			!validSpeed(way.MaxSpeedBackward()) || !validSpeed(way.AdvisorySpeed()) {
			return false
		}
		minLat, maxLat, minLon, maxLon := way.MinLat(), way.MaxLat(), way.MinLon(), way.MaxLon()
		if !validCoordinate(minLat, minLon) || !validCoordinate(maxLat, maxLon) || minLat > maxLat || minLon > maxLon {
			return false
		}
		if !validTextFields(capnp.Struct(way), 0, 1, 3, 4, 5, 6, 7) {
			return false
		}
		nodes, err := way.Nodes()
		if err != nil || !nodes.IsValid() || nodes.Len() < 2 {
			return false
		}
		for j := 0; j < nodes.Len(); j++ {
			node := nodes.At(j)
			if !node.IsValid() || capnp.Struct(node).Size().DataSize < 16 {
				return false
			}
			lat, lon := node.Latitude(), node.Longitude()
			if !validCoordinate(lat, lon) || lat < minLat || lat > maxLat || lon < minLon || lon > maxLon {
				return false
			}
		}
	}
	return true
}

func validOfflineBounds(tile offline.Offline) bool {
	minLat, maxLat := tile.MinLat(), tile.MaxLat()
	minLon, maxLon := tile.MinLon(), tile.MaxLon()
	overlap := tile.Overlap()
	for _, value := range []float64{minLat, maxLat, minLon, maxLon, overlap} {
		if math.IsNaN(value) || math.IsInf(value, 0) {
			return false
		}
	}
	return minLat >= -90 && maxLat <= 90 && minLat < maxLat &&
		minLon >= -180 && maxLon <= 180 && minLon < maxLon && overlap >= 0
}

// SourceCurrent reports whether a path-backed tile is still the same regular
// file that passed validation. In-memory synthetic tiles have no source path.
func (o *Offline) SourceCurrent() bool {
	if !o.Loaded || o.sourcePath == "" {
		return true
	}
	info, err := os.Lstat(o.sourcePath)
	return err == nil && info.Mode().IsRegular() && sameOfflineFile(o.sourceInfo, info)
}

// SourceCurrentFor also binds a cached tile to the receipt that verified it.
// An ordinary-mode or older-generation cache cannot satisfy a new snapshot.
func (o *Offline) SourceCurrentFor(snapshotID string) bool {
	return o.snapshotID == snapshotID && o.SourceCurrent()
}

type Offline struct {
	Loaded     bool
	sourcePath string
	sourceInfo os.FileInfo
	snapshotID string
	offline    offline.Offline
	box        u.Curry[m.Box]
	overlapBox u.Curry[m.Box]
	Ways       u.CurryList[Way]
	waysRaw    offline.Way_List
	overlap    u.Curry[float64]
	grid       *wayGrid               // padded way boxes by cell, see way_index.go
	endpoints  map[m.Position][]int32 // way indices by first/last node
	wayBoxes   []m.Box                // per-way bounding box, by way index
	wayLanes   []uint8                // per-way lane tag, by way index
}

func (o *Offline) _box() m.Box {
	return m.Box{
		MinPos: m.NewPosition(float64(o.offline.MinLat()), float64(o.offline.MinLon())),
		MaxPos: m.NewPosition(float64(o.offline.MaxLat()), float64(o.offline.MaxLon())),
	}
}

func (o *Offline) Box() m.Box {
	return o.box.Value(o._box)
}

func (o *Offline) _overlapBox() m.Box {
	box := o.Box()
	return box.Overlap(o.Overlap())
}

func (o *Offline) OverlapBox() m.Box {
	return o.overlapBox.Value(o._overlapBox)
}

func (o *Offline) _overlap() float64 {
	return o.offline.Overlap()
}

func (o *Offline) Overlap() float64 {
	return o.overlap.Value(o._overlap)
}

func (o *Offline) _wayAt(index int) Way {
	return NewWay(o.waysRaw.At(index))
}
