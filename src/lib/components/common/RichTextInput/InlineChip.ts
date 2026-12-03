import { Node, type JSONContent } from '@tiptap/core';
import { parseInlineChip, type InlineChip } from '$lib/utils/inlineChips';
import { createInlineChipView } from '../inlineChipView';
import { readBrowserReference } from './BrowserReference';

export const inlineChipNodeName = 'inlineChip';
export const inlineChipAttribute = 'data-inline-chip';

export function readInlineChipElement(element: Element): InlineChip | undefined {
	const encoded = element.getAttribute(inlineChipAttribute) ?? element.getAttribute('data-browser-reference');
	if (!encoded) return;
	try {
		const value = JSON.parse(decodeURIComponent(encoded));
		return element.hasAttribute(inlineChipAttribute) ? parseInlineChip(value) : readBrowserReference(value);
	} catch { return; }
}

export function restoreInlineChipDocument(node: JSONContent): JSONContent {
	if (node.type === 'browserReference' || node.type === inlineChipNodeName) {
		const chip = node.type === 'browserReference'
			? readBrowserReference(node.attrs?.reference) : parseInlineChip(node.attrs?.chip);
		if (!chip) throw new Error('无效的 chip 草稿');
		return { ...node, type: inlineChipNodeName, attrs: { chip } };
	}
	return node.content ? { ...node, content: node.content.map(restoreInlineChipDocument) } : node;
}

export default Node.create({
	name: inlineChipNodeName,
	group: 'inline',
	inline: true,
	atom: true,
	addAttributes() {
		return { chip: { default: null, rendered: false } };
	},
	parseHTML() {
		return [inlineChipAttribute, 'data-browser-reference'].map((attribute) => ({
			tag: `span[${attribute}]`,
			getAttrs: (element: HTMLElement) => {
				const chip = readInlineChipElement(element);
				return chip ? { chip } : false;
			}
		}));
	},
	renderHTML({ node }) {
		const chip: InlineChip = node.attrs.chip;
		return ['span', { [inlineChipAttribute]: encodeURIComponent(JSON.stringify(chip)) }, chip.text];
	},
	renderText({ node }) {
		return node.attrs.chip.text;
	},
	addNodeView() {
		return ({ node, editor, getPos }) => {
			const remove = () => {
				const pos = getPos();
				if (editor.isEditable && typeof pos === 'number') {
					editor.chain().focus().deleteRange({ from: pos, to: pos + node.nodeSize }).run();
				}
			};
			const view = createInlineChipView(node.attrs.chip, editor.isEditable ? remove : undefined);
			return {
				...view,
				stopEvent: (event) => event.target instanceof Element && !!event.target.closest('button'),
				ignoreMutation: () => true
			};
		};
	}
});
