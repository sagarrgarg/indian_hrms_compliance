export const showNotification = (payload) => {
	const registration = window.frappePushNotification.serviceWorkerRegistration
	if (!registration) return

	const notificationTitle = payload?.data?.title
	const notificationOptions = {
		body: payload?.data?.body || "",
		data: { url: payload?.data?.click_action }, // opened by sw.js
	}
	if (payload?.data?.notification_icon) {
		notificationOptions["icon"] = payload.data.notification_icon
	}

	registration.showNotification(notificationTitle, notificationOptions)
}
