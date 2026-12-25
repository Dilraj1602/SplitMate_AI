"""Reusable Streamable HTTP MCP client operations."""

from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from backend.app.config import settings
from backend.app.services.observability import observe


class MCPClient:
    def __init__(self, url: str | None = None):
        self.url = url or settings.mcp_server_url

    @asynccontextmanager
    async def session(self):
        timeout = httpx.Timeout(settings.mcp_timeout_seconds)
        async with httpx.AsyncClient(timeout=timeout) as http:
            async with streamable_http_client(self.url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    async def list_tools(self):
        async with self.session() as session:
            return await session.list_tools()

    async def list_resources(self):
        async with self.session() as session:
            return await session.list_resources()

    async def list_prompts(self):
        async with self.session() as session:
            return await session.list_prompts()

    async def call_tool(self, name: str, arguments: dict):
        with observe("mcp.tool", metadata={"tool": name}):
            async with self.session() as session:
                result = await session.call_tool(name, arguments)
                if result.isError:
                    raise RuntimeError(f"MCP tool {name} returned an error.")
                return result

    async def read_resource(self, uri: str):
        with observe("mcp.resource", metadata={"uri": uri}):
            async with self.session() as session:
                return await session.read_resource(uri)

    async def get_prompt(self, name: str, arguments: dict[str, str] | None = None):
        async with self.session() as session:
            return await session.get_prompt(name, arguments)
