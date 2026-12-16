<script lang="ts">
	import { onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { captureVoice, voiceSetting } from '$lib/utils/voiceCapture';
	import Tooltip from '../../common/Tooltip.svelte';

	export let inputId: string;
	export let history: unknown;
	export let onRecording: (active: boolean) => void;
	export let shortcuts: boolean;
	export let attach: (file: File) => void;

	let recording = false;
	let controls: HTMLDivElement;
	let originalHistory = history;
	$: if (history !== originalHistory) {
		cancel();
		originalHistory = history;
	}
	let session: ReturnType<typeof captureVoice> | undefined;
	let hold: number | undefined;
	let seconds = 0;
	let peaks: number[] = [];
	const digits = (value: number) => String(Math.floor(value)).padStart(2, '0');

	function cancel() {
		clearTimeout(hold);
		hold = undefined;
		session?.close();
		session = undefined;
		if (recording) onRecording(false);
		recording = false;
	}

	function fail(error: unknown) {
		cancel();
		if (error instanceof DOMException && error.name === 'NotAllowedError') {
			toast.error('请允许网站访问麦克风');
		} else if (error instanceof DOMException && ['OverconstrainedError', 'NotFoundError'].includes(error.name)) {
			toast.error('找不到麦克风，请检查输入设备设置');
		} else {
			toast.error(`录音失败：${error instanceof Error ? error.message : error}`);
		}
	}

	function start() {
		if (session) return;
		seconds = 0;
		peaks = [];
		recording = true;
		onRecording(true);
		try {
			session = captureVoice((elapsed, peak) => {
				seconds = elapsed;
				peaks = [...peaks.slice(-35), peak];
			}, fail);
		} catch (error) {
			fail(error);
		}
	}

	function finish() {
		const file = session?.finish();
		cancel();
		if (file) attach(file);
	}

	function keydown(event: KeyboardEvent) {
		if (event.repeat || event.isComposing || event.defaultPrevented) return;
		const inEditor = event.target instanceof Node && document.getElementById(inputId)?.contains(event.target);
		const inControls = event.target instanceof Node && controls.contains(event.target);
		if (recording && event.key === 'Escape' && (inEditor || inControls || event.target === document.body)) {
			event.preventDefault();
			event.stopPropagation();
			cancel();
			return;
		}
		if (hold !== undefined && event.code !== 'AltRight') {
			// 组合键交还原处理器；已经开始采集时不允许 Alt+Enter 误发草稿。
			if (recording && inEditor && event.key === 'Enter') {
				event.preventDefault();
				event.stopPropagation();
				return;
			}
			cancel();
			return;
		}
		if (!inEditor || !shortcuts || recording || event.code !== 'AltRight' || event.key !== 'Alt' ||
			event.metaKey || event.shiftKey || event.ctrlKey || event.getModifierState('AltGraph') ||
			voiceSetting('audioRightAlt') !== 'true') return;
		hold = window.setTimeout(() => {
			if (document.activeElement === event.target) start();
			else cancel();
		}, 250);
	}

	function keyup(event: KeyboardEvent) {
		if (hold !== undefined && event.code === 'AltRight') finish();
	}

	onDestroy(cancel);
</script>

<svelte:window on:keydown|capture={keydown} on:keyup|capture={keyup} on:blur={() => hold !== undefined && cancel()} on:pagehide={cancel} />
<svelte:document on:visibilitychange={() => document.hidden && cancel()} />

<div bind:this={controls} class="flex shrink-0 items-center">
	<Tooltip content="录音并添加为附件">
		<button type="button" aria-label="开始录音" class="flex size-8 items-center justify-center rounded-full hover:bg-base-100 dark:hover:bg-base-700" on:click={start}>
			<svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
				<rect x="9" y="2" width="6" height="13" rx="3" />
				<path d="M5 11a7 7 0 0 0 14 0M12 18v4M9 22h6" />
			</svg>
		</button>
	</Tooltip>
	{#if recording}
		<div class="absolute inset-x-1 bottom-1 z-20 flex items-center gap-2 rounded-full bg-base-0 px-2 text-sm dark:bg-base-900">
			<button type="button" class="h-10 shrink-0 px-2" on:click={cancel}>取消</button>
			<span class="size-2 shrink-0 rounded-full bg-red-500"></span>
			<span class="shrink-0 tabular-nums">{seconds ? `${digits(seconds / 60)}:${digits(seconds % 60)}` : '准备中…'}</span>
			<div class="flex min-w-0 flex-1 items-center justify-end gap-1 overflow-hidden" aria-hidden="true">
				{#each peaks as peak}
					<span class="w-1 shrink-0 rounded-full bg-red-500" style:height={`${3 + Math.sqrt(peak) * 24}px`}></span>
				{/each}
			</div>
			<button type="button" aria-label="停止录音并添加附件" class="h-10 shrink-0 px-2 font-medium text-red-600 disabled:opacity-50 dark:text-red-400" disabled={!seconds} on:click={finish}>完成</button>
		</div>
	{/if}
</div>
