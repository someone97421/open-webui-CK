<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import { toast } from 'svelte-sonner';
	import { getContext, onDestroy } from 'svelte';
	const i18n = getContext<any>('i18n');

	import { verifyOpenAIConnection } from '$lib/apis/openai';
	import { verifyOllamaConnection } from '$lib/apis/ollama';
	import { uploadFile } from '$lib/apis/files';
	import { WEBUI_BASE_URL } from '$lib/constants';
	import { catalogLogoImage, compressImage } from '$lib/utils';

	import Modal from '$lib/components/common/Modal.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import TagItem from './common/Tags/TagItem.svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import Tags from './common/Tags.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import Textarea from './common/Textarea.svelte';
	import { normalizeTags } from '$lib/utils/tags';
	import type { ApiConnection, OpenAIApiType, ResponsesTransport } from '$lib/types/connections';

	export let onSubmit: (connection: ApiConnection) => void | Promise<void> = () => {};
	export let onDelete: Function = () => {};

	export let show = false;
	export let edit = false;

	export let ollama = false;

	export let connection: ApiConnection | null = null;

	let url = '';
	let name = '';
	let key = '';
	let auth_type = 'bearer';
	let forwardCookies = false;

	let connectionType = 'external';
	let provider = '';
	let prefixId = '';
	let enable = true;
	let apiVersion = '';
	let apiType: OpenAIApiType | '' = '';
	let responsesTransport: ResponsesTransport = 'http';
	let responsesWsIdleMinutes: 5 | 15 | 30 | 60 | 0 = 30;

	let headers = '';
	let passthroughParams = '';

	let tags: ReturnType<typeof normalizeTags> = [];

	let modelId = '';
	let modelIds: string[] = [];
	let availableModelIds: string[] = [];
	let verificationId = 0;
	let attemptedVerification = false;
	let verifying = false;
	let session = 0;

	let profileImageUrl = '';
	let profileImageInput: HTMLInputElement;
	let profileImageButton: HTMLButtonElement;
	let readingImage = false;
	const profileImageTypes = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];

	const profileImageHandler = async (event: Event) => {
		const input = event.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (!file) return;
		if (!profileImageTypes.includes(file.type)) {
			toast.error($i18n.t('Unsupported file type.'));
			return;
		}

		const current = session;
		readingImage = true;
		try {
			const dataUrl = await new Promise<string>((resolve, reject) => {
				const reader = new FileReader();
				reader.onload = () => resolve(String(reader.result));
				reader.onerror = reject;
				reader.readAsDataURL(file);
			});
			// GIF 不缩放，以免丢失动画帧。
			const image = file.type === 'image/gif' ? dataUrl : await compressImage(dataUrl, 250, 250);
			if (show && current === session) profileImageUrl = String(image);
		} catch {
			if (show && current === session) toast.error($i18n.t('Failed to read file'));
		} finally {
			if (current === session) readingImage = false;
		}
	};

	let loading = false;
	let showDeleteConfirmDialog = false;
	let showAdvanced = false;

	const inputClass =
		'bg-transparent outline-hidden placeholder:text-base-300 dark:placeholder:text-base-700';
	const selectClass =
		'bg-transparent pr-5 outline-hidden placeholder:text-base-300 dark:placeholder:text-base-700';

	const parsePassthroughParams = (value: string) =>
		value
			.split(',')
			.map((param) => param.trim())
			.filter(Boolean);

	const parseHeaders = (value: string): Record<string, string> | undefined => {
		if (!value) return undefined;
		const parsed = JSON.parse(value);
		if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new TypeError();
		return parsed;
	};

	const resetVerification = () => {
		verificationId++;
		availableModelIds = [];
		attemptedVerification = false;
		verifying = false;
	};

	const verifyHandler = async (silent = false) => {
		const id = ++verificationId;
		attemptedVerification = true;
		availableModelIds = [];
		verifying = true;
		try {
			let parsedHeaders;
			try {
				parsedHeaders = parseHeaders(verificationTarget.headers);
			} catch {
				if (!silent) toast.error($i18n.t('Headers must be a valid JSON object'));
				return;
			}

			const verify = ollama ? verifyOllamaConnection : verifyOpenAIConnection;
			const res = await verify(getAccessToken(), {
				url: verificationTarget.url,
				key: verificationTarget.key,
				config: { ...verificationTarget.config, headers: parsedHeaders }
			});
			if (!show || id !== verificationId) return;
			const models = Array.isArray(res) ? res : res?.data;
			if (!ollama && !azure && Array.isArray(models)) {
				availableModelIds = [
					...new Set<string>(
						models.map((model) => model?.id).filter((id) => typeof id === 'string' && id.trim())
					)
				];
			}
			if (res && !silent) toast.success($i18n.t('Server connection verified'));
		} catch (error) {
			if (!silent && show && id === verificationId) toast.error(`${error}`);
		} finally {
			if (id === verificationId) verifying = false;
		}
	};

	const toggleAdvanced = () => {
		showAdvanced = !showAdvanced;
		// Ollama 验证只返回版本；Azure 需填写部署名，不使用模型列表。
		if (showAdvanced && edit && !ollama && !azure && url && url === connection?.url && !attemptedVerification) {
			void verifyHandler(true);
		}
	};

	// 通用 Tags 会忽略大小写并按空格拆分，模型 ID 只按完整字符串去重。
	const addModelHandler = () => {
		const newModelId = modelId.trim();

		if (!newModelId) {
			return;
		}

		if (modelIds.includes(newModelId)) {
			toast.error($i18n.t('Model ID is already added'));
			return;
		}

		modelIds = [...modelIds, newModelId];
		modelId = '';
	};

	const submitHandler = async () => {
		if (loading || readingImage) return;
		if (modelId.trim()) {
			addModelHandler();
			if (modelId) {
				showAdvanced = true;
				return;
			}
		}

		if (!ollama && !url) {
			toast.error($i18n.t('URL is required'));
			return;
		}

		if (azure) {
			if (!apiVersion) {
				showAdvanced = true;

				toast.error($i18n.t('API Version is required'));
				return;
			}

			if (!key && auth_type === 'bearer') {
				toast.error($i18n.t('Key is required'));
				return;
			}

			if (modelIds.length === 0) {
				showAdvanced = true;
				toast.error($i18n.t('Deployment names are required for Azure OpenAI'));
				return;
			}
		}

		let parsedHeaders;
		try {
			parsedHeaders = parseHeaders(headers);
		} catch {
			toast.error($i18n.t('Headers must be a valid JSON object'));
			return;
		}

		url = url.replace(/\/$/, '');

		const updatedConnection: ApiConnection = {
			url,
			key,
			config: {
				...connection?.config,
				name: name.trim() || undefined,
				profile_image_url: profileImageUrl || undefined,
				enable: enable,
				tags: tags,
				prefix_id: prefixId,
				model_ids: modelIds,
				connection_type: connectionType,
				auth_type,
				...(!ollama ? { forward_cookies: forwardCookies } : {}),
				headers: parsedHeaders,
				passthrough_params: parsePassthroughParams(passthroughParams),
				provider: !ollama && provider ? provider : undefined,
				azure: !ollama && azure ? true : undefined,
				api_version: !ollama && azure ? apiVersion : undefined,
				api_type: !ollama && apiType ? apiType : undefined,
				responses_transport:
					!ollama && apiType === 'responses' && responsesTransport !== 'http'
						? responsesTransport
						: undefined,
				responses_ws_idle_minutes:
					!ollama && apiType === 'responses' && responsesWsIdleMinutes !== 30
						? responsesWsIdleMinutes
						: undefined
			}
		};

		const current = session;
		loading = true;
		try {
			// 目录预填和本地选图共用保存流程，配置只存文件地址。
			if (profileImageUrl.startsWith('data:')) {
				const blob = await (await fetch(profileImageUrl)).blob();
				if (!show || current !== session) return;
				const file = new File([blob], `profile.${blob.type.split('/')[1]}`, { type: blob.type });
				const uploaded = await uploadFile(getAccessToken(), file, null, false, false);
				if (!show || current !== session) return;
				if (!uploaded?.id) {
					toast.error($i18n.t('Failed to upload file.'));
					return;
				}
				profileImageUrl = `/api/v1/files/${uploaded.id}/content`;
				updatedConnection.config.profile_image_url = profileImageUrl;
			}
			const pending = onSubmit(updatedConnection);
			if (pending) await pending;
			if (current === session) show = false;
		} catch (error) {
			if (show && current === session) toast.error(`${error}`);
		} finally {
			if (current === session) loading = false;
		}
	};

	const init = () => {
		const source = connection;
		session++;
		resetVerification();
		loading = false;
		readingImage = false;
		showAdvanced = false;
		showDeleteConfirmDialog = false;
		modelId = '';
		const config = source?.config;
		url = source?.url ?? '';
		key = source?.key ?? '';
		name = config?.name ?? '';
		profileImageUrl = config?.profile_image_url ?? '';
		if (!edit && profileImageUrl && !profileImageUrl.startsWith('data:')) {
			const current = session;
			const logo = profileImageUrl;
			profileImageUrl = '';
			// 目录图标延迟到达时，不覆盖用户上传的头像或正在提交的配置。
			void catalogLogoImage(logo).then((image) => {
				if (image && current === session && show && !readingImage && !profileImageUrl && !loading) {
					profileImageUrl = image;
				}
			}).catch(() => {
				if (show && current === session) toast.error($i18n.t('Failed to read file'));
			});
		}
		forwardCookies = config?.forward_cookies ?? false;
		auth_type = config?.auth_type ?? 'bearer';
		headers = config?.headers ? JSON.stringify(config.headers, null, 2) : '';
		enable = config?.enable ?? true;
		tags = normalizeTags(config?.tags);
		prefixId = config?.prefix_id ?? '';
		passthroughParams = Array.isArray(config?.passthrough_params)
			? config.passthrough_params.join(', ')
			: (config?.passthrough_params ?? '');
		modelIds = [...new Set(config?.model_ids ?? [])];
		connectionType = config?.connection_type ?? (ollama && source ? 'local' : 'external');
		provider = ollama ? '' : (config?.provider ?? (config?.azure ? 'azure' : ''));
		apiVersion = ollama ? '' : (config?.api_version ?? '');
		apiType = ollama ? '' : (config?.api_type ?? '');
		responsesTransport = config?.responses_transport ?? 'http';
		responsesWsIdleMinutes = config?.responses_ws_idle_minutes ?? 30;
	};

	// 父级刷新连接状态时会重建 connection 对象，仅在打开窗口时重置草稿。
	$: if (show) init();
	$: profileImageSrc = profileImageUrl.startsWith('/')
		? `${WEBUI_BASE_URL}${profileImageUrl}`
		: profileImageUrl || `${WEBUI_BASE_URL}/static/favicon.png`;

	const handleUrlInput = () => {
		if (!ollama && !apiType) {
			if (url.includes('api.openai.com')) {
				apiType = 'responses';
			} else if (
				/^https?:\/\/generativelanguage\.googleapis\.com(?::\d+)?(?:\/|$)/i.test(url) &&
				!/\/openai(?:\/|$)/i.test(url)
			) {
				apiType = 'gemini';
			}
		}
	};

	$: azure =
		provider === 'azure' ||
		((url.includes('azure.') || url.includes('cognitive.microsoft.com')) &&
			provider === '' &&
			!/\/openai\/v1(\/|$)/.test(url));
	$: if (azure && (apiType === 'messages' || apiType === 'gemini')) {
		apiType = '';
	} else if (!ollama && !azure && !apiType && /^https?:\/\/api\.anthropic\.com(?::\d+)?(?:\/|$)/i.test(url)) {
		apiType = 'messages';
	}

	// 连接参数变化时撤销旧候选；修改显示名、头像或模型标签不影响验证。
	$: verificationTarget = {
		url: url.replace(/\/$/, ''),
		key,
		headers,
		config: ollama
			? { auth_type }
			: {
					auth_type,
					forward_cookies: forwardCookies,
					provider: provider || undefined,
					azure: azure || undefined,
					api_version: apiVersion,
					api_type: apiType || undefined,
					passthrough_params: parsePassthroughParams(passthroughParams)
				}
	};
	$: if (verificationTarget) resetVerification();

	onDestroy(() => {
		session++;
		verificationId++;
	});
</script>

<Modal
	ariaLabel={edit ? $i18n.t('Edit Connection') : $i18n.t('Add Connection')}
	size="sm"
	bind:show
>
	<div>
		<div class=" flex justify-between dark:text-base-100 px-4 pt-3 pb-1.5">
			<h1 class="text-sm font-medium self-center">
				{#if edit}
					{$i18n.t('Edit Connection')}
				{:else}
					{$i18n.t('Add Connection')}
				{/if}
			</h1>
			<button
				class="self-center"
				aria-label={$i18n.t('Close modal')}
				on:click={() => {
					show = false;
				}}
			>
				<XMark className={'size-4'} />
			</button>
		</div>

		<div class="flex flex-col md:flex-row w-full px-4 pb-4 md:space-x-4 dark:text-base-200">
			<div class=" flex flex-col w-full sm:flex-row sm:justify-center sm:space-x-6">
				<form
					class="flex flex-col w-full"
					on:submit={(e) => {
						e.preventDefault();
						submitHandler();
					}}
				>
					<div>
						<div class="flex gap-2">
							<div class="flex w-full justify-between items-center">
								<div class=" text-xs text-base-500">{$i18n.t('Connection Type')}</div>

								<div class="">
									<button
										on:click={() => {
											connectionType = connectionType === 'local' ? 'external' : 'local';
										}}
										type="button"
										class=" text-xs text-base-700 dark:text-base-300"
									>
										{#if connectionType === 'local'}
											{$i18n.t('Local')}
										{:else}
											{$i18n.t('External')}
										{/if}
									</button>
								</div>
							</div>
						</div>

						<div class="mt-1.5 flex items-center gap-2">
							<div class="relative shrink-0">
								<input
									bind:this={profileImageInput}
									type="file"
									hidden
									accept={profileImageTypes.join(',')}
									on:change={profileImageHandler}
								/>
								<Tooltip content={$i18n.t('Upload profile image')}>
									<button
										bind:this={profileImageButton}
										class="grid size-8 place-items-center rounded-lg focus-visible:outline-2 disabled:opacity-60"
										type="button"
										disabled={loading || readingImage}
										aria-label={$i18n.t('Upload profile image')}
										on:click={() => profileImageInput.click()}
									>
										{#if readingImage}
											<Spinner className="size-4" />
										{:else}
											<img src={profileImageSrc} alt="" class="size-8 rounded-lg object-cover" />
										{/if}
									</button>
								</Tooltip>
								{#if profileImageUrl}
									<button
										class="absolute -end-1 -top-1 flex size-4 items-center justify-center rounded-full bg-base-0 text-base-500 shadow-sm hover:text-base-900 dark:bg-base-850 dark:text-base-400 dark:hover:text-base-0 focus-visible:outline-2"
										type="button"
										disabled={loading || readingImage}
										aria-label={$i18n.t('Remove image')}
										on:click={() => {
											profileImageUrl = '';
											profileImageButton.focus();
										}}
									>
										<XMark className="size-3" strokeWidth="2.5" />
									</button>
								{/if}
							</div>
							<label class="flex min-w-0 flex-1 flex-col">
								<span class="mb-0.5 text-xs text-base-500">{$i18n.t('Connection Display Name')}</span>
								<input
									class={`w-full text-sm ${inputClass}`}
									type="text"
									bind:value={name}
									placeholder={$i18n.t('Optional')}
									autocomplete="off"
								/>
							</label>
						</div>

						<div class="flex gap-2 mt-1.5">
							<div class="flex flex-col w-full">
								<label
									for="url-input"
									class={`mb-0.5 text-xs text-base-500
								`}>{$i18n.t('URL')}</label
								>

								<div class="flex-1">
									<input
										id="url-input"
										class={`w-full text-sm ${inputClass}`}
										type="text"
										bind:value={url}
										on:input={handleUrlInput}
										placeholder={$i18n.t('API Base URL')}
										autocomplete="off"
										list={ollama ? undefined : 'suggestions'}
										required
									/>

									{#if !ollama}
										<datalist id="suggestions">
											<option value="https://api.openai.com/v1" />
											<option value="https://api.anthropic.com/v1" />
											<option value="https://generativelanguage.googleapis.com/v1beta"></option>
											<option value="https://generativelanguage.googleapis.com/v1beta/openai" />
											<option value="https://api.mistral.ai/v1" />
											<option value="https://api.groq.com/openai/v1" />
											<option value="https://openrouter.ai/api/v1" />
											<option value="https://api.x.ai/v1" />
										</datalist>
									{/if}
								</div>
							</div>

							<Tooltip content={$i18n.t('Verify Connection')} className="self-end -mb-1">
								<button
									class="self-center p-1 bg-transparent hover:bg-base-100 dark:hover:bg-base-850 rounded-lg transition"
									on:click={() => {
										verifyHandler();
									}}
									type="button"
									aria-label={$i18n.t('Verify Connection')}
								>
									<svg
										xmlns="http://www.w3.org/2000/svg"
										viewBox="0 0 20 20"
										fill="currentColor"
										aria-hidden="true"
										class="w-4 h-4"
									>
										<path
											fill-rule="evenodd"
											d="M15.312 11.424a5.5 5.5 0 01-9.201 2.466l-.312-.311h2.433a.75.75 0 000-1.5H3.989a.75.75 0 00-.75.75v4.242a.75.75 0 001.5 0v-2.43l.31.31a7 7 0 0011.712-3.138.75.75 0 00-1.449-.39zm1.23-3.723a.75.75 0 00.219-.53V2.929a.75.75 0 00-1.5 0V5.36l-.31-.31A7 7 0 003.239 8.188a.75.75 0 101.448.389A5.5 5.5 0 0113.89 6.11l.311.31h-2.432a.75.75 0 000 1.5h4.243a.75.75 0 00.53-.219z"
											clip-rule="evenodd"
										/>
									</svg>
								</button>
							</Tooltip>

							<div class="flex flex-col shrink-0 self-end">
								<label class="sr-only" for="toggle-connection"
									>{$i18n.t('Toggle whether current connection is active.')}</label
								>
								<Tooltip content={enable ? $i18n.t('Enabled') : $i18n.t('Disabled')}>
									<Switch id="toggle-connection" bind:state={enable} />
								</Tooltip>
							</div>
						</div>

						<div class="flex gap-2 mt-2">
							<div class="flex flex-col w-full">
								<label for="select-bearer-or-session" class={`text-xs text-base-500`}
									>{$i18n.t('Auth')}</label
								>

								<div class="flex gap-2">
									<div class="flex-shrink-0 self-start">
										<select
											id="select-bearer-or-session"
											class={`w-full text-sm ${selectClass}`}
											bind:value={auth_type}
										>
											<option value="none">{$i18n.t('None')}</option>
											<option value="bearer">{$i18n.t('Bearer')}</option>

											{#if !ollama}
												<option value="session">{$i18n.t('Session')}</option>
												<option value="system_oauth">{$i18n.t('OAuth')}</option>
												<option value="microsoft_entra_id">{$i18n.t('Entra ID')}</option>
												<option value="aws_sigv4">{$i18n.t('AWS SigV4')}</option>
											{/if}
										</select>
									</div>

									<div class="flex flex-1 items-center">
										{#if auth_type === 'bearer'}
											<SensitiveInput
												bind:value={key}
												placeholder={$i18n.t('API Key')}
												required={false}
											/>
										{:else if auth_type === 'none'}
											<div class={`text-xs self-center translate-y-[1px] text-base-500`}>
												{$i18n.t('No authentication')}
											</div>
										{:else if auth_type === 'session'}
											<div class={`text-xs self-center translate-y-[1px] text-base-500`}>
												{$i18n.t('Forwards system user session credentials to authenticate')}
											</div>
										{:else if auth_type === 'system_oauth'}
											<div class={`text-xs self-center translate-y-[1px] text-base-500`}>
												{$i18n.t('Forwards system user OAuth access token to authenticate')}
											</div>
										{:else if ['azure_ad', 'microsoft_entra_id'].includes(auth_type)}
											<div class={`text-xs self-center translate-y-[1px] text-base-500`}>
												{$i18n.t('Uses DefaultAzureCredential to authenticate')}
											</div>
										{:else if auth_type === 'aws_sigv4'}
											<div class={`text-xs self-center translate-y-[1px] text-base-500`}>
												{$i18n.t('Uses the default AWS credential chain to authenticate')}
											</div>
										{/if}
									</div>
								</div>
							</div>
						</div>

						{#if !ollama}
							<div class="flex flex-row justify-between items-center w-full mt-1">
								<label
									for="api-type-toggle"
									class={`mb-0.5 text-xs text-base-500
							`}>{$i18n.t('API Type')}</label
								>

								<div>
									<select
										bind:value={apiType}
										id="api-type-toggle"
										class="bg-transparent text-xs text-gray-700 dark:text-gray-300 outline-hidden"
									>
										<option value="">{$i18n.t('Chat Completions')}</option>
										<option value="responses">{$i18n.t('Responses')}</option>
										{#if !azure}
											<option value="messages">Anthropic Messages</option>
											<option value="gemini">{$i18n.t('Gemini API')}</option>
										{/if}
									</select>
								</div>
							</div>

							{#if apiType === 'responses'}
								<div class="flex justify-between items-center w-full mt-1">
									<Tooltip
										content={$i18n.t('Auto falls back to HTTP only if the WebSocket handshake fails before the request is sent.')}
									>
										<label for="responses-transport" class="text-xs text-base-500">
											{$i18n.t('Main chat transport')}
										</label>
									</Tooltip>
									<select
										id="responses-transport"
										bind:value={responsesTransport}
										class="bg-transparent text-xs text-gray-700 dark:text-gray-300 outline-hidden"
									>
										<option value="http">HTTP SSE</option>
										<option value="auto">{$i18n.t('Auto')}</option>
										<option value="websocket">{$i18n.t('WebSocket only')}</option>
									</select>
								</div>
								{#if responsesTransport === 'auto' || responsesTransport === 'websocket'}
									<div class="flex justify-between items-center w-full mt-1">
										<label for="responses-ws-idle" class="text-xs text-base-500">
											{$i18n.t('WS idle timeout')}
										</label>
										<select
											id="responses-ws-idle"
											bind:value={responsesWsIdleMinutes}
											class="bg-transparent text-xs text-gray-700 dark:text-gray-300 outline-hidden"
										>
											{#each [5, 15, 30, 60] as minutes}
												<option value={minutes}>{$i18n.t('{{minutes}} minutes', { minutes })}</option>
											{/each}
											<option value={0}>{$i18n.t('Never close on idle')}</option>
										</select>
									</div>
								{/if}
							{/if}
						{/if}

						<div class="flex items-center justify-between">
							<button
								type="button"
								class="flex items-center gap-1 text-xs text-base-500 dark:text-base-400 hover:text-base-700 dark:hover:text-base-200 transition mt-2"
								aria-expanded={showAdvanced}
								on:click={toggleAdvanced}
							>
								<svg
									xmlns="http://www.w3.org/2000/svg"
									viewBox="0 0 20 20"
									fill="currentColor"
									class="w-3 h-3 transition-transform {showAdvanced ? 'rotate-90' : ''}"
								>
									<path
										fill-rule="evenodd"
										d="M7.21 14.77a.75.75 0 01.02-1.06L11.168 10 7.23 6.29a.75.75 0 111.04-1.08l4.5 4.25a.75.75 0 010 1.08l-4.5 4.25a.75.75 0 01-1.06-.02z"
										clip-rule="evenodd"
									/>
								</svg>
								{$i18n.t('Advanced')}
							</button>
						</div>

						{#if showAdvanced}
							{#if !ollama}
								<div class="flex items-center justify-between gap-3 mt-2">
									<div>
										<label for="forward-cookies" class="text-xs text-base-500">
											{$i18n.t('Forward cookies')}
										</label>
										<p class="text-xs text-base-500">
											{$i18n.t('Forward cookies from your Open WebUI request to this server.')}
										</p>
									</div>
									<Switch
										id="forward-cookies"
										ariaLabel={$i18n.t('Forward cookies')}
										bind:state={forwardCookies}
									/>
								</div>
							{/if}

							<div class="flex gap-2 mt-2">
								<div class="flex flex-col w-full">
									<label
										for="headers-input"
										class={`mb-0.5 text-xs text-base-500
							`}>{$i18n.t('Headers')}</label
									>

									<div class="flex-1">
										<Tooltip
											content={$i18n.t(
												'Enter additional headers in JSON format (e.g. {"X-Custom-Header": "value"}'
											)}
										>
											<Textarea
												className="w-full text-sm outline-hidden"
												bind:value={headers}
												placeholder={$i18n.t('Enter additional headers in JSON format')}
												required={false}
												minSize={30}
											/>
										</Tooltip>
									</div>
								</div>
							</div>

							{#if !ollama}
								<div class="flex gap-2 mt-2">
									<div class="flex flex-col w-full">
										<label
											for="allowed-passthrough-params-input"
											class={`mb-0.5 text-xs text-base-500
								`}>{$i18n.t('Passthrough params')}</label
										>

										<div class="flex-1">
											<Tooltip
												content={$i18n.t(
													'Comma-separated top-level request parameters this upstream may receive without translation. Use * to allow all captured passthrough params.'
												)}
											>
												<input
													class={`w-full text-sm ${inputClass}`}
													type="text"
													id="allowed-passthrough-params-input"
													bind:value={passthroughParams}
													placeholder={$i18n.t('thinking, output_config')}
													autocomplete="off"
												/>
											</Tooltip>
										</div>
									</div>
								</div>
							{/if}

							<div class="flex gap-2 mt-2">
								<div class="flex flex-col w-full">
									<label
										for="prefix-id-input"
										class={`mb-0.5 text-xs text-base-500
								`}>{$i18n.t('Prefix ID')}</label
									>

									<div class="flex-1">
										<Tooltip
											content={$i18n.t(
												'Prefix ID is used to avoid conflicts with other connections by adding a prefix to the model IDs - leave empty to disable'
											)}
										>
											<input
												class={`w-full text-sm ${inputClass}`}
												type="text"
												id="prefix-id-input"
												bind:value={prefixId}
												placeholder={$i18n.t('Prefix ID')}
												autocomplete="off"
											/>
										</Tooltip>
									</div>
								</div>
							</div>

							{#if !ollama}
								<div class="flex flex-row justify-between items-center w-full mt-2">
									<label
										for="provider-select"
										class={`mb-0.5 text-xs text-base-500
								`}>{$i18n.t('Provider')}</label
									>

									<div>
										<select
											id="provider-select"
											bind:value={provider}
											class="text-xs text-base-700 dark:text-base-300 bg-transparent pr-5 outline-hidden"
										>
											<option value="">{$i18n.t('Default')}</option>
											<option value="azure">{$i18n.t('Azure OpenAI')}</option>
											<option value="llama.cpp">{$i18n.t('llama.cpp')}</option>
											<option value="lmstudio">{$i18n.t('LM Studio')}</option>
											<option value="litellm">{$i18n.t('LiteLLM')}</option>
											<option value="vllm">{$i18n.t('vLLM')}</option>
											<option value="openrouter">{$i18n.t('OpenRouter')}</option>
										</select>
									</div>
								</div>
							{/if}

							{#if azure}
								<div class="flex gap-2 mt-2">
									<div class="flex flex-col w-full">
										<label
											for="api-version-input"
											class={`mb-0.5 text-xs text-base-500
										`}>{$i18n.t('API Version')}</label
										>

										<div class="flex-1">
											<input
												id="api-version-input"
												class={`w-full text-sm ${inputClass}`}
												type="text"
												bind:value={apiVersion}
												placeholder={$i18n.t('API Version')}
												autocomplete="off"
												required
											/>
										</div>
									</div>
								</div>
							{/if}

							<div class="mt-2 flex flex-col gap-1">
								<label for="add-model-id-input" class="flex items-center gap-1 text-xs text-base-500">
									{$i18n.t('Model IDs')}
									{#if verifying}<Spinner className="size-3" />{/if}
								</label>
								<div class="flex flex-wrap items-center gap-1 [overflow-wrap:anywhere]">
									{#each modelIds as id (id)}
										<TagItem
											tag={{ name: id }}
											onDelete={() => (modelIds = modelIds.filter((value) => value !== id))}
										/>
									{/each}
									<div class="flex min-w-32 flex-1 items-center gap-1">
										<div class="min-w-0 flex-1">
											<Tooltip
												content={ollama
													? $i18n.t('Leave empty to include all models from "{{url}}/api/tags" endpoint', { url })
													: azure
														? $i18n.t('Deployment names are required for Azure OpenAI')
														: $i18n.t('Leave empty to include all models from "{{url}}/models" endpoint', { url })}
											>
												<input
													class={`w-full text-xs focus-visible:outline-2 ${inputClass}`}
													bind:value={modelId}
													id="add-model-id-input"
													autocomplete="off"
													placeholder={!modelIds.length && !azure
														? $i18n.t('Leave empty to include all models')
														: $i18n.t('Add a model ID')}
													list={availableModelIds.length ? 'model-id-suggestions' : undefined}
													on:keydown={(event) => {
														if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
														event.preventDefault();
														addModelHandler();
													}}
												/>
											</Tooltip>
											{#if availableModelIds.length}
												<datalist id="model-id-suggestions">
													{#each availableModelIds.filter((id) => !modelIds.includes(id)) as id}
														<option value={id}></option>
													{/each}
												</datalist>
											{/if}
										</div>
										<button
											type="button"
											class="rounded p-1 hover:bg-base-100 dark:hover:bg-base-800 disabled:opacity-50 focus-visible:outline-2"
											aria-label={$i18n.t('Add a model ID')}
											disabled={!modelId.trim()}
											on:click={addModelHandler}
										>
											<Plus className="size-3.5" strokeWidth="2" />
										</button>
									</div>
								</div>
							</div>

							<div class="flex gap-2 mt-2">
								<div class="flex flex-col w-full">
									<div
										class={`mb-0.5 text-xs text-base-500
								`}
									>
										{$i18n.t('Tags')}
									</div>

									<div class="flex-1 mt-0.5">
										<Tags
											bind:tags
											on:add={(e) => {
												tags = [
													...tags,
													{
														name: e.detail
													}
												];
											}}
											on:delete={(e) => {
												tags = tags.filter((tag) => tag.name !== e.detail);
											}}
										/>
									</div>
								</div>
							</div>
						{/if}
					</div>

					<div class="flex justify-between items-center pt-3 text-xs">
						<div>
							{#if edit}
								<button
									class="px-1 py-1.5 text-xs text-base-500 hover:text-base-700 dark:text-base-400 dark:hover:text-base-200 hover:underline transition"
									type="button"
									on:click={() => {
										showDeleteConfirmDialog = true;
									}}
								>
									{$i18n.t('Delete')}
								</button>
							{/if}
						</div>

						<button
							class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-base-900 px-2.5 text-xs font-normal text-base-0 transition hover:bg-base-1000 disabled:opacity-60 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0 disabled:cursor-not-allowed"
							type="submit"
							disabled={loading || readingImage}
						>
							{$i18n.t('Save')}

							{#if loading}
								<span class="shrink-0">
									<Spinner className="size-3" />
								</span>
							{/if}
						</button>
					</div>
				</form>
			</div>
		</div>
	</div>
</Modal>

<ConfirmDialog
	bind:show={showDeleteConfirmDialog}
	message={$i18n.t(
		'Are you sure you want to delete this connection? This action cannot be undone.'
	)}
	confirmLabel={$i18n.t('Delete')}
	on:confirm={() => {
		onDelete();
		show = false;
	}}
/>
