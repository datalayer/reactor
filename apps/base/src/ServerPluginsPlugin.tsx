/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The server's plugins, as a group in the plugins manager.
 *
 * The manager lists what runs in this browser; it cannot know there is a server
 * with plugins of its own. This plugin tells it, and the rows and switches are
 * the manager's own.
 *
 * @module ServerPluginsPlugin
 */

import { useMemo } from 'react';
import { Text } from '@primer/react';
import { contribution, definePlugin } from '@datalayer/reactor';
import {
  ManagerPluginSource,
  PluginList,
  PluginsManagerPlugin,
  type ManagedPlugin,
  type PluginSourceProps,
} from '@datalayer/reactor-manager';
import { useServer } from './store';

function ServerPluginSource({ query, switchSize }: PluginSourceProps) {
  const { plugins, loaded, toggle } = useServer();
  const rows = useMemo<ManagedPlugin[]>(
    () =>
      plugins.map((plugin) => ({
        name: plugin.name,
        displayName: plugin.display_name || plugin.name,
        description: plugin.description,
        emoji: plugin.emoji,
        version: plugin.version,
        enabled: plugin.enabled,
        disabledBy:
          plugin.disabled_by === 'dependency' || plugin.disabled_by === 'user'
            ? plugin.disabled_by
            : undefined,
        // The server decides what may be switched off, and says so when asked.
        changeable: true,
        details: [
          { label: 'Delivered by', values: plugin.extension ? [plugin.extension] : [] },
          { label: 'Depends on', values: plugin.dependencies ?? [] },
          { label: 'Activates on', values: plugin.activation_events ?? [] },
          { label: 'Requires browser plugins', values: plugin.frontend_dependencies ?? [] },
          {
            label: 'Uses browser plugins if present',
            values: plugin.optional_frontend_dependencies ?? [],
          },
        ],
      })),
    [plugins],
  );

  if (rows.length === 0) {
    return (
      <Text sx={{ fontSize: 0, color: 'fg.muted' }}>
        {loaded ? 'No plugin is installed beside this server.' : 'Asking the server…'}
      </Text>
    );
  }
  return (
    <PluginList
      plugins={rows}
      query={query}
      switchSize={switchSize}
      onToggle={(name, next) => void toggle(name, next)}
    />
  );
}

export const ServerPluginsPlugin = definePlugin({
  name: '@datalayer/reactor-base-app/server-plugins',
  version: '1.0.0',
  displayName: 'Server plugins',
  description: 'Lists the plugins the server runs, and switches each one on and off.',
  octicon: 'server',
  emoji: '🐍',
  dependencies: [PluginsManagerPlugin],
  contributes: [
    contribution(
      ManagerPluginSource,
      { title: 'On the server', order: 100, Component: ServerPluginSource },
      { id: 'server-plugins' },
    ),
  ],
});
