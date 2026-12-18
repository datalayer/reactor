/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The server's plugins, as this page last saw them.
 *
 * A store rather than component state because two things draw it: the list in
 * the page and the switches in the plugins manager.
 *
 * @module store
 */

import { create } from 'zustand';
import type { ServerExtension, ServerPlugin } from './plugins';

export const BACKEND_URL: string = __REACTOR_BACKEND_URL__ || window.location.origin;

export type ServerState = {
  plugins: ServerPlugin[];
  extensions: ServerExtension[];
  /** Whether the server has answered once. */
  loaded: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  toggle: (name: string, enabled: boolean) => Promise<void>;
};

async function ask<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BACKEND_URL}${path}`, init);
  if (!response.ok) {
    // The API says why in `detail`; the status alone would not.
    const body = (await response.json().catch(() => ({}))) as { detail?: unknown };
    throw new Error(
      typeof body.detail === 'string' ? body.detail : `${path} answered ${response.status}`,
    );
  }
  return (await response.json()) as T;
}

const message = (caught: unknown) =>
  caught instanceof Error ? caught.message : 'The server did not answer';

export const useServer = create<ServerState>((set, get) => ({
  plugins: [],
  extensions: [],
  loaded: false,
  error: null,

  async refresh() {
    try {
      const [plugins, extensions] = await Promise.all([
        ask<ServerPlugin[]>('/plugins'),
        ask<ServerExtension[]>('/extensions'),
      ]);
      set({ plugins, extensions, loaded: true, error: null });
    } catch (caught) {
      set({ error: message(caught) });
    }
  },

  async toggle(name, enabled) {
    let refused: string | null = null;
    try {
      await ask(`/plugins/${encodeURIComponent(name)}/toggle`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ enabled }),
      });
    } catch (caught) {
      refused = message(caught);
    }
    // Read back rather than assumed: switching one plugin off takes down what
    // depends on it. A refusal stays on screen after the list is current.
    await get().refresh();
    if (refused) {
      set({ error: refused });
    }
  },
}));
