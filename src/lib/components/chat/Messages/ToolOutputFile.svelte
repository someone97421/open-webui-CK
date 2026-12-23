<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import { resolveMachineTarget } from '$lib/apis/machines';
	// Keep keys in nested template expressions visible to i18next-parser.
	// $i18n.t("Terminal unavailable");
	// $i18n.t("No preview available");
	// $i18n.t("Expired");
	// $i18n.t("Original file has been deleted or moved.");
	// $i18n.t("Preview is not supported for this file type. Click download to view.");

	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		selectedMachineId,
		showTabs,
		showFileNavPath,
		machines
	} from '$lib/stores';
	import {
		checkFileExists,
		downloadFileBlobResult,
		downloadFilePreviewResult,
		readFileResult
	} from '$lib/apis/machines';
	import { getFileContentResultById, getFileResultById } from '$lib/apis/files';
	import FilePreview from '$lib/components/chat/FileNav/FilePreview.svelte';
	import Icon from '$lib/components/chat/FileNav/Icon.svelte';
	import { fileIconName } from '$lib/components/chat/FileNav/fileIcon';
	import { normalizeDocumentTargetPage } from '$lib/utils/documentPreview';
	export let item: any;
	export let chatId = '';
	export let localBlob: Blob | null = null;
	export let attachment = false;
	export let modelId: string | null = null;

	const i18n = getContext<Writable<i18nType>>('i18n');

	let expanded = true;
	let loading = false;
	let loadedKey = '';
	let error = '';
	let expired = false;
	let unsupported = false;
	let objectUrls: string[] = [];
	let destroyed = false;
	let previewGeneration = 0;
	let observedPreviewKey = '';
	let expansionKey = '';
	let fileImageUrl: string | null = null;
	let fileVideoUrl: string | null = null;
	let fileAudioUrl: string | null = null;
	let filePdfData: ArrayBuffer | null = null;
	let fileSqliteData: ArrayBuffer | null = null;
	let fileModelData: ArrayBuffer | null = null;
	let fileDocxData: ArrayBuffer | null = null;
	let fileContent: string | null = null;
	let fileOfficeSlides: string[] | null = null;
	let currentSlide = 0;
	let selectedExcelSheet = '';
	let excelWorkbook: import('xlsx').WorkBook | null = null;

	const IMAGE_EXTS = new Set(['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'ico', 'avif']);
	const VIDEO_EXTS = new Set(['mp4', 'webm', 'mov', 'ogv', 'avi', 'mkv']);
	const AUDIO_EXTS = new Set(['mp3', 'wav', 'ogg', 'oga', 'flac', 'm4a', 'aac', 'wma', 'opus']);
	const SQLITE_EXTS = new Set(['db', 'sqlite', 'sqlite3', 'db3']);
	const OFFICE_EXTS = new Set(['doc', 'docx', 'xlsx', 'xls', 'ppt', 'pptx']);
	const TEXT_EXT_RE =
		/\.(?:txt|log|md|markdown|csv|tsv|json|html?|svg|xml|ya?ml|py|js|ts|css|sh|sql|ipynb)$/i;
	const isTextLike = (value: string, mime = '') =>
		/^(?:text\/|application\/(?:json|xml|javascript))/.test(mime) || TEXT_EXT_RE.test(value);
	$: effectiveChatId = chatId || String(item?.session_id ?? '');
	$: fileId =
		item?.source === 'open_webui'
			? (String(item.path ?? '').match(/^\/api\/v1\/files\/([^/]+)\/content$/)?.[1] ?? '')
			: '';
	// Content URLs have no extension; use the filename to select the preview.
	$: path = String(fileId ? item.name : item?.full_path || item?.path || '');
	$: name = String(item?.name || path.split('/').filter(Boolean).at(-1) || 'file');
	$: targetPage = normalizeDocumentTargetPage(item?.page);
	$: selector = item?.machine_selector ?? item?.terminal_selector;
	$: terminal =
		selector
			? resolveMachineTarget(selector, $machines ?? [], getAccessToken(), {
					chatId: effectiveChatId,
					modelId: item?.model_id ?? modelId
				})
			: null;
	$: unavailable = !terminal && !fileId && !localBlob;
	$: previewKey =
		localBlob ? `local:${path}:${effectiveChatId}` : fileId || (terminal ? `${terminal.baseUrl}|${terminal.key}|${terminal.context.modelId}|${path}|${effectiveChatId}` : '');

	$: previewClass = isImage(path)
		? 'h-[22rem]'
		: isPdf(path) ||
			  isOffice(path) ||
			  ['glb', 'gltf', 'stl', 'obj', 'ply'].includes(getExt(path)) ||
			  getExt(path) === 'html' ||
			  getExt(path) === 'htm' ||
			  getExt(path) === 'svg'
			? 'h-96'
			: 'h-72';
	$: nextExpansionKey = JSON.stringify([effectiveChatId, item?.source, selector, path, attachment, item?.display_mode]);
	$: if (nextExpansionKey !== expansionKey) {
		expansionKey = nextExpansionKey;
		expanded = !attachment || isImage(path) || item?.display_mode === 'inline' ||
			(item?.display_mode == null && item?.displayed === true);
	}
	$: if (previewKey !== observedPreviewKey) {
		observedPreviewKey = previewKey;
		previewGeneration += 1;
		loading = false;
		loadedKey = '';
		error = '';
		expired = false;
		unsupported = false;
		clearPreview();
	}
	$: if (expanded && !unavailable && path && previewKey !== loadedKey && !loading) {
		void loadPreview(previewKey);
	}
	$: hasPreviewData =
		fileImageUrl !== null ||
		fileVideoUrl !== null ||
		fileAudioUrl !== null ||
		filePdfData !== null ||
		fileSqliteData !== null ||
		fileModelData !== null ||
		fileDocxData !== null ||
		fileContent !== null ||
		excelWorkbook !== null ||
		(fileOfficeSlides !== null && fileOfficeSlides.length > 0);

	const getExt = (value: string) => value.split('.').pop()?.toLowerCase() ?? '';
	const isImage = (value: string) => IMAGE_EXTS.has(getExt(value));
	const isVideo = (value: string) => VIDEO_EXTS.has(getExt(value));
	const isAudio = (value: string) => AUDIO_EXTS.has(getExt(value));
	const isSqlite = (value: string) => SQLITE_EXTS.has(getExt(value));
	const isPdf = (value: string) => getExt(value) === 'pdf';
	const isOffice = (value: string) => OFFICE_EXTS.has(getExt(value));

	const t = (key: string, vars?: Record<string, unknown>) => $i18n?.t?.(key, vars) ?? key;

	function clearPreview() {
		for (const url of objectUrls) URL.revokeObjectURL(url);
		objectUrls = [];
		fileImageUrl = null;
		fileVideoUrl = null;
		fileAudioUrl = null;
		filePdfData = null;
		fileSqliteData = null;
		fileModelData = null;
		fileDocxData = null;
		fileContent = null;
		fileOfficeSlides = null;
		currentSlide = 0;
		selectedExcelSheet = '';
		excelWorkbook = null;
	}

	async function blobForPreview(): Promise<
		| { ok: true; blob: Blob; filename: string }
		| { ok: false; notFound: boolean }
	> {
		const filename = name;
		const contentType = item?.content_type ?? item?.mime_type ?? '';
		if (localBlob) return { ok: true, blob: localBlob, filename };
		if (fileId) {
			const res = await getFileContentResultById(fileId);
			if (!res.ok) return { ok: false, notFound: res.notFound };
			return {
				ok: true,
				blob: new Blob([res.data], { type: contentType || res.contentType }),
				filename
			};
		}
		if (!terminal) return { ok: false, notFound: false };
		const res = await downloadFileBlobResult(terminal, path);
		if (!res.ok) return { ok: false, notFound: res.notFound };
		return { ok: true, ...res.data };
	}

	async function loadPreview(key: string) {
		const generation = ++previewGeneration;
		const current = () => !destroyed && generation === previewGeneration && key === previewKey;
		loadedKey = key;
		loading = true;
		error = '';
		expired = false;
		unsupported = false;
		clearPreview();

		try {
			if (isImage(path) || isVideo(path) || isAudio(path)) {
				const result = await blobForPreview();
				if (!current()) return;
				if (!result.ok) {
					if (result.notFound) {
						expired = true;
						return;
					}
					throw new Error(t('Preview failed'));
				}
				const url = URL.createObjectURL(result.blob);
				objectUrls = [...objectUrls, url];
				if (isImage(path)) fileImageUrl = url;
				else if (isVideo(path)) fileVideoUrl = url;
				else fileAudioUrl = url;
			} else if (
				['glb', 'gltf', 'stl', 'obj', 'ply'].includes(getExt(path)) ||
				isPdf(path) ||
				isSqlite(path)
			) {
				const result = await blobForPreview();
				if (!current()) return;
				if (!result.ok) {
					if (result.notFound) {
						expired = true;
						return;
					}
					throw new Error(t('Preview failed'));
				}
				const buffer = await result.blob.arrayBuffer();
				if (!current()) return;
				if (isPdf(path)) filePdfData = buffer;
				else if (isSqlite(path)) fileSqliteData = buffer;
				else fileModelData = buffer;
			} else if (isOffice(path)) {
				const ext = getExt(path);
				if (ext === 'doc' || ext === 'docx' || ext === 'ppt' || ext === 'pptx') {
					const preview = terminal ? await downloadFilePreviewResult(terminal, path) : null;
					if (!current()) return;
					if (preview?.ok) {
						const buffer = await preview.data.blob.arrayBuffer();
						if (current()) filePdfData = buffer;
					} else if (preview && !preview.ok && preview.notFound) {
						expired = true;
					} else if (ext === 'doc' || ext === 'ppt') {
						if (preview && !preview.ok && preview.unsupported) {
							unsupported = true;
						} else if (!terminal && fileId) {
							const meta = await getFileResultById(getAccessToken(), fileId);
							if (!current()) return;
							if (meta.ok) unsupported = true;
							else if (meta.notFound) expired = true;
							else throw new Error(t('Preview failed'));
						} else if (localBlob) {
							unsupported = true;
						} else {
							throw new Error(t('Preview failed'));
						}
					} else {
						const result = await blobForPreview();
						if (!current()) return;
						if (!result.ok) {
							if (result.notFound) {
								expired = true;
								return;
							}
							throw new Error(t('Preview failed'));
						}
						const buffer = await result.blob.arrayBuffer();
						if (!current()) return;
						if (ext === 'docx') fileDocxData = buffer;
						else {
							const { pptxToImages } = await import('$lib/utils/pptxToHtml');
							if (!current()) return;
							const resultImages = await pptxToImages(buffer);
							if (current()) fileOfficeSlides = resultImages.images;
						}
					}
				} else {
					const result = await blobForPreview();
					if (!current()) return;
					if (!result.ok) {
						if (result.notFound) {
							expired = true;
							return;
						}
						throw new Error(t('Preview failed'));
					}
					const arrayBuffer = await result.blob.arrayBuffer();
					const { readExcelWorkbook } = await import('$lib/utils/excelToTable');
					const workbook = await readExcelWorkbook(arrayBuffer);
					if (!current()) return;
					excelWorkbook = workbook;
					selectedExcelSheet = workbook.SheetNames[0] ?? '';
				}
			} else if (fileId || localBlob) {
				const mime = item?.content_type ?? item?.mime_type ?? '';
				if (isTextLike(path, mime)) {
					const result = await blobForPreview();
					if (!current()) return;
					if (!result.ok) {
						if (result.notFound) {
							expired = true;
							return;
						}
						throw new Error(t('Preview failed'));
					}
					const content = await result.blob.text();
					if (current()) fileContent = content;
				} else if (fileId) {
					const meta = await getFileResultById(getAccessToken(), fileId);
					if (!current()) return;
					if (meta.ok) unsupported = true;
					else if (meta.notFound) expired = true;
					else throw new Error(t('Preview failed'));
				} else {
					unsupported = true;
				}
			} else if (terminal) {
				const mime = item?.content_type ?? item?.mime_type ?? '';
				if (!attachment || isTextLike(path, mime)) {
					const result = await readFileResult(terminal, path);
					if (!current()) return;
					if (result.ok) {
						fileContent = result.data;
					} else if (result.notFound) {
						expired = true;
					} else if (result.unsupported) {
						unsupported = true;
					} else {
						throw new Error(t('Preview failed'));
					}
				} else {
					const status = await checkFileExists(terminal, path);
					if (!current()) return;
					if (status === null) throw new Error(t('Preview failed'));
					if (!status.exists) expired = true;
					else unsupported = true;
				}
			}
		} catch (e) {
			if (current()) error = e instanceof Error ? e.message : t('Preview failed');
		} finally {
			if (current()) loading = false;
		}
	}

	function openInFiles() {
		if (unavailable || expired || !path) return;
		showTabs.set(true);
		showFileNavPath.set({ path, page: targetPage, machineId: selector, chatId: effectiveChatId });
	}

	async function downloadFile() {
		if (unavailable || expired || !path) return;
		const result = await blobForPreview();
		if (!result.ok) {
			if (result.notFound) {
				expired = true;
				toast.error(t('Original file has been deleted or moved.'));
			} else {
				toast.error(t('Download failed'));
			}
			return;
		}

		const url = URL.createObjectURL(result.blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = result.filename;
		a.click();
		URL.revokeObjectURL(url);
	}

	onDestroy(() => { destroyed = true; previewGeneration += 1; clearPreview(); });
</script>

<div
	class="my-2 w-full overflow-hidden rounded-xl border border-gray-200 bg-white dark:border-white/8 dark:bg-gray-950/20"
>
	<div
		class="flex h-8 items-center {expanded ? 'border-b border-gray-100 dark:border-white/8' : ''}"
	>
		<button
			type="button"
			class="flex h-full min-w-0 flex-1 items-center gap-2 px-2.5 text-start"
			on:click={() => (expanded = !expanded)}
			aria-expanded={expanded}
			title={name}
		>
			<div
				class="flex size-5 shrink-0 items-center justify-center text-gray-500 dark:text-gray-400"
			>
				<Icon name={fileIconName(name || path || '', 'file')} class="size-3.5" />
			</div>
			<div
				class="min-w-0 flex-1 truncate text-xs font-medium {expired
					? 'text-gray-400 line-through dark:text-gray-500'
					: 'text-gray-800 dark:text-gray-100'}"
			>
				{name}
			</div>
			{#if expired}
				<span
					class="shrink-0 rounded bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium text-gray-500 dark:bg-white/10 dark:text-gray-400"
					title={t('Original file has been deleted or moved.')}
				>
					{t('Expired')}
				</span>
			{/if}
		</button>

		<button
			type="button"
			class="mr-1 flex size-6 shrink-0 items-center justify-center rounded text-gray-400 transition-colors hover:text-gray-700 disabled:opacity-40 disabled:hover:text-gray-400 dark:text-gray-500 dark:hover:text-gray-200 dark:disabled:hover:text-gray-500"
			disabled={unavailable || expired}
			on:click|stopPropagation={downloadFile}
			aria-label={t('Download')}
			title={expired ? t('Original file has been deleted or moved.') : t('Download')}
		>
			<Icon name="download" class="size-3.25" />
		</button>
		{#if !fileId && !localBlob && selector === $selectedMachineId}
			<button
				type="button"
				class="mr-1 flex size-6 shrink-0 items-center justify-center rounded text-gray-400 transition-colors hover:text-gray-700 disabled:opacity-40 disabled:hover:text-gray-400 dark:text-gray-500 dark:hover:text-gray-200 dark:disabled:hover:text-gray-500"
				disabled={unavailable || expired}
				on:click|stopPropagation={openInFiles}
				aria-label={t('Open')}
				title={expired ? t('Original file has been deleted or moved.') : t('Open')}
			>
				<Icon name="external-link" class="size-3.25" />
			</button>
		{/if}
	</div>

	{#if expanded}
		{#if unavailable}
			<div class="px-4 py-3 text-xs text-gray-500 dark:text-gray-400">
				{t('Terminal unavailable')}
			</div>
		{:else if expired}
			<div class="px-4 py-3 text-xs text-gray-500 dark:text-gray-400">
				{t('Original file has been deleted or moved.')}
			</div>
		{:else if unsupported}
			<div class="px-4 py-3 text-xs text-gray-500 dark:text-gray-400">
				{t('Preview is not supported for this file type. Click download to view.')}
			</div>
		{:else if error}
			<div class="flex items-center justify-between gap-3 px-4 py-3 text-xs text-red-500 dark:text-red-400">
				<span>{error}</span>
				<button type="button" class="shrink-0 underline" on:click={() => (loadedKey = '')}>{t('Retry')}</button>
			</div>
		{:else if loading || hasPreviewData}
			<div
				class="{previewClass} max-h-[75vh] min-h-24 resize-y overflow-hidden bg-gray-50 dark:bg-gray-950"
			>
				<FilePreview
					selectedFile={path}
					fileLoading={loading}
					{fileImageUrl}
					{fileVideoUrl}
					{fileAudioUrl}
					{filePdfData}
					{fileSqliteData}
					{fileModelData}
					{fileDocxData}
					{fileContent}
					target={fileId ? null : terminal}
					chatId={effectiveChatId}
					{excelWorkbook}
					{fileOfficeSlides}
					{currentSlide}
					{targetPage}
					bind:selectedExcelSheet
					readOnly={true}
				/>
			</div>
		{:else}
			<div class="px-4 py-3 text-xs text-gray-500 dark:text-gray-400">
				{t('No preview available')}
			</div>
		{/if}
	{/if}
</div>
