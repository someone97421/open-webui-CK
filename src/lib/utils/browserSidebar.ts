import { hasSession, sessionGeneration } from '$lib/stores/session';
import { get, writable } from 'svelte/store';
import { WEBUI_API_BASE_URL } from '$lib/constants';
import { parseInlineChip, type InlineChip } from '$lib/utils/inlineChips';

const extensionOrigin = /^chrome-extension:\/\/[a-p]{32}$/;
const identifier = /^[a-zA-Z0-9_-]{16,128}$/;

type BrowserBinding = {
	bindingId: string; socketToken: string; pairCode: string; userId: string; relayPort: number;
	replacesBindingId?: string;
};
type BrowserTab = { tabId: number; title: string; url: string; kind: 'page'; chip: InlineChip };
type Composer = { key: string; focus: () => void; insert: (chip: InlineChip) => boolean };

type SidebarState = {
	active: boolean;
	bindingId: string;
	tabId?: number;
	tabs: BrowserTab[];
};
const emptyState: SidebarState = {
	active: false, bindingId: '', tabs: []
};
export const browserSidebar = writable<SidebarState>(emptyState);
let parentOrigin = '';
let deviceId = '';
let userId = '';
let binding: BrowserBinding | undefined;
let controller: AbortController | undefined;
let bindingGeneration = -1;
let pendingBindingRefresh: string | undefined;
let composer: Composer | undefined;

function post(type: string, fields: Record<string, unknown> = {}) {
	if (parentOrigin) window.parent.postMessage({ type: `openwebui:${type}`, ...fields }, parentOrigin);
}

function status() {
	post('remote-status', {
		authenticated: !!userId,
		online: true,
		canCompose: !!composer,
		userId,
		draftKey: composer?.key,
		capabilities: { inlineChips: 1 }
	});
}

function clearBinding() {
	controller?.abort();
	controller = undefined;
	binding = undefined;
	bindingGeneration = -1;
	pendingBindingRefresh = undefined;
	browserSidebar.set({ ...emptyState, active: !!parentOrigin && !!deviceId });
}

async function bind({ renew = false, expectedBindingId }: { renew?: boolean; expectedBindingId?: string } = {}) {
	if (!userId || !deviceId || (binding && !renew && !expectedBindingId)) return;
	if (controller) {
		if (expectedBindingId) pendingBindingRefresh = expectedBindingId;
		return;
	}
	const generation = sessionGeneration();
	if (!hasSession()) return;
	const expectedUser = userId;
	const previous = renew ? binding : undefined;
	const request = new AbortController();
	controller = request;
	try {
		if (previous) {
			const retired = await fetch(`${WEBUI_API_BASE_URL}/browser/bind/${encodeURIComponent(previous.bindingId)}`, {
				method: 'DELETE', credentials: 'omit', signal: request.signal, headers: { Authorization: `Bearer ${previous.socketToken}` }
			});
			if (!retired.ok) throw new Error('browse_bind_failed');
		}
		const response = await fetch(`${WEBUI_API_BASE_URL}/browser/bind`, {
			method: 'POST', signal: request.signal,
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ deviceId })
		});
		if (!response.ok) {
			const detail = (await response.json().catch(() => null))?.detail;
			throw new Error(response.status === 401 ? 'browse_session_invalid' : response.status === 429 ? 'browse_limit' :
				typeof detail === 'string' ? detail : 'browse_bind_failed');
		}
		const result: BrowserBinding = await response.json();
		if (result.userId !== expectedUser || !identifier.test(result.bindingId) ||
			!identifier.test(result.socketToken) || typeof result.pairCode !== 'string' ||
			!Number.isInteger(result.relayPort) || result.relayPort < 1 || result.relayPort > 65535) {
			throw new Error('browse_invalid_binding');
		}
		if (request.signal.aborted || userId !== expectedUser || sessionGeneration() !== generation) return;
		if (expectedBindingId && result.bindingId !== expectedBindingId) return;
		if (binding && binding.bindingId !== result.bindingId) {
			browserSidebar.set({ ...emptyState, active: true });
		}
		binding = { ...result, ...(previous && previous.bindingId !== result.bindingId ? { replacesBindingId: previous.bindingId } : {}) };
		bindingGeneration = generation;
		post('browser-binding', binding);
	} catch (error) {
		if (request.signal.aborted || expectedBindingId) return;
		post('browser-binding', { userId: expectedUser, error: error instanceof Error ? error.message : 'browse_bind_failed' });
	} finally {
		if (controller === request) {
			controller = undefined;
			const refresh = pendingBindingRefresh;
			pendingBindingRefresh = undefined;
			if (refresh && refresh !== binding?.bindingId) void bind({ expectedBindingId: refresh });
		}
	}
}

function parseBrowserTab(value: unknown): BrowserTab | undefined {
	if (!value || typeof value !== 'object') return;
	const tab = value as Record<string, unknown>;
	if (tab.kind !== 'page' || typeof tab.tabId !== 'number' || !Number.isSafeInteger(tab.tabId) ||
		typeof tab.title !== 'string' || typeof tab.url !== 'string') return;
	const chip = parseInlineChip(tab.chip);
	if (!chip) return;
	return { tabId: tab.tabId, title: tab.title, url: tab.url, kind: 'page', chip };
}

export function insertBrowserTab(tab: BrowserTab) {
	composer?.insert(tab.chip);
}

function receive(event: MessageEvent) {
	if (event.source !== window.parent || event.origin !== parentOrigin || !event.data) return;
	const data = event.data;
	if (data.type === 'openwebui:status-request' && typeof data.deviceId === 'string' && identifier.test(data.deviceId)) {
		if (deviceId && deviceId !== data.deviceId) return;
		const firstHandshake = !deviceId;
		deviceId = data.deviceId;
		if (firstHandshake) browserSidebar.set({ ...emptyState, active: true });
		if (binding && sessionGeneration() !== bindingGeneration) clearBinding();
		status();
		const expectedBindingId = typeof data.expectedBindingId === 'string' && identifier.test(data.expectedBindingId)
			? data.expectedBindingId : undefined;
		if (data.renew === true && data.renewBindingId === binding?.bindingId) void bind({ renew: true });
		else if (expectedBindingId && binding?.bindingId !== expectedBindingId) void bind({ expectedBindingId });
		else if (binding) post('browser-binding', binding);
		else void bind();
	} else if (data.type === 'openwebui:browse-status' && userId) {
		const connected = !!binding && data.bindingId === binding.bindingId;
		const tabId = data.browserContext?.relayTabId ?? data.browserContext?.tabId;
		browserSidebar.update((value) => ({
			...value, bindingId: connected ? binding!.bindingId : '',
			tabId: connected && data.borrowed === true && Number.isSafeInteger(tabId) ? tabId : undefined,
			tabs: connected ? value.tabs : []
		}));
	} else if (data.type === 'openwebui:browser-tabs' && binding && data.bindingId === binding.bindingId) {
		const tabs = data.active && Array.isArray(data.tabs)
			? data.tabs.slice(0, 150).flatMap((value: unknown) => {
				const tab = parseBrowserTab(value);
				return tab ? [tab] : [];
			})
			: [];
		browserSidebar.update((value) => ({ ...value, tabs }));
	} else if (data.type === 'openwebui:request' && typeof data.requestId === 'string') {
		const target = composer;
		const valid = !!target && !!userId && !!binding && data.bindingId === binding.bindingId &&
			get(browserSidebar).bindingId === binding.bindingId && (!data.draftKey || data.draftKey === target.key);
		let ok = false;
		let error = '当前对话输入框不可用。';
		if (valid && data.method === 'composer.insertChip') {
			const chip = parseInlineChip(data.chip);
			if (chip) ok = target.insert(chip);
			else error = '无效的引用内容。';
		} else if (valid && data.method === 'browser.focusComposer') {
			target.focus();
			ok = true;
		}
		post('response', {
			requestId: data.requestId, ok,
			...(ok ? { result: { inserted: true, clientId: data.requestId, draftKey: target?.key } } : { error })
		});
	}
}

export function mountBrowserSidebar() {
	if (window.parent === window) return;
	const query = new URLSearchParams(location.search);
	const origin = (query.get('browse') === '1' ? query.get('parentOrigin') : null)
		?? sessionStorage.getItem('openwebui:browse-parent');
	if (!origin || !extensionOrigin.test(origin)) return;
	parentOrigin = origin;
	sessionStorage.setItem('openwebui:browse-parent', origin);
	window.addEventListener('message', receive);
	status();
	return () => {
		window.removeEventListener('message', receive);
		parentOrigin = '';
		clearBinding();
		deviceId = '';
		userId = '';
		composer = undefined;
	};
}

export function setBrowserSidebarUser(id: string) {
	if (userId === id && (!binding || sessionGeneration() === bindingGeneration)) return;
	clearBinding();
	userId = id;
	status();
	void bind();
}

export function registerBrowserComposer(target: Composer) {
	composer = target;
	status();
	return () => {
		if (composer !== target) return;
		composer = undefined;
		status();
	};
}

export function browserRequestContext() {
	const state = get(browserSidebar);
	return state.bindingId && state.tabId !== undefined
		? { browser_binding_id: state.bindingId, browser_tab_id: state.tabId }
		: {};
}
