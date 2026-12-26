<template>
	<ion-page>
		<ion-content class="ion-padding">
			<div class="flex h-screen w-screen flex-col justify-center bg-white">
				<Dialog
					:options="{
						title: __('Login Failed'),
						message: __('No active employee record belongs to this login. Sign in with the login HR gave you, or ask HR for access.'),
						size: 'lg',
						actions: [
							{
								label: __('Go to Login'),
								variant: 'solid',
								onClick: () => session.logout.submit(),
							},
						],
					}"
					v-model="showDialog"
					@close="
						() => {
							session.logout.submit()
							showDialog = false
						}
					"
				/>
			</div>
		</ion-content>
	</ion-page>
</template>

<script setup>
import { IonPage, IonContent } from "@ionic/vue"
import { inject, ref } from "vue"
import { Dialog } from "frappe-ui"

const session = inject("$session")
const showDialog = ref(true)
</script>
