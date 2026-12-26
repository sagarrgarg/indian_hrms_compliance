import { onBeforeUnmount, onMounted } from "vue"

// A change of a document reaches every open app of the company at once, and a job of the server
// changes hundreds in a row. The answer to all of them is one reload a few seconds later, not at
// the same moment on every phone.
const SOON = 2000 // ms
const watching = new Map() // doctype: how many screens listen

/**
 * Calls back when documents of these doctypes changed, as long as the screen exists. Use it in
 * setup. `isMine(data)` leaves out changes of no interest: { doctype, name }.
 */
export function useListUpdate(socket, doctypes, callback, isMine = () => true) {
	const names = [].concat(doctypes)
	let timer = null

	function soon() {
		if (timer) return
		timer = setTimeout(() => {
			timer = null
			callback()
		}, SOON + Math.random() * SOON)
	}

	function onListUpdate(data) {
		if (names.includes(data?.doctype) && isMine(data)) soon()
	}

	// the phone slept or was offline: the server does not know this connection yet, and what
	// happened meanwhile was not heard
	function onReconnect() {
		names.forEach((name) => socket.emit("doctype_subscribe", name))
		soon()
	}

	onMounted(() => {
		names.forEach((name) => {
			const listeners = watching.get(name) || 0
			if (!listeners) socket.emit("doctype_subscribe", name)
			watching.set(name, listeners + 1)
		})
		socket.on("list_update", onListUpdate)
		socket.io.on("reconnect", onReconnect)
	})

	onBeforeUnmount(() => {
		clearTimeout(timer)
		socket.off("list_update", onListUpdate)
		socket.io.off("reconnect", onReconnect)
		names.forEach((name) => {
			const others = watching.get(name) - 1
			if (!others) socket.emit("doctype_unsubscribe", name)
			watching.set(name, others)
		})
	})
}
