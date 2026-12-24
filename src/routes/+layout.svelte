<script>
	import {
		getAccessToken,
		hasSession,
		sessionRevision,
		clearAccessToken,
		expiresSoon,
		notifySignIn,
		renewBrowserSession,
		watchBrowserActivity,
		watchSession
	} from '$lib/stores/session';
	import { setTheme } from '$lib/utils/theme';
	import {
		playNotificationSound,
		setNotificationSoundEnabled,
		unlockNotificationAudio
	} from '$lib/utils/audio';
	import Modal from '$lib/components/common/Modal.svelte';
	import ConfirmIdentity from '$lib/components/auth/ConfirmIdentity.svelte';
	import { confirmation } from '$lib/apis/auths/reauth';
	import CommentsHost from '$lib/components/comments/CommentsHost.svelte';
	import { io } from 'socket.io-client';
	import {
		activatePyodideScope,
		clearPyodideRuntime,
		createPyodideWorker,
		getPyodideScope
	} from '$lib/pyodide/createPyodideWorker';
	import { toast } from 'svelte-sonner';
	import Toaster from '$lib/components/common/Toaster.svelte';

	import { onMount, tick, setContext, onDestroy } from 'svelte';
	import {
		config,
		user,
		models,
		settings,
		theme,
		WEBUI_NAME,
		WEBUI_LOGO,
		WEBUI_VERSION,
		WEBUI_DEPLOYMENT_ID,
		mobile,
		socket,
		socketLost,
		chatId,
		tags,
		temporaryChat,
		openEmbeddedChatIds,
		isLastActiveTab,
		isApp,
		appInfo,
		appData,
		channels,
		channelId,
		channelRequestQueues,
		desktopEvent
	} from '$lib/stores';
	import { refreshChatList, setChatTitle } from '$lib/stores/chatList';
	import { cachedChats, pendingChatRequest, requestChat } from '$lib/stores/chatCache';
	import { clearFolderStates } from '$lib/stores/folderStates';
	import { getFileContentById } from '$lib/apis/files';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { beforeNavigate } from '$app/navigation';
	import { updated } from '$app/state';

	import i18n, { initI18n, getLanguages, changeLanguage } from '$lib/i18n';

	import '../tailwind.css';
	import '../app.css';
	import 'tippy.js/dist/tippy.css';

	import { getBackendConfig, getModels, getVersion } from '$lib/apis';
	import { getSessionUser, updateUserTimezone, userSignOut } from '$lib/apis/auths';
	import { mountBrowserSidebar, setBrowserSidebarUser } from '$lib/utils/browserSidebar';
	import { getAllTags } from '$lib/apis/chats';
	import { isTemporaryChatId } from '$lib/utils/chatId';
	import {
		addOpenAIConnection,
		removeOpenAIConnection,
		addMachineConnection,
		removeMachineConnection
	} from '$lib/utils/connections';

	import { COMMUNITY_ORIGINS, WEBUI_API_BASE_URL, WEBUI_BASE_URL } from '$lib/constants';
	import { bestMatchingLanguage, cleanText, getUserTimezone, removeAllDetails } from '$lib/utils';
	import { setTextScale } from '$lib/utils/text-scale';

	import NotificationToast from '$lib/components/NotificationToast.svelte';
	import SyncStatsModal from '$lib/components/chat/Settings/SyncStatsModal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import MfaManagement from '$lib/components/auth/MfaManagement.svelte';
	import { getOutputText } from '$lib/components/chat/Messages/structuredOutput';
	import { getUserSettings } from '$lib/apis/users';
	import { getChannelById, getChannels } from '$lib/apis/channels';
	import { shouldNotifyChannelMessage } from '$lib/utils/channelNotifications';

	const unregisterServiceWorkers = async () => {
		if ('serviceWorker' in navigator) {
			try {
				const registrations = await navigator.serviceWorker.getRegistrations();
				await Promise.all(registrations.map((r) => r.unregister()));
				return true;
			} catch (error) {
				console.error('Error unregistering service workers:', error);
				return false;
			}
		}
		return false;
	};

	// handle frontend updates (https://svelte.dev/docs/kit/configuration#version)
	beforeNavigate(async ({ willUnload, to }) => {
		if (updated.current && !mfaManagement && !willUnload && to?.url) {
			await unregisterServiceWorkers();
			location.href = to.url.href;
		}
	});

	// a lazily loaded chunk from the old build is gone after an update (https://vite.dev/guide/build#load-error-handling)
	window.addEventListener('vite:preloadError', async () => {
		if (!mfaManagement && (await updated.check())) {
			await unregisterServiceWorkers();
			location.reload();
		}
	});

	setContext('i18n', i18n);
	$: if ($config?.name) WEBUI_NAME.set($config.name);
	/** @type {import('$lib/components/auth/MfaManagement.svelte').MfaManagementFlow | null} */
	let mfaManagement = null;
	setContext(
		'showMfaManagement',
		/** @param {import('$lib/components/auth/MfaManagement.svelte').MfaManagementFlow} flow */
		(flow) => {
			mfaManagement = flow;
		}
	);

	/** @type {{ token: string, request: Promise<any> } | null} */
	let userSettingsRequest = null;
	// Used once, so a later app load gets fresh settings
	setContext(
		'getUserSettings',
		/** @param {string} token */
		(token) => {
			const request =
				userSettingsRequest?.token === token ? userSettingsRequest.request : getUserSettings(token);
			userSettingsRequest = null;
			return request;
		}
	);

	const bc = new BroadcastChannel('active-tab-channel');

	let loaded = false;
	let stopSession = () => {};
	let stopActivity = () => {};
	let tokenTimer = null;
	let inBrowserSidebar = false;
	let sidebarReconnectTimer;
	let isAuthRedirectInProgress = false;

	let showRefresh = false;

	let showSyncStatsModal = false;
	let syncStatsEventData = null;

	let heartbeatInterval = null;
	let disconnectToastTimer = null;
	let disconnectWarningShown = false;
	let pageIsVisible = true;
	let pageWasHidden = false;
	let lastVisibleAt = Date.now();
	let disconnectReason = null;

	const BREAKPOINT = 768;
	const DISCONNECT_TOAST_DELAY_MS = 2000;
	const RECENT_RESUME_GRACE_MS = 8000;
	const RESUME_DISCONNECT_REASONS = new Set(['ping timeout', 'transport close', 'transport error']);

	const clearDisconnectToastTimer = () => {
		if (disconnectToastTimer) {
			clearTimeout(disconnectToastTimer);
			disconnectToastTimer = null;
		}
	};

	const recentlyResumed = () =>
		pageWasHidden && Date.now() - lastVisibleAt < RECENT_RESUME_GRACE_MS;

	const isLikelyResumeDisconnect = (reason) => {
		return (!pageIsVisible || recentlyResumed()) && RESUME_DISCONNECT_REASONS.has(reason);
	};

	const scheduleDisconnectToast = () => {
		clearDisconnectToastTimer();

		const resumeDelay = isLikelyResumeDisconnect(disconnectReason)
			? Math.max(RECENT_RESUME_GRACE_MS - (Date.now() - lastVisibleAt), 0)
			: 0;

		disconnectToastTimer = setTimeout(() => {
			disconnectToastTimer = null;

			if (
				!$socket?.active ||
				$socket.connected ||
				!pageIsVisible ||
				isLikelyResumeDisconnect(disconnectReason)
			) {
				return;
			}

			disconnectWarningShown = true;
			toast.warning($i18n.t('Connection lost. Reconnecting...'));
		}, resumeDelay + DISCONNECT_TOAST_DELAY_MS);
	};

	const setupSocket = async (enableWebsocket) => {
		// 扩展侧栏先用同源 HTTP 携带会话握手，再由 Socket.IO 升级到 WebSocket。
		/** @type {('websocket' | 'polling')[]} */
		const transports = enableWebsocket && !inBrowserSidebar
			? ['websocket', 'polling']
			: ['polling', 'websocket'];
		let connectedAt = 0;
		const _socket = io(`${WEBUI_BASE_URL}` || undefined, {
			autoConnect: false,
			reconnection: true,
			reconnectionDelay: 1000,
			reconnectionDelayMax: 5000,
			randomizationFactor: 0.5,
			path: '/ws/socket.io',
			transports: [...transports],
			extraHeaders: { 'X-WebUI-Client': 'browser' },
			auth: (cb) => cb(getAccessToken() ? { token: getAccessToken() } : {})
		});
		await socket.set(_socket);

		_socket.on('connect_error', (err) => {
			console.log('connect_error', err);
			socketLost.set(true);
		});

		if (enableWebsocket) {
			// 握手失败时切换传输方式，断开后恢复当前页面的首选顺序。
			_socket.on('connect_error', () => {
				_socket.io.opts.transports.reverse();
			});

			_socket.io.on('close', () => {
				_socket.io.opts.transports = [...transports];
			});
		}

		_socket.on('connect', async () => {
			clearTimeout(sidebarReconnectTimer);
			connectedAt = performance.now();
			console.log('connected', _socket.id);

			// Cancel any pending disconnect toast if we reconnected quickly
			clearDisconnectToastTimer();

			socketLost.set(false);
			// Only show "Reconnected" if the user actually saw the disconnect warning
			if (disconnectWarningShown) {
				toast.success($i18n.t('Reconnected'));
			}
			disconnectWarningShown = false;
			disconnectReason = null;

			const connectionId = _socket.id;
			const res = await getVersion(getAccessToken());
			if (!_socket.connected || _socket.id !== connectionId) return;

			const deploymentId = res?.deployment_id ?? null;
			const version = res?.version ?? null;

			if (version !== null || deploymentId !== null) {
				if (
					!mfaManagement &&
					(($WEBUI_VERSION !== null && version !== $WEBUI_VERSION) ||
						($WEBUI_DEPLOYMENT_ID !== null && deploymentId !== $WEBUI_DEPLOYMENT_ID))
				) {
					await unregisterServiceWorkers();
					location.href = location.href;
					return;
				}
			}

			clearInterval(heartbeatInterval);
			heartbeatInterval = setInterval(
				() => {
					if (_socket.connected) {
						console.log('Sending heartbeat');
						_socket.emit('heartbeat', {});
					}
				},
				($config?.features?.websocket_heartbeat_interval ?? 30) * 1000
			);

			if (deploymentId !== null) {
				WEBUI_DEPLOYMENT_ID.set(deploymentId);
			}

			if (version !== null) {
				WEBUI_VERSION.set(version);
				window.WEBUI_VERSION = version;
			}

			console.log('version', version);
		});

		_socket.on('reconnect_attempt', (attempt) => {
			console.log('reconnect_attempt', attempt);
		});

		_socket.on('reconnect_failed', () => {
			console.log('reconnect_failed');
		});

		_socket.on('disconnect', (reason, details) => {
			console.log(`Socket ${_socket.id} disconnected due to ${reason}`);
			socketLost.set(true);
			disconnectReason = reason;
			disconnectWarningShown = false;

			// Delay visible warnings while mobile browsers resume suspended tabs.
			if (isLikelyResumeDisconnect(reason)) {
				clearDisconnectToastTimer();
			} else {
				scheduleDisconnectToast();
			}

			if (heartbeatInterval) {
				clearInterval(heartbeatInterval);
				heartbeatInterval = null;
			}

			if (reason === 'io server disconnect' && hasSession()) {
				const reconnect = async () => {
					await checkTokenExpiry();
					if (hasSession() && !isAuthRedirectInProgress && !_socket.active) _socket.connect();
				};
				// 服务端主动断开不会走 Socket.IO 的自动退避，避免刚接通又被踢时刷爆接口。
				const delay = inBrowserSidebar ? 5000 - (performance.now() - connectedAt) : 0;
				if (delay > 0) sidebarReconnectTimer = setTimeout(reconnect, delay);
				else void reconnect();
			}

			if (details) {
				console.log('Additional details:', details);
			}
		});
	};

	let pyodideUserId;
	$: if (typeof window !== 'undefined') {
		$chatId;
		if (pyodideUserId !== $user?.id) clearPyodideRuntime();
		pyodideUserId = $user?.id;
		activatePyodideScope();
	}

	const executePythonAsWorker = async (id, code, cb, files = [], scope = getPyodideScope()) => {
		let packages = [
			/\bimport\s+requests\b|\bfrom\s+requests\b/.test(code) ? 'requests' : null,
			/\bimport\s+bs4\b|\bfrom\s+bs4\b/.test(code) ? 'beautifulsoup4' : null,
			/\bimport\s+numpy\b|\bfrom\s+numpy\b/.test(code) ? 'numpy' : null,
			/\bimport\s+pandas\b|\bfrom\s+pandas\b/.test(code) ? 'pandas' : null,
			/\bimport\s+matplotlib\b|\bfrom\s+matplotlib\b/.test(code) ? 'matplotlib' : null,
			/\bimport\s+seaborn\b|\bfrom\s+seaborn\b/.test(code) ? 'seaborn' : null,
			/\bimport\s+sklearn\b|\bfrom\s+sklearn\b/.test(code) ? 'scikit-learn' : null,
			/\bimport\s+scipy\b|\bfrom\s+scipy\b/.test(code) ? 'scipy' : null,
			/\bimport\s+re\b|\bfrom\s+re\b/.test(code) ? 'regex' : null,
			/\bimport\s+seaborn\b|\bfrom\s+seaborn\b/.test(code) ? 'seaborn' : null,
			/\bimport\s+sympy\b|\bfrom\s+sympy\b/.test(code) ? 'sympy' : null,
			/\bimport\s+tiktoken\b|\bfrom\s+tiktoken\b/.test(code) ? 'tiktoken' : null,
			/\bimport\s+pytz\b|\bfrom\s+pytz\b/.test(code) ? 'pytz' : null,
			/\bimport\s+openpyxl\b|\bfrom\s+openpyxl\b/.test(code) ? 'openpyxl' : null,
			/\.(read|to)_excel\(|\.Excel(Writer|File)\(/.test(code) ? 'openpyxl' : null,
			/\bimport\s+pptx\b|\bfrom\s+pptx\b/.test(code) ? 'python-pptx' : null,
			/\bimport\s+docx\b|\bfrom\s+docx\b/.test(code) ? 'python-docx' : null
		].filter(Boolean);

		const worker = createPyodideWorker(scope, { background: true });

		const filePayloads = [];
		const missingFiles = [];
		for (const file of files) {
			const fileName = file?.filename || file?.name || 'file';
			try {
				let content = null;
				if (file?.id) {
					content = await getFileContentById(file.id);
				} else if (file?.url?.startsWith('data:image/')) {
					const response = await fetch(file.url);
					if (response.ok) content = await response.arrayBuffer();
				} else {
					continue;
				}
				if (content) filePayloads.push({ name: fileName, data: content });
				else missingFiles.push(fileName);
			} catch {
				missingFiles.push(fileName);
			}
		}

		await new Promise((resolve) => {
			const onMessage = (event) => {
				if (event.data?.id !== id) return;
				worker.removeEventListener('message', onMessage);
				const { stdout = null, stderr = null, result = null } = event.data;
				const outputError = missingFiles.length
					? [stderr, `无法读取附件：${missingFiles.join('、')}`].filter(Boolean).join('\n')
					: stderr;
				try {
					cb?.(JSON.parse(JSON.stringify({ stdout, stderr: outputError, result },
						(_key, value) => typeof value === 'bigint' ? value.toString() : value)));
				} finally {
					const currentScope = getPyodideScope();
					if (!event.data.error && currentScope.key === scope.key && currentScope.generation === scope.generation) {
						window.dispatchEvent(new Event('pyodide:files'));
					}
					worker.terminate();
					resolve();
				}
			};
			worker.addEventListener('message', onMessage);
			worker.postMessage({
				type: 'execute',
				id,
				code,
				packages,
				files: filePayloads.length > 0 ? filePayloads : undefined
			});
		});
	};

	const notify = (title, options, path) => {
		const userId = $user?.id;
		if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
		if (!userId) return;
		let notification;
		try {
			notification = new Notification(title, options);
		} catch {
			// Chrome on Android throws here; it only allows notifications from a service worker.
			return;
		}
		notification.onclick = async () => {
			notification.close();
			if ($user?.id !== userId) return;
			try {
				window.focus();
				if ($user?.id === userId) await goto(path);
			} catch (error) {
				console.error('Could not open notification', error);
			}
		};
	};

	const chatEventHandler = async (event, cb) => {
		if (event.shared) return;
		const pythonScope = event?.data?.type === 'execute:python'
			? getPyodideScope(event?.data?.data?.chat_id || event.chat_id)
			: null;
		const chat = $page.url.pathname.includes(`/c/${event.chat_id}`);

		// Skip events from temporary chats that are not the current chat.
		// This prevents notifications from being sent to other tabs/devices
		// for privacy, since temporary chats are not meant to be persisted or visible elsewhere.
		const isTemporaryChat = isTemporaryChatId(event.chat_id);
		if (isTemporaryChat && event.chat_id !== $chatId && !$openEmbeddedChatIds.has(event.chat_id)) {
			return;
		}

		const type = event?.data?.type ?? null;
		const data = event?.data?.data ?? null;

		// Calendar alerts are not chat-scoped, handle before chat_id checks
		if (type === 'calendar:alert' && data) {
			const timeStr =
				data.minutes_until <= 0
					? $i18n.t('Starting now')
					: data.minutes_until === 1
						? $i18n.t('Starting in 1 minute')
						: $i18n.t('Starting in {{count}} minutes', { count: data.minutes_until });

			toast.custom(NotificationToast, {
				componentProps: {
					onClick: () => {
						goto('/calendar');
					},
					title: data.title,
					content: timeStr
				},
				duration: 30000,
				unstyled: true
			});

			if ($isLastActiveTab) {
				if ($settings?.notificationEnabled ?? false) {
					notify(
						`${data.title} / Open WebUI`,
						{
							body: timeStr,
							// LICENSE covers this Open WebUI notification identifier.
							// Do not alter, remove, obscure, or replace it except as LICENSE permits:
							// https://docs.openwebui.com/license.
							icon: $WEBUI_LOGO
						},
						'/calendar'
					);
				}
			}
			return;
		}

		// Session-targeted RPC calls (code execution)
		// must ALWAYS be processed regardless of active chat or tab visibility,
		// because the backend's sio.call blocks waiting for our callback response.
		if (data?.session_id === $socket.id) {
			if (type === 'execute:python') {
				console.log('execute:python', data);
				executePythonAsWorker(data.id, data.code, cb, data.files || [], pythonScope ?? undefined);
				return;
			}
			if (type === 'canvas:screenshot') {
				const board = document.querySelector(`[data-canvas-id="${CSS.escape(data.id)}"]`);
				// Without a picture the server draws one. A page in the background lays nothing out.
				if (document.visibilityState === 'visible' && board?.checkVisibility()) {
					board.dispatchEvent(
						new CustomEvent('screenshot', { detail: { ids: data.ids, answer: cb } })
					);
				} else {
					cb(null);
				}
				return;
			}
		}

		// Only these events act below. Stream chunks return here, before the
		// focus check and checkVisibility(), which forces a style recalculation.
		if (
			event?.internal ||
			!((type === 'chat:completion' && data?.done) || type === 'chat:title' || type === 'chat:tags')
		) {
			return;
		}

		let isInBackground = document.visibilityState !== 'visible';
		if (window.electronAPI) {
			const res = await window.electronAPI.send({
				type: 'window:isFocused'
			});
			if (typeof res?.isFocused === 'boolean') {
				isInBackground = !res.isFocused;
			}
		}

		await tick();
		const isVisible = !!document
			.querySelector(`[data-chat-id="${CSS.escape(event.chat_id)}"]`)
			?.checkVisibility();
		if ((!isVisible && !$temporaryChat) || isInBackground) {
			if (type === 'chat:completion') {
				const { done, content, output, title, has_upcoming_reply } = data;
				const displayTitle = title || $i18n.t('New Chat');
				const contentPreview = cleanText(removeAllDetails(getOutputText(output) || content || ''));

				// Another reply follows, e.g. once a subagent reports back.
				if (done && !has_upcoming_reply) {
					if (
						($settings?.notificationSound ?? true) &&
						($settings?.notificationSoundAlways ?? false) &&
						$isLastActiveTab
					) {
						void playNotificationSound($settings?.notificationSoundType);
					}

					if ($isLastActiveTab) {
						if ($settings?.notificationEnabled ?? false) {
							notify(
								`${displayTitle} / Open WebUI`,
								{
									body: contentPreview,
									// LICENSE covers this Open WebUI notification identifier.
									// Do not alter, remove, obscure, or replace it except as LICENSE permits:
									// https://docs.openwebui.com/license.
									icon: $WEBUI_LOGO
								},
								`/c/${event.chat_id}`
							);
						}
					}

					toast.custom(NotificationToast, {
						componentProps: {
							onClick: () => {
								goto(`/c/${event.chat_id}`);
							},
							content: contentPreview,
							title: displayTitle,
							playSound: !($settings?.notificationSoundAlways ?? false)
						},
						duration: 15000,
						unstyled: true
					});
				}
			} else if (type === 'chat:title') {
				setChatTitle(event.chat_id, data);
				await refreshChatList(getAccessToken());
			} else if (type === 'chat:tags') {
				tags.set(await getAllTags(getAccessToken()));
			}
		}
	};

	const channelEventHandler = async (event) => {
		console.log('channelEventHandler', event);
		if (event.data?.type === 'channel:mute') {
			channels.update((items) =>
				items.map((item) =>
					item.id === event.channel_id
						? { ...item, is_channel_muted: event.data.data.is_channel_muted }
						: item
				)
			);
			return;
		}
		if (event.data?.type === 'typing' || event.data?.type === 'message:response:completion') {
			return;
		}

		// handle channel created event
		if (event.data?.type === 'channel:created') {
			const res = await getChannels(getAccessToken()).catch(async (error) => {
				return null;
			});

			if (res) {
				await channels.set(
					res.sort(
						(a, b) =>
							['', null, 'group', 'dm'].indexOf(a.type) - ['', null, 'group', 'dm'].indexOf(b.type)
					)
				);
			}

			return;
		}

		// check url path
		const channel = $page.url.pathname.includes(`/channels/${event.channel_id}`);

		let isInBackground = document.visibilityState !== 'visible';
		if (window.electronAPI) {
			const res = await window.electronAPI.send({
				type: 'window:isFocused'
			});
			if (typeof res?.isFocused === 'boolean') {
				isInBackground = !res.isFocused;
			}
		}

		if ((!channel || isInBackground) && event?.user?.id !== $user?.id) {
			await tick();
			const type = event?.data?.type ?? null;
			const data = event?.data?.data ?? null;

			if ($channels) {
				if ($channels.find((ch) => ch.id === event.channel_id) && $channelId !== event.channel_id) {
					channels.set(
						$channels.map((ch) => {
							if (ch.id === event.channel_id) {
								if (type === 'message') {
									return {
										...ch,
										unread_count: (ch.unread_count ?? 0) + 1,
										last_message_at: event.created_at
									};
								}
							}
							return ch;
						})
					);
				} else {
					const res = await getChannels(getAccessToken()).catch(async (error) => {
						return null;
					});

					if (res) {
						await channels.set(
							res.sort(
								(a, b) =>
									['', null, 'group', 'dm'].indexOf(a.type) -
									['', null, 'group', 'dm'].indexOf(b.type)
							)
						);
					}
				}
			}

			if (type === 'message') {
				const preference =
					$channels?.find((item) => item.id === event.channel_id) ??
					(await getChannelById(getAccessToken(), event.channel_id).catch(() => null));
				if (
					!preference ||
					!shouldNotifyChannelMessage(
						preference.is_channel_muted ?? false,
						data?.content ?? '',
						$user?.id ?? ''
					)
				) {
					return;
				}
				const title = `${data?.user?.name}${event?.channel?.type !== 'dm' ? ` (#${event?.channel?.name})` : ''}`;
				const content = data?.content?.replace(
					/<([@#])([^|>\s]+)(?:\|([^>]*))?>/g,
					(_, trigger, id, label) => trigger + (label || id)
				);

				if ($isLastActiveTab) {
					if ($settings?.notificationEnabled ?? false) {
						// LICENSE covers this Open WebUI notification identifier.
						// Do not alter, remove, obscure, or replace it except as LICENSE permits:
						// https://docs.openwebui.com/license.
						notify(
							`${title} / Open WebUI`,
							{
								body: content,
								icon: `${WEBUI_API_BASE_URL}/users/${data?.user?.id}/profile/image`
							},
							`/channels/${event.channel_id}${data?.parent_id ? `?thread=${data.parent_id}` : ''}`
						);
					}
				}

				toast.custom(NotificationToast, {
					componentProps: {
						onClick: () => {
							goto(
								`/channels/${event.channel_id}${data?.parent_id ? `?thread=${data.parent_id}` : ''}`
							);
						},
						content,
						title: `${title}`
					},
					duration: 15000,
					unstyled: true
				});
			}
		}
	};

	const resolveFetchUrl = (input) => {
		if (input instanceof Request) {
			return new URL(input.url, window.location.origin);
		}

		return new URL(input, window.location.origin);
	};

	const resolveFetchHeaders = (input, init) => {
		if (init?.headers) {
			return new Headers(init.headers);
		}

		if (input instanceof Request) {
			return new Headers(input.headers);
		}

		return new Headers();
	};

	const isBackendFetch = (input) => {
		try {
			const url = resolveFetchUrl(input);
			return (
				url.origin === location.origin &&
				/^\/(api|ollama|openai)\//.test(url.pathname) &&
				!url.pathname.startsWith('/api/v1/auths/sessions/refresh') &&
				!url.pathname.endsWith('/auths/signout')
			);
		} catch {
			return false;
		}
	};

	const clearExpiredSession = async () => {
		if (isAuthRedirectInProgress) {
			return;
		}

		isAuthRedirectInProgress = true;
		if (tokenTimer) {
			clearInterval(tokenTimer);
			tokenTimer = null;
		}
		// Await sign-out so it cannot clear the state of the new OAuth login
		await userSignOut().catch((error) => {
			console.error('Error signing out expired session:', error);
		});
		user.set(undefined);
		toast.error($i18n.t('Session expired. Please sign in again.'));
		isAuthRedirectInProgress = false;
	};

	/** @param {typeof fetch} originalFetch */
	const isCurrentSessionUnauthorized = async (originalFetch) => {
		const token = getAccessToken();
		return originalFetch(`${WEBUI_API_BASE_URL}/auths/`, {
			headers: token ? { Authorization: `Bearer ${token}` } : {},
			credentials: token ? 'omit' : 'same-origin'
		})
			.then((res) => res.status === 401)
			.catch(() => false);
	};

	/** @param {typeof fetch} originalFetch */
	const renewSession = async (originalFetch) => {
		const session = await renewBrowserSession(originalFetch, $socket);
		if (!session) return false;
		if ($user) {
			user.update((current) => current && { ...current, ...session });
		}
		return true;
	};

	const checkTokenExpiry = async () => {
		if (!expiresSoon() || isAuthRedirectInProgress) return;
		try {
			if (!(await renewSession(window.fetch))) await clearExpiredSession();
		} catch {
			// A temporary network failure is not a sign-out. The next timer tick retries.
		}
	};

	const desktopEventHandler = async (event) => {
		// Events that don't require auth
		if (event.type === 'page:reload') {
			location.reload();
			return;
		}
		if (event.type === 'page:navigate' && event.data?.path) {
			await goto(event.data.path);
			return;
		}
		if (event.type === 'query' && (event.data?.query || event.data?.files?.length)) {
			desktopEvent.set(event);
			await goto('/');
			return;
		}
		if (event.type === 'theme:update' && event.data?.theme) {
			setTheme(event.data.theme);
			return;
		}
		if (event.type === 'models:refresh') {
			const token = getAccessToken();
			if (hasSession()) {
				models.set(await getModels(token));
			}
			return;
		}

		const token = getAccessToken();
		if (!hasSession()) return;

		// Only admins can modify system-level connections
		if ($user?.role !== 'admin') return;

		try {
			if (event.type === 'connections:terminal') {
				if (event.data.action === 'add') {
					await addMachineConnection(token, {
						url: event.data.url,
						key: event.data.key,
						name: 'Local Open Terminal'
					});
				} else if (event.data.action === 'remove') {
					await removeMachineConnection(token, event.data.url);
				}
			} else if (event.type === 'connections:openai') {
				if (event.data.action === 'add') {
					await addOpenAIConnection(token, {
						url: event.data.url,
						key: event.data.key,
						config: event.data.config
					});
				} else if (event.data.action === 'remove') {
					await removeOpenAIConnection(token, event.data.url);
				}
			}
		} catch (e) {
			console.error('Desktop connection update failed:', e);
		}
	};

	const windowMessageEventHandler = async (event) => {
		if (!COMMUNITY_ORIGINS.includes(event.origin)) {
			return;
		}

		if (event.data === 'export:stats' || event.data?.type === 'export:stats') {
			syncStatsEventData = event.data;
			showSyncStatsModal = true;
		}
	};

	onMount(() => {
		const removeBrowserSidebar = mountBrowserSidebar();
		if (!removeBrowserSidebar) return;
		inBrowserSidebar = true;
		const unsubscribe = user.subscribe((account) => setBrowserSidebarUser(account?.id ?? ''));
		return () => { unsubscribe(); removeBrowserSidebar(); };
	});

	onMount(async () => {
		const originalFetch = window.fetch.bind(window);
		stopSession = watchSession();
		const params = new URLSearchParams(location.search);
		const fromOAuth = location.pathname === '/auth' && params.get('oauth') === '1';
		const signingOut =
			location.pathname === '/auth' &&
			(params.get('state') === 'logout' || params.has('mfa') || params.has('pending'));
		if (!signingOut && !hasSession()) {
			try {
				const restored = await renewBrowserSession(originalFetch);
				if (restored && fromOAuth) notifySignIn();
			} catch (error) {
				console.error('Could not restore session', error);
			}
		}

		window.fetch = async (input, init) => {
			if (!hasSession() || !isBackendFetch(input)) return originalFetch(input, init);
			const headers = resolveFetchHeaders(input, init);
			const authorization = headers.get('authorization');
			// Leave explicitly supplied provider credentials and API keys alone.
			if (authorization)
				return originalFetch(input, init);
			if (expiresSoon()) await checkTokenExpiry();
			if (!hasSession()) return new Response(null, { status: 401 });
			const send = () => originalFetch(input, init);
			const sent = sessionRevision();
			const response = await send();
			if (response.status !== 401 || !hasSession()) return response;
			if (sent === sessionRevision() && (await isCurrentSessionUnauthorized(originalFetch))) {
				try {
					if (sent === sessionRevision() && !(await renewSession(originalFetch))) {
						await clearExpiredSession();
					}
				} catch {
					return response;
				}
			}
			// Never replay a mutation or a consumed request body.
			const method = init?.method ?? (input instanceof Request ? input.method : 'GET');
			if (hasSession() && sent !== sessionRevision() && ['GET', 'HEAD'].includes(method)) {
				return send();
			}
			return response;
		};

		window.addEventListener('message', windowMessageEventHandler);

		let refreshStart = null;

		const cancelRefresh = () => {
			refreshStart = null;
			showRefresh = false;
		};

		const touchstartHandler = (e) => {
			cancelRefresh();
			if (e.touches.length !== 1 || window.scrollY !== 0 || e.defaultPrevented) return;
			const nav = e.target.closest('nav');
			if (!nav || e.target.closest('.modal, [role="dialog"]')) return;

			// 公告等内部列表即使已经滚到顶部，也不接管它的下拉手势。
			for (let node = e.target; node; node = node.parentElement) {
				const { overflowY } = getComputedStyle(node);
				if (overflowY === 'auto' || overflowY === 'scroll') return;
				if (node === nav) break;
			}
			refreshStart = e.touches[0];
		};

		const touchmoveHandler = (e) => {
			if (!refreshStart) return;
			if (e.touches.length !== 1 || window.scrollY !== 0 || e.defaultPrevented) return cancelRefresh();
			const dx = e.touches[0].clientX - refreshStart.clientX;
			const dy = e.touches[0].clientY - refreshStart.clientY;
			if (Math.abs(dx) > 8 && Math.abs(dx) >= Math.abs(dy)) return cancelRefresh();
			showRefresh = dy > 50;
			if (showRefresh && e.cancelable) e.preventDefault();
		};

		const touchendHandler = (e) => {
			const reload = showRefresh && !e.touches.length && window.scrollY === 0;
			cancelRefresh();
			if (reload) location.reload();
		};

		document.addEventListener('touchstart', touchstartHandler);
		document.addEventListener('touchmove', touchmoveHandler, { passive: false });
		document.addEventListener('touchend', touchendHandler);
		document.addEventListener('touchcancel', cancelRefresh);

		if (typeof window !== 'undefined') {
			if (window.applyTheme) {
				window.applyTheme();
			}
		}

		if (window?.electronAPI) {
			const info = await window.electronAPI.send({
				type: 'app:info'
			});

			if (info) {
				isApp.set(true);
				appInfo.set(info);

				const data = await window.electronAPI.send({
					type: 'app:data'
				});

				if (data) {
					appData.set(data);
				}
			}

			// Listen for desktop service lifecycle events (scalable protocol)
			if (window.electronAPI.onEvent) {
				window.electronAPI.onEvent(desktopEventHandler);
			}
		}

		// Listen for messages on the BroadcastChannel
		bc.onmessage = (event) => {
			if (event.data === 'active') {
				isLastActiveTab.set(false); // Another tab became active
			}
		};

		// Set yourself as the last active tab when this tab is focused
		const handlePageHidden = () => {
			pageIsVisible = false;
			pageWasHidden = true;
			clearDisconnectToastTimer();
		};

		const handlePageVisible = () => {
			pageIsVisible = true;
			lastVisibleAt = Date.now();

			isLastActiveTab.set(true); // This tab is now the active tab
			bc.postMessage('active'); // Notify other tabs that this tab is active

			// Check token expiry when the tab becomes active
			checkTokenExpiry();

			if ($socket && !$socket.connected) {
				scheduleDisconnectToast();
			}
		};

		const handleVisibilityChange = () => {
			if (document.visibilityState === 'visible') {
				handlePageVisible();
			} else {
				handlePageHidden();
			}
		};

		// Add event listener for visibility state changes
		document.addEventListener('visibilitychange', handleVisibilityChange);
		window.addEventListener('pagehide', handlePageHidden);
		window.addEventListener('pageshow', handlePageVisible);

		// Call visibility change handler initially to set state on load
		handleVisibilityChange();

		theme.set(localStorage.theme);

		mobile.set(window.innerWidth < BREAKPOINT);

		const onResize = () => {
			if (window.innerWidth < BREAKPOINT) {
				mobile.set(true);
			} else {
				mobile.set(false);
			}
		};
		window.addEventListener('resize', onResize);

		let queueUserId = $user?.id;
		const unsubscribeQueueUser = user.subscribe(async (value) => {
			if (queueUserId !== value?.id) {
				clearFolderStates();
				cachedChats.clear();
				pendingChatRequest.set(null);
				userSettingsRequest = null;
				channelRequestQueues.set({});
				queueUserId = value?.id;
			}
			if (value) {
				$socket?.off('events', chatEventHandler);
				$socket?.off('events:channel', channelEventHandler);

				$socket?.on('events', chatEventHandler);
				$socket?.on('events:channel', channelEventHandler);

				if (!$socket?.active) $socket?.connect();

				// Set up the token expiry check
				if (tokenTimer) {
					clearInterval(tokenTimer);
				}
				tokenTimer = setInterval(checkTokenExpiry, 15000);
			} else {
				clearTimeout(sidebarReconnectTimer);
				$socket?.disconnect();
				$socket?.off('events', chatEventHandler);
				$socket?.off('events:channel', channelEventHandler);
			}
		});

		/** @param {BeforeUnloadEvent} event */
		const beforeUnloadHandler = (event) => {
			if (Object.values($channelRequestQueues).some((queue) => queue.length)) {
				event.preventDefault();
				event.returnValue = '';
			}
		};
		window.addEventListener('beforeunload', beforeUnloadHandler);

		const token = getAccessToken();
		const sessionUserRequest = hasSession() ? getSessionUser(token) : null;
		// The app is drawn once settings are in, so they load beside the config and translations.
		sessionUserRequest
			?.then((sessionUser) => {
				if (
					hasSession() &&
					$page.route.id?.startsWith('/(app)') &&
					['user', 'admin'].includes(sessionUser?.role)
				) {
					// These belong to this user, so setting the user below keeps them.
					queueUserId = sessionUser.id;
					const request = getUserSettings(token);
					request.catch(() => {});
					userSettingsRequest = { token, request };
					if ($page.route.id === '/(app)/c/[id]' && $page.params.id)
						void requestChat($page.params.id);
				}
			})
			.catch(() => {});

		let backendConfig = null;
		try {
			backendConfig = await getBackendConfig(getAccessToken());
			console.log('Backend config:', backendConfig);
		} catch (error) {
			if (error?.authRedirect) {
				// Forward-auth proxy is redirecting to an external login page.
				// Full-page navigation lets the browser follow the redirect natively.
				window.location.href = '/';
				return;
			}
			console.error('Error loading backend config:', error);
		}
		// Initialize i18n even if we didn't get a backend config,
		// so `/error` can show something that's not `undefined`.

		await initI18n(backendConfig?.default_locale, backendConfig?.i18n ?? {});
		if (!localStorage.locale) {
			const languages = await getLanguages();
			const browserLanguages = navigator.languages
				? navigator.languages
				: [navigator.language || navigator.userLanguage];
			const lang = backendConfig?.default_locale
				? backendConfig.default_locale
				: bestMatchingLanguage(languages, browserLanguages, 'en-US');
			await changeLanguage(lang);
		}

		if (backendConfig) {
			// Save Backend Status to Store
			await config.set(backendConfig);
			// LICENSE covers this Open WebUI branding surface, including name, logo,
			// visual, textual, symbolic identifiers, metadata, and surrounding UI.
			// Do not alter, remove, obscure, or replace it except as LICENSE permits:
			// https://docs.openwebui.com/license.
			await WEBUI_NAME.set(backendConfig.name);

			if ($config) {
				stopActivity = watchBrowserActivity($config.features?.browser_session_idle_timeout ?? -1);
				await setupSocket($config.features?.enable_websocket ?? true);

				if (sessionUserRequest) {
					// Get Session User Info
					const sessionUser = await sessionUserRequest.catch((error) => {
						toast.error(`${error}`);
						return null;
					});

					if (sessionUser) {
						await user.set(sessionUser);

						// Keep user timezone in sync on every app load/refresh
						const timezone = getUserTimezone();
						if (timezone) {
							updateUserTimezone(getAccessToken(), timezone);
						}
					} else {
						clearAccessToken(false);
						await user.set(undefined);
					}
				}
			}
		} else {
			// Redirect to /error when Backend Not Detected
			await goto(`/error`);
		}

		await tick();

		document.getElementById('splash-screen')?.remove();
		loaded = true;

		// Auto-show SyncStatsModal when opened with ?sync=true (from community)
		if (
			(window.opener ?? false) &&
			$page.url.searchParams.get('sync') === 'true' &&
			($config?.features?.enable_community_sharing ?? false)
		) {
			showSyncStatsModal = true;
		}

		return () => {
			window.removeEventListener('resize', onResize);
			window.removeEventListener('message', windowMessageEventHandler);
			document.removeEventListener('touchstart', touchstartHandler);
			document.removeEventListener('touchmove', touchmoveHandler);
			document.removeEventListener('touchend', touchendHandler);
			document.removeEventListener('touchcancel', cancelRefresh);
			document.removeEventListener('visibilitychange', handleVisibilityChange);
			window.removeEventListener('pagehide', handlePageHidden);
			window.removeEventListener('pageshow', handlePageVisible);
			window.removeEventListener('beforeunload', beforeUnloadHandler);
			unsubscribeQueueUser();
		};
	});

	$: if (typeof document !== 'undefined') {
		document.documentElement.classList.toggle(
			'high-contrast',
			$settings?.highContrastMode ?? false
		);

		const viewport = document.querySelector('meta[name="viewport"]');
		if (viewport) {
			viewport.content = viewport.content.replace(
				/maximum-scale=[\d.]+/,
				`maximum-scale=${$settings?.highContrastMode ? 5 : 1}`
			);
		}
	}

	$: if (typeof window !== 'undefined')
		setNotificationSoundEnabled($settings?.notificationSound ?? true);

	const unlockNotificationSound = () => {
		if ($settings?.notificationSound ?? true) void unlockNotificationAudio();
	};

	onDestroy(() => {
		clearTimeout(sidebarReconnectTimer);
		clearPyodideRuntime();
		stopSession();
		stopActivity();
		bc.close();
	});
</script>

<svelte:window on:click={unlockNotificationSound} on:keydown={unlockNotificationSound} />

<svelte:head>
	<!-- LICENSE covers this Open WebUI branding surface, including name, logo,
	visual, textual, symbolic identifiers, metadata, and surrounding UI.
	Do not alter, remove, obscure, or replace it except as LICENSE permits:
	https://docs.openwebui.com/license. -->
	<title>{$WEBUI_NAME}</title>
	<link rel="icon" href={$WEBUI_LOGO} />

	<meta name="apple-mobile-web-app-title" content={$WEBUI_NAME} />
	<meta name="description" content={$WEBUI_NAME} />
	<link
		rel="search"
		type="application/opensearchdescription+xml"
		title={$WEBUI_NAME}
		href="/opensearch.xml"
		crossorigin="use-credentials"
	/>
</svelte:head>

<a
	href="#main-content"
	class="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:start-2 focus:z-[9999] focus:rounded-lg focus:bg-base-0 focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-base-900 focus:shadow-lg dark:focus:bg-base-800 dark:focus:text-base-100"
>
	{$i18n.t('Skip to main content')}
</a>

{#if showRefresh}
	<div class=" py-5">
		<Spinner className="size-5" />
	</div>
{/if}

{#if loaded}
	<div class="flex h-dvh w-full overflow-hidden">
		<div class="min-w-0 flex-1">
			{#if mfaManagement}
				<MfaManagement flow={mfaManagement} onClose={() => (mfaManagement = null)} />
			{:else}
				<slot />
			{/if}
		</div>
		<CommentsHost />
		{#if $confirmation?.action === 'key' || $confirmation?.action === 'settings'}
			<Modal
				size="sm"
				className="bg-base-0 dark:bg-base-900 rounded-2xl sm:max-w-[22rem]"
				onRequestClose={() => $confirmation?.finish(false)}
				ariaLabel={$i18n.t('Confirm your identity')}
			>
				<div class="p-4">
					<ConfirmIdentity />
				</div>
			</Modal>
		{/if}
	</div>
{/if}

{#if $config?.features.enable_community_sharing}
	<SyncStatsModal bind:show={showSyncStatsModal} eventData={syncStatsEventData} />
{/if}

<div id="sr-announcer" class="sr-only" aria-live="polite" aria-atomic="true"></div>

<div aria-live="polite">
	<Toaster />
</div>
