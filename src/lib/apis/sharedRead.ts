// 仅共享进行中的读取；各调用方独立取消，最后一个离开时才中止网络请求。
export const sharedRead = <T>() => {
	const pending = new Map<string, { promise: Promise<T>; controller: AbortController; readers: number }>();
	return async (key: string, load: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal) => {
		signal?.throwIfAborted();
		let entry = pending.get(key);
		if (!entry) {
			const controller = new AbortController();
			const promise = load(controller.signal).finally(() => {
				if (pending.get(key)?.controller === controller) pending.delete(key);
			});
			entry = { promise, controller, readers: 0 };
			pending.set(key, entry);
		}
		entry.readers++;
		let abort: () => void;
		try {
			if (!signal) return await entry.promise;
			return await Promise.race([entry.promise, new Promise<never>((_, reject) => {
				abort = () => reject(signal.reason);
				signal.addEventListener('abort', abort, { once: true });
			})]);
		} finally {
			signal?.removeEventListener('abort', abort!);
			if (--entry.readers === 0 && pending.get(key) === entry) {
				pending.delete(key);
				entry.controller.abort();
			}
		}
	};
};
