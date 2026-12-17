<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { copyToClipboard } from '$lib/utils';
	import type { MediaKind } from '$lib/utils/audioEnhancement';
	import XMark from '$lib/components/icons/XMark.svelte';
	import Modal from './Modal.svelte';

	export let show: boolean;
	export let kind: MediaKind;
	export let name: string;
	export let src: string | null;
	export let text: string;
	export let openOriginal: () => void;

	let failed = false;
	const copy = async () => {
		if (await copyToClipboard(text)) toast.success('已复制');
		else toast.error('复制失败');
	};
</script>

<Modal bind:show ariaLabel={kind === 'audio' ? '音频理解' : '视频理解'}>
	<div class="flex max-h-[85dvh] flex-col gap-4 p-5 text-start text-sm">
		<div class="flex items-center gap-3">
			<h2 class="min-w-0 flex-1 truncate font-medium">{name}</h2>
			{#if src}
				<a class="text-xs hover:underline" href={src} download={name}>下载</a>
			{/if}
			<button type="button" class="text-xs hover:underline" on:click={openOriginal}>打开原文件</button>
			<button type="button" aria-label="关闭" on:click={() => (show = false)}>
				<XMark className="size-5" />
			</button>
		</div>
		{#if src && !failed}
			{#if kind === 'video'}
				<!-- svelte-ignore a11y_media_has_caption -->
				<video {src} class="w-full max-h-[40dvh] shrink-0 rounded-lg" controls playsinline on:error={() => (failed = true)}></video>
			{:else}
				<audio {src} class="w-full shrink-0" controls playsinline on:error={() => (failed = true)}></audio>
			{/if}
		{:else}
			<div class="text-xs text-base-500">{kind === 'audio' ? '原声' : '视频'}暂时无法播放</div>
		{/if}
		<div class="flex items-center justify-between">
			<h3 class="font-medium">理解结果</h3>
			<button type="button" class="text-xs hover:underline" on:click={copy}>复制</button>
		</div>
		<div class="overflow-y-auto whitespace-pre-wrap break-words leading-relaxed select-text">{text}</div>
	</div>
</Modal>
