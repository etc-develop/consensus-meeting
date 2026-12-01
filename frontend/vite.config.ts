import { defineConfig, loadEnv, lazyPlugins } from 'vite-plus';
import vue from '@vitejs/plugin-vue';
import tailwindcss from '@tailwindcss/vite';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ignoreFiles = [
	'dist/**',
	'public/**',
	'src/legacy/**',
	'resources/js/components/widgets/pdf/**',
	'resources/mdi/**',
	'vendor/**',
	'storage/**',
	'bootstrap/cache/**',
	'lang/**',
	'database/**',
	'.github/**',
	'*.json',
	'*.yml',
	'*.yaml',
	'*.md',
	'env.d.ts',
	'jsconfig.json',
];
export default defineConfig(({ mode }) => {
	const rootEnv = loadEnv(mode, path.resolve(__dirname, '..'), '');
	const apiTarget = rootEnv.VITE_API_BASE_URL || 'http://localhost:3000';
	const frontendPort = Number(rootEnv.FRONTEND_PORT || '5180');

	return {
		fmt: {
			printWidth: 80,
			tabWidth: 4,
			useTabs: true,
			semi: true,
			singleQuote: true,
			quoteProps: 'as-needed',
			trailingComma: 'all',
			bracketSpacing: true,
			arrowParens: 'always',
			endOfLine: 'lf',
			vueIndentScriptAndStyle: true,
			ignorePatterns: ignoreFiles,
		},
		lint: {
			jsPlugins: [
				{ name: 'vite-plus', specifier: 'vite-plus/oxlint-plugin' },
			],
			rules: { 'vite-plus/prefer-vite-plus-imports': 'error' },
			options: { typeAware: true, typeCheck: true },
			ignorePatterns: ignoreFiles,
		},
		plugins: lazyPlugins(() => [vue(), tailwindcss()]),
		server: {
			host: true,
			port: frontendPort,
			strictPort: true,
			proxy: {
				'/api': {
					target: apiTarget,
					changeOrigin: true,
					// SSE 長篇串流回答可能持續數分鐘，關閉代理逾時避免回答中途被切斷
					timeout: 0,
					proxyTimeout: 0,
					configure: (proxy) => {
						proxy.on('proxyRes', (proxyRes) => {
							if (
								String(
									proxyRes.headers['content-type'] ?? '',
								).includes('text/event-stream')
							) {
								proxyRes.headers['cache-control'] =
									'no-cache, no-transform';
								proxyRes.headers['x-accel-buffering'] = 'no';
							}
						});
					},
				},
			},
		},
	};
});
