import { describe, expect, it } from 'vitest';
import { sharedRead } from './sharedRead';

describe('共享技能与工作区读取', () => {
	it('只合并同一范围内尚未完成的请求', async () => {
		const read = sharedRead<number>();
		let count = 0;
		const load = async () => ++count;
		expect(await Promise.all([read('A', load), read('A', load), read('B', load)])).toEqual([1, 1, 2]);
		expect(await read('A', load)).toBe(3);
	});

	it('一方取消不影响其他调用方，全部取消后可重新读取', async () => {
		const read = sharedRead<number>();
		const a = new AbortController();
		const b = new AbortController();
		let aborted = false;
		const load = (signal: AbortSignal) => new Promise<number>((_, reject) => {
			signal.onabort = () => {
				aborted = true;
				reject(signal.reason);
			};
		});
		const first = read('A', load, a.signal);
		const second = read('A', load, b.signal);
		a.abort();
		await expect(first).rejects.toBe(a.signal.reason);
		expect(aborted).toBe(false);
		b.abort();
		await expect(second).rejects.toBe(b.signal.reason);
		expect(aborted).toBe(true);
		expect(await read('A', async () => 1)).toBe(1);
	});
});
