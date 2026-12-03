<script lang="ts">
	import { splitInlineChips } from '$lib/utils/inlineChips';
	import { inlineChipView } from '$lib/components/common/inlineChipView';
	import Markdown from './Markdown.svelte';

	export let content: string;
	export let chips: unknown = undefined;
	export let id = '';
	export let renderMarkdown = true;
	export let editCodeBlock = true;
	export let topPadding = false;
	$: parts = splitInlineChips(content, chips);
</script>

{#each parts as part, index}
	{#if part.chip}
		<span use:inlineChipView={part.chip}></span>
	{:else if renderMarkdown}
		{#if part.text.trim()}
			<Markdown id={`${id}-${index}`} content={part.text} {editCodeBlock} {topPadding} />
		{/if}
	{:else}
		{part.text}
	{/if}
{/each}
