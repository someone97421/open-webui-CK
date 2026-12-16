<script lang="ts">
	import { onMount, tick } from 'svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import UserSettingRow from './UserSettingRow.svelte';
	import UserSettingSection from './UserSettingSection.svelte';

	let device = '';
	let shortcut = false;
	let inputs: MediaDeviceInfo[] = [];
	let listFailed = false;
	let storageError = '';
	let testError = '';
	let level: number | 'waiting' | null = null;
	let stream: MediaStream | null = null;
	let context: AudioContext | null = null;
	let frame = 0;
	let captureId = 0;
	let listId = 0;

	function saveLocal(key: 'audioInputDeviceId' | 'audioRightAlt', value: string) {
		try {
			localStorage.setItem(key, value);
			storageError = '';
		} catch {
			storageError = '浏览器无法保存此选项，请检查本地存储权限。';
			if (key === 'audioInputDeviceId') device = '';
			else shortcut = false;
		}
	}

	async function refresh() {
		const id = ++listId;
		try {
			const devices = await navigator.mediaDevices.enumerateDevices();
			if (id !== listId) return;
			inputs = devices.filter((d) => d.kind === 'audioinput' && d.deviceId && d.deviceId !== 'default');
			listFailed = false;
		} catch {
			if (id === listId) listFailed = true;
		}
	}

	function stop() {
		captureId++;
		cancelAnimationFrame(frame);
		stream?.getTracks().forEach((track) => track.stop());
		stream = null;
		void context?.close();
		context = null;
		level = null;
	}

	async function test() {
		const id = ++captureId;
		testError = '';
		level = 'waiting';
		try {
			context = new AudioContext();
			const input = await navigator.mediaDevices.getUserMedia({
				audio: device ? { deviceId: { exact: device } } : true
			});
			// 用户等待授权时可能已经切换设备、离开设置或停止测试。
			if (id !== captureId) {
				input.getTracks().forEach((track) => track.stop());
				return;
			}
			stream = input;
			input.getAudioTracks()[0].onended = () => {
				if (id !== captureId) return;
				stop();
				testError = '麦克风已断开，请重新选择。';
			};
			void refresh();
			const analyser = context.createAnalyser();
			context.createMediaStreamSource(input).connect(analyser);
			await context.resume();
			if (id !== captureId) return;
			const samples = new Float32Array(analyser.fftSize);
			const measure = () => {
				analyser.getFloatTimeDomainData(samples);
				let peak = 0;
				for (const sample of samples) peak = Math.max(peak, Math.abs(sample));
				level = Math.min(1, Math.sqrt(peak));
				frame = requestAnimationFrame(measure);
			};
			measure();
		} catch (error) {
			if (id !== captureId) return;
			stop();
			testError = error instanceof DOMException && error.name === 'NotAllowedError'
				? '请允许访问麦克风后重试。'
				: '无法使用麦克风，请检查设备、浏览器权限和安全连接。';
		}
	}

	onMount(() => {
		try {
			device = localStorage.getItem('audioInputDeviceId') ?? '';
			shortcut = localStorage.getItem('audioRightAlt') === 'true';
		} catch {
			storageError = '无法读取本机设置，已使用默认值。';
		}
		void refresh();
		navigator.mediaDevices?.addEventListener('devicechange', refresh);
		return () => {
			listId++;
			navigator.mediaDevices?.removeEventListener('devicechange', refresh);
			stop();
		};
	});
</script>

<svelte:window on:pagehide={stop} />
<svelte:document on:visibilitychange={() => { if (document.hidden) stop(); }} />

<div id="tab-audio" class="h-full overflow-y-auto scrollbar-hover text-sm">
	<UserSettingSection title="录音" first>
		<UserSettingRow label="麦克风" labelClassName="shrink-0" let:labelId
			description="仅保存在本机。若设备未列出，请先测试并允许麦克风访问。">
			<SettingsSelect id="{labelId}-control" bind:value={device} on:change={async () => {
				stop();
				testError = '';
				await tick();
				saveLocal('audioInputDeviceId', device);
			}}>
				<option value="">跟随系统默认</option>
				{#each inputs as input, index (input.deviceId)}
					<option value={input.deviceId}>{input.label || `麦克风 ${index + 1}`}</option>
				{/each}
				{#if device && !inputs.some((input) => input.deviceId === device)}
					<option value={device} disabled>所选麦克风不可用或未授权</option>
				{/if}
			</SettingsSelect>
		</UserSettingRow>
		{#if listFailed}
			<p role="status" class="text-xs text-amber-700 dark:text-amber-400">无法列出麦克风，请检查设备权限。</p>
		{/if}
		<UserSettingRow label="输入电平" let:labelId>
			<button id="{labelId}-control" type="button" on:click={() => level === null ? test() : stop()}
				class="focus-ring h-7 rounded-lg bg-base-100 px-2.5 text-xs hover:bg-base-200 dark:bg-base-800 dark:hover:bg-base-700">
				{level === null ? '测试麦克风' : '停止测试'}
			</button>
		</UserSettingRow>
		{#if level === 'waiting'}
			<span role="status" class="text-xs text-base-500 dark:text-base-400">等待麦克风…</span>
		{:else}
			<meter aria-label="输入电平" class="h-4 w-full" value={level ?? 0}></meter>
		{/if}
		{#if testError}<p role="alert" class="text-xs text-red-500">{testError}</p>{/if}
		<UserSettingRow label="按住右 Alt 录音" let:labelId
			description="在消息输入框内按住右 Alt 录音，松开预览。仅在本机生效。">
			<Switch ariaLabelledbyId={labelId} bind:state={shortcut}
				on:change={() => saveLocal('audioRightAlt', String(shortcut))} />
		</UserSettingRow>
		{#if storageError}<p role="alert" class="text-xs text-red-500">{storageError}</p>{/if}
	</UserSettingSection>
</div>
