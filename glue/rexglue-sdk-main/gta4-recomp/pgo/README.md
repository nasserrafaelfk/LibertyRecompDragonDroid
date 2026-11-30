# PGO profiles (Android)

`rexgpu-indoor.profdata` - profile of the native renderer (`librexgpu-gta4-native.so`),
recorded 2026-11-30 on an AYN Odin 2 (Snapdragon 8 Gen 2) during ~36 minutes of play in
the Bohan safehouse. `os/android/scripts/build_native.sh` applies it automatically
(`RENDERER_PGO=` builds without it). Against the same build without it, the Vulkan
recorder thread needed 15% less CPU per frame and the render worker 12% less.

The renderer's hot paths are the same in every scene, so an indoor profile serves it. The
game code (`libmain`) is not profiled yet: an indoor-only profile would mark traffic,
driving and streaming code as cold. To record one, build with
`-DLIBERTY_ANDROID_PGO=generate`, install, drive around the city for 10+ minutes, pull
`files/pgo/*.profraw` with `run-as`, keep only the last snapshot of each file (every
minute appends a cumulative one) and merge them with the NDK's `llvm-profdata merge`.
