import type { InlineChip } from '$lib/utils/inlineChips';

const buttonFocus = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-current';

export function createInlineChipView(chip: InlineChip, onRemove?: () => void) {
	const dom = document.createElement('span');
	dom.contentEditable = 'false';
	dom.dataset.inlineChip = chip.type;
	dom.className = 'not-prose inline-flex max-w-full items-center gap-0.5 align-middle rounded-md border border-gray-200 bg-gray-50 text-xs text-gray-900 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100';
	const title = chip.title ? `${chip.label} · ${chip.title}` : chip.label;
	const preview = document.createElement('button');
	preview.type = 'button';
	preview.className = `min-w-0 max-w-72 truncate rounded-md px-2 py-1 text-start hover:bg-gray-200 dark:hover:bg-gray-700 ${buttonFocus}`;
	preview.textContent = title;
	preview.title = title;
	preview.setAttribute('aria-haspopup', 'dialog');
	dom.append(preview);

	if (onRemove) {
		const remove = document.createElement('button');
		remove.type = 'button';
		remove.className = `shrink-0 rounded-md px-1.5 py-1 hover:bg-gray-200 dark:hover:bg-gray-700 ${buttonFocus}`;
		remove.textContent = '×';
		remove.title = `移除${chip.label}`;
		remove.setAttribute('aria-label', `移除${title}`);
		remove.onclick = onRemove;
		dom.append(remove);
	}

	let dialog: HTMLDialogElement | undefined;
	preview.onclick = () => {
		if (dialog?.open) return;
		const panel = document.createElement('dialog');
		dialog = panel;
		panel.className = 'm-auto max-h-[80vh] w-[calc(100%-2rem)] max-w-lg overflow-auto rounded-xl bg-white p-4 text-gray-900 shadow-xl backdrop:bg-black/40 dark:bg-gray-900 dark:text-gray-100';
		panel.setAttribute('aria-label', `${title}预览`);
		const header = document.createElement('div');
		header.className = 'flex items-start justify-between gap-3';
		const heading = document.createElement('h2');
		heading.className = 'break-words font-medium';
		heading.textContent = title;
		const close = document.createElement('button');
		close.type = 'button';
		close.className = `shrink-0 rounded-md px-2 hover:bg-gray-100 dark:hover:bg-gray-800 ${buttonFocus}`;
		close.textContent = '关闭';
		close.onclick = () => panel.close();
		header.append(heading, close);
		const content = document.createElement('pre');
		content.className = 'mt-3 whitespace-pre-wrap break-words text-sm';
		content.textContent = chip.preview ?? chip.text;
		panel.append(header, content);
		panel.addEventListener('close', () => {
			panel.remove();
			dialog = undefined;
			if (preview.isConnected) preview.focus();
		}, { once: true });
		document.body.append(panel);
		panel.showModal();
		close.focus();
	};
	return { dom, destroy: () => dialog?.remove() };
}

export function inlineChipView(element: HTMLElement, chip: InlineChip) {
	let view = createInlineChipView(chip);
	element.replaceChildren(view.dom);
	return {
		update(next: InlineChip) {
			if (next.type === chip.type && next.label === chip.label && next.title === chip.title &&
				next.text === chip.text && next.preview === chip.preview) return;
			chip = next;
			view.destroy();
			view = createInlineChipView(next);
			element.replaceChildren(view.dom);
		},
		destroy: () => view.destroy()
	};
}
