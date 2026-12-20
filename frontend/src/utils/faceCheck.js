// Loads the shared one-face photo check (indian_hrms_compliance/public/face/face_check.js).
// It is served by the site, not bundled, so the employee app and the onboarding
// forms run the same check. The server gives its URL: the ?v= in it changes with
// the files, so the phone does not keep an old copy (hr/self_photo.py).
const FACE_CHECK_URL_METHOD = "/api/method/indian_hrms_compliance.hr.self_photo.get_face_check_url"

let loading = null

async function faceCheckUrl() {
	const response = await fetch(FACE_CHECK_URL_METHOD, { headers: { Accept: "application/json" } })
	if (!response.ok) throw new Error(`Face check URL: HTTP ${response.status}`)
	return (await response.json()).message
}

export function loadFaceCheck() {
	if (!loading) {
		loading = faceCheckUrl()
			.then((url) => import(/* @vite-ignore */ url))
			.catch((error) => {
				loading = null
				throw error
			})
	}
	return loading
}

export function blobToBase64(blob) {
	return new Promise((resolve, reject) => {
		const reader = new FileReader()
		reader.onload = () => resolve(String(reader.result).split(",")[1])
		reader.onerror = () => reject(reader.error)
		reader.readAsDataURL(blob)
	})
}
