import type { FilesystemFile } from '$lib/apis/machines';
import { WEBUI_API_BASE_URL } from '$lib/constants';
import { isRasterImageContentType } from '$lib/utils';
import { isSavedChatId } from '$lib/utils/chatId';
import { machineIdOf } from '$lib/utils/machines';

type Attachment = Partial<Omit<FilesystemFile, 'type'>> & {
	type: string;
	content_type?: string;
	handoff_error?: string;
};

export function chatAttachmentImageUrl(file: Attachment, chatId: string): string | null {
	if (file.type !== 'image' && !isRasterImageContentType(file.content_type)) return null;

	if (file.type === 'filesystem') {
		if (!isSavedChatId(chatId) || (file.session_id && file.session_id !== chatId)) return null;
		if (file.handoff_error || ['pending', 'uploading', 'error'].includes(file.status ?? '')) return null;
		const machineId = machineIdOf(file);
		const path = file.path || file.url || file.id;
		if (!machineId || !path) return null;
		return `${WEBUI_API_BASE_URL}/machines/${encodeURIComponent(machineId)}/chats/${encodeURIComponent(chatId)}/files/view?path=${encodeURIComponent(path)}`;
	}

	if (!file.url) return null;
	return file.url.startsWith('data') || file.url.startsWith('http')
		? file.url
		: `${WEBUI_API_BASE_URL}/files/${file.url}${file.content_type ? '/content' : ''}`;
}
