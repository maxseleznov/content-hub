"""The MCP server as Claude sees it: a real MCP client over HTTP, through the token gate."""

import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from hub.mcp_server import http_app
from hub.store import Store

TOKEN = 'test-token-0123456789abcdefXYZ'


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp('db') / 'ideas.db')
    store.add('Допис про аліменти з військового #зсу')
    store.add('Стаття про розлучення через Дію #блог')
    port = free_port()
    config = uvicorn.Config(http_app(store, TOKEN, port=port, public_hosts=['ideas.example.com']),
                            host='127.0.0.1', port=port, log_level='warning')
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f'http://127.0.0.1:{port}', store
    srv.should_exit = True
    thread.join(5)
    store.close()


async def call(url, headers, tool, args):
    async with streamablehttp_client(url, headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            result = await session.call_tool(tool, args)
            return tools, result


def test_bearer_token_lists_tools_and_searches(server):
    base, _ = server
    tools, result = asyncio.run(call(f'{base}/mcp', {'Authorization': f'Bearer {TOKEN}'},
                                     'search_ideas', {'query': 'аліментів'}))
    assert tools == {'search_ideas', 'recent_ideas', 'get_idea', 'add_idea', 'update_idea',
                     'search_news', 'list_sources', 'add_source',
                     'draft_post', 'update_draft', 'list_posts', 'get_post'}
    assert not {'publish', 'publish_post', 'schedule_post'} & tools  # only Max publishes
    assert not result.isError
    assert 'військового' in result.content[0].text


def test_token_in_path_works_too(server):
    base, _ = server
    _, result = asyncio.run(call(f'{base}/{TOKEN}/mcp', {}, 'recent_ideas', {'limit': 1}))
    assert 'Дію' in result.content[0].text


def test_add_and_update_through_claude(server):
    base, store = server
    _, added = asyncio.run(call(f'{base}/{TOKEN}/mcp', {}, 'add_idea', {'text': 'Нова ідея від Claude #тест'}))
    assert not added.isError
    idea = store.search('нова ідея')[0]
    assert idea.source == 'claude' and idea.tags == ['тест']
    _, updated = asyncio.run(call(f'{base}/{TOKEN}/mcp', {}, 'update_idea', {'idea_id': idea.id, 'status': 'в роботі'}))
    assert not updated.isError
    assert store.get(idea.id).status == 'в роботі'


def test_bad_status_is_an_error_not_a_crash(server):
    base, _ = server
    _, result = asyncio.run(call(f'{base}/{TOKEN}/mcp', {}, 'update_idea', {'idea_id': 1, 'status': 'готово'}))
    assert result.isError


@pytest.mark.parametrize('path,headers', [
    ('/mcp', {}),
    ('/mcp', {'Authorization': 'Bearer wrong-token-wrong-token-wrong'}),
    ('/wrong-token-0123456789abcdefXYZ/mcp', {}),
    (f'/{TOKEN}x/mcp', {}),
])
def test_without_the_secret_nothing_is_there(server, path, headers):
    base, _ = server
    r = httpx.post(base + path, headers={**headers, 'Accept': 'application/json, text/event-stream'},
                   json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
    assert r.status_code == 404


INIT = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
        'params': {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}}}
ACCEPT = {'Accept': 'application/json, text/event-stream'}


def test_claude_connector_headers_are_served(server):
    """Claude's connector comes with its own Origin and the tunnel's Host: both must pass."""
    base, _ = server
    r = httpx.post(f'{base}/{TOKEN}/mcp', json=INIT,
                   headers={**ACCEPT, 'Origin': 'https://claude.ai', 'Host': 'hub.seleznov-partners.com.ua'})
    assert r.status_code == 200
    assert r.json()['result']['serverInfo']['name'] == 'ideas'


def test_trailing_slash_keeps_the_secret(server):
    base, _ = server
    r = httpx.post(f'{base}/{TOKEN}/mcp/', json=INIT, headers=ACCEPT, follow_redirects=False)
    assert r.status_code == 200


@pytest.mark.parametrize('method', ['GET', 'DELETE'])
def test_no_stream_is_offered(server, method):
    base, _ = server
    r = httpx.request(method, f'{base}/{TOKEN}/mcp', headers=ACCEPT, timeout=5)
    assert r.status_code == 405


def test_claude_writes_a_draft_but_cannot_publish(server):
    base, store = server
    _, made = asyncio.run(call(f'{base}/{TOKEN}/mcp', {}, 'draft_post',
                               {'text': 'Допис про розлучення через Дію', 'suggested_at': '2030-01-01T09:00:00+02:00'}))
    assert not made.isError
    from hub.posts import Posts
    posts = Posts(store.path)
    post = posts.list()[0]
    assert post.status == 'чернетка' and post.source == 'claude' and post.card_state == 'new'
    assert post.suggested_at == '2030-01-01T07:00:00+00:00'
    _, changed = asyncio.run(call(f'{base}/{TOKEN}/mcp', {}, 'update_draft', {'post_id': post.id, 'text': 'Новий текст'}))
    assert not changed.isError and posts.get(post.id).text == 'Новий текст'
