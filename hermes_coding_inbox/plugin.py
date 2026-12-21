"""Hermes plugin registration for hermes-coding-inbox.

Single registration entry point: two agent tools and the /coding command.
Nothing here reads a store at import or registration time.
"""

from __future__ import annotations


def register(ctx):
    """Register the plugin's tools and slash command."""
    from . import commands, tools

    for schema in tools.TOOL_SCHEMAS:
        ctx.register_tool(
            name=schema["name"],
            toolset=tools.TOOLSET,
            schema=schema,
            handler=tools.make_handler(schema["name"]),
        )
    ctx.register_command(
        "coding",
        commands.make_command(),
        description="List local coding-agent CLI sessions or read one transcript",
        args_hint="[list | read <harness> <session-id> | help]",
    )
    return None

