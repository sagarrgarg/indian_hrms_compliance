<template>
	<ion-app>
		<ion-router-outlet id="main-content" />
		<Toasts />
		<SelfPhotoGate />
		<PushGate />

		<InstallPrompt />
	</ion-app>
</template>

<script setup>
import { onMounted } from "vue"
import { IonApp, IonRouterOutlet } from "@ionic/vue"

import { Toasts } from "frappe-ui"

import InstallPrompt from "@/components/InstallPrompt.vue"
import PushGate from "@/components/PushGate.vue"
import SelfPhotoGate from "@/components/SelfPhotoGate.vue"
import { showNotification } from "@/utils/pushNotifications"

onMounted(() => {
	window?.frappePushNotification?.onMessage((payload) => {
		showNotification(payload)
	})
})
</script>
