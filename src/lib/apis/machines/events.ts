import type { ListeningPort, MachineTarget } from './index';
import { openMachineSocket } from './socket';

export function coalesceFileRefresh(refresh: (signal: AbortSignal) => Promise<void>) {
	const controller = new AbortController();
	let timer: ReturnType<typeof setTimeout> | undefined;
	let pending = false;
	let running = false;
	const schedule = () => {
		if (controller.signal.aborted || !pending || running || timer !== undefined) return;
		timer = setTimeout(async () => {
			timer = undefined;
			if (controller.signal.aborted) return;
			pending = false;
			running = true;
			try {
				await refresh(controller.signal);
			} catch (error) {
				if (!controller.signal.aborted) console.error('Terminal file refresh failed:', error);
			} finally {
				running = false;
				schedule();
			}
		}, 100);
	};
	return {
		request: () => {
			pending = true;
			schedule();
		},
		stop: () => {
			controller.abort();
			clearTimeout(timer);
		}
	};
}

function watchMachineEvents(
	target: MachineTarget,
	subscription: { path?: string; ports?: boolean },
	onMessage: (message: any) => void,
	onError: (message: string) => void
) {
	let stopped = false;
	let socket: WebSocket;
	let retry: ReturnType<typeof setTimeout>;
	let retryDelay = 1000;
	const connect = () => {
		socket = openMachineSocket(target, '/events', (socket) => {
			socket.send(JSON.stringify({ type: 'subscribe', ...subscription }));
		});
		socket.onmessage = (event) => {
			if (stopped) return;
			try {
				const message = JSON.parse(event.data);
				retryDelay = 1000;
				onError('');
				onMessage(message);
			} catch {
				/* Ignore invalid event frames. */
			}
		};
		socket.onclose = (event) => {
			if (stopped) return;
			onError('Live updates unavailable');
			if (event.code >= 4000 && event.code < 5000) return;
			retry = setTimeout(connect, retryDelay);
			retryDelay = Math.min(retryDelay * 2, 30000);
		};
	};
	connect();
	return () => {
		stopped = true;
		clearTimeout(retry);
		socket.onopen = socket.onmessage = socket.onclose = null;
		socket.close();
	};
}

export function watchMachineFiles(
	target: MachineTarget,
	directory: string,
	onChange: () => void,
	onError: (message: string) => void
) {
	return watchMachineEvents(
		target,
		{ path: directory },
		(message) => {
			if (message.type === 'fs:ready' || message.type === 'fs:change') onChange();
		},
		onError
	);
}

export function watchMachinePorts(
	target: MachineTarget,
	onPorts: (ports: ListeningPort[]) => void,
	onError: (message: string) => void
) {
	return watchMachineEvents(
		target,
		{ ports: true },
		(message) => {
			if (message.type === 'ports:change') onPorts(message.ports);
		},
		onError
	);
}
