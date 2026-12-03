export type InlineChip = {
	type: string;
	label: string;
	title: string;
	text: string;
	preview?: string;
};

export type InlineChipRange = {
	start: number;
	end: number;
	chip: Omit<InlineChip, 'text'>;
};

export function parseInlineChip(value: unknown): InlineChip | undefined {
	if (!value || typeof value !== 'object') return;
	const chip = value as Record<string, unknown>;
	if (
		typeof chip.type !== 'string' || !chip.type ||
		typeof chip.label !== 'string' || !chip.label ||
		typeof chip.title !== 'string' ||
		typeof chip.text !== 'string' || !chip.text ||
		(chip.preview !== undefined && typeof chip.preview !== 'string')
	) return;
	return {
		type: chip.type, label: chip.label, title: chip.title, text: chip.text,
		...(typeof chip.preview === 'string' ? { preview: chip.preview } : {})
	};
}

// 消息和导入记录属于存储边界；只采用有序且合法的位置。
export function readInlineChips(content: string, value: unknown): InlineChipRange[] {
	if (!Array.isArray(value)) return [];
	const ranges: InlineChipRange[] = [];
	let end = 0;
	for (const range of value) {
		if (!range || !Number.isSafeInteger(range.start) || !Number.isSafeInteger(range.end) ||
			range.start < end || range.end <= range.start || range.end > content.length) continue;
		const chip = parseInlineChip({ ...range.chip, text: content.slice(range.start, range.end) });
		if (!chip) continue;
		const { text: _, ...display } = chip;
		ranges.push({ start: range.start, end: range.end, chip: display });
		end = range.end;
	}
	return ranges;
}

// 保留编辑区域前后的 chip；正文被编辑到的 chip 展开为普通文字。
export function rebaseInlineChips(before: string, after: string, value: unknown): InlineChipRange[] {
	const ranges = readInlineChips(before, value);
	if (before === after) return ranges;
	let prefix = 0;
	while (prefix < before.length && prefix < after.length && before[prefix] === after[prefix]) prefix++;
	let suffix = 0;
	while (suffix < before.length - prefix && suffix < after.length - prefix &&
		before[before.length - suffix - 1] === after[after.length - suffix - 1]) suffix++;
	const delta = after.length - before.length;
	const beforeSuffixStart = before.length - suffix;
	const searchEnd = after.length - suffix;
	let searchFrom = prefix;
	return ranges.flatMap((range) => {
		if (range.end <= prefix) return [range];
		if (range.start >= beforeSuffixStart) {
			return [{ ...range, start: range.start + delta, end: range.end + delta }];
		}
		if (range.start >= prefix && range.end <= beforeSuffixStart) {
			const text = before.slice(range.start, range.end);
			const found = after.indexOf(text, searchFrom);
			if (found !== -1 && found + text.length <= searchEnd) {
				searchFrom = found + text.length;
				return [{ ...range, start: found, end: searchFrom }];
			}
		}
		return [];
	});
}

export type InlineChipPart = { text: string; chip?: InlineChip };

export function splitInlineChips(content: string, value: unknown): InlineChipPart[] {
	const parts: InlineChipPart[] = [];
	let offset = 0;
	for (const range of readInlineChips(content, value)) {
		if (range.start > offset) parts.push({ text: content.slice(offset, range.start) });
		const text = content.slice(range.start, range.end);
		parts.push({ text, chip: { ...range.chip, text } });
		offset = range.end;
	}
	if (offset < content.length) parts.push({ text: content.slice(offset) });
	return parts;
}
