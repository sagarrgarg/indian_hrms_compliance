import { clear } from "idb-keyval"

/** Resources with a cache key keep their last answer on the phone. The next person to log in, or
 * the other employer of the same person, must not see it. */
export async function forgetCachedData() {
	try {
		await clear()
	} catch (error) {
		console.warn("Could not clear the cached data", error)
	}
}
