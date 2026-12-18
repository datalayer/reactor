/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * What is installed, as `reactor plugins list` prints it: each plugin's name,
 * whether it is on, whether it is active, and what it is called.
 *
 * @module PluginsPage
 */

import { Flash, Heading, Label, Link, Text } from '@primer/react';
import { Box } from '@datalayer/primer-addons';
import { groupPlugins, summarize, type PluginGroup, type ServerPlugin } from './plugins';
import { BACKEND_URL, useServer } from './store';

const cell = {
  py: 2,
  pr: 3,
  textAlign: 'left',
  verticalAlign: 'top',
  fontWeight: 'normal',
  borderTop: '1px solid',
  borderColor: 'border.muted',
} as const;

function PluginRow({ plugin }: { plugin: ServerPlugin }) {
  return (
    <Box as="tr">
      <Box as="th" scope="row" sx={cell}>
        <Box sx={{ display: 'flex', gap: 2 }}>
          <Text aria-hidden sx={{ flex: '0 0 20px' }}>
            {plugin.emoji}
          </Text>
          <Box sx={{ minWidth: 0 }}>
            <Text sx={{ fontWeight: 'semibold' }}>{plugin.display_name || plugin.name}</Text>
            <Text
              sx={{
                display: 'block',
                fontFamily: 'mono',
                fontSize: 0,
                color: 'fg.muted',
                overflowWrap: 'anywhere',
              }}
            >
              {plugin.name}
            </Text>
          </Box>
        </Box>
      </Box>
      {/* Two independent facts: a plugin can be switched on and still be
          standing down, waiting for its event. */}
      <Box as="td" sx={cell}>
        <Label variant={plugin.enabled ? 'success' : 'secondary'}>
          {plugin.enabled ? 'on' : 'off'}
        </Label>
      </Box>
      <Box as="td" sx={{ ...cell, pr: 0 }}>
        {/* Nothing for one that is off: it answers nothing until switched on. */}
        {plugin.enabled ? (
          <Label variant={plugin.activated ? 'accent' : 'secondary'}>
            {plugin.activated ? 'active' : 'idle'}
          </Label>
        ) : null}
      </Box>
    </Box>
  );
}

function Group({ group }: { group: PluginGroup }) {
  const id = `extension-${group.name}`;
  return (
    <Box as="section" aria-labelledby={id} sx={{ mt: 5 }}>
      <Heading as="h2" id={id} sx={{ fontSize: 2 }}>
        {group.emoji ? <span aria-hidden>{group.emoji} </span> : null}
        {group.displayName}
        {group.version ? (
          <Text sx={{ ml: 2, fontSize: 0, fontWeight: 'normal', color: 'fg.muted' }}>
            {group.version}
          </Text>
        ) : null}
      </Heading>
      {group.description ? (
        <Text as="p" sx={{ mt: 1, mb: 0, fontSize: 1, color: 'fg.muted' }}>
          {group.description}
        </Text>
      ) : null}
      {group.plugins.length > 0 ? (
        <Box
          as="table"
          aria-labelledby={id}
          sx={{ width: '100%', mt: 2, borderCollapse: 'collapse', fontSize: 1 }}
        >
          <colgroup>
            <col />
            <col style={{ width: 64 }} />
            <col style={{ width: 64 }} />
          </colgroup>
          <thead>
            <tr>
              {['Plugin', 'Switch', 'State'].map((title) => (
                <Box as="th" scope="col" key={title} sx={{ p: 0 }}>
                  <span className="visually-hidden">{title}</span>
                </Box>
              ))}
            </tr>
          </thead>
          <tbody>
            {group.plugins.map((plugin) => (
              <PluginRow key={plugin.name} plugin={plugin} />
            ))}
          </tbody>
        </Box>
      ) : (
        <Text as="p" sx={{ fontSize: 0, color: 'fg.muted' }}>
          No plugin on the server: this extension only has a browser half.
        </Text>
      )}
    </Box>
  );
}

export function PluginsPage() {
  const { plugins, extensions, loaded, error } = useServer();
  return (
    <>
      <Box as="h1" sx={{ m: 0, fontSize: 4, fontWeight: 'bold', lineHeight: 1.5 }}>
        Plugins
      </Box>
      <Text as="p" aria-live="polite" sx={{ mt: 1, mb: 0, color: 'fg.muted' }}>
        {loaded ? summarize(plugins, extensions) : 'Asking the server…'}
      </Text>
      {error ? (
        <Flash variant="danger" role="alert" sx={{ mt: 3 }}>
          {error}
        </Flash>
      ) : null}
      {loaded && plugins.length === 0 && extensions.length === 0 ? (
        <Box sx={{ mt: 4, p: 4, border: '1px solid', borderColor: 'border.default', borderRadius: 2 }}>
          <Text as="p" sx={{ mt: 0 }}>
            Nothing is installed beside this server yet. Install an extension in the same Python
            environment, then restart it:
          </Text>
          <Text as="code" sx={{ fontFamily: 'mono', fontSize: 1 }}>
            pip install datalayer_decks
          </Text>
        </Box>
      ) : null}
      {groupPlugins(plugins, extensions).map((group) => (
        <Group key={group.name} group={group} />
      ))}
      <Text as="p" sx={{ mt: 5, fontSize: 0, color: 'fg.muted' }}>
        The same list in a terminal: <code>reactor plugins list</code>. Everything here goes through
        the <Link href={`${BACKEND_URL}/docs`} inline>management API</Link>.
      </Text>
    </>
  );
}
