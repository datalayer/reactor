/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

// @vitest-environment jsdom

import { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { beforeEach, describe, expect, it } from 'vitest';
import { buildReactorFromPlugins, definePlugin } from '../../index';
import { ReactorScope, registerReactor, useBackendPlugin, useOptionalReactorPlatform, useReactor, useReactorStore, useRegisterReactor } from '../reactor';

describe('useReactor', () => {
  beforeEach(() => {
    registerReactor(null);
  });

  it('keeps a nested application’s platform and backend availability local', () => {
    const host = buildReactorFromPlugins([]);
    const nested = buildReactorFromPlugins([]);
    registerReactor(host);

    function Nested() {
      useReactor(nested, { autoStart: false });
      const register = useRegisterReactor();
      useEffect(() => register(nested, name => name === 'test'), [register]);
      return null;
    }

    function ReadScope({ label }: { label: string }) {
      const platform = useOptionalReactorPlatform();
      const available = useBackendPlugin('test');
      return <div>{label}:{platform === nested ? 'nested' : 'host'}:{String(available)}</div>;
    }

    const container = document.createElement('div');
    const root = createRoot(container);
    try {
      act(() => root.render(
        <>
          <ReadScope label="outside" />
          <ReactorScope><Nested /><ReadScope label="inside" /></ReactorScope>
        </>
      ));
      expect(container.textContent).toBe('outside:host:falseinside:nested:true');
    } finally {
      act(() => root.unmount());
    }
    expect(useReactorStore.getState().reactor).toBe(host);
  });

  it('registers on mount and unregisters on unmount for the same instance', () => {
    const Extension = definePlugin({
      name: '@tests/reactor',
      build() {
        return {};
      },
    });

    const reactor = buildReactorFromPlugins([Extension]);

    function Harness() {
      useReactor(reactor, { autoStart: false });
      return null;
    }

    const container = document.createElement('div');
    let root: Root | null = null;

    try {
      root = createRoot(container);
      const mountedRoot = root;

      act(() => {
        mountedRoot.render(<Harness />);
      });

      expect(useReactorStore.getState().reactor).toBe(reactor);
    } finally {
      const mountedRoot = root;
      if (mountedRoot) {
        act(() => {
          mountedRoot.unmount();
        });
      }
    }

    expect(useReactorStore.getState().reactor).toBeNull();
  });
});
