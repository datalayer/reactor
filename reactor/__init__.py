# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""The reactor's public names, each imported from its module when first used.

`import reactor` (and `import reactor.cli`, which every command line built on
it pays at start-up) loads none of them: the host's server side pulls in
FastAPI, which a command that only lists its help must not wait for.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

#: Each public name and the module of this package that holds it.
_EXPORTS: dict[str, str] = {
    "EXTENSION_CONTENT_TYPES": "extensions",
    "EXTENSION_ENTRY_POINT_GROUP": "extensions",
    "FRONTEND_VERSION_FILE": "extensions",
    "SHARE_DIRECTORY": "extensions",
    "SHARE_ROOT": "extensions",
    "find_extension_frontend": "extensions",
    "find_share": "extensions",
    "FrontendExtension": "extensions",
    "FrontendPlugin": "extensions",
    "ReactorExtension": "extensions",
    "extension_point": "contributions",
    "Contribution": "contributions",
    "ContributionPoint": "contributions",
    "ContributionRegistry": "contributions",
    "PluginContributions": "contributions",
    "define_contribution_point": "contributions",
    "Command": "commands",
    "CommandRegistry": "commands",
    "PluginCommands": "commands",
    "hookimpl": "hooks",
    "CommandArgSpec": "slash",
    "CommandCollisionError": "slash",
    "SlashCommandRegistry": "slash",
    "SlashCommandSpec": "slash",
    "spec_from_module": "slash",
    "PluginPlatform": "reactor",
    "ON_ANY": "types",
    "ON_STARTUP": "types",
    "ExtensionManifest": "types",
    "PluginCompatibility": "types",
    "PluginManifest": "types",
    "matches_activation": "types",
    "matches_deactivation": "types",
    "on_command": "types",
    "on_contribution_point": "types",
    "create_base_app": "host",
    "create_reactor_host": "host",
    "find_ui": "host",
    "include_plugin_routes": "host",
    "mount_reactor_ui": "host",
    "ui_index_response": "host",
    "run_reactor_host": "host",
    "serve": "host",
    "create_reactor_app": "web",
}

__all__ = [
    "Command",
    "CommandRegistry",
    "PluginCommands",
    "hookimpl",
    "Contribution",
    "ContributionPoint",
    "ContributionRegistry",
    "PluginContributions",
    "PluginPlatform",
    "define_contribution_point",
    "extension_point",
    "ExtensionManifest",
    "PluginManifest",
    "PluginCompatibility",
    "ON_ANY",
    "ON_STARTUP",
    "matches_activation",
    "matches_deactivation",
    "on_command",
    "on_contribution_point",
    "create_reactor_app",
    "create_base_app",
    "create_reactor_host",
    "include_plugin_routes",
    "mount_reactor_ui",
    "ui_index_response",
    "run_reactor_host",
    "find_ui",
    "serve",
    "EXTENSION_CONTENT_TYPES",
    "EXTENSION_ENTRY_POINT_GROUP",
    "FRONTEND_VERSION_FILE",
    "SHARE_DIRECTORY",
    "SHARE_ROOT",
    "find_extension_frontend",
    "find_share",
    "FrontendExtension",
    "FrontendPlugin",
    "ReactorExtension",
]


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module 'reactor' has no attribute {name!r}")
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_EXPORTS})


if TYPE_CHECKING:
    from .extensions import (
        EXTENSION_CONTENT_TYPES,
        EXTENSION_ENTRY_POINT_GROUP,
        FRONTEND_VERSION_FILE,
        SHARE_DIRECTORY,
        SHARE_ROOT,
        find_extension_frontend,
        find_share,
        FrontendExtension,
        FrontendPlugin,
        ReactorExtension,
    )
    from .contributions import (
        extension_point,
        Contribution,
        ContributionPoint,
        ContributionRegistry,
        PluginContributions,
        define_contribution_point,
    )
    from .commands import Command, CommandRegistry, PluginCommands
    from .hooks import hookimpl
    from .slash import (
        CommandArgSpec,
        CommandCollisionError,
        SlashCommandRegistry,
        SlashCommandSpec,
        spec_from_module,
    )
    from .reactor import PluginPlatform
    from .types import (
        ON_ANY,
        ON_STARTUP,
        ExtensionManifest,
        PluginCompatibility,
        PluginManifest,
        matches_activation,
        matches_deactivation,
        on_command,
        on_contribution_point,
    )
    from .host import (
        create_base_app,
        create_reactor_host,
        find_ui,
        include_plugin_routes,
        mount_reactor_ui,
        ui_index_response,
        run_reactor_host,
        serve,
    )
    from .web import create_reactor_app
