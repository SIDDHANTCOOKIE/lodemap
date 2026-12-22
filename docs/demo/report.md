# runanywhere-sdks: code map

2241 files, 31495 symbols; cpp 822 ts 495 kt 250 swift 224 dart 203 py 105 c 73 | RunAnywhere. Interactive graph: [graph.html](graph.html). Edges count references whose name is defined exactly once in the repo.

## Areas

| area | files | main language | purpose |
|---|---:|---|---|
| `core` | 530 | cpp | RunAnywhere Commons |
| `bindings/react-native` | 384 | ts | RunAnywhere React Native SDK |
| `bindings/swift` | 318 | swift | RunAnywhere Swift SDK |
| `bindings/web` | 240 | ts | RunAnywhere Web SDK |
| `bindings/flutter` | 228 | dart | RunAnywhere Flutter SDK |
| `bindings/kotlin` | 216 | kt | RunAnywhere Kotlin SDK |
| `bindings/electron` | 126 | ts | RunAnywhere Electron SDK |
| `engines` | 87 | cpp | RunAnywhere Core - LlamaCPP Backend Registration |
| `bindings/python` | 79 | py | RunAnywhere Python SDK |
| `idl` | 11 | py | Shared building blocks for the per-language convenience post-processors: |
| `scripts` | 8 | py | `scripts/` — index |
| `bindings/proto-ts` | 7 | ts | Prefer subpath imports such as `@runanywhere/proto-ts/llm_service`. |

## Entry points

- main: core/tools/runanywhere-server.cpp:168, idl/codegen/* x9 (e.g. generate_cpp_defaults.py:141)
- cli/server: bindings/python/runanywhere/__main__.py, bindings/electron/src/process/main.ts
- api roots: Package.swift, bindings/swift/Package.swift, bindings/electron/src/index.ts, bindings/proto-ts/src/index.ts
- main: scripts/ci/check_agent_skills.py:140, scripts/release/prepublish_check.py:314
- cli/server: bindings/python/runanywhere/server/app.py, bindings/python/runanywhere/cli/__init__.py
- api roots: bindings/python/runanywhere/__init__.py, bindings/python/runanywhere/_native/__init__.py

## Hub symbols

Most widely used definitions, by number of referencing files.

1. `rac_proto_buffer_free` (fn) at `core/src/foundation/rac_proto_buffer.cpp:127`, used by 86 files
2. `rac_proto_buffer_init` (fn) at `core/src/foundation/rac_proto_buffer.cpp:46`, used by 82 files
3. `rac_proto_buffer_set_error` (fn) at `core/src/foundation/rac_proto_buffer.cpp:109`, used by 56 files
4. `backendNotAvailable` (meth) at `bindings/web/packages/core/src/Foundation/SDKException.ts:452`, used by 39 files
5. `rac_plugin_register` (fn) at `core/src/plugin/rac_plugin_registry.cpp:325`, used by 34 files
6. `ProtoWasmBridge` (class) at `bindings/web/packages/core/src/runtime/ProtoWasm.ts:64`, used by 33 files
7. `RacNative` (class) at `bindings/flutter/packages/runanywhere/lib/core/native/rac_native.dart:2599`, used by 31 files
8. `rac_free` (fn) at `core/src/core/rac_memory.cpp:29`, used by 31 files

## Key files

- `core/src/foundation/rac_proto_buffer.cpp`: used by 131 files, 9 symbols. Shared C ABI ownership helpers for serialized proto byte buffers.
- `bindings/kotlin/src/main/kotlin/com/runanywhere/sdk/native/bridge/RunAnywhereBridge.kt`: used by 58 files, 376 symbols. JNI Bridge for runanywhere-commons C API (rac_* functions).
- `bindings/flutter/packages/runanywhere/lib/native/dart_bridge.dart`: used by 54 files, 45 symbols
- `bindings/web/packages/core/src/Foundation/SDKException.ts`: used by 48 files, 35 symbols. RunAnywhere Web SDK - SDKException.
- `core/src/core/rac_core.cpp`: used by 47 files, 16 symbols. RunAnywhere Commons - Core Initialization
- `bindings/web/packages/core/src/runtime/EmscriptenModule.ts`: used by 39 files, 177 symbols. Typed surface over the Emscripten-compiled RACommons modules so TypeScript call sites can…

## Cross-area dependencies

- `bindings/flutter` calls into `core`: 460 refs
- `bindings/react-native` calls into `core`: 314 refs
- `core` calls into `engines`: 274 refs
- `bindings/electron` calls into `core`: 258 refs
- `bindings/python` calls into `core`: 176 refs
- `engines` calls into `core`: 135 refs
- `bindings/web` calls into `core`: 16 refs
- `bindings/react-native` calls into `engines`: 15 refs
