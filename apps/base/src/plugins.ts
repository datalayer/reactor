/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * What the server runs, as its management API reports it.
 *
 * @module plugins
 */

/** One plugin, as `GET /plugins` reports it. */
export type ServerPlugin = {
  name: string;
  version?: string;
  description?: string;
  display_name?: string;
  emoji?: string;
  /** The extension that delivered it; empty for one the host registered. */
  extension?: string;
  dependencies?: string[];
  frontend_dependencies?: string[];
  optional_frontend_dependencies?: string[];
  activation_events?: string[];
  enabled: boolean;
  activated: boolean;
  disabled_by?: string;
};

/** One extension, as `GET /extensions` reports it. */
export type ServerExtension = {
  name: string;
  version?: string;
  display_name?: string;
  description?: string;
  emoji?: string;
  plugins: string[];
};

/** The plugins one extension delivered, under its heading. */
export type PluginGroup = {
  name: string;
  displayName: string;
  version?: string;
  description?: string;
  emoji?: string;
  plugins: ServerPlugin[];
};

/**
 * The plugins under the extension that delivered each, in the server's order.
 *
 * What no listed extension delivered comes last, under a heading of its own: a
 * plugin registered by the host is as much a plugin as the others, and one left
 * out of the page would make the page disagree with `reactor plugins list`.
 */
export function groupPlugins(
  plugins: ServerPlugin[],
  extensions: ServerExtension[],
): PluginGroup[] {
  const groups = extensions.map((extension) => ({
    name: extension.name,
    displayName: extension.display_name || extension.name,
    version: extension.version,
    description: extension.description,
    emoji: extension.emoji,
    plugins: plugins.filter((plugin) => extension.plugins.includes(plugin.name)),
  }));
  const delivered = new Set(extensions.flatMap((extension) => extension.plugins));
  const others = plugins.filter((plugin) => !delivered.has(plugin.name));
  if (others.length > 0) {
    groups.push({
      name: 'host',
      displayName: 'Registered by the host',
      version: undefined,
      description: undefined,
      emoji: undefined,
      plugins: others,
    });
  }
  return groups;
}

/** `34 plugins from 9 extensions, 33 on, 30 active`. */
export function summarize(plugins: ServerPlugin[], extensions: ServerExtension[]): string {
  const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? '' : 's'}`;
  const on = plugins.filter((plugin) => plugin.enabled).length;
  const active = plugins.filter((plugin) => plugin.enabled && plugin.activated).length;
  return `${count(plugins.length, 'plugin')} from ${count(extensions.length, 'extension')}, ${on} on, ${active} active`;
}
