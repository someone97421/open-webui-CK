import { get } from 'svelte/store';
import { WEBUI_API_BASE_URL } from '$lib/constants';
import { socket } from '$lib/stores';

export const uploadFile = async (
	token: string,
	file: File,
	metadata?: object | null,
	process?: boolean | null,
	stream: boolean = true,
	onUploaded?: (uploadedFile: { id: string }) => void
) => {
	const data = new FormData();
	data.append('file', file);
	if (metadata) {
		data.append('metadata', JSON.stringify(metadata));
	}

	const searchParams = new URLSearchParams();
	if (process !== undefined && process !== null) {
		searchParams.append('process', String(process));
	}

	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/?${searchParams.toString()}`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		},
		body: data
	})
		.then(async (res) => {
			if (!res.ok)
				throw await res.json().catch(() => ({ detail: `Unable to upload file (${res.status})` }));
			return res.json();
		})
		.catch((err) => {
			error = err.detail || err.message;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	if (res) {
		onUploaded?.(res);
	}

	if (stream && res?.data?.status && !['completed', 'failed'].includes(res.data.status)) {
		const connection = get(socket);
		type FileStatus = { status: string; error?: string };
		res.data = await new Promise<FileStatus>((resolve, reject) => {
			let timer: ReturnType<typeof setTimeout>;
			let settled = false;
			const cleanup = () => {
				settled = true;
				clearTimeout(timer);
				connection?.off('file:status', onStatus);
			};
			const finish = (data: FileStatus) => {
				if (data.status !== 'completed' && data.status !== 'failed') return;
				cleanup();
				resolve(data);
			};
			const onStatus = (event: FileStatus & { file_id: string }) => {
				if (event.file_id === res.id) finish({ status: event.status, error: event.error });
			};
			const checkStatus = async () => {
				try {
					const data = await getFileProcessStatus(token, res.id);
					if (settled) return;
					if (data) finish(data);
					// 有实时连接时只低频核对漏掉的事件，断线时依靠状态接口。
					if (!settled) timer = setTimeout(checkStatus, connection?.connected ? 10000 : 1000);
				} catch (err) {
					cleanup();
					reject(err);
				}
			};
			connection?.on('file:status', onStatus);
			void checkStatus();
		});
	}
	if (stream && res?.data?.status) {
		if (res.data.status === 'failed' || res.data.error) {
			res.error = res.data.error || 'Failed to process file.';
		}
	}

	return res;
};

/** Null when the server could not be reached or could not answer, so the status is unknown. */
export const getFileProcessStatus = async (token: string, id: string) => {
	let error = null;
	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${id}/process/status`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	})
		.then(async (res) => {
			if (res.status >= 500) return null;
			if (!res.ok)
				throw await res
					.json()
					.catch(() => ({ detail: `Unable to get file status (${res.status})` }));
			return res.json();
		})
		.catch((err) => {
			error = err.detail ?? err.message ?? err;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const uploadDir = async (token: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/upload/dir`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const getFiles = async (token: string = '', content: boolean = false) => {
	let error = null;

	const searchParams = new URLSearchParams();
	searchParams.append('content', String(content));

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/?${searchParams.toString()}`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.then((json) => {
			return json;
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

const searchFilesByPath = async (
	path: string,
	token: string,
	filename: string,
	skip: number,
	limit: number,
	content: boolean
) => {
	const searchParams = new URLSearchParams({
		filename,
		skip: String(skip),
		limit: String(limit),
		content: String(content)
	});
	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${path}?${searchParams}`, {
		headers: { Accept: 'application/json', ...(token && { authorization: `Bearer ${token}` }) }
	});
	if (!res.ok) {
		const error = await res.json();
		throw error.detail ?? error;
	}
	return res.json();
};

export const searchFiles = (
	token: string,
	filename: string = '*',
	skip: number = 0,
	limit: number = 50,
	content: boolean = false
) => searchFilesByPath('search', token, filename, skip, limit, content);

export const searchUserFiles = (
	token: string,
	filename: string = '*',
	skip: number = 0,
	limit: number = 50,
	content: boolean = false
) => searchFilesByPath('user/search', token, filename, skip, limit, content);

const getFileCountByPath = async (path: string, token: string) => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${path}`, {
		headers: { Accept: 'application/json', ...(token && { authorization: `Bearer ${token}` }) }
	});
	if (!res.ok) throw await res.json();
	return res.json();
};

export const getFileCount = (token: string = '') => getFileCountByPath('count', token);
export const getUserFileCount = (token: string = '') => getFileCountByPath('user/count', token);

export const getFileById = async (token: string, id: string) => {
	if (!id || id === '.' || id === '..') throw 'Not found';
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${encodeURIComponent(id)}`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.then((json) => {
			return json;
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export type FileMetaResult =
	| { ok: true; data: any }
	| { ok: false; status: number; notFound: boolean };

export const getFileResultById = async (token: string, id: string): Promise<FileMetaResult> => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${id}`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	}).catch(() => null);

	if (!res) return { ok: false, status: 0, notFound: false };
	if (!res.ok) return { ok: false, status: res.status, notFound: res.status === 404 };

	const data = await res.json().catch(() => null);
	if (!data) return { ok: false, status: res.status, notFound: false };
	return { ok: true, data };
};

export const updateFileDataContentById = async (token: string, id: string, content: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${id}/data/content/update`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		},
		body: JSON.stringify({
			content: content
		})
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.then((json) => {
			return json;
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const getFileContentById = async (id: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${id}/content`, {
		method: 'GET',
		headers: {
			Accept: 'application/json'
		},
		credentials: 'include'
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return await res.arrayBuffer();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);

			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export type FileContentResult =
	| { ok: true; data: ArrayBuffer; contentType: string }
	| { ok: false; status: number; notFound: boolean };

export const getFileContentResultById = async (id: string): Promise<FileContentResult> => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${id}/content`, {
		method: 'GET',
		headers: {
			Accept: 'application/json'
		},
		credentials: 'include'
	}).catch(() => null);

	if (!res) return { ok: false, status: 0, notFound: false };
	if (!res.ok) return { ok: false, status: res.status, notFound: res.status === 404 };

	const data = await res.arrayBuffer().catch(() => null);
	if (!data) return { ok: false, status: res.status, notFound: false };
	return { ok: true, data, contentType: res.headers.get('content-type') ?? '' };
};

export const renameFileById = async (token: string, id: string, filename: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${id}/rename`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		},
		body: JSON.stringify({ filename })
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const deleteFileById = async (token: string, id: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/${id}`, {
		method: 'DELETE',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.then((json) => {
			return json;
		})
		.catch((err) => {
			error = err.detail ?? err;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const deleteAllFiles = async (token: string) => {
	let error = null;

	const res = await fetch(`${WEBUI_API_BASE_URL}/files/all`, {
		method: 'DELETE',
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			...(token && { authorization: `Bearer ${token}` })
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.then((json) => {
			return json;
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export class FileContentError extends Error {
	constructor(
		message: string,
		public status: number
	) {
		super(message);
	}
}

export const getFileBlobById = async (
	token: string,
	id: string,
	{
		signal,
		attachment = false,
		filename
	}: { signal?: AbortSignal; attachment?: boolean; filename?: string } = {}
): Promise<Blob> => {
	const suffix = filename ? `/${encodeURIComponent(filename)}` : `?attachment=${attachment}`;
	const response = await fetch(
		`${WEBUI_API_BASE_URL}/files/${encodeURIComponent(id)}/content${suffix}`,
		{
			headers: { ...(token && { authorization: `Bearer ${token}` }) },
			signal
		}
	);
	if (!response.ok) {
		const error = await response.json().catch(() => null);
		throw new FileContentError(
			error?.detail || `Unable to load file (${response.status})`,
			response.status
		);
	}
	return response.blob();
};

export const getFileIndexedText = async (
	token: string,
	id: string,
	signal?: AbortSignal
): Promise<string> => {
	const response = await fetch(
		`${WEBUI_API_BASE_URL}/files/${encodeURIComponent(id)}/data/content`,
		{
			headers: { ...(token && { authorization: `Bearer ${token}` }) },
			signal
		}
	);
	if (!response.ok) {
		const error = await response.json().catch(() => null);
		throw new Error(error?.detail || 'Unable to load indexed text');
	}
	return (await response.json()).content ?? '';
};
