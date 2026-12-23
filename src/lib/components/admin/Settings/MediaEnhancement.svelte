<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { requestAudioEnhancement, requestVideoEnhancement } from '$lib/apis/configs';
	import { baseModels, models } from '$lib/stores';
	import { getChangedKeys } from '$lib/utils';
	import {
		DEFAULT_AUDIO_ENHANCEMENT_PROMPT, DEFAULT_VIDEO_ENHANCEMENT_PROMPT,
		type AudioEnhancement, type MediaKind
	} from '$lib/utils/audioEnhancement';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';
	import AdminSettingSaveButton from './AdminSettingSaveButton.svelte';

	export let dirty = false;
	export let kind: MediaKind;
	const audio = kind === 'audio';
	const name = audio ? '音频' : '视频';
	const request = audio ? requestAudioEnhancement : requestVideoEnhancement;
	const defaultPrompt = audio ? DEFAULT_AUDIO_ENHANCEMENT_PROMPT : DEFAULT_VIDEO_ENHANCEMENT_PROMPT;
	const labels = {
		model: '增强模型', effort: '思考级别', enabled: `启用${name}增强`,
		contextTurns: '上下文轮数', prompt: '增强提示词'
	};
	let savedConfig: AudioEnhancement | null = null;
	let config: AudioEnhancement = {
		enabled: false, model: '', effort: 'omit', contextTurns: 2, prompt: defaultPrompt
	};
	let saving = false;
	let loadError = '';
	$: dirty = getChangedKeys(savedConfig, config).length > 0;
	$: choices = $baseModels.filter((model) => {
		const meta = model.info?.meta;
		const caps = meta?.capabilities;
		if (meta?.hidden || !caps) return false;
		if (audio ? !('native_audio' in caps && caps.native_audio === true)
			: !('native_video' in caps && caps.native_video === true)) return false;
		const baseId = model.info?.base_model_id;
		const base = (baseId && $baseModels.find((entry) => entry.id === baseId)) || model;
		if (('pipe' in model && model.pipe) || ('pipe' in base && base.pipe)) return false;
		return base.owned_by !== 'ollama' && base.owned_by !== 'router' &&
			(!('api_type' in base) || ['chat', 'responses', 'gemini'].includes(String(base.api_type)));
	});
	$: selected = choices.find((model) => model.id === config.model);
	$: blocked = config.enabled && !selected;
	const fieldClass = 'rounded-lg border border-base-100/50 bg-base-50/40 px-2 text-xs text-base-700 outline-hidden focus:border-blue-400 disabled:opacity-50 dark:border-base-0/[0.04] dark:bg-base-0/[0.03] dark:text-base-300 dark:focus:border-blue-500';

	async function load() {
		loadError = '';
		try {
			savedConfig = await request(getAccessToken());
			config = { ...savedConfig };
		} catch (error) {
			loadError = `无法读取${name}配置：${error}`;
		}
	}
	onMount(load);

	async function save() {
		if (saving || blocked || !dirty) return;
		if (!Number.isSafeInteger(config.contextTurns) || config.contextTurns < 0) {
			toast.error('上下文轮数必须是非负整数。');
			return;
		}
		saving = true;
		try {
			savedConfig = await request(getAccessToken(), config);
			config = { ...savedConfig };
			toast.success(`${name}设置已保存`);
		} catch (error) {
			toast.error(`保存失败：${error}`);
		} finally {
			saving = false;
		}
	}
</script>

{#if loadError}
	<div class="overflow-y-auto text-xs" role="alert">
		{loadError}
		<button type="button" class="focus-ring underline" on:click={load}>重试</button>
	</div>
{:else if !savedConfig}
	<div class="overflow-y-auto text-xs text-base-500" role="status">正在加载{name}设置…</div>
{:else}
	<form class="flex flex-col text-sm" on:submit|preventDefault={save}>
		<div>
			<AdminSettingSection title="{name}增强" first>
				<p class="text-[0.6875rem] text-base-500 dark:text-base-400">
					对所有用户生效。主模型优先直接处理{name}；不支持时，由增强模型理解{audio ? '讲话、语气、音乐和环境声' : '画面、动作、文字和音轨'}。
				</p>
				<AdminSettingRow label={labels.model} labelClassName="shrink-0" let:labelId>
					<SettingsSelect id="{labelId}-control" bind:value={config.model}
						disabled={saving || !choices.length} placeholder={selected?.id ?? '选择模型'}>
						{#if !selected}
							<option value={config.model} disabled>{$models === null ? '正在加载…' : '选择模型'}</option>
						{/if}
						{#each choices as model (model.id)}
							<option value={model.id}>{model.name && model.name !== model.id ? `${model.name} · ` : ''}{model.id}</option>
						{/each}
					</SettingsSelect>
				</AdminSettingRow>
				{#if $models !== null && !selected}
					<p role="status" class="text-xs text-amber-700 dark:text-amber-400">
						{!choices.length ? `请先在模型设置中启用支持原生${name}输入的模型。` : config.model ? '所选模型不可用，请重新选择。' : '请选择增强模型。'}
						{blocked ? `也可关闭${name}增强后保存。` : ''}
					</p>
				{/if}
				<AdminSettingRow label={labels.effort} let:labelId>
					<SettingsSelect id="{labelId}-control" bind:value={config.effort} disabled={!selected || saving}>
						<option value="omit">omit · 不发送思考参数</option>
						<option value="none">off · 关闭思考</option>
						<option value="">默认</option>
						{#each ['low', 'medium', 'high', 'xhigh', 'max'] as level}
							<option value={level}>{level}</option>
						{/each}
					</SettingsSelect>
				</AdminSettingRow>
				<AdminSettingRow label={labels.enabled} let:labelId>
					<Switch ariaLabelledbyId={labelId} bind:state={config.enabled} disabled={saving || (!selected && !config.enabled)} />
				</AdminSettingRow>
				<AdminSettingRow label={labels.contextTurns} let:labelId
					description="0 = 不带历史上下文。增强时，{name}、本次输入的文字和最近指定轮数的对话文字会发给增强服务商。">
					<input id="{labelId}-control" class="{fieldClass} h-7 w-20" type="number" required
						min="0" step="1" inputmode="numeric" bind:value={config.contextTurns} disabled={!selected || saving} />
				</AdminSettingRow>
			</AdminSettingSection>
			<AdminSettingSection>
				<div class="flex items-center justify-between gap-2">
					<label class="text-[0.8125rem] font-[450]" for="{kind}-prompt">{labels.prompt}</label>
					<button class="focus-ring h-7 rounded-lg px-2 text-xs hover:bg-base-100 dark:hover:bg-base-800 disabled:opacity-50"
						type="button" disabled={saving || !selected || config.prompt === defaultPrompt}
						on:click={() => (config.prompt = defaultPrompt)}>恢复默认</button>
				</div>
				<textarea id="{kind}-prompt" class="{fieldClass} w-full py-2 leading-relaxed" rows="8"
					bind:value={config.prompt} disabled={saving || !selected}
					on:blur={() => { if (!config.prompt.trim()) config.prompt = defaultPrompt; }}></textarea>
			</AdminSettingSection>
		</div>
		<div class="flex justify-end pt-3">
			<AdminSettingSaveButton settings={config} {savedConfig} {labels} loading={saving} disabled={saving || blocked || !dirty} />
		</div>
	</form>
{/if}
