package main

import (
	"errors"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"capnproto.org/go/capnp/v3"
	"pfeifer.dev/mapd/cereal"
	"pfeifer.dev/mapd/cereal/custom"
	"pfeifer.dev/mapd/cereal/log"
	"pfeifer.dev/mapd/cereal/offline"
	"pfeifer.dev/mapd/maps"
	m "pfeifer.dev/mapd/math"
	ms "pfeifer.dev/mapd/settings"
)

func diskTileBytes(t *testing.T, speed float64) []byte {
	t.Helper()
	msg, seg, err := capnp.NewMessage(capnp.SingleSegment(nil))
	if err != nil {
		t.Fatal(err)
	}
	tile, err := offline.NewRootOffline(seg)
	if err != nil {
		t.Fatal(err)
	}
	tile.SetMinLat(35)
	tile.SetMaxLat(35.25)
	tile.SetMinLon(-98)
	tile.SetMaxLon(-97.75)
	ways, err := tile.NewWays(1)
	if err != nil {
		t.Fatal(err)
	}
	w := ways.At(0)
	w.SetId(42)
	w.SetMaxSpeed(speed)
	w.SetMinLat(35.1)
	w.SetMaxLat(35.2)
	w.SetMinLon(-97.9)
	w.SetMaxLon(-97.9)
	nodes, err := w.NewNodes(2)
	if err != nil {
		t.Fatal(err)
	}
	nodes.At(0).SetLatitude(35.1)
	nodes.At(0).SetLongitude(-97.9)
	nodes.At(1).SetLatitude(35.2)
	nodes.At(1).SetLongitude(-97.9)
	data, err := msg.MarshalPacked()
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestDiskTileReplacementClearsProducerEvidence(t *testing.T) {
	old := maps.DEFAULT_SETTINGS.OutputDirectory
	defer func() { maps.DEFAULT_SETTINGS.OutputDirectory = old }()
	maps.DEFAULT_SETTINGS.OutputDirectory = t.TempDir()
	area := maps.Area{Box: m.Box{MinPos: m.NewPosition(35, -98), MaxPos: m.NewPosition(35.25, -97.75)}}
	path := maps.GenerateBoundsFileName(area, maps.DEFAULT_SETTINGS)
	if err := os.MkdirAll(filepath.Dir(path), 0755); err != nil {
		t.Fatal(err)
	}
	write := func(name string, speed float64) {
		t.Helper()
		if err := os.WriteFile(name, diskTileBytes(t, speed), 0644); err != nil {
			t.Fatal(err)
		}
	}
	write(path, 13)
	s := State{}
	s.Init()
	boot := uint64(10_100_000_000)
	s.bootNow = func() uint64 { return boot }
	first := syntheticSample(t, cereal.GpsSourceExternal, 10_000_000_000, 1, true, true)
	s.ProcessGps(first, true, maps.FindWaysAroundPosition, time.Unix(0, 0))
	event, out := decodedOutput(t, &s)
	if !event.Valid() || out.SpeedLimit() != 13 {
		t.Fatalf("initial limit: valid=%v limit=%f", event.Valid(), out.SpeedLimit())
	}
	// Replacement after processing must be caught at the final output boundary.
	stage := path + ".new"
	write(stage, 8)
	if err := os.Rename(stage, path); err != nil {
		t.Fatal(err)
	}
	event, out = decodedOutput(t, &s)
	if event.Valid() || out.SpeedLimit() != 0 || out.WayId() != 0 || out.RoadStatus() != custom.MapdOut_SampleStatus_noCoverage {
		t.Fatalf("stale post-replacement output: valid=%v status=%v limit=%f", event.Valid(), out.RoadStatus(), out.SpeedLimit())
	}
	// A same-fix loop may recover only through a fresh validated load.
	second := syntheticSample(t, cereal.GpsSourceExternal, 10_000_000_000, 1, false, false)
	s.ProcessGps(second, true, maps.FindWaysAroundPosition, time.Unix(0, 1))
	event, out = decodedOutput(t, &s)
	if !event.Valid() || out.SpeedLimit() != 8 {
		t.Fatalf("replacement recovery: valid=%v limit=%f", event.Valid(), out.SpeedLimit())
	}
	// An invalid in-place rewrite must immediately neutralize accepted evidence.
	if err := os.WriteFile(path, []byte{0xff}, 0644); err != nil {
		t.Fatal(err)
	}
	s.ProcessGps(second, true, maps.FindWaysAroundPosition, time.Unix(0, 2))
	event, out = decodedOutput(t, &s)
	if event.Valid() || out.SpeedLimit() != 0 || out.WayId() != 0 {
		t.Fatalf("malformed replacement retained limit: valid=%v limit=%f", event.Valid(), out.SpeedLimit())
	}
}

func syntheticTile(t *testing.T, maxSpeed float64, withWay bool) maps.Offline {
	t.Helper()
	msg, seg, err := capnp.NewMessage(capnp.SingleSegment(nil))
	if err != nil {
		t.Fatal(err)
	}
	tile, err := offline.NewRootOffline(seg)
	if err != nil {
		t.Fatal(err)
	}
	tile.SetMinLat(35)
	tile.SetMaxLat(35.25)
	tile.SetMinLon(-98)
	tile.SetMaxLon(-97.75)
	count := int32(0)
	if withWay {
		count = 1
	}
	ways, err := tile.NewWays(count)
	if err != nil {
		t.Fatal(err)
	}
	if withWay {
		way := ways.At(0)
		way.SetId(42)
		way.SetMaxSpeed(maxSpeed)
		way.SetMinLat(35.1)
		way.SetMaxLat(35.2)
		way.SetMinLon(-97.901)
		way.SetMaxLon(-97.899)
		if err := way.SetName("Synthetic road"); err != nil {
			t.Fatal(err)
		}
		nodes, err := way.NewNodes(2)
		if err != nil {
			t.Fatal(err)
		}
		nodes.At(0).SetLatitude(35.1)
		nodes.At(0).SetLongitude(-97.9)
		nodes.At(1).SetLatitude(35.2)
		nodes.At(1).SetLongitude(-97.9)
	}
	data, err := msg.MarshalPacked()
	if err != nil {
		t.Fatal(err)
	}
	parsed := maps.ReadOffline(data)
	if !parsed.Loaded {
		t.Fatal("synthetic tile rejected")
	}
	return parsed
}

func syntheticSample(t *testing.T, source cereal.GpsSource, mono, generation uint64, changed, newFix bool) cereal.GpsSample {
	t.Helper()
	_, seg, err := capnp.NewMessage(capnp.SingleSegment(nil))
	if err != nil {
		t.Fatal(err)
	}
	location, err := log.NewRootGpsLocationData(seg)
	if err != nil {
		t.Fatal(err)
	}
	location.SetHasFix(true)
	location.SetLatitude(35.15)
	location.SetLongitude(-97.9)
	location.SetBearingDeg(0)
	location.SetHorizontalAccuracy(5)
	return cereal.GpsSample{Location: location, Source: source, FixMonoTime: mono, SourceGeneration: generation, SourceChanged: changed, NewFix: newFix}
}

func decodedOutput(t *testing.T, s *State) (log.Event, custom.MapdOut) {
	t.Helper()
	msg, err := s.BuildMessage()
	if err != nil {
		t.Fatal(err)
	}
	data, err := msg.Marshal()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := capnp.Unmarshal(data)
	if err != nil {
		t.Fatal(err)
	}
	event, err := log.ReadRootEvent(decoded)
	if err != nil {
		t.Fatal(err)
	}
	out, err := event.MapdOut()
	if err != nil {
		t.Fatal(err)
	}
	return event, out
}

func TestSyntheticRoadSampleWireAndSameFixReuse(t *testing.T) {
	s := State{}
	s.Init()
	tile := syntheticTile(t, 13.4112, true)
	loads := 0
	loader := func(m.Position) (maps.Offline, error) { loads++; return tile, nil }
	fix := uint64(10_000_000_000)
	boot := fix + 100_000_000
	s.bootNow = func() uint64 { return boot }
	sample := syntheticSample(t, cereal.GpsSourceExternal, fix, 1, true, true)
	now := time.Unix(0, 0)
	s.ProcessGps(sample, true, loader, now)
	event, out := decodedOutput(t, &s)
	if !event.Valid() || out.SampleVersion() != 2 || out.RoadStatus() != custom.MapdOut_SampleStatus_matchedLimit || out.GpsSource() != custom.MapdOut_GpsSource_external || out.GpsMonoTime() != fix || out.ComputedMonoTime() == 0 || out.SourceGeneration() != 1 || out.ProducerSession() == 0 || out.WayId() != 42 || math.Abs(float64(out.SpeedLimit()-13.4112)) > 0.001 {
		t.Fatalf("qualified synthetic road: eventValid=%v status=%v source=%v gps=%d computed=%d generation=%d session=%d way=%d limit=%f", event.Valid(), out.RoadStatus(), out.GpsSource(), out.GpsMonoTime(), out.ComputedMonoTime(), out.SourceGeneration(), out.ProducerSession(), out.WayId(), out.SpeedLimit())
	}
	s.DistanceSinceLastPosition = 7
	sample.NewFix = false
	sample.SourceChanged = false
	s.ProcessGps(sample, true, loader, now.Add(50*time.Millisecond))
	_, out = decodedOutput(t, &s)
	if s.DistanceSinceLastPosition != 7 || out.GpsMonoTime() != fix || loads != 1 {
		t.Fatalf("same fix reuse changed distance/time or reloaded tile: distance=%f gps=%d loads=%d", s.DistanceSinceLastPosition, out.GpsMonoTime(), loads)
	}
}

func TestSyntheticMissingLimitAndInvalidation(t *testing.T) {
	s := State{}
	s.Init()
	boot := uint64(10_001)
	s.bootNow = func() uint64 { return boot }
	sample := syntheticSample(t, cereal.GpsSourceInternal, 10_000, 1, true, true)
	now := time.Unix(0, 0)
	noLimit := syntheticTile(t, 0, true)
	s.ProcessGps(sample, true, func(m.Position) (maps.Offline, error) { return noLimit, nil }, now)
	event, out := decodedOutput(t, &s)
	if !event.Valid() || out.RoadStatus() != custom.MapdOut_SampleStatus_matchedNoLimit || out.SpeedLimit() != 0 || out.SpeedLimitSuggestedSpeed() != 0 || out.WayId() != 42 {
		t.Fatalf("unknown posted limit must keep geography but no numeric authority: %+v", out)
	}
	s.DistanceSinceLastPosition = 9
	s.MapCurveSpeed = 11
	s.NextHazard.Value = "old hazard"
	s.SpeedLimit.AcceptedLimit = 12
	lost := cereal.GpsSample{Source: cereal.GpsSourceNone, SourceGeneration: 2, SourceChanged: true}
	boot = 10_000 + gpsBlipNs + 1
	s.ProcessGps(lost, false, nil, now.Add(time.Second))
	event, out = decodedOutput(t, &s)
	if event.Valid() || out.RoadStatus() != custom.MapdOut_SampleStatus_noGps || out.SpeedLimit() != 0 || out.WayId() != 0 || out.GpsMonoTime() != 0 || out.SourceGeneration() != 2 || s.DistanceSinceLastPosition != 0 || s.MapCurveSpeed != 0 || s.NextHazard.Value != "" || s.SpeedLimit.AcceptedLimit != 0 || s.Data.Loaded {
		t.Fatalf("lost source retained road evidence: status=%v speed=%f", out.RoadStatus(), out.SpeedLimit())
	}
}

func TestShortGpsBlipKeepsTileAndNavigationHold(t *testing.T) {
	s := State{}
	s.Init()
	fix := uint64(10_000_000_000)
	boot := fix + 100_000_000
	s.bootNow = func() uint64 { return boot }
	tile := syntheticTile(t, 13, true)
	loads := 0
	loader := func(m.Position) (maps.Offline, error) { loads++; return tile, nil }
	now := time.Unix(0, 0)
	s.ProcessGps(syntheticSample(t, cereal.GpsSourceExternal, fix, 1, true, true), true, loader, now)
	if !s.RoadMatched() || s.navigationHold.id == 0 {
		t.Fatal("initial road did not match")
	}
	// A 0.8 s loop stall: the fix goes stale, the source drops to none, then the same receiver returns.
	boot = fix + 800_000_000
	s.ProcessGps(cereal.GpsSample{Source: cereal.GpsSourceNone, SourceGeneration: 2, SourceChanged: true}, false, loader, now.Add(800*time.Millisecond))
	if !s.Data.Loaded || s.navigationHold.id == 0 || !s.track.valid {
		t.Fatalf("stall dropped evidence: loaded=%v hold=%d track=%v", s.Data.Loaded, s.navigationHold.id, s.track.valid)
	}
	boot = fix + 1_000_000_000
	s.ProcessGps(syntheticSample(t, cereal.GpsSourceExternal, fix+900_000_000, 3, true, true), true, loader, now.Add(time.Second))
	if loads != 1 || !s.RoadMatched() || s.navigationHold.id == 0 {
		t.Fatalf("return of the same receiver reloaded the tile or lost the road: loads=%d matched=%v", loads, s.RoadMatched())
	}
}

func TestSourceSwitchClearsStickyRoadEvidenceBeforeNewMatch(t *testing.T) {
	s := State{}
	s.Init()
	boot := uint64(10_001)
	s.bootNow = func() uint64 { return boot }
	now := time.Unix(0, 0)
	first := syntheticSample(t, cereal.GpsSourceExternal, 10_000, 1, true, true)
	oldTile := syntheticTile(t, 13, true)
	s.ProcessGps(first, true, func(m.Position) (maps.Offline, error) { return oldTile, nil }, now)
	if !s.RoadMatched() {
		t.Fatal("initial road did not match")
	}
	s.SpeedLimit.AcceptedLimit = 13
	s.SpeedLimit.OverrideSpeed = 20
	s.NextHazard.Value = "old hazard"
	s.MapCurveSpeed = 9
	s.DistanceSinceLastPosition = 8
	second := syntheticSample(t, cereal.GpsSourceInternal, 20_000, 2, true, true)
	boot = 20_001
	newTile := syntheticTile(t, 8, true)
	s.ProcessGps(second, true, func(m.Position) (maps.Offline, error) { return newTile, nil }, now.Add(time.Second))
	_, out := decodedOutput(t, &s)
	if out.RoadStatus() != custom.MapdOut_SampleStatus_matchedLimit || out.GpsSource() != custom.MapdOut_GpsSource_internal || out.SourceGeneration() != 2 || math.Abs(float64(out.SpeedLimit()-8)) > 0.001 || s.SpeedLimit.AcceptedLimit != 0 || s.SpeedLimit.OverrideSpeed != 0 || s.NextHazard.Value != "" || s.MapCurveSpeed != 0 || s.DistanceSinceLastPosition != 0 {
		t.Fatalf("source switch retained old derived state: status=%v speed=%f accepted=%f hazard=%q", out.RoadStatus(), out.SpeedLimit(), s.SpeedLimit.AcceptedLimit, s.NextHazard.Value)
	}
}

func TestSlowTileLoadExpiresGpsBeforePublication(t *testing.T) {
	s := State{}
	s.Init()
	fix := uint64(10_000_000_000)
	boot := fix + 100_000_000
	s.bootNow = func() uint64 { return boot }
	sample := syntheticSample(t, cereal.GpsSourceExternal, fix, 7, true, true)
	tile := syntheticTile(t, 13, true)
	s.ProcessGps(sample, true, func(m.Position) (maps.Offline, error) {
		boot = fix + 500_000_001 // synthetic loader delay, no wall-clock sleep
		return tile, nil
	}, time.Unix(0, 0))
	event, out := decodedOutput(t, &s)
	if event.Valid() || event.LogMonoTime() != boot || out.RoadStatus() != custom.MapdOut_SampleStatus_noGps || out.GpsMonoTime() != fix || out.GpsSource() != custom.MapdOut_GpsSource_external || out.SourceGeneration() != 7 || out.ProducerSession() == 0 || out.SpeedLimit() != 0 || out.WayId() != 0 || s.DistanceSinceLastPosition != 0 || !s.Data.Loaded {
		t.Fatalf("slow loader published stale road or dropped the verified tile: valid=%v status=%v source=%v gps=%d generation=%d limit=%f", event.Valid(), out.RoadStatus(), out.GpsSource(), out.GpsMonoTime(), out.SourceGeneration(), out.SpeedLimit())
	}
	_, seg, err := capnp.NewMessage(capnp.SingleSegment(nil))
	if err != nil {
		t.Fatal(err)
	}
	extEvent, err := log.NewRootEvent(seg)
	if err != nil {
		t.Fatal(err)
	}
	extOut, err := extEvent.NewMapdExtendedOut()
	if err != nil {
		t.Fatal(err)
	}
	ext := ExtendedState{state: &s}
	ext.setPath(extOut)
	ext.setPosition(extOut)
	path, err := extOut.Path()
	if err != nil || path.Len() != 0 || extOut.HasPosition() {
		t.Fatal("expired road leaked into extended output")
	}

	// The next fresh fix matches on the kept tile without loading it again.
	next := syntheticSample(t, cereal.GpsSourceExternal, boot+50_000_000, 7, false, true)
	boot = next.FixMonoTime + 100_000_000
	s.ProcessGps(next, true, func(m.Position) (maps.Offline, error) {
		t.Fatal("expired fix discarded the verified tile; the next fix reloaded it")
		return maps.Offline{}, nil
	}, time.Unix(1, 0))
	event, out = decodedOutput(t, &s)
	if !event.Valid() || out.RoadStatus() != custom.MapdOut_SampleStatus_matchedLimit || out.GpsMonoTime() != next.FixMonoTime {
		t.Fatalf("fresh fix after a slow load did not match: status=%v valid=%v", out.RoadStatus(), event.Valid())
	}
}

func TestDelayedSerializationRechecksOriginalFixAge(t *testing.T) {
	s := State{}
	s.Init()
	fix := uint64(20_000_000_000)
	boot := fix + 100_000_000
	s.bootNow = func() uint64 { return boot }
	sample := syntheticSample(t, cereal.GpsSourceInternal, fix, 3, true, true)
	tile := syntheticTile(t, 8, true)
	s.ProcessGps(sample, true, func(m.Position) (maps.Offline, error) { return tile, nil }, time.Unix(0, 0))
	if !s.RoadMatched() {
		t.Fatal("pre-delay sample was not matched")
	}
	boot = fix + 2_000_000_000
	event, out := decodedOutput(t, &s)
	if !event.Valid() || out.RoadStatus() != custom.MapdOut_SampleStatus_matchedLimit {
		t.Fatal("exact internal TTL edge rejected")
	}
	boot++ // delay between computation and next serialization
	event, out = decodedOutput(t, &s)
	if event.Valid() || out.RoadStatus() != custom.MapdOut_SampleStatus_noGps || out.GpsMonoTime() != fix || out.SourceGeneration() != 3 || out.SpeedLimit() != 0 || out.WayId() != 0 || s.Position.Lat() != 0 || s.Position.Lon() != 0 {
		t.Fatalf("delayed serialization retained stale limit: valid=%v status=%v gps=%d limit=%f", event.Valid(), out.RoadStatus(), out.GpsMonoTime(), out.SpeedLimit())
	}
}

func TestSerializationCrossingGpsTtlDiscardsValidWireMessage(t *testing.T) {
	s := State{}
	s.Init()
	fix := uint64(30_000_000_000)
	s.bootNow = func() uint64 { return fix + 100_000_000 }
	sample := syntheticSample(t, cereal.GpsSourceExternal, fix, 5, true, true)
	tile := syntheticTile(t, 13, true)
	s.ProcessGps(sample, true, func(m.Position) (maps.Offline, error) { return tile, nil }, time.Unix(0, 0))
	if !s.RoadMatched() {
		t.Fatal("pre-serialization road did not match")
	}
	clockReads := 0
	s.bootNow = func() uint64 {
		clockReads++
		if clockReads == 1 {
			return fix + 100_000_000
		}
		return fix + 500_000_001
	}
	event, out := decodedOutput(t, &s)
	if clockReads < 2 || event.Valid() || event.LogMonoTime() != fix+500_000_001 || out.RoadStatus() != custom.MapdOut_SampleStatus_noGps || out.SpeedLimit() != 0 || out.WayId() != 0 || out.GpsMonoTime() != fix || out.SourceGeneration() != 5 {
		t.Fatalf("expired during serialization: reads=%d valid=%v mono=%d status=%v limit=%f", clockReads, event.Valid(), event.LogMonoTime(), out.RoadStatus(), out.SpeedLimit())
	}
}

func TestSyntheticCoverageAndNoMatchFailures(t *testing.T) {
	now := time.Unix(0, 0)
	sample := syntheticSample(t, cereal.GpsSourceInternal, 10_000, 1, true, true)
	for name, loader := range map[string]MapLoader{
		"missing":    func(m.Position) (maps.Offline, error) { return maps.Offline{}, nil },
		"read error": func(m.Position) (maps.Offline, error) { return syntheticTile(t, 13, true), errors.New("corrupt") },
	} {
		t.Run(name, func(t *testing.T) {
			s := State{}
			s.Init()
			s.bootNow = func() uint64 { return 10_001 }
			s.ProcessGps(sample, true, loader, now)
			event, out := decodedOutput(t, &s)
			if event.Valid() || out.RoadStatus() != custom.MapdOut_SampleStatus_noCoverage || out.SpeedLimit() != 0 || out.WayId() != 0 {
				t.Fatalf("unavailable tile emitted road: %v %v", event.Valid(), out.RoadStatus())
			}
		})
	}
	s := State{}
	s.Init()
	s.bootNow = func() uint64 { return 10_001 }
	s.ProcessGps(sample, true, func(m.Position) (maps.Offline, error) { return syntheticTile(t, 13, false), nil }, now)
	event, out := decodedOutput(t, &s)
	if event.Valid() || out.RoadStatus() != custom.MapdOut_SampleStatus_noMatch || out.SpeedLimit() != 0 || out.WayId() != 0 {
		t.Fatalf("no matching way emitted road: %v %v", event.Valid(), out.RoadStatus())
	}
}

func TestExtendedRoadEvidenceClearsWhileDiagnosticsRemain(t *testing.T) {
	s := State{}
	s.Init()
	_, seg, err := capnp.NewMessage(capnp.SingleSegment(nil))
	if err != nil {
		t.Fatal(err)
	}
	event, err := log.NewRootEvent(seg)
	if err != nil {
		t.Fatal(err)
	}
	out, err := event.NewMapdExtendedOut()
	if err != nil {
		t.Fatal(err)
	}
	extended := ExtendedState{state: &s}
	extended.setPath(out)
	extended.setPosition(out)
	path, err := out.Path()
	if err != nil || path.Len() != 0 {
		t.Fatal("invalid road path not cleared")
	}
	if out.HasPosition() {
		t.Fatal("missing GPS leaked old position")
	}
}

func TestCarGpsUnknownDirectionCannotPublishRoadLimit(t *testing.T) {
	s := State{}
	s.Init()
	fix := uint64(10_000_000_000)
	s.bootNow = func() uint64 { return fix + 100_000_000 }
	sample := syntheticSample(t, cereal.GpsSourceCar, fix, 1, true, true)
	tile := syntheticTile(t, 13.4112, true)
	loader := func(m.Position) (maps.Offline, error) { return tile, nil }
	sample.Location.SetBearingAccuracyDeg(1)
	sample.Location.SetSpeedAccuracy(1)
	s.ProcessGps(sample, true, loader, time.Unix(0, 0))
	_, out := decodedOutput(t, &s)
	if out.RoadStatus() != custom.MapdOut_SampleStatus_matchedLimit || out.GpsSource() != custom.MapdOut_GpsSource_car {
		t.Fatal("measured car direction rejected")
	}
	for _, unknown := range []string{"bearing", "speed"} {
		sample.Location.SetBearingAccuracyDeg(1)
		sample.Location.SetSpeedAccuracy(1)
		if unknown == "bearing" {
			sample.Location.SetBearingAccuracyDeg(180)
		} else {
			sample.Location.SetSpeedAccuracy(100)
		}
		s.ProcessGps(sample, true, loader, time.Unix(0, 0))
		_, out = decodedOutput(t, &s)
		if out.RoadStatus() != custom.MapdOut_SampleStatus_noMatch || out.SpeedLimit() != 0 || out.WayId() != 0 || out.GpsSource() != custom.MapdOut_GpsSource_car {
			t.Fatal("unknown uncertainty retained confident evidence", unknown)
		}
	}
	sample.Source = cereal.GpsSourceExternal
	s.ProcessGps(sample, true, loader, time.Unix(0, 0))
	_, out = decodedOutput(t, &s)
	if out.RoadStatus() != custom.MapdOut_SampleStatus_matchedLimit {
		t.Fatal("hardware behavior changed")
	}
}

func TestLaneHintsFollowMatchedWay(t *testing.T) {
	for _, tc := range []struct {
		name                             string
		oneWay, reverse                  bool
		total, forward, backward, shared uint8
		generic, fwd, back               string
		count                            uint8
		want                             string
	}{
		{"forward", false, false, 5, 3, 2, 0, "", "left||through", "through|right", 3, "left||through"},
		{"backward", false, true, 5, 3, 2, 0, "", "left||through", "through|right", 2, "through|right"},
		{"one way", true, false, 2, 0, 0, 0, "|right", "", "", 0, "|right"},
		{"one way conflict", true, false, 2, 2, 0, 0, "|right", "left|", "", 2, ""},
		{"two way generic", false, false, 4, 2, 2, 0, "|right", "", "", 2, ""},
		{"wrong slots", false, false, 5, 3, 2, 0, "", "left|", "", 3, ""},
		{"wrong total", false, false, 4, 3, 2, 0, "", "left||through", "", 0, ""},
		{"missing direction", false, true, 5, 3, 0, 0, "", "", "|right", 0, ""},
		{"missing opposite", false, false, 5, 3, 0, 0, "", "left||through", "", 0, ""},
		{"shared forward", false, false, 7, 2, 4, 1, "", "left|through", "left|||right", 2, "left|through"},
		{"shared backward", false, true, 7, 2, 4, 1, "", "left|through", "left|||right", 4, "left|||right"},
		{"unexplained gap", false, false, 7, 2, 4, 0, "", "left|through", "", 0, ""},
		{"extra shared", false, false, 6, 2, 4, 1, "", "left|through", "", 0, ""},
		{"sum overflow", false, false, 5, 2, 4, 255, "", "left|through", "", 0, ""},
		{"one way shared", true, false, 2, 2, 0, 1, "|right", "", "", 0, ""},
		{"opposing one way", true, false, 2, 0, 2, 0, "|right", "", "", 0, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			road := syntheticWay{1, 8, 35.14, -97.9, 35.1506, -97.9, tc.oneWay, tc.total}
			if tc.reverse {
				road.lat1, road.lat2 = road.lat2, road.lat1
			}
			s := navigationState(t, []syntheticWay{road, {2, 8, 35.1506, -97.9, 35.1506, -97.898, false, 2}}, 0)
			w := s.CurrentWay.Way.Way
			w.SetLanesForward(tc.forward)
			w.SetLanesBackward(tc.backward)
			w.SetLanesBothWays(tc.shared)
			turns, err := w.NewTurnLanes()
			if err != nil || turns.SetGeneric(tc.generic) != nil || turns.SetForward(tc.fwd) != nil || turns.SetBackward(tc.back) != nil {
				t.Fatal("could not set turns")
			}
			event, out := decodedOutput(t, s)
			got, err := out.TurnLanes()
			if err != nil || !event.Valid() || out.WayId() != 1 || out.Lanes() != tc.total || out.DirectionalLanes() != tc.count ||
				got != tc.want || out.TurnLanesAtNextJunction() != (tc.want != "") {
				t.Fatalf("unexpected output: %v (%v)", out, err)
			}
			s.NavigationBranches[0].junction = m.NewPosition(35.151, -97.9)
			_, out = decodedOutput(t, s)
			if out.TurnLanesAtNextJunction() {
				t.Fatal("turns carried to another junction")
			}
			s.bootNow = func() uint64 { return 11_000_000_000 }
			event, out = decodedOutput(t, s)
			if event.Valid() || out.DirectionalLanes() != 0 || out.HasTurnLanes() || out.TurnLanesAtNextJunction() {
				t.Fatal("expired lanes survived")
			}
		})
	}
}

func TestInvalidTurnsPreserveMatchedLimitAndFitQueue(t *testing.T) {
	for name, tag := range map[string]string{
		"oversize":   strings.Repeat("x", 90000) + "|right",
		"long slot":  strings.Repeat(" ", 61) + "left|right",
		"bad text":   "left|\xff",
		"bad token":  "left|bogus",
		"queue full": "left|through",
	} {
		t.Run(name, func(t *testing.T) {
			s := navigationState(t, []syntheticWay{
				{1, 8, 35.14, -97.9, 35.1506, -97.9, false, 7},
				{2, 8, 35.1506, -97.9, 35.1506, -97.898, false, 2},
			}, 0)
			w := s.CurrentWay.Way.Way
			w.SetLanesForward(2)
			w.SetLanesBackward(4)
			w.SetLanesBothWays(1)
			if name == "queue full" {
				event, _ := decodedOutput(t, s)
				base, err := event.Message().TotalSize()
				if err != nil {
					t.Fatal(err)
				}
				maxPayload := (ms.QUEUE_SIZE_SMALL/3 - 8) &^ 7
				s.LimitPreview.BoundaryID = strings.Repeat("a", maxPayload-int(base)-1)
			}
			turns, err := w.NewTurnLanes()
			if err != nil || turns.SetForward(tag) != nil {
				t.Fatal("could not set turns")
			}
			event, out := decodedOutput(t, s)
			raw, err := event.Message().Marshal()
			if err != nil || (len(raw)+8)*3 >= ms.QUEUE_SIZE_SMALL {
				t.Fatalf("unsafe event size %d: %v", len(raw), err)
			}
			if !event.Valid() || out.WayId() != 1 || out.SpeedLimit() != 8 || !out.TileLoaded() || out.DirectionalLanes() != 2 ||
				out.HasTurnLanes() || out.TurnLanesAtNextJunction() {
				t.Fatal("invalid turns affected matched road or survived publication")
			}
		})
	}
}
