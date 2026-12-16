const rate = 16000;

// 使用设备原生采样率打开麦克风，跨音频帧连续取样，避免部分浏览器不支持跨采样率连接。
const processor = `
registerProcessor('voice-pcm', class extends AudioWorkletProcessor {
	position = 0;
	sum = 0;
	count = 0;
	frame = new Float32Array(${rate / 100});
	index = 0;
	process(inputs) {
		const input = inputs[0][0];
		if (!input) return true;
		for (const value of input) {
			this.sum += value;
			this.count++;
			this.position += ${rate};
			if (this.position < sampleRate) continue;
			while (this.position >= sampleRate) {
				this.frame[this.index++] = this.sum / this.count;
				if (this.index === this.frame.length) {
					this.port.postMessage(this.frame);
					this.index = 0;
				}
				this.position -= sampleRate;
			}
			this.sum = this.count = 0;
		}
		return true;
	}
});`;

function waveFile(chunks: ArrayBuffer[], bytes: number) {
	const header = new DataView(new ArrayBuffer(44));
	const text = new TextEncoder();
	const raw = new Uint8Array(header.buffer);
	raw.set(text.encode('RIFF'));
	header.setUint32(4, 36 + bytes, true);
	raw.set(text.encode('WAVEfmt '), 8);
	header.setUint32(16, 16, true);
	header.setUint16(20, 1, true);
	header.setUint16(22, 1, true);
	header.setUint32(24, rate, true);
	header.setUint32(28, rate * 2, true);
	header.setUint16(32, 2, true);
	header.setUint16(34, 16, true);
	raw.set(text.encode('data'), 36);
	header.setUint32(40, bytes, true);
	return new File([raw, ...chunks], `voice-${Date.now()}.wav`, { type: 'audio/wav' });
}

export function voiceSetting(key: 'audioInputDeviceId' | 'audioRightAlt') {
	try {
		return localStorage.getItem(key);
	} catch {
		return null;
	}
}

export function captureVoice(
	progress: (seconds: number, peak: number) => void,
	fail: (error: unknown) => void
) {
	if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
		throw new Error('请使用支持录音的浏览器通过 HTTPS 或 localhost 访问，也可直接选择音频文件');
	}
	const deviceId = voiceSetting('audioInputDeviceId');
	const context = new AudioContext();
	const chunks: ArrayBuffer[] = [];
	let stream: MediaStream | undefined;
	let source: MediaStreamAudioSourceNode | undefined;
	let node: AudioWorkletNode | undefined;
	let closed = false;
	let bytes = 0;
	let peak = 0;

	function close() {
		if (closed) return;
		closed = true;
		stream?.getTracks().forEach((track) => track.stop());
		source?.disconnect();
		node?.disconnect();
		node?.port.close();
		void context.close();
	}

	function interrupt(error: unknown) {
		if (closed) return;
		close();
		fail(error);
	}

	async function loadProcessor() {
		const url = URL.createObjectURL(new Blob([processor], { type: 'text/javascript' }));
		try {
			await context.audioWorklet.addModule(url);
		} finally {
			URL.revokeObjectURL(url);
		}
	}

	async function start() {
		// iOS 需要在点击手势内唤醒音频上下文，不能等授权完成。
		await Promise.all([
			context.resume(),
			loadProcessor(),
			navigator.mediaDevices.getUserMedia({
				audio: { channelCount: 1, ...(deviceId && { deviceId: { exact: deviceId } }) }
			}).then((input) => {
				if (closed) return input.getTracks().forEach((track) => track.stop());
				stream = input;
				input.getAudioTracks()[0].onended = () => interrupt(new Error('麦克风已断开'));
			})
		]);
		if (closed || !stream) return;
		source = context.createMediaStreamSource(stream);
		node = new AudioWorkletNode(context, 'voice-pcm', { channelCount: 1, channelCountMode: 'explicit' });
		node.onprocessorerror = () => interrupt(new Error('录音处理已中断'));
		node.port.onmessage = ({ data }: MessageEvent<Float32Array>) => {
			if (closed) return;
			const chunk = new ArrayBuffer(data.length * 2);
			const pcm = new DataView(chunk);
			for (let i = 0; i < data.length; i++) {
				const value = Math.max(-1, Math.min(1, data[i]));
				peak = Math.max(peak, Math.abs(value));
				pcm.setInt16(2 * i, Math.round(value * (value < 0 ? 32768 : 32767)), true);
			}
			chunks.push(chunk);
			bytes += chunk.byteLength;
			if (chunks.length === 1 || chunks.length % 8 === 0) {
				progress(bytes / (rate * 2), peak);
				peak = 0;
			}
		};
		source.connect(node);
		node.connect(context.destination);
	}

	void start().catch(interrupt);
	return {
		close,
		finish() {
			close();
			return bytes ? waveFile(chunks, bytes) : null;
		}
	};
}
