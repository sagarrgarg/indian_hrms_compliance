# Self photo face check

`face_check.js` checks that a photo shows exactly one human face. It runs in the
browser and is used by the employee app, the desk onboarding form (walk-ins) and
the public onboarding form. Load it from the URL `face_check_url()` in
`hr/self_photo.py` gives: its `?v=` changes with these files, so browsers do not
keep an old copy (`/assets` is cached for a year).

Phones: it needs WebAssembly with SIMD and WebGL, so iOS 16.4 or later (an
iPhone 8 or newer) or a current Chrome on Android. A phone without them, or an
iPhone in Lockdown Mode, is told so instead of being left waiting. The photo is
opened with the image's load event, not `img.decode()` (Chrome refuses large
camera photos there), and every canvas is emptied after use (iOS Safari caps
the memory canvases may hold).

The modules end in `.js`, not `.mjs`: Frappe Cloud serves `.mjs` as
`application/octet-stream` with `nosniff`, and browsers refuse to run a module
served with that type.

- `blaze_face_short_range.tflite`: MediaPipe BlazeFace short-range face detection
  model, from https://storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/latest/blaze_face_short_range.tflite
  (Apache License 2.0, Google LLC).
- `vision_bundle.js`, `vision_wasm_internal.js`, `vision_wasm_internal.wasm`: the
  MediaPipe Tasks Vision runtime (`@mediapipe/tasks-vision`, Apache License 2.0),
  copied here from `frontend/node_modules` by `frontend/vite.config.js` on every
  build (`vision_bundle.mjs` is copied as `vision_bundle.js`). They are not kept in git.
