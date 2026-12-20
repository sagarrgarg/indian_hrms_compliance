// Self photo check: the photo must show exactly one human face, large enough
// to know the person by. It runs in the browser with MediaPipe's face detector
// (Apache-2.0); the photo is not sent anywhere to be checked.
//
// The detector's runtime (vision_bundle.js and vision_wasm_internal.*) is
// copied here from @mediapipe/tasks-vision when the app is built (see
// frontend/vite.config.js); the model file is kept in this folder.
//
// The modules end in .js, not .mjs: Frappe Cloud serves .mjs as
// application/octet-stream with nosniff, and a browser refuses to run a module
// served with that type. Load this file from the URL hr/self_photo.py gives
// (face_check_url): its ?v= changes with the files, so a phone does not keep an
// old copy (/assets is cached for a year), and it is passed on to the files
// this module loads.
//
// Used by the employee app (self photo popup, photo change request) and by the
// public onboarding form, so the rule is the same everywhere.

const BASE = new URL("./", import.meta.url).href
const VERSION = new URL(import.meta.url).search
const asset = (name) => BASE + name + VERSION

// A detection counts as a face from this score up: on the whole photo, and
// (stricter, since a crop of a small photo gives the model little to go on) in a crop.
const MIN_SCORE = 0.6
const MIN_SCORE_IN_CROP = 0.75
// A crop is checked only when its shorter side has at least this many pixels.
const MIN_CROP_SIDE = 256
// The face must be at least this share of the photo's width.
const MIN_FACE_SHARE = 0.18
// Longest side of the photo that is checked and of the photo that is kept.
const CHECK_SIDE = 1280
const KEEP_SIDE = 800
// The crops checked besides the whole photo, as a share of its width and height.
const TILE_SHARES = [0.6, 0.4]

export const MESSAGES = {
	not_image: "This file is not a photo. Choose a JPG or PNG photo.",
	load_failed: "The face check could not start on this device. Update the browser, or use another phone.",
	unreadable: "The photo could not be read. Take it again, or choose another photo.",
	unsupported:
		"This phone's browser cannot run the face check. Update the phone's software (on an iPhone, iOS 16.4 or later) and the browser, or use another phone.",
	no_face: "No face found. Face the camera in good light and take the photo again.",
	many_faces: "{0} faces found. Only you should be in the photo.",
	too_small: "Your face is too small in the photo. Come closer to the camera.",
}

let detectorPromise = null

// The detector needs WebAssembly with SIMD (iOS 16.4+, Chrome 91+) and WebGL.
// Older phones, and an iPhone in Lockdown Mode (no WebAssembly), cannot run it.
// The SIMD probe is the one wasm-feature-detect uses.
const SIMD_PROBE = new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 10, 1, 8, 0, 65, 0, 253, 15, 253, 98, 11])

export function isSupported() {
	try {
		if (typeof WebAssembly !== "object" || !WebAssembly.validate(SIMD_PROBE)) return false
		const canvas = document.createElement("canvas")
		const gl = canvas.getContext("webgl2") || canvas.getContext("webgl")
		if (gl && gl.getExtension("WEBGL_lose_context")) gl.getExtension("WEBGL_lose_context").loseContext()
		return !!gl
	} catch (e) {
		return false
	}
}

function loadDetector() {
	if (!detectorPromise) {
		detectorPromise = (async () => {
			const vision = await import(asset("vision_bundle.js"))
			return vision.FaceDetector.createFromOptions(
				{
					wasmLoaderPath: asset("vision_wasm_internal.js"),
					wasmBinaryPath: asset("vision_wasm_internal.wasm"),
				},
				{
					baseOptions: { modelAssetPath: asset("blaze_face_short_range.tflite"), delegate: "CPU" },
					runningMode: "IMAGE",
					minDetectionConfidence: 0.5,
				}
			)
		})().catch((error) => {
			detectorPromise = null
			throw error
		})
	}
	return detectorPromise
}

// Start loading the detector early (for example when a popup opens), so the
// check is quick when the person picks a photo.
export function warmUp() {
	if (!isSupported()) return Promise.resolve(false)
	return loadDetector().then(
		() => true,
		() => false
	)
}

// Loads the photo into an <img>. It waits for the load event, not img.decode():
// Chrome's decode() refuses a large camera photo ("EncodingError: The source
// image cannot be decoded") once a few have been opened, though drawing it
// works. Call the returned done() as soon as the photo has been drawn, so the
// full-size picture does not stay in memory.
function loadImage(blob) {
	const url = URL.createObjectURL(blob)
	const img = new Image()
	const done = () => {
		img.onload = img.onerror = null
		img.removeAttribute("src")
		URL.revokeObjectURL(url)
	}
	return new Promise((resolve, reject) => {
		img.onload = () => resolve({ img, done })
		img.onerror = () => {
			done()
			reject(new Error("The photo could not be read"))
		}
		img.src = url
	})
}

// A canvas the browser could not draw the photo on stays transparent.
function isBlank(canvas) {
	const ctx = canvas.getContext("2d")
	const points = [
		[0.5, 0.5],
		[0.25, 0.25],
		[0.75, 0.75],
	]
	return points.every(([x, y]) => {
		const px = ctx.getImageData(Math.floor(canvas.width * x), Math.floor(canvas.height * y), 1, 1).data
		return px[3] === 0
	})
}

// iOS Safari caps the memory all canvases of a page may hold; a canvas holds
// its memory until it is collected. Each canvas here is emptied when done.
function release(canvas) {
	if (canvas) canvas.width = canvas.height = 0
}

// Draws the photo upright (browsers apply the camera's EXIF rotation when an
// <img> is drawn) at most `side` pixels on its longest side.
function drawScaled(img, side) {
	const scale = Math.min(1, side / Math.max(img.naturalWidth, img.naturalHeight))
	const canvas = document.createElement("canvas")
	canvas.width = Math.max(1, Math.round(img.naturalWidth * scale))
	canvas.height = Math.max(1, Math.round(img.naturalHeight * scale))
	canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height)
	return canvas
}

function score(d) {
	return (d.categories && d.categories[0] && d.categories[0].score) || 0
}

function overlap(a, b) {
	const x = Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x))
	const y = Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y))
	const inter = x * y
	return inter / Math.min(a.w * a.h, b.w * b.h)
}

// The short-range face model sees only faces that fill a good part of the
// frame. To catch a second, smaller face (someone behind the person), the
// photo is also checked in overlapping crops: four corners at 60% and a 3 x 3
// grid at 40% of the photo, each making the faces in it bigger to the model.
// A face cut by a crop's inner edge is ignored there (a whole view has it), and
// the same face found in several views is counted once.
function views(W, H) {
	const out = [{ x: 0, y: 0, w: W, h: H }]
	for (const share of TILE_SHARES) {
		const w = Math.round(W * share)
		const h = Math.round(H * share)
		if (Math.min(w, h) < MIN_CROP_SIDE) continue
		const steps = share > 0.5 ? [0, 1] : [0, 0.5, 1]
		for (const sx of steps) for (const sy of steps) out.push({ x: Math.round((W - w) * sx), y: Math.round((H - h) * sy), w, h })
	}
	return out
}

function cutByCrop(b, v, W, H) {
	const m = 0.02 * Math.max(v.w, v.h)
	return (
		(v.x > 0 && b.originX < m) ||
		(v.y > 0 && b.originY < m) ||
		(v.x + v.w < W && b.originX + b.width > v.w - m) ||
		(v.y + v.h < H && b.originY + b.height > v.h - m)
	)
}

function findFaces(detector, canvas) {
	const W = canvas.width
	const H = canvas.height
	const faces = []
	// one canvas for every crop, emptied at the end (see release)
	const crop = document.createElement("canvas")
	try {
		for (const v of views(W, H)) findInView(detector, canvas, crop, v, faces)
	} finally {
		release(crop)
	}
	return faces
}

// Adds the faces found in one view (the whole photo, or a crop of it drawn on
// the shared crop canvas) to `faces`, counting a face seen before only once.
function findInView(detector, canvas, crop, v, faces) {
	const W = canvas.width
	const H = canvas.height
	const inCrop = v.w !== W || v.h !== H
	let source = canvas
	if (inCrop) {
		source = crop
		if (crop.width !== v.w || crop.height !== v.h) {
			crop.width = v.w
			crop.height = v.h
		}
		const ctx = crop.getContext("2d")
		ctx.clearRect(0, 0, v.w, v.h)
		ctx.drawImage(canvas, v.x, v.y, v.w, v.h, 0, 0, v.w, v.h)
	}
	for (const d of detector.detect(source).detections || []) {
		if (score(d) < (inCrop ? MIN_SCORE_IN_CROP : MIN_SCORE) || !d.boundingBox) continue
		const b = d.boundingBox
		if (inCrop && cutByCrop(b, v, W, H)) continue
		const box = { x: v.x + b.originX, y: v.y + b.originY, w: b.width, h: b.height }
		const same = faces.find((f) => overlap(f, box) > 0.3)
		if (same) {
			if (box.w * box.h > same.w * same.h) Object.assign(same, box)
		} else {
			faces.push(box)
		}
	}
}

function toJpeg(canvas) {
	return new Promise((resolve) => canvas.toBlob((blob) => resolve(blob), "image/jpeg", 0.85))
}

function result(code, extra = {}) {
	return { ok: code === "ok", code, message: MESSAGES[code] || "", args: [], ...extra }
}

// Checks a photo (File or Blob). Resolves to
//   { ok, code, message, args, faces, photo }
// where `photo` is the upright JPEG to upload when ok, and `message` with
// `args` is the reason (English, to be passed through __()) when not.
export async function checkFace(file) {
	if (!file || !(file.type || "").startsWith("image/")) return result("not_image")

	if (!isSupported()) return result("unsupported")

	// The detector first: the full-size photo is opened only when it can be
	// drawn at once, not held while the runtime downloads.
	let detector
	try {
		detector = await loadDetector()
	} catch (e) {
		console.error("Face check could not load", e)
		return result("load_failed")
	}

	let loaded
	try {
		loaded = await loadImage(file)
	} catch (e) {
		return result("not_image")
	}

	// Draw what is checked and what is kept, then let the full-size photo go.
	let canvas
	let keep
	try {
		canvas = drawScaled(loaded.img, CHECK_SIDE)
		keep = drawScaled(loaded.img, KEEP_SIDE)
	} finally {
		loaded.done()
	}
	if (isBlank(canvas)) {
		release(canvas)
		release(keep)
		return result("unreadable")
	}

	let found
	let share
	try {
		found = findFaces(detector, canvas)
		share = found.length === 1 ? found[0].w / canvas.width : 0
	} finally {
		release(canvas)
	}

	try {
		if (!found.length) return result("no_face", { faces: 0 })
		if (found.length > 1) return result("many_faces", { faces: found.length, args: [found.length] })
		if (share < MIN_FACE_SHARE) return result("too_small", { faces: 1 })
		return result("ok", { faces: 1, photo: await toJpeg(keep) })
	} finally {
		release(keep)
	}
}

// Checks a photo already on the server (for example the employee's current
// photo), fetched with the person's own login.
export async function checkFaceAtUrl(url) {
	try {
		const response = await fetch(url, { credentials: "include" })
		if (!response.ok) return result("not_image")
		return checkFace(await response.blob())
	} catch (e) {
		return result("not_image")
	}
}
