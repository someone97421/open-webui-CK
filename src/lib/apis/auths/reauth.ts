import { get, writable } from 'svelte/store';
import { WEBUI_API_BASE_URL } from '$lib/constants';
import { getAccessToken } from '$lib/stores/session';

type Confirmation = {
	action: 'key' | 'settings';
	finish: (confirmed: boolean) => void;
};

export const confirmation = writable<Confirmation | null>(null);

// 仅在服务端明确要求重新确认身份时，重发尚未执行的操作。
export async function confirmedPost(
	path: string,
	action: Confirmation['action'],
	body?: object,
	token = getAccessToken()
) {
	const payload = JSON.stringify(body);
	const send = () =>
		fetch(`${WEBUI_API_BASE_URL}${path}`, {
			method: 'POST',
			credentials: 'same-origin',
			headers: {
				...(payload && { 'Content-Type': 'application/json' }),
				...(token && { Authorization: `Bearer ${token}` })
			},
			body: payload
		});
	const response = await send();
	if (response.status !== 403) return response;
	const error = await response.clone().json().catch(() => null);
	if (error?.detail !== 'reauthentication_required') return response;
	if (get(confirmation)) throw new Error('Another confirmation is in progress.');
	const verified = await new Promise<boolean>((resolve) => {
		confirmation.set({
			action,
			finish: (confirmed) => {
				confirmation.set(null);
				resolve(confirmed);
			}
		});
	});
	if (!verified) throw new DOMException('Confirmation cancelled.', 'AbortError');
	token = getAccessToken() || token;
	return send();
}
