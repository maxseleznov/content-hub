"""The ideas for Claude, over MCP.

Two ways in:
- over HTTP (the server): `python -m hub.mcp_server`, on 127.0.0.1:8765 inside the server, reached
  from outside only through a Cloudflare tunnel. Every request must carry the secret MCP_TOKEN, either
  as `Authorization: Bearer <token>` or as the first part of the path: https://<host>/<token>/mcp
  (for clients that take only an address).
- over stdio (a computer with the database file): `python -m hub.mcp_server --stdio`.

Settings (environment): DB_PATH, MCP_TOKEN, MCP_HOST, MCP_PORT, MCP_PUBLIC_HOSTS (the tunnel's host names).
"""

from __future__ import annotations

import hmac
import logging
import os
import sys

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .feed import Feed
from .posts import Posts
from .store import STATUSES, Store

log = logging.getLogger('hub.mcp')

INSTRUCTIONS = (
    "Max's ideas: short notes he writes to his Telegram bot (in Ukrainian) about posts, articles, "
    'his legal services and other plans. Search matches word beginnings, so Ukrainian word endings '
    'mostly do not matter; for a broad question try a few short searches with different words. '
    'Times are UTC ISO 8601; Max lives in Kyiv. Statuses: ' + ', '.join(STATUSES) + '. '
    'Change an idea only when Max asks for it. '
    'News: links found on the sources Max watches (official sites, court practice) whose titles hold '
    'his keywords; the morning report of his bot shows them too. '
    'Posts: Claude may write a draft (draft_post) and change a draft, and Max sees it in his bot as a '
    'card with buttons. Only Max publishes or plans a post, by pressing the buttons; there is no tool '
    'for that, and a post never goes out without him. Write posts in Ukrainian, plain text.'
)


def make_server(store: Store, *, host: str = '127.0.0.1', port: int = 8765,
                public_hosts: list[str] | None = None, feed: Feed | None = None,
                posts: Posts | None = None) -> FastMCP:
    feed = feed or Feed(store.path)
    posts = posts or Posts(store.path)
    # No Host/Origin allow-list: it refused Claude's own connector (Origin https://claude.ai). The
    # secret in TokenGate is what guards the door, and a DNS-rebinding page can't learn the secret.
    server = FastMCP(
        'ideas',
        instructions=INSTRUCTIONS,
        host=host,
        port=port,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @server.tool()
    def search_ideas(query: str = '', tag: str = '', status: str = '', since: str = '', until: str = '',
                     limit: int = 20) -> list[dict]:
        """Find ideas, newest first.

        query: words that must all occur (word beginnings match, case does not matter); empty lists by the filters alone.
        tag: one tag without or with #. status: one of нова, в роботі, зроблено, відкладено.
        since / until: ISO dates or times (UTC), e.g. 2026-11-28. limit: up to 200.
        """
        return [i.as_dict() for i in store.search(
            query, tag=tag or None, status=status or None, since=since or None, until=until or None, limit=limit)]

    @server.tool()
    def recent_ideas(limit: int = 10, status: str = '') -> list[dict]:
        """The latest ideas, newest first; status narrows them to one status."""
        return [i.as_dict() for i in store.recent(limit, status=status or None)]

    @server.tool()
    def get_idea(idea_id: int) -> dict:
        """One idea by its number."""
        idea = store.get(idea_id)
        if idea is None:
            raise ValueError(f'No idea number {idea_id}')
        return idea.as_dict()

    @server.tool()
    def add_idea(text: str, tags: list[str] | None = None) -> dict:
        """Write down a new idea for Max (only when he asks). #words in the text become tags too."""
        return store.add(text, tags=tags or [], source='claude').as_dict()

    @server.tool()
    def update_idea(idea_id: int, status: str = '', note: str | None = None,
                    add_tags: list[str] | None = None, remove_tags: list[str] | None = None) -> dict:
        """Change an idea's status, note or tags (only when Max asks). The text itself stays his.

        status: нова, в роботі, зроблено or відкладено; empty keeps it. note: replaces the note; leave it out to keep it.
        """
        return store.update(idea_id, status=status or None, note=note,
                            add_tags=add_tags or [], remove_tags=remove_tags or []).as_dict()

    @server.tool()
    def search_news(query: str = '', since: str = '', limit: int = 20) -> list[dict]:
        """News found on the watched sources, newest first: title, link, source, when found (UTC).

        query: words that must all occur in the title (parts of words match); since: ISO date.
        """
        return [n.as_dict() for n in feed.search(query, since=since or None, limit=limit)]

    @server.tool()
    def list_sources() -> dict:
        """The sources Max watches (with the last check and error) and the keywords titles are matched by."""
        return {
            'sources': [{'id': s.id, 'name': s.name, 'url': s.url, 'active': s.active,
                         'last_checked': s.last_checked, 'last_error': s.last_error, 'via': s.via} for s in feed.sources()],
            'keywords': feed.keywords(),
        }

    @server.tool()
    def add_source(url: str, name: str = '') -> dict:
        """Start watching a news page or an RSS feed (only when Max asks). The first check only remembers its links."""
        s = feed.add_source(url, name)
        return {'id': s.id, 'name': s.name, 'url': s.url}

    @server.tool()
    def draft_post(text: str, channels: list[str] | None = None, idea_id: int | None = None,
                   suggested_at: str = '') -> dict:
        """Write a draft post for Max (only when he asks). It appears in his bot within a minute, as a card
        with buttons to publish, plan, change or cancel it; nothing is published without his press.

        text: the post exactly as it will go out, plain text, up to 3800 characters.
        channels: where it should go; for now only telegram (Max's Telegram channel). Empty means all.
        idea_id: the idea the post comes from. suggested_at: a time to offer him on the card
        (ISO with zone, e.g. 2026-11-30T09:00:00+02:00); he still decides.
        """
        return posts.create(text, channels=channels or None, source='claude', idea_id=idea_id,
                            suggested_at=suggested_at or None).as_dict()

    @server.tool()
    def update_draft(post_id: int, text: str = '', channels: list[str] | None = None, suggested_at: str = '') -> dict:
        """Change a post not yet published (only when Max asks); his card in the bot is redrawn.
        Empty arguments keep what is there."""
        return posts.edit(post_id, text=text or None, channels=channels, suggested_at=suggested_at or None,
                          by_claude=True).as_dict()

    @server.tool()
    def list_posts(status: str = '', limit: int = 20) -> list[dict]:
        """Posts, newest first, with their links once published.
        status: чернетка, заплановано, опубліковано, помилка or скасовано; empty lists all."""
        return [p.as_dict() for p in posts.list((status,) if status else None, limit=limit)]

    @server.tool()
    def get_post(post_id: int) -> dict:
        """One post by its number."""
        post = posts.get(post_id)
        if post is None:
            raise ValueError(f'No post number {post_id}')
        return post.as_dict()

    return server


class TokenGate:
    """Lets a request through only with the secret: a Bearer header, or the secret as the first path part.

    A path like /<token>/mcp reaches the MCP app as /mcp. Anything else gets 404, so a stranger
    can't tell that the address serves anything.
    """

    def __init__(self, app, token: str):
        if len(token) < 24:
            raise SystemExit('MCP_TOKEN must be at least 24 characters')
        self.app = app
        self.token = token
        self.prefix = f'/{token}'

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope.get('path', '')
        method = scope.get('method', '')
        headers = dict(scope.get('headers') or [])
        auth = headers.get(b'authorization', b'').decode('latin-1')
        inner = None
        if auth.startswith('Bearer ') and hmac.compare_digest(auth[7:].strip(), self.token):
            inner = path
        elif path == self.prefix or path.startswith(self.prefix + '/'):
            inner = path[len(self.prefix):] or '/'
        if inner is None:
            log.info('%s %s -> 404 (no secret)', method, path[:40])
            return await self._plain(send, 404, b'Not found')
        # «/mcp/» would be redirected to «/mcp» without the secret in it, and so end in 404
        if len(inner) > 1:
            inner = inner.rstrip('/')
        # This server keeps no stream open for the client (stateless): only POST is served on /mcp
        if inner == '/mcp' and method in ('GET', 'HEAD', 'DELETE'):
            log.info('%s <secret>%s -> 405', method, inner)
            return await self._plain(send, 405, b'Method not allowed', [(b'allow', b'POST')])
        scope = dict(scope, path=inner, raw_path=inner.encode())

        async def logged_send(message):
            if message['type'] == 'http.response.start':
                log.info('%s <secret>%s -> %s', method, inner, message['status'])
            await send(message)

        return await self.app(scope, receive, logged_send)

    @staticmethod
    async def _plain(send, status: int, body: bytes, extra: list | None = None):
        await send({'type': 'http.response.start', 'status': status,
                    'headers': [(b'content-type', b'text/plain')] + (extra or [])})
        await send({'type': 'http.response.body', 'body': body})


def http_app(store: Store, token: str, *, port: int = 8765, public_hosts: list[str] | None = None):
    server = make_server(store, port=port, public_hosts=public_hosts)
    return TokenGate(server.streamable_http_app(), token)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s', stream=sys.stderr)
    store = Store(os.environ.get('DB_PATH', '/data/ideas.db'))
    if '--stdio' in sys.argv:
        make_server(store).run('stdio')
        return
    import uvicorn

    token = os.environ.get('MCP_TOKEN', '').strip()
    port = int(os.environ.get('MCP_PORT', '8765'))
    hosts = [h.strip() for h in os.environ.get('MCP_PUBLIC_HOSTS', '').split(',') if h.strip()]
    uvicorn.run(http_app(store, token, port=port, public_hosts=hosts),
                host=os.environ.get('MCP_HOST', '0.0.0.0'), port=port, access_log=False)


if __name__ == '__main__':
    main()
