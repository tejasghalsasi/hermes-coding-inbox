"""Lazy Hermes plugin entry point; importing this file performs no registration."""


def register(ctx):
    """Register the plugin only when the Hermes host requests it."""
    # Relative: Hermes loads this directory under a synthetic package name,
    # so the package folder is not on sys.path.
    from .hermes_coding_inbox import plugin

    return plugin.register(ctx)
