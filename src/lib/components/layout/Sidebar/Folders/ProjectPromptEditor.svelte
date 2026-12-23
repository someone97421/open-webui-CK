<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { updateFolderById } from '$lib/apis/folders';
	import { selectedFolder } from '$lib/stores';
	import { loadFolderDetails, updateFolderDetails } from '$lib/stores/folderStates';
	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';

	export let folderId: string;
	export let onClose: () => void;
	let original: string | undefined;
	let draft = '';
	let name = '';
	let loadError = '';
	let saving = false;

	const load = async () => {
		loadError = '';
		try {
			const folder = await loadFolderDetails(getAccessToken(), folderId, true);
			if (!folder) throw new Error('无法读取项目');
			name = folder.name;
			original = draft = folder.data?.system_prompt ?? '';
		} catch (error) {
			loadError = String(error);
		}
	};
	onMount(load);

	const save = async () => {
		if (saving || original === undefined || draft === original) return;
		saving = true;
		try {
			const updated = await updateFolderById(getAccessToken(), folderId, { data: { system_prompt: draft } });
			if (!updated) throw new Error('未能保存项目系统提示词');
			updateFolderDetails(folderId, updated);
			if ($selectedFolder?.id === folderId) selectedFolder.set({ ...$selectedFolder, ...updated });
			toast.success('项目系统提示词已保存');
			onClose();
		} catch (error) {
			toast.error(String(error));
		} finally {
			saving = false;
		}
	};
</script>

<Modal size="sm" ariaLabel="项目系统提示词" onRequestClose={() => { if (!saving) onClose(); }}>
	<form class="space-y-4 p-5" on:submit|preventDefault={save}>
		<header class="min-w-0">
			<h2 class="text-base font-medium">项目系统提示词</h2>
			{#if name}<div class="truncate text-xs text-base-500" title={name}>{name}</div>{/if}
		</header>
		{#if loadError}
			<button type="button" class="text-sm underline" title={loadError} on:click={load}>加载失败，重试</button>
		{:else if original === undefined}
			<div role="status" class="flex items-center gap-2 text-xs text-base-500"><Spinner className="size-3.5" />正在读取提示词…</div>
		{:else}
			<textarea aria-label="项目系统提示词" rows="7" bind:value={draft} disabled={saving}
				placeholder="输入项目系统提示词，留空可清除"
				class="block max-h-[50dvh] min-h-20 w-full resize-y rounded-xl border border-base-200 bg-transparent p-3 text-sm focus-visible:outline-2 dark:border-base-700"></textarea>
		{/if}
		<div class="flex justify-end gap-2 text-xs">
			<button type="button" class="rounded-lg px-3 py-1.5 hover:bg-base-100 disabled:opacity-50 dark:hover:bg-base-800" disabled={saving} on:click={onClose}>取消</button>
			<button type="submit" class="flex items-center gap-1.5 rounded-lg bg-base-900 px-3 py-1.5 text-white disabled:opacity-40 dark:bg-base-100 dark:text-base-900"
				disabled={saving || original === undefined || draft === original}>
				{#if saving}<Spinner className="size-3" />{/if}保存
			</button>
		</div>
	</form>
</Modal>
