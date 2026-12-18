/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The page a bare `reactor` serves: what the server runs, and the plugins
 * manager to switch it.
 *
 * It names no extension. The browser halves of installed extensions are not
 * loaded either: each is written for an application with its own layout, and
 * this page is about what is installed, not a place to run it all at once.
 *
 * @module App
 */

import { useMemo } from 'react';
import { LinkButton } from '@primer/react';
import { Box } from '@datalayer/primer-addons';
import { AppearancePlugin, ThemePlugin } from '@datalayer/primer-addons/lib/reactor';
import { buildReactorFromPlugins, configurePlugin } from '@datalayer/reactor';
import { ReactorSlot, useBackendPluginStream, useReactor } from '@datalayer/reactor/react';
import { CommandsPlugin } from '@datalayer/reactor-commands';
import { PluginsManagerPlugin } from '@datalayer/reactor-manager';
import { PluginsPage } from './PluginsPage';
import { ServerPluginsPlugin } from './ServerPluginsPlugin';
import { BACKEND_URL, useServer } from './store';

function createReactor() {
  return buildReactorFromPlugins([
    configurePlugin(PluginsManagerPlugin, { title: 'In this page' }),
    ServerPluginsPlugin,
    CommandsPlugin,
    ThemePlugin,
    AppearancePlugin,
  ]);
}

export default function App() {
  const reactor = useMemo(createReactor, []);
  useReactor(reactor);
  // Every change on the server, whoever made it: a switch here, another tab,
  // `reactor plugins disable` in a terminal.
  useBackendPluginStream(BACKEND_URL, { onState: () => void useServer.getState().refresh() });
  return (
    <>
      <ReactorSlot slot="root" />
      <Box
        as="header"
        sx={{
          display: 'flex',
          alignItems: 'center',
          gap: 3,
          px: 3,
          py: 2,
          borderBottom: '1px solid',
          borderColor: 'border.default',
          bg: 'canvas.subtle',
        }}
      >
        <Box sx={{ fontWeight: 'bold' }}>
          <span aria-hidden>⚛️ </span>Datalayer Reactor
        </Box>
        <Box sx={{ flex: 1 }} />
        <LinkButton size="small" href={`${BACKEND_URL}/docs`}>
          API
        </LinkButton>
        <ReactorSlot slot="header" />
      </Box>
      <Box sx={{ display: 'flex', flexDirection: ['column', 'column', 'row'] }}>
        <Box as="main" sx={{ flex: '1 1 auto', minWidth: 0, px: [3, 3, 5], py: 4 }}>
          <Box sx={{ maxWidth: 880, mx: 'auto' }}>
            <PluginsPage />
          </Box>
        </Box>
        <Box
          as="aside"
          aria-label="Plugins manager"
          sx={{
            flex: ['0 0 auto', '0 0 auto', '0 0 320px'],
            minWidth: 0,
            p: 3,
            borderLeft: ['none', 'none', '1px solid'],
            borderTop: ['1px solid', '1px solid', 'none'],
            borderColor: 'border.default',
            position: ['static', 'static', 'sticky'],
            top: 0,
            alignSelf: ['stretch', 'stretch', 'flex-start'],
            height: ['auto', 'auto', '100dvh'],
            overflowY: ['visible', 'visible', 'auto'],
          }}
        >
          <ReactorSlot slot="sidebar" />
        </Box>
      </Box>
    </>
  );
}
