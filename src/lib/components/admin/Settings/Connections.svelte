<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import { toast } from 'svelte-sonner';
	import { createEventDispatcher, onMount, getContext } from 'svelte';

	const dispatch = createEventDispatcher();

	import { getOllamaConfig, updateOllamaConfig } from '$lib/apis/ollama';
	import { getOpenAIConfig, updateOpenAIConfig, getOpenAIModels } from '$lib/apis/openai';
	import { getModels as _getModels, getBackendConfig } from '$lib/apis';
	import { getConnectionsCatalog, getConnectionsConfig, setConnectionsConfig } from '$lib/apis/configs';
	import type { ApiConnection, ApiConnectionConfig } from '$lib/types/connections';

	import { config, models, user } from '$lib/stores';
	import CatalogModal from '$lib/components/common/CatalogModal.svelte';
	import FilterMenu from '$lib/components/workspace/common/FilterMenu.svelte';
	import Search from '$lib/components/icons/Search.svelte';

	import Switch from '$lib/components/common/Switch.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import ArrowPath from '$lib/components/icons/ArrowPath.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';

	import OpenAIConnection from './Connections/OpenAIConnection.svelte';
	import AddConnectionModal from '$lib/components/AddConnectionModal.svelte';
	import OllamaConnection from './Connections/OllamaConnection.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';

	const i18n: any = getContext('i18n');

	const getModels = async () => {
		const models = await _getModels(getAccessToken(), false, true);
		return models;
	};

	// External
	let OLLAMA_BASE_URLS: string[] = [''];
	let OLLAMA_API_CONFIGS: Record<number, ApiConnectionConfig> = {};

	let OPENAI_API_KEYS: string[] = [''];
	let OPENAI_API_BASE_URLS: string[] = [''];
	let OPENAI_API_CONFIGS: Record<number, ApiConnectionConfig> = {};

	let ENABLE_OPENAI_API: null | boolean = null;
	let ENABLE_OLLAMA_API: null | boolean = null;

	let connectionsConfig: any = null;

	let pipelineFlags: boolean[] = [];
	let showAddConnection = false;
	let addOllama = false;
	let prefill: ApiConnection | null = null;
	let showProviderCatalog = false;
	let searchValue = '';
	let typeFilter = '';
	let statusFilter = '';
	let sortOrder = '';
	let modelListRefreshing = false;

	const protocols = {
		chat: 'Chat Completions',
		responses: 'Responses',
		messages: 'Anthropic Messages',
		gemini: 'Gemini',
		ollama: 'Ollama'
	};

	// 仅筛选和排序视图，写入始终使用各自配置数组中的原始索引。
	$: entries = [
		...OPENAI_API_BASE_URLS.map((url, idx) => ({
			type: 'openai', idx, url,
			name: OPENAI_API_CONFIGS[idx]?.name?.trim() || url,
			protocol: protocols[OPENAI_API_CONFIGS[idx]?.api_type || 'chat'],
			enabled: ENABLE_OPENAI_API && OPENAI_API_CONFIGS[idx]?.enable !== false
		})),
		...OLLAMA_BASE_URLS.map((url, idx) => ({
			type: 'ollama', idx, url,
			name: OLLAMA_API_CONFIGS[idx]?.name?.trim() || url,
			protocol: protocols.ollama,
			enabled: ENABLE_OLLAMA_API && OLLAMA_API_CONFIGS[idx]?.enable !== false
		}))
	];
	$: query = searchValue.trim().toLowerCase();
	$: visibleConnections = entries
		.filter((entry) => !typeFilter || entry.type === typeFilter)
		.filter((entry) => !statusFilter || (statusFilter === 'enabled') === entry.enabled)
		.filter(({ name, url, protocol, type }) =>
			`${name} ${url} ${type} ${protocol}`.toLowerCase().includes(query)
		)
		.sort((a, b) => {
			if (sortOrder === 'name') return a.name.localeCompare(b.name);
			if (sortOrder === 'url') return a.url.localeCompare(b.url);
			if (sortOrder === 'type') return a.type.localeCompare(b.type);
			return 0;
		});

	const openAddConnection = (ollama: boolean, connection: ApiConnection | null = null) => {
		addOllama = ollama;
		prefill = connection;
		showAddConnection = true;
	};

	const selectProvider = (provider: {
		name: string;
		base_url: string;
		protocol?: string;
		logo_url?: string;
	}) => {
		const protocol = provider.protocol === 'anthropic' ? 'messages' : provider.protocol;
		openAddConnection(protocol === 'ollama', {
			url: provider.base_url,
			key: '',
			config: {
				name: provider.name,
				profile_image_url: provider.logo_url,
				api_type: protocol === 'responses' || protocol === 'messages' || protocol === 'gemini'
					? protocol
					: undefined
			}
		});
	};

	const indexConnectionConfigs = (
		urls: string[],
		configs: Record<string, ApiConnectionConfig> = {}
	): Record<number, ApiConnectionConfig> =>
		Object.fromEntries(urls.map((url, idx) => [idx, { ...(configs[idx] ?? configs[url]) }]));

	const refreshPipelineFlags = async () => {
		const urls = OPENAI_API_BASE_URLS;
		pipelineFlags = [];
		if (!ENABLE_OPENAI_API) return;

		const flags = await Promise.all(
			urls.map(async (_, idx) => {
				if (OPENAI_API_CONFIGS[idx]?.enable === false) return false;
				const res = await getOpenAIModels(getAccessToken(), idx).catch(() => null);
				return Boolean(res?.pipelines);
			})
		);
		if (urls === OPENAI_API_BASE_URLS && ENABLE_OPENAI_API) {
			pipelineFlags = flags;
		}
	};

	const updateOpenAIHandler = async () => {
		if (ENABLE_OPENAI_API !== null) {
			// Remove trailing slashes
			const urls = OPENAI_API_BASE_URLS.map((url) => url.replace(/\/$/, ''));
			OPENAI_API_BASE_URLS = urls;

			pipelineFlags = [];

			const res = await updateOpenAIConfig(getAccessToken(), {
				ENABLE_OPENAI_API: ENABLE_OPENAI_API,
				OPENAI_API_BASE_URLS: urls,
				OPENAI_API_KEYS: OPENAI_API_KEYS,
				OPENAI_API_CONFIGS: OPENAI_API_CONFIGS
			}).catch((error) => {
				toast.error(`${error}`);
			});

			if (res) {
				if (urls === OPENAI_API_BASE_URLS) void refreshPipelineFlags();
				toast.success($i18n.t('OpenAI API settings updated'));
				await models.set(await getModels());
			}
		}
	};

	const updateOllamaHandler = async () => {
		if (ENABLE_OLLAMA_API !== null) {
			// Remove trailing slashes
			OLLAMA_BASE_URLS = OLLAMA_BASE_URLS.map((url) => url.replace(/\/$/, ''));

			const res = await updateOllamaConfig(getAccessToken(), {
				ENABLE_OLLAMA_API: ENABLE_OLLAMA_API,
				OLLAMA_BASE_URLS: OLLAMA_BASE_URLS,
				OLLAMA_API_CONFIGS: OLLAMA_API_CONFIGS
			}).catch((error) => {
				toast.error(`${error}`);
			});

			if (res) {
				toast.success($i18n.t('Ollama API settings updated'));
				await models.set(await getModels());
			}
		}
	};

	const updateConnectionsHandler = async () => {
		const res = await setConnectionsConfig(getAccessToken(), connectionsConfig).catch((error) => {
			toast.error(`${error}`);
		});

		if (res) {
			toast.success($i18n.t('Connections settings updated'));
			await models.set(await getModels());
			await config.set(await getBackendConfig());
		}
	};

	const refreshModelListHandler = async () => {
		modelListRefreshing = true;

		try {
			await models.set(await getModels());
			toast.success($i18n.t('Model list refreshed'));
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			modelListRefreshing = false;
		}
	};

	const addOpenAIConnectionHandler = async (connection: ApiConnection) => {
		OPENAI_API_BASE_URLS = [...OPENAI_API_BASE_URLS, connection.url];
		OPENAI_API_KEYS = [...OPENAI_API_KEYS, connection.key];
		OPENAI_API_CONFIGS[OPENAI_API_BASE_URLS.length - 1] = connection.config;

		await updateOpenAIHandler();
	};

	const addOllamaConnectionHandler = async (connection: ApiConnection) => {
		OLLAMA_BASE_URLS = [...OLLAMA_BASE_URLS, connection.url];
		OLLAMA_API_CONFIGS[OLLAMA_BASE_URLS.length - 1] = {
			...connection.config,
			key: connection.key
		};

		await updateOllamaHandler();
	};

	const deleteConnection = (type: string, idx: number) => {
		const keep = (_: unknown, index: number) => index !== idx;
		const reindex = (configs: Record<number, ApiConnectionConfig>) =>
			Object.fromEntries(Object.values(configs).filter(keep).entries());
		if (type === 'openai') {
			OPENAI_API_BASE_URLS = OPENAI_API_BASE_URLS.filter(keep);
			OPENAI_API_KEYS = OPENAI_API_KEYS.filter(keep);
			OPENAI_API_CONFIGS = reindex(OPENAI_API_CONFIGS);
			return updateOpenAIHandler();
		}
		OLLAMA_BASE_URLS = OLLAMA_BASE_URLS.filter(keep);
		OLLAMA_API_CONFIGS = reindex(OLLAMA_API_CONFIGS);
		return updateOllamaHandler();
	};

	onMount(async () => {
		if ($user?.role === 'admin') {
			let ollamaConfig: any = {};
			let openaiConfig: any = {};

			await Promise.all([
				(async () => {
					ollamaConfig = await getOllamaConfig(getAccessToken());
				})(),
				(async () => {
					openaiConfig = await getOpenAIConfig(getAccessToken());
				})(),
				(async () => {
					connectionsConfig = await getConnectionsConfig(getAccessToken());
				})()
			]);

			ENABLE_OPENAI_API = openaiConfig.ENABLE_OPENAI_API;
			ENABLE_OLLAMA_API = ollamaConfig.ENABLE_OLLAMA_API;

			OPENAI_API_BASE_URLS = openaiConfig.OPENAI_API_BASE_URLS ?? [];
			OPENAI_API_KEYS = OPENAI_API_BASE_URLS.map((_, idx) => openaiConfig.OPENAI_API_KEYS?.[idx] ?? '');
			OPENAI_API_CONFIGS = indexConnectionConfigs(
				OPENAI_API_BASE_URLS,
				openaiConfig.OPENAI_API_CONFIGS
			);

			OLLAMA_BASE_URLS = ollamaConfig.OLLAMA_BASE_URLS ?? [];
			OLLAMA_API_CONFIGS = indexConnectionConfigs(OLLAMA_BASE_URLS, ollamaConfig.OLLAMA_API_CONFIGS);
			void refreshPipelineFlags();
		}
	});

	const submitHandler = async () => {
		updateOpenAIHandler();
		updateOllamaHandler();

		dispatch('save');

		await config.set(await getBackendConfig());
	};
</script>

{#if $user?.role === 'admin'}
	<CatalogModal
		bind:show={showProviderCatalog}
		title={$i18n.t('settings.admin.connections.searchProviders.label')}
		emptyText={$i18n.t('No providers found')}
		load={async () => (await getConnectionsCatalog(getAccessToken())).providers}
		subtitle={(provider) => provider.base_url}
		tooltip={(provider) => provider.base_url}
		badge={(provider) => provider.protocol ?? ''}
		onSelect={selectProvider}
	/>
{/if}

{#if showAddConnection}
	<AddConnectionModal
		bind:show={showAddConnection}
		ollama={addOllama}
		connection={prefill}
		onSubmit={addOllama ? addOllamaConnectionHandler : addOpenAIConnectionHandler}
	/>
{/if}

<form class="flex h-full flex-col justify-between text-sm" on:submit|preventDefault={submitHandler}>
	<h2 class="text-sm font-medium text-base-900 dark:text-base-0 mb-4">
		{$i18n.t('settings.admin.connections.title')}
	</h2>

	<div class="flex-1 min-h-0 overflow-y-auto scrollbar-hover pr-1.5">
		{#if ENABLE_OPENAI_API !== null && ENABLE_OLLAMA_API !== null && connectionsConfig !== null}
			<AdminSettingSection first>
				{#each ['openai', 'ollama'] as type}
					{@const ollama = type === 'ollama'}
					{@const label = $i18n.t(ollama ? 'settings.admin.connections.ollamaApi.label' : 'settings.admin.connections.openaiApi.label')}
					<AdminSettingRow {label} let:labelId>
						<div class="flex items-center gap-2">
							<Tooltip content={$i18n.t('settings.admin.connections.addConnection.label')}>
								<button
									type="button"
									aria-label={`${$i18n.t('settings.admin.connections.addConnection.label')} · ${label}`}
									class="flex size-6 items-center justify-center rounded-lg text-base-400 hover:bg-base-1000/5 dark:hover:bg-base-0/5"
									on:click={() => openAddConnection(ollama)}
								>
									<Plus />
								</button>
							</Tooltip>
							{#if ollama}
								<Switch bind:state={ENABLE_OLLAMA_API} on:change={updateOllamaHandler} ariaLabelledbyId={labelId} />
							{:else}
								<Switch bind:state={ENABLE_OPENAI_API} on:change={updateOpenAIHandler} ariaLabelledbyId={labelId} />
							{/if}
						</div>
					</AdminSettingRow>
				{/each}

				<div class="flex flex-wrap items-center gap-2">
					<Search className="size-3.5 shrink-0 text-base-400" />
					<input
						type="search"
						class="min-w-20 flex-1 bg-transparent text-xs outline-hidden"
						bind:value={searchValue}
						placeholder={$i18n.t('Search')}
						aria-label={$i18n.t('Search')}
						on:keydown={(event) => { if (event.key === 'Enter') event.preventDefault(); }}
					/>
					<FilterMenu sections={[
						{
							label: $i18n.t('Type'),
							value: typeFilter,
							items: [
								{ value: 'openai', label: $i18n.t('settings.admin.connections.openaiApi.label') },
								{ value: 'ollama', label: $i18n.t('settings.admin.connections.ollamaApi.label') }
							],
							onChange: (value: string) => (typeFilter = value)
						},
						{
							label: $i18n.t('Status'),
							value: statusFilter,
							items: [
								{ value: 'enabled', label: $i18n.t('Enabled') },
								{ value: 'disabled', label: $i18n.t('Disabled') }
							],
							onChange: (value: string) => (statusFilter = value)
						},
						{
							label: $i18n.t('Sort'),
							value: sortOrder,
							items: [
								{ value: 'name', label: $i18n.t('Name') },
								{ value: 'url', label: $i18n.t('URL') },
								{ value: 'type', label: $i18n.t('Type') }
							],
							onChange: (value: string) => (sortOrder = value)
						}
					]} />
					<button
						type="button"
						class="rounded-lg px-2 py-1 text-xs hover:bg-base-1000/5 dark:hover:bg-base-0/5"
						on:click={() => (showProviderCatalog = true)}
					>
						{$i18n.t('settings.admin.connections.searchProviders.label')}
					</button>
				</div>

				<div class="flex flex-col gap-1.5">
					{#each visibleConnections as { type, idx, protocol } (`${type}:${idx}`)}
						<div class="flex items-center gap-2" class:opacity-50={type === 'openai' ? !ENABLE_OPENAI_API : !ENABLE_OLLAMA_API}>
							<span class="w-24 shrink-0 truncate text-[0.6875rem] text-base-500" title={protocol}>{protocol}</span>
							<div class="min-w-0 flex-1">
								{#if type === 'openai'}
									<OpenAIConnection
										bind:url={OPENAI_API_BASE_URLS[idx]}
										bind:key={OPENAI_API_KEYS[idx]}
										bind:config={OPENAI_API_CONFIGS[idx]}
										pipeline={pipelineFlags[idx] ?? false}
										onSubmit={updateOpenAIHandler}
										onDelete={() => deleteConnection(type, idx)}
									/>
								{:else}
									<OllamaConnection
										bind:url={OLLAMA_BASE_URLS[idx]}
										bind:config={OLLAMA_API_CONFIGS[idx]}
										{idx}
										onSubmit={updateOllamaHandler}
										onDelete={() => deleteConnection(type, idx)}
									/>
								{/if}
							</div>
						</div>
					{:else}
						<div class="py-2 text-center text-xs text-base-500">{$i18n.t('No results found')}</div>
					{/each}
				</div>

				{#if ENABLE_OLLAMA_API}
					<div>
						<div class="mt-1 text-[0.6875rem] text-base-400 dark:text-base-600">
							{$i18n.t('settings.admin.connections.manageOllamaApiConnections.description')}
							<a
								class="font-normal underline hover:text-gray-700 dark:hover:text-gray-300"
								href="https://github.com/someone97421/open-webui-CK/issues"
								target="_blank"
							>
								{$i18n.t('Click here for help.')}
							</a>
						</div>
					</div>
				{/if}
			</AdminSettingSection>

			<AdminSettingSection
				title={$i18n.t('settings.admin.connections.sections.userConnections.title')}
			>
				<AdminSettingRow
					label={$i18n.t('settings.admin.connections.cacheBaseModelList.label')}
					description={$i18n.t('settings.admin.connections.cacheBaseModelList.description')}
					let:labelId
				>
					<div class="flex items-center gap-1.5">
						{#if connectionsConfig.ENABLE_BASE_MODELS_CACHE}
							<Tooltip content={$i18n.t('settings.admin.connections.refreshModels.label')}>
								<button
									class="flex size-6 items-center justify-center rounded-lg text-base-400 transition-colors hover:bg-base-1000/5 hover:text-base-700 disabled:cursor-not-allowed disabled:opacity-50 dark:text-base-600 dark:hover:bg-base-0/5 dark:hover:text-base-300"
									type="button"
									disabled={modelListRefreshing}
									on:click={refreshModelListHandler}
									aria-label={$i18n.t('settings.admin.connections.refreshModels.label')}
								>
									{#if modelListRefreshing}
										<Spinner className="size-3.5" />
									{:else}
										<ArrowPath className="size-4" />
									{/if}
								</button>
							</Tooltip>
						{/if}

						<Switch
							bind:state={connectionsConfig.ENABLE_BASE_MODELS_CACHE}
							on:change={async () => {
								updateConnectionsHandler();
							}}
							ariaLabelledbyId={labelId}
						/>
					</div>
				</AdminSettingRow>
			</AdminSettingSection>
		{:else}
			<div class="flex h-full justify-center">
				<div class="my-auto">
					<Spinner className="size-6" />
				</div>
			</div>
		{/if}
	</div>

	<div class="flex justify-end pt-6 text-sm font-normal">
		<button
			class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-base-900 px-2.5 text-xs font-normal text-base-0 transition hover:bg-base-1000 disabled:opacity-60 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0"
			type="submit"
		>
			{$i18n.t('Save')}
		</button>
	</div>
</form>
