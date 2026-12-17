const mediaTypes = new Map(Object.entries({
	mp3: 'audio/mpeg', wav: 'audio/wav', wave: 'audio/wav',
	m4a: 'audio/mp4', m4b: 'audio/mp4', aac: 'audio/aac', flac: 'audio/flac',
	oga: 'audio/ogg', ogg: 'audio/ogg', opus: 'audio/opus', weba: 'audio/webm',
	aif: 'audio/aiff', aiff: 'audio/aiff', amr: 'audio/amr', wma: 'audio/x-ms-wma',
	mp4: 'video/mp4', m4v: 'video/mp4', webm: 'video/webm', mov: 'video/quicktime',
	avi: 'video/x-msvideo', mkv: 'video/x-matroska', ogv: 'video/ogg',
	mpeg: 'video/mpeg', mpg: 'video/mpeg', wmv: 'video/x-ms-wmv', '3gp': 'video/3gpp'
}));

export function mediaContentType({ type = '', name = '' }: { type?: string; name?: string }) {
	const mime = type.split(';')[0].trim().toLowerCase();
	if (/^(audio|video)\//.test(mime)) return mime;
	return mediaTypes.get(name.match(/\.([^.]+)$/)?.[1].toLowerCase() ?? '') ?? '';
}

export const isInlineMedia = (url?: string) => /^data:(audio|video)\//i.test(url ?? '');
