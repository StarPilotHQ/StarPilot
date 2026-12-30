#!/usr/bin/env python3
import os
import sys
import time

from openpilot.cereal import log, messaging
from openpilot.common.hardware import COMMA_HARDWARE, HARDWARE
from openpilot.common.time_helpers import refresh_local_timezone
from openpilot.common.realtime import Priority, config_realtime_process, drop_realtime, set_core_affinity
from openpilot.starpilot.ui.native.renderer import use_screen_layers

use_screen_layers(HARDWARE.get_device_type() if COMMA_HARDWARE else "")  # before anything imports Raylib

from openpilot.system.ui.lib.application import gui_app
from openpilot.selfdrive.ui.layouts.main import MainLayout
from openpilot.selfdrive.ui.mici.layouts.main import MiciMainLayout
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.starpilot.ui import software_fills
from openpilot.starpilot.ui.frame_log import FrameLog
from openpilot.starpilot.ui.native.screen_layers import install as install_screen_layers
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.startup import select_ui
from openpilot.starpilot.ui.wheel_input import poll_screen_off_wheel

BIG_UI = gui_app.big_ui()


def update_frame(preview=None, controllers=None, star=None, game_mode=None, arabesque=None, *, home_ignition=None, pacing=None):
  gui_app.measure_frame_phase("ui_state", ui_state.update)
  if pacing is not None and device.awake:
    alert = ui_state.started and ui_state.sm["selfdriveState"].alertSize != log.SelfdriveState.AlertSize.none
    pacing.wait(onroad=ui_state.started, alert=alert, touched=bool(gui_app.mouse_events))
  # Navigation ticks stop when the screen sleeps, but ignition can still change.
  if home_ignition is not None:
    home_ignition(ui_state.ignition)
  refresh_local_timezone()
  if arabesque is not None:
    arabesque()
  if star is not None:
    # Android Auto bookmarks must be consumed even when the comma screen is off
    # or another widget covers the StarPilot page.
    star._poll_projection_bookmark(time.monotonic_ns())
    star._poll_projection_slc(time.monotonic_ns())
    poll_screen_off_wheel(star, device.awake, time.monotonic_ns())
    star._poll_detector()
  if game_mode is not None:
    game_mode()
  if controllers is not None:
    gui_app.measure_frame_phase("controllers", controllers.poll)
  if preview is not None:
    preview.poll()


def main():
  device_type = HARDWARE.get_device_type() if COMMA_HARDWARE else ""
  camera_core_ui = device_type in ("mici", "tici", "tizi")
  background_ui = camera_core_ui
  cores = {0, 1, 2, 7} if background_ui else {5}
  display_nice = 5 if background_ui else 0
  main_thread_configured = False
  boot = os.environ.get("STARPILOT_ZEROG_BOOT")
  startup_frames = 0
  if background_ui:
    drop_realtime()
    os.setpriority(os.PRIO_PROCESS, 0, display_nice)
    set_core_affinity(list(cores))
  else:
    config_realtime_process(0, Priority.UI)

  selection = select_ui(Profile.LARGE if BIG_UI else Profile.COMPACT, os.environ)
  print(f"UI: {'StarPilot' if selection.custom else 'upstream'} selected ({selection.reason})", file=sys.stderr, flush=True)
  star_ui = selection.custom
  if BIG_UI and getattr(getattr(rl, "cpu", None), "software", False):
    software_fills.install(rl)
  gui_app.init_window("UI")
  screen_layers = install_screen_layers()
  if star_ui:
    from openpilot.starpilot.ui.runtime_app import StarMainLayout, StarMiciMainLayout
    from openpilot.starpilot.ui.layout_preview_runtime import LayoutPreviewRuntime
    layout = StarMainLayout() if BIG_UI else StarMiciMainLayout()
    from openpilot.starpilot.controllers.runtime import ControllerRuntime
    from openpilot.starpilot.ui.spacepilot.native import SpacePilotPage, poll_game_mode
    def game_input():
      page = gui_app.get_active_widget()
      return page.capture_controller if isinstance(page, SpacePilotPage) else None
    from openpilot.starpilot.galaxy.settings import LiveContextSource
    # Both runtimes read the UI collector; neither advances or closes its sockets.
    controller_authority = LiveContextSource(ui_state.params, messages=ui_state.sm,
                                             borrowed_messages=True, evidence_wait_ms=0)
    preview_authority = LiveContextSource(ui_state.params, messages=ui_state.sm,
                                          borrowed_messages=True, evidence_wait_ms=0)
    controllers = None if ui_state.replay_clock is not None else ControllerRuntime(ui_state.params, actions=layout.star._favorite_actions,
                                    button_actions=layout.star.controller_button_actions,
                                    favorites=layout.star.favorites_owner.snapshot,
                                    invoke_favorite=layout.star.favorites_owner.invoke, authority=controller_authority, input_capture=game_input,
                                    vehicle=lambda: ui_state.CP, messages=lambda: ui_state.sm,
                                    speed_actions=getattr(layout.star, '_comma_speed_actions', None),
                                    keyed_actions=getattr(layout.star, '_favorite_render_actions', None))
    preview = None if ui_state.replay_clock is not None else LayoutPreviewRuntime(ui_state.params, (Profile.LARGE if BIG_UI else Profile.COMPACT).value,
                                   offroad_hint=ui_state.is_offroad, authority=preview_authority)
  else:
    poll_game_mode = None
    layout = MainLayout() if BIG_UI else MiciMainLayout()
    preview = None
    controllers = None

  # Desktop replay profiles can share a single message namespace.
  pm = messaging.PubMaster(['uiDebug']) if ui_state.replay_clock is None else None
  star = layout.star if star_ui else None
  pacing = None
  if star_ui and ui_state.replay_clock is None:
    from openpilot.starpilot.ui.stream_pacing import StreamPacing
    pacing = StreamPacing(rate=gui_app.set_paced_fps)
  device.defer_ignition_wake = star_ui and not BIG_UI
  frame_log = None if ui_state.replay_clock is not None else FrameLog({
    "commit": ui_state.params.get("GitCommit"), "branch": ui_state.params.get("GitBranch"), "agnos": HARDWARE.get_os_version(),
    "device": HARDWARE.get_device_type(), "cpu_drawing": bool(getattr(getattr(rl, "cpu", None), "software", False)),
    "width": gui_app.width, "height": gui_app.height, "target_fps": gui_app.target_fps, "cores": sorted(cores),
  }, screen=None if screen_layers is None else screen_layers.state)
  close_layout = getattr(layout, "close", None)
  try:
    poll_arabesque = getattr(layout, "poll_arabesque", None) if BIG_UI else None
    home_ignition = layout.poll_home_ignition if star_ui and not BIG_UI else None
    for should_render, frame_time, cpu_time in gui_app.render(
      before_frame=lambda: update_frame(preview, controllers, star, poll_game_mode, poll_arabesque, home_ignition=home_ignition, pacing=pacing),
      after_present=device.finish_display_wake if device.defer_ignition_wake else None,
    ):
      if frame_log is not None and not should_render:
        frame_log.screen_off(ui_state.sm)
      if should_render:
        if frame_log is not None:
          alert = ui_state.started and ui_state.sm["selfdriveState"].alertSize != log.SelfdriveState.AlertSize.none
          frame_log.frame(gui_app, ui_state.sm, onroad=ui_state.started, alert=alert)
        if boot:
          # This loop resumes only after the previous frame was presented.
          startup_frames += 1
          if startup_frames >= 6:
            from openpilot.starpilot.zerog import ROOT, display_ready
            try:
              display_ready(ROOT, boot)
            except OSError:
              pass
            boot = None
        if camera_core_ui and not main_thread_configured:
          # Display work stays below real-time driving and audio playback.
          drop_realtime()
          os.setpriority(os.PRIO_PROCESS, 0, display_nice)
          if os.sched_getscheduler(0) != os.SCHED_OTHER or os.getpriority(os.PRIO_PROCESS, 0) != display_nice:
            raise RuntimeError("Could not configure display scheduling")
          main_thread_configured = True
        # reaffine after power save offlines our core
        if COMMA_HARDWARE and os.sched_getaffinity(0) != cores:
          try:
            set_core_affinity(list(cores))
          except OSError:
            pass

        if pm is not None:
          msg = messaging.new_message('uiDebug')
          msg.uiDebug.cpuTimeMillis = cpu_time * 1000
          msg.uiDebug.frameTimeMillis = frame_time * 1000
          pm.send('uiDebug', msg)
  finally:
    if star_ui:
      try:
        if preview is not None:
          preview.close()
      finally:
        try:
          if controllers is not None:
            controllers.close()
        finally:
          if close_layout is not None:
            close_layout()
    elif BIG_UI and close_layout is not None:
      close_layout()


if __name__ == "__main__":
  main()
