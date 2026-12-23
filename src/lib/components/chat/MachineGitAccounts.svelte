<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { MachineTarget } from '$lib/apis/machines';
	import { connectGitHost, disconnectGitHost, getGitAccount, type GitAccount } from '$lib/apis/machines/git';
	import Spinner from '../common/Spinner.svelte';

	export let target: MachineTarget;
	export let host = '';
	export let onChanged: () => void;

	const i18n = getContext<any>('i18n');
	const providers = { github: 'GitHub', gitlab: 'GitLab', gitea: 'Gitea', forgejo: 'Forgejo' };
	const inputClass = 'min-w-0 flex-1 h-7 rounded-lg border border-base-100/50 bg-base-50/40 px-2 text-xs outline-hidden focus:border-blue-400 dark:border-base-0/[0.04] dark:bg-base-0/[0.03]';
	let rows: GitAccount[] = [];
	let loading = true;
	let busy = false;
	let open = '';
	let server = '';
	let error = '';

	const read = async (address: string) => {
		try {
			const origin = new URL(address.includes('://') ? address : `https://${address}`).origin;
			const account = await getGitAccount(target, origin);
			rows = [...rows.filter((row) => row.base !== account.base), account];
			return account;
		} catch (err) {
			error = err instanceof Error ? err.message : String(err);
		}
	};

	onMount(async () => {
		const first = await read('github.com');
		const names = new Set(['gitlab.com', ...(first?.hosts ?? []), ...(host ? [host] : [])]);
		names.delete('github.com');
		names.delete('https://github.com');
		await Promise.all(Array.from(names, read));
		loading = false;
	});

	const addServer = async () => {
		busy = true;
		error = open = '';
		const row = await read(server.trim());
		if (row) {
			server = '';
			if (!row.account && row.methods.includes('token')) open = row.base;
		}
		busy = false;
	};

	const update = async (row: GitAccount, form?: HTMLFormElement) => {
		busy = true;
		error = '';
		try {
			if (form) {
				const token = String(new FormData(form).get('token')).trim();
				form.reset();
				const account = await connectGitHost(target, row.base, token);
				rows = rows.map((item) => (item === row ? account : item));
			} else {
				await disconnectGitHost(target, row.base);
				rows = rows.map((item) => (item === row ? { ...item, account: null } : item));
			}
			open = '';
			onChanged();
		} catch (err) {
			error = err instanceof Error ? err.message : String(err);
		}
		busy = false;
	};
</script>

<section aria-label={$i18n.t('Git accounts')} class="px-4 pb-4 text-xs text-base-600 dark:text-base-400">
	{#if loading}
		<div class="flex justify-center py-6"><Spinner className="size-4" /></div>
	{:else}
		{#each rows as row (row.base)}
			<div class="flex min-h-7 items-center gap-2">
				<span class="size-1.5 shrink-0 rounded-full {row.account ? 'bg-green-500' : 'bg-base-300 dark:bg-base-700'}"></span>
				<span class="truncate text-base-800 dark:text-base-200" title={row.base}>{row.base.replace(/^https:\/\//, '')}</span>
				<span class="min-w-0 flex-1 truncate">{[row.account, providers[row.provider]].filter(Boolean).join(' · ')}</span>
				{#if row.account}
					<button disabled={busy} on:click={() => update(row)}>{$i18n.t('Sign out')}</button>
				{:else if row.methods.includes('token')}
					<button disabled={busy} on:click={() => (open = open === row.base ? '' : row.base)}>
						{$i18n.t(open === row.base ? 'Cancel' : 'Sign in')}
					</button>
				{:else}
					<span>{$i18n.t('Needs GitHub CLI on the machine')}</span>
				{/if}
			</div>
			{#if open === row.base}
				<form class="flex items-center gap-2 py-1" on:submit|preventDefault={(event) => update(row, event.currentTarget)}>
					<input class={inputClass} type="password" name="token" autocomplete="new-password" required disabled={busy}
						aria-label={$i18n.t('Access Token')} placeholder={$i18n.t('Access Token')} />
					<button type="submit" disabled={busy}>{$i18n.t('Sign in')}</button>
				</form>
			{/if}
		{/each}
		<form class="flex items-center gap-2 pt-2" on:submit|preventDefault={addServer}>
			<input class={inputClass} bind:value={server} disabled={busy} placeholder="codeberg.org" aria-label={$i18n.t('Add server')} />
			<button type="submit" disabled={busy || !server.trim()} class="disabled:opacity-50">{$i18n.t('Add server')}</button>
			{#if busy}<Spinner className="size-3.5" />{/if}
		</form>
	{/if}
	{#if error}<div role="alert" class="pt-1 break-words text-red-600 dark:text-red-400">{error}</div>{/if}
</section>
