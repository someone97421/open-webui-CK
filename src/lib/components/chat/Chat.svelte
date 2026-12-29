<script lang="ts">
	import { getAccessToken, hasSession, clearAccessToken } from '$lib/stores/session';
	import { resolveToolApprovalMode } from '$lib/utils/toolPermissions';
	import { isInlineMedia } from '$lib/utils/mediaAttachments';
	import type { AppLayoutContext, MachineContext } from '$lib/types';
	import { setChatContext } from './context';
	import {
		estimateRequestTokens,
		captureUsageCheckpoint,
		getContextBreakdown
	} from '$lib/utils/contextUsage';
	import { v4 as uuidv4 } from 'uuid';
	import { toast } from 'svelte-sonner';

	import { getContext, setContext, onDestroy, onMount, tick } from 'svelte';
	import { darkAppearance } from '$lib/utils/chatAppearance';
	import ChatWallpaper from '$lib/components/common/ChatWallpaper.svelte';
	import { fade } from 'svelte/transition';
	const i18n: Writable<i18nType> = getContext('i18n');
	const appLayout = getContext<AppLayoutContext | undefined>('appLayout');

	import { goto, beforeNavigate, afterNavigate } from '$app/navigation';
	import { page } from '$app/stores';

	import { get, writable, type Unsubscriber, type Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { WEBUI_BASE_URL } from '$lib/constants';
	import equal from 'fast-deep-equal';

	import {
		chatId as _chatId,
		config,
		type Model,
		models as _models,
		tags as allTags,
		settings,
		chatAppearance,
		showSidebar,
		WEBUI_NAME,
		banners,
		user,
		socket,
		showTabs as _showTabs,
		chatTabRequest,
		newChatPrompt,
		openEmbeddedChatIds,
		temporaryChat as _temporaryChat,
		mobile,
		chatTitle as _chatTitle,
		tools,
		skills,
		machineSkills as _machineSkills,
		machines,
		functions,
		selectedFolder as _selectedFolder,
		folders,
		teams,
		showEmbeds as _showEmbeds,
		selectedMachineId as _selectedMachineId,
		showFileNavPath,
		showFileNavDir,
		chatRequestQueues,
		chatDirectInputAttempts,
		chatRecoveredDrafts,
		desktopEvent
	} from '$lib/stores';
	import { refreshChatList, refreshFolderChatLists, setChatTitle } from '$lib/stores/chatList';
	import { updateFolderById } from '$lib/apis/folders';
	import {
		isCancelledFolderRequest,
		findFolderChat,
		loadFolderDetails,
		updateFolderChatLists,
		updateFolderDetails,
		type FolderDetails
	} from '$lib/stores/folderStates';
	import { closeChatTabs } from '$lib/stores/chatViewStates';
	import {
		cacheChat,
		cachedChats,
		getCachedChat,
		pendingChatRequest,
		requestChat
	} from '$lib/stores/chatCache';

	import { WEBUI_API_BASE_URL } from '$lib/constants';

	import {
		resolveDefaultModelIds,
		convertMessagesToHistory,
		copyToClipboard,
		createMessagesList,
		getDeepestChildId,
		sanitizeHistory,
		getPromptVariables,
		processDetails,
		removeAllDetails,
		getCodeBlockContents,
		displayFileHandler,
		isRasterImageContentType
	} from '$lib/utils';
	import { createTemporaryChatId, isSavedChatId, isTemporaryChatId } from '$lib/utils/chatId';
	import { announce } from '$lib/utils/announce';
	import { addChatMessagesById } from '$lib/apis/chats';
	import { readInlineChips, rebaseInlineChips, type InlineChipRange } from '$lib/utils/inlineChips';
	import { registerTemporaryChat } from '$lib/apis/machines';
	import { canUseTemporaryChats } from '$lib/utils/settings-access';
	import { resumeTemporaryChat } from '$lib/apis';
	import { getFolderById, getFolderAttachments, type FolderAttachments } from '$lib/apis/folders';
	import {
		attachmentOverrides, freezeAttachmentDefaults, effectiveAttachments, updateAttachmentDelta, skillAvailable,
		toolAvailable, scopedSkills, canonicalSkillId, canonicalSkillIds,
		runtimeAttachmentCapabilities, defaultAttachmentPolicy, type AttachmentPolicy, type SkillMode
	} from '$lib/utils/skillPolicy';
	import { projectSkillContext } from './skillCatalog';
	import { listSkillPackages } from '$lib/apis/skills';
	import { getAccessibleProjectTerminals, getFolderProject, isProjectModelCompatible } from '$lib/utils/projects';
	import {
		applyResponseStreamEvent,
		getOutputText,
		getPendingAskUserFromMessage,
		setOutputText
	} from './Messages/structuredOutput';

	import {
		archiveChatById,
		compactChatById,
		createNewChat,
		deleteChatById,
		forkChatById,
		getAllTags,
		fetchChatById,
		getChatById,
		importChats,
		resolveChatMessageToolCall,
		promoteQuickChat,
		updateChatById,
		updateChatParams,
		updateChatFolderIdById
	} from '$lib/apis/chats';
	import {
		resolveMachineTarget,
		type MachineServer,
		setCwd,
		type FilesystemFile
	} from '$lib/apis/machines';
	import { generateOpenAIChatCompletion, getErrorMessage } from '$lib/apis/openai';
	import { processUrl, processWebSearch } from '$lib/apis/retrieval';
	import {
		getAndUpdateUserLocation,
		getUserInfoById,
		getUserSettings,
		updateUserSettings
	} from '$lib/apis/users';
	import {
		generateTitle,
		generateQueries,
		chatAction,
		generateMoACompletion,
		cancelRun,
		cancelRunsByChatId,
		getRunIdsByChatId,
		submitTaskInput,
		getTaskInputStatus
	} from '$lib/apis';
	import { getTools } from '$lib/apis/tools';
	import { uploadFile } from '$lib/apis/files';
	import { createOpenAITextStream } from '$lib/apis/streaming';
	import { getFunctions } from '$lib/apis/functions';
	import { initiateOAuthRedirect } from '$lib/apis/configs';

	import Banner from '../common/Banner.svelte';
	import MessageInput from '$lib/components/chat/MessageInput.svelte';
	import { browserRequestContext } from '$lib/utils/browserSidebar';
	import Messages from '$lib/components/chat/Messages.svelte';
	import Navbar from '$lib/components/chat/Navbar.svelte';
	import { createChatThreads } from './threads';
	import ChatCheck from '../icons/ChatCheck.svelte';
	import ChatStatus from './ChatStatus.svelte';
	import Sparkles from '$lib/components/layout/Sidebar/icons/Sparkles.svelte';
	import Tabs from './Tabs.svelte';
	import Team from '$lib/components/teams/Team.svelte';
	import EventConfirmDialog from '../common/ConfirmDialog.svelte';
	import ElicitationDialog from './ElicitationDialog.svelte';
	import DeleteConfirmDialog from '../common/ConfirmDialog.svelte';
	import WebSearchConfirmDialog from '../common/ConfirmDialog.svelte';
	import Placeholder from './Placeholder.svelte';
	import FilesOverlay from './MessageInput/FilesOverlay.svelte';
	import NotificationToast from '../NotificationToast.svelte';
	import Spinner from '../common/Spinner.svelte';
	import Modal from '../common/Modal.svelte';
	import { isEmbedWindow } from '../common/FullHeightIframe.svelte';
	import Tooltip from '../common/Tooltip.svelte';
	import Sidebar from '../icons/Sidebar.svelte';
	import Image from '../common/Image.svelte';
	import XMark from '../icons/XMark.svelte';
	import ChevronDown from '../icons/ChevronDown.svelte';
	import EmbeddedChatHistoryDropdown from './EmbeddedChatHistoryDropdown.svelte';
	import ChatMenu from '$lib/components/layout/Navbar/Menu.svelte';
	import ShareChatModal from './ShareChatModal.svelte';
	import EllipsisHorizontal from '../icons/EllipsisHorizontal.svelte';
	import InputVariablesModal from './MessageInput/InputVariablesModal.svelte';
	import {
		CHAT_TERMINAL_UNAVAILABLE,
		isMachine,
		isMachineRef,
		machineEventName,
		machineIdOf,
		metaMachineIdOf,
		type ChatMachineMode
	} from '$lib/utils/machines';

	export let chatIdProp = '';
	export let initialPage = '';
	let mainChatHref = '/';
	// A team's page fills the main tab, as a folder's does.
	$: mainTeamId =
		!embedded && $page.route.id === '/(app)/teams/[id]' ? ($page.params.id ?? null) : null;
	$: mainTeam = $teams.find((team) => team.id === mainTeamId);
	// Unsaved chats have no /c/ page, so they keep the new-chat address set by initNewChat.
	$: if (isSavedChatId($chatId)) mainChatHref = `/c/${$chatId}`;
	export let embedded = false;
	export let sidebarWallpaper: string | null = null;
	export let tabbed = false;
	// A chat in a background tab must not take focus, or focusing it makes it the active tab.
	export let tabActive = true;
	const chatId = embedded ? writable('') : _chatId;
	const chatTitle = embedded ? writable('') : _chatTitle;
	const temporaryChat = embedded ? writable(false) : _temporaryChat;
	export const isTemporary = () => get(temporaryChat);
	const isTemporaryEnforced = () =>
		$user?.role !== 'admin' &&
		!!$user?.permissions?.chat?.temporary &&
		!!$user?.permissions?.chat?.temporary_enforced;
	const selectedFolder = embedded ? writable<FolderDetails | null>(null) : _selectedFolder;
	let projectNewChat = false;
	$: showFolderOverview = !!$selectedFolder && !projectNewChat;
	const showTabs = embedded ? writable(get(_showTabs)) : _showTabs;
	const showEmbeds = embedded ? writable(false) : _showEmbeds;
	const selectedMachineId = tabbed ? writable(get(_selectedMachineId)) : _selectedMachineId;
	const machineSkills = tabbed ? writable<any[]>([]) : _machineSkills;
	const models = tabbed ? writable(get(_models)) : _models;
	setChatContext({
		chatId,
		models,
		temporary: temporaryChat,
		submitPrompt: (prompt) => submitHandler(prompt),
		getCurrentDirectory: (machineId) => tabs?.getCurrentDirectory(machineId)
	});
	setContext('selectedMachineId', selectedMachineId);
	export let embeddedTitle = '';
	export let embeddedChats = [];
	export let embeddedDraftKey = '';
	export let embeddedDraft: {
		machineId?: string | null;
		machineContext?: MachineContext | null;
		taskId?: string | null;
		chatVariables?: Record<string, any>;
		submit?: boolean;
		selectedModels: string[];
		params: Record<string, any>;
		attachment_overrides?: typeof attachment_overrides;
		input_controls?: typeof inputControls;
		history: typeof history;
		chatFiles: any[];
		temporary: boolean;
		prompt: string;
		chips?: InlineChipRange[];
		files: any[];
	} | null = null;
	export let initialPrompt = '';
	export let initialChips: InlineChipRange[] | undefined = undefined;
	export let parentChatId = '';
	export let draftTitle = '';
	export let draftFolderId: string | null = null;
	let draftTaskId: string | null = null;
	export let suggestedPrompts = [];
	export let selectedText = '';
	export let notePageId = '';
	export let noteFiles = [];
	export let onBeforeNoteSubmit: (() => Promise<void>) | null = null;
	export let onInsertToNote: ((content: string) => void) | null = null;
	export let onCloseEmbedded: (() => void) | null = null;
	// Collapsed embedded chats render only the composer; the host expands them on demand.
	export let embeddedCollapsed = false;
	export let onCollapseEmbedded: (() => void) | null = null;
	// Pads the header and messages when the host draws the composer flush to its frame.
	export let embeddedInset = false;
	export let onNewEmbeddedChat: (() => void | Promise<void>) | null = null;
	export let onCreateEmbeddedChat:
		| ((chat: {
				models: string[];
				params: Record<string, any>;
				variables: Record<string, any>;
		  }) => any | Promise<any>)
		| null = null;
	export let onSelectEmbeddedChat: ((chatId: string) => void | Promise<void>) | null = null;
	export let onDeleteEmbeddedChat: ((chatId: string) => void | Promise<void>) | null = null;
	export let onEmbeddedChatTitle: ((chatId: string, title: string) => void | Promise<void>) | null =
		null;
	// The HTML and SVG found in this chat's answers. An embedded chat can open them only
	// through onOpenPreview; the main chat opens them in its own tabs.
	export let previews: Writable<{ type: string; content: string }[]> = writable([]);
	export let onOpenPreview: ((code?: string) => void) | null = null;

	let loading = true;
	const instanceId = uuidv4();
	const messagesContainerId = embedded ? `note-messages-${instanceId}` : 'messages-container';
	const inputId = embedded ? `note-chat-input-${instanceId}` : 'chat-input';
	$: chatContainerId = embedded ? `note-chat-container-${instanceId}` : 'chat-container';
	$: messageInputDropzoneId = embedded ? `note-chat-input-dropzone-${instanceId}` : 'chat-pane';
	$: dropzoneId = tabbed ? chatContainerId : messageInputDropzoneId;
	const onTemporaryChange = tabbed
		? (value: boolean) => {
				if (!processing) temporaryChat.set(value);
			}
		: embedded
			? null
			: async (value: boolean) => {
					// The URL keeps a choice that differs from the default across reloads.
					const search =
						value === ($settings?.temporaryChatByDefault ?? false)
							? ''
							: `?temporary-chat=${value}`;
					if (location.pathname !== '/' && !location.pathname.startsWith('/folders/')) {
						await goto(`/${search}`);
						return;
					}
					window.history.replaceState(window.history.state, '', `${location.pathname}${search}`);
					if ($chatId) await initNewChat({ temporary: value });
					else temporaryChat.set(value);
				};


	export let messageInput: MessageInput | undefined = undefined;
	let messagesRef: Messages | undefined;

	let autoScroll = true;
	let processing = '';
	let messagesContainerElement: HTMLDivElement;
	$: lastScrollTop = messagesContainerElement?.scrollTop ?? 0;
	let lastScrollHeight: number = 0;
	let userScrolled: boolean = false;
	$: isNearTop = lastScrollTop <= 100;

	let showEventConfirmation = false;
	let pendingUrlActions: { urls: string[] } | null = null;
	let eventConfirmationTitle = '';
	let eventConfirmationMessage = '';
	let eventConfirmationInput = false;
	let eventConfirmationInputPlaceholder = '';
	let eventConfirmationInputValue = '';
	let eventConfirmationInputType = '';
	let eventConfirmationInputOptions: ({ label?: string; value: string } | string)[] = [];
	let eventCallback: (value: any) => void = () => {};
	let eventInteractionId: string | null = null;
	type BrowserInteraction = {
		id: string;
		messageId: string;
		type: string;
		data: any;
		callback: (value: any) => void;
	};
	let browserInteractions: BrowserInteraction[] = [];
	let browserApprovalMode: string | null = null;
	$: browserInteraction = browserInteractions[0];

	const resolveBrowserInteraction = (interaction: BrowserInteraction, value: any) => {
		if (!browserInteractions.includes(interaction)) return;
		browserInteractions = browserInteractions.filter((item) => item !== interaction);
		interaction.callback(value);
	};

	const cancelBrowserInteractions = () => {
		browserApprovalMode = null;
		for (const interaction of browserInteractions) {
			resolveBrowserInteraction(interaction, { status: 'cancelled', answers: {} });
		}
	};

	let selectedModels = [''];
	let selectedModelIdx = 0;
	$: selectedModelIdx = Math.max(0, selectedModels.length - 1);
	$: contextBackground = ($selectedFolder as { meta?: { background_image_url?: string } } | null)?.meta
		?.background_image_url || atSelectedModel?.info?.meta?.background_image_url ||
		($models ?? []).find((model) => model.id === selectedModels[selectedModelIdx])?.info?.meta
			?.background_image_url;
	$: siteBackground = $config?.ui?.default_interface_settings?.backgroundImageUrl;
	$: appearance = (!embedded || tabbed) && !mainTeamId ? $chatAppearance : null;
	// enabled 只控制个人图片，通用样式适用于实际选中的任意背景。
	$: personalBackground = !appearance?.enabled
		? null
		: appearance.separateDark && $darkAppearance
			? appearance.darkImageUrl
			: appearance.hasLightImage ? $settings.backgroundImageUrl : null;
	$: selectedBackground = (appearance?.override && personalBackground) || contextBackground ||
		personalBackground || (!$settings?.chatAppearance ? $settings?.backgroundImageUrl : null) ||
		(typeof siteBackground === 'string' ? siteBackground : null) || $config?.license_metadata?.background_image_url;
	// 项目标签和分屏聊天共用外层画布，避免重复叠加两层背景。
	$: chatVisible = !fullWidthTabs || mainChatActive || chatTabVisible;
	$: wallpaper = !embedded && chatVisible && appearance ? selectedBackground : null;
	$: sidebarWallpaper = appearance?.sidebar && wallpaper ? wallpaper : null;
	// 未设置个性化时保留原有渐变遮罩。
	$: backgroundImage = !embedded && !appearance ? selectedBackground : null;

	let atSelectedModel: Model | undefined;
	let selectedModelIds: string[] = [];
	$: if (atSelectedModel !== undefined) {
		selectedModelIds = [atSelectedModel.id];
	} else {
		selectedModelIds = selectedModels;
	}
	let serverContextUsage = null;
	let contextUsage = null;

	const normalizeSelectedModels = (
		modelIds: string[] = [],
		projectMode = !!readProject($selectedFolder ?? activeFolder)
	) => {
		const modelCatalog = $models ?? [];
		const selected = resolveDefaultModelIds(
			projectMode ? modelCatalog.filter(isProjectModelCompatible) : modelCatalog,
			modelIds,
			$settings?.models,
			$config?.default_models?.split(','),
			$config?.fallback_default_models?.split(',')
		);
		return selected.length ? selected : [''];
	};

	$: {
		const modelSearchParam =
			$page.url.searchParams.get('models') || $page.url.searchParams.get('model');

		if (
			chatIdProp === '' &&
			($models ?? []).length > 0 &&
			!selectedModels?.some((modelId) => modelId) &&
			!modelSearchParam
		) {
			const fallbackModels = normalizeSelectedModels(selectedModels, !!project);
			if (!equal(fallbackModels, selectedModels)) {
				selectedModels = fallbackModels;
				if (!loading && !modelDefaults) setDefaults();
			}
		}
	}

	$: contextCompactionEnabled = Boolean($config?.features?.enable_context_compaction);

	const getContextThreshold = (
		modelId: string | undefined,
		models: Model[],
		params: { compact_token_threshold?: unknown }
	) => {
		const model = models.find((item) => item.id === modelId);
		const threshold = Number(
			model?.info?.params?.compact_token_threshold ?? params?.compact_token_threshold
		);
		return Number.isFinite(threshold) && threshold > 0 ? threshold : null;
	};

	// Same source as ProviderDetails.svelte.
	const getContextWindow = (modelId: string | undefined, models: Model[]) => {
		// Provider fields are not on the Model type.
		const model: any = models.find((item) => item.id === modelId);
		const value = (model?.openai ?? model)?.context_length;
		return Number.isSafeInteger(value) && value > 0 ? value : null;
	};

	const getContextUsage = (
		chatHistory: typeof history,
		system: string,
		threshold: number | null,
		contextWindow: number | null
	) => {
		if (!chatHistory?.currentId) {
			return null;
		}

		const messages = createMessagesList(chatHistory, chatHistory.currentId);
		const estimatedTokens = estimateRequestTokens(messages, system);

		return {
			tokens: estimatedTokens,
			estimated_tokens: estimatedTokens,
			threshold,
			percent: threshold > 0 ? Math.max(0, Math.round((estimatedTokens / threshold) * 100)) : null,
			breakdown: getContextBreakdown(messages, estimatedTokens),
			context_window: contextWindow,
			source: 'estimated'
		};
	};

	$: contextThreshold = contextCompactionEnabled
		? (getContextThreshold(
				atSelectedModel?.id ?? selectedModels.find((id) => id),
				$models ?? [],
				params
			) ??
			serverContextUsage?.threshold ??
			null)
		: null;
	$: contextWindow = getContextWindow(
		atSelectedModel?.id ?? selectedModels.find((id) => id),
		$models ?? []
	);
	$: contextUsage =
		getContextUsage(history, $settings?.system ?? '', contextThreshold, contextWindow) ??
		(contextCompactionEnabled ? serverContextUsage : null);
	$: embeddedHeaderTitle = embeddedTitle || $chatTitle || $i18n.t('Chat');

	let selectedToolIds: string[] = [];
	let selectedSkillIds: string[] = [];
	let attachment_overrides = attachmentOverrides();
	let previousSkillIds: string[] = [];
	let previousToolIds: string[] = [];
	let attachmentsInitialized = false;
	let defaultsFolderId: string | null | undefined;
	let draftDefaultsKey = '';
	const folderDefaultsKey = (folder: any) => JSON.stringify([
		folder?.id ?? null, folder?.data?.model_ids ?? [], folder?.data?.skill_ids ?? null,
		folder?.data?.tool_ids ?? null, folder?.data?.params ?? {}
	]);
	const attachmentPolicy = writable<AttachmentPolicy>(defaultAttachmentPolicy);
	setContext('attachmentPolicy', attachmentPolicy);
	let folderAttachments: FolderAttachments | null = null;
	let attachmentMode: SkillMode = 'chat';
	let attachmentFolderKey = '';
	let attachmentRequest = 0;
	let attachmentsLoading = false;
	let folderAttachmentsRequest: Promise<void>;
	const loadFolderAttachments = async (folder: any, key: string) => {
		attachmentFolderKey = key;
		const request = ++attachmentRequest;
		folderAttachments = null;
		attachmentsLoading = !!folder?.id;
		if (!folder?.id) return;
		try {
			const result = await getFolderAttachments(getAccessToken(), folder.id);
			if (request !== attachmentRequest) return;
			folderAttachments = result;
			folderModeError = false;
		} catch (error) {
			if (request !== attachmentRequest) return;
			if ((error as any)?.status === 404 && $chatId && !readProject(folder)) {
				chatFolder = null;
				chatFolderChatId = $chatId;
				folderModeError = false;
			} else {
				folderModeError = true;
				toast.error(`${error}`);
			}
		} finally {
			if (request === attachmentRequest) attachmentsLoading = false;
		}
	};
	const folderAttachmentSignature = (folder: any, allFolders: any[]) => {
		const chain = [];
		const seen = new Set<string>();
		while (folder && !seen.has(folder.id)) {
			seen.add(folder.id);
			chain.push([folder.id, folder.parent_id, folder.updated_at, folder.data]);
			folder = folder.parent_id ? allFolders.find((item) => item.id === folder.parent_id) : null;
		}
		return JSON.stringify(chain);
	};
	$: attachmentFolderSignature = folderAttachmentSignature(activeFolder, $folders ?? []);
	$: if (attachmentFolderSignature !== attachmentFolderKey) {
		folderAttachmentsRequest = loadFolderAttachments(activeFolder, attachmentFolderSignature);
	}
	$: attachmentMode = folderAttachments?.mode ?? (project ? 'project' : 'chat');
	$: attachmentModels = selectedModelIds.map((id) => $models?.find((model) => model.id === id)).filter(Boolean);
	$: attachmentCaps = runtimeAttachmentCapabilities(attachmentModels, $config, $user, attachmentMode,
		{ web_search: webSearchActive, image_generation: imageGenerationEnabled, code_interpreter: codeInterpreterEnabled },
		{ ...$settings?.params, ...params }, !!$socket?.id, chat?.meta?.internal === true && chat?.meta?.type === 'note');
	$: attachmentMachineAvailable = attachmentMode === 'project' && !!modeMachineId && attachmentCaps.terminal !== false && machineCatalogAvailable;
	async function withConnectionHint<T>(task: Promise<T>, signal: AbortSignal, text = '正在连接工作区…') {
		let id: string | number | undefined;
		const timer = setTimeout(() => {
			if (!signal.aborted) id = toast.loading(text, { duration: Infinity });
		}, 350);
		let cancel: () => void;
		const cancelled = new Promise<undefined>((resolve) => {
			cancel = () => resolve(undefined);
			if (signal.aborted) cancel();
			else signal.addEventListener('abort', cancel, { once: true });
		});
		try {
			return await Promise.race([task, cancelled]);
		} finally {
			signal.removeEventListener('abort', cancel!);
			clearTimeout(timer);
			if (id !== undefined) toast.dismiss(id);
		}
	}
	let skillCatalogKey = '';
	let skillCatalogRequest: AbortController | undefined;
	let pendingCatalog: Promise<void> | null = null;
	let pendingLocalCatalog: Promise<void> | null = null;
	let catalogFolderId: string | undefined;
	let machineCatalogAvailable = false;
	const refreshSkillCatalog = (key: string, policy: Partial<AttachmentPolicy>) => {
		if (key === skillCatalogKey) return;
		skillCatalogKey = key;
		skillCatalogRequest?.abort();
		skillCatalogRequest = new AbortController();
		const { signal } = skillCatalogRequest;
		machineCatalogAvailable = false;
		machineSkills.set([]);
		const onError = (error: unknown) => {
			if (signal.aborted) return;
			skillCatalogKey = '';
			console.error('[skill catalog]', error);
		};
		pendingLocalCatalog = listSkillPackages(getAccessToken(), {}, '', signal).then((result) => {
			if (!signal.aborted) skills.set(result.items);
		}).catch(onError).finally(() => {
			if (!signal.aborted) pendingLocalCatalog = null;
		});
		const context = projectSkillContext(policy);
		pendingCatalog = context ? listSkillPackages(getAccessToken(), { ...context, source: 'terminal' }, '', signal)
			.then((result) => {
				if (signal.aborted) return;
				machineSkills.set(result.items.filter((skill) => skill.source === 'terminal'));
				machineCatalogAvailable = result.statuses.some((status) => status.source === 'terminal' && status.available === true);
				if (!machineCatalogAvailable) skillCatalogKey = '';
			}).catch(onError).finally(() => {
				if (!signal.aborted) pendingCatalog = null;
			}) : null;
	};
	onDestroy(() => { attachmentRequest += 1; skillCatalogRequest?.abort(); });
	// 分组解析期间不请求临时的全局目录；仅实际查询范围变化时重新读取。
	$: if (catalogFolderId !== activeFolder?.id) {
		catalogFolderId = activeFolder?.id;
		skillCatalogRequest?.abort();
		skillCatalogKey = '';
		pendingCatalog = null;
		pendingLocalCatalog = null;
		machineCatalogAvailable = false;
		machineSkills.set([]);
	}
	$: if (!loading && !attachmentsLoading && !folderModeError) {
		const key = JSON.stringify([attachmentMode, folderAttachments?.project_id, project?.terminal_id, attachmentCaps.terminal !== false]);
		refreshSkillCatalog(key,
			{ mode: attachmentMode, projectId: folderAttachments?.project_id, terminalId: project?.terminal_id, capabilities: attachmentCaps });
	}
	$: modelSkillDefaults = attachmentModels.flatMap((model) => model.info?.meta?.skillIds ?? []);
	$: modelToolDefaults = attachmentModels.flatMap((model) => model.info?.meta?.toolIds ?? ($settings as any)?.tools ?? []);
	$: attachmentPolicy.set({
		mode: attachmentMode, capabilities: attachmentCaps, machineAvailable: attachmentMachineAvailable,
		projectId: folderAttachments?.project_id, terminalId: project?.terminal_id,
		skillSources: Object.fromEntries([...modelSkillDefaults.map((id) => [canonicalSkillId(id, scopedSkills($skills ?? [], $machineSkills ?? [])), '模型默认']), ...(folderAttachments?.skill_ids ?? []).map((id) => [canonicalSkillId(id, scopedSkills($skills ?? [], $machineSkills ?? [])), `分组默认：${folderAttachments?.skill_source_id ?? ''}`])]),
		toolSources: Object.fromEntries([...modelToolDefaults.map((id) => [id, '模型默认']), ...(folderAttachments?.tool_ids ?? []).map((id) => [id, `分组默认：${folderAttachments?.tool_source_id ?? ''}`])])
	});
	$: if (!loading && !folderModeError && !attachmentsLoading && selectedModelIds.some(Boolean) && attachmentModels.length === selectedModelIds.length) {
		if (attachmentsInitialized) {
			const next = {
				...attachment_overrides,
				skills: updateAttachmentDelta(attachment_overrides.skills, previousSkillIds, selectedSkillIds),
				tools: updateAttachmentDelta(attachment_overrides.tools, previousToolIds, selectedToolIds)
			};
			if (!equal(next, attachment_overrides)) attachment_overrides = next;
		}
		const catalog = scopedSkills($skills ?? [], $machineSkills ?? []);
		const normalized = {
			...attachment_overrides,
			skills: { added: canonicalSkillIds(attachment_overrides.skills.added, catalog), removed: canonicalSkillIds(attachment_overrides.skills.removed, catalog) }
		};
		if (!equal(normalized, attachment_overrides)) attachment_overrides = normalized;
		const migrateLegacy = !!$chatId && chat?.id === $chatId && !attachment_overrides.defaults;
		const frozen = freezeAttachmentDefaults(attachment_overrides,
			canonicalSkillIds(migrateLegacy ? [...modelSkillDefaults, ...(folderAttachments?.skill_ids ?? [])]
				: folderAttachments?.skill_source_id ? folderAttachments.skill_ids : modelSkillDefaults, catalog),
			migrateLegacy ? [...modelToolDefaults, ...(folderAttachments?.tool_ids ?? [])]
				: folderAttachments?.tool_source_id ? folderAttachments.tool_ids : modelToolDefaults);
		if (!equal(frozen, attachment_overrides)) attachment_overrides = frozen;
		const nextSkills = effectiveAttachments(canonicalSkillIds(attachment_overrides.defaults!.skills, catalog), attachment_overrides.skills)
			.filter((id) => skillAvailable(catalog.find((skill) => skill.id === id), attachmentMode, attachmentCaps, attachmentMachineAvailable));
		const nextTools = effectiveAttachments(attachment_overrides.defaults!.tools, attachment_overrides.tools)
			.filter((id) => toolAvailable(($tools ?? []).find((tool) => tool.id === id), attachmentCaps));
		previousSkillIds = nextSkills;
		previousToolIds = nextTools;
		if (!equal(selectedSkillIds, nextSkills)) selectedSkillIds = nextSkills;
		if (!equal(selectedToolIds, nextTools)) selectedToolIds = nextTools;
		attachmentsInitialized = true;
	}
	let selectedFilterIds: string[] = [];
	let pendingOAuthTools: { id: string; name: string; serverId: string; authType: string | null }[] =
		[];

	let imageGenerationEnabled = false;
	let selectedImageModelId = '';
	let videoGenerationEnabled = false;
	let selectedVideoModelId = '';
	let webSearchEnabled = false;
	let codeInterpreterEnabled = false;
	$: inputControls = {
		selectedFilterIds, webSearchEnabled, imageGenerationEnabled, selectedImageModelId,
		videoGenerationEnabled, selectedVideoModelId, codeInterpreterEnabled
	};
	export const captureInputState = () => structuredClone({
		selectedModels, params, attachment_overrides, input_controls: inputControls,
		chips: messageInput?.getInlineChips(prompt)
	});
	const restoreInputControls = (value: any) => {
		if (!value || typeof value !== 'object') return;
		if (Array.isArray(value.selectedFilterIds)) selectedFilterIds = [...new Set<string>(value.selectedFilterIds.filter((id: unknown): id is string => typeof id === 'string'))];
		if (typeof value.webSearchEnabled === 'boolean') webSearchEnabled = value.webSearchEnabled;
		if (typeof value.imageGenerationEnabled === 'boolean') imageGenerationEnabled = value.imageGenerationEnabled;
		if (typeof value.videoGenerationEnabled === 'boolean') videoGenerationEnabled = value.videoGenerationEnabled;
		if (typeof value.selectedImageModelId === 'string') selectedImageModelId = value.selectedImageModelId;
		if (typeof value.selectedVideoModelId === 'string') selectedVideoModelId = value.selectedVideoModelId;
		if (typeof value.codeInterpreterEnabled === 'boolean') codeInterpreterEnabled = !project && !terminalChat && value.codeInterpreterEnabled;
	};
	let chatFolder: any = null;
	let chatFolderChatId = '';
	let folderModeError = false;
	const readProject = (folder: any) =>
		getFolderProject(folder) ?? getFolderProject({ project: folder?.project });
	const chatMode = writable<ChatMachineMode>({ project: null, terminalChat: false, machineId: null, ready: false });
	setContext('chatMode', chatMode);
	$: activeFolder = $chatId
		? chatFolderChatId === $chatId ? (($folders ?? []).find((folder) => folder.id === chatFolder?.id) ?? chatFolder) : null
		: $selectedFolder;
	$: project = folderAttachments?.mode === 'project'
		? { version: 1 as const, archived: readProject(activeFolder)?.archived ?? false, terminal_id: folderAttachments.terminal_id!, id: folderAttachments.project_id }
		: readProject(activeFolder);
	$: terminalChat = !project && !embedded && !tabbed && !$temporaryChat && !isTemporaryChatId($chatId) &&
		($user?.role === 'admin' || $user?.role === 'user') &&
		($chatId
			? chat?.id === $chatId && chat.user_id === $user?.id && !chat.meta?.internal && chat.meta?.workspace_engine === 'terminal'
			: ($settings?.chatWorkspaceEngine ?? $config?.features?.chat_workspace_engine) === 'terminal');
	$: accessibleChatMachines = $config?.features?.enable_tool_servers
		? (($machines as MachineServer[] | null) ?? []).filter((machine) =>
			!machine.template_id && machine.scope !== 'model' && machine.contexts?.chat !== false)
		: [];
	$: terminalChatMachineId = terminalChat ? ($chatId ? chat?.meta?.workspace_terminal_id : accessibleChatMachines[0]?.id) : null;
	$: modeMachineId = project?.terminal_id ?? (accessibleChatMachines.some((machine) => machine.id === terminalChatMachineId)
		? terminalChatMachineId : null);
	$: chatMode.set({ project, terminalChat, machineId: modeMachineId,
		ready: !loading && !folderModeError && !attachmentsLoading && attachmentsInitialized });
	$: if (!loading && !folderModeError && !attachmentsLoading && project && $models?.length) {
		const incompatibleIds = new Set(
			$models.filter((model) => !isProjectModelCompatible(model)).map((model) => model.id)
		);
		if (selectedModels.some((id) => incompatibleIds.has(id))) {
			selectedModels = normalizeSelectedModels(selectedModels, true);
		}
		if (atSelectedModel && incompatibleIds.has(atSelectedModel.id)) {
			atSelectedModel = undefined;
		}
	}
	$: if ($selectedMachineId !== modeMachineId) selectedMachineId.set(modeMachineId);
	$: if (project) {
		if (codeInterpreterEnabled) codeInterpreterEnabled = false;
		if ($temporaryChat) temporaryChat.set(false);
	}
	$: if (terminalChat && codeInterpreterEnabled) codeInterpreterEnabled = false;
	let interpreterModeKey = '';
	$: if ($models !== null) {
		const allowed = !!$config?.features?.enable_code_interpreter &&
			($user?.role === 'admin' || !!$user?.permissions?.features?.code_interpreter) &&
			selectedModelIds.length > 0 && selectedModelIds.every((id) =>
				$models.find((model) => model.id === id)?.info?.meta?.capabilities?.code_interpreter ?? true);
		const key = `${$chatId}:${terminalChat}:${modeMachineId}:${selectedModelIds.join(',')}:${allowed}`;
		if (interpreterModeKey !== key) {
			interpreterModeKey = key;
			codeInterpreterEnabled = !project && !terminalChat && allowed;
		}
	}
	let webSearchActive = false;
	let showWebSearchConfirm = false;
	let pendingWebSearchPrompt: { text: string; chips: InlineChipRange[] } | null = null;
	let webSearchConfirmed = false;

	// Before webSearchActive, so it sees the new defaults in the same update
	$: if (!loading && modelDefaults && !equal(selectedModelIds, defaultsModelIds)) {
		setDefaults(true);
	}

	$: {
		const currentModels = atSelectedModel?.id ? [atSelectedModel.id] : selectedModels;
		const allModelsSupportWebSearch =
			currentModels.filter(
				(model) =>
					($models ?? []).find((m) => m.id === model)?.info?.meta?.capabilities?.web_search ?? true
			).length === currentModels.length;

		webSearchActive = Boolean(
			$config?.features?.enable_web_search &&
			($user?.role === 'admin' || $user?.permissions?.features?.web_search) &&
			(webSearchEnabled ||
				(allModelsSupportWebSearch && ($settings?.webSearch ?? false) === 'always'))
		);
	}

	const openWebSearchConfirm = () => {
		window.setTimeout(() => {
			showWebSearchConfirm = true;
		}, 0);
	};

	const handleWebSearchToggle = (enabled: boolean) => {
		if ($selectedFolder && !$chatId) return;
		if (enabled && $config?.features?.enable_web_search_confirmation && !webSearchConfirmed) {
			webSearchEnabled = false;
			pendingWebSearchPrompt = null;
			openWebSearchConfirm();
		}
	};

	const resetWebSearchConfirmation = () => {
		webSearchConfirmed = false;
		pendingWebSearchPrompt = null;
		showWebSearchConfirm = false;
	};

	$: if (!webSearchActive) {
		resetWebSearchConfirmation();
	}

	let showCommands = false;

	let generating = false;
	let dragged = false;
	let generationController = null;
	const openPreview = (code?: string) => {
		// the list is rebuilt after a debounce, so it can lag behind the block being opened
		getContents();
		if (embedded) onOpenPreview?.(code);
		else tabs?.openPreview(code);
	};
	// a notes chat has nowhere to show them
	$: canOpenPreview = !embedded || !!onOpenPreview;

	let chat: any = null;
	// A folder on a machine fixes it for its chats. One per chat or model is only suggested.
	let machineFixed = false;
	$: canUseMachine = terminalChat || !machineFixed || !!($machines ?? []).find((machine) => machine.id === $selectedMachineId);
	const checkFolderMachine = async (id: string | null) => {
		machineFixed = false;
		const folder = id ? await loadFolderDetails(getAccessToken(), id).catch(() => null) : null;
		const machineId = machineIdOf(folder?.data);
		const scope = ($machines ?? []).find((machine) => machine.id === machineId)?.scope;
		if (id === chatFolderId) machineFixed = !!machineId && scope !== 'chat' && scope !== 'model';
	};
	$: chatFolderId = (chat ? chat.folder_id : (draftFolderId ?? $selectedFolder?.id)) ?? null;
	$: if ($machines) void checkFolderMachine(chatFolderId);

	// Non-owners may reply when the sharing mode allows it, but cannot save chat edits.
	$: isShared = chat != null && chat.user_id !== $user?.id;
	$: canClone = isShared && ($user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true));
	$: canOpenChatTab = !project && selectedModels.length === 1 && !!selectedModelIds[0] && (
		$user?.role === 'admin' ||
		($user?.role === 'user' && ($user.permissions?.chat?.side_chat ?? false))
	);
	let cloning = false;

	const cloneSharedChat = async () => {
		if (!canClone || cloning) return;
		cloning = true;
		try {
			const [copy] = await importChats(getAccessToken(), [
				{
					chat: {
						...chat.chat,
						title: $i18n.t('Clone of {{TITLE}}', { TITLE: chat.title }),
						originalChatId: chat.id,
						branchPointMessageId: history.currentId
					}
				}
			]);
			if (copy) {
				if (!embedded) await goto(`/c/${copy.id}`);
				await refreshChatList(getAccessToken());
			}
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			cloning = false;
		}
	};

	let chatOwner = null;

	const resolveChatOwner = async (userId) => {
		if (chatOwner?.id === userId) {
			return;
		}

		chatOwner = await getUserInfoById(getAccessToken(), userId).catch((error) => {
			console.error(error);
			return null;
		});
	};

	$: if (isShared && chat?.user_id) {
		void resolveChatOwner(chat.user_id);
	} else {
		chatOwner = null;
	}

	let chatTodos = [];

	let history: { currentId: string | null; messages: Record<string, any> } = {
		messages: {},
		currentId: null
	};
	// Context inherited at creation is hidden up to this message.
	let branchPointMessageId: string | null = null;
	$: contextOnly = !!branchPointMessageId && history.currentId === branchPointMessageId;
	$: inputHistory = contextOnly ? { messages: {}, currentId: null } : history;

	// Per streaming message: its chat, the last event number applied, and events waiting to be applied.
	let messageStreams: Record<string, { chatId: string; sequence?: number; queue: any[] }> = {};
	let runIds: string[] | null = null;
	let liveStatus = '';
	export let streaming = false;

	// An interrupted reply can stay unfinished on another branch long after its run ends.
	const hasLiveReply = (
		messages: typeof history.messages,
		runs: string[] | null,
		streams: typeof messageStreams
	) =>
		Object.values(messages).some(
			(message) =>
				message.role === 'assistant' &&
				message.done === false &&
				(Object.hasOwn(streams, message.id) || runs?.includes(message.meta?.run_id))
		);

	$: streaming = !loading && (generating || hasLiveReply(history.messages, runIds, messageStreams));

	$: if (loading || !history.currentId) {
		liveStatus = '';
	} else if (
		Object.values(history.messages).some(
			(message) => message.role === 'assistant' && message.done === false
		)
	) {
		liveStatus = $i18n.t('Generating...');
	} else if (liveStatus) {
		liveStatus = $i18n.t('Response complete');
	}

	// Chat Input
	export let prompt = '';
	let chatFiles: any[] = [];
	export let files: any[] = [];
	let machineContext: MachineContext | null = null;
	let initializedMachineChatId = '';
	const initializeMachineDirectory = async (id: string, signal: AbortSignal) => {
		const context = machineContext;
		if (!id || initializedMachineChatId === id || !modeMachineId || !context?.currentDirectory ||
			context.machineId !== modeMachineId || signal.aborted) return;
		const target = resolveMachineTarget(modeMachineId, $machines ?? [], getAccessToken(), {
			chatId: id, modelId: selectedModels[0] ?? null
		});
		if (!target) throw new Error($i18n.t('Terminal Not Found'));
		const result = await withConnectionHint(setCwd(target, context.currentDirectory, signal), signal);
		if (signal.aborted || $chatId !== id) return;
		if (!result?.cwd) throw new Error($i18n.t('Working directory is unavailable. Check the terminal connection and path.'));
		initializedMachineChatId = id;
	};
	const askFile = async (instruction: string, file: FilesystemFile) => {
		if (selectedModels.includes('')) throw new Error($i18n.t('Model not selected'));
		const attachments = [structuredClone(file)];
		if (fullWidthTabs) {
			tabs?.focusMainChat();
			await tick();
			messageInput?.focus({ preventScroll: true });
		}
		const last = history.currentId ? history.messages[history.currentId] : null;
		if (last?.role === 'assistant' && !last.done) {
			chatRequestQueues.update((queues) => ({
				...queues,
				[$chatId]: [
					...(queues[$chatId] ?? []),
					{ id: uuidv4(), prompt: instruction, files: attachments }
				]
			}));
		} else if ((await getChatId(history, !!project, true)) !== null) {
			await submitPrompt(instruction, attachments);
		}
	};

	const addWorkspaceFile = async (file: File) => {
		const currentHistory = history;
		if (fullWidthTabs) {
			tabs?.focusMainChat();
			await tick();
		}
		if (history !== currentHistory || !messageInput) return;
		void messageInput.addWorkspaceFile(file);
		messageInput.focus({ preventScroll: true });
	};
	const attachWorkspaceFile = async (file: FilesystemFile) => {
		if (!terminalChat || file.session_id !== $chatId || machineIdOf(file) !== modeMachineId) return;
		if ($user?.role !== 'admin' && !($user?.permissions?.chat?.file_upload ?? true)) {
			toast.error($i18n.t('You do not have permission to upload files.'));
			return;
		}
		if (files.some((item) => item.type === 'filesystem' && item.path === file.path)) return;
		if ($config?.file?.max_count != null && files.length + chatFiles.length >= $config.file.max_count) {
			toast.error($i18n.t('You can only chat with a maximum of {{maxCount}} file(s) at a time.', { maxCount: $config.file.max_count }));
			return;
		}
		files = [...files, file];
		if (fullWidthTabs) tabs?.focusMainChat();
		await tick();
		if (file.session_id === $chatId) messageInput?.focus({ preventScroll: true });
	};

	const mergePromptChips = (drafts: { prompt: string; chips?: InlineChipRange[] }[]) => {
		let text = '';
		const chips: InlineChipRange[] = [];
		for (const draft of drafts) {
			if (!draft.prompt) continue;
			const offset = text ? text.length + 2 : 0;
			text += (text ? '\n\n' : '') + draft.prompt;
			for (const range of draft.chips ?? []) {
				chips.push({ ...range, start: range.start + offset, end: range.end + offset });
			}
		}
		return { text, chips };
	};

	// Adds text to the composer for the user to review, keeping any draft already there.
	const draftPrompt = async (text: string, chips?: InlineChipRange[]) => {
		if (fullWidthTabs) {
			tabs?.focusMainChat();
			await tick();
		}
		const draft = prompt.trim() ? prompt.trimEnd() : '';
		const merged = mergePromptChips([
			{ prompt: draft, chips: rebaseInlineChips(prompt, draft, messageInput?.getInlineChips(prompt)) },
			{ prompt: text, chips }
		]);
		messageInput?.setText(merged.text, merged.chips);
		messageInput?.focus({ preventScroll: true });
	};

	let params = {};
	let chatVariables = {};
	let showChatVariablesModal = false;
	let loadedChatIdProp = '';
	let currentDraftKey = '';

	// Chat parameters own the approval mode; chats without an override use the user default.
	$: toolApprovalMode = resolveToolApprovalMode(
		params?.tool_approval_mode ?? $settings?.params?.tool_approval_mode,
		$config?.features?.enable_tool_permissions_auto ?? false
	);

	const handleToolApprovalModeChange = async (mode: string) => {
		const tool_approval_mode = resolveToolApprovalMode(
			mode,
			$config?.features?.enable_tool_permissions_auto ?? false
		);
		browserApprovalMode = tool_approval_mode;
		params = {
			...params,
			tool_approval_mode
		};

		settings.set({
			...$settings,
			params: {
				...($settings?.params ?? {}),
				tool_approval_mode
			}
		});
		await saveParam('tool_approval_mode', tool_approval_mode);
		await updateUserSettings(getAccessToken(), { ui: { params: $settings.params } }).catch(
			(err) => {
				console.error('[tool permissions settings]', err);
			}
		);

		if (tool_approval_mode === 'full') {
			if (isTemporaryChatId($chatId)) {
				if (browserApprovalMode !== 'full') return;
				for (const interaction of browserInteractions) {
					if (interaction.data?.tool_call) resolveBrowserInteraction(interaction, true);
				}
				return;
			}
			const messages = [...Object.values(history?.messages ?? {})].reverse() as any[];
			for (const message of messages) {
				if (message.id === branchPointMessageId) break;
				if ((message.user_id ?? chat?.user_id ?? $user?.id) !== $user?.id) continue;
				const output = (Array.isArray(message?.output) ? message.output : []) as any[];
				const resultCallIds = new Set(
					output
						.filter((item: any) => item?.type === 'function_call_output' && item?.call_id)
						.map((item: any) => item.call_id)
				);
				const pendingCall = output.find((item: any) => {
					const callId = item?.call_id ?? item?.id;
					return (
						item?.type === 'function_call' &&
						item?.name !== 'ask_user' &&
						(item?.status === 'pending' || item?.status === 'requires_approval') &&
						callId &&
						!resultCallIds.has(callId)
					);
				});
				const callId = pendingCall?.call_id ?? pendingCall?.id;
				if (!message?.id || !callId) {
					continue;
				}

				const res = await resolveChatMessageToolCall(
					getAccessToken(),
					$chatId,
					message.id,
					callId,
					'approve'
				).catch(async (error) => {
					toast.error(`${error}`);
					await loadChat();
					return null;
				});
				if (res) onToolCallResolved(res);
				break;
			}
		}
	};

	const findPendingAskUser = (chatHistory) => {
		if (!chatHistory?.messages) {
			return null;
		}
		const messages = chatHistory.currentId
			? createMessagesList(chatHistory, chatHistory.currentId)
			: Object.values(chatHistory.messages);
		for (const message of [...messages].reverse()) {
			if (message.id === branchPointMessageId) break;
			if ((message.user_id ?? chat?.user_id ?? $user?.id) !== $user?.id) continue;
			const pending = getPendingAskUserFromMessage(message);
			if (pending) return pending;
		}
		return null;
	};

	// With no active tasks, only finish our own replies that aren't waiting on a tool.
	const canFinish = (message) =>
		message?.role === 'assistant' &&
		(message.user_id ?? chat?.user_id) === $user?.id &&
		!message.done &&
		!message.output?.some(
			(item) =>
				item?.type === 'function_call' &&
				['pending', 'queued', 'requires_approval'].includes(item.status)
		);

	const answerPendingAskUser = async (messageId, callId, answers, timedOut = false) => {
		if (!$chatId || !messageId || !callId) {
			return;
		}

		const res = await resolveChatMessageToolCall(
			getAccessToken(),
			$chatId,
			messageId,
			callId,
			'answer',
			{
				answers,
				timed_out: timedOut
			}
		).catch(async (error) => {
			toast.error(`${error}`);
			await loadChat();
		});
		onToolCallResolved(res);
	};

	const rejectPendingAskUser = async (messageId, callId) => {
		if (!$chatId || !messageId || !callId) {
			return;
		}

		const res = await resolveChatMessageToolCall(
			getAccessToken(),
			$chatId,
			messageId,
			callId,
			'reject'
		).catch(async (error) => {
			toast.error(`${error}`);
			await loadChat();
		});
		onToolCallResolved(res);
	};

	$: pendingAskUser = findPendingAskUser(history);
	$: savedAskUserPrompt = pendingAskUser
		? {
				show: true,
				questions: Array.isArray(pendingAskUser.args?.questions)
					? pendingAskUser.args.questions
					: [],
				allowOther: pendingAskUser.args?.allow_other !== false,
				timeoutMs: null,
				onConfirm: (value) => {
					void answerPendingAskUser(
						pendingAskUser.message.id,
						pendingAskUser.call.call_id || pendingAskUser.call.id,
						value?.answers ?? {},
						false
					);
				},
				onCancel: () => {
					void rejectPendingAskUser(
						pendingAskUser.message.id,
						pendingAskUser.call.call_id || pendingAskUser.call.id
					);
				}
			}
		: null;

	$: socketAskUserPrompt = ((interaction: BrowserInteraction | undefined) => ({
		id: interaction?.id,
		show: interaction?.type === 'request:user_input',
		questions: interaction?.data?.questions ?? [],
		allowOther: interaction?.data?.allow_other ?? true,
		timeoutMs: interaction?.data?.timeout_ms ?? null,
		onConfirm: (value: any) => interaction && resolveBrowserInteraction(interaction, value),
		onCancel: () =>
			interaction && resolveBrowserInteraction(interaction, { status: 'cancelled', answers: {} })
	}))(browserInteraction);

	const mergeChatVariableSchemas = (modelIds = [], availableModels = []) => {
		const byKey: Record<string, any> = {};
		const conflicts: any[] = [];

		for (const modelId of modelIds.filter(Boolean)) {
			const fields =
				availableModels.find((model) => model.id === modelId)?.info?.meta?.chat_variables_schema
					?.fields ?? [];
			for (const rawField of fields) {
				const field = {
					...rawField,
					type: rawField?.type ?? 'text',
					required: Boolean(rawField?.required)
				};
				if (!field?.key) continue;
				const { required, ...shape } = field;

				const existing = byKey[field.key];
				if (!existing) {
					byKey[field.key] = {
						field,
						modelIds: [modelId],
						shape
					};
					continue;
				}

				if (!equal(existing.shape, shape)) {
					conflicts.push({
						key: field.key,
						modelIds: [...existing.modelIds, modelId]
					});
					continue;
				}

				existing.field = {
					...existing.field,
					required: existing.field.required || field.required
				};
				existing.modelIds.push(modelId);
			}
		}

		return {
			fields: Object.values(byKey).map((item: any) => item.field),
			conflicts
		};
	};

	const hasValue = (value) => value !== undefined && value !== null && value !== '';

	const getChatVariablesForm = (modelIds = [], values = {}, availableModels = []) => {
		const { fields, conflicts } = mergeChatVariableSchemas(modelIds, availableModels);
		const empty =
			fields.length > 0 &&
			fields.every((field) => !hasValue(values?.[field.key]) && !hasValue(field.default));
		const missing = fields.some(
			(field) => field.required && !hasValue(values?.[field.key]) && !hasValue(field.default)
		);
		const variables = fields.reduce(
			(acc, field) => {
				const { key, ...inputField } = field;
				acc[key] = {
					...inputField,
					default: hasValue(values?.[key]) ? values[key] : inputField.default
				};
				return acc;
			},
			{} as Record<string, any>
		);

		return { conflicts, empty, missing, variables };
	};

	const saveChatVariables = async (values) => {
		chatVariables = { ...chatVariables, ...values };
		if (isShared) return;

		if ($chatId && !$temporaryChat && !isTemporaryChatId($chatId)) {
			const res = await updateChatById(getAccessToken(), $chatId, {}, chatVariables).catch(
				(err) => {
					console.error('[chat variables save]', err);
					toast.error($i18n.t('Failed to save chat variables'));
					return null;
				}
			);
			if (res) chat = res;
		}
	};

	const onToolCallResolved = (res) => {
		const newRunIds = res?.run_ids ?? (res?.run_id ? [res.run_id] : []);
		if (newRunIds.length > 0) {
			if (res.message_id && history.messages[res.message_id]?.done === false)
				getMessageStream($chatId, res.message_id);
			runIds = [...(runIds ?? []), ...newRunIds];
		}
	};

	const mergeFiles = (current, incoming) => {
		const seen = new Set();
		return [...(incoming ?? []), ...(current ?? [])].filter((file) => {
			const key = `${file?.type ?? ''}:${file?.id ?? file?.url ?? file?.name ?? ''}`;
			if (seen.has(key)) return false;
			seen.add(key);
			return true;
		});
	};

	const restoreComposerDraft = (draft: { prompt: string; browserReferenceDraft?: unknown }) => {
		if (!messageInput?.restoreBrowserReferenceDraft(draft.browserReferenceDraft)) {
			messageInput?.setText(draft.prompt);
		}
	};

	const restoreChatInput = async (storageChatInput: string | null, restoreSettings = true) => {
		if (!storageChatInput || $temporaryChat) {
			return null;
		}

		try {
			const input = JSON.parse(storageChatInput);
			prompt = input.prompt ?? '';
			const draft = { prompt, browserReferenceDraft: input.browserReferenceDraft };
			restoreComposerDraft(draft);
			files = input.files ?? [];
			if (restoreSettings && (!input.folder_defaults_key || input.folder_defaults_key === folderDefaultsKey($selectedFolder))) {
				if (Array.isArray(input.models)) selectedModels = normalizeSelectedModels(input.models);
				if (input.params && typeof input.params === 'object' && !Array.isArray(input.params)) params = structuredClone(input.params);
				if (input.attachment_overrides) {
					attachment_overrides = attachmentOverrides(input.attachment_overrides);
				} else if (Array.isArray(input.selectedSkillIds) || Array.isArray(input.selectedToolIds)) {
					attachment_overrides = freezeAttachmentDefaults(attachmentOverrides(), input.selectedSkillIds ?? [], input.selectedToolIds ?? []);
				}
				attachmentsInitialized = false;
				restoreInputControls(input);
			}
			// Ignore approval modes in older drafts. Restoring input must not overwrite chat
			// parameters or invoke the change handler, which can save settings and approve tools.
			return draft;
		} catch (e) {
			return null;
		}
	};

	const withSelectedText = (text: string) => {
		if (!embedded) return text;
		return (
			text +
			(notePageId ? `\n\nActive note page_id: ${notePageId}` : '') +
			(selectedText?.trim()
				? `\n\nSelected note text for manage_note updates:\n${selectedText.trim()}`
				: '')
		);
	};
	const noteChatDebug = (message: string, data: Record<string, unknown> = {}) => {
		if (!embedded) return;
		console.info('[note-chat]', message, {
			chatIdProp,
			activeChatId: $chatId,
			loading,
			...data
		});
	};

	$: if (chatIdProp && chatIdProp !== loadedChatIdProp) {
		noteChatDebug('chatIdProp changed; loading linked chat', {
			previousChatIdProp: loadedChatIdProp
		});
		loadedChatIdProp = chatIdProp;
		navigateHandler();
	}

	$: if (embedded && embeddedDraftKey && embeddedDraftKey !== currentDraftKey) {
		noteChatDebug('embedded draft requested', { embeddedDraftKey });
		if (currentDraftKey) sessionStorage.removeItem(getChatInputKey(currentDraftKey));
		currentDraftKey = embeddedDraftKey;
		initEmbeddedDraft();
	}

	let saveControlsTimer;
	$: if (!loading && !folderModeError && !attachmentsLoading && attachmentsInitialized && !$temporaryChat && chatFiles && attachment_overrides && inputControls) {
		clearTimeout(saveControlsTimer);
		const scope = $chatId || getNewChatDraftKey();
		saveControlsTimer = setTimeout(() => {
			if (scope === ($chatId || getNewChatDraftKey())) void saveControls();
		}, 400);
	}

	let chatLoadController = new AbortController();
	const startChatLoad = () => {
		chatLoadController.abort();
		chatLoadController = new AbortController();
		return chatLoadController.signal;
	};
	onDestroy(() => chatLoadController.abort());
	const cacheOpenChat = () => {
		if (loading || generating || runIds?.length || $temporaryChat || chat?.id !== $chatId) return;
		cacheChat({
			...chat,
			variables: chatVariables,
			todos: chatTodos,
			run_ids: [],
			stream_sequences: undefined,
			context_usage: serverContextUsage,
			current_message_id: history.currentId,
			chat: {
				...chat.chat,
				title: $chatTitle,
				history,
				params,
				files: chatFiles,
				machine_id: $selectedMachineId,
				working_directory:
					machineContext?.machineId === $selectedMachineId
						? machineContext?.currentDirectory
						: undefined
			}
		});
	};

	const navigateHandler = async () => {
		cacheOpenChat();
		loading = true;
		selectedFolder.set(null);
		tabs?.resetForChatSwitch();
		const signal = startChatLoad();
		modelDefaults = null;
		cancelBrowserInteractions();
		noteChatDebug('navigateHandler start');
		clearTimeout(saveControlsTimer);
		if ($chatId && $chatId !== chatIdProp && !$temporaryChat) {
			if (isDisposableEmptyChat($chatId)) {
				void cleanupOutgoingEmptyChat($chatId, chat?.folder_id ?? chatFolder?.id);
			} else {
				noteChatDebug('marking outgoing chat read', { outgoingChatId: $chatId });
				updateLastReadAt($chatId);
				await saveControls(null, true);
			}
		} else {
			await saveControls(null, true);
		}
		if (signal.aborted) return;
		attachment_overrides = attachmentOverrides();
		attachmentsInitialized = false;
		loading = true;

		prompt = '';
		messageInput?.setText('');

		files = [];
		if (embeddedDraft) ({ prompt, files } = embeddedDraft);
		selectedToolIds = [];
		selectedSkillIds = [];
		selectedFilterIds = [];
		webSearchEnabled = false;
		imageGenerationEnabled = false;
		codeInterpreterEnabled = false;
		selectedImageModelId = '';
		videoGenerationEnabled = false;
		selectedVideoModelId = '';

		if (chatIdProp) {
			await loadChat(signal);
		} else if (!embedded) {
			await goto('/');
		} else {
			loading = false;
		}
	};

	const initEmbeddedDraft = async () => {
		const signal = startChatLoad();
		modelDefaults = null;
		machineContext = embeddedDraft?.machineContext ?? null;
		draftTaskId = embeddedDraft?.taskId ?? null;
		clearTimeout(saveControlsTimer);
		await saveControls(null, true);
		attachment_overrides = attachmentOverrides();
		attachmentsInitialized = false;

		if ($chatId && !$temporaryChat) {
			updateLastReadAt($chatId);
		}

		loading = true;
		loadedChatIdProp = '';
		chat = null;
		runIds = null;
		chatTodos = [];
		serverContextUsage = null;
		history = {
			messages: {},
			currentId: null
		};
		messageStreams = {};
		params = {};
		chatVariables = {};
		chatFiles = [];
		files = [];
		selectedToolIds = [];
		selectedSkillIds = [];
		selectedFilterIds = [];
		webSearchEnabled = false;
		imageGenerationEnabled = false;
		codeInterpreterEnabled = false;
		selectedImageModelId = '';
		videoGenerationEnabled = false;
		selectedVideoModelId = '';
		prompt = '';
		await chatId.set('');
		await chatTitle.set('');
		if (embeddedDraft) {
			({ selectedModels, params, history, chatFiles, prompt, files } = embeddedDraft);
			branchPointMessageId = history.currentId;
			await temporaryChat.set(isTemporaryEnforced() || embeddedDraft.temporary);
		}

		await setDefaults();
		if (embeddedDraft) {
			attachment_overrides = attachmentOverrides(embeddedDraft.attachment_overrides);
			restoreInputControls(embeddedDraft.input_controls);
		}
		loading = false;
		await tick();
		if (embeddedDraft) {
			({ prompt, files } = embeddedDraft);
			messageInput?.setText(prompt, embeddedDraft.chips ?? initialChips);
		}
		if (!$mobile && tabActive) messageInput?.focus({ preventScroll: true });
		if (embeddedDraft?.submit || initialPrompt) {
			await tick();
			if (!signal.aborted) {
				const draft = embeddedDraft?.submit ? embeddedDraft : { prompt: initialPrompt, chips: initialChips };
				submitHandler(draft.prompt, { chips: readInlineChips(draft.prompt, draft.chips) });
			}
		}
	};


	$: if (selectedModels && chatIdProp !== '') {
		saveSessionSelectedModels();
	}

	const saveSessionSelectedModels = () => {
		const selectedModelsString = JSON.stringify(selectedModels);
		if (
			tabbed ||
			selectedModels.length === 0 ||
			(selectedModels.length === 1 && selectedModels[0] === '') ||
			sessionStorage.selectedModels === selectedModelsString
		) {
			return;
		}
		sessionStorage.selectedModels = selectedModelsString;
		console.log('saveSessionSelectedModels', selectedModels, sessionStorage.selectedModels);
	};

	// The backend only marks a tool as system_oauth when the user's SSO session is gone, so
	// signing in again is the fix. These tools never block sending or redirect on their own.
	const isSystemOAuthTool = (toolId: string) =>
		($tools ?? []).find((tool) => tool.id === toolId)?.auth_type === 'system_oauth';

	const continueOAuthRedirect = async () => {
		if (tabbed) {
			pendingOAuthTools = [];
			return;
		}
		if (pendingOAuthTools.length === 0) {
			sessionStorage.removeItem('oauthRedirectInProgressToolId');
			return;
		}

		if (chatIdProp) {
			return;
		}

		const nextTool = pendingOAuthTools.find((tool) => !isSystemOAuthTool(tool.id));
		if (!nextTool) {
			sessionStorage.removeItem('oauthRedirectInProgressToolId');
			return;
		}
		if (sessionStorage.getItem('oauthRedirectInProgressToolId') === nextTool.id) {
			sessionStorage.removeItem('oauthRedirectInProgressToolId');
			return;
		}

		await oauthRedirectHandler(nextTool);
	};

	const resetInput = async () => {
		// Let the $: update finish first, or webSearchActive misses the default-feature writes
		await tick();
		selectedFilterIds = [];
		pendingOAuthTools = [];
		webSearchEnabled = false;
		imageGenerationEnabled = false;
		codeInterpreterEnabled = false;
		selectedImageModelId = '';
		videoGenerationEnabled = false;
		selectedVideoModelId = '';

		if (selectedModelIds.filter((id) => id).length > 0) {
			await setDefaults();
		}
	};

	let defaultsModelIds: string[] = [];
	let modelDefaults: Record<string, any> | null = null;
	let settingDefaults: Promise<void> | null = null;

	const setDefaults = async (preserveSelections = false) => {
		const modelIds = atSelectedModel ? [atSelectedModel.id] : [...selectedModels];
		const id = $chatId;
		const signal = chatLoadController.signal;
		while (settingDefaults) await settingDefaults;
		let resolveDefaults = () => {};
		settingDefaults = new Promise<void>((resolve) => (resolveDefaults = resolve));

		try {
			await Promise.all([
				!$tools && getTools(getAccessToken()).then((items) => tools.set(items)),
				!$functions && getFunctions(getAccessToken()).then((items) => functions.set(items))
			]);
			if ($tools === null || $functions === null) return;
			if (
				signal.aborted ||
				id !== $chatId ||
				!equal(modelIds, atSelectedModel ? [atSelectedModel.id] : selectedModels)
			)
				return;

			const currentModels: any[] = modelIds.map((id) =>
				($models ?? []).find((model) => model.id === id)
			);
			if (!currentModels.length || currentModels.some((model) => !model)) return;
			const supports = (feature: string) =>
				currentModels.every((model) => model.info?.meta?.capabilities?.[feature] ?? true);
			const featureAvailable = (
				feature: 'web_search' | 'image_generation' | 'video_generation' | 'code_interpreter'
			) =>
				supports(feature) &&
				$config?.features?.[`enable_${feature}`] &&
				($user?.role === 'admin' || $user?.permissions?.features?.[feature]);
			const defaultFeature = (
				feature: 'web_search' | 'image_generation' | 'video_generation' | 'code_interpreter'
			) =>
				featureAvailable(feature) &&
				currentModels.every((model) => model.info?.meta?.defaultFeatureIds?.includes(feature));
			const defaults: Record<string, any> = {
				selectedFilterIds: [
					...new Set(currentModels.flatMap((model) => model.info?.meta?.defaultFilterIds ?? []))
				],
				webSearchEnabled: !!defaultFeature('web_search'),
				imageGenerationEnabled: !!defaultFeature('image_generation'),
				videoGenerationEnabled: !!defaultFeature('video_generation'),
				codeInterpreterEnabled: !project && !terminalChat && !!defaultFeature('code_interpreter'),
				selectedImageModelId: currentModels.every(
					(model) =>
						(model.info?.meta?.imageModelId ?? '') ===
						(currentModels[0]?.info?.meta?.imageModelId ?? '')
				)
					? (currentModels[0]?.info?.meta?.imageModelId ?? '')
					: '',
				selectedVideoModelId: currentModels.every(
					(model) =>
						(model.info?.meta?.videoModelId ?? '') ===
						(currentModels[0]?.info?.meta?.videoModelId ?? '')
				)
					? (currentModels[0]?.info?.meta?.videoModelId ?? '')
					: '',
				machineId: modeMachineId
			};

			if (preserveSelections) {
				const current: Record<string, any> = {
					selectedFilterIds,
					webSearchEnabled,
					imageGenerationEnabled,
					videoGenerationEnabled,
					codeInterpreterEnabled,
					selectedImageModelId,
					selectedVideoModelId,
					machineId: $selectedMachineId
				};
				if (!modelDefaults) {
					modelDefaults = structuredClone(defaults);
					defaultsModelIds = modelIds;
				}
				for (const key of Object.keys(defaults)) {
					const previous = modelDefaults[key];
					if (Array.isArray(previous)) {
						const added = current[key].filter((id: string) => !previous.includes(id));
						const removed = previous.filter((id: string) => !current[key].includes(id));
						// Keep deselected defaults in the baseline so later presets cannot re-enable them.
						modelDefaults[key] = [
							...new Set([...removed, ...defaults[key].filter((id: string) => !added.includes(id))])
						];
						defaults[key] = [
							...new Set([...defaults[key].filter((id: string) => !removed.includes(id)), ...added])
						];
					} else if (
						(key !== 'machineId' || equal(modelIds, defaultsModelIds)) &&
						current[key] !== previous
					) {
						defaults[key] = current[key];
					} else {
						modelDefaults[key] = defaults[key];
					}
				}
			} else {
				modelDefaults = structuredClone(defaults);
			}

			defaults.selectedFilterIds = defaults.selectedFilterIds.filter((id: string) =>
				currentModels.every((model) =>
					model.filters?.some((filter: { id: string }) => filter.id === id)
				)
			);
			defaults.webSearchEnabled &&= !!featureAvailable('web_search');
			defaults.imageGenerationEnabled &&= !!featureAvailable('image_generation');
			defaults.videoGenerationEnabled &&= !!featureAvailable('video_generation');
			defaults.codeInterpreterEnabled &&= !project && !terminalChat && !!featureAvailable('code_interpreter');
			if (!currentModels.some((model) => model.info?.meta?.capabilities?.terminal ?? true)) {
				defaults.machineId = null;
			}
			if (defaults.machineId) defaults.codeInterpreterEnabled = false;
			defaultsModelIds = modelIds;
			({
				selectedFilterIds,
				webSearchEnabled,
				imageGenerationEnabled,
				videoGenerationEnabled,
				codeInterpreterEnabled,
				selectedImageModelId,
				selectedVideoModelId
			} = defaults);
			selectedMachineId.set(modeMachineId);

			pendingOAuthTools = [];
			selectedToolIds.forEach((id) => {
				const tool = ($tools as any[]).find((tool) => tool.id === id);
				if (tool?.authenticated !== false) return;
				const parts = id.split(':');
				pendingOAuthTools.push({
					id,
					name: tool.name ?? id,
					serverId: parts.at(-1) ?? id,
					authType: parts.length > 1 ? (parts[0] === 'server' ? parts[1] : parts[0]) : null
				});
			});
			await continueOAuthRedirect();
		} finally {
			settingDefaults = null;
			resolveDefaults();
		}
	};

	let revealedSearchMessage = '';
	$: if (
		!embedded &&
		!loading &&
		messagesRef &&
		chat &&
		chat.id === $page.params.id &&
		(!fullWidthTabs || mainChatActive)
	) {
		const target = $page.url.searchParams.get('message');
		const key = `${chat.id}:${target}`;
		if (target && history.messages[target] && key !== revealedSearchMessage) {
			revealedSearchMessage = key;
			autoScroll = false;
			history.currentId = getDeepestChildId(history, target);
			tick().then(() => messagesRef?.scrollToMessage(target));
		} else if (!target) revealedSearchMessage = '';
	}

	const showMessage = async (message, scroll = true, save = true) => {
		const _chatId = JSON.parse(JSON.stringify($chatId));
		let _messageId = JSON.parse(JSON.stringify(message.id));

		history.currentId = getDeepestChildId(history, _messageId);

		await tick();

		if (($settings?.scrollOnBranchChange ?? true) && scroll) {
			const messageElement = document.getElementById(`message-${message.id}`);
			if (messageElement) {
				messageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
			}
		}

		await tick();
		await tick();
		await tick();

		if (save) {
			saveChatHandler(_chatId, history);
		}
	};

	const updateLastReadAt = (id) => {
		$socket?.emit('events:chat', {
			chat_id: id,
			data: { type: 'last_read_at' }
		});
	};

	const machineEventHandler = (type: string, data: any, message: any) => {
		if (embedded) return;
		const attachment = history.messages[message?.parentId]?.files?.find(
			(file: any) => file.type === 'filesystem'
		);
		const event = machineEventName(type);
		if (attachment) {
			const machineId = machineIdOf(attachment);
			if (machineId && machineId !== $selectedMachineId) return;
			if (attachment.session_id && attachment.session_id !== $chatId) return;
		}
		if (event === 'display_file') {
			if (!data?.path) return;
			if (attachment) {
				if (machineContext?.file?.path === data.path) showFileNavDir.set(data.path);
				return;
			}
			if ($settings?.terminalFileDisplay !== 'sidebar') return;
			displayFileHandler(data.path, { showTabs, showFileNavPath }, { page: data?.page });
		} else if (event === 'write_file' || event === 'replace_file_content') {
			if (!data?.path) return;
			showFileNavDir.set(data.path);
		} else if (event === 'run_command' && !attachment && !machineContext?.file) {
			showFileNavDir.set('/');
		}
	};

	let joinedChatId = '';
	let roomJoined = false;
	const getMessageStream = (chatId: string, messageId: string) => {
		const stream = (messageStreams[messageId] ??= { chatId, queue: [] });
		// A local reply may start before the server assigns the chat ID.
		stream.chatId ||= chatId;
		return stream;
	};

	const applySequencedCompletionEvent = async (
		event: any,
		message: any,
		allowRefresh = true
	): Promise<'applied' | 'skipped' | 'gap'> => {
		const type = event?.data?.type;
		const data = event?.data?.data ?? null;
		const messageId = event.message_id;
		const sequence = typeof data?.sequence === 'number' ? data.sequence : null;
		const lastSequence = messageStreams[messageId]?.sequence;

		if (type === 'response:completion') {
			if (message.done) {
				delete messageStreams[messageId]?.sequence;
				return 'skipped';
			}
			if (sequence !== null) {
				if (lastSequence !== undefined && sequence <= lastSequence) return 'skipped';
				if (
					sequence > (lastSequence ?? 0) + 1 &&
					allowRefresh &&
					!$temporaryChat &&
					!isTemporaryChatId(event.chat_id)
				) {
					void refreshChat();
					return 'gap';
				}
				getMessageStream(event.chat_id, messageId).sequence = sequence;
			}
			responseCompletionEventHandler(data, message);
			return 'applied';
		}

		if (data?.done) {
			delete messageStreams[messageId];
			if (message.done) return 'skipped';
		} else if (data?.output) {
			if (sequence !== null) {
				if (lastSequence !== undefined && sequence <= lastSequence) return 'skipped';
				getMessageStream(event.chat_id, messageId).sequence = sequence;
			} else {
				delete messageStreams[messageId]?.sequence;
				// An approval pause drops the live stream but leaves the reply unfinished.
				if (!messageStreams[messageId]?.queue.length) delete messageStreams[messageId];
			}
		}
		await chatCompletionEventHandler(data, message, event.chat_id, event.shared);
		return 'applied';
	};

	const drainStreamQueues = async (targetChatId: string, allowRefresh = true) => {
		for (const [messageId, stream] of Object.entries(messageStreams)) {
			if (stream.chatId !== targetChatId) continue;
			let applied = false;
			while ($chatId === targetChatId && messageStreams[messageId]?.queue.length) {
				const message = history.messages[messageId];
				if (!message) break;
				// Take the event before awaiting, so an overlapping drain cannot apply it again.
				const event = messageStreams[messageId].queue.shift();
				const result = await applySequencedCompletionEvent(event, { ...message }, allowRefresh);
				if (result === 'gap') {
					getMessageStream(targetChatId, messageId).queue.unshift(event);
					break;
				}
				if (result === 'applied') applied = true;
			}
			if (applied && $chatId === targetChatId) autoScrollToBottom();
		}
	};
	let liveParticipants: { id: string; name: string }[] = [];
	const clearPresence = () => (liveParticipants = []);
	let chatRefresh: { id: string; promise: Promise<void> } | null = null;
	let typingUsers: { id: string; name: string }[] = [];
	let typingUsersTimeout: Record<string, ReturnType<typeof setTimeout>> = {};
	let lastTypingEmit = 0;

	const emitTyping = (typing: boolean) => {
		if (!$socket?.connected || !joinedChatId) return;
		if (typing && (joinedChatId !== $chatId || (isShared && !chat?.write_access))) return;
		if (typing ? Date.now() - lastTypingEmit < 2000 : !lastTypingEmit) return;
		lastTypingEmit = typing ? Date.now() : 0;
		$socket.emit('events:chat', {
			chat_id: joinedChatId,
			data: { type: 'typing', data: { typing } }
		});
	};

	const removeTypingUser = (id: string) => {
		clearTimeout(typingUsersTimeout[id]);
		delete typingUsersTimeout[id];
		typingUsers = typingUsers.filter((user) => user.id !== id);
	};

	const clearTyping = () => {
		emitTyping(false);
		Object.values(typingUsersTimeout).forEach(clearTimeout);
		typingUsersTimeout = {};
		typingUsers = [];
		lastTypingEmit = 0;
	};
	$: if (!prompt.trim()) emitTyping(false);

	const mergeChatMessages = (
		incoming: typeof history,
		baseline: Record<string, any> | null = null
	) => {
		const incomingSequences = baseline ? chat?.stream_sequences : null;
		const currentId = history.currentId;
		const next = incoming?.messages ?? {};
		const idleRefresh = baseline && chat?.run_ids?.length === 0 && !runIds?.length && !generating;
		// An edited prompt adds a sibling; other viewers should keep their selected branch.
		const hasNewBranch = Object.values(next).some(
			(message: any) =>
				message.role === 'user' &&
				!history.messages[message.id] &&
				Object.values(history.messages).some(
					(existing: any) => existing.role === 'user' && existing.parentId === message.parentId
				)
		);
		const follow =
			!hasNewBranch &&
			!generating &&
			!(
				runIds?.length &&
				Object.values(history.messages).some(
					(message: any) =>
						message.role === 'assistant' &&
						message.done === false &&
						(message.user_id ?? chat?.user_id) === $user?.id
				)
			) &&
			Object.keys(next).some((id) => !history.messages[id]);
		for (const [id, message] of Object.entries(next) as [string, any][]) {
			const local = history.messages[id];
			if (!baseline && !local && message.role === 'assistant' && message.done === false)
				getMessageStream($chatId, id);
			const incomingSequence = incomingSequences?.[id];
			const localSequence = messageStreams[id]?.sequence;
			const ownActive =
				local?.done === false &&
				(local.user_id ?? chat?.user_id) === $user?.id &&
				(runIds?.length || generating);
			const hasPending = Boolean(messageStreams[id]?.queue.length);
			const streamAdvanced =
				(typeof incomingSequence === 'number' &&
					!local?.done &&
					(localSequence === undefined
						? !ownActive || hasPending
						: incomingSequence > localSequence)) ||
				(local?.done === false &&
					message.done === true &&
					(localSequence !== undefined || hasPending));
			const staleStream =
				typeof incomingSequence === 'number' &&
				localSequence !== undefined &&
				incomingSequence <= localSequence &&
				!message.done;
			if (
				!local ||
				streamAdvanced ||
				(!staleStream && !ownActive && (!baseline || baseline[id] === local))
			) {
				history.messages[id] = { ...local, ...message };
				if (typeof incomingSequence === 'number' && !message.done) {
					getMessageStream($chatId, id).sequence = incomingSequence;
				} else if (message.done) {
					delete messageStreams[id];
				}
				const runId = local?.meta?.run_id;
				if (
					local?.done === true &&
					message.done === false &&
					runId === message.meta?.run_id &&
					(runId ? !runIds?.includes(runId) : idleRefresh && canFinish(message))
				) {
					history.messages[id].done = true;
				}
			}
			if (local) {
				history.messages[id] = {
					...history.messages[id],
					childrenIds: [...new Set([...(local.childrenIds ?? []), ...(message.childrenIds ?? [])])]
				};
			}
		}
		if ((!currentId || follow) && incoming.currentId && next[incoming.currentId]) {
			history.currentId = incoming.currentId;
			if (shouldAutoScrollResponse()) scrollToBottom();
		}
		history = history;
	};

	const refreshChat = () => {
		const id = $chatId;
		if (!id || $temporaryChat) return Promise.resolve();
		if (chatRefresh?.id === id) return chatRefresh.promise;
		const baseline = { ...history.messages };
		const signal = chatLoadController.signal;
		const promise = (async () => {
			try {
				const response = await fetchChatById(getAccessToken(), id, signal);
				const fresh = response.ok ? await response.json() : null;
				if ($chatId !== id || joinedChatId !== id || signal.aborted) return;
				// 只有服务端明确拒绝访问或聊天已删除，才离开当前对话。
				if ([401, 403, 404].includes(response.status)) {
					clearPresence();
					chat = null;
					history = { messages: {}, currentId: null };
					if (!embedded) await goto('/');
					return;
				}
				if (!fresh?.chat) throw new Error(`刷新对话失败（HTTP ${response.status}）`);
				const folderChanged = fresh.folder_id !== chat?.folder_id;
				const stillShowingCachedHistory = cachedHistory && !loading && !generating && equal(history, cachedHistory);
				if (folderChanged || stillShowingCachedHistory) {
					await loadChat(signal, fresh);
					return;
				}
				chat = fresh;
				serverContextUsage = fresh.context_usage ?? null;
				mergeChatMessages(fresh.chat.history, baseline);
				await drainStreamQueues(id, false);
			} catch (error) {
				if ($chatId === id && joinedChatId === id && !signal.aborted) {
					console.warn('刷新对话失败，保留当前内容', error);
				}
			} finally {
				if (chatRefresh?.id === id) chatRefresh = null;
			}
		})();
		chatRefresh = { id, promise };
		return promise;
	};

	const syncChatRoom = (socket: typeof $socket, id: string, temporary: boolean) => {
		const next = socket?.connected && id && !temporary && !isTemporaryChatId(id) ? id : '';
		if (next === joinedChatId) return;
		clearTyping();
		clearPresence();
		roomJoined = false;
		if (joinedChatId && socket?.connected)
			socket.emit('events:chat', { chat_id: joinedChatId, data: { type: 'leave' } });
		joinedChatId = next;
		const connectionId = socket?.id;
		if (next && socket)
			socket.emit('events:chat', { chat_id: next, data: { type: 'join' } }, (accepted: boolean) => {
				if (!socket.connected || socket.id !== connectionId || $chatId !== next) return;
				if (!accepted) {
					clearPresence();
					// A refused join can mean access was lost; the refresh then sends the reader home.
					void refreshChat();
					return;
				}
				roomJoined = true;
				if (
					Object.values(messageStreams).some((stream) => stream.sequence !== undefined) ||
					hasPendingAssistantLeaf()
				) {
					void refreshChat();
				}
			});
	};
	$: syncChatRoom($socket, $chatId, $temporaryChat);
	let openEmbeddedChatId: string = '';
	$: if (embedded && $chatId !== openEmbeddedChatId) {
		openEmbeddedChatIds.update((ids) => {
			const next = new Set(ids);
			next.delete(openEmbeddedChatId);
			if ($chatId) next.add($chatId);
			return next;
		});
		openEmbeddedChatId = $chatId;
	}
	function applyFileHandoff(folder, id: string, draft: any[] = []) {
		if (!folder?.file_handoff?.length) return;
		const terminal = folder.data.project.terminal_id;
		const update = (file) => {
			if (file.type !== 'filesystem' || file.session_id !== id) return;
			const source = file.path || file.id;
			const entries = folder.file_handoff.filter((entry) => entry.machine_id === machineIdOf(file));
			const item = entries.find((entry) => entry.source === source)
				?? entries.find((entry) => entry.path && source?.startsWith(entry.source + '/'));
			if (!item) return;
			if (item.error) {
				file.handoff_error = item.error;
				return;
			}
			const path = item.path + source.slice(item.source.length);
			Object.assign(file, { machine_id: terminal, id: path, url: path, path,
				file: { ...file.file, path } });
			if ('terminal_id' in file) file.terminal_id = terminal;
		};
		for (const message of Object.values(history.messages) as any[]) message.files?.forEach(update);
		draft.forEach(update);
		history = history;
	}

	const chatProjectHandler = ({ chat_id, folder }) => {
		if (chat_id !== $chatId || !folder?.id) return;
		applyFileHandoff(folder, chat_id, files);
		files = files;
		chatFolder = folder;
		chatFolderChatId = chat_id;
		chat = { user_id: $user.id, ...chat, id: chat_id, folder_id: folder.id };
		if (folder.file_handoff?.length) void refreshChat();
	};

	const chatEventHandler = async (event, cb) => {
		if (isTemporaryChatId(event.chat_id) && event.chat_id !== $chatId) return;
		if (event?.data?.type === 'chat:presence') {
			if (!$socket?.connected || event.chat_id !== $chatId || event.chat_id !== joinedChatId)
				return;
			liveParticipants = (event.data.data?.users ?? []).filter(
				(person: { id: string; name: string }) => person.id !== $user?.id
			);
			return;
		}
		console.log(event);
		if (event.shared && event.user_id === $user?.id && event.data?.type !== 'chat:messages') return;
		// The first event can identify a new chat before the HTTP response arrives.
		if (!tabbed && !$chatId && event.chat_id && history.messages[event.message_id]) {
			chatId.set(event.chat_id);
		}
		const interactionType = event?.data?.type;
		const interactionData = event?.data?.data;
		if (interactionType === 'request:interaction:done') {
			if (eventInteractionId && eventInteractionId === interactionData?.interaction_id) {
				showEventConfirmation = false;
				eventInteractionId = null;
			}
			browserInteractions = browserInteractions.filter(
				(item) => item.id !== interactionData?.interaction_id
			);
			return;
		}
		if (
			interactionType === 'request:user_input' ||
			interactionType === 'request:elicitation' ||
			(interactionType === 'confirmation' && interactionData?.tool_call)
		) {
			if (!cb) return;
			if (event.chat_id !== $chatId) {
				if (!embedded && !$openEmbeddedChatIds.has(event.chat_id))
					cb({ status: 'cancelled', answers: {} });
				return;
			}
			if (
				interactionData?.tool_call &&
				isTemporaryChatId(event.chat_id) &&
				browserApprovalMode === 'full'
			) {
				cb(true);
				return;
			}
			browserInteractions = [
				...browserInteractions,
				{
					id: interactionData?.interaction_id ?? uuidv4(),
					messageId: event.message_id,
					type: interactionType,
					data: interactionData,
					callback: cb
				}
			];
			return;
		}

		if (
			(interactionType === 'response:completion' || interactionType === 'chat:completion') &&
			event.message_id &&
			(event.chat_id === $chatId ||
				event.chat_id === chatIdProp ||
				event.chat_id === $pendingChatRequest?.id) &&
			(event.chat_id !== $chatId ||
				!history.messages[event.message_id] ||
				messageStreams[event.message_id]?.queue.length)
		) {
			if (interactionType === 'chat:completion' && interactionData?.done) {
				messageStreams[event.message_id]?.queue.splice(0);
			}
			if (
				event.chat_id !== $chatId ||
				!history.messages[event.message_id] ||
				messageStreams[event.message_id]?.queue.length
			) {
				getMessageStream(event.chat_id, event.message_id).queue.push(event);
				if (event.chat_id === $chatId && !history.messages[event.message_id] && !loading) {
					void refreshChat();
				}
				return;
			}
		}

		if (event.chat_id === $chatId) {
			await tick();
			const type = event?.data?.type ?? null;
			if (type === 'typing') {
				const sender = event.user;
				if (!sender?.id || sender.id === $user?.id || (isShared && !chat?.write_access)) return;
				if (event.data.data?.typing) {
					if (!typingUsers.some((entry) => entry.id === sender.id))
						typingUsers = [...typingUsers, { id: sender.id, name: sender.name }];
					clearTimeout(typingUsersTimeout[sender.id]);
					typingUsersTimeout[sender.id] = setTimeout(() => removeTypingUser(sender.id), 5000);
				} else {
					removeTypingUser(sender.id);
				}
				return;
			}
			if (event.shared) {
				if (type === 'chat:messages') {
					removeTypingUser(event.user_id);
					mergeChatMessages(event.data.data);
					void drainStreamQueues(event.chat_id, true);
					return;
				}
				if (type === 'chat:access' || type === 'chat:active') {
					if (type === 'chat:access') clearTyping();
					if (type === 'chat:access' || event.data.data?.active === false) await refreshChat();
					return;
				}
				if (!history.messages[event.message_id]) await refreshChat();
				if ($chatId !== event.chat_id) return;
			}
			if (type === 'chat:reload') {
				await loadChat();
				return;
			}
			// A reply this page has not loaded yet ended.
			if (
				type === 'chat:active' &&
				!event.data.data?.active &&
				!$temporaryChat &&
				!history.messages[event.message_id]
			)
				await loadChat();
			if (type === 'chat:list') {
				return;
			}
			let message = history.messages[event.message_id];
			if (message) message = { ...message };

			if (message || type === 'confirmation' || type === 'input') {
				const data = event?.data?.data ?? null;

				if (type === 'status') {
					if (message?.statusHistory) {
						message.statusHistory = [...message.statusHistory, data];
					} else {
						message.statusHistory = [data];
					}
				} else if (type === 'context_compaction') {
					if (data?.checkpoint_message_id && history.messages[data.checkpoint_message_id]) {
						history.messages[data.checkpoint_message_id].contextSummary = data.context_summary;
						history.messages[data.checkpoint_message_id].contextSummaryReplyId =
							data.context_summary_reply_id;
					}
					if (shouldAutoScrollResponse()) scrollToBottom();
				} else if (type === 'chat:active') {
					if (!data?.active) {
						runIds = null;
						if ($chatId && !$temporaryChat && hasPendingAssistantLeaf(event?.message_id ?? null)) {
							await loadChat();
							// The message copy is stale after the reload.
							message = history.messages[event.message_id];
						}
						if ($chatId && !$temporaryChat) {
							updateLastReadAt($chatId);
						}
					}
					return;
				} else if (type === 'response:completion' || type === 'chat:completion') {
					const result = await applySequencedCompletionEvent(event, message);
					if (result === 'gap') {
						getMessageStream(event.chat_id, event.message_id).queue.push(event);
						return;
					}
					if (result !== 'applied') return;
					autoScrollToBottom();
					if (type === 'chat:completion' && data?.output && typeof data?.sequence === 'number') {
						await drainStreamQueues(event.chat_id, false);
					}
					return;
				} else if (type === 'chat:runs:cancel') {
					delete messageStreams[event.message_id];
					for (const interaction of browserInteractions) {
						if (interaction.messageId === event.message_id) {
							resolveBrowserInteraction(interaction, { status: 'cancelled', answers: {} });
						}
					}
					if (data?.output) {
						message.output = data.output;
					}
					if (!event.shared && event.message_id === history.currentId) {
						runIds = null;
						// Set all response messages to done
						for (const messageId of history.messages[message.parentId].childrenIds) {
							history.messages[messageId].done = true;
						}
						message.done = true;
						await processNextInQueue($chatId);
					} else {
						message.done = true;
					}
				} else if (type === 'chat:message:delta' || type === 'message') {
					message.content += data.content;
				} else if (type === 'chat:message' || type === 'replace') {
					message.content = data.content;
				} else if (type === 'chat:message:files' || type === 'files') {
					message.files = type === 'files' || isTemporaryChatId(event.chat_id)
						? [...(message.files ?? []), ...data.files]
						: data.files;
				} else if (type === 'chat:message:todos') {
					chatTodos = data.todos;
				} else if (type === 'chat:message:embeds' || type === 'embeds') {
					message.embeds = data.embeds;

					// Auto-scroll to the embed once it's rendered in the DOM
					await tick();
					setTimeout(() => {
						const embedEl = document.getElementById(`${event.message_id}-embeds-container`);
						if (embedEl) {
							embedEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
						}
					}, 100);
				} else if (type === 'chat:message:error') {
					delete messageStreams[event.message_id];
					const responseCompleted = message.done;
					if (event.shared) {
						message.error = data.error;
						message.done = true;
					} else handleOpenAIError(data.error, message);
					if (!event.shared && !responseCompleted) {
						if (event.message_id === history.currentId) {
							await processNextInQueue(event.chat_id);
						}
					}
				} else if (type === 'chat:message:follow_ups') {
					message.followUps = data.follow_ups;

					if (shouldAutoScrollResponse()) {
						scrollToBottom('smooth');
					}
				} else if (type === 'chat:outlet') {
					// Outlet filter ran on backend — sync in-memory state
					const outletMessages = data.messages ?? [];
					for (const msg of outletMessages) {
						if (msg?.id && history.messages[msg.id]) {
							const existing = history.messages[msg.id];
							if (existing.content !== msg.content) {
								history.messages[msg.id] = {
									...existing,
									originalContent: existing.content,
									...msg
								};
							}
						}
					}
					history = history;
					return; // Patches history.messages directly; skip the trailing write-back.
				} else if (type === 'chat:message:favorite') {
					// Update message favorite status
					message.favorite = data.favorite;
				} else if (type === 'chat:title') {
					setChatTitle(event.chat_id, data);
					chatTitle.set(data);
					if (embedded && $chatId) {
						await onEmbeddedChatTitle?.($chatId, data);
					}
					await refreshChatList(getAccessToken());
					return; // The message copy is stale after the await; skip the trailing write-back.
				} else if (type === 'chat:tags') {
					chat = await getChatById(getAccessToken(), $chatId);
					allTags.set(await getAllTags(getAccessToken()));
					return;
				} else if (type === 'source' || type === 'citation') {
					if (data?.type === 'code_execution') {
						// Code execution; update existing code execution by ID, or add new one.
						if (!message?.code_executions) {
							message.code_executions = [];
						}

						const existingCodeExecutionIndex = message.code_executions.findIndex(
							(execution) => execution.id === data.id
						);

						if (existingCodeExecutionIndex !== -1) {
							message.code_executions[existingCodeExecutionIndex] = data;
						} else {
							message.code_executions.push(data);
						}

						message.code_executions = message.code_executions;
					} else {
						// Regular source.
						if (message?.sources) {
							message.sources.push(data);
						} else {
							message.sources = [data];
						}
					}
				} else if (type === 'notification') {
					const toastType = data?.type ?? 'info';
					const toastContent = data?.content ?? '';

					if (toastType === 'success') {
						toast.success(toastContent);
					} else if (toastType === 'error') {
						toast.error(toastContent);
					} else if (toastType === 'warning') {
						toast.warning(toastContent);
					} else {
						toast.info(toastContent);
					}
				} else if (type === 'confirmation') {
					eventCallback = cb;
					eventInteractionId = data.interaction_id ?? null;

					eventConfirmationInput = false;
					showEventConfirmation = true;
					eventConfirmationInputOptions = [];

					eventConfirmationTitle = data.title;
					eventConfirmationMessage = data.message;
				} else if (type === 'execute') {
					try {
						// Use Function constructor to evaluate code in a safer way
						const asyncFunction = new Function(`return (async () => { ${data.code} })()`);
						const result = await asyncFunction(); // Await the result of the async function

						if (cb) {
							cb(result);
						}
					} catch (error) {
						console.error('Error executing code:', error);
					}
				} else if (type === 'input') {
					eventCallback = cb;
					eventInteractionId = data.interaction_id ?? null;

					eventConfirmationInput = true;
					showEventConfirmation = true;

					eventConfirmationTitle = data.title;
					eventConfirmationMessage = data.message;
					eventConfirmationInputPlaceholder = data.placeholder;
					eventConfirmationInputValue = data?.value ?? '';
					eventConfirmationInputType = data?.input?.type ?? data?.type ?? '';
					eventConfirmationInputOptions = data?.input?.options ?? data?.options ?? [];
				} else if (machineEventName(type)) {
					machineEventHandler(type, data, message);
				} else {
					console.log('Unknown message type', data);
				}

				if (message) history.messages[event.message_id] = message;
			}
		} else {
			// Non-active chat completion: queue stays in the global store.
			// navigateHandler will process it when the user returns to that chat.
		}
	};

	const onMessageHandler = async (event: {
		origin: string;
		source: unknown;
		data: { type: string; text?: string; toolId?: string; error?: string | null };
	}) => {
		const isSameOrigin = event.origin === window.origin;
		const type = event.data?.type;

		// Prompt-driving types are trusted only same-origin, from our own embed iframes
		// (opaque srcdoc origin, submission still confirmed below) or via explicit opt-in.
		const promptTypes = ['input:prompt', 'input:prompt:submit', 'action:submit'];
		const isOwnEmbed = isEmbedWindow(event.source);
		const isTrusted =
			isSameOrigin || isOwnEmbed || ($settings?.iframeSandboxAllowSameOrigin ?? false);

		// Non-prompt message types are always restricted to same-origin only.
		if (!isSameOrigin && !promptTypes.includes(type)) {
			return;
		}

		// Prompt types from an untrusted cross-origin source are silently dropped.
		if (promptTypes.includes(type) && !isTrusted) {
			return;
		}

		const iframe = [...document.querySelectorAll('iframe')].find(
			(frame) => frame.contentWindow === event.source
		);
		const sourceChat = iframe?.closest('[data-chat]')?.getAttribute('data-chat') ?? 'main';
		if (sourceChat !== (embedded ? instanceId : 'main')) {
			return;
		}

		if (type === 'action:submit') {
			console.debug(event.data.text);

			if (prompt !== '') {
				if (isSameOrigin) {
					await tick();
					submitHandler(prompt);
				} else {
					eventConfirmationInput = false;
					eventConfirmationTitle = $i18n.t('Confirm Prompt from Embed');
					eventConfirmationMessage = prompt;
					eventInteractionId = null;
					eventCallback = async (confirmed: boolean) => {
						if (confirmed) {
							await tick();
							submitHandler(prompt);
						}
					};
					showEventConfirmation = true;
				}
			}
		}

		if (type === 'input:prompt') {
			console.debug(event.data.text);

			const inputElement = document.getElementById(inputId);

			if (inputElement) {
				messageInput?.setTextHandler(event.data.text);
				messageInput?.focus({ preventScroll: true });
			}
		}

		if (type === 'input:prompt:submit') {
			console.debug(event.data.text);

			if (event.data.text !== '') {
				if (isSameOrigin) {
					await tick();
					submitHandler(event.data.text);
				} else {
					eventConfirmationInput = false;
					eventConfirmationTitle = $i18n.t('Confirm Prompt from Embed');
					eventConfirmationMessage = event.data.text;
					eventInteractionId = null;
					eventCallback = async (confirmed: boolean) => {
						if (confirmed) {
							await tick();
							submitHandler(event.data.text);
						}
					};
					showEventConfirmation = true;
				}
			}
		}
	};

	const hasPendingAssistantLeaf = (messageId: string | null = null) =>
		(messageId ? [history.messages[messageId]] : Object.values(history.messages)).some(
			(message: any) =>
				message?.role === 'assistant' && !message.done && (message.childrenIds?.length ?? 0) === 0
		);

	const handleSocketConnect = async () => {
		clearTyping();
		if (!$chatId || !$socket?.id) return;
		if (isTemporaryChatId($chatId)) {
			const id = $chatId;
			try {
				const result = await resumeTemporaryChat(getAccessToken(), id, $socket.id);
				if ($chatId !== id) return;
				runIds = result.run_ids.length ? result.run_ids : null;
				for (const stream of result.streams) {
					const message = history.messages[stream.message_id];
					const localSequence = messageStreams[stream.message_id]?.sequence;
					if (
						message &&
						!message.done &&
						(typeof stream.sequence !== 'number' ||
							localSequence === undefined ||
							stream.sequence > localSequence)
					) {
						message.output = stream.output;
						if (typeof stream.sequence === 'number') {
							getMessageStream(id, stream.message_id).sequence = stream.sequence;
						}
					}
				}
				await drainStreamQueues(id, false);

				if (!runIds) {
					for (const message of Object.values(history.messages) as any[]) {
						if (message.role === 'assistant' && !message.done) {
							message.done = true;
							message.error = { content: $i18n.t('Connection lost. Please retry.') };
						}
					}
				}
				history = history;
			} catch (error) {
				toast.error(getErrorMessage(error));
			}
			return;
		}
		joinedChatId = '';
		roomJoined = false;
		syncChatRoom($socket, $chatId, $temporaryChat);
		// Updates sent while disconnected were missed.
		void refreshChat();
		const id = $chatId;
		const runs = await getRunIdsByChatId(getAccessToken(), id).catch(() => null);
		if ($chatId !== id || !runs) return;
		runIds = runs.run_ids?.length ? runs.run_ids : null;
		if (!runIds && hasPendingAssistantLeaf()) {
			// A server restart can leave unfinished messages without a completion event.
			const loaded = await loadChat();
			if (loaded && $chatId === id) await processNextInQueue(id);
		}
	};

	onMount(() => {
		loading = true;
		console.log('mounted');
		if (!embedded && appLayout) appLayout.initNewChat = startNewChat;
		window.addEventListener('message', onMessageHandler);
		$socket?.on('events', chatEventHandler);
		$socket?.on('chat:project', chatProjectHandler);
		$socket?.on('connect', handleSocketConnect);
		$socket?.on('disconnect', clearTyping);
		$socket?.on('disconnect', clearPresence);
		$socket?.on('disconnect', cancelBrowserInteractions);
		const selectedFolderSubscribe = selectedFolder.subscribe(async (folder) => {
			await tick();
			if (!$chatId && !chatIdProp && (folder?.id ?? null) !== defaultsFolderId) {
				defaultsFolderId = folder?.id ?? null;
				draftDefaultsKey = folderDefaultsKey(folder);
				params = structuredClone(folder?.data?.params ?? {});
				attachment_overrides = attachmentOverrides();
				attachmentsInitialized = false;
				const folderModels = normalizeSelectedModels(folder?.data?.model_ids ?? []);
				if (!equal(selectedModels, folderModels)) {
					selectedModels = folderModels;
				}
			}
		});

		const storageChatInput = sessionStorage.getItem(
			chatIdProp ? `chat-input-${chatIdProp}` : getNewChatDraftKey()
		);

		const init = async () => {
			if (!chatIdProp) {
				loading = false;
				await tick();
			}

			if (storageChatInput) {
				prompt = '';
				messageInput?.setText('');

				files = [];
				selectedToolIds = [];
				selectedSkillIds = [];
				selectedFilterIds = [];
				webSearchEnabled = false;
				imageGenerationEnabled = false;
				codeInterpreterEnabled = false;
				selectedImageModelId = '';
				videoGenerationEnabled = false;
				selectedVideoModelId = '';

				await restoreChatInput(storageChatInput);
			}

			if (!$mobile && tabActive) messageInput?.focus({ preventScroll: true });
		};
		if (embedded) init();
		else
			void tick().then(() => {
				if (!routeInitialized) routeChanged = true;
			});

		return () => {
			try {
				cacheOpenChat();
				cancelBrowserInteractions();
				clearTimeout(saveControlsTimer);
				const outgoingChatId = $chatId || chatIdProp;
				if (outgoingChatId && !$temporaryChat && isDisposableEmptyChat(outgoingChatId)) {
					void cleanupOutgoingEmptyChat(outgoingChatId, chat?.folder_id ?? chatFolder?.id);
				} else {
					saveControls();
					if (chatIdProp && !$temporaryChat) {
						updateLastReadAt(chatIdProp);
					}
				}
				if (appLayout?.initNewChat === startNewChat) delete appLayout.initNewChat;
				selectedFolderSubscribe();
				if (!embedded) selectedFolder.set(null);

				// Clear the selected chat when leaving the chat surface (e.g. navigating
				// to the admin panel), otherwise the previously-viewed chat stays selected
				// in the sidebar and deleting/archiving it wrongly navigates away.
				clearTyping();
				clearPresence();
				if (joinedChatId && $socket?.connected)
					$socket.emit('events:chat', { chat_id: joinedChatId, data: { type: 'leave' } });
				joinedChatId = '';
				roomJoined = false;
				messageStreams = {};
				if (embedded && $chatId) {
					if ($temporaryChat) cancelRunsByChatId(getAccessToken(), $chatId).catch(console.error);
					openEmbeddedChatIds.update((ids) => {
						const next = new Set(ids);
						next.delete($chatId);
						return next;
					});
				}
				chatId.set('');
				chatTitle.set('');

				pendingScrollTick = false;
				cancelAnimationFrame(scrollRAF);
				clearTimeout(contentsRAF);

				window.removeEventListener('message', onMessageHandler);
				$socket?.off('events', chatEventHandler);
				$socket?.off('chat:project', chatProjectHandler);
				$socket?.off('connect', handleSocketConnect);
				$socket?.off('disconnect', clearTyping);
				$socket?.off('disconnect', clearPresence);
				$socket?.off('disconnect', cancelBrowserInteractions);
			} catch (e) {
				console.error(e);
			}
		};
	});

	// File upload functions

	const uploadGoogleDriveFile = async (fileData) => {
		// Validate input
		if (!fileData?.id || !fileData?.name || !fileData?.url || !fileData?.headers?.Authorization) {
			throw new Error('Invalid file data provided');
		}
		const uploadHistory = history;
		const uploadChatId = $chatId;
		const uploadOwner = $user?.id;
		const terminalUpload = terminalChat;

		const tempItemId = uuidv4();
		const fileItem = {
			type: 'file',
			file: '',
			id: null,
			url: fileData.url,
			name: fileData.name,
			collection_name: '',
			status: 'uploading',
			error: '',
			itemId: tempItemId,
			size: 0
		};

		try {
			files = [...files, fileItem];
			console.log('Processing web file with URL:', fileData.url);

			// Configure fetch options with proper headers
			const fetchOptions = {
				headers: {
					Authorization: fileData.headers.Authorization,
					Accept: '*/*'
				},
				method: 'GET'
			};

			// Attempt to fetch the file
			console.log('Fetching file content from Google Drive...');
			const fileResponse = await fetch(fileData.url, fetchOptions);

			if (!fileResponse.ok) {
				const errorText = await fileResponse.text();
				throw new Error(`Failed to fetch file (${fileResponse.status}): ${errorText}`);
			}

			// Get content type from response
			const contentType = fileResponse.headers.get('content-type') || 'application/octet-stream';
			console.log('Response received with content-type:', contentType);

			// Convert response to blob
			console.log('Converting response to blob...');
			const fileBlob = await fileResponse.blob();

			if (fileBlob.size === 0) {
				throw new Error('Retrieved file is empty');
			}

			console.log('Blob created:', {
				size: fileBlob.size,
				type: fileBlob.type || contentType
			});

			// Create File object with proper MIME type
			const file = new File([fileBlob], fileData.name, {
				type: fileBlob.type || contentType
			});

			console.log('File object created:', {
				name: file.name,
				size: file.size,
				type: file.type
			});

			if (file.size === 0) {
				throw new Error('Created file is empty');
			}
			if (terminalUpload) {
				files = files.filter((item) => item !== fileItem);
				if (history === uploadHistory && (!$chatId || !uploadChatId || $chatId === uploadChatId) &&
					$user?.id === uploadOwner && terminalChat) await addWorkspaceFile(file);
				return;
			}

			// Upload file to server
			console.log('Uploading file to server...');
			const uploadedFile = await uploadFile(getAccessToken(), file);

			if (!uploadedFile) {
				throw new Error('Server returned null response for file upload');
			}

			console.log('File uploaded successfully:', uploadedFile);

			// Update file item with upload results
			fileItem.status = 'uploaded';
			fileItem.file = uploadedFile;
			fileItem.id = uploadedFile.id;
			fileItem.size = file.size;
			fileItem.collection_name = uploadedFile?.meta?.collection_name;
			fileItem.url = `${uploadedFile.id}`;

			files = files;
			toast.success($i18n.t('File uploaded successfully'));
		} catch (e) {
			console.error('Error uploading file:', e);
			fileItem.status = 'error';
			fileItem.error = e.message || `${e}`;
			files = files.filter((f) => f.itemId !== tempItemId);
			toast.error(
				$i18n.t('Error uploading file: {{error}}', {
					error: e.message || 'Unknown error'
				})
			);
		}
	};

	const uploadWeb = async (urls) => {
		if ($user?.role !== 'admin' && !($user?.permissions?.chat?.web_upload ?? true)) {
			toast.error($i18n.t('You do not have permission to upload web content.'));
			return;
		}

		if (!Array.isArray(urls)) {
			urls = [urls];
		}

		// Create file items first
		const fileItems = urls.map((url) => ({
			type: 'text',
			name: url,
			collection_name: '',
			status: 'uploading',
			context: 'full',
			url,
			error: ''
		}));

		// Display all items at once
		files = [...files, ...fileItems];

		for (const fileItem of fileItems) {
			try {
				const res = await processUrl(getAccessToken(), fileItem.url);

				if (res) {
					const uploadedFile = res.file;
					fileItem.status = 'uploaded';
					fileItem.name = res.name ?? fileItem.name;
					fileItem.collection_name = res.collection_name;

					if (res.type === 'image' && uploadedFile) {
						fileItem.type = 'image';
						fileItem.file = uploadedFile;
						fileItem.id = uploadedFile.id;
						fileItem.url = `${uploadedFile.id}`;
						fileItem.content_type = uploadedFile.meta?.content_type;
						fileItem.size = uploadedFile.meta?.size;
					} else if (res.type === 'file' && uploadedFile) {
						fileItem.type = 'file';
						fileItem.file = uploadedFile;
						fileItem.id = uploadedFile.id;
						fileItem.url = `${uploadedFile.id}`;
						fileItem.content_type = uploadedFile.meta?.content_type;
						fileItem.size = uploadedFile.meta?.size;
						fileItem.collection_name =
							res.collection_name ??
							uploadedFile.meta?.collection_name ??
							uploadedFile.collection_name;
					} else {
						fileItem.type = 'text';
						fileItem.file = {
							data: {
								content: res.content
							},
							meta: {
								name: res.name ?? fileItem.name,
								source: res.url ?? fileItem.url
							}
						};
					}
				}

				files = [...files];
			} catch (e) {
				fileItem.status = 'error';
				fileItem.error = `${e}`;
				files = files.filter((f) => f.name !== fileItem.name);
				toast.error(`${e}`);
			}
		}

		await onUpdate();
	};

	const onUpdate = async ({ file }: { file?: any } = {}) => {
		if (file?.itemId) {
			chatRequestQueues.update((q) => ({
				...q,
				[$chatId]: (q[$chatId] ?? []).map((message) =>
					(message.files ?? []).some((item) => item.itemId === file.itemId)
						? {
								...message,
								files: message.files.map((item) => (item.itemId === file.itemId ? file : item))
							}
						: message
				)
			}));
		}

		await processNextInQueue($chatId);
	};

	const onUpload = async (event) => {
		const { type, data } = event;

		if (type === 'google-drive') {
			await uploadGoogleDriveFile(data);
		} else if (type === 'web') {
			await uploadWeb(data);
		}
	};

	const onHistoryChange = (history) => {
		if (history) {
			if (!contentsRAF) {
				contentsRAF = setTimeout(() => {
					contentsRAF = null;
					getContents();
				}, 250);
			}
		} else {
			clearTimeout(contentsRAF);
			contentsRAF = null;
			previews.set([]);
		}
	};

	$: onHistoryChange(history);

	/** A chat in a folder opens as one of the folder's tabs. */
	const openInFolder = async (id: string, preserveTabs: boolean) => {
		// Phones show one chat at a time, and links into a message need the chat itself.
		if ($mobile || $page.url.search || $page.url.hash) return false;
		const mounted = $openEmbeddedChatIds.has(id);
		if (!$pendingChatRequest && !mounted && !getCachedChat(id)) void requestChat(id);
		const found: any =
			findFolderChat(id) ??
			cachedChats.get(id) ??
			(await ($pendingChatRequest?.promise ?? requestChat(id)).catch(() => null));
		const folder = found?.folder_id
			? await loadFolderDetails(getAccessToken(), found.folder_id).catch(() => null)
			: null;
		if ($page.params.id !== id) return true;
		if (!folder) return false;
		if (mounted) pendingChatRequest.set(null);
		const href = `/folders/${folder.id}`;
		if ($selectedFolder?.id !== folder.id || $chatId || mainChatHref !== href) {
			selectedFolder.set(folder);
			await initNewChat({ preserveTabs, url: new URL(href, location.origin) });
			await tick();
			if ($page.params.id !== id) return true;
		}
		tabs?.openPageTab({ href: `/c/${id}`, label: found?.title ?? '', replace: true });
		void tabs?.joinChatSessions(id);
		return true;
	};
	const refreshFolder = async (id: string) => {
		const folder = await loadFolderDetails(getAccessToken(), id, true).catch(() => null);
		// The sidebar copies the rest.
		if (folder && $selectedFolder?.id === id && !equal($selectedFolder.data, folder.data))
			selectedFolder.set({ ...$selectedFolder, data: folder.data });
	};
	// The layout keeps this component mounted; route changes update only the main pane.
	let routeInitialized = false;
	const followRoute = async () => {
		const preserveTabs = routeInitialized;
		routeInitialized = true;
		await tick();
		if ($page.route.id === '/(app)/c/[id]') {
			projectNewChat = false;
			chatIdProp = $page.params.id ?? '';
		} else if ($page.params.folderId || $page.url.pathname === '/') {
			selectedFolder.set($page.data.folder ?? null);
			if ($page.data.folder) void refreshFolder($page.data.folder.id);
			// On a first load the input is on screen before set-up, so what was entered there stays.
			await initNewChat({ preserveTabs, preserveInput: !preserveTabs, url: $page.url });
		} else if (mainTeamId) {
			selectedFolder.set(null);
			await initNewChat({ preserveTabs });
			mainChatHref = $page.url.pathname + $page.url.search;
			tabs?.focusMainChat();
		} else if (initialPage) {
			if (!preserveTabs) await initNewChat();
			loading = false;
			tabs?.openPageTab({ href: initialPage, label: '', replace: true });
		}
	};
	// Set-up checks its choices against the model list, so a page is followed once the list is in.
	let routeChanged = false;
	$: if (routeChanged && $models !== null) {
		routeChanged = false;
		void followRoute();
	}
	// A chat opened by link needs no model list, so its request starts before the list is in.
	$: if (
		routeChanged &&
		$models === null &&
		$page.route.id === '/(app)/c/[id]' &&
		$page.params.id &&
		$page.params.id !== $pendingChatRequest?.id
	)
		void requestChat($page.params.id);
	afterNavigate(() => {
		routeChanged = !embedded;
	});
	beforeNavigate(({ from, to }) => {
		if (!loading && !$temporaryChat) void saveDraft(getChatInputDraft(), getDraftChatId(), false);
		if (!embedded && to && from?.url.pathname !== to.url.pathname) {
			startChatLoad();
			loading = true;
		}
		pendingUrlActions = null;
	});
	const getContents = () => {
		const messages = history ? createMessagesList(history, history.currentId) : [];
		let contents: { type: string; content: string }[] = [];
		messages.forEach((message) => {
			if (message?.role !== 'user') {
				const messageContent =
					getOutputText(message?.output) || removeAllDetails(message?.content ?? '');
				if (!messageContent.includes('```') && !messageContent.includes('<')) {
					return;
				}

				const { codeBlocks: codeBlocks, htmlGroups: htmlGroups } =
					getCodeBlockContents(messageContent);

				if (htmlGroups && htmlGroups.length > 0) {
					htmlGroups.forEach((group) => {
						const renderedContent = `
                        <!DOCTYPE html>
                        <html lang="en">
                        <head>
                            <meta charset="UTF-8">
                            <meta name="viewport" content="width=device-width, initial-scale=1.0">
							<${''}style>
								body {
									background-color: white; /* Ensure the iframe has a white background */
								}

								${group.css}
							</${''}style>
                        </head>
                        <body>
                            ${group.html}

							<${''}script>
                            	${group.js}
							</${''}script>
                        </body>
                        </html>
                    `;
						contents = [...contents, { type: 'iframe', content: renderedContent }];
					});
				} else {
					// Check for SVG content
					for (const block of codeBlocks) {
						if (block.lang === 'svg' || (block.lang === 'xml' && block.code.includes('<svg'))) {
							contents = [...contents, { type: 'svg', content: block.code }];
						}
					}
				}
			}
		});

		previews.set(contents);
	};

	const startNewChat: typeof initNewChat = async (options) => {
		await initNewChat(options);
		if (!embedded) announce(document.title);
	};

	const initNewChat: NonNullable<AppLayoutContext['initNewChat']> = async ({
		preserveTabs = false,
		preserveInput = false,
		temporary,
		url = initialPage || preserveTabs ? undefined : $page.url
	} = {}) => {
		if (!loading && !$temporaryChat) void saveDraft(getChatInputDraft(), getDraftChatId(), false);
		const destinationFolder = $selectedFolder;
		const searchParams = url?.searchParams ?? new URLSearchParams();
		const queuedPrompt = embedded ? null : $newChatPrompt;
		if (queuedPrompt) newChatPrompt.set(null);
		// A task's New chat opens its folder with ?task=, so the chat is linked to the task.
		draftTaskId = embedded ? null : searchParams.get('task');
		mainChatHref = '/';
		if (url?.pathname === '/') {
			mainChatHref += url.search + url.hash;
		}
		const folderHref = destinationFolder?.id ? `/folders/${destinationFolder.id}` : '';
		const destinationProject = readProject(destinationFolder);
		projectNewChat =
			!!destinationFolder &&
			!!destinationProject &&
			!destinationProject.archived &&
			($user?.role === 'admin' ||
				destinationFolder.user_id === $user?.id ||
				!!destinationFolder.write_access) &&
			url?.pathname === folderHref &&
			searchParams.get('new-chat') === 'true';
		if (folderHref) mainChatHref = `${folderHref}${projectNewChat ? '?new-chat=true' : ''}`;

		tabs?.resetForChatSwitch();
		cacheOpenChat();
		loading = true;
		if (!embedded && $showTabs) showTabs.set(false);
		const signal = startChatLoad();
		const outgoingFolderId = chat?.folder_id ?? chatFolder?.id;
		const outgoingIsEmpty = isDisposableEmptyChat($chatId);
		chatFolder = null;
		chatFolderChatId = '';
		folderModeError = false;
		modelDefaults = null;
		clearTimeout(saveControlsTimer);
		if (outgoingIsEmpty) {
			void cleanupOutgoingEmptyChat($chatId, outgoingFolderId);
		} else {
			await saveControls(null, true);
		}
		if (signal.aborted) return;
		defaultsFolderId = $selectedFolder?.id ?? null;
		draftDefaultsKey = folderDefaultsKey($selectedFolder);
		attachment_overrides = attachmentOverrides();
		attachmentsInitialized = false;
		selectedToolIds = [];
		selectedSkillIds = [];
		if ($chatId) machineContext = null;
		cancelBrowserInteractions();
		console.log('initNewChat');
		resetWebSearchConfirmation();

		// Mark the outgoing chat as read before resetting; in-place created chats
		// keep chatIdProp undefined, so navigateHandler never marks them read.
		if ($chatId && !$temporaryChat && !outgoingIsEmpty) {
			updateLastReadAt($chatId);
		}

		const param = searchParams.get('temporary-chat');
		temporaryChat.set(
			isTemporaryEnforced() ||
				(!!canUseTemporaryChats({ user: $user, config: $config }) &&
					(temporary ?? (param ? param === 'true' : !!$settings?.temporaryChatByDefault)))
		);

		const availableModels = ($models ?? [])
			.filter((m) => !(m?.info?.meta?.hidden ?? false))
			.filter((model) => !readProject($selectedFolder) || isProjectModelCompatible(model))
			.map((m) => m.id);

		const defaultModels = normalizeSelectedModels();

		let modelSearch = '';
		const openModelSelectorWithSearch = async (modelId: string) => {
			const modelSelectorButton = document.getElementById('model-selector-model-button');
			modelSelectorButton?.click();

			await tick();

			const modelSelectorInput = document.getElementById(
				'model-search-input'
			) as HTMLInputElement | null;
			if (modelSelectorInput) {
				modelSelectorInput.focus();
				modelSelectorInput.value = modelId;
				modelSelectorInput.dispatchEvent(new Event('input', { bubbles: true }));
			}
		};

		if (searchParams.get('models') || searchParams.get('model')) {
			const urlModels = (searchParams.get('models') || searchParams.get('model') || '')?.split(',');

			if (urlModels.length === 1) {
				if (!($models ?? []).find((m) => m.id === urlModels[0])) {
					// Model not found; open model selector and prefill
					modelSearch = urlModels[0];
				} else {
					// Model found; set it as selected
					selectedModels = urlModels;
				}
			} else {
				// Multiple models; set as selected
				selectedModels = urlModels;
			}

			// Unavailable models filtering
			selectedModels = selectedModels.filter((modelId) =>
				$models?.some((model) => model.id === modelId &&
					(!readProject($selectedFolder) || isProjectModelCompatible(model)))
			);
		} else {
			if ($selectedFolder) {
				// Folder defaults are explicit; never inherit a previous chat's selection.
				selectedModels = normalizeSelectedModels($selectedFolder.data?.model_ids ?? []);
			} else {
				if (sessionStorage.selectedModels) {
					// Set from session storage (temporary selection)
					selectedModels = JSON.parse(sessionStorage.selectedModels);
					sessionStorage.removeItem('selectedModels');
				} else {
					if ($settings?.models) {
						// Set from user settings
						selectedModels = $settings?.models;
					} else if (defaultModels && defaultModels.length > 0) {
						// Set from default models
						selectedModels = defaultModels;
					}
				}
			}

			// Unavailable & hidden models filtering
			selectedModels = normalizeSelectedModels(selectedModels);
		}

		// Ensure at least one model is selected
		if (selectedModels.length === 0 || (selectedModels.length === 1 && selectedModels[0] === '')) {
			if (availableModels.length > 0) {
				if (defaultModels && defaultModels.length > 0) {
					selectedModels = defaultModels.filter((modelId) => availableModels.includes(modelId));
				}

				if (
					selectedModels.length === 0 ||
					(selectedModels.length === 1 && selectedModels[0] === '')
				) {
					// Only fall back to first available model if default models didn't resolve
					selectedModels = [availableModels?.at(0) ?? ''];
				}
			} else {
				selectedModels = [''];
			}
		}

		if (!($user?.role === 'admin' || ($user?.permissions?.chat?.multiple_models ?? true))) {
			selectedModels = selectedModels.length > 0 ? [selectedModels[0]] : [''];
		}

		if ($mobile) {
			await showTabs.set(false);
		}

		if (!embedded && !preserveTabs && $page.url.pathname.includes('/c/')) {
			window.history.replaceState(window.history.state, '', `/`);
		}

		autoScroll = true;

		const previousChatId = $chatId;
		const previousMessageId = history.currentId;
		await resetInput();
		params = structuredClone($selectedFolder?.data?.params ?? {});
		const earlyDraft = preserveInput && (prompt || files.length)
			? { prompt, browserReferenceDraft: messageInput?.getBrowserReferenceDraft(prompt) }
			: null;
		if (!preserveInput) {
			prompt = '';
			files = [];
		}
		const restored = earlyDraft ?? await restoreChatInput(sessionStorage.getItem(getNewChatDraftKey()));
		if (signal.aborted) return;
		// A chat opened or a message sent in the meantime keeps its id and history
		if (($chatId && $chatId !== previousChatId) || history.currentId !== previousMessageId) {
			loading = false;
			return;
		}
		await chatId.set('');
		if (preserveTabs) {
			chatIdProp = '';
			loadedChatIdProp = '';
			chat = null;
			serverContextUsage = null;
		}
		await chatTitle.set('');

		history = {
			messages: {},
			currentId: null
		};
		messageStreams = {};


		chatFiles = [];
		chatVariables = {};
		runIds = null;
		chatTodos = [];

		const youtube = searchParams.get('youtube');
		const loadUrl = searchParams.get('load-url');
		const urls = [
			...(youtube ? [`https://www.youtube.com/watch?v=${youtube}`] : []),
			...(loadUrl ? [loadUrl] : [])
		];
		pendingUrlActions = urls.length ? { urls } : null;

		if (searchParams.get('web-search') === 'true') {
			webSearchEnabled = true;
		}

		if (searchParams.get('image-generation') === 'true') {
			imageGenerationEnabled = true;
		}

		if (searchParams.get('video-generation') === 'true') {
			videoGenerationEnabled = true;
		}

		if (searchParams.get('code-interpreter') === 'true') {
			codeInterpreterEnabled = true;
		}

		if (searchParams.get('tools')) {
			selectedToolIds = searchParams
				.get('tools')
				?.split(',')
				.map((id) => id.trim())
				.filter((id) => id && ($tools ?? []).find((t) => t.id === id));
		} else if (searchParams.get('tool-ids')) {
			selectedToolIds = searchParams
				.get('tool-ids')
				?.split(',')
				.map((id) => id.trim())
				.filter((id) => id && ($tools ?? []).find((t) => t.id === id));
		}

		// Restore tool selection after OAuth redirect
		const pendingToolId = sessionStorage.getItem('pendingOAuthToolId');
		if (pendingToolId) {
			sessionStorage.removeItem('pendingOAuthToolId');
			if (!selectedToolIds.includes(pendingToolId) && !isSystemOAuthTool(pendingToolId)) {
				selectedToolIds = [...selectedToolIds, pendingToolId];
			}
		}
		attachment_overrides = {
			...attachment_overrides,
			tools: { ...attachment_overrides.tools, added: [...new Set([...attachment_overrides.tools.added, ...selectedToolIds])], removed: attachment_overrides.tools.removed.filter((id) => !selectedToolIds.includes(id)) }
		};

		if (signal.aborted) return;
		if (preserveTabs) tabs?.focusMainChat();
		loading = false;
		await tick();
		if (signal.aborted) return;
		// The new-chat input stays mounted through set-up, so set its text either way.
		if (!preserveInput || !prompt || prompt === restored?.prompt) restoreComposerDraft(restored ?? { prompt: '' });
		if (modelSearch) await openModelSelectorWithSearch(modelSearch);

		if ($desktopEvent) {
			const event = $desktopEvent;
			desktopEvent.set(null);
			if (event.type === 'query') {
				const query = event.data?.query;
				const eventFiles = event.data?.files;
				if (eventFiles?.length) {
					for (const ef of eventFiles) {
						files = [...files, { type: 'image', url: ef.dataUrl, name: ef.name }];
					}
				}
				if (query) {
					messageInput?.setTextHandler(query, () => submitHandler(prompt));
				} else if (eventFiles?.length) {
					await tick();
					submitHandler('');
				}
			}
		} else if (searchParams.get('q')) {
			const q = searchParams.get('q') ?? '';

			messageInput?.setTextHandler(q);
		}

		if ($models !== null) {
			selectedModels = selectedModels.map((modelId) =>
				$models.some((model) => model.id === modelId &&
					(!readProject(activeFolder) || isProjectModelCompatible(model))) ? modelId : ''
			);
		}

		await tick();
		if (!$mobile && tabActive) messageInput?.focus({ preventScroll: true });
		if (queuedPrompt) submitHandler(queuedPrompt);
	};

	// The history of a chat shown from the cache, until the server's copy replaces it.
	let cachedHistory: typeof history | null = null;
	const loadChat = async (signal = startChatLoad(), fresh: any = null) => {
		const switching = chatIdProp && chatIdProp !== $chatId;
		const activeRunIds = runIds;
		const targetId = chatIdProp || $chatId;
		if (switching) {
			tabs?.resetForChatSwitch();
			machineContext = null;
			history = { messages: {}, currentId: null };
			for (const [messageId, stream] of Object.entries(messageStreams)) {
				if (stream.chatId !== targetId) delete messageStreams[messageId];
			}
		}
		const initialHistory = { ...history, messages: { ...history.messages } };
		noteChatDebug('loadChat start');
		// chatIdProp is empty for chats started from the home page (URL set via replaceState)
		chatId.set(chatIdProp || $chatId);
		noteChatDebug('loadChat set active chat id');

		if ($temporaryChat) {
			noteChatDebug('loadChat disabling temporary chat');
			temporaryChat.set(false);
		}

		const id = $chatId;
		// Queued messages are sent once the chat loads, so they wait for the server's copy.
		const cached = switching && !$chatRequestQueues[id]?.length ? getCachedChat(id) : null;
		// Loading changes the copy it is given; leaving the chat caches it again.
		cachedChats.delete(id);
		const pending = $pendingChatRequest?.id === id ? $pendingChatRequest.promise : null;
		if (pending) pendingChatRequest.set(null);
		const loadedChat =
			fresh ??
			cached ??
			(await (pending ?? getChatById(getAccessToken(), id, signal)).catch((error) => {
				if (tabbed && !signal.aborted) toast.error(`${error}`);
				console.error('[note-chat] getChatById failed', {
					chatIdProp,
					activeChatId: $chatId,
					error
				});
				return null;
			}));
		if (signal.aborted) return;
		noteChatDebug('getChatById completed', {
			found: !!loadedChat,
			chatId: loadedChat?.id,
			hasChatPayload: !!loadedChat?.chat,
			title: loadedChat?.title
		});

		if (loadedChat) {
			let folderLookupFailed = false;
			const folder = loadedChat.folder_id
				? await getFolderById(getAccessToken(), loadedChat.folder_id, true).catch((error) => {
					folderLookupFailed = true;
					if (!signal.aborted) toast.error(`${error}`);
					return null;
				})
				: null;
			if (signal.aborted || id !== $chatId) return;
			chatFolder = folder;
			chatFolderChatId = id;
			folderModeError = folderLookupFailed || (!!loadedChat.folder_id && !folder && !!readProject(($folders ?? []).find((item) => item.id === loadedChat.folder_id)));
			chat = loadedChat;

			const chatContent = chat.chat;
			attachment_overrides = attachmentOverrides(chatContent?.attachment_overrides, chatContent);
			attachmentsInitialized = false;
			chatVariables = chat?.variables ?? {};

			if (chatContent) {
				noteChatDebug('chat payload found', {
					models: chatContent?.models,
					hasHistory: !!chatContent?.history,
					messageCount: Object.keys(chatContent?.history?.messages ?? {}).length
				});

				selectedModels =
					(chatContent?.models ?? undefined) !== undefined
						? chatContent.models
						: [chatContent.models ?? ''];

				// An empty model list is not evidence that the chat's models are gone.
				if ($models?.length) {
					selectedModels = selectedModels.filter((modelId) =>
						$models.some((model) => model.id === modelId &&
							(!readProject(activeFolder) || isProjectModelCompatible(model)))
					);
				}

				if (!($user?.role === 'admin' || ($user?.permissions?.chat?.multiple_models ?? true))) {
					selectedModels = selectedModels.length > 0 ? [selectedModels[0]] : [''];
				}
				if (
					selectedModels.length === 0 ||
					(selectedModels.length === 1 && selectedModels[0] === '')
				) {
					selectedModels = normalizeSelectedModels(selectedModels);
					noteChatDebug('normalized empty selected models after load', { selectedModels });
				}

				chatContent.history ??= convertMessagesToHistory(chatContent.messages);
				const loadedSequences: Record<string, number> = loadedChat.stream_sequences ?? {};
				// Keep live updates received while the chat was loading.
				const loadedMessages = { ...chatContent.history.messages };
				for (const [messageId, message] of Object.entries(history.messages)) {
					const loadedSequence = loadedSequences[messageId];
					const localSequence = messageStreams[messageId]?.sequence;
					const loadedNewer =
						!message.done &&
						typeof loadedSequence === 'number' &&
						(localSequence === undefined || loadedSequence > localSequence);
					if (initialHistory.messages[messageId] !== message && !loadedNewer)
						chatContent.history.messages[messageId] = {
							...chatContent.history.messages[messageId],
							...message
						};
				}
				if (history.currentId !== initialHistory.currentId)
					chat.current_message_id = history.currentId;
				history = chatContent.history;
				if (chat?.current_message_id && history?.messages?.[chat.current_message_id]) {
					history.currentId = chat.current_message_id;
				}
				for (const [messageId, sequence] of Object.entries(loadedSequences)) {
					const localSequence = messageStreams[messageId]?.sequence;
					if (
						!history.messages[messageId]?.done &&
						(localSequence === undefined || sequence > localSequence)
					) {
						getMessageStream(id, messageId).sequence = sequence;
					}
				}
				await drainStreamQueues(id, true);
				if (signal.aborted) return;
				if (
					switching &&
					roomJoined &&
					Object.values(messageStreams).some((stream) => stream.sequence !== undefined)
				) {
					void refreshChat();
				}

				// Sanitize history: repair orphaned references and structurally-malformed
				// nodes from failed regenerations (#24424, #24157, #20474)
				sanitizeHistory(history);
				cachedHistory = cached ? { ...history, messages: { ...history.messages } } : null;
				if (cached) void refreshChat();

				chatTitle.set(chatContent.title);
				branchPointMessageId =
					chatContent.originalChatId === parentChatId
						? (chatContent.branchPointMessageId ?? null)
						: null;
				if (tabbed) await onEmbeddedChatTitle?.(id, chatContent.title);

				params = structuredClone(chatContent?.params ?? {});
				delete params.note_id;
				chatFiles = structuredClone(chatContent?.files ?? []);

				// Load tasks from chat-level DB field
				chatTodos = chat?.todos ?? [];
				serverContextUsage = chat?.context_usage ?? null;

				if (!fresh) autoScroll = true;
				await tick();
				if (signal.aborted) return;

				// Mark all non-current assistant messages as done
				if (history.currentId) {
					for (const message of Object.values(history.messages)) {
						if (
							message &&
							message.role === 'assistant' &&
							message.id !== history.currentId &&
							message.done !== false
						) {
							message.done = true;
						}
					}
				}

				// Reconcile active tasks with message state:
				// If the response is already done, remaining tasks are just background
				// work (follow-ups, title gen) that shouldn't block the input.
				const pendingRunIds = loadedChat.run_ids ?? [];
				const currentMessage = history.currentId ? history.messages[history.currentId] : null;
				noteChatDebug('task reconciliation completed', {
					pendingTaskCount: pendingRunIds.length,
					hasCurrentMessage: !!currentMessage
				});
				if (runIds === activeRunIds) {
					if (
						pendingRunIds.length &&
						hasLiveReply(history.messages, pendingRunIds, messageStreams)
					) {
						runIds = pendingRunIds;
					} else {
						runIds = null;
						// No active tasks and message incomplete → generation was interrupted
						if (pendingRunIds.length === 0) {
							for (const [messageId, message] of Object.entries(history.messages)) {
								if (
									loadedMessages[messageId] === message &&
									!messageStreams[messageId]?.queue.length &&
									canFinish(message)
								) {
									message.done = true;
									history = history;
								}
							}
						}
					}
				}

				await tick();

				if (signal.aborted) return;
				if (loading) {
					if (chatIdProp && !$temporaryChat) updateLastReadAt(chatIdProp);

					if (signal.aborted) return;
					const restored = await restoreChatInput(
						sessionStorage.getItem(getChatInputKey(chatIdProp)),
						false
					);
					if (signal.aborted) return;
					await setDefaults(!!restored);
					if (signal.aborted) return;
					if (chatContent.input_controls) restoreInputControls(chatContent.input_controls);
					loading = false;
					await tick();
					if (signal.aborted) return;
					// Mounting the editor clears prompt, so apply the saved text afterward.
					if (restored) {
						restoreComposerDraft(restored);
					} else if (embeddedDraft) {
						({ prompt, files } = embeddedDraft);
						messageInput?.setText(prompt, embeddedDraft.chips);
					}
					if (!$mobile && tabActive) messageInput?.focus({ preventScroll: true });
					void processNextInQueue(id);
				}
				return true;
			} else {
				console.warn('[note-chat] chat response missing chat payload', {
					chatIdProp,
					activeChatId: $chatId,
					chat
				});
			}
		}
		console.warn('[note-chat] no chat returned from getChatById', {
			chatIdProp,
			activeChatId: $chatId
		});
		chat = null;
		if (!embedded) await goto('/');
		else loading = false;
		return false;
	};

	const scrollToBottom = async (behavior = 'auto') => {
		await tick();
		if (messagesContainerElement) {
			messagesContainerElement.scrollTo({
				top: messagesContainerElement.scrollHeight,
				behavior
			});
			lastScrollTop = messagesContainerElement.scrollTop;

			// Re-scroll over two frames as content-visibility resolves estimated message heights.
			requestAnimationFrame(() => {
				if (messagesContainerElement && autoScroll) {
					messagesContainerElement.scrollTo({
						top: messagesContainerElement.scrollHeight,
						behavior
					});
					lastScrollTop = messagesContainerElement.scrollTop;
					requestAnimationFrame(() => {
						if (messagesContainerElement && autoScroll) {
							messagesContainerElement.scrollTo({
								top: messagesContainerElement.scrollHeight,
								behavior
							});
							lastScrollTop = messagesContainerElement.scrollTop;
						}
					});
				}
			});
		}
	};

	$: if (
		!loading &&
		(!fullWidthTabs || mainChatActive) &&
		autoScroll &&
		!$page.url.searchParams.has('message')
	) {
		scrollToBottom();
	}

	const scrollToTop = async () => {
		await messagesRef?.scrollToTop();
	};

	const shouldAutoScrollResponse = () =>
		autoScroll && ($settings?.scrollOnResponseGeneration ?? true);

	let scrollRAF = null;
	let contentsRAF = null;
	let pendingScrollTick: boolean = false;
	const autoScrollToBottom = () => {
		if (!shouldAutoScrollResponse() || pendingScrollTick || scrollRAF !== null) return;

		pendingScrollTick = true;
		// 等 Svelte 更新后再排帧，让 Markdown 和消息组件先完成渲染。
		tick().then(() => {
			if (!pendingScrollTick) return;
			pendingScrollTick = false;
			if (!shouldAutoScrollResponse()) return;
			scrollRAF = requestAnimationFrame(() => {
				scrollRAF = null;
				if (!shouldAutoScrollResponse() || !messagesContainerElement) return;
				const { scrollHeight, scrollTop, clientHeight } = messagesContainerElement;
				if (scrollHeight - scrollTop <= clientHeight + 1) return;
				messagesContainerElement.scrollTop = scrollHeight;
				lastScrollTop = messagesContainerElement.scrollTop;
			});
		});
	};

	let processingQueueChats = new Set<string>();
	let chatComponentDestroyed = false;
	onDestroy(() => { chatComponentDestroyed = true; });
	let inputSubmitting = false;
	const restoreFailedDrafts = (recovered: { prompt: string; files: any[]; chips?: InlineChipRange[] }[]) => {
		const merged = mergePromptChips([...recovered, { prompt, chips: messageInput?.getInlineChips(prompt) }]);
		prompt = merged.text;
		files = recovered.reduce((current, draft) => mergeFiles(current, draft.files), files);
		messageInput?.setText(prompt, merged.chips);
	};
	$: if (!loading && messageInput && $chatId && (!isSavedChatId($chatId) || chat?.id === $chatId) && $chatRecoveredDrafts[$chatId]?.length) {
		const recovered = $chatRecoveredDrafts[$chatId];
		chatRecoveredDrafts.update((drafts) => {
			const { [$chatId]: _, ...remaining } = drafts;
			return remaining;
		});
		restoreFailedDrafts(recovered);
	}
	class TaskInputEnded extends Error {}

	const activeResponse = () => {
		const current = history.currentId ? history.messages[history.currentId] : null;
		if (current?.role === 'assistant' && !current.done) return current;
		const siblings = current?.parentId ? history.messages[current.parentId]?.childrenIds ?? [] : [];
		return siblings.map((id) => history.messages[id]).find((message) => message?.role === 'assistant' && !message.done) ?? null;
	};

	const updateQueuedItem = (chatId: string, id: string, patch: Record<string, any>) => {
		chatRequestQueues.update((queues) => ({
			...queues,
			[chatId]: (queues[chatId] ?? []).map((item) => item.id === id ? { ...item, ...patch } : item)
		}));
	};
	const removeQueuedItem = (chatId: string, id: string) => {
		chatRequestQueues.update((queues) => ({
			...queues, [chatId]: (queues[chatId] ?? []).filter((item) => item.id !== id)
		}));
	};

	$: messageQueue = $chatRequestQueues[$chatId] ?? [];

	const processNextInQueue = async (targetChatId: string) => {
		if (chatComponentDestroyed || processingQueueChats.has(targetChatId) || targetChatId !== $chatId || inputSubmitting || loading || processing || activeResponse()) return;
		const item = ($chatRequestQueues[targetChatId] ?? [])[0];
		if (!item || item.error || item.sending || item.editing || item.delivery ||
			(item.files ?? []).some((file) => ['uploading', 'error'].includes(file.status))) return;

		processingQueueChats.add(targetChatId);
		updateQueuedItem(targetChatId, item.id, { sending: true });
		try {
			const result = await submitPrompt(item.prompt, item.files, item.chips);
			if (result?.status !== 'submitted') throw new Error($i18n.t('Failed to send message'));
			removeQueuedItem(targetChatId, item.id);
		} catch (error) {
			updateQueuedItem(targetChatId, item.id, { sending: false, error: getErrorMessage(error) });
		} finally {
			processingQueueChats.delete(targetChatId);
			if ($chatId === targetChatId && !activeResponse()) void processNextInQueue(targetChatId);
		}
	};

	const deliverTaskInput = async (
		targetChatId: string, target: { taskId: string; messageId: string },
		item: { id: string; prompt: string; files: any[]; chips?: InlineChipRange[] }
	) => {
		let result;
		try {
			result = await submitTaskInput(getAccessToken(), target.taskId, {
				chat_id: targetChatId, message_id: target.messageId, id: item.id,
				content: item.prompt, files: item.files, chips: item.chips
			});
			while (result.status === 'pending' || result.status === 'claimed') {
				await new Promise((resolve) => setTimeout(resolve, 500));
				result = await getTaskInputStatus(getAccessToken(), target.taskId, item.id, targetChatId, target.messageId);
			}
		} catch (error) {
			if (error?.status === 409) throw new TaskInputEnded($i18n.t('The response ended before the message could be delivered'));
			throw error;
		}
		if (result.status === 'closed') throw new TaskInputEnded($i18n.t('The response ended before the message could be delivered'));
		if (result.status === 'failed') throw new TaskInputEnded($i18n.t('Failed to send message'));
		if (result.status !== 'delivered') throw new Error($i18n.t('Failed to send message'));
	};

	const sendQueuedMessageNow = async (id: string) => {
		const targetChatId = $chatId;
		if (processingQueueChats.has(targetChatId)) return;
		const item = ($chatRequestQueues[targetChatId] ?? []).find((entry) => entry.id === id);
		if (!item || item.sending || item.editing || (item.files ?? []).some((file) => ['uploading', 'error'].includes(file.status))) return;
		const response = activeResponse();
		if (!response && !item.delivery) {
			chatRequestQueues.update((queues) => ({
				...queues, [targetChatId]: [{ ...item, error: undefined }, ...(queues[targetChatId] ?? []).filter((entry) => entry.id !== id)]
			}));
			await processNextInQueue(targetChatId);
			return;
		}
		const target = item.delivery ?? (response ? {
			taskId: response.meta?.run_id ?? response.meta?.task_id ?? (runIds?.length === 1 ? runIds[0] : ''),
			messageId: response.id, inputId: uuidv4()
		} : null);
		if (!target?.taskId) {
			toast.error($i18n.t('The current response is still starting; try again.'));
			return;
		}
		updateQueuedItem(targetChatId, id, { sending: true, error: undefined, delivery: target });
		try {
			await deliverTaskInput(targetChatId, target, { ...item, id: target.inputId });
			removeQueuedItem(targetChatId, id);
		} catch (error) {
			const detail = getErrorMessage(error);
			updateQueuedItem(targetChatId, id, {
				sending: false, error: detail,
				...((error instanceof TaskInputEnded || error?.status === 409) ? { delivery: undefined } : {})
			});
			toast.error(detail);
		} finally {
			if ($chatId === targetChatId && !activeResponse()) void processNextInQueue(targetChatId);
		}
	};

	const queuedMessageChatId = (id: string) =>
		Object.keys(get(chatRequestQueues)).find((chatId) => get(chatRequestQueues)[chatId].some((item) => item.id === id));
	const startEditingQueuedMessage = (id: string) => updateQueuedItem($chatId, id, { editing: true });
	const editQueuedMessage = (id: string, content?: string | null) => {
		const targetChatId = queuedMessageChatId(id);
		if (!targetChatId) return;
		const item = (get(chatRequestQueues)[targetChatId] ?? []).find((entry) => entry.id === id);
		if (!item || item.sending || item.delivery) return;
		updateQueuedItem(targetChatId, id, {
			editing: false,
			...(content != null ? {
				prompt: content, chips: rebaseInlineChips(item.prompt, content, item.chips), error: undefined, delivery: undefined
			} : {})
		});
		void processNextInQueue(targetChatId);
	};
	const moveQueuedMessage = (id: string, direction: number) => {
		const targetChatId = $chatId;
		if (processingQueueChats.has(targetChatId)) return;
		chatRequestQueues.update((queues) => {
			const queue = [...(queues[targetChatId] ?? [])];
			const index = queue.findIndex((item) => item.id === id);
			const next = index + direction;
			if (index < 0 || next < 0 || next >= queue.length || queue[index].editing || queue[next].editing) return queues;
			[queue[index], queue[next]] = [queue[next], queue[index]];
			return { ...queues, [targetChatId]: queue };
		});
		void processNextInQueue(targetChatId);
	};
	const deleteQueuedMessage = (id: string) => {
		const queueKey = $chatId;
		const item = ($chatRequestQueues[queueKey] ?? []).find((entry) => entry.id === id);
		if (!item || item.sending || item.delivery) return;
		removeQueuedItem(queueKey, id);
		void processNextInQueue($chatId);
	};

	const chatCompletedHandler = async (_chatId, modelId, responseMessageId, messages) => {
		// Backend handles outlet filters and persistence inline.
		// Just refresh the sidebar chat list.
		if ($chatId == _chatId && !$temporaryChat) {
			await refreshChatList(getAccessToken());
		}
	};

	const chatActionHandler = async (_chatId, actionId, modelId, responseMessageId, event = null) => {
		const messages = createMessagesList(history, responseMessageId);
		// Actions can also update this message through events.
		const original = structuredClone(history.messages[responseMessageId]);

		const res = await chatAction(getAccessToken(), actionId, {
			model: modelId,
			messages: messages.map((m) => ({
				id: m.id,
				role: m.role,
				content: getOutputText(m.output) || m.content,
				info: m.info ? m.info : undefined,
				timestamp: m.timestamp,
				...(m.sources ? { sources: m.sources } : {})
			})),
			...(event ? { event: event } : {}),
			chat_id: _chatId,
			session_id: $socket?.id,
			id: responseMessageId
		}).catch((error) => {
			toast.error(`${error}`);
			if ($chatId === _chatId && history.messages[responseMessageId]) {
				history.messages[responseMessageId].error = { content: error };
			}
			return null;
		});

		if ($chatId !== _chatId) return;

		let changed = !equal(original, history.messages[responseMessageId]);
		if (res?.messages) {
			// Update chat history with the new messages
			for (const message of res.messages) {
				const updated = {
					...history.messages[message.id],
					...(history.messages[message.id].content !== message.content
						? { originalContent: history.messages[message.id].content }
						: {}),
					...(typeof message.content === 'string' && history.messages[message.id].output?.length
						? { output: setOutputText(history.messages[message.id].output, message.content) }
						: {}),
					...message
				};
				if (!equal(history.messages[message.id], updated)) {
					history.messages[message.id] = updated;
					changed = true;
				}
			}
		}

		if (changed && !$temporaryChat) {
			chat = await updateChatById(getAccessToken(), _chatId, {
				models: selectedModels,
				messages: createMessagesList(history, responseMessageId),
				history: history,
				files: chatFiles
			});

			await refreshChatList(getAccessToken());
		}
	};

	const getChatEventEmitter = async (modelId: string, chatId: string = '') => {
		return setInterval(() => {
			$socket?.emit('usage', {
				action: 'chat',
				model: modelId,
				chat_id: chatId
			});
		}, 1000);
	};

	const createMessagePair = async (userPrompt) => {
		if (isShared) return;
		messageInput?.setText('');
		if (selectedModels.length === 0) {
			toast.error($i18n.t('Model not selected'));
		} else {
			const userMessageId = uuidv4();

			const responseMessages = [];
			for (const [modelIdx, modelId] of selectedModels.entries()) {
				const model = ($models ?? []).filter((m) => m.id === modelId).at(0);

				if (model) {
					const responseMessageId = uuidv4();
					responseMessages.push({
						id: responseMessageId,
						parentId: userMessageId,
						childrenIds: [],
						role: 'assistant',
						user_id: $user?.id,
						content: `[RESPONSE] ${responseMessageId}`,
						done: true,

						model: modelId,
						modelName: model.name ?? model.id,
						modelIdx: modelIdx,
						timestamp: Math.floor(Date.now() / 1000)
					});
				}
			}

			if (responseMessages.length === 0) {
				toast.error($i18n.t('Model not found'));
				return;
			}

			const messages = createMessagesList(history, history.currentId);
			const parentMessage = messages.length !== 0 ? messages.at(-1) : null;

			const userMessage = {
				id: userMessageId,
				parentId: parentMessage ? parentMessage.id : null,
				childrenIds: responseMessages.map((m) => m.id),
				role: 'user',
				user_id: $user?.id,
				user: { id: $user?.id, name: $user?.name },
				content: userPrompt ? userPrompt : `[PROMPT] ${userMessageId}`,
				timestamp: Math.floor(Date.now() / 1000),
				models: selectedModels
			};

			if (parentMessage) {
				parentMessage.childrenIds.push(userMessageId);
				history.messages[parentMessage.id] = parentMessage;
			}
			history.messages[userMessageId] = userMessage;
			for (const responseMessage of responseMessages) {
				history.messages[responseMessage.id] = responseMessage;
			}

			history.currentId = responseMessages.at(-1).id;

			await tick();

			if (autoScroll) {
				scrollToBottom();
			}

			const _chatId = $chatId || (await getChatId(history));
			if (_chatId === null) return;
			if (!_chatId) {
				await initChatHandler(history);
			} else if (!$temporaryChat) {
				const pair = [userMessage, ...responseMessages];
				await addChatMessagesById(
					getAccessToken(),
					_chatId,
					Object.fromEntries(pair.map((message) => [message.id, message]))
				).catch((error) => toast.error(`${error}`));
			}
		}
	};

	const addMessages = async ({ modelId, parentId, messages }) => {
		const model = ($models ?? []).filter((m) => m.id === modelId).at(0);

		let parentMessage = history.messages[parentId];
		let currentParentId = parentMessage ? parentMessage.id : null;
		for (const message of messages) {
			let messageId = uuidv4();

			if (message.role === 'user') {
				const userMessage = {
					id: messageId,
					parentId: currentParentId,
					childrenIds: [],
					timestamp: Math.floor(Date.now() / 1000),
					...message
				};

				if (parentMessage) {
					parentMessage.childrenIds.push(messageId);
					history.messages[parentMessage.id] = parentMessage;
				}

				history.messages[messageId] = userMessage;
				parentMessage = userMessage;
				currentParentId = messageId;
			} else {
				const responseMessage = {
					id: messageId,
					parentId: currentParentId,
					childrenIds: [],
					done: true,
					model: model.id,
					modelName: model.name ?? model.id,
					modelIdx: 0,
					timestamp: Math.floor(Date.now() / 1000),
					...message
				};

				if (parentMessage) {
					parentMessage.childrenIds.push(messageId);
					history.messages[parentMessage.id] = parentMessage;
				}

				history.messages[messageId] = responseMessage;
				parentMessage = responseMessage;
				currentParentId = messageId;
			}
		}

		history.currentId = currentParentId;
		await tick();

		if (autoScroll) {
			scrollToBottom();
		}

		if (!$chatId) {
			await initChatHandler(history);
		} else {
			await saveChatHandler($chatId, history);
		}
	};

	const responseCompletionEventHandler = (data, message) => {
		message.output = applyResponseStreamEvent(message.output ?? [], data);

		if (data?.type === 'response.output_text.delta') {
			const value = data.delta ?? '';
			if (!(message.content == '' && value == '\n')) {
				message.content += value;

				if (navigator.vibrate && ($settings?.hapticFeedback ?? false)) {
					navigator.vibrate(5);
				}
			}
		} else if (data?.type === 'response.completed' || data?.type?.endsWith('.done')) {
			message.content = getOutputText(message.output) || message.content;
		}

		history.messages[message.id] = message;
		history = history;
	};

	const chatCompletionEventHandler = async (data, message, chatId, shared = false) => {
		const {
			id,
			done,
			choices,
			content,
			output,
			sources,
			selected_model_id,
			strategy,
			error,
			usage,
			context_breakdown
		} = data;

		for (const key of ['audio_understanding', 'video_understanding', 'media_fallbacks', 'input_context']) {
			if (data.meta?.[key]) message.meta = { ...message.meta, [key]: data.meta[key] };
		}

		if (error) {
			if (shared) message.error = error;
			else handleOpenAIError(error, message);
		}

		// Store raw OR-aligned output items from backend
		if (output) {
			message.output = output;
			message.content = getOutputText(output);
			if (
				data.type === 'response.output_text.delta' &&
				!shared &&
				navigator.vibrate &&
				$settings?.hapticFeedback
			) {
				navigator.vibrate(5);
			}
		}

		if (sources && !message?.sources) {
			message.sources = sources;
		}

		if (choices && !output) {
			if (choices[0]?.message?.content) {
				// Non-stream response
				message.content += choices[0]?.message?.content;
			} else {
				// Stream response
				let value = choices[0]?.delta?.content ?? '';
				if (message.content == '' && value == '\n') {
					console.log('Empty response');
				} else {
					message.content += value;

					if (!shared && navigator.vibrate && ($settings?.hapticFeedback ?? false)) {
						navigator.vibrate(5);
					}
				}
			}
		}

		if (content && !output) {
			// REALTIME_CHAT_SAVE is disabled
			message.content = content;

			if (!shared && navigator.vibrate && ($settings?.hapticFeedback ?? false)) {
				navigator.vibrate(5);
			}
		}

		if (selected_model_id) {
			message.selectedModelId = selected_model_id;
			message.strategy = strategy ?? null;
		}

		if (usage) {
			message.usage = usage;
			captureUsageCheckpoint(message);
		}

		if (context_breakdown) {
			message.contextBreakdown = context_breakdown;
		}

		history.messages[message.id] = message;
		history = history;

		if (done) {
			message.done = true;
			message.meta = { ...message.meta, response_ended_at: Date.now() / 1000 };
			if (shared) return;
			if (message.error) {
				await processNextInQueue(chatId);
				return;
			}
			const visibleContent =
				getOutputText(message?.output) || removeAllDetails(message?.content ?? '');

			if ($settings.responseAutoCopy) {
				copyToClipboard(visibleContent);
			}

			history.messages[message.id] = message;

			await tick();
			if (shouldAutoScrollResponse()) {
				scrollToBottom();
			}

			// Fire-and-forget: run chatCompletedHandler for background work
			// (outlet filters, chat save, title gen, follow-ups, tags)
			// without blocking the user from sending new messages.
			chatCompletedHandler(
				chatId,
				message.model,
				message.id,
				createMessagesList(history, message.id)
			);

			// Process next queued request if any
			await processNextInQueue(chatId);
		}

	};

	// Chat functions

	const maybePromoteQuickChat = async (parentId: string | null, modelIds: string[], content: string, draft: any[]) => {
		const threshold = $config?.features?.auto_project_message_threshold ?? 0;
		if (terminalChat || !threshold || !$config?.features?.enable_tool_servers || !$config?.features?.enable_folders ||
			($user?.role !== 'admin' && $user?.permissions?.features?.folders === false) ||
			$temporaryChat || isShared || activeFolder || draftFolderId || chat?.folder_id ||
			chat?.meta?.internal || chat?.archived || chat?.chat?.workspace_has_files) return;
		const terminals = getAccessibleProjectTerminals($machines).map((machine) => machine.id).filter(Boolean);
		if (!terminals.length || !modelIds.every((mid) => isProjectModelCompatible($models?.find((model) => model.id === mid)))) return;
		const previous = createMessagesList(history, parentId);
		if (previous.filter((message) => message.role === 'user').length + 1 < threshold) return;
		const id = $chatId || await getChatId(history, false, true);
		if (!id || !isSavedChatId(id) || $chatId !== id) return;
		const folder = await promoteQuickChat(getAccessToken(), id, {
			parent_id: parentId, prompt_excerpt: content, model_ids: modelIds, terminal_ids: terminals,
			workspace_files: draft.flatMap((file) => {
				const machine = machineIdOf(file);
				return file.type === 'filesystem' && file.session_id === id && machine
					? [{ machine_id: machine, path: file.path || file.id }] : [];
			}),
			params: { ...$settings?.params, ...Object.fromEntries(Object.entries(params).filter(([, value]) => value != null)) }
		});
		if (!folder || $chatId !== id) return id;
		applyFileHandoff(folder, id, draft);
		chatFolder = folder;
		chatFolderChatId = id;
		chat = { user_id: $user.id, ...chat, id, folder_id: folder.id };
		await tick();
		await folderAttachmentsRequest;
		await tick();
		void Promise.all([refreshChatList(getAccessToken()), refreshFolderChatLists(null), refreshFolderChatLists(folder.id)])
			.catch((error) => console.warn('刷新项目列表失败', error));
		if ($chatId === id && folderModeError) throw new Error('会话已移入项目，请刷新后继续。');
		return id;
	};

	const submitPrompt = async (inputContent: string, inputFiles: any[], chips?: InlineChipRange[]) => {
		if (selectedModels.includes('')) throw new Error($i18n.t('Model not selected'));
		if ($selectedFolder && !$chatId) {
			if (tabs?.openFeatureTab('chat', false, inputContent, inputFiles, chips)) {
				atSelectedModel = undefined;
				draftTaskId = null;
				return { status: 'submitted' as const };
			}
			return { status: 'deferred' as const };
		}
		const submissionId = $chatId;
		const submissionHistory = history;
		const currentId = history.currentId;
		const overrideModel = atSelectedModel?.id;
		const _files = structuredClone(inputFiles);
		const preparedId = await maybePromoteQuickChat(currentId, overrideModel ? [overrideModel] : selectedModels, inputContent, _files);
		if ($chatId !== (preparedId ?? submissionId) || history !== submissionHistory || history.currentId !== currentId)
			return { status: 'rejected' as const };

		chatFiles.push(
			..._files.filter(
				(item) =>
					['doc', 'text', 'note', 'canvas', 'artifact', 'chat', 'folder', 'collection'].includes(item.type) ||
					(item.type === 'file' && !isRasterImageContentType(item?.content_type) &&
						!($temporaryChat && isInlineMedia(item.url)))
			)
		);
		chatFiles = chatFiles.filter(
			// One copy per attachment; the model does not need an encore.
			(item, index, array) => array.findIndex((i) => equal(i, item)) === index
		);

		// Create user message
		const userMessageId = uuidv4();
		const userMessage = {
			id: userMessageId,
			parentId: history.currentId ?? null,
			childrenIds: [],
			role: 'user',
			user: { id: $user?.id, name: $user?.name },
			user_id: $user?.id,
			content: inputContent,
			...(chips?.length ? { chips } : {}),
			files: _files.length > 0 ? _files : undefined,
			timestamp: Math.floor(Date.now() / 1000), // Unix epoch
			models: selectedModels
		};

		history.messages[userMessageId] = userMessage;

		// Append messageId to childrenIds of parent message
		if (history.currentId !== null) {
			history.messages[history.currentId].childrenIds = [...history.messages[history.currentId].childrenIds, userMessageId];
		}

		history.currentId = userMessageId;

		messageInput?.focus({ preventScroll: true });

		saveSessionSelectedModels();

		try {
			return await sendMessage(history, userMessageId);
		} catch (error) {
			if (history === submissionHistory) {
				const errorMessage = getErrorMessage(error);
				toast.error(errorMessage);
				for (const id of history.messages[userMessageId]?.childrenIds ?? []) {
					const message = history.messages[id];
					if (message?.role === 'assistant' && !message.done) {
						message.done = true;
						message.error = { content: errorMessage };
					}
				}
				history = history;
			}
			return { status: 'rejected' as const };
		}
	};

	let compacting = false;
	const handleManualCompact = async () => {
		if (!contextCompactionEnabled) {
			toast.message($i18n.t('Context compaction is disabled'));
			return;
		}

		if (!$chatId || !history?.currentId) {
			toast.message($i18n.t('No chat to compact'));
			return;
		}

		const currentMessage = history.messages?.[history.currentId];
		if (
			generating ||
			runIds?.length ||
			(currentMessage?.role === 'assistant' && !currentMessage.done)
		) {
			toast.warning($i18n.t('Wait for the current response to finish before compacting.'));
			return;
		}

		if (compacting) return;
		compacting = true;
		const model = atSelectedModel?.id ?? selectedModels.find((modelId) => modelId);
		const compactChatId = $chatId;
		const toastId = toast.loading($i18n.t('Compacting context...'), { duration: Infinity });

		try {
			const result = await compactChatById(getAccessToken(), compactChatId, model);
			if (!result?.compacted) {
				const skippedReason =
					result?.reason === 'too_short'
						? $i18n.t('Chat is too short to compact')
						: result?.reason === 'empty'
							? $i18n.t('No chat to compact')
							: result?.reason === 'disabled'
								? $i18n.t('Context compaction is disabled')
								: $i18n.t('Nothing to compact');
				toast.message(skippedReason, { id: toastId, duration: 4000 });
			} else {
				toast.success($i18n.t('Context compacted'), { id: toastId, duration: 4000 });
			}
			if ($chatId !== compactChatId) return;

			serverContextUsage = result?.context_usage ?? serverContextUsage;
			await loadChat();
		} catch (error) {
			toast.error(String(error?.detail ?? error?.message ?? $i18n.t('Context compaction failed')), {
				id: toastId,
				duration: 4000
			});
		} finally {
			compacting = false;
			messageInput?.focus({ preventScroll: true });
		}
	};

	const handleStatusCommand = () => {
		messageInput?.showStatus();
		messageInput?.focus({ preventScroll: true });
	};

	const handleModelCommand = (modelId = '') => {
		if (!modelId) {
			const currentModels = (atSelectedModel?.id ? [atSelectedModel.id] : selectedModels).filter(
				Boolean
			);
			toast.message(
				currentModels.length
					? $i18n.t('Current model: {{models}}', { models: currentModels.join(', ') })
					: $i18n.t('Model not selected')
			);
			messageInput?.setText('');
			prompt = '';
			messageInput?.focus({ preventScroll: true });
			return;
		}

		const model = ($models ?? []).find((model) => model.id === modelId);
		if (!model) {
			toast.error($i18n.t('Model not found: {{modelId}}', { modelId }));
			messageInput?.setText('');
			prompt = '';
			messageInput?.focus({ preventScroll: true });
			return;
		}

		atSelectedModel = undefined;
		selectedModels = [model.id];
		saveControls(selectedModels);
		saveSessionSelectedModels();
		toast.success($i18n.t('Model switched to: {{modelId}}', { modelId: model.id }));
		messageInput?.setText('');
		prompt = '';
		messageInput?.focus({ preventScroll: true });
	};

	const handleForkChat = async (messageId: string | null = null) => {
		if (!$chatId || $temporaryChat || !history?.currentId) {
			toast.message($i18n.t('No chat to fork'));
			return;
		}
		if (!($user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true))) {
			toast.error($i18n.t('Access prohibited'));
			return;
		}

		const forkedMessage = history.messages?.[messageId ?? history.currentId];
		if (
			generating ||
			runIds?.length ||
			(forkedMessage?.role === 'assistant' && !forkedMessage.done)
		) {
			toast.warning($i18n.t('Wait for the current response to finish before forking.'));
			return;
		}

		const toastId = toast.loading($i18n.t('Forking chat...'), { duration: Infinity });

		try {
			const result = await forkChatById(
				getAccessToken(),
				$chatId,
				messageId ?? history.currentId
			);

			if (result?.id) {
				if (!embedded) {
					await goto(`/c/${result.id}`);
					await refreshChatList(getAccessToken(), { refreshPinned: true });
				} else if (tabbed) {
					await onSelectEmbeddedChat?.(result.id);
					await refreshChatList(getAccessToken(), { refreshPinned: true });
				}
				toast.success($i18n.t('Chat forked'), { id: toastId, duration: 4000 });
			} else {
				toast.error($i18n.t('Failed to fork chat'), { id: toastId, duration: 4000 });
			}
		} catch (error) {
			toast.error(`${error}`, { id: toastId, duration: 4000 });
		} finally {
			messageInput?.focus({ preventScroll: true });
		}
	};

	// Note chats can't be forked.
	const forkHandler = embedded && !tabbed ? null : handleForkChat;

	const clearCommandInput = () => {
		messageInput?.setText('');
		prompt = '';
	};

	let tabs: Tabs;
	let messageTarget: import('$lib/apis/machines').MachineTarget | null = null;
	let canRunShell = false;
	const runChatShell = writable<((command: string) => void) | null>(null);
	setContext('runChatShell', runChatShell);
	let openWorkspacePath: ((path: string, model?: string) => void) | null = null;
	$: {
		const source = !embedded && !isShared && chat?.id === $chatId && messageTarget?.context.chatId === $chatId
			? messageTarget : null;
		openWorkspacePath = source ? (path, model) => tabs?.openMessagePath(source, path, model) : null;
		runChatShell.set(source && canRunShell ? (command) => tabs?.runMessageShell(source, command) : null);
	}
	let fullWidthTabs = false;
	let mainChatActive = false;
	let chatTabVisible = false;
	let mainChatStyle = '';
	let mainChatGroupId = '';
	export let tabTitleEditor: import('svelte').Snippet | undefined = undefined;
	let editingTitle = false;
	let titleDraft = '';
	let titleInput: HTMLInputElement;
	let generatingTitle = false;
	let titleEditChatId = '';
	// Folder owners can rename chats others made in their folders.
	$: canRename =
		!isShared ||
		(!!chat?.folder_id &&
			($folders ?? []).find((folder) => folder.id === chat.folder_id)?.user_id === $user?.id);
	$: if (loading || !canRename || $temporaryChat || $chatId !== titleEditChatId)
		editingTitle = false;
	$: tabTitleEditor = editingTitle ? renderTitleEditor : undefined;
	/** A chat's actions on its tab: the Navbar's for the main chat, the chat menu for a side chat. */
	export let tabActions: import('svelte').Snippet | undefined = undefined;
	/** The tab bar's actions while this chat is focused: the Navbar's for the main chat, the status for a side chat. */
	export let tabBarActions: import('svelte').Snippet | undefined = undefined;
	let showShareModal = false;
	$: showChatMenu =
		!loading &&
		!!$chatId &&
		!!history.currentId &&
		(!isNearTop ||
			(!isShared && !$temporaryChat) ||
			$user?.role === 'admin' ||
			($user?.permissions?.chat?.export ?? true));
	// Renaming hides the menu, like the tab's close button.
	$: chatMenu = showChatMenu && !editingTitle ? renderChatMenu : undefined;
	let showChatStatus = false;
	$: chatThreads = $chatId && !$temporaryChat && !isShared ? createChatThreads($chatId) : null;
	$: chatStatus = showChatMenu && !$temporaryChat && !isShared ? renderChatStatus : undefined;
	$: if (embedded && tabbed) tabActions = chatMenu;
	// A temporary chat's Save takes the place Status has on a saved chat.
	$: saveChat =
		!loading &&
		!streaming &&
		!!$chatId &&
		!!history.currentId &&
		$temporaryChat &&
		($user?.role === 'user'
			? ($user?.permissions?.chat?.temporary ?? true) &&
				!($user?.permissions?.chat?.temporary_enforced ?? false)
			: true)
			? renderSaveChat
			: undefined;
	$: if (embedded && tabbed) tabBarActions = chatStatus ?? saveChat;

	export const getOverview = () => ({ history, chatUser: chatOwner, showMessage });

	export const startRename = async () => {
		if (
			loading ||
			!canRename ||
			!$chatId ||
			$temporaryChat ||
			isTemporaryChatId($chatId) ||
			generatingTitle
		)
			return;
		titleEditChatId = $chatId;
		titleDraft = $chatTitle;
		editingTitle = true;
		await tick();
		setTimeout(() => {
			titleInput?.focus();
			titleInput?.select();
		}, 0);
	};

	const editChatTitle = async () => {
		// Generating a title disables and blurs the field; wait for the generated value.
		if (!editingTitle || generatingTitle) return;
		editingTitle = false;
		const title = titleDraft.trim();
		if (title === $chatTitle) return;
		if (!title) {
			toast.error($i18n.t('Title cannot be an empty string.'));
			return;
		}
		const id = $chatId;
		try {
			const updated = await updateChatById(getAccessToken(), id, { title });
			if (!updated) return;
			setChatTitle(id, title);
			if ($chatId === id) {
				chatTitle.set(title);
				if (embedded) await onEmbeddedChatTitle?.(id, title);
			}
			await refreshChatList(getAccessToken(), { refreshPinned: true });
			await refreshFolderChatLists();
		} catch (error) {
			toast.error(`${error}`);
		}
	};

	const generateChatTitle = async () => {
		const id = $chatId;
		generatingTitle = true;
		titleDraft = '';
		const branch = createMessagesList(history, history.currentId);
		const messages = branch.map((message) => ({
			role: message.role,
			content: getOutputText(message.output) || message.content || ''
		}));
		const modelId = selectedModels.find((modelId: string) => modelId) ?? '';
		const responseMessage = branch
			.filter((message) => message.role === 'assistant' && message.model === modelId)
			.at(-1);
		const generatedTitle = await generateTitle(
			getAccessToken(),
			responseMessage?.selectedModelId ?? modelId,
			messages
		).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		generatingTitle = false;
		if ($chatId !== id || !editingTitle) return;
		titleDraft = generatedTitle || $chatTitle;
		await editChatTitle();
	};

	let folderTabActions: import('svelte').Snippet | undefined;
	// The folder page's open section; past Overview it follows the folder's name in the main tab, like a breadcrumb.
	let folderSection: import('$lib/utils/folders').FolderSection = 'overview';
	$: folderSectionLabel =
		folderSection === 'overview'
			? null
			: {
					chats: $i18n.t('Chats'),
					tasks: $i18n.t('Tasks'),
					library: $i18n.t('Library'),
					knowledge: $i18n.t('Knowledge')
				}[folderSection];

	// Renaming the folder from its tab saves like the Edit Folder modal.
	const renameFolder = async (folderId: string, name: string) => {
		try {
			const updated = await updateFolderById(getAccessToken(), folderId, { name });
			if (!updated) return;
			updateFolderDetails(folderId, updated);
			selectedFolder.update((current) =>
				current?.id === folderId ? { ...current, ...updated } : current
			);
			await Promise.all([refreshChatList(getAccessToken()), refreshFolderChatLists(null)]);
		} catch (error) {
			toast.error(String(error));
		}
	};


	let chatIdRequest: {
		history: typeof history;
		signal: AbortSignal;
		promise: Promise<string | null>;
	} | null = null;
	let registeredTemporaryChat = '';
	let temporaryChatPreparation: { registration: string; promise: Promise<void> } | null = null;
	const prepareTemporaryTerminal = async (id: string, _history: typeof history, signal: AbortSignal) => {
		const sessionId = $socket?.id;
		if (!sessionId) throw new Error('Terminal access requires an active connection.');
		const registration = `${id}:${sessionId}`;
		if (registeredTemporaryChat !== registration) {
			const preparation = temporaryChatPreparation?.registration === registration
				? temporaryChatPreparation
				: { registration, promise: registerTemporaryChat(getAccessToken(), id, sessionId).then(() => {}) };
			temporaryChatPreparation = preparation;
			try {
				await preparation.promise;
			} finally {
				if (temporaryChatPreparation === preparation) temporaryChatPreparation = null;
			}
			if (history !== _history || signal.aborted || $socket?.id !== sessionId) return false;
			registeredTemporaryChat = registration;
		}
		return history === _history && !signal.aborted && $socket?.id === sessionId;
	};
	const getChatId = async (_history: typeof history, ensureTerminal = false, ensurePersistent = false): Promise<string | null> => {
		const signal = chatLoadController.signal;
		if (history !== _history || signal.aborted || folderModeError) return null;
		if (chatIdRequest?.history === _history && chatIdRequest.signal === signal) {
			const pending = chatIdRequest;
			const id = await pending.promise;
			if (history !== _history || signal.aborted) return null;
			if ((ensurePersistent && !id) || (ensureTerminal && (!id || (isTemporaryChatId(id) &&
				registeredTemporaryChat !== `${id}:${$socket?.id}`)))) {
				if (chatIdRequest === pending) chatIdRequest = null;
				return getChatId(_history, ensureTerminal, ensurePersistent);
			}
			return id;
		}
		const machineSelected =
			$config?.features?.enable_tool_servers && !!$selectedMachineId;
		const needsTerminal = !!project && (ensureTerminal || machineSelected || tabs?.hasTerminalTabs());
		const request = { history: _history, signal, promise: Promise.resolve<string | null>(null) };
		request.promise = (async () => {
			let id = $chatId;
			if (!id) {
				if (embedded && onCreateEmbeddedChat && !$temporaryChat) {
					const createdChat = await onCreateEmbeddedChat({ models: selectedModels, params, variables: chatVariables });
					if (history !== _history || signal.aborted) return null;
					if (!createdChat?.id) throw new Error($i18n.t('Failed to create chat'));
					chat = createdChat;
					id = createdChat.id;
					loadedChatIdProp = id;
					chatId.set(id);
					chatTitle.set(createdChat?.chat?.title ?? createdChat?.title ?? $i18n.t('Chat'));
					params = structuredClone(createdChat?.chat?.params ?? {});
					delete params.note_id;
					chatFiles = mergeFiles(chatFiles, createdChat?.chat?.files ?? []);
					await onSelectEmbeddedChat?.(id);
				} else if ($temporaryChat || terminalChat || needsTerminal || ensurePersistent || tabbed) {
					id = await initChatHandler(_history, needsTerminal);
					if (!id) return null;
				}
			}
			if (history !== _history || signal.aborted) return null;
			if (id && needsTerminal && isTemporaryChatId(id) &&
				!(await prepareTemporaryTerminal(id, _history, signal))) return null;
			await tick();
			if (history !== _history || signal.aborted) return null;
			if (id) {
				await tabs?.attachChatViewTo(id);
				if (history === _history && $chatId === id && !signal.aborted && createdEmptyChatIds.has(id))
					await initializeMachineDirectory(id, signal);
			}
			return history === _history && $chatId === id && !signal.aborted ? id : null;
		})();
		chatIdRequest = request;
		try {
			return await request.promise;
		} finally {
			if (chatIdRequest === request) chatIdRequest = null;
		}
	};
	setContext('ensureMachineChat', (_history = history) => terminalChat && !isSavedChatId($chatId)
		? Promise.resolve(null) : getChatId(_history, !!project, true));
	const machineUploads = new Map<any, Promise<void>>();
	setContext('uploadChatMachineFile', (fileItem: any, uploadHistory: typeof history) => {
		const signal = chatLoadController.signal;
		const owner = $user?.id;
		const terminalUpload = terminalChat;
		const current = () => !signal.aborted && history === uploadHistory && $user?.id === owner && files.includes(fileItem);
		const upload = (async () => {
			try {
				const id = await getChatId(uploadHistory, !!project, true);
				await tick();
				while (attachmentsLoading && !signal.aborted && history === uploadHistory) {
					await folderAttachmentsRequest;
					await tick();
				}
				if (!current()) return;
				if (!id || id !== $chatId || !messageInput) throw new Error('上传前无法准备当前会话。');
				if (terminalUpload) {
					if (!terminalChat || !modeMachineId) throw new Error(CHAT_TERMINAL_UNAVAILABLE);
					fileItem.machine_id = modeMachineId;
				} else if ($selectedMachineId !== machineIdOf(fileItem)) return;
				fileItem.session_id = id;
				if (await messageInput.uploadMachineFile(fileItem, id,
					terminalUpload ? () => preserveWorkspace(id, current) : undefined)) {
					if (current()) await onUpdate({ file: fileItem });
				}
			} catch (error) {
				if (current()) {
					fileItem.error = `${error}`;
					toast.error(fileItem.error);
				}
			} finally {
				if (files.includes(fileItem) && fileItem.status === 'uploading') {
					fileItem.status = 'error';
					fileItem.error ||= '上传已中断，请移除附件后重新选择。';
					files = [...files];
				}
				machineUploads.delete(fileItem);
			}
		})();
		machineUploads.set(fileItem, upload);
		return upload;
	});
	setContext('ensureChat', (_history = history) => getChatId(_history, false, true));
	let workspacePreparation = 0;
	const preserveWorkspace = async (id: string, current: () => boolean) => {
		if (!current() || chat?.id !== id || chat.user_id !== $user?.id) return false;
		if (!chat.chat?.workspace_has_files) {
			const saved = await updateChatById(getAccessToken(), id, { workspace_has_files: true });
			if (!saved) throw new Error($i18n.t('Failed to save chat'));
			if (!current() || $chatId !== id) return false;
			chat = { ...chat, chat: { ...chat.chat, workspace_has_files: true } };
		}
		return true;
	};
	setContext('ensureWorkspaceChat', async () => {
		const _history = history;
		const signal = chatLoadController.signal;
		const owner = $user?.id;
		workspacePreparation += 1;
		try {
			const id = terminalChat ? $chatId : await getChatId(_history, false, true);
			const current = () => history === _history && !signal.aborted && $user?.id === owner && hasSession();
			if (!id || !current()) return null;
			if (!isSavedChatId(id)) return terminalChat ? null : id;
			return await preserveWorkspace(id, current) ? id : null;
		} finally {
			workspacePreparation -= 1;
		}
	});

	type SubmitResult = {
		status: 'submitted' | 'deferred' | 'rejected';
		chatId?: string;
		userMessageId?: string;
		assistantMessageId?: string;
		runIds?: string[];
	};

	const submitInput = async (
		userPrompt: string,
		{
			_raw = false,
			immediate = false,
			chips: submittedChips
		}: { _raw?: boolean; immediate?: boolean; chips?: InlineChipRange[] } = {}
	): Promise<SubmitResult> => {
		if (loading || folderModeError || attachmentsLoading || !attachmentsInitialized) return { status: 'rejected' };
		const initialDraft = prompt;
		const draftChips = messageInput?.getInlineChips(initialDraft) ?? [];
		const chips = submittedChips ?? rebaseInlineChips(initialDraft, userPrompt, draftChips);
		const responseAtSubmit = immediate ? activeResponse() : null;
		const taskAtSubmit = responseAtSubmit?.meta?.run_id ?? responseAtSubmit?.meta?.task_id ?? (runIds?.length === 1 ? runIds[0] : '');
		const matchingAttempt = Object.values(get(chatDirectInputAttempts)).find(
			(attempt) => attempt.chatId === $chatId && attempt.draft === initialDraft &&
				equal(attempt.draftChips, draftChips) && equal(attempt.files, files)
		);
		const previousAttempt = immediate ? matchingAttempt : null;
		const immediateTarget = previousAttempt ?? (responseAtSubmit ? {
			id: uuidv4(), chatId: $chatId, taskId: taskAtSubmit, messageId: responseAtSubmit.id,
			prompt: userPrompt, chips, draft: initialDraft, draftChips, files: [], inFlight: false
		} : null);
		if (responseAtSubmit && !immediateTarget?.taskId) {
			toast.error($i18n.t('The current response is still starting; try again.'));
			return { status: 'rejected' };
		}
		if ((!immediate && matchingAttempt) || previousAttempt?.inFlight) {
			toast.error($i18n.t('Check the previous delivery with Alt + Enter before sending again.'));
			return { status: 'rejected' };
		}
		if (!terminalChat && files.some((file) => file.type === 'filesystem' &&
			(!project || machineIdOf(file) !== project.terminal_id))) {
			toast.error('文件所属工作区与当前会话不一致，请重新上传。');
			return { status: 'rejected' };
		}
		if (embedded && onBeforeNoteSubmit) {
			try {
				await onBeforeNoteSubmit();
			} catch (error) {
				toast.error(String(error));
				return { status: 'rejected' };
			}
		}
		if (processing === 'uploading') return { status: 'deferred' };
		if ($models === null) return { status: 'deferred' };
		emitTyping(false);
		const _selectedModels = selectedModels.map((modelId) =>
			$models.some((m) => m.id === modelId) ? modelId : ''
		);

		if (!equal(selectedModels, _selectedModels)) {
			selectedModels = _selectedModels;
		}

		if (String(userPrompt).trim() === '/compact') {
			clearCommandInput();
			await handleManualCompact();
			return { status: 'rejected' };
		}
		if (String(userPrompt).trim() === '/status') {
			clearCommandInput();
			handleStatusCommand();
			return { status: 'rejected' };
		}
		if (String(userPrompt).trim() === '/comments') {
			clearCommandInput();
			messageInput?.openComments();
			return { status: 'rejected' };
		}
		const chatTabCommand = String(userPrompt)
			.trim()
			.match(/^\/(?:side|btw)(?:\s+([\s\S]*))?$/i);
		if (chatTabCommand && !canOpenChatTab) {
			toast.error($i18n.t('You do not have permission to use side chat.'));
			return { status: 'rejected' };
		}
		if (chatTabCommand && !embedded && $chatId && history.currentId) {
			if (selectedModels.length !== 1 || !selectedModelIds[0]) {
				toast.error($i18n.t('Select only one model to open a side chat.'));
				return { status: 'rejected' };
			}
			const sidePrompt = chatTabCommand[1] ?? '';
			const sideChips = rebaseInlineChips(userPrompt, sidePrompt, chips);
			clearCommandInput();
			chatTabRequest.set({ parentChatId: $chatId, prompt: sidePrompt, chips: sideChips });
			showTabs.set('chat');
			return { status: 'rejected' };
		}
		if (forkHandler && String(userPrompt).trim() === '/fork') {
			clearCommandInput();
			await forkHandler();
			return { status: 'rejected' };
		}
		const modelCommandMatch = String(userPrompt)
			.trim()
			.match(/^\/model(?:\s+([\s\S]+))?$/);
		if (modelCommandMatch) {
			handleModelCommand(modelCommandMatch[1]?.trim() ?? '');
			return { status: 'rejected' };
		}

		if (!canUseMachine) {
			toast.error($i18n.t('This machine is offline or not shared with you'));
			return { status: 'rejected' };
		}
		if (pendingOAuthTools.some((tool) => !isSystemOAuthTool(tool.id))) {
			toast.warning($i18n.t('Please connect all required integrations before sending a message'));
			return { status: 'rejected' };
		}
		if (userPrompt === '' && files.length === 0) {
			toast.error($i18n.t('Please enter a prompt'));
			return { status: 'rejected' };
		}
		if (selectedModels.includes('')) {
			toast.error($i18n.t('Model not selected'));
			return { status: 'rejected' };
		}
		const form = getChatVariablesForm(selectedModelIds, chatVariables, $models ?? []);
		if (form.conflicts.length > 0) {
			showChatVariablesModal = true;
			toast.error($i18n.t('Chat Variables have conflicting model definitions'));
			return { status: 'rejected' };
		}
		if (form.missing || form.empty) {
			showChatVariablesModal = true;
			return { status: 'deferred' };
		}

		if (
			($config?.file?.max_count ?? null) !== null &&
			files.length + chatFiles.length > $config?.file?.max_count
		) {
			toast.error(
				$i18n.t(`You can only chat with a maximum of {{maxCount}} file(s) at a time.`, {
					maxCount: $config?.file?.max_count
				})
			);
			return { status: 'rejected' };
		}

		const openingFolderTab = $selectedFolder && !$chatId;
		if (
			!openingFolderTab &&
			$config?.features?.enable_web_search_confirmation &&
			webSearchActive &&
			!webSearchConfirmed
		) {
			pendingWebSearchPrompt = { text: userPrompt, chips };
			openWebSearchConfirm();
			return { status: 'deferred' };
		}

		const currentHistory = history;
		const currentMachineId = $selectedMachineId;
		const hadChatId = !!$chatId;
		const current = () => history === currentHistory && (!hadChatId || $selectedMachineId === currentMachineId);
		processing = 'uploading';
		try {
			// Set up the chat before the message is posted and the input cleared, so a refusal
			// (e.g. a missing working directory) leaves the draft in place.
			const _chatId = await getChatId(currentHistory);
			if (_chatId === null) return { status: 'rejected' };

			if (!current()) return { status: 'rejected' };
			while (files.some((file) => machineUploads.has(file))) {
				await Promise.all(files.map((file) => machineUploads.get(file)));
			}
			if (!current()) return { status: 'rejected' };
			if (
				files.some((file) => file.status === 'pending' && file.file instanceof File) &&
				!(await messageInput?.uploadPendingFiles(_chatId || (await initChatHandler(history))))
			)
				return { status: 'rejected' };
			if (!current()) return { status: 'rejected' };
		} catch (error) {
			toast.error(`${error}`);
			return { status: 'rejected' };
		} finally {
			if (history === currentHistory) processing = '';
		}

		const failedFile = files.find((file) => file.status === 'error');
		if (failedFile) {
			toast.error(failedFile.error || $i18n.t('Failed to upload file.'));
			return { status: 'rejected' };
		}
		if (files.some((file) => file.status === 'uploading')) {
			toast.error($i18n.t('Waiting for upload'));
			return { status: 'rejected' };
		}
		if (files.some((file) => file.type === 'filesystem' &&
			(!modeMachineId || machineIdOf(file) !== modeMachineId || (file.session_id && file.session_id !== $chatId)))) {
			toast.error(terminalChat && !modeMachineId
				? CHAT_TERMINAL_UNAVAILABLE : '文件所属工作区与当前会话不一致，请重新上传。');
			return { status: 'rejected' };
		}

		if (immediateTarget) {
			const inputFiles = previousAttempt?.files ?? structuredClone(files);
			const attempt = { ...immediateTarget, files: inputFiles, inFlight: true };
			chatDirectInputAttempts.update((attempts) => ({ ...attempts, [attempt.id]: attempt }));
			messageInput?.setText('');
			prompt = '';
			files = [];
			void (async () => {
				try {
					await deliverTaskInput(attempt.chatId, attempt, attempt);
					chatDirectInputAttempts.update((attempts) => {
						const { [attempt.id]: _, ...remaining } = attempts;
						return remaining;
					});
				} catch (error) {
					chatDirectInputAttempts.update((attempts) => {
						if (error instanceof TaskInputEnded || error?.status === 409) {
							const { [attempt.id]: _, ...remaining } = attempts;
							return remaining;
						}
						return { ...attempts, [attempt.id]: { ...attempt, inFlight: false } };
					});
					chatRecoveredDrafts.update((drafts) => ({
						...drafts,
						[attempt.chatId]: [...(drafts[attempt.chatId] ?? []), { prompt: attempt.draft, files: inputFiles, chips: attempt.draftChips }]
					}));
					toast.error(getErrorMessage(error));
				}
			})();
			return { status: 'submitted', chatId: attempt.chatId, assistantMessageId: attempt.messageId };
		}

		const isGenerating = !!activeResponse();
		const queueKey = $chatId;
		if (isGenerating || processingQueueChats.has(queueKey) || (!immediate && ($chatRequestQueues[queueKey] ?? []).length > 0)) {
			chatRequestQueues.update((queues) => ({
				...queues,
				[queueKey]: [...(queues[queueKey] ?? []), { id: uuidv4(), prompt: userPrompt, files: structuredClone(files), chips }]
			}));
			messageInput?.setText('');
			prompt = '';
			files = [];
			return { status: 'rejected' };
		}

		const targetChatId = $chatId;
		const submissionSignal = chatLoadController.signal;
		messageInput?.setText('');
		prompt = '';
		const inputFiles = structuredClone(files);
		files = [];
		let result: SubmitResult = { status: 'rejected' };
		try {
			result = (await submitPrompt(userPrompt, inputFiles, chips)) ?? result;
		} catch (error) {
			toast.error(getErrorMessage(error));
		}
		if (result.status !== 'submitted') {
			const draft =
				initialDraft || !userPrompt
					? { prompt: initialDraft, files: inputFiles, chips: draftChips }
					: { prompt: userPrompt, files: inputFiles, chips };
			if (targetChatId) {
				chatRecoveredDrafts.update((drafts) => ({
					...drafts,
					[targetChatId]: [...(drafts[targetChatId] ?? []), draft]
				}));
			} else if (!submissionSignal.aborted) {
				restoreFailedDrafts([draft]);
			}
		}
		return result;
	};

	const submitHandler = async (
		userPrompt: string,
		options: { _raw?: boolean; immediate?: boolean; chips?: InlineChipRange[] } = {}
	): Promise<SubmitResult> => {
		if (inputSubmitting) return { status: 'deferred' };
		inputSubmitting = true;
		try {
			return await submitInput(userPrompt, options);
		} finally {
			inputSubmitting = false;
			if ($chatId && !activeResponse()) void processNextInQueue($chatId);
		}
	};

	const submitNow = () => {
		if (!prompt.trim() && files.length === 0) {
			const first = ($chatRequestQueues[$chatId] ?? [])[0];
			if (first) void sendQueuedMessageNow(first.id);
		} else {
			void submitHandler(withSelectedText(prompt), { immediate: true });
		}
	};

	const getModel = (id: string) => ($models ?? []).find((model) => model.id === id);

	const sendMessage = async (
		_history,
		parentId: string,
		{
			messages = null,
			modelId = null,
			modelIdx = null,
			regenerationPrompt = null,
			regenerationMessageId = null
		}: {
			messages?: any[] | null;
			modelId?: string | null;
			modelIdx?: number | null;
			regenerationPrompt?: string | null;
			regenerationMessageId?: string | null;
		} = {}
	) => {
		// 未挂载技能时直接发送；挂载项需等目录补齐后再走原有能力和作用域过滤。
		while (pendingLocalCatalog || pendingCatalog) {
			if (!effectiveAttachments(attachment_overrides.defaults?.skills ?? [], attachment_overrides.skills)
				.some((id) => !selectedSkillIds.includes(id))) break;
			const catalog = pendingLocalCatalog ?? pendingCatalog!;
			const signal = chatLoadController.signal;
			await withConnectionHint(catalog, signal, catalog === pendingLocalCatalog ? '正在加载技能…' : '正在连接工作区…');
			await tick();
			if (signal.aborted || _history !== history) return;
		}
		const parent = _history.messages[parentId];
		if (parent?.files?.some((file: any) => file.type === 'filesystem')) {
			const attached = parent.files.filter((file: any) => file.type === 'filesystem' && !file.handoff_error);
			const machine = machineIdOf(attached.find((file: any) => machineIdOf(file)));
			if (terminalChat && attached.length && (!modeMachineId || machine !== modeMachineId))
				throw new Error(!modeMachineId ? CHAT_TERMINAL_UNAVAILABLE : '文件所属工作区与当前会话不一致。');
			if (
				attached.some(
					(file: any) =>
						(machineIdOf(file) && machineIdOf(file) !== machine) ||
						(file.session_id && file.session_id !== $chatId)
				)
			)
				throw new Error('Attached files must belong to this chat and the same terminal.');
			if (machine && !resolveMachineTarget(
				machine, $machines ?? [], getAccessToken(), { chatId: $chatId, modelId }
			))
				throw new Error('The attached file’s terminal is unavailable.');
		}
		if (autoScroll) {
			scrollToBottom();
		}

		let _chatId = JSON.parse(JSON.stringify($chatId));

		const responseMessageIds: Record<PropertyKey, string> = {};
		if (!modelId && atSelectedModel) {
			selectedModels = [atSelectedModel.id];
			atSelectedModel = undefined;
		}
		const selectedModelIds = modelId ? [modelId] : selectedModels;
		if (!modelId && history.messages[parentId]) {
			history.messages[parentId].models = [...selectedModelIds];
		}

		// Use a message_ids array with modelIdx to preserve separate columns for duplicate models.
		const messageIdsList: Array<{ model_id: string; message_id: string; modelIdx: number }> = [];
		for (const [_modelIdx, modelId] of selectedModelIds.entries()) {
			const model = getModel(modelId);

			if (model) {
				let responseMessageId = uuidv4();
				let responseMessage = {
					parentId: parentId,
					id: responseMessageId,
					childrenIds: [],
					role: 'assistant',
					user_id: $user?.id,
					content: '',
					done: false,
					model: model.id,
					modelName: model.name ?? model.id,
					modelIdx: modelIdx ? modelIdx : _modelIdx,
					timestamp: Math.floor(Date.now() / 1000) // Unix epoch
				};

				// Add message to history and Set currentId to messageId
				getMessageStream(_chatId, responseMessageId);
				history.messages[responseMessageId] = responseMessage;
				history.currentId = responseMessageId;

				// Append messageId to childrenIds of parent message
				if (parentId !== null && history.messages[parentId]) {
					history.messages[parentId].childrenIds = [
						...history.messages[parentId].childrenIds,
						responseMessageId
					];
				}

				responseMessageIds[`${modelId}-${modelIdx ? modelIdx : _modelIdx}`] = responseMessageId;
				messageIdsList.push({
					model_id: modelId,
					message_id: responseMessageId,
					modelIdx: modelIdx ? modelIdx : _modelIdx
				});
			}
		}
		history = history;

		await tick();

		// Re-clone history so sendMessageSocket gets the response messages we just added
		_history = structuredClone(history);

		// Vision capability check
		for (const mid of selectedModelIds) {
			const model = ($models ?? []).filter((m) => m.id === mid).at(0);
			if (model) {
				const hasImages = createMessagesList(_history, parentId).some((message) =>
					message.files?.some(
						(file) => file.type === 'image' || isRasterImageContentType(file?.content_type)
					)
				);

				if (
					hasImages &&
					!(model.info?.meta?.capabilities?.vision ?? true) &&
					!imageGenerationEnabled &&
					!videoGenerationEnabled
				) {
					toast.error(
						$i18n.t('Model {{modelName}} is not vision capable', {
							modelName: model.name ?? model.id
						})
					);
				}
			}
		}

		// Single request — backend fans out to all models
		const primaryModelId = selectedModelIds[0];
		const primaryModel = getModel(primaryModelId);
		const primaryResponseMessageId = messageIdsList[0]?.message_id;
		let submittedRunIds: string[] = [];

		if (primaryModel && primaryResponseMessageId) {
			const chatEventEmitter = await getChatEventEmitter(primaryModel.id, _chatId);

			try {
				scrollToBottom();
				const completion = await sendMessageSocket(
					primaryModel,
					messages && messages.length > 0
						? messages
						: createMessagesList(_history, primaryResponseMessageId),
					_history,
					primaryResponseMessageId,
					_chatId,
					{
						// Send message_ids even for single-column regenerations to preserve modelIdx on reload.
						messageIdsList: messageIdsList.length > 0 ? messageIdsList : undefined,
						regenerationPrompt,
						regenerationMessageId
					}
				);
				submittedRunIds = completion?.run_ids ?? (completion?.run_id ? [completion.run_id] : []);
				if (!completion || completion.error) throw new Error(getErrorMessage(completion?.error));
				messageIdsList.forEach(({ message_id }, index) => {
					const message = history.messages[message_id];
					if (message && submittedRunIds[index]) message.meta = { ...message.meta, run_id: submittedRunIds[index] };
				});
				history = history;
			} finally {
				if (chatEventEmitter) clearInterval(chatEventEmitter);
			}
		}
		if (!primaryModel || !primaryResponseMessageId) throw new Error($i18n.t('Model not selected'));
		return {
			status: 'submitted' as const,
			chatId: $chatId,
			userMessageId: parentId,
			assistantMessageId: primaryResponseMessageId,
			runIds: submittedRunIds
		};
	};

	const getFeatures = () => {
		let features = {};

		if ($config?.features)
			features = {
				// A picked image model rides on the flag; plain true leaves the choice to the server.
				image_generation:
					$config?.features?.enable_image_generation &&
					($user?.role === 'admin' || $user?.permissions?.features?.image_generation) &&
					imageGenerationEnabled
						? selectedImageModelId
							? { model: selectedImageModelId }
							: true
						: false,
				video_generation:
					$config?.features?.enable_video_generation &&
					($user?.role === 'admin' || $user?.permissions?.features?.video_generation) &&
					videoGenerationEnabled
						? selectedVideoModelId
							? { model: selectedVideoModelId }
							: true
						: false,
				code_interpreter:
					!project && !terminalChat && $config?.features?.enable_code_interpreter &&
					($user?.role === 'admin' || $user?.permissions?.features?.code_interpreter)
						? codeInterpreterEnabled
						: false,
				web_search: webSearchActive
			};

		if ($settings?.memory ?? $config?.features?.enable_memories ?? false) {
			features = { ...features, memory: true };
		}

		return features;
	};

	const getStopTokens = () => {
		const stop = params?.stop ?? $settings?.params?.stop;
		if (!stop) return undefined;

		const tokens = Array.isArray(stop) ? stop : stop.split(',').map((s) => s.trim());

		return tokens.filter(Boolean).map((token) => {
			try {
				return decodeURIComponent(JSON.parse(`"${token.replace(/"/g, '\\"')}"`));
			} catch {
				return token;
			}
		});
	};

	const sendMessageSocket = async (
		model,
		_messages,
		_history,
		responseMessageId,
		_chatId,
		{
			messageIdsList,
			regenerationPrompt,
			regenerationMessageId,
			continueResponse = false
		}: {
			messageIdsList?: Array<{ model_id: string; message_id: string }>;
			regenerationPrompt?: string | null;
			regenerationMessageId?: string | null;
			continueResponse?: boolean;
		} = {}
	) => {
		const responseMessage = _history.messages[responseMessageId];
		const userMessage = _history.messages[responseMessage.parentId];
		const filesystemAttachment = userMessage?.files?.find(
			(file: any) => file.type === 'filesystem' && !file.handoff_error
		);
		const requestMachineId = terminalChat ? modeMachineId : (machineIdOf(filesystemAttachment) ?? project?.terminal_id ?? null);
		const requestMachineCwd =
			machineContext && machineContext.machineId === requestMachineId
				? machineContext.currentDirectory
				: undefined;
		const requestFolder = activeFolder;

		const chatMessageFiles = _messages
			.filter((message) => message.files)
			.flatMap((message) => message.files);

		// Filter chatFiles to only include files that are in the chatMessageFiles
		chatFiles = chatFiles.filter((item) => {
			const fileExists = chatMessageFiles.some((messageFile) =>
				item.id ? messageFile.id === item.id : item.itemId && messageFile.itemId === item.itemId
			);
			return fileExists;
		});

		let files = structuredClone(chatFiles);
		files.push(
			...(userMessage?.files ?? []).filter(
				(item) =>
					['doc', 'text', 'note', 'canvas', 'artifact', 'chat', 'collection', 'folder'].includes(item.type) ||
					(item.type === 'file' && !isRasterImageContentType(item?.content_type) &&
						!($temporaryChat && isInlineMedia(item.url)))
			)
		);
		// One copy per attachment; the model does not need an encore.
		files = files.filter((item, index, array) => array.findIndex((i) => equal(i, item)) === index);

		scrollToBottom();
		await tick();

		let userLocation;
		if ($settings?.userLocation) {
			userLocation = await getAndUpdateUserLocation(getAccessToken()).catch((err) => {
				console.error(err);
				return undefined;
			});
		}

		// 同一请求可能包含多个模型，各模型默认值由后端独立合并。
		const stream = params?.stream_response ?? $settings?.params?.stream_response ?? true;
		const system = params?.system || $settings?.system;
		let messages: any[] = system ? [{ role: 'system', content: system }] : [];

		if ($temporaryChat) {
			messages = [
				...messages,
				..._messages.map((message) => ({
					...message,
					...(message.output && message.role === 'assistant'
						? { output: message.output }
						: { content: processDetails(message.content) })
				}))
			].filter((message) => message);

			messages = messages
				.map((message) => {

					if (message.output && message.role === 'assistant') {
						return {
							role: message.role,
							model: message.model,
							output: message.output,
							meta: message.meta
						};
					}


					return {
						id: message.id,
						role: message.role,
						contextSummary: message?.contextSummary,
						...(message.role === 'user' && message.files?.length ? { files: message.files } : {}),
						content: message?.merged?.content ?? message.content,
						model: message.model,
						meta: message.meta
					};
				})
				.filter(
					(message) =>
						message?.role === 'user' || message?.content?.trim() || message?.output?.length
				);
		}

		const toolIds = [...selectedToolIds];

		// The backend applies the skill loading setting to menu-selected skills.
		// Keep mentions in the message so the backend can resolve them.
		const skillIds = [...selectedSkillIds];

		// Only send machine_id if the model has terminal capability enabled
		const machineEnabled = !!requestMachineId &&
			$config?.features?.enable_tool_servers && (model.info?.meta?.capabilities?.terminal ?? true);
		const useChatVariablesFallback = !_chatId || $temporaryChat || isTemporaryChatId(_chatId);

		const res = await generateOpenAIChatCompletion(
			getAccessToken(),
			{
				stream: stream,
				model: model.id,
				...(messages.length > 0 ? { messages } : {}),
				params: {
					...$settings?.params,
					...Object.fromEntries(Object.entries(params).filter(([, value]) => value !== null)),
					model_controls: $settings?.params?.model_controls ?? {},
					stop: getStopTokens()
				},

				files: embedded
					? [...(files ?? []), ...noteFiles]
					: (files?.length ?? 0) > 0
						? files
						: undefined,

				filter_ids:
					$config?.features?.enable_functions && selectedFilterIds.length > 0
						? selectedFilterIds
						: undefined,
				tool_ids: toolIds.filter((id) =>
					id.startsWith('server:')
						? $config?.features?.enable_tool_servers
						: $config?.features?.enable_tools
				),
				skill_ids: skillIds.length > 0 ? skillIds : undefined,
				attachment_overrides,
				input_controls: inputControls,
				...(!isShared && (!embedded || tabbed) ? browserRequestContext() : {}),
				machine_id: machineEnabled && requestMachineId ? requestMachineId : null,
				machine_cwd: !_chatId ? requestMachineCwd : undefined,
				features: getFeatures(),
				variables: {
					...getPromptVariables(
						$user?.name,
						$settings?.userLocation ? userLocation : undefined,
						$user?.email
					)
				},
				...(useChatVariablesFallback ? { chat_variables: chatVariables } : {}),

				session_id: $socket?.id,
				chat_id: _chatId || undefined,
				folder_id: requestFolder?.id ?? undefined,

				id: responseMessageId,
				...(messageIdsList ? { message_ids: messageIdsList } : {}),
				parent_id: userMessage?.parentId ?? null,
				user_message: userMessage,
				...(regenerationPrompt ? { regeneration_prompt: regenerationPrompt } : {}),
				...(regenerationMessageId ? { regeneration_message_id: regenerationMessageId } : {}),
				...(continueResponse ? { assistant_message_id: responseMessageId } : {}),

				background_tasks: {
					...(!$temporaryChat &&
					(!_chatId ||
						((userMessage?.parentId ?? null) === null &&
							createMessagesList(_history, responseMessageId).length === 2) ||
						(branchPointMessageId && userMessage?.parentId === branchPointMessageId))
						? {
								title_generation: $settings?.title?.auto ?? true,
								tags_generation: $settings?.autoTags ?? true
							}
						: {}),
					follow_up_generation: $settings?.autoFollowUps ?? true
				}
			},
			`${WEBUI_BASE_URL}/api`
		).catch(async (error) => {
			console.log(error);

			let errorMessage = error;
			if (error?.error?.message) {
				errorMessage = error.error.message;
			} else if (error?.message) {
				errorMessage = error.message;
			}

			if (typeof errorMessage === 'object') {
				errorMessage = $i18n.t(`Uh-oh! There was an issue with the response.`);
			}

			toast.error(`${errorMessage}`);
			responseMessage.error = {
				content: error
			};

			responseMessage.done = true;

			history.messages[responseMessageId] = responseMessage;
			history.currentId = responseMessageId;

			return null;
		});

		if (filesystemAttachment && (!res || res.error))
			throw new Error('File request failed. Retry from the message or queue.');
		if (res) {
			if (res.error) {
				await handleOpenAIError(res.error, responseMessage);
			} else {
				// An early completion event may have already finished these replies.
				if (
					(messageIdsList ?? [{ message_id: responseMessageId }]).some(
						({ message_id }) => history.messages[message_id]?.done === false
					)
				) {
					onToolCallResolved(res);
				}

				// Finish new-chat setup only if navigation has not changed the active chat during the request.
				if (
					res.chat_id &&
					history.messages[responseMessageId] &&
					res.chat_id !== _chatId &&
					($chatId === _chatId || $chatId === res.chat_id)
				) {
					chatRequestQueues.update((q) => {
						const queueKey = _chatId;
						if (!q[queueKey]?.length) return q;

						const { [queueKey]: pendingQueue, ...rest } = q;
						return {
							...rest,
							[res.chat_id]: [
								...pendingQueue.map((entry) => ({
									...entry,
									files: entry.files.map((file) =>
										file.type === 'filesystem' && file.session_id == null
											? { ...file, session_id: res.chat_id }
											: file
									)
								})),
								...(rest[res.chat_id] ?? [])
							]
						};
					});
					for (const file of userMessage?.files ?? [])
						if (file.type === 'filesystem' && file.session_id == null)
							file.session_id = res.chat_id;
					for (const file of history.messages[userMessage.id]?.files ?? [])
						if (file.type === 'filesystem' && file.session_id == null)
							file.session_id = res.chat_id;
					chatFolder = requestFolder;
					chatFolderChatId = res.chat_id;
					await chatId.set(res.chat_id);
					if (!$temporaryChat && !embedded) {
						// Carry the picks made on the new-chat page over to this chat
						saveDraft(getChatInputDraft(), res.chat_id, false);
						if (!initialPage)
							window.history.replaceState(window.history.state, '', `/c/${res.chat_id}`);
						await refreshChatList(getAccessToken());

						// Save chat params omitted from the completion request; the backend already saves files.
						if (Object.keys(params).length > 0) {
							await updateChatParams(getAccessToken(), res.chat_id, params);
						}
						// Load the chat the backend created so later Controls changes save to it.
						void refreshChat();
					}
					await processNextInQueue(res.chat_id);
				}
			}
		}

		await tick();
		if (shouldAutoScrollResponse()) {
			scrollToBottom();
		}
		return res;
	};

	const handleOpenAIError = (error, responseMessage) => {
		const responseFailed = responseMessage.done && responseMessage.error;
		const errorMessage = getErrorMessage(error, $i18n.t('Server connection failed'));
		responseMessage.error = { content: errorMessage };
		responseMessage.done = true;
		if (responseMessage.statusHistory) {
			responseMessage.statusHistory = responseMessage.statusHistory.filter(
				(status) => status.action !== 'knowledge_search'
			);
		}
		history.messages[responseMessage.id] = responseMessage;
		if (!responseFailed) toast.error(errorMessage);
	};

	const stopResponse = async (processQueue = true, messageId = history.currentId) => {
		const responseMessage = messageId ? history.messages[messageId] : null;
		if (responseMessage && (responseMessage.user_id ?? chat?.user_id ?? $user?.id) !== $user?.id)
			return;
		cancelBrowserInteractions();
		const hasRunIds = (runIds?.length ?? 0) > 0;
		const hasPendingAssistantResponse =
			!!$chatId &&
			(hasRunIds || (responseMessage?.role === 'assistant' && responseMessage?.done !== true));

		if (hasRunIds || hasPendingAssistantResponse) {
			if ($chatId) {
				await cancelRunsByChatId(getAccessToken(), $chatId).catch((error) => {
					toast.error(`${error}`);
					return null;
				});
			} else {
				for (const runId of runIds) {
					const res = await cancelRun(getAccessToken(), runId).catch((error) => {
						toast.error(`${error}`);
						return null;
					});
				}
			}

			runIds = null;

			// Set all response messages to done
			if (responseMessage?.parentId && history.messages[responseMessage.parentId]) {
				for (const messageId of history.messages[responseMessage.parentId].childrenIds) {
					delete messageStreams[messageId];
					history.messages[messageId].done = true;
				}
			}

			if (shouldAutoScrollResponse()) {
				scrollToBottom();
			}
		}

		if (generating) {
			generating = false;
			generationController?.abort();
			generationController = null;
		}

		if (processQueue) {
			await processNextInQueue($chatId);
		}
	};

	const submitMessage = async (parentId, prompt) => {
		if (selectedModels.includes('')) {
			toast.error($i18n.t('Model not selected'));
			return;
		}
		let userPrompt = prompt;
		let userMessageId = uuidv4();

		let userMessage = {
			id: userMessageId,
			parentId: parentId,
			childrenIds: [],
			role: 'user',
			user_id: $user?.id,
			user: { id: $user?.id, name: $user?.name },
			content: userPrompt,
			models: selectedModels,
			timestamp: Math.floor(Date.now() / 1000) // Unix epoch
		};

		if (parentId !== null) {
			history.messages[parentId].childrenIds = [
				...history.messages[parentId].childrenIds,
				userMessageId
			];
		}

		history.messages[userMessageId] = userMessage;
		history.currentId = userMessageId;

		await tick();

		if (autoScroll) {
			scrollToBottom();
		}

		await sendMessage(history, userMessageId);
	};

	const regenerateResponse = async (message, suggestionPrompt = null) => {
		console.log('regenerateResponse');

		if (history.currentId) {
			let userMessage = history.messages[message.parentId];

			if (!userMessage) {
				toast.error($i18n.t('Parent message not found'));
				return;
			}

			if (autoScroll) {
				scrollToBottom();
			}

			const currentModels = atSelectedModel ? [atSelectedModel.id] : selectedModels;
			const options = {
				...(suggestionPrompt
					? {
							messages: createMessagesList(history, message.id),
							regenerationPrompt: suggestionPrompt,
							regenerationMessageId: message.id
						}
					: {}),
				...((userMessage.models ?? currentModels).length > 1 && currentModels.length > 1
					? {
							// Regenerate the selected column with its current model.
							modelId: currentModels[message.modelIdx ?? 0] ?? message.model,
							modelIdx: message.modelIdx
						}
					: {})
			};
			userMessage.models = [...currentModels];
			await sendMessage(history, userMessage.id, options);
		}
	};

	const continueResponse = async (message) => {
		console.log('continueResponse');
		const _chatId = JSON.parse(JSON.stringify($chatId));

		if (history.messages[message.id].done == true) {
			const responseMessage = history.messages[message.id];
			const model = ($models ?? [])
				.filter((m) => m.id === (responseMessage?.selectedModelId ?? responseMessage.model))
				.at(0);

			if (model) {
				delete getMessageStream(_chatId, responseMessage.id).sequence;
				responseMessage.done = false;
				responseMessage.error = null;
				await tick();

				await sendMessageSocket(
					model,
					createMessagesList(history, responseMessage.id),
					history,
					responseMessage.id,
					_chatId,
					{ continueResponse: true }
				);
			} else {
				toast.error($i18n.t('Model not found'));
			}
		}
	};

	const mergeResponses = async (messageId, responses, _chatId) => {
		console.log('mergeResponses', messageId, responses);
		const message = history.messages[messageId];
		const mergedResponse = {
			status: true,
			content: ''
		};
		message.merged = mergedResponse;
		history.messages[messageId] = message;

		try {
			generating = true;
			const [res, controller] = await generateMoACompletion(
				getAccessToken(),
				message.model ?? '',
				message.parentId ? history.messages[message.parentId].content : '',
				responses
			);

			if (res && res.ok && res.body && generating) {
				generationController = controller as AbortController;
				const textStream = await createOpenAITextStream(
					res.body,
					Boolean($settings?.splitLargeChunks ?? false)
				);
				for await (const update of textStream) {
					const { value, done, sources, error, usage } = update;
					if (error || done) {
						generating = false;
						generationController = null;
						break;
					}

					if (mergedResponse.content == '' && value == '\n') {
						continue;
					} else {
						mergedResponse.content += value;
						history.messages[messageId] = message;
					}

					autoScrollToBottom();
				}

				await saveChatHandler(_chatId, history);
			} else {
				console.error(res);
			}
		} catch (e) {
			console.error(e);
		} finally {
			generating = false;
			generationController = null;
		}
	};

	const saveTemporaryChat = async () => {
		if (!history?.currentId || !Object.keys(history.messages).length) {
			toast.error($i18n.t('No conversation to save'));
			return;
		}
		try {
			const messages = createMessagesList(history, history.currentId);
			const title = messages.find((m) => m.role === 'user')?.content ?? $i18n.t('New Chat');
			const selectedFolderId = $selectedFolder?.id ?? draftFolderId;
			const context = machineContext?.machineId === $selectedMachineId ? machineContext : null;

			const savedChat = await createNewChat(
				getAccessToken(),
				{
					id: uuidv4(),
					title: title.length > 50 ? `${title.slice(0, 50)}...` : title,
					...(parentChatId && { originalChatId: parentChatId, branchPointMessageId }),
					models: selectedModels,
					attachment_overrides,
					input_controls: inputControls,
					machine_id: $selectedMachineId,
					working_directory: context ? context.currentDirectory : '',
					system: $settings.system ?? undefined,
					params: params,
					history: history,
					files: chatFiles,
					messages: messages,
					timestamp: Date.now()
				},
				selectedFolderId,
				chatVariables
			);
			if (!savedChat) return;

			temporaryChat.set(false);
			await chatId.set(savedChat.id);
			if (embedded) {
				const savedTitle = savedChat.chat?.title ?? savedChat.title;
				chat = savedChat;
				loadedChatIdProp = savedChat.id;
				chatTitle.set(savedTitle);
				await onEmbeddedChatTitle?.(savedChat.id, savedTitle);
				await initializeMachineDirectory(savedChat.id, chatLoadController.signal);
			} else {
				await goto(`/c/${savedChat.id}`);
			}
			await refreshChatList(getAccessToken());
			if (selectedFolderId) void refreshFolderChatLists(selectedFolderId, savedChat);
			toast.success($i18n.t('Conversation saved successfully'));

			if ($settings?.title?.auto ?? true) {
				const generatedTitle = await generateTitle(
					getAccessToken(),
					selectedModels.find((modelId) => modelId) ?? '',
					messages.map((message) => ({
						role: message.role,
						content: getOutputText(message.output) || message.content || ''
					})),
					savedChat.id
				).catch(() => null);
				if (generatedTitle) {
					await updateChatById(getAccessToken(), savedChat.id, { title: generatedTitle });
					if ($chatId === savedChat.id) {
						chatTitle.set(generatedTitle);
						if (embedded) await onEmbeddedChatTitle?.(savedChat.id, generatedTitle);
					}
					await refreshChatList(getAccessToken());
				}
			}
		} catch (error) {
			console.error('Failed to save temporary chat:', error);
			toast.error($i18n.t('Failed to save conversation'));
		}
	};

	let chatCreation: { history: typeof history; signal: AbortSignal; promise: Promise<string> } | null = null;
	const initChatHandler = async (_history: typeof history, prepareTerminal = false): Promise<string> => {
		const signal = chatLoadController.signal;
		if (history !== _history || signal.aborted) return '';
		if (chatCreation?.history === _history && chatCreation.signal === signal)
			return chatCreation.promise;
		if ($chatId) return $chatId;
		const creation = { history: _history, signal, promise: createChatHandler(_history, signal, prepareTerminal) };
		chatCreation = creation;
		try {
			return await creation.promise;
		} finally {
			if (chatCreation === creation) chatCreation = null;
		}
	};
	const createChatHandler = async (_history: typeof history, signal: AbortSignal, prepareTerminal: boolean) => {
		let _chatId = $chatId;
		const token = getAccessToken();
		const owner = $user?.id;
		const context = machineContext;
		const creationFolder = activeFolder ?? (tabbed && draftFolderId
			? await getFolderById(token, draftFolderId, true)
			: null);
		if (history !== _history || signal.aborted || $user?.id !== owner || !hasSession()) return '';
		const selectedFolderId = creationFolder?.id;
		if (readProject(creationFolder)) temporaryChat.set(false);

		if (!$temporaryChat) {
			const createdChat = await createNewChat(
				token,
				{
					id: _chatId,
					title: draftTitle || $i18n.t('New Chat'),
					...(parentChatId && { originalChatId: parentChatId, branchPointMessageId }),
					models: selectedModels,
					attachment_overrides,
					input_controls: inputControls,
					machine_id: $selectedMachineId,
					working_directory:
						context?.machineId === $selectedMachineId ? context.currentDirectory : '',
					system: $settings.system ?? undefined,
					params: params,
					history: _history,
					files: chatFiles,
					messages: createMessagesList(_history, _history.currentId),
					tags: [],
					timestamp: Date.now()
				},
				selectedFolderId,
				chatVariables,
				draftTaskId
			);
			draftTaskId = null;

			if (!createdChat?.id) throw new Error($i18n.t('Failed to create chat'));
			if (history !== _history || signal.aborted || $chatId !== _chatId || $user?.id !== owner || !hasSession()) {
				if ($user?.id === owner && hasSession() &&
					!Object.keys(_history.messages).length && !prompt.trim() && !files.length && !chatFiles.length)
					void deleteChatById(token, createdChat.id, true).catch(() => {});
				return '';
			}
			chat = createdChat;
			chatFolder = creationFolder;
			chatFolderChatId = createdChat.id;
			_chatId = chat.id;
			chatId.set(_chatId);
			createdEmptyChatIds.add(_chatId);
			if (tabbed) {
				loadedChatIdProp = _chatId;
				chatTitle.set(createdChat.title ?? createdChat.chat?.title ?? draftTitle);
				await onSelectEmbeddedChat?.(_chatId);
			}

			if (!embedded) {
				saveDraft(getChatInputDraft(), _chatId, false);
				if (!initialPage) window.history.replaceState(window.history.state, '', `/c/${_chatId}`);
			}

			await tick();
			if (history !== _history || signal.aborted) return '';

			if (selectedFolderId) {
				void refreshFolderChatLists(selectedFolderId, createdChat).catch((error) => console.warn('更新项目会话列表失败', error));
			} else if (!embedded || tabbed) {
				void refreshChatList(token).catch((error) => console.warn('更新会话列表失败', error));
			}

			if ($chatId === _chatId && $selectedFolder?.id === selectedFolderId) selectedFolder.set(null);
		} else {
			_chatId = isTemporaryChatId(_chatId) ? _chatId : createTemporaryChatId($socket?.id);
			if ((prepareTerminal || ($config?.features?.enable_tool_servers && $selectedMachineId) ||
				tabs?.hasTerminalTabs()) &&
				!(await prepareTemporaryTerminal(_chatId, _history, signal))) return '';
			if (history !== _history || signal.aborted) return '';
			chatId.set(_chatId);
		}
		await tick();

		return _chatId;
	};

	const saveChatHandler = async (_chatId, history) => {
		if (isShared) return;
		if ($chatId == _chatId) {
			if (!$temporaryChat) {
				chat = await updateChatById(getAccessToken(), _chatId, {
					models: selectedModels,
					attachment_overrides,
					input_controls: inputControls,
					history: history,
					messages: createMessagesList(history, history.currentId),
					files: chatFiles
				});
			}
		}
	};

	const saveParam = async (key: string, value: unknown) => {
		if (isShared || !$chatId || $temporaryChat || isTemporaryChatId($chatId)) return;
		await updateChatParams(getAccessToken(), $chatId, { [key]: value }).catch((error) => {
			toast.error(`${error}`);
		});
	};

	const saveControls = async (models: string[] | null = null, flush = false) => {
		if (isShared) return;
		if (!attachmentsInitialized || (!flush && (loading || folderModeError || attachmentsLoading))) return;
		if ($temporaryChat) return;
		if (!$chatId) {
			await saveDraft(getChatInputDraft(), null);
			return;
		}
		if (chat?.id !== $chatId) return;
		// Model choices are passed explicitly; automatic fallbacks must not be saved.
		if (!models?.length || !models.every(Boolean)) models = null;
		if (!models && equal(chatFiles, chat.chat?.files ?? []) && equal(attachment_overrides, chat.chat?.attachment_overrides) && equal(inputControls, chat.chat?.input_controls)) return;
		const id = $chatId;

		const res = await updateChatById(getAccessToken(), id, {
			files: chatFiles,
			attachment_overrides,
			input_controls: inputControls,
			...(models ? { models } : {})
		}).catch((err) => {
			console.error('[controls autosave]', err);
			return null;
		});
		// Refresh the dedupe baseline so a later revert still saves.
		if (res && $chatId === id) chat = res;
	};

	const MAX_DRAFT_LENGTH = 5000;
	let saveDraftTimeout: ReturnType<typeof setTimeout> | null = null;
	// chatIdProp is empty for chats started from the home page (URL set via replaceState)
	const getDraftChatId = () => chatIdProp || $chatId || embeddedDraftKey || null;
	const getChatInputKey = (chatId: string | null = null) => {
		if (chatId) return `chat-input-${chatId}`;
		// Use the displayed pane: selectedFolder may already point to the destination.
		const folderId = !embedded && mainChatHref.match(/^\/folders\/([^/?#]+)/)?.[1];
		return folderId ? `chat-input-folder-${folderId}` : 'chat-input';
	};
	const getNewChatDraftKey = () => getChatInputKey(embeddedDraftKey || null);

	const getEmbeddedDraft = (text?: string, inputFiles: any[] = [], chips?: InlineChipRange[]) =>
		structuredClone({
			selectedModels: atSelectedModel ? [atSelectedModel.id] : selectedModels,
			params,
			attachment_overrides,
			input_controls: inputControls,
			history,
			chatFiles,
			taskId: text !== undefined ? draftTaskId : null,
			prompt: text ?? '',
			chips,
			files: inputFiles,
			temporary: $temporaryChat,
			chatVariables,
			machineContext,
			submit: text !== undefined
		});

	const getChatInputDraft = () => ({
		folder_defaults_key: draftDefaultsKey,
		models: selectedModels,
		params: structuredClone(params),
		prompt,
		files: files
			.filter((file) => file.type !== 'image' && !(file.file instanceof File))
			.map((file) => ({
				...file,
				user: undefined,
				access_grants: undefined
			})),
		selectedToolIds,
		selectedSkillIds,
		attachment_overrides,
		selectedFilterIds,
		imageGenerationEnabled,
		selectedImageModelId,
		videoGenerationEnabled,
		selectedVideoModelId,
		webSearchEnabled,
		codeInterpreterEnabled
	});

	const saveDraft = async (draft: any, targetChatId: string | null = null, debounce = true) => {
		const draftChatId = $chatId;
		const browserReferenceDraft = messageInput?.getBrowserReferenceDraft(draft.prompt);
		const key = targetChatId ? getChatInputKey(targetChatId) : getNewChatDraftKey();
		const snapshot = {
			models: [...selectedModels],
			controls: structuredClone(inputControls),
			params: structuredClone(draft.params ?? params),
			overrides: structuredClone(attachment_overrides),
			defaultsKey: draftDefaultsKey
		};
		await tick();
		if (draftChatId !== $chatId || (!targetChatId && key !== getNewChatDraftKey())) return;
		if (saveDraftTimeout) {
			clearTimeout(saveDraftTimeout);
		}
		if (!targetChatId && !draft.prompt?.trim() && !(draft.files ?? []).length) {
			sessionStorage.removeItem(key);
			return;
		}

		const maxDraftLength = browserReferenceDraft ? 50000 : MAX_DRAFT_LENGTH;
		if (draft.prompt !== null && draft.prompt.length < maxDraftLength) {
			const savedDraft = {
				...draft,
				browserReferenceDraft,
				folder_defaults_key: snapshot.defaultsKey,
				models: snapshot.models,
				...snapshot.controls,
				params: snapshot.params,
				attachment_overrides: snapshot.overrides
			};
			const write = () => sessionStorage.setItem(key, JSON.stringify(savedDraft));
			if (debounce) {
				saveDraftTimeout = setTimeout(write, 500);
			} else {
				write();
			}
		} else {
			sessionStorage.removeItem(key);
		}
	};

	const oauthRedirectHandler = async (
		tool: {
			id: string;
			serverId: string;
			authType?: string | null;
		},
		draft = getChatInputDraft()
	) => {
		if (tabbed) return;
		await tick();
		saveSessionSelectedModels();
		await saveDraft(draft, null, false);
		if (isSystemOAuthTool(tool.id)) {
			sessionStorage.setItem('pendingOAuthToolId', tool.id);
			clearAccessToken();
			window.location.href = '/auth?state=logout&form=signin';
			return;
		}
		initiateOAuthRedirect(tool);
	};

	const createdEmptyChatIds = new Set<string>();
	const cleanedEmptyChatIds = new Set<string>();
	const isDisposableEmptyChat = (targetId: string | null | undefined): boolean => {
		if (!targetId || !createdEmptyChatIds.has(targetId) || cleanedEmptyChatIds.has(targetId)) return false;
		if ((embedded && !tabbed) || isShared || $temporaryChat || !isSavedChatId(targetId)) return false;
		if (chat?.id !== targetId) return false;
		if (chat?.pinned || chat?.archived || chat?.share_id || chat?.meta?.internal) return false;
		if (chat?.timer_at != null || chat?.chat?.workspace_has_files || workspacePreparation > 0) return false;
		if ((chat?.meta?.tags ?? []).length > 0) return false;
		const title = String(chat?.title ?? '').trim();
		if (title && !['New Chat', '新对话', 'Chat', $i18n.t('New Chat')].includes(title)) {
			return false;
		}
		if (Object.keys(history?.messages ?? {}).length > 0) return false;
		if ((chat?.chat?.messages ?? []).length > 0) return false;
		if (generating || processing || chatCreation || chatIdRequest) return false;
		if (($chatRequestQueues[targetId] ?? []).length > 0) return false;
		if (
			prompt?.trim() ||
			files.length > 0 ||
			chatFiles.length > 0 ||
			(chat?.chat?.files ?? []).length > 0
		) {
			return false;
		}
		try {
			const rawDraft = sessionStorage.getItem(`chat-input-${targetId}`);
			if (rawDraft) {
				const parsed = JSON.parse(rawDraft);
				if (parsed?.prompt?.trim() || (parsed?.files ?? []).length > 0) return false;
			}
		} catch {
			return false;
		}
		return true;
	};

	const cleanupOutgoingEmptyChat = async (targetId: string, folderId?: string | null) => {
		if (!targetId || cleanedEmptyChatIds.has(targetId)) return;
		cleanedEmptyChatIds.add(targetId);
		if (saveDraftTimeout) {
			clearTimeout(saveDraftTimeout);
		}
		try {
			const token = getAccessToken();
			if (!hasSession()) return;
			const deleted = await deleteChatById(token, targetId, true).catch(() => false);
			if (deleted) {
				createdEmptyChatIds.delete(targetId);
				sessionStorage.removeItem(`chat-input-${targetId}`);
				await refreshChatList(token);
				if (folderId) {
					await refreshFolderChatLists(folderId);
				}
			}
		} catch {} finally {
			cleanedEmptyChatIds.delete(targetId);
		}
	};

	const moveChatHandler = async (chatId, folderId) => {
		if (chatId && folderId) {
			const res = await updateChatFolderIdById(getAccessToken(), chatId, folderId).catch(
				(error) => {
					toast.error(`${error}`);
					return null;
				}
			);

			if (res) {
				updateFolderChatLists(res, folderId);
				await refreshChatList(getAccessToken(), { refreshPinned: true });
				await refreshFolderChatLists();

				toast.success($i18n.t('Chat moved successfully'));
			}
		} else {
			toast.error($i18n.t('Failed to move chat'));
		}
	};

	const archiveChatHandler = async (id: string) => {
		try {
			const res = await archiveChatById(getAccessToken(), id);
			updateFolderChatLists({ id }, undefined, true);
			if (embedded) {
				if (chat) chat.archived = !!res?.archived;
				if (res?.archived) closeChatTabs(id);
			} else {
				initNewChat();
				await goto('/');
			}
			await refreshChatList(getAccessToken(), { refreshPinned: true });
			await refreshFolderChatLists();
			toast.success(res?.archived ? $i18n.t('Chat archived.') : $i18n.t('Chat unarchived.'));
		} catch (error) {
			console.error('Error archiving chat:', error);
			toast.error($i18n.t('Failed to archive chat.'));
		}
	};

	let showDeleteConfirm = false;

	const confirmWebSearch = async () => {
		const pending = pendingWebSearchPrompt;
		pendingWebSearchPrompt = null;
		webSearchConfirmed = true;

		if (pending) {
			await submitHandler(pending.text, { chips: pending.chips });
		} else {
			webSearchEnabled = true;
		}
	};

	const deleteChatHandler = async (id: string) => {
		showDeleteConfirm = true;
	};

	const confirmDeleteChat = async () => {
		const id = $chatId;
		if (!id) return;

		try {
			const res = await deleteChatById(getAccessToken(), id);
			if (res) {
				updateFolderChatLists({ id }, undefined, true);
				closeChatTabs(id);
				if (!embedded) {
					initNewChat();
					await goto('/');
				}
				await refreshChatList(getAccessToken(), { refreshPinned: true });
				await refreshFolderChatLists();
				allTags.set(await getAllTags(getAccessToken()));
				toast.success($i18n.t('Chat deleted.'));
			}
		} catch (error) {
			console.error('Error deleting chat:', error);
			toast.error(`${error}`);
		}
	};
</script>

{#snippet renderChatMenu()}
	<ChatMenu
		chat={{
			id: $chatId,
			archived: chat?.archived ?? false,
			folder_id: chat?.folder_id,
			meta: chat?.meta,
			chat: {
				title: $chatTitle,
				models: selectedModels,
				system: $settings.system ?? undefined,
				params: params,
				history: history,
				timestamp: Date.now()
			}
		}}
		shareEnabled={!!history.currentId}
		readOnly={isShared}
		temporary={$temporaryChat}
		scrollToTop={!isNearTop ? scrollToTop : null}
		shareHandler={() => (showShareModal = true)}
		renameHandler={startRename}
		archiveChatHandler={() => archiveChatHandler($chatId)}
		deleteChatHandler={() => deleteChatHandler($chatId)}
		{moveChatHandler}
	>
		<button
			type="button"
			class="flex shrink-0 cursor-pointer items-center justify-center {tabbed || fullWidthTabs
				? `${($settings?.highContrastMode ?? false) ? 'size-6' : 'size-4'} rounded text-base-400 hover:bg-base-200 hover:text-base-700 dark:hover:bg-base-0/10 dark:hover:text-base-0`
				: 'size-6 rounded-lg text-base-500 transition hover:bg-base-50/40 hover:text-base-700 dark:text-base-400 dark:hover:bg-base-800/40 dark:hover:text-base-200'}"
			id={embedded ? undefined : 'chat-context-menu-button'}
			aria-label={$i18n.t('Chat actions')}
		>
			<EllipsisHorizontal
				className={tabbed || fullWidthTabs ? 'size-3' : 'size-4.5'}
				strokeWidth="1.5"
			/>
		</button>
	</ChatMenu>
{/snippet}

{#snippet renderChatStatus()}
	<ChatStatus
		chatId={$chatId}
		{contextUsage}
		queuedCount={messageQueue.length}
		todoCount={chatTodos.length}
		threads={$chatThreads ?? []}
		onReload={chatThreads?.reload}
		bind:show={showChatStatus}
		onCompact={contextCompactionEnabled && !streaming && !runIds?.length
			? handleManualCompact
			: undefined}
	/>
{/snippet}

{#snippet renderSaveChat()}
	<Tooltip content={$i18n.t('Save Chat')}>
		<button
			type="button"
			class="flex size-6 cursor-pointer items-center justify-center high-contrast:max-md:in-[nav]:size-9 rounded-lg text-base-500 transition-colors hover:text-base-700 dark:text-base-400 dark:hover:text-base-200"
			id={embedded ? undefined : 'save-temporary-chat-button'}
			on:click={saveTemporaryChat}
			aria-label={$i18n.t('Save Chat')}
		>
			<ChatCheck className="size-4.5" strokeWidth="1.5" />
		</button>
	</Tooltip>
{/snippet}

{#snippet renderTitleEditor()}
	<input
		bind:this={titleInput}
		bind:value={titleDraft}
		class="min-w-0 flex-1 bg-transparent {tabbed || fullWidthTabs
			? 'text-sm'
			: 'md:py-1 text-[0.9375rem]'} font-normal text-base-700 outline-hidden dark:text-base-300"
		aria-label={$i18n.t('Title')}
		placeholder={generatingTitle ? $i18n.t('Generating...') : ''}
		disabled={generatingTitle}
		on:click|stopPropagation
		on:keydown={(e) => {
			if (e.isComposing || e.keyCode === 229) return;

			if (e.key === 'Enter') {
				e.preventDefault();
				editChatTitle();
			} else if (e.key === 'Escape') {
				e.preventDefault();
				editingTitle = false;
			}
		}}
		on:blur={editChatTitle}
	/>

	<Tooltip content={$i18n.t('Generate')}>
		<button
			class="flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-lg text-base-500 transition hover:bg-base-50/40 hover:text-base-700 disabled:cursor-not-allowed dark:text-base-400 dark:hover:bg-base-800/40 dark:hover:text-base-200"
			aria-label={$i18n.t('Generate')}
			disabled={generatingTitle}
			on:mousedown={(e) => e.preventDefault()}
			on:click|stopPropagation={() => {
				generateChatTitle();
			}}
		>
			<Sparkles className={tabbed || fullWidthTabs ? 'size-3.5' : 'size-4'} strokeWidth="1.5" />
		</button>
	</Tooltip>
{/snippet}


{#if getChatVariablesForm(selectedModelIds, chatVariables, $models ?? []).conflicts.length > 0}
	<Modal ariaLabel={$i18n.t('Chat Variables')} bind:show={showChatVariablesModal} size="md">
		<div>
			<div class="flex justify-between px-4 pt-3 pb-1 dark:text-base-300">
				<div class="self-center text-sm font-medium">{$i18n.t('Chat Variables')}</div>
				<button
					aria-label={$i18n.t('Close')}
					class="self-center rounded-lg py-1 text-base-500 transition hover:text-base-700 dark:text-base-400 dark:hover:text-base-200 px-0"
					on:click={() => {
						showChatVariablesModal = false;
					}}
				>
					<XMark className="size-4" />
				</button>
			</div>

			<div class="px-5 pb-4 text-sm text-base-600 dark:text-base-300">
				<div class="mb-2 text-xs text-base-500 dark:text-base-400">
					{$i18n.t('Selected models define incompatible Chat Variables.')}
				</div>
				<div class="flex flex-col gap-1">
					{#each getChatVariablesForm(selectedModelIds, chatVariables, $models ?? []).conflicts as conflict}
						<div class="rounded-lg border border-red-200 px-3 py-2 text-xs dark:border-red-900/60">
							<div class="font-medium text-red-600 dark:text-red-400">{conflict.key}</div>
							<div class="mt-1 text-base-500 dark:text-base-400">
								{conflict.modelIds.join(', ')}
							</div>
						</div>
					{/each}
				</div>
			</div>
		</div>
	</Modal>
{:else}
	<InputVariablesModal
		bind:show={showChatVariablesModal}
		title={$i18n.t('Chat Variables')}
		variables={getChatVariablesForm(selectedModelIds, chatVariables, $models ?? []).variables}
		onSave={saveChatVariables}
	/>
{/if}

<EventConfirmDialog
	show={pendingUrlActions !== null}
	title={$i18n.t('Open link')}
	on:confirm={async () => {
		const actions = pendingUrlActions;
		const url = $page.url.href;
		pendingUrlActions = null;
		if (!actions) return;
		for (const source of actions.urls) {
			if ($page.url.href !== url) return;
			await uploadWeb(source);
		}
	}}
	on:cancel={() => (pendingUrlActions = null)}
>
	<div class="text-sm text-base-500 space-y-2 max-h-60 overflow-auto break-words">
		{#if pendingUrlActions?.urls.length}
			<p>{$i18n.t('Load content from these URLs?')}</p>
			{#each pendingUrlActions.urls as url}
				<p>{url}</p>
			{/each}
		{/if}
	</div>
</EventConfirmDialog>

<WebSearchConfirmDialog
	bind:show={showWebSearchConfirm}
	title={$i18n.t('Use Web Search?')}
	message={($config?.features?.web_search_confirmation_content ?? '').trim() !== ''
		? ($config?.features?.web_search_confirmation_content ?? '')
		: $i18n.t('Your query will be sent to the configured web search provider.')}
	confirmLabel={$i18n.t('Continue')}
	cancelLabel={$i18n.t('Cancel')}
	on:confirm={confirmWebSearch}
	on:cancel={() => {
		if (pendingWebSearchPrompt === null) {
			webSearchEnabled = false;
		}
		pendingWebSearchPrompt = null;
	}}
/>

<ShareChatModal bind:show={showShareModal} chatId={$chatId} />

<DeleteConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('Delete chat?')}
	on:confirm={() => {
		confirmDeleteChat();
	}}
>
	<div class=" text-sm text-base-500 flex-1 line-clamp-3">
		{$i18n.t('This will delete')} <span class="  font-normal">{$chatTitle}</span>.
	</div>
</DeleteConfirmDialog>

<EventConfirmDialog
	bind:show={showEventConfirmation}
	title={eventConfirmationTitle}
	message={eventConfirmationMessage}
	input={eventConfirmationInput}
	inputPlaceholder={eventConfirmationInputPlaceholder}
	inputValue={eventConfirmationInputValue}
	inputType={eventConfirmationInputType}
	inputOptions={eventConfirmationInputOptions}
	on:confirm={(e) => {
		if (eventConfirmationInput) {
			eventCallback(e.detail);
		} else if (e.detail) {
			eventCallback(e.detail);
		} else {
			eventCallback(true);
		}
	}}
	on:cancel={() => {
		eventCallback(false);
	}}
/>

{#if browserInteraction?.type === 'request:elicitation'}
	{#key browserInteraction.id}
		{@const interaction = browserInteraction}
		<ElicitationDialog
			data={interaction.data}
			onResponse={(value) => resolveBrowserInteraction(interaction, value)}
		/>
	{/key}
{/if}

{#if browserInteraction?.data?.tool_call}
	{#key browserInteraction.id}
		{@const interaction = browserInteraction}
		<EventConfirmDialog
			show={true}
			title={$i18n.t('Tool Permissions')}
			confirmLabel={$i18n.t('Allow')}
			cancelLabel={$i18n.t('Deny')}
			on:confirm={() => resolveBrowserInteraction(interaction, true)}
			on:cancel={() => resolveBrowserInteraction(interaction, false)}
		>
			<div class="text-sm text-base-500">
				<div class="font-medium break-all">{interaction.data.tool_call.name}</div>
				<pre class="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(
						interaction.data.tool_call.arguments,
						null,
						2
					)}</pre>
			</div>
		</EventConfirmDialog>
	{/key}
{/if}

<div
	class="{embedded
		? 'h-full'
		: 'h-screen max-h-[100dvh]'} transition-width duration-200 ease-in-out {$showSidebar &&
	!embedded
		? '  md:max-w-[calc(100%-var(--sidebar-width))]'
		: ' '} w-full max-w-full min-w-0 flex flex-col"
	id={chatContainerId}
	data-chat={embedded ? instanceId : 'main'}
	role="presentation"
	on:dragover|capture={(event) => tabs?.handleChatDragOver(event)}
	on:drop|capture={(event) => tabs?.handleChatDrop(event)}
	on:dragleave={(event) => tabs?.handleChatDragLeave(event)}
>
	<div in:fade={{ duration: 50 }} class="w-full h-full flex flex-col">
		{#if backgroundImage}
			<div
				class="pointer-events-none absolute top-0 start-0 w-full h-full bg-cover bg-center bg-no-repeat"
				style="background-image: url({backgroundImage})"
			/>
			<div
				class="pointer-events-none absolute top-0 start-0 w-full h-full bg-linear-to-t from-base-0/95 to-base-0/80 dark:from-base-900/90 dark:to-base-900/65 z-0"
			></div>
		{/if}

		<div class="relative w-full h-full min-h-0 flex">
			{#if wallpaper && appearance && !sidebarWallpaper}
				<ChatWallpaper url={wallpaper} {appearance} />
			{/if}
			<div
				class="h-full flex relative max-w-full min-w-0 min-h-0 flex-1 flex-col col-start-1 row-start-2"
				class:hidden={fullWidthTabs && !mainChatActive}
				style={fullWidthTabs ? mainChatStyle : undefined}
				data-main-chat-pane
				data-personal-composer={appearance ? (appearance.glass ? 'glass' : 'solid') : undefined}
				style:--chat-bubble-opacity={appearance ? `${appearance.bubbleOpacity}%` : undefined}
				data-chat-id={$chatId}
				data-panel-group={fullWidthTabs ? mainChatGroupId : undefined}
				on:focusin={() => fullWidthTabs && tabs?.focusMainChat()}
				on:pointerdown={() => fullWidthTabs && tabs?.focusMainChat()}
				id={fullWidthTabs ? 'chat-panel-main-chat-view' : undefined}
				role={fullWidthTabs ? 'tabpanel' : undefined}
				aria-labelledby={fullWidthTabs ? 'chat-panel-main-chat' : undefined}
			>
				<!-- An empty new chat keeps its input on screen while it sets itself up. -->
				{#if mainTeamId}
					<Team id={mainTeamId} tabbed={fullWidthTabs} />
				{:else if loading && (embedded || location.pathname.startsWith('/c/') || history.currentId)}
					{#if !fullWidthTabs && !embeddedCollapsed}
						<div class="flex items-center justify-center h-full w-full">
							<Spinner className="size-5" />
						</div>
					{/if}
				{:else}
					<FilesOverlay show={dragged} />
					{#if embedded && !tabbed && !embeddedCollapsed}
						<div
							class="h-8 shrink-0 flex items-center justify-between gap-2 border-b border-base-50/80 pb-1 text-base-700 dark:border-base-850/40 dark:text-base-200 {embeddedInset
								? 'px-4'
								: 'px-3'}"
						>
							<div class="flex min-w-0 items-center gap-2">
								<EmbeddedChatHistoryDropdown
									title={embeddedHeaderTitle}
									chats={embeddedChats}
									canCreateNew={!!onNewEmbeddedChat &&
										Object.keys(history?.messages ?? {}).length > 0}
									{loading}
									onNewChat={onNewEmbeddedChat}
									onSelectChat={onSelectEmbeddedChat}
									onDeleteChat={onDeleteEmbeddedChat}
								/>
							</div>
							{#if onCollapseEmbedded}<Tooltip content={$i18n.t('Collapse')} placement="bottom">
									<button
										type="button"
										class="rounded-md py-1 text-base-500 transition hover:text-base-900 dark:hover:text-base-0 px-0"
										on:click={() => onCollapseEmbedded?.()}
										aria-label={$i18n.t('Collapse')}
									>
										<ChevronDown className="size-4" strokeWidth="2" />
									</button>
								</Tooltip>{/if}
							{#if onCloseEmbedded}<Tooltip content={$i18n.t('Close')} placement="bottom">
									<button
										type="button"
										class="rounded-md py-1 text-base-500 transition hover:text-base-900 dark:hover:text-base-0 px-0"
										on:click={() => onCloseEmbedded?.()}
										aria-label={$i18n.t('Close')}
									>
										<XMark className="size-4" strokeWidth="2" />
									</button>
								</Tooltip>{/if}
						</div>
					{:else if !embedded}
						<Navbar
							tabbed={fullWidthTabs}
							{tabTitleEditor}
							{chatMenu}
							{chatStatus}
							bind:tabActions
							bind:tabBarActions
							{liveParticipants}
							chat={{
								id: $chatId,
								archived: chat?.archived ?? false,
								folder_id: chat?.folder_id,
								task_id: chat?.task_id,
								chat: {
									title: $chatTitle,
									models: selectedModels,
									attachment_overrides,
									system: $settings.system ?? undefined,
									params: params,
									history: history,
									timestamp: Date.now()
								}
							}}
							{history}
							title={$chatTitle}
							initNewChat={startNewChat}
							{onTemporaryChange}
							{deleteChatHandler}
							{saveChat}
						/>
					{/if}
					<div
						id="chat-pane"
						class="flex min-h-0 flex-col flex-auto z-10 w-full @container {embeddedCollapsed
							? 'overflow-visible'
							: 'overflow-auto'}"
					>
						<div class="sr-only" aria-live="polite" aria-atomic="true">{liveStatus}</div>
						{#if (!tabbed && $settings?.landingPageMode === 'chat' && !$selectedFolder && !projectNewChat) || (!contextOnly && createMessagesList(history, history.currentId).length > 0)}
							<div
								class=" pb-2.5 flex flex-col justify-between w-full flex-auto overflow-auto h-0 max-w-full z-10 scrollbar-hidden"
								class:hidden={embeddedCollapsed}
								class:px-2={embeddedInset}
								id={messagesContainerId}
								bind:this={messagesContainerElement}
								on:wheel={(e) => (userScrolled = e.deltaY < 0)}
								on:touchmove={() => (userScrolled = true)}
								on:scroll={(e) => {
									if (!messagesContainerElement) return;
									const { scrollTop, scrollHeight, clientHeight } = messagesContainerElement;
									// Content growing below the viewport must not stop following.
									// Safari can shift the view up while content re-renders.
									autoScroll =
										scrollHeight - scrollTop <= clientHeight + 5 ||
										(autoScroll &&
											(scrollTop >= lastScrollTop ||
												(scrollHeight > lastScrollHeight && !userScrolled)));
									lastScrollTop = scrollTop;
									lastScrollHeight = scrollHeight;
									userScrolled = false;
								}}
							>
								<div class=" h-full w-full flex flex-col">
									<Messages
										{messagesContainerId}
										{branchPointMessageId}
										bind:this={messagesRef}
										chatId={$chatId}
										user={chatOwner ?? (chat ? { id: chat.user_id } : $user)}
										readOnly={isShared}
										writeAccess={!!chat?.write_access}
										bind:history
										bind:autoScroll
										bind:prompt
										setInputText={(text) => {
											messageInput?.setTextHandler(text);
										}}
										bind:selectedModels
										{atSelectedModel}
										className={embedded || fullWidthTabs ? 'h-full flex pt-4' : 'h-full flex pt-18'}
										{sendMessage}
										{showMessage}
										{submitMessage}
										{continueResponse}
										{regenerateResponse}
										{mergeResponses}
										{chatActionHandler}
										{addMessages}
										{onToolCallResolved}
										allowDelete={!(generating || runIds?.length)}
										forkHandler={$temporaryChat ? null : forkHandler}
										topPadding={!embedded && !fullWidthTabs}
										bottomPadding={files.length > 0}
										{onInsertToNote}
										threads={$chatThreads ?? []}
										onOpenThreads={chatStatus ? () => (showChatStatus = true) : null}
										onOpenPreview={canOpenPreview ? openPreview : null}
										onOpenPath={openWorkspacePath}
									/>
								</div>
							</div>

							{#if isShared && !chat?.write_access}
								{#if canClone}
									<div
										class="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex justify-center gap-2 bg-linear-to-t from-base-0 dark:from-base-900 to-transparent pb-5 pt-10"
									>
										<button
											class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-base-900 px-2.5 text-xs font-normal text-base-0 transition hover:bg-base-1000 disabled:opacity-60 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0 pointer-events-auto"
											disabled={cloning}
											on:click={cloneSharedChat}
										>
											{$i18n.t('Clone Chat')}
										</button>
									</div>
								{/if}
							{:else}
								<div
									id={embedded ? messageInputDropzoneId : undefined}
									class=" pb-[max(0.5rem,calc(env(safe-area-inset-bottom)/2))] {dragged
										? 'z-0'
										: 'z-10'}"
								>
									<MessageInput
										browserSidebarEnabled={!isShared && (!embedded || tabbed)}
										{selectedMachineId}
										{machineSkills}
										{messagesContainerId}
										{inputId}
										{onTemporaryChange}
										bind:machineContext
										{typingUsers}
										on:typing={(event) => emitTyping(event.detail)}
										bind:this={messageInput}
										history={inputHistory}
										{runIds}
										bind:selectedModels
										onModelSelect={saveControls}
										bind:chatFiles
										bind:params
										onParamChange={saveParam}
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
										{pendingOAuthTools}
										{oauthRedirectHandler}
										bind:webSearchEnabled
										bind:atSelectedModel
										bind:showCommands
										bind:dragged
										{dropzoneId}
										chatId={$chatId}
										{contextUsage}
										{contextCompactionEnabled}
										{embedded}
										autofocus={!embeddedCollapsed && tabActive}
										compactHandler={handleManualCompact}
										statusHandler={handleStatusCommand}
										{forkHandler}
										{toolApprovalMode}
										onToolApprovalModeChange={handleToolApprovalModeChange}
										{generating}
										{stopResponse}
										{createMessagePair}
										{onUpload}
										{onUpdate}
										{messageQueue}
										{chatTodos}
										askUser={savedAskUserPrompt ?? socketAskUserPrompt}
										onQueueSendNow={sendQueuedMessageNow}
										onQueueEdit={editQueuedMessage}
										onQueueEditStart={startEditingQueuedMessage}
										onQueueMove={moveQueuedMessage}
										onSubmitNow={submitNow}
										onQueueDelete={deleteQueuedMessage}
										onChange={(data: any) => {
											if (!loading && !$temporaryChat) {
												saveDraft(data, getDraftChatId());
											}
										}}
										onWebSearchToggle={handleWebSearchToggle}
										on:chatVariables={() => {
											showChatVariablesModal = true;
										}}
										on:submit={async (e) => {
											if (e.detail || files.length > 0) {
												await tick();

												submitHandler(withSelectedText(e.detail));
											}
										}}
									/>

									<div
										class="absolute bottom-1 text-xs text-base-500 text-center line-clamp-1 end-0 start-0"
									>
										<!-- {$i18n.t('LLMs can make mistakes. Verify important information.')} -->
									</div>
								</div>
							{/if}
						{:else if embedded}
							<div class="flex min-h-full shrink-0 flex-col justify-end">
								{#if tabbed}
									<div class="flex flex-1 items-center justify-center px-6">
										<div class="max-w-56 text-center">
											<p class="text-sm font-normal text-base-600 dark:text-base-300">
												{$temporaryChat ? $i18n.t('Temporary chat') : $i18n.t('New Chat')}
											</p>
											<p class="mt-1.5 text-xs leading-relaxed text-base-400 dark:text-base-500">
												{$temporaryChat
													? $i18n.t('Messages disappear when you close this tab.')
													: $i18n.t('Messages are saved to your chats.')}
											</p>
										</div>
									</div>
								{:else if suggestedPrompts.length > 0 && !embeddedCollapsed}
									<div class="flex min-h-20 flex-1 flex-col overflow-y-auto px-5 pb-8">
										<div class="mt-auto w-full">
											<div class="mb-2 text-[0.75rem] text-base-300 dark:text-base-700">
												{$i18n.t('Suggested prompts')}
											</div>
											<div class="flex flex-col">
												{#each suggestedPrompts as suggestion}
													<button
														type="button"
														class="flex min-h-8 w-full items-center justify-between py-1 text-start text-[0.8125rem] leading-5 text-base-500 transition hover:text-base-700 dark:text-base-500 dark:hover:text-base-300"
														on:click={async () => {
															await tick();
															await submitHandler(withSelectedText(suggestion));
														}}
													>
														<span class="min-w-0 truncate">{suggestion}</span>
													</button>
												{/each}
											</div>
										</div>
									</div>
								{/if}
								<div
									id={embedded ? messageInputDropzoneId : undefined}
									class="pb-[max(0.5rem,calc(env(safe-area-inset-bottom)/2))] z-10"
								>
									<MessageInput
										browserSidebarEnabled={!isShared && (!embedded || tabbed)}
										{selectedMachineId}
										{machineSkills}
										{messagesContainerId}
										{inputId}
										{onTemporaryChange}
										bind:machineContext
										{typingUsers}
										on:typing={(event) => emitTyping(event.detail)}
										bind:this={messageInput}
										history={inputHistory}
										{runIds}
										bind:selectedModels
										onModelSelect={saveControls}
										bind:chatFiles
										bind:params
										onParamChange={saveParam}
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
										{pendingOAuthTools}
										{oauthRedirectHandler}
										bind:webSearchEnabled
										bind:atSelectedModel
										bind:showCommands
										bind:dragged
										{dropzoneId}
										chatId={$chatId}
										{contextUsage}
										{contextCompactionEnabled}
										{embedded}
										autofocus={!embeddedCollapsed && tabActive}
										compactHandler={handleManualCompact}
										statusHandler={handleStatusCommand}
										{forkHandler}
										{toolApprovalMode}
										onToolApprovalModeChange={handleToolApprovalModeChange}
										{generating}
										{stopResponse}
										{createMessagePair}
										{onUpload}
										{onUpdate}
										{messageQueue}
										{chatTodos}
										askUser={savedAskUserPrompt ?? socketAskUserPrompt}
										onQueueSendNow={sendQueuedMessageNow}
										onQueueEdit={editQueuedMessage}
										onQueueEditStart={startEditingQueuedMessage}
										onQueueMove={moveQueuedMessage}
										onSubmitNow={submitNow}
										onQueueDelete={deleteQueuedMessage}
										onChange={(data: any) => {
											if (!loading && !$temporaryChat) {
												saveDraft(data, getDraftChatId());
											}
										}}
										onWebSearchToggle={handleWebSearchToggle}
										on:chatVariables={() => {
											showChatVariablesModal = true;
										}}
										on:submit={async (e) => {
											if (e.detail || files.length > 0) {
												await tick();
												submitHandler(withSelectedText(e.detail));
											}
										}}
									/>
								</div>
							</div>
						{:else}
							<div
								class="flex h-full {showFolderOverview
									? 'min-h-0 flex-1 overflow-hidden'
									: 'items-center'}"
							>
								<Placeholder
									browserSidebarEnabled={!isShared && (!embedded || tabbed)}
									{selectedFolder}
									{showFolderOverview}
									bind:folderTabActions
									bind:folderSection
									{selectedMachineId}
									machineSelectionEnabled={!machineFixed}
									autofocus={tabActive}
									disabled={!canUseMachine}
									placeholder={canUseMachine
										? ''
										: $i18n.t('This machine is offline or not shared with you')}
									{machineSkills}
									chatId={$chatId}
									{onTemporaryChange}
									bind:machineContext
									bind:selectedModelIdx
									{history}
									bind:selectedModels
									onModelSelect={saveControls}
									bind:chatFiles
									bind:params
									onParamChange={saveParam}
									bind:messageInput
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
									{toolApprovalMode}
									onToolApprovalModeChange={handleToolApprovalModeChange}
									{pendingOAuthTools}
									{oauthRedirectHandler}
									{stopResponse}
									{createMessagePair}
									{onUpload}
									{onUpdate}
									{messageQueue}
									askUser={savedAskUserPrompt ?? socketAskUserPrompt}
									onQueueSendNow={sendQueuedMessageNow}
									onQueueEdit={editQueuedMessage}
									onQueueEditStart={startEditingQueuedMessage}
									onQueueMove={moveQueuedMessage}
									onSubmitNow={submitNow}
									onQueueDelete={deleteQueuedMessage}
									onWebSearchToggle={handleWebSearchToggle}
									on:chatVariables={() => {
										showChatVariablesModal = true;
									}}
									onChange={(data: any) => {
										if (!loading && !$temporaryChat) {
											saveDraft(data, getDraftChatId());
										}
									}}
									on:submit={async (e) => {
										if (e.detail || files.length > 0) {
											await tick();
											submitHandler(withSelectedText(e.detail));
										}
									}}
								/>
							</div>
						{/if}
					</div>
				{/if}
			</div>

			<!-- Restored tabs resolve their machines on mount, so they wait for the lists. -->
			{#if !embedded && $models !== null}
				<Tabs
					{mainChatHref}
					{getEmbeddedDraft}
					chatLoading={loading}
					chatStreaming={streaming}
					bind:fullWidth={fullWidthTabs}
					bind:mainChatActive
					bind:chatTabVisible
					bind:mainChatStyle
					bind:mainChatGroupId
					title={$chatTitle || $i18n.t('New Chat')}
					mainTabTeam={mainTeamId ? {
						id: mainTeamId,
						name: mainTeam?.name ?? '',
						icon: mainTeam?.meta?.icon,
						section: $page.url.searchParams.get('tab') === 'members' ? $i18n.t('Members') : null
					} : null}
					mainTabFolder={!$chatId && showFolderOverview && $selectedFolder
						? {
								id: $selectedFolder.id,
								name: $selectedFolder.name,
								icon: $selectedFolder.meta?.icon,
								section: folderSectionLabel,
								canEdit:
									$user?.role === 'admin' ||
									$selectedFolder.user_id === $user?.id ||
									$selectedFolder.write_access
							}
						: null}
					tabTitleEditor={loading || mainTeamId ? undefined : tabTitleEditor}
					onRenameMainTab={startRename}
					onRenameFolder={renameFolder}
					tabActions={loading || mainTeamId
						? undefined
						: !$chatId && showFolderOverview
							? folderTabActions
							: tabActions}
					tabBarActions={loading || mainTeamId ? undefined : tabBarActions}
					{machineContext}
					bind:chatHistory={history}
					chatId={$chatId}
					mainPreviews={previews}
					bind:this={tabs}
					bind:messageTarget
					bind:canRunShell
					folderId={chat ? (chat.folder_id ?? null) : ($selectedFolder?.id ?? null)}
					chatUser={chatOwner}
					modelId={selectedModelIds?.at(0) ?? null}
					{canOpenChatTab}
					systemPrompt={params?.system || $settings.system || ''}
					onAskFile={askFile}
					onAddFile={addWorkspaceFile}
					{attachWorkspaceFile}
					onDraftPrompt={draftPrompt}
					{showMessage}
					{codeInterpreterEnabled}
				/>
			{/if}
		</div>
	</div>
</div>

<style>
	[data-personal-composer] :global(.chat-bubble) {
		--bubble-surface: var(--color-base-50);
		background-color: color-mix(in srgb, var(--bubble-surface) var(--chat-bubble-opacity), transparent);
	}

	:global(.dark) [data-personal-composer] :global(.chat-bubble) {
		--bubble-surface: var(--color-base-850);
	}

	[data-personal-composer] :global([data-composer-id]) {
		--composer-surface: var(--color-base-0);
		background-color: var(--composer-surface);
		backdrop-filter: none;
	}

	:global(.dark) [data-personal-composer] :global([data-composer-id]) {
		--composer-surface: var(--color-base-850);
	}

	[data-personal-composer='glass'] :global([data-composer-id]) {
		background-color: color-mix(in srgb, var(--composer-surface) 55%, transparent);
		backdrop-filter: blur(16px) saturate(130%);
	}

	:global(:where(html:not(.native-scrollbars))) ::-webkit-scrollbar {
		height: 0.5rem;
		width: 0.5rem;
	}
</style>
