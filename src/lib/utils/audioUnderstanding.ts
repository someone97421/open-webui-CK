import type { Readable } from 'svelte/store';
import { WEBUI_API_BASE_URL } from '$lib/constants';
import { machineIdOf } from '$lib/utils/machines';

type AudioUnderstanding = {
	user_message_id: string;
	file_key: string;
	audio_id: string;
	text: string;
};

export const audioUnderstandingContext = Symbol('audioUnderstanding');
export type AudioUnderstandingStore = Readable<ReturnType<typeof branchAudio>>;

export function branchAudio(
	chatId: string,
	messages: { role: string; meta?: { audio_understanding?: AudioUnderstanding[] } }[]
) {
	const results = new Map<string, Map<string, string>>();
	for (const message of messages) {
		const entries = message.meta?.audio_understanding;
		if (message.role !== 'assistant' || !Array.isArray(entries)) continue;
		for (const entry of entries) {
			if (typeof entry?.text !== 'string' || !entry.text.trim()) continue;
			const files = results.get(entry.user_message_id) ?? new Map<string, string>();
			files.set(entry.file_key, entry.text);
			results.set(entry.user_message_id, files);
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

export function originalAudioUrl(file: any, chatId: string) {
	if (file.type === 'filesystem') {
		const machineId = machineIdOf(file);
		const path = file.path || file.id || file.url;
		if (!machineId || !path || !chatId || file.handoff_error) return null;
		if (file.session_id && file.session_id !== chatId) return null;
		return `${WEBUI_API_BASE_URL}/machines/${encodeURIComponent(machineId)}/chats/${encodeURIComponent(chatId)}/files/view?path=${encodeURIComponent(path)}`;
	}
	const url = file.url || '';
	if (/^(data:audio\/|blob:)/i.test(url)) return url;
	if (!file.id && /^(https?:\/\/|\/)/i.test(url)) return url;
	const id = file.id || url;
	return id ? `${WEBUI_API_BASE_URL}/files/${encodeURIComponent(id)}/content` : null;
}
