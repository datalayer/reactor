/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import React from 'react';
import { createRoot } from 'react-dom/client';
import { ThemedProvider, useThemeStore } from '@datalayer/primer-addons';
import App from './App';
import './styles.css';

/** Opens in the metal theme, dark, once; then the choice in the menu holds. */
const DEFAULT_THEME_APPLIED = 'datalayer-reactor-default-theme';

if (window.localStorage.getItem(DEFAULT_THEME_APPLIED) !== 'metal-dark') {
  const theme = useThemeStore.getState();
  theme.setTheme('metal', false);
  theme.setColorMode('dark');
  window.localStorage.setItem(DEFAULT_THEME_APPLIED, 'metal-dark');
}

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ThemedProvider useStore={useThemeStore}>
      <App />
    </ThemedProvider>
  </React.StrictMode>,
);
