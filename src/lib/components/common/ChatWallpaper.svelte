<script lang="ts">
	import type { ChatAppearance } from '$lib/utils/chatAppearance';
	import { WEBUI_BASE_URL } from '$lib/constants';

	export let url: string;
	export let appearance: ChatAppearance;

	const sizes = { cover: 'cover', contain: 'contain', stretch: '100% 100%', tile: 'auto' };
	$: source = url.startsWith('/api/v1/files/') ? `${WEBUI_BASE_URL}${url}` : url;
</script>

<div class="pointer-events-none absolute inset-0 overflow-hidden" aria-hidden="true">
	<div
		class="absolute inset-0"
		style:background-image={`url(${JSON.stringify(source)})`}
		style:background-size={sizes[appearance.fit]}
		style:background-repeat={appearance.fit === 'tile' ? 'repeat' : 'no-repeat'}
		style:background-position={appearance.position}
		style:opacity={appearance.visibility / 100}
		style:filter={appearance.blur || appearance.brightness !== 100
			? `blur(${appearance.blur}px) brightness(${appearance.brightness}%)`
			: 'none'}
	></div>
</div>
