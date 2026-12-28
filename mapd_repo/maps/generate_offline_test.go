package maps

import (
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"capnproto.org/go/capnp/v3"
	"pfeifer.dev/mapd/cereal/offline"
	m "pfeifer.dev/mapd/math"
)

func TestGeneratorPreservesFixedOneWayDirectionAndSpeedTags(t *testing.T) {
	for _, tc := range []struct {
		name, oneWay, highway, junction string
		wantOneWay, reverse             bool
	}{
		{"ordinary", "", "residential", "", false, false},
		{"yes", "yes", "residential", "", true, false},
		{"numeric", "1", "residential", "", true, false},
		{"reverse", "-1", "residential", "", true, true},
		{"roundabout", "", "residential", "roundabout", true, false},
		{"motorway", "", "motorway", "", true, false},
		{"roundabout explicit no", "no", "residential", "roundabout", false, false},
		{"roundabout explicit zero", "0", "residential", "roundabout", false, false},
		{"motorway explicit no", "no", "motorway", "", false, false},
		{"motorway explicit zero", "0", "motorway", "", false, false},
		{"motorway link", "", "motorway_link", "", false, false},
		{"reversible", "reversible", "residential", "roundabout", false, false},
		{"alternating", "alternating", "motorway", "", false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			forwardRule, backwardRule := "15 @ (Mo-Fr 08:00-09:00)", "25 @ (Sa 10:00-11:00)"
			tags := []string{"highway", tc.highway, "maxspeed", "30 mph",
				"maxspeed:forward", "10", "maxspeed:backward", "20",
				"maxspeed:forward:conditional", forwardRule, "maxspeed:backward:conditional", backwardRule}
			if tc.oneWay != "" {
				tags = append(tags, "oneway", tc.oneWay)
			}
			if tc.junction != "" {
				tags = append(tags, "junction", tc.junction)
			}
			root := t.TempDir()
			pbf := filepath.Join(root, "road.osm.pbf")
			if err := os.WriteFile(pbf, syntheticPBF(tags...), 0600); err != nil {
				t.Fatal(err)
			}
			output := filepath.Join(root, "tiles")
			if err := GenerateOffline(OfflineSettings{InputFile: pbf, OutputDirectory: output, Overlap: .001,
				Box: m.Box{MinPos: m.NewPosition(35, -98), MaxPos: m.NewPosition(35.25, -97.75)}}); err != nil {
				t.Fatal(err)
			}
			tile, err := FindWaysAroundPositionIn(m.NewPosition(35.15, -97.9), output)
			if err != nil || !tile.Loaded || tile.Ways.Len() != 1 {
				t.Fatalf("generated road not loaded: %v", err)
			}
			way := tile.Ways.At(0)
			if way.Nodes.Len() != 2 {
				t.Fatalf("generated road has %d nodes", way.Nodes.Len())
			}
			first, last := 35.1, 35.2
			forwardSpeed, backwardSpeed := 10./3.6, 20./3.6
			if tc.reverse {
				first, last = last, first
				forwardSpeed, backwardSpeed = backwardSpeed, forwardSpeed
				forwardRule, backwardRule = backwardRule, forwardRule
			}
			firstNode, lastNode := way.Nodes.At(0), way.Nodes.At(1)
			if way.Id() != 42 || way.OneWay() != tc.wantOneWay ||
				math.Abs(firstNode.Lat()-first) > 1e-9 || math.Abs(lastNode.Lat()-last) > 1e-9 ||
				math.Abs(way.MaxSpeed()-13.4112) > 1e-6 ||
				math.Abs(way.MaxSpeedForward()-forwardSpeed) > 1e-5 || math.Abs(way.MaxSpeedBackward()-backwardSpeed) > 1e-5 ||
				way.ConditionalMaxSpeedRaw(true) != forwardRule || way.ConditionalMaxSpeedRaw(false) != backwardRule {
				t.Fatalf("generated road lost direction or speed metadata: oneWay=%v forward=%v backward=%v",
					way.OneWay(), way.MaxSpeedForward(), way.MaxSpeedBackward())
			}
		})
	}
}

func TestSignedExitSurvivesOfflineGeneration(t *testing.T) {
	for _, tc := range []struct{ signed, wayRef, direction, want string }{
		{"42A", "", "yes", "42A"}, {"42A", "", "-1", ""}, {"", "93", "yes", "93"},
		{"42A", "42B", "yes", ""}, {"42A;42B", "", "yes", ""},
	} {
		root := t.TempDir()
		pbf := filepath.Join(root, "exit.osm.pbf")
		if err := os.WriteFile(pbf, signedPBF(tc.signed, "highway", "motorway_link", "oneway", tc.direction, "junction:ref", tc.wayRef), 0600); err != nil {
			t.Fatal(err)
		}
		output := filepath.Join(root, "tiles")
		if err := GenerateOffline(OfflineSettings{InputFile: pbf, OutputDirectory: output, Overlap: .001,
			Box: m.Box{MinPos: m.NewPosition(35, -98), MaxPos: m.NewPosition(35.25, -97.75)}}); err != nil {
			t.Fatal(err)
		}
		tile, err := FindWaysAroundPositionIn(m.NewPosition(35.15, -97.9), output)
		if err != nil || tile.Ways.Len() != 1 {
			t.Fatalf("missing way: %v", err)
		}
		way := tile.Ways.At(0)
		got, err := way.Way.ExitNumber()
		if err != nil || got != tc.want {
			t.Fatalf("%+v: got %q (%v)", tc, got, err)
		}
	}
}

func TestOfflineLaneTags(t *testing.T) {
	for _, tc := range []struct {
		oneway, forward, backward, shared            string
		total, wantForward, wantBackward, wantShared uint8
		wantTurns                                    []string
	}{
		{"no", "3", "2", "", 5, 3, 2, 0, []string{"left||through", "through|right"}},
		{"-1", "3", "2", "", 5, 2, 3, 0, []string{"through|right", "left||through"}},
		{"yes", "256", "2;3", "", 5, 0, 0, 0, nil},
		{"no", "2", "4", "1", 7, 2, 4, 1, nil},
		{"no", "3", "2", "256", 5, 0, 0, 0, nil},
		{"no", "3", "2", "1;2", 5, 0, 0, 0, nil},
	} {
		tags := []string{"highway", "primary", "oneway", tc.oneway, "lanes", strconv.Itoa(int(tc.total)),
			"lanes:forward", tc.forward, "lanes:backward", tc.backward}
		if tc.shared != "" {
			tags = append(tags, "lanes:both_ways", tc.shared)
		}
		if tc.wantTurns != nil {
			tags = append(tags, "turn:lanes", "||||right", "turn:lanes:forward", "left||through", "turn:lanes:backward", "through|right")
		}
		root := t.TempDir()
		pbf := filepath.Join(root, "road.osm.pbf")
		if err := os.WriteFile(pbf, syntheticPBF(tags...), 0600); err != nil {
			t.Fatal(err)
		}
		if err := GenerateOffline(OfflineSettings{InputFile: pbf, OutputDirectory: root, Overlap: .001,
			Box: m.Box{MinPos: m.NewPosition(35, -98), MaxPos: m.NewPosition(35.25, -97.75)}}); err != nil {
			t.Fatal(err)
		}
		tile, err := FindWaysAroundPositionIn(m.NewPosition(35.15, -97.9), root)
		if err != nil || tile.Ways.Len() != 1 {
			t.Fatalf("missing road: %v", err)
		}
		w := tile.Ways.At(0).Way
		if w.Lanes() != tc.total || w.LanesForward() != tc.wantForward || w.LanesBackward() != tc.wantBackward ||
			w.LanesBothWays() != tc.wantShared || w.HasTurnLanes() != (tc.wantTurns != nil) {
			t.Fatalf("%+v: unexpected lanes: %v", tc, w)
		}
		if tc.wantTurns != nil {
			turns, err := w.TurnLanes()
			if err != nil {
				t.Fatal(err)
			}
			g, _ := turns.Generic()
			f, _ := turns.Forward()
			b, _ := turns.Backward()
			if g != "||||right" || f != tc.wantTurns[0] || b != tc.wantTurns[1] {
				t.Fatalf("%+v: unexpected turns: %v", tc, turns)
			}
		}
	}
}

func TestGeneratorDropsInvalidTurnTagsBeforeWriting(t *testing.T) {
	slot := "left" + strings.Repeat(" ", maxTurnSlotBytes-4)
	tag := strings.Repeat(slot+"|", 4)[:maxTurnTagBytes]
	if !validTurnTag(tag, 4) || validTurnTag(tag+" ", 4) {
		t.Fatal("turn tag byte limit not enforced at the boundary")
	}
	for name, tag := range map[string]string{
		"oversize":      strings.Repeat("x", 90000) + "|right",
		"long slot":     strings.Repeat(" ", maxTurnSlotBytes-3) + "left|right",
		"bad token":     "left;|right",
		"slot mismatch": "left||right",
		"invalid text":  "left|\xff",
	} {
		t.Run(name, func(t *testing.T) {
			testOfflineTile(t, func(tile offline.Offline, _ *capnp.Segment) {
				w := validTestWay(t, tile)
				way := TmpWay{LanesForward: 2, LanesBackward: 3, TurnForward: tag}
				if err := way.writeLaneHints(w); err != nil || w.HasTurnLanes() || w.LanesForward() != 2 || w.LanesBackward() != 3 {
					t.Fatalf("bad turn tag affected generated way: %v", err)
				}
			})
		})
	}
}
