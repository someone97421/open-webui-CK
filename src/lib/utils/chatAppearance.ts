import { readable } from 'svelte/store';

export type ChatAppearance = {
	enabled: boolean;
	visibility: number;
	blur: number;
	brightness: number;
	bubbleOpacity: number;
	fit: 'cover' | 'contain' | 'stretch' | 'tile';
	position: 'center' | 'top' | 'bottom' | 'left' | 'right';
	override: boolean;
	sidebar: boolean;
	glass: boolean;
	separateDark: boolean;
	// 通用图仍使用旧字段，标记来源以区分合并进来的站点默认图。
	hasLightImage: boolean;
	darkImageUrl: string | null;
};

export const defaultChatAppearance: ChatAppearance = {
	enabled: true,
	visibility: 45,
	blur: 0,
	brightness: 100,
	bubbleOpacity: 85,
	fit: 'cover',
	position: 'center',
	override: false,
	sidebar: false,
	glass: true,
	separateDark: false,
	hasLightImage: false,
	darkImageUrl: null
};

// 跟随页面实际主题，包含系统换色和手动切换两种入口。
export const darkAppearance = readable(false, (set) => {
	if (typeof document === 'undefined') return;
	const root = document.documentElement;
	const sync = () => set(root.classList.contains('dark'));
	sync();
	const observer = new MutationObserver(sync);
	observer.observe(root, { attributes: true, attributeFilter: ['class'] });
	return () => observer.disconnect();
});
