# Self photo face check

`face_check.mjs` checks that a photo shows exactly one human face. It runs in the
browser and is used by the employee app and the public onboarding form.

- `blaze_face_short_range.tflite`: MediaPipe BlazeFace short-range face detection
  model, from https://storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/latest/blaze_face_short_range.tflite
  (Apache License 2.0, Google LLC).
- `vision_bundle.mjs`, `vision_wasm_internal.js`, `vision_wasm_internal.wasm`: the
  MediaPipe Tasks Vision runtime (`@mediapipe/tasks-vision`, Apache License 2.0),
  copied here from `frontend/node_modules` by `frontend/vite.config.js` on every
  build. They are not kept in git.
