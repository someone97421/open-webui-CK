// See https://kit.svelte.dev/docs/types#app
// for information about these interfaces
declare global {
	const APP_VERSION: string;
	const APP_BUILD_HASH: string;
	const APP_BUILD_CHANNEL: 'main' | 'dev' | 'unknown';
	const APP_LICENSES: { name: string; version: string; license: string; url: string }[];

	namespace App {
		interface PageState {
			inbox?: boolean;
			inboxUserId?: string;
			tab?: string;
			settings?: boolean;
		}
		// interface Error {}
		// interface Locals {}
		// interface PageData {}
		// interface Platform {}
	}
}

export {};
