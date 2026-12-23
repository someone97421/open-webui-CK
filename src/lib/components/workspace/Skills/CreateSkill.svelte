<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import { toast } from 'svelte-sonner';
	import { skills, user, config } from '$lib/stores';
	import { COMMUNITY_ORIGINS } from '$lib/constants';
	import { onMount, getContext } from 'svelte';

	const i18n = getContext<any>('i18n');

	import { createSkillPackage, getSkills, type SkillPackageContext } from '$lib/apis/skills';
	import { getPageContext } from '$lib/utils/page';
	const { url } = getPageContext();
	let packageContext: SkillPackageContext = {
		source: $url.searchParams.get('source') === 'terminal' ? 'terminal' : 'workspace',
		terminal_id: $url.searchParams.get('terminal_id') || undefined,
		project_id: $url.searchParams.get('project_id') || undefined,
		chat_id: $url.searchParams.get('chat_id') || undefined
	};
	import SkillEditor from '$lib/components/workspace/Skills/SkillEditor.svelte';

	let skill: {
		meta?: any;
		files?: any[];
		name: string;
		id: string;
		description: string;
		content: string;
		is_active: boolean;
		access_grants: any[];
	} | null = null;

	let clone = false;

	const onSubmit = async (_skill: any) => {
		const res = await createSkillPackage(getAccessToken(), _skill, packageContext);

		if (res) {
			toast.success($i18n.t('Skill created successfully'));
			if (res.source !== 'terminal') skills.set(await getSkills(getAccessToken()));
			return res;
		}
	};

	onMount(() => {
		const receiveSkill = (event: MessageEvent) => {
			if (!COMMUNITY_ORIGINS.includes(event.origin) || event.source !== window.opener) return;
			if (
				!$config?.features?.enable_community_sharing ||
				($user?.role !== 'admin' && !$user?.permissions?.workspace?.skills_import)
			)
				return;
			try {
				const data = JSON.parse(event.data);
				if (
					!Array.isArray(data.files) ||
					typeof data.id !== 'string' ||
					typeof data.name !== 'string'
				)
					throw new Error('Invalid skill JSON');
				skill = {
					id: data.id,
					name: data.name,
					description: data.description ?? '',
					files: data.files,
					content:
						data.files.find((file: { path: string }) => file.path === 'SKILL.md')?.content ?? '',
					is_active: true,
					access_grants: []
				};
				window.removeEventListener('message', receiveSkill);
			} catch (error) {
				toast.error(error instanceof Error ? error.message : 'Invalid skill JSON');
			}
		};
		window.addEventListener('message', receiveSkill);
		if (window.opener) window.opener.postMessage('loaded', '*');

		if (sessionStorage.skill) {
			const _skill = JSON.parse(sessionStorage.skill);
			sessionStorage.removeItem('skill');

			clone = true;
			skill = {
				name: _skill.name || 'Skill',
				id: _skill.id || '',
				description: _skill.description || '',
				content: _skill.content || '',
				files: _skill.files,
				meta: _skill.meta ?? {},
				is_active: _skill.is_active ?? true,
				access_grants: _skill.access_grants !== undefined ? _skill.access_grants : []
			};
		}
		return () => window.removeEventListener('message', receiveSkill);
	});
	import PageTitle from '$lib/components/common/PageTitle.svelte';
	import { WEBUI_NAME } from '$lib/stores';
</script>

<PageTitle title={$i18n.t('Create Skill') + ' / ' + $WEBUI_NAME} />

{#key skill}
	<SkillEditor {skill} {onSubmit} {clone} {packageContext} />
{/key}
