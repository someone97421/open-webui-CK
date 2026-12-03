import type { InlineChip } from '$lib/utils/inlineChips';

const labels = { page: '网页引用', selection: '网页选文', element: '网页元素' };

export function readBrowserReference(value: unknown): InlineChip | undefined {
	if (!value || typeof value !== 'object') return;
	const ref = value as Record<string, unknown>;
	if ((ref.kind !== 'page' && ref.kind !== 'selection' && ref.kind !== 'element') ||
		typeof ref.title !== 'string' || typeof ref.url !== 'string' ||
		typeof ref.preview !== 'string' || typeof ref.text !== 'string' || !ref.text) return;
	return {
		type: `browser.${ref.kind}`, label: labels[ref.kind], title: ref.title || ref.url,
		text: ref.text, preview: ref.preview
	};
}
