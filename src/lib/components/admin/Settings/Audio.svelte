<script lang="ts">
	import MediaEnhancement from './MediaEnhancement.svelte';

	export let dirty = false;
	let audioDirty = false;
	let videoDirty = false;
	$: dirty = audioDirty || videoDirty;
</script>

<div class="h-full space-y-6 overflow-y-auto scrollbar-hover">
	<MediaEnhancement kind="audio" bind:dirty={audioDirty} />
	<MediaEnhancement kind="video" bind:dirty={videoDirty} />
</div>
