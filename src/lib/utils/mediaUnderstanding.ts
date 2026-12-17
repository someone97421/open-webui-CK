import type { Readable } from 'svelte/store';
import { WEBUI_API_BASE_URL } from '$lib/constants';
import { machineIdOf } from '$lib/utils/machines';

import type { MediaKind } from './audioEnhancement';
import { isInlineMedia } from './mediaAttachments';

type Understanding = {
	user_message_id: string;
	file_key: string;
	text: string;
};

type UnderstandingMeta = {
	audio_understanding?: (Understanding & { audio_id: string })[];
	video_understanding?: (Understanding & { video_id: string })[];
};

export const mediaUnderstandingContext = Symbol('mediaUnderstanding');
export type MediaUnderstandingStore = Readable<ReturnType<typeof branchMedia>>;

export function branchMedia(
	chatId: string,
	messages: { role: string; meta?: UnderstandingMeta }[]
) {
	type Result = { kind: MediaKind; text: string };
	const results = new Map<string, Map<string, Result>>();
	for (const { role, meta } of messages) {
		if (role !== 'assistant' || !meta) continue;
		for (const kind of ['audio', 'video'] as const) {
			const entries = meta[`${kind}_understanding` as const];
			if (!Array.isArray(entries)) continue;
			for (const entry of entries) {
				if (typeof entry?.text !== 'string' || !entry.text.trim()) continue;
				const files = results.get(entry.user_message_id) ?? new Map<string, Result>();
				files.set(entry.file_key, { kind, text: entry.text });
				results.set(entry.user_message_id, files);
			}
		}
	}
	return {
		chatId,
		lookup(messageId: string, file: any) {
			const key = file.itemId || (file.type === 'filesystem' ? file.path || file.id : file.id || file.url);
			return results.get(messageId)?.get(String(key));
		}
	};
}

export function originalMediaUrl(file: any, chatId: string) {
	if (file.type === 'filesystem') {
		const machineId = machineIdOf(file);
		const path = file.path || file.id || file.url;
		if (!machineId || !path || !chatId || file.handoff_error) return null;
		if (file.session_id && file.session_id !== chatId) return null;
		return `${WEBUI_API_BASE_URL}/machines/${encodeURIComponent(machineId)}/chats/${encodeURIComponent(chatId)}/files/view?path=${encodeURIComponent(path)}`;
	}
	const url = file.url || '';
	if (isInlineMedia(url) || /^blob:/i.test(url)) return url;
	if (!file.id && /^(https?:\/\/|\/)/i.test(url)) return url;
	const id = file.id || url;
	return id ? `${WEBUI_API_BASE_URL}/files/${encodeURIComponent(id)}/content` : null;
}
