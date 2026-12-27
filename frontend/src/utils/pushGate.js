// Where HR Settings makes notifications compulsory: what the app asks of this phone or browser
// before it opens.

/** iOS gives web apps notifications from 16.4, and only once they are on the Home Screen. */
function iosCanInstall(agent) {
	const [, major, minor] = agent.match(/OS (\d+)_(\d+)/) || agent.match(/Version\/(\d+)\.(\d+)/) || []
	return Number(major) > 16 || (Number(major) === 16 && Number(minor) >= 4)
}

/**
 *   null      open the app
 *   ask       not asked yet: a button that asks
 *   blocked   refused before; only the settings of the phone or browser undo it
 *   install   iPhone or iPad: add the app to the Home Screen first
 *
 * What can never have notifications opens too, or its user could not even mark attendance: an old
 * iPhone, a page without https, a site without push. HR sees them in the report Employees Without
 * App Notifications.
 *
 * @param {string|undefined} permission - Notification.permission; undefined where there is none
 */
export function pushGate({ loggedIn, siteHasPush, compulsory, secure, permission, platform, agent }) {
	if (!loggedIn || !siteHasPush || !compulsory || !secure || permission === "granted") return null
	if (permission === "default") return "ask"
	if (permission === "denied") return "blocked"
	return platform === "iphone-browser" && iosCanInstall(agent) ? "install" : null
}
