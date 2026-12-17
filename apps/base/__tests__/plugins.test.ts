/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { describe, expect, it } from 'vitest';

import { groupPlugins, summarize, type ServerPlugin } from '../src/plugins';

const plugin = (name: string, over: Partial<ServerPlugin> = {}): ServerPlugin => ({
  name,
  enabled: true,
  activated: true,
  ...over,
});

describe('the list of a bare reactor', () => {
  const extensions = [
    { name: 'decks', display_name: 'Decks', plugins: ['decks.store'] },
    { name: 'theme', plugins: [] },
  ];

  it('puts each plugin under the extension that delivered it', () => {
    const groups = groupPlugins([plugin('decks.store')], extensions);
    expect(groups.map((group) => [group.displayName, group.plugins.length])).toEqual([
      ['Decks', 1],
      ['theme', 0],
    ]);
  });

  it('leaves no plugin out: what no extension delivered comes last', () => {
    const groups = groupPlugins([plugin('mine'), plugin('decks.store')], extensions);
    expect(groups.at(-1)).toMatchObject({ displayName: 'Registered by the host' });
    expect(groups.flatMap((group) => group.plugins.map((entry) => entry.name)).sort()).toEqual([
      'decks.store',
      'mine',
    ]);
  });

  it('counts on and active apart', () => {
    const plugins = [plugin('a'), plugin('b', { activated: false }), plugin('c', { enabled: false })];
    expect(summarize(plugins, extensions.slice(0, 1))).toBe(
      '3 plugins from 1 extension, 2 on, 1 active',
    );
  });
});
