import type { Tag } from '$lib/utils/tags';

export type OpenAIApiType = 'responses' | 'messages' | 'gemini';

export type ApiConnectionConfig = {
	name?: string;
	profile_image_url?: string;
	enable?: boolean;
	auth_type?: string;
	forward_cookies?: boolean;
	connection_type?: string;
	provider?: string;
	azure?: boolean;
	api_version?: string;
	api_type?: OpenAIApiType;
	headers?: Record<string, string>;
	passthrough_params?: string[] | string;
	prefix_id?: string;
	model_ids?: string[];
	tags?: (Tag | string)[];
	key?: string;
};

export type ApiConnection = {
	url: string;
	key: string;
	config: ApiConnectionConfig;
};
