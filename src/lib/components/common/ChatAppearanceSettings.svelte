<script lang="ts">
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { uploadFile } from '$lib/apis/files';
	import { getAccessToken } from '$lib/stores/session';
	import {
		darkAppearance, defaultChatAppearance, defaultChatStyle, type ChatAppearance
	} from '$lib/utils/chatAppearance';
	import ChevronDown from '../icons/ChevronDown.svelte';
	import Photo from '../icons/Photo.svelte';
	import ArrowUpTray from '../icons/ArrowUpTray.svelte';
	import ChatWallpaper from './ChatWallpaper.svelte';
	import Switch from './Switch.svelte';

	type Patch = { backgroundImageUrl?: string | null; chatAppearance?: ChatAppearance | null };
	export let imageUrl: string | null;
	export let appearance: ChatAppearance | null;
	export let saveSettings: (patch: Patch) => Promise<void>;

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const formats = ['image/gif', 'image/png', 'image/webp', 'image/jpeg'];
	// 仅在预览中使用，保留固有尺寸以便区分平铺、裁切和拉伸。
	const sample = 'data:image/svg+xml,' + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120" viewBox="0 0 240 120" preserveAspectRatio="none">
		<path fill="#9cc9e8" d="M0 0h240v120H0z"/>
		<circle fill="#ffe1a3" cx="161" cy="48" r="18"/>
		<path fill="#6588ad" d="M0 85 77 32 158 85 216 44 240 63V120H0z"/>
		<path fill="#295269" d="M0 59Q90 135 240 67V120H0z"/>
	</svg>`);
	const sliders = [
		{ key: 'visibility', label: '背景可见度', max: 100, unit: '%' },
		{ key: 'blur', label: '背景模糊', max: 30, unit: 'px' },
		{ key: 'brightness', label: '背景亮度', max: 200, unit: '%' },
		{ key: 'bubbleOpacity', label: '气泡不透明度', max: 100, unit: '%' }
	] as const;
	const switches = [
		{ key: 'sidebar', label: '背景延伸至侧栏' },
		{ key: 'glass', label: '输入框毛玻璃' }
	] as const;
	const wallpaperSwitches = [
		{ key: 'enabled', label: '启用个人背景' },
		{ key: 'separateDark', label: '深色独立背景' },
		{ key: 'override', label: '强制使用个人背景' }
	] as const;
	const fits = [
		['cover', '铺满裁切'], ['contain', '完整显示'], ['stretch', '拉伸'], ['tile', '平铺']
	] as const;
	const positions = [
		['center', '居中'], ['top', '靠上'], ['bottom', '靠下'], ['left', '靠左'], ['right', '靠右']
	] as const;

	let open = false;
	let previewDark: boolean | null = null;
	let picker: HTMLInputElement;
	let uploading = false;
	let saving = false;
	let failed = false;
	let pending: Patch | null = null;
	let lightUrl = imageUrl;
	let draft = defaultChatAppearance;
	let sliding: Partial<ChatAppearance> = {};
	let adjustingByKey = false;

	$: dark = previewDark ?? $darkAppearance;

	// 保存期间父级可能回传上一次请求的结果，不能覆盖正在编辑的草稿。
	$: if (!saving) {
		lightUrl = imageUrl;
		draft = { ...defaultChatAppearance, ...appearance };
	}
	$: preview = { ...draft, ...sliding };
	$: darkTarget = dark && draft.separateDark;
	$: target = draft.separateDark ? (dark ? '深色' : '浅色') : '通用';
	$: url = darkTarget ? draft.darkImageUrl : lightUrl;
	$: previewUrl = preview.enabled && url ? url : sample;

	// 串行合并待保存的改动；仅替换、移除通用图或重置时提交图片字段。
	async function save(patch: Patch) {
		if (patch.backgroundImageUrl !== undefined) lightUrl = patch.backgroundImageUrl;
		if (patch.chatAppearance) patch.chatAppearance.hasLightImage = !!lightUrl;
		draft = patch.chatAppearance ?? defaultChatAppearance;
		pending = { ...pending, ...patch };
		failed = false;
		if (saving) return;
		saving = true;
		while (pending) {
			const next = pending;
			pending = null;
			try {
				await saveSettings(next);
			} catch {
				// 父级已提示错误；队列清空后从实际返回的个人设置恢复。
				failed = true;
			}
		}
		saving = false;
	}

	function update(changes: Partial<ChatAppearance>) {
		return save({ chatAppearance: { ...draft, ...changes } });
	}

	function finishSlide() {
		adjustingByKey = false;
		if (Object.keys(sliding).length) {
			update(sliding);
			sliding = {};
		}
	}

	function setImage(value: string | null, forDark: boolean) {
		const enabled = value ? true : draft.enabled;
		if (forDark) return update({ enabled, darkImageUrl: value });
		return save({ backgroundImageUrl: value, chatAppearance: { ...draft, enabled } });
	}

	async function upload() {
		const file = picker.files?.[0];
		picker.value = '';
		if (!file) return;
		if (!formats.includes(file.type)) {
			toast.error('请选择 GIF、PNG、WebP 或 JPEG 图片');
			return;
		}
		const forDark = darkTarget;
		uploading = true;
		try {
			const uploaded = await uploadFile(getAccessToken(), file, null, false, false);
			if (!uploaded?.id) throw new Error('未获取到文件 ID');
			await setImage(`/api/v1/files/${uploaded.id}/content`, forDark);
		} catch (error) {
			toast.error(`背景图片上传失败：${error instanceof Error ? error.message : error}`);
		} finally {
			uploading = false;
		}
	}
</script>

<div data-settings-collapsible class="min-w-0 text-xs text-gray-600 dark:text-gray-400">
	<button
		id="chat-background-label-control"
		type="button"
		class="flex w-full items-center justify-between gap-2 rounded-lg py-1 text-start hover:text-gray-900 dark:hover:text-white"
		aria-expanded={open}
		on:click={() => {
			open = !open;
			previewDark = null;
		}}
	>
		<span class="flex items-center gap-2">
			<Photo className="size-4 shrink-0" />
			<span id="chat-background-label">界面个性化</span>
		</span>
		<span class="flex shrink-0 items-center gap-1.5">
			<span aria-live="polite">{uploading ? '上传中…' : saving ? '保存中…' : failed ? '保存失败' : '通用样式与聊天背景'}</span>
			<ChevronDown className="size-3.5 motion-safe:transition-transform {open ? 'rotate-180' : ''}" />
		</span>
	</button>

	{#if open}
		<div class="mt-2 space-y-3 rounded-2xl border border-gray-200 p-3 dark:border-gray-800">
			<div class="row flex-wrap">
				<span class="font-medium text-gray-900 dark:text-white" title="图片样式适用于项目、模型、站点和个人背景">通用界面样式</span>
				<div class="flex rounded-lg bg-gray-100 p-0.5 dark:bg-gray-850">
					{#each [false, true] as isDark}
						<button
							type="button"
							aria-pressed={dark === isDark}
							class="rounded-md px-3 py-1 hover:text-gray-900 disabled:opacity-60 dark:hover:text-white {dark === isDark ? 'bg-white text-gray-900 shadow-sm dark:bg-gray-700 dark:text-white' : ''}"
							disabled={uploading}
							on:click={() => (previewDark = isDark)}>{isDark ? '深色' : '浅色'}</button>
					{/each}
				</div>
			</div>

			<div
				class="preview relative isolate flex overflow-hidden rounded-xl border border-gray-500/20"
				class:night={dark}
				aria-hidden="true"
			>
				<ChatWallpaper url={previewUrl} appearance={preview} />
				<div class="relative w-1/5 space-y-2 border-e border-gray-500/15 p-2.5" style:background={preview.sidebar ? 'transparent' : 'var(--panel)'}>
					<div class="mb-4 size-3 rounded-full bg-current opacity-60"></div>
					{#each ['80%', '100%', '60%'] as width}
						<div class="h-1 rounded-full bg-current opacity-25" style:width></div>
					{/each}
				</div>
				<div class="relative flex min-w-0 flex-1 flex-col gap-2 p-3">
					<div class="self-end rounded-xl rounded-tr-sm px-3 py-1.5" style:background="color-mix(in srgb, var(--bubble) {preview.bubbleOpacity}%, transparent)">你好！</div>
					<div class="flex items-center gap-2">
						<div class="size-4 shrink-0 rounded-full bg-current opacity-70"></div>
						<span>{previewUrl === sample ? '示例背景 · 仅预览' : '今天聊点什么？'}</span>
					</div>
					<div class="row mt-2 rounded-full border border-gray-500/20 px-2.5 py-1.5" class:glass={preview.glass} style:background={preview.glass ? 'color-mix(in srgb, var(--surface) 55%, transparent)' : 'var(--surface)'}>
						<span class="opacity-60">输入消息…</span>
						<span class="grid size-4 place-items-center rounded-full bg-current"><span style:color="var(--surface)">↑</span></span>
					</div>
				</div>
			</div>

			<div class="pairs">
				{#each sliders as { key, label, max, unit }}
					<label class="min-w-0">
						<span class="row"><span>{label}</span><span class="tabular-nums">{preview[key]}{unit}</span></span>
						<input
							class="focus-ring mt-1 block h-4 w-full min-w-0 cursor-pointer"
							type="range" min="0" {max} value={preview[key]}
							aria-label={label} aria-valuetext={`${preview[key]}${unit}`}
							on:input={(e) => {
								const value = e.currentTarget.valueAsNumber;
								sliding = value === draft[key] ? {} : { [key]: value };
							}}
							on:keydown={(e) => {
								adjustingByKey = /^(Arrow|Page|Home|End)/.test(e.key);
							}}
							on:keyup={finishSlide}
							on:blur={finishSlide}
							on:change={() => { if (!adjustingByKey) finishSlide(); }}
						/>
					</label>
				{/each}
				<label class="row">
					<span class="shrink-0">显示方式</span>
					<select value={draft.fit} on:change={(e) => update({ fit: fits[e.currentTarget.selectedIndex][0] })}>
						{#each fits as [value, label]}<option {value}>{label}</option>{/each}
					</select>
				</label>
				<label class="row">
					<span class="shrink-0">图片位置</span>
					<select value={draft.position} on:change={(e) => update({ position: positions[e.currentTarget.selectedIndex][0] })}>
						{#each positions as [value, label]}<option {value}>{label}</option>{/each}
					</select>
				</label>
				{#each switches as { key, label }}
					<div class="row">
						<label for="chat-wallpaper-{key}" class="cursor-pointer">{label}</label>
						<Switch id="chat-wallpaper-{key}" ariaLabel={label} state={draft[key]} on:change={(e) => update({ [key]: e.detail })} />
					</div>
				{/each}
			</div>
			<div class="flex justify-end">
				<button type="button" class="hover:text-gray-900 dark:hover:text-white" title="仅还原通用样式，保留个人图片及其设置" on:click={() => update(defaultChatStyle)}>还原通用样式</button>
			</div>

			<div class="row flex-wrap border-t border-gray-200 pt-3 dark:border-gray-800">
				<span class="font-medium text-gray-900 dark:text-white">{$i18n.t('settings.personal.interface.chatBackgroundImage.label')}</span>
				<div class="flex flex-wrap items-center gap-2">
					<input bind:this={picker} type="file" hidden accept={formats.join(',')} on:change={upload} />
					{#if url}
						<button type="button" class="rounded-md p-1 hover:text-red-600 disabled:opacity-50" disabled={uploading} on:click={() => setImage(null, darkTarget)}>移除{target}图</button>
					{/if}
					<button
						type="button"
						class="flex items-center gap-1.5 rounded-lg bg-gray-900 px-3 py-1.5 text-white hover:bg-gray-700 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
						disabled={uploading}
						title="GIF、PNG、WebP 或 JPEG"
						on:click={() => picker.click()}
					>
						<ArrowUpTray className="size-3.5" />
						{uploading ? '上传中…' : `${url ? '替换' : '上传'}${target}图`}
					</button>
				</div>
			</div>
			<div class="pairs">
				{#each wallpaperSwitches as { key, label }}
					<div class="row">
						<label for="chat-wallpaper-{key}" class="cursor-pointer">{label}</label>
						<Switch id="chat-wallpaper-{key}" ariaLabel={label} disabled={uploading} state={draft[key]} on:change={(e) => update({ [key]: e.detail })} />
					</div>
				{/each}
				<button
					type="button"
					class="justify-self-end rounded-md hover:text-gray-900 disabled:opacity-50 dark:hover:text-white"
					title="清除浅色和深色个人背景及全部个性化参数"
					disabled={uploading}
					on:click={() => save({ backgroundImageUrl: null, chatAppearance: null })}
				>恢复全部默认</button>
			</div>
		</div>
	{/if}
</div>

<style>
	.pairs {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(min(100%, max(10rem, 50% - 0.625rem)), 1fr));
		gap: 0.75rem 1.25rem;
	}
	.row {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 0.5rem;
	}
	select {
		min-width: 0;
		border-radius: 0.5rem;
		padding: 0.375rem;
		background: color-mix(in srgb, currentColor 8%, transparent);
	}
	.preview {
		--surface: #fff;
		--panel: #f9fafb;
		--bubble: #e5e7eb;
		background: var(--surface);
		color: #171717;
	}
	.night {
		--surface: #171717;
		--panel: #101010;
		--bubble: #404040;
		color: #fafafa;
	}
	.glass {
		backdrop-filter: blur(12px);
	}
</style>
