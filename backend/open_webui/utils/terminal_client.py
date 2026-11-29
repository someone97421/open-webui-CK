import aiohttp

from open_webui.models.config import Config

MACHINE_CONNECTIONS_KEY = 'machines.connections'
LEGACY_TERMINAL_CONNECTIONS_KEY = 'terminal_server.connections'


class RelayInterrupted(ConnectionError):
    pass


class RelayClient:
    def __init__(self, *args, **kwargs):
        raise RelayInterrupted('Tether is not available in this build')


async def get_tether_connections(user_id, type):
    return []


async def get_configured_machine_connections():
    values = await Config.get_many(MACHINE_CONNECTIONS_KEY, LEGACY_TERMINAL_CONNECTIONS_KEY)
    return values.get(MACHINE_CONNECTIONS_KEY, values.get(LEGACY_TERMINAL_CONNECTIONS_KEY)) or []


async def get_machine_connections(user, include_templates=True):
    connections = [
        connection for connection in await get_configured_machine_connections()
        if str(connection.get('url') or '').startswith(('http://', 'https://'))
    ]
    if include_templates:
        from open_webui.utils.machines import list_template_connections

        managed = [c for c in connections if c.get('server_type') == 'orchestrator']
        connections = [c for c in connections if c.get('server_type') != 'orchestrator']
        connections.extend(await list_template_connections(user, managed))
    return connections


def get_machine_client(url, user_id=None, service='open_terminal', **kwargs):
    return aiohttp.ClientSession(**kwargs)


get_terminal_connections = get_machine_connections
get_terminal_client = get_machine_client
