// Loads the shared one-face photo check (indian_hrms_compliance/public/face/face_check.mjs).
// It is served by the site, not bundled, so the employee app and the public
// onboarding form run the same check.
const FACE_CHECK_URL = "/assets/indian_hrms_compliance/face/face_check.mjs"

let loading = null

export function loadFaceCheck() {
	if (!loading) {
		loading = import(/* @vite-ignore */ FACE_CHECK_URL).catch((error) => {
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
