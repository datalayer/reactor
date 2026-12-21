/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The page a bare `reactor` serves, built into the Python package.
 *
 * The output lands under `reactor/share/datalayer/reactor/apps/reactor`: inside
 * the package, so `find_ui` has it in a wheel and in a checkout alike.
 *
 * The reactor and its plugins are bundled from the source beside this app, not
 * from a `lib/` built earlier or a published copy: the page always shows the
 * reactor it ships with.
 */

import fs from 'node:fs';
import path from 'node:path';

import { defineConfig } from '@rsbuild/core';
import { pluginReact } from '@rsbuild/plugin-react';

const HERE = import.meta.dirname;
const ROOT = path.resolve(HERE, '../..');

/**
 * A file of an installed package: from this app's own `node_modules`, else from
 * the nearest one above it (a workspace hoists everything).
 */
const installed = (file: string): string => {
  for (let directory = HERE; ; directory = path.dirname(directory)) {
    const candidate = path.join(directory, 'node_modules', file);
    if (fs.existsSync(candidate)) {
      return candidate;
    }
    if (directory === path.dirname(directory)) {
      throw new Error(`${file} is not installed: run npm install in ${HERE}`);
    }
  }
};

export default defineConfig({
  plugins: [pluginReact()],
  source: {
    entry: { index: './src/main.tsx' },
    define: {
      // Empty when built: the Python host serves this page and the API from
      // one origin. In development Rsbuild is here and the server there.
      __REACTOR_BACKEND_URL__: JSON.stringify(
        process.env.REACTOR_BACKEND_URL ??
          (process.env.NODE_ENV === 'production' ? '' : 'http://localhost:8787'),
      ),
    },
  },
  html: { title: 'Datalayer Reactor' },
  resolve: {
    // Not tsconfig's `paths`, which point the type checker at `lib/*.d.ts`.
    aliasStrategy: 'prefer-alias',
    alias: {
      // One copy of each, whoever asks: the plugins are compiled from their
      // own directories, and a second React, Primer or theme store is a second
      // set of contexts nobody provides.
      react$: installed('react/index.js'),
      'react/jsx-runtime$': installed('react/jsx-runtime.js'),
      'react/jsx-dev-runtime$': installed('react/jsx-dev-runtime.js'),
      'react-dom$': installed('react-dom/index.js'),
      'react-dom/client$': installed('react-dom/client.js'),
      '@primer/react$': installed('@primer/react/lib-esm/index.js'),
      '@primer/react/experimental$': installed('@primer/react/lib-esm/experimental/index.js'),
      '@primer/octicons-react$': installed('@primer/octicons-react/dist/index.esm.mjs'),
      'styled-components$': installed('styled-components/dist/styled-components.browser.esm.js'),
      zustand$: installed('zustand/esm/index.mjs'),
      '@datalayer/primer-addons': installed('@datalayer/primer-addons'),
      '@datalayer/reactor/react$': path.resolve(ROOT, 'src/react/index.ts'),
      '@datalayer/reactor$': path.resolve(ROOT, 'src/index.ts'),
      '@datalayer/reactor-commands$': path.resolve(ROOT, 'plugins/commands/src/index.tsx'),
      '@datalayer/reactor-manager$': path.resolve(ROOT, 'plugins/manager/src/index.tsx'),
    },
  },
  tools: {
    rspack: {
      resolve: {
        // The sources above live outside this app; what they import is
        // looked for beside them first, then among this app's dependencies.
        modules: ['node_modules', path.join(HERE, 'node_modules')],
      },
    },
  },
  server: { port: 5187 },
  output: {
    distPath: { root: '../../reactor/share/datalayer/reactor/apps/reactor' },
    cleanDistPath: true,
    assetPrefix: '/',
    // Served to one person from their own machine, shipped in every wheel.
    sourceMap: false,
  },
});
