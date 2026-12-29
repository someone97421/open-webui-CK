import type { Tag } from '$lib/utils/tags';

export type OpenAIApiType = 'responses' | 'messages' | 'gemini';
export type ResponsesTransport = 'http' | 'auto' | 'websocket';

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
	responses_transport?: ResponsesTransport;
	responses_ws_idle_minutes?: 5 | 15 | 30 | 60 | 0;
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
