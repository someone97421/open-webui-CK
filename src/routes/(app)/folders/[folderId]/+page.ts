import { redirect } from '@sveltejs/kit';
import { getRecentProjectChatId } from '$lib/apis/chats';
import { loadFolderDetails } from '$lib/stores/folderStates';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ params, url }) => {
	if (!localStorage.token)
		redirect(303, `/auth?redirect=${encodeURIComponent(url.pathname + url.search)}`);

	if (url.searchParams.get('resume') === '1') {
		const chatId = await getRecentProjectChatId(localStorage.token, params.folderId).catch((error) => {
			console.warn('读取项目最近会话失败', error);
			return null;
		});
		redirect(303, chatId ? `/c/${chatId}` : url.pathname);
	}

	try {
		// The chat shows the folder at once and refreshes it.
		return { folder: await loadFolderDetails(localStorage.token, params.folderId) };
	} catch (error) {
		redirect(303, `/?error=${encodeURIComponent(String(error))}`);
	}
};
