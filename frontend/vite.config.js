import { defineConfig } from "vite"
import vue from "@vitejs/plugin-vue"
import { VitePWA } from "vite-plugin-pwa"
import frappeui from "frappe-ui/vite"

import path from "path"
import fs from "fs"

export default defineConfig({
	server: {
		port: 8080,
		proxy: getProxyOptions(),
		allowedHosts: true,
	},
	plugins: [
		copyFaceRuntime(),
		vue(),
		frappeui(),
		VitePWA({
			registerType: "autoUpdate",
			strategies: "injectManifest",
			injectRegister: null,
			devOptions: {
				enabled: true,
			},
			manifest: {
				display: "standalone",
				name: "Indian HRMS & Compliance",
				short_name: "Indian HRMS",
				start_url: "/indian_hrms_compliance",
				description: "Everyday HR & Payroll operations at your fingertips",
				theme_color: "#ffffff",
				background_color: "#FFF7EE",
				icons: [
					{
						src: "/assets/indian_hrms_compliance/manifest/manifest-icon-192.maskable.png",
						sizes: "192x192",
						type: "image/png",
						purpose: "any",
					},
					{
						src: "/assets/indian_hrms_compliance/manifest/manifest-icon-192.maskable.png",
						sizes: "192x192",
						type: "image/png",
						purpose: "maskable",
					},
					{
						src: "/assets/indian_hrms_compliance/manifest/manifest-icon-512.maskable.png",
						sizes: "512x512",
						type: "image/png",
						purpose: "any",
					},
					{
						src: "/assets/indian_hrms_compliance/manifest/manifest-icon-512.maskable.png",
						sizes: "512x512",
						type: "image/png",
						purpose: "maskable",
					},
				],
			},
		}),
	],
	resolve: {
		alias: {
			"@": path.resolve(__dirname, "src"),
		},
	},
	build: {
		outDir: "../indian_hrms_compliance/public/frontend",
		emptyOutDir: true,
		target: "es2015",
		commonjsOptions: {
			include: [/tailwind.config.js/, /node_modules/],
		},
		sourcemap: true,
		rollupOptions: {
			output: {
				manualChunks: {
					"frappe-ui": ["frappe-ui"],
				},
			},
		},
	},
	optimizeDeps: {
		include: [
			"frappe-ui > feather-icons",
			"showdown",
			"tailwind.config.js",
			"engine.io-client",
		],
	},
})

// The face detector used by the self photo check (public/face/face_check.js)
// is served from the app's public folder, so the employee app and the public
// onboarding form load the same files. They come from @mediapipe/tasks-vision
// and are copied there on every build (they are not kept in git). The module is
// renamed to .js: Frappe Cloud serves .mjs with a type browsers refuse to run.
function copyFaceRuntime() {
	const from = path.resolve(__dirname, "node_modules/@mediapipe/tasks-vision")
	const to = path.resolve(__dirname, "../indian_hrms_compliance/public/face")
	const files = [
		["vision_bundle.mjs", "vision_bundle.js"],
		["wasm/vision_wasm_internal.js", "vision_wasm_internal.js"],
		["wasm/vision_wasm_internal.wasm", "vision_wasm_internal.wasm"],
	]
	return {
		name: "copy-face-runtime",
		buildStart() {
			fs.mkdirSync(to, { recursive: true })
			for (const [src, dest] of files) fs.copyFileSync(path.join(from, src), path.join(to, dest))
		},
	}
}

function getProxyOptions() {
	const config = getCommonSiteConfig()
	const webserver_port = config ? config.webserver_port : 8000
	if (!config) {
		console.log("No common_site_config.json found, using default port 8000")
	}
	return {
		"^/(app|login|api|assets|files|private)": {
			target: `http://127.0.0.1:${webserver_port}`,
			ws: true,
			router: function (req) {
				const site_name = req.headers.host.split(":")[0]
				console.log(`Proxying ${req.url} to ${site_name}:${webserver_port}`)
				return `http://${site_name}:${webserver_port}`
			},
		},
	}
}

function getCommonSiteConfig() {
	let currentDir = path.resolve(".")
	// traverse up till we find frappe-bench with sites directory
	while (currentDir !== "/") {
		if (
			fs.existsSync(path.join(currentDir, "sites")) &&
			fs.existsSync(path.join(currentDir, "apps"))
		) {
			let configPath = path.join(currentDir, "sites", "common_site_config.json")
			if (fs.existsSync(configPath)) {
				return JSON.parse(fs.readFileSync(configPath))
			}
			return null
		}
		currentDir = path.resolve(currentDir, "..")
	}
	return null
}
