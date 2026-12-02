# PGO profiles (Android)

Recorded 2026-11-30 on an AYN Odin 2 (Snapdragon 8 Gen 2) with an instrumented build
(`-DLIBERTY_ANDROID_PGO=generate`). `os/android/scripts/build_native.sh` applies both
automatically; `GAME_PGO=` or `RENDERER_PGO=` builds the library without its profile.

- `libmain-drive.profdata` - the recompiled game (`libmain.so`): ~17 minutes of play,
  mostly driving through Algonquin and Broker (traffic, vehicle physics, streaming).
- `rexgpu.profdata` - the native renderer (`librexgpu-gta4-native.so`): the driving
  session merged with ~36 minutes indoors. With the indoor part alone, the Vulkan recorder
  thread needed 15% less CPU per frame and the render worker 12% less.

Keep the game profile representative of real play: code a profile never saw run is
treated as cold and optimized for size, so an indoor-only profile would slow down driving.

To record a new one: build with `-DLIBERTY_ANDROID_PGO=generate`, install, play (drive)
for 10+ minutes, pull `files/pgo/*.profraw` with `run-as`, keep only the last snapshot of
each file (every minute appends a cumulative one, so earlier minutes would be counted
again) and merge them with the NDK's `llvm-profdata merge`.
