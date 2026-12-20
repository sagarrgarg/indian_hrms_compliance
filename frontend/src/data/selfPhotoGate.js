import { ref } from "vue"

// True while the self photo popup (components/SelfPhotoGate.vue) is open. Other
// prompts, such as the install banner, wait for it: on a small iPhone the
// banner sat over the popup's Take Photo and Upload Photo buttons.
export const selfPhotoGateOpen = ref(false)
