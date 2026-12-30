# Raylib with display layers

The comma 3 and 3X screen can use this Raylib in place of the one AGNOS installs. Only the comma's own UI loads it, and only when a layer is on. The comma four and every other program keep the AGNOS one.

- `smaller`: the UI is drawn at 1440x720 and the display enlarges it to the 2160x1080 panel. Text gets a little softer.
- `camera`: the road camera is shown by the display on its own layer, under the UI, instead of being drawn by the CPU. Its colors are the closest the display's linear conversion gets to the CPU's.

Neither has run on a real comma 3 or 3X yet, only on a simulated display. Both together save the most CPU time there.

Both are on by default. **Faster Screen Drawing** in the Developer settings turns them off and on, after a device restart. If the screen can't be used, turn them off over SSH:

```bash
echo -n 0 > /data/params/d/ScreenLayers && sudo reboot
```

Reboot rather than restarting only the UI: a killed UI can leave the display's layer settings changed, and only a UI that uses the layers undoes them. `STARPILOT_SCREEN_LAYERS` in the environment wins over the toggle and can name one layer (`smaller` or `camera`).

When the display refuses a layer, the UI goes back to drawing that part on the CPU and logs why. On branches where StarPort uses the display engine, it leaves the camera's layer alone while `camera` is on.

## Build

`_raylib_comma.abi3.so` is https://github.com/commaai/raylib at commit 7f6bd1009ec2b778e452b1b65c7db6f1fab0a5fe, the one AGNOS 21 has, with `raylib.patch`. The patch includes the AGNOS build's own changes to `setup.py`, `src/Makefile` and `src/rcpu.c` (agnos-builder, userspace/graphics/raylib-c4/renderer.patch). On AArch64 Linux with the libdrm headers and nanobind 3.1.0:

```bash
git apply raylib.patch
C_INCLUDE_PATH=/usr/include/libdrm RAYLIB_BACKENDS=comma python setup.py build_ext --build-lib out
strip --strip-unneeded out/raylib_nb/_raylib_comma.abi3.so
```

Its SHA-256 is 680ddd16641222864d50c61b63f76176d4069cc90bcbac6b6397f60b38641723. It also works with the Python files of the Raylib in AGNOS 20.8.4. License notices are in `licenses`.
