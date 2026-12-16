import { listSkillPackages } from '$lib/apis/skills';
import type { AttachmentPolicy } from '$lib/utils/skillPolicy';

export const projectSkillContext = (policy: Partial<AttachmentPolicy>) =>
	policy.mode === 'project' && policy.projectId && policy.capabilities?.terminal !== false
		? { project_id: policy.projectId, ...(policy.terminalId ? { terminal_id: policy.terminalId } : {}) }
		: null;

// 聊天菜单在项目目录就绪前先用本地技能，分组配置页仍按完整范围读取。
export const loadSkillCatalog = (token: string, policy: Partial<AttachmentPolicy> = {}, query = '', signal?: AbortSignal) =>
	listSkillPackages(token, policy.machineAvailable === false ? {} : (projectSkillContext(policy) ?? {}), query, signal);

// 两侧独立返回，保持本地在前；旧后端可能忽略 source，按实际来源去重。
export function readMenuSkills(token: string, policy: AttachmentPolicy, query: string, update: (items: any[]) => void) {
	const controller = new AbortController();
	const context = projectSkillContext(policy);
	let local: any[] = [], remote: any[] = [];
	const load = async (terminal: boolean) => {
		const result = await listSkillPackages(token, terminal ? { ...context, source: 'terminal' } : {},
			query, controller.signal).catch(() => null);
		if (controller.signal.aborted || !result) return;
		if (terminal) remote = result.items.filter((item) => item.source === 'terminal');
		else local = result.items.filter((item) => item.source !== 'terminal');
		update([...local, ...remote]);
	};
	void load(false);
	if (context && policy.machineAvailable) void load(true);
	return controller;
}
