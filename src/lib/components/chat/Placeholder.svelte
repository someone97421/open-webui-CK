<script lang="ts">
	import ContinueFolders from './ContinueFolders.svelte';
	import HomeMenu from './Placeholder/HomeMenu.svelte';
	import HomeWidgets from './Placeholder/HomeWidgets.svelte';
	import type { FolderDetails } from '$lib/stores/folderStates';
	import type { MachineContext } from '$lib/types';
	import type { FolderSection } from '$lib/utils/folders';
	import type { Writable } from 'svelte/store';
	import { marked } from 'marked';
	import DOMPurify from 'dompurify';

	import { getContext, createEventDispatcher } from 'svelte';
	import { blur, fade } from 'svelte/transition';

	const dispatch = createEventDispatcher();

	import { activity, activityView, activeFolders, config, user, type Model } from '$lib/stores';
	import Activity from './Activity.svelte';
	import { sanitizeResponseContent } from '$lib/utils';
	import { isArchivedProject } from '$lib/utils/projects';
	import {
		resolveLocalizedModelDescription,
		resolveLocalizedModelName
	} from '$lib/utils/localizedContent';
	import { WEBUI_API_BASE_URL } from '$lib/constants';

	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import EyeSlash from '$lib/components/icons/EyeSlash.svelte';
	import MessageInput from './MessageInput.svelte';
	import FolderPlaceholder from './Placeholder/FolderPlaceholder.svelte';
	import { getChatContext } from '$lib/components/chat/context';

	const { models: _models, temporary } = getChatContext();

	const i18n: any = getContext('i18n');

	export let createMessagePair: Function;
	export let stopResponse: Function;

	export let autoScroll = false;
	export let browserSidebarEnabled = false;
	export let machineSelectionEnabled = true;
	export let disabled = false;
	export let placeholder = '';

	export let atSelectedModel: Model | undefined;
	export let selectedModels: [''];
	export let onModelSelect: (models: string[]) => void = () => {};
	export let chatFiles: any[] = [];
	export let params: Record<string, any> = {};
	export let onParamChange: (key: string, value: unknown) => void = () => {};

	export let history;
	export let chatId = '';
	export let selectedFolder: Writable<FolderDetails | null>;
	export let showFolderOverview: boolean;
	export let folderTabActions: import('svelte').Snippet | undefined = undefined;

	export let prompt = '';
	export let files = [];
	export let machineContext: MachineContext | null = null;
	export let selectedMachineId: Pick<Writable<string | null>, 'subscribe' | 'set'>;
	export let machineSkills: Writable<any[]>;
	export let messageInput = null;
	export let autofocus = true;

	export let selectedToolIds = [];
	export let selectedSkillIds = [];
	export let selectedFilterIds = [];
	export let pendingOAuthTools = [];

	export let showCommands = false;

	export let imageGenerationEnabled = false;
	export let selectedImageModelId = '';
	export let videoGenerationEnabled = false;
	export let selectedVideoModelId = '';
	export let codeInterpreterEnabled = false;
	export let webSearchEnabled = false;
	export let toolApprovalMode = 'full';
	export let onToolApprovalModeChange: Function = () => {};
	export let oauthRedirectHandler: Function = () => {};

	export let onUpload: Function = (e) => {};
	export let onUpdate: (data?: { file?: any }) => void = () => {};
	export let onTemporaryChange: ((value: boolean) => void) | null = null;
	export let onChange = (e) => {};
	export let onWebSearchToggle: Function = () => {};
	export let messageQueue: import('$lib/stores').ChatQueuedMessage[] = [];
	export let onQueueSendNow: (id: string) => void = () => {};
	export let onQueueEdit: (id: string, content?: string | null) => void = () => {};
	export let onQueueEditStart: (id: string) => void = () => {};
	export let onQueueMove: (id: string, direction: number) => void = () => {};
	export let onQueueDelete: (id: string) => void = () => {};
	export let onSubmitNow: () => void = () => {};
	export let askUser = {
		show: false,
		questions: [],
		allowOther: true,
		timeoutMs: null,
		onConfirm: (_value: any) => {},
		onCancel: () => {}
	};

	export let dragged = false;

	// Height of the floating folder composer, so lists can scroll clear of it.
	let composerHeight = 0;
	export let folderSection: FolderSection = 'overview';
	$: folderComposer = folderSection === 'overview' || folderSection === 'chats';

	let models = [];
	export let selectedModelIdx = 0;
	let selectedModel;
	let selectedModelName = '';
	let selectedModelDescription = '';

	$: models = selectedModels.map((id) => $_models?.find((m) => m.id === id));
	$: selectedModel = atSelectedModel ?? models[selectedModelIdx];
	$: selectedModelName = resolveLocalizedModelName(selectedModel, $i18n.language);
	$: selectedModelDescription =
		$config?.license_metadata?.chat_placeholder_description ||
		resolveLocalizedModelDescription(selectedModel, $i18n.language);

	// Shared folders without write access and archived projects are read-only.
	$: folderReadOnly =
		$selectedFolder != null &&
		(isArchivedProject($selectedFolder) ||
			($user?.role !== 'admin' && $selectedFolder.user_id !== $user?.id && !$selectedFolder.write_access));
	let editing = false;
	$: if ($temporary) editing = false;
</script>

{#snippet composer(hint = '')}
	<MessageInput
		{autofocus}
		{browserSidebarEnabled}
		{machineSelectionEnabled}
		{disabled}
		{selectedMachineId}
		{machineSkills}
		{chatId}
		{onTemporaryChange}
		bind:machineContext
		bind:this={messageInput}
		{history}
		bind:selectedModels
		{onModelSelect}
		bind:chatFiles
		bind:params
		{onParamChange}
		bind:files
		bind:prompt
		bind:autoScroll
		bind:selectedToolIds
		bind:selectedSkillIds
		bind:selectedFilterIds
		bind:imageGenerationEnabled
		bind:selectedImageModelId
		bind:videoGenerationEnabled
		bind:selectedVideoModelId
		bind:codeInterpreterEnabled
		bind:webSearchEnabled
		bind:atSelectedModel
		bind:showCommands
		bind:dragged
		{pendingOAuthTools}
		{oauthRedirectHandler}
		{toolApprovalMode}
		{onToolApprovalModeChange}
		{stopResponse}
		{createMessagePair}
		placeholder={placeholder || hint}
		{onChange}
		{onUpload}
		{onUpdate}
		{messageQueue}
		{onQueueSendNow}
		{onQueueEdit}
		{onQueueEditStart}
		{onQueueMove}
		{onSubmitNow}
		{onQueueDelete}
		{askUser}
		{onWebSearchToggle}
		on:chatVariables
		on:submit={(e) => {
			dispatch('submit', e.detail);
		}}
	/>
{/snippet}

{#snippet greetingTile()}
		<div
			class="w-full shrink-0 text-3xl text-gray-800 dark:text-gray-100 text-center flex items-center gap-4"
		>
			<div class="w-full flex flex-col justify-center items-center">
				<div class="flex flex-row justify-center gap-2.5 @sm:gap-3 w-fit px-5 max-w-xl">
					<div class="flex shrink-0 justify-center">
						<div class="flex -space-x-4 mb-0.5" in:fade={{ duration: 100 }}>
							{#each models as model, modelIdx}
								<Tooltip
									content={(models[modelIdx]?.info?.meta?.tags ?? [])
										.map((tag) => tag.name.toUpperCase())
										.join(', ')}
									placement="top"
								>
									<button
										aria-hidden={models.length <= 1}
										tabindex={models.length > 1 ? 0 : -1}
										aria-label={$i18n.t('Get information on {{name}} in the UI', {
											name: models[modelIdx]?.name
										})}
										on:click={() => {
											selectedModelIdx = modelIdx;
										}}
									>
										<img
											src={`${WEBUI_API_BASE_URL}/models/model/profile/image?id=${model?.id}&lang=${$i18n.language}`}
											class=" size-9 @sm:size-10 rounded-2xl"
											aria-hidden="true"
											draggable="false"
											on:error={(e) => {
												// LICENSE covers this Open WebUI fallback logo.
												// Do not alter, remove, obscure, or replace it except as LICENSE permits:
												// https://docs.openwebui.com/license.
												e.currentTarget.src = '/favicon.png';
											}}
										/>
									</button>
								</Tooltip>
							{/each}
						</div>
					</div>

					<h2
						class=" text-2xl @sm:text-2xl line-clamp-1 flex items-center"
						in:fade={{ duration: 100 }}
					>
						{#if selectedModelName}
							<Tooltip
								as="span"
								content={selectedModelName}
								placement="top"
								className=" flex items-center "
							>
								<span class="line-clamp-1">
									{selectedModelName}
								</span>
							</Tooltip>
						{:else}
							{$i18n.t('Hello, {{name}}', { name: $user?.name })}
						{/if}
					</h2>
				</div>

				<div class="flex mt-1 mb-2">
					<div in:fade={{ duration: 100, delay: 50 }}>
						{#if selectedModelDescription}
							<Tooltip
								className=" w-fit"
								content={DOMPurify.sanitize(
									marked.parse(
										sanitizeResponseContent(selectedModelDescription).replaceAll('\n', '<br>')
									)
								)}
								allowHTML={true}
								placement="top"
							>
								<div
									class="mt-0.5 px-2 text-sm font-normal text-gray-500 dark:text-gray-400 line-clamp-2 max-w-xl markdown"
								>
									{@html DOMPurify.sanitize(
										marked.parse(
											sanitizeResponseContent(selectedModelDescription).replaceAll('\n', '<br>')
										)
									)}
								</div>
							</Tooltip>

							{#if models[selectedModelIdx]?.info?.meta?.user && (!models[selectedModelIdx]?.info?.meta?.user.community || $config?.features.enable_community_sharing)}
								<div class="mt-0.5 text-sm font-normal text-gray-400 dark:text-gray-500">
									{$i18n.t('By')}
									{#if models[selectedModelIdx]?.info?.meta?.user.community}
										<a
											href="https://openwebui.com/m/{models[selectedModelIdx]?.info?.meta?.user
												.username}"
											>{models[selectedModelIdx]?.info?.meta?.user.name
												? models[selectedModelIdx]?.info?.meta?.user.name
												: `@${models[selectedModelIdx]?.info?.meta?.user.username}`}</a
										>
									{:else}
										{models[selectedModelIdx]?.info?.meta?.user.name}
									{/if}
								</div>
							{/if}
						{/if}
					</div>
				</div>
			</div>
		</div>
{/snippet}

{#snippet composerTile()}
	<!-- With the space the message box has at its own sides and below, this is the padding of a widget's page
		(artifact_page.js), so its edges line up with what other widgets show. The name of a mentioned model goes above it. -->
	<div class="relative px-0.5 text-base font-normal {atSelectedModel ? 'pt-4' : 'pt-2'}">
		<!-- Soft halo, like the denser fade around the in-chat composer, so it doesn't float on a vivid background. -->
		<div
			aria-hidden="true"
			class="pointer-events-none absolute -inset-x-8 -inset-y-3 rounded-[3rem] bg-base-0/40 blur-2xl dark:hidden"
		></div>
		<div class="relative">
			{@render composer($i18n.t('How can I help you today?'))}
		</div>
	</div>
{/snippet}

{#snippet activityList(limit: number)}
	<!-- Folders lead back to saved work, so a temporary chat leaves them out. They take half the rows at most. -->
	{@const folderCount = $temporary ? 0 : Math.min($activeFolders.length, Math.floor(limit / 2))}
	{#snippet folders()}
		<ContinueFolders limit={folderCount} />
	{/snippet}
	<Activity items={$activity ?? []} showIdentifier limit={limit - folderCount} top={folderCount ? folders : undefined} />
{/snippet}

<div
	class="w-full {showFolderOverview
		? 'flex h-full min-h-0 flex-col overflow-hidden'
		: 'm-auto max-w-[58rem] px-1 md:@3xl:px-20 overflow-x-clip py-24'} text-center"
>
	<!-- In a folder, temporary mode shows on the composer alone. -->
	{#if $temporary && !$selectedFolder}
		<Tooltip
			content={$i18n.t("This chat won't appear in history and your messages will not be saved.")}
			className="w-full flex justify-center mb-0.5"
			placement="top"
		>
			<div class="flex items-center gap-1.5 text-gray-500 text-xs my-1 w-fit">
				<EyeSlash strokeWidth="2" className="size-3.5" />{$i18n.t('Temporary Chat')}
			</div>
		</Tooltip>
	{/if}

	{#if showFolderOverview && $selectedFolder}
		<div
			class="relative min-h-0 w-full flex-1"
			style="--folder-composer-space: {folderReadOnly || !folderComposer ? 0 : composerHeight}px"
		>
			<FolderPlaceholder
				folder={$selectedFolder}
				readOnly={folderReadOnly}
				bind:folderTabActions
				bind:folderSection
				onNewChat={() => messageInput?.focus()}
			/>

			{#if !folderReadOnly}
				<!-- Same mount as the in-chat composer, floating over the list and board. -->
				<div
					class="pointer-events-none absolute inset-x-0 bottom-0 bg-linear-to-t from-white from-40% to-transparent pt-8 pb-2 text-left dark:from-gray-900 {dragged
						? 'z-0'
						: 'z-10'}"
					class:hidden={!folderComposer}
					bind:clientHeight={composerHeight}
				>
					<div class="pointer-events-auto">
						{@render composer()}
					</div>
				</div>
			{/if}
		</div>
	{:else}
		{#if $selectedFolder}
			{@render greetingTile()}
			{#if !folderReadOnly}{@render composerTile()}{/if}
		{:else}
		<div class="-mx-0.5">
			<HomeWidgets
				{editing}
				greeting={greetingTile}
				composer={composerTile}
				activity={activityList}
			/>
		</div>

		{#if !$temporary}
			<!-- Always in the pane's corner, away from everything. -->
			<div class="absolute end-3 bottom-3">
				<HomeMenu bind:editing onAsk={(text) => messageInput?.setText(text)} />
			</div>
		{/if}
		{/if}
	{/if}
</div>
