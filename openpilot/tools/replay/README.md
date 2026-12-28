# Replay

`replay` allows you to simulate a driving session by replaying all messages logged during the use of openpilot. This provides a way to analyze and visualize system behavior as if it were live.

Logged CarParams are not written to persistent caches: doing that requires source
schema provenance and explicit conversion. Raw live `CarParams` seeding is allowed
only with a dedicated `--prefix replay-<name>` namespace; run consumers under the
same prefix. Other namespaces receive a diagnostic and no Params seeding. Playback
remains available, but isolation does not establish compatibility of logged schemas
or qualify a replay for vehicle validation.

## Setup

To access routes from your comma account on the server, authenticate first using `auth.py`. Local replays with `--data_dir` read from disk and do not require authentication.

```bash
# Authenticate to access routes from your comma account:
python3 openpilot/tools/lib/auth.py
```

## Replay a Remote Route
You can replay a route from your comma account by specifying the route name.

```bash
# Start a replay with a specific route:
openpilot/tools/replay/replay <route-name>

# Example:
openpilot/tools/replay/replay '5beb9b58bd12b691/0000010a--a51155e496'

# Replay the default demo route:
openpilot/tools/replay/replay --demo
```

## Replay a Local Route
To replay a route stored locally on your machine, specify the route name and provide the path to the directory where the route files are stored.

```bash
# Replay a local route
openpilot/tools/replay/replay <route-name> --data_dir="/path_to/route"

# Example:
# If you have a local route stored at /path_to_routes with segments like:
# 5beb9b58bd12b691/0000010a--a51155e496--0
# 5beb9b58bd12b691/0000010a--a51155e496--1
# You can replay it like this:
openpilot/tools/replay/replay "5beb9b58bd12b691/0000010a--a51155e496" --data_dir="/path_to_routes"
```

## Usage
For more information on available options, use the help command (`-x` / `--playback` is clamped to `0.2` to `8`):

``` bash
$ openpilot/tools/replay/replay -h
Usage: replay [options] [route]
Options:
  -a, --allow        Whitelist of services to send (comma-separated)
  -b, --block        Blacklist of services to send (comma-separated)
  -c, --cache        Cache <n> segments in memory. Default is 5
  -s, --start        Start from <seconds>
  -x, --playback     Playback <speed>
      --demo         Use a demo route instead of providing your own
      --auto         Auto load the route from the best available source (no video):
                     internal, openpilotci, comma_api, car_segments, testing_closet
  -d, --data_dir     Local directory with routes
  -p, --prefix       Set OPENPILOT_PREFIX
      --cabin        Load cabin camera (alias: --dcam)
      --wide-road    Load wide road camera (alias: --ecam)
      --no-loop      Stop at the end of the route
      --no-cache     Turn off local cache
      --qcam         Load qcamera
      --no-hw-decoder Disable HW video decoding
      --no-vipc      Do not output video
      --all          Output all messages including bookmarkButton, uiDebug, userBookmark
      --benchmark    Run in benchmark mode (process all events then exit with stats)
  -h, --help         Show this help message
      --machine      Isolated local replay controlled by newline JSON on stdin
      --start-segment Start machine replay at a recorded segment boundary
      --preload-seek Prepare the next cached segment before machine seeks resume
```

## Visualize the Replay in the openpilot UI
To visualize the replay within the openpilot UI, run the following commands:

```bash
openpilot/tools/replay/replay <route-name>
cd openpilot/selfdrive/ui && ./ui.py
```

## Work with plotjuggler
If you want to use replay with plotjuggler, you can stream messages by running:

```bash
openpilot/tools/replay/replay <route-name>
openpilot/tools/plotjuggler/juggle.py --stream
```

## watch3

watch all three cameras simultaneously from your comma three routes with watch3

simply replay a route using the `--cabin` and `--wide-road` flags:

```bash
# start a replay
cd openpilot/tools/replay && ./replay --demo --cabin --wide-road

# then start watch3
cd openpilot/selfdrive/ui && ./watch3.py
```

![](https://i.imgur.com/IeaOdAb.png)

## Stream CAN messages to your device

Replay CAN messages as they were recorded using a [panda jungle](https://comma.ai/shop/products/panda-jungle). The jungle has 6x OBD-C ports for connecting all your comma devices. Check out the [jungle repo](https://github.com/commaai/panda_jungle) for more info.

In order to run your device as if it was in a car:
* connect a panda jungle to your PC
* connect a comma device or panda to the jungle via OBD-C
* run `can_replay.py`

``` bash
batman:replay$ ./can_replay.py -h
usage: can_replay.py [-h] [route_or_segment_name]

Replay CAN messages from a route to all connected pandas and jungles
in a loop.

positional arguments:
  route_or_segment_name
                        The route or segment name to replay. If not
                        specified, a default public route will be
                        used. (default: None)

optional arguments:
  -h, --help            show this help message and exit
```

## Isolated StarPilot desktop replay

`./onroad [jobs] [--c3|--c4|--all|--replay-only] [--prefix replay-NAME]
<route-or-replay-options>` starts the current replay binary and selected native
UI in one private host session. Without a UI choice, logged `initData.deviceType`
chooses compact for mici/C4 and large otherwise. `--replay-only` starts no UI
and does not load `initData` for display selection. The wrapper preserves replay
arguments after its own options, and `--help` needs no host build. It uses a
separate `replay-*` message namespace and disposable Params directory, copies
only validated logged display booleans, and stops its owned children on normal
exit or SIGINT/SIGTERM/SIGHUP. It creates and removes only its own native
message-queue directory; an existing explicit replay prefix is rejected.
Route playback may need the usual route access
and can download data requested by the route argument.

This port has no fake nav, CEM, CSC, alert, or Galaxy demo publishers. Their old
flags fail clearly. The current replay binary exposes its ncurses playback
controls, not the old state-file control bar. `--auto` alone is rejected because
the current replay binary still requires a route. A native UI preview also
requires the complete reviewed bitmap font bundle described in the StarPilot UI
README; this is an open zero-configuration host dependency.
