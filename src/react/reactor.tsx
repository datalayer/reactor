/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import React, {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore,
} from 'react';
import { create, useStore } from 'zustand';
import { ReactorPlatform } from '../core/reactor';
import type { PluginManifest } from '../core/plugin';
import type { ExtensionManifest } from '../core/extension';
import { effect, type ReadonlySignal, type Signal } from '../core/signals';

export type ReactorSlotComponent = {
  slot: string;
  id: string;
  Component: React.ComponentType<Record<string, unknown>>;
  requiredBackendPlugins?: string[];
  /**
   * Where this sits among the slot's components: lower first, unset is 0,
   * and equal orders keep plugin order. Without it a slot renders in the
   * order plugins were listed, which puts a host's own panel wherever its
   * plugin happened to land in the list — after the presets, usually last.
   */
  order?: number;
};

export type ReactorReactOutput = {
  components?: ReactorSlotComponent[];
};

/**
 * The reactor platform and backend availability for an application.
 */
export type ReactorStoreState = {
  reactor: ReactorPlatform | null;
  isBackendPluginAvailable: (pluginName: string) => boolean;
};

const createReactorStore = () => create<ReactorStoreState>(() => ({
  reactor: null,
  isBackendPluginAvailable: () => false,
}));
export const useReactorStore = createReactorStore();
const ReactorScopeContext = createContext(useReactorStore);

/** Give a nested application its own platform and backend availability. */
export function ReactorScope({ children }: { children: React.ReactNode }) {
  const [store] = useState(createReactorStore);
  return <ReactorScopeContext.Provider value={store}>{children}</ReactorScopeContext.Provider>;
}

const unavailableBackendPlugin = () => false;

/** Imperatively register the reactor platform + backend availability. */
export function registerReactor(
  reactor: ReactorPlatform | null,
  isBackendPluginAvailable: (pluginName: string) => boolean = unavailableBackendPlugin,
): void {
  useReactorStore.setState({ reactor, isBackendPluginAvailable });
}

export type UseReactorOptions = {
  /** Start the platform on mount and stop it on unmount. Defaults to `true`. */
  autoStart?: boolean;
  /** Names of backend plugins currently available (used for slot gating). */
  availableBackendPlugins?: string[];
  /** Custom predicate overriding `availableBackendPlugins`. */
  isBackendPluginAvailable?: (pluginName: string) => boolean;
};

/** Register or update the platform for the nearest React scope. */
export function useRegisterReactor(): typeof registerReactor {
  const store = useContext(ReactorScopeContext);
  return useCallback((reactor, isBackendPluginAvailable = unavailableBackendPlugin) => {
    store.setState({ reactor, isBackendPluginAvailable });
  }, [store]);
}

/**
 * Publishes the platform to the nearest ReactorScope or the default store and
 * manages its lifecycle.
 */
export function useReactor(reactor: ReactorPlatform, options: UseReactorOptions = {}): ReactorPlatform {
  const { autoStart = true, availableBackendPlugins, isBackendPluginAvailable } = options;
  const store = useContext(ReactorScopeContext);
  const register = useRegisterReactor();

  const backendAvailability = useMemo(() => {
    if (isBackendPluginAvailable) {
      return isBackendPluginAvailable;
    }
    const set = new Set(availableBackendPlugins ?? []);
    return (pluginName: string) => set.has(pluginName);
  }, [isBackendPluginAvailable, availableBackendPlugins]);

  // Register synchronously on first render so portaled content (which renders
  // outside this subtree) observes a populated reactor immediately.
  useState(() => {
    register(reactor, backendAvailability);
    return null;
  });

  // Keep the store in sync when the reactor or backend availability changes.
  useEffect(() => {
    register(reactor, backendAvailability);
    return () => {
      const current = store.getState();
      if (current.reactor === reactor) {
        register(null, unavailableBackendPlugin);
      }
    };
  }, [reactor, backendAvailability, register, store]);

  // Platform lifecycle.
  useEffect(() => {
    if (!autoStart) {
      return undefined;
    }
    reactor.start();
    return () => {
      reactor.stop();
    };
  }, [autoStart, reactor]);

  return reactor;
}

/**
 * The platform, or `null` when none is registered yet.
 *
 * For a component that legitimately renders *outside* a reactor and wants to
 * read one when there is one — chrome around a workspace, drawn before the
 * workspace has built its platform. Everything else should use
 * {@link useReactorPlatform}, whose throw is a useful error: a slot rendered in
 * a reactor-less tree is nearly always a mistake, and silence would hide it.
 *
 * The hook re-renders when a platform is registered in the current scope.
 */
/** Subscribing to nothing, for a slot read with no platform behind it. */
const NO_SUBSCRIPTION = () => () => {};

export function useOptionalReactorPlatform(): ReactorPlatform | null {
  const store = useContext(ReactorScopeContext);
  return useStore(store, (state) => state.reactor);
}

export function useReactorPlatform(): ReactorPlatform {
  const reactorStore = useOptionalReactorPlatform();
  if (!reactorStore) {
    throw new Error(
      'useReactorPlatform: no reactor store registered. Call useReactor(reactor) (or registerReactor) before using reactor hooks.',
    );
  }
  return reactorStore;
}

/**
 * Subscribe a React component to a reactor `signal` (or `computed`) and return
 * its current value. The component re-renders whenever the signal changes.
 *
 * This is the idiomatic way for one plugin to consume reactive state exposed by
 * another plugin's build output (retrieved via `reactor.getOutput(name)`).
 */
export function useSignalValue<T>(signal: Signal<T> | ReadonlySignal<T>): T {
  return useSyncExternalStore(
    (onStoreChange) => {
      let initialized = false;
      // `effect` tracks the signal on first run and re-runs on every change.
      return effect(() => {
        // Touch `.value` so the effect subscribes to this signal.
        void signal.value;
        if (initialized) {
          onStoreChange();
        } else {
          initialized = true;
        }
      });
    },
    () => signal.peek(),
    () => signal.peek(),
  );
}

function useBackendPluginAvailability(): (pluginName: string) => boolean {
  const store = useContext(ReactorScopeContext);
  return useStore(store, (state) => state.isBackendPluginAvailable);
}

/**
 * Whether one backend plugin is available right now.
 *
 * This is how a plugin acts on an *optional* backend plugin: a required
 * one already gates rendering, so by the time a component runs the answer is
 * yes; an optional one is the plugin's own business, and this is what it
 * asks. Re-renders when the host's answer changes.
 */
export function useBackendPlugin(pluginName: string): boolean {
  const isAvailable = useBackendPluginAvailability();
  return isAvailable(pluginName);
}

/**
 * The manifest of one plugin — how it presents itself, what it needs from the
 * backend, and whether its module has arrived.
 *
 * Defined for a lazy plugin before its module loads, which is the point:
 * a host can list and describe a plugin that is still on the wire.
 */
export function usePluginManifest(name: string): PluginManifest | undefined {
  const reactorPlatform = useReactorPlatform();
  const revision = useSyncExternalStore(reactorPlatform.subscribe, () =>
    reactorPlatform.getRevision(),
  );
  return useMemo(
    // `revision` is the snapshot: metadata changes when a lazy module lands.
    () => reactorPlatform.getManifest(name),
    [reactorPlatform, name, revision],
  );
}

/**
 * The manifest of every plugin the platform knows, in dependency order.
 *
 * Includes lazy plugins that have not loaded, so a plugin list is complete
 * from the first paint rather than growing as modules arrive.
 */
export function usePluginManifests(): PluginManifest[] {
  const reactorPlatform = useReactorPlatform();
  const revision = useSyncExternalStore(reactorPlatform.subscribe, () =>
    reactorPlatform.getRevision(),
  );
  return useMemo(
    () =>
      reactorPlatform
        .listPlugins()
        .map((name) => reactorPlatform.getManifest(name))
        .filter((entry): entry is PluginManifest => Boolean(entry)),
    [reactorPlatform, revision],
  );
}

/**
 * The extensions that delivered plugins, and what each delivered.
 *
 * For hosts that present a plugin list grouped the way it was installed —
 * "Notebooks" with four plugins under it, rather than four peers. The grouping
 * is read from the same manifests the ungrouped list uses, so the two can
 * never disagree.
 */
export function useExtensionManifests(): ExtensionManifest[] {
  const reactorPlatform = useReactorPlatform();
  const revision = useSyncExternalStore(reactorPlatform.subscribe, () =>
    reactorPlatform.getRevision(),
  );
  return useMemo(
    () =>
      reactorPlatform
        .listExtensions()
        .map((name) => reactorPlatform.getExtensionManifest(name))
        .filter((entry): entry is ExtensionManifest => Boolean(entry)),
    [reactorPlatform, revision],
  );
}

/**
 * Plugin manifests grouped by the extension that delivered them.
 *
 * Ungrouped plugins come back under `extension: undefined`, in one bucket at
 * the end — a plugin installed on its own is not an error, and a list that
 * hid it would be lying.
 */
export function useGroupedPluginManifests(): {
  extension?: ExtensionManifest;
  plugins: PluginManifest[];
}[] {
  const extensions = useExtensionManifests();
  const plugins = usePluginManifests();
  return useMemo(() => {
    const byExtension = new Map<string, PluginManifest[]>();
    const loose: PluginManifest[] = [];
    for (const plugin of plugins) {
      if (!plugin.extension) {
        loose.push(plugin);
        continue;
      }
      const bucket = byExtension.get(plugin.extension);
      if (bucket) {
        bucket.push(plugin);
      } else {
        byExtension.set(plugin.extension, [plugin]);
      }
    }
    const groups = extensions
      .filter((extension) => byExtension.has(extension.name))
      .map((extension) => ({
        extension,
        plugins: byExtension.get(extension.name)!,
      }));
    return loose.length > 0 ? [...groups, { plugins: loose }] : groups;
  }, [extensions, plugins]);
}

/**
 * Fire a reactor event when a value changes.
 *
 * The bridge between "the application did something" and "the plugins waiting
 * on it change state" — opening a view, selecting a document, running a
 * command. One event both stands down whatever was waiting to and wakes
 * whatever was waiting for it, so switching views retires the old view's
 * plugins and brings up the new one's in a single call.
 *
 * Firing an event nobody waits on is free, so this can be wired
 * unconditionally rather than guarded.
 *
 * ```tsx
 * useReactorEvent(onView(activeViewType));
 * ```
 */
/** What `GET /plugins/state` answers. */
export type BackendPluginState = {
  revision: number;
  plugins: { name: string; enabled: boolean; activated: boolean }[];
};

export type BackendPluginStreamOptions = {
  /** Fall back to polling this often when the stream is unavailable, in ms. */
  pollMs?: number;
  /** Called with every snapshot, for a host that draws the backend list. */
  onState?: (state: BackendPluginState) => void;
};

/**
 * Follow a Reactor backend's plugins, and let this platform's activation
 * follow with them.
 *
 * The browser half of cross-tier activation. `requiredBackendPlugins` has
 * always gated rendering; this is what makes a frontend plugin actually stand
 * down when the server plugin it needs is switched off, and come back when it
 * returns — see `setBackendPlugins`.
 *
 * ```tsx
 * useBackendPluginStream('http://localhost:8799');
 * ```
 *
 * Two properties worth knowing, both deliberate:
 *
 * - **A dropped connection is not a server saying no.** The last known state is
 *   kept, and nothing is torn down because the network blinked. Tearing plugins
 *   down on a disconnect would be the same mistake as a backend refusing to
 *   start because no browser had loaded yet.
 * - **Polling is correct.** The stream is an optimisation over
 *   `GET /plugins/state`, and the fallback is the same code path with a timer,
 *   so a deployment that cannot hold a connection open loses latency and
 *   nothing else.
 */
export function useBackendPluginStream(
  backendUrl: string | undefined,
  options: BackendPluginStreamOptions = {},
): void {
  const { pollMs = 5000, onState } = options;
  // Normalised once, so a caller passing a trailing slash does not produce
  // `http://host//plugins/state` — which works, and then differs from the
  // un-slashed form in every log, cache key and comparison downstream.
  const backend = backendUrl?.replace(/\/+$/, '');
  const reactor = useOptionalReactorPlatform();
  // Read through a ref so that a caller passing an inline `onState` does not
  // tear the connection down on every render.
  const onStateRef = useRef(onState);
  onStateRef.current = onState;

  useEffect(() => {
    if (!backend || !reactor) {
      return;
    }
    let cancelled = false;
    let lastRevision = -1;

    const apply = (state: BackendPluginState) => {
      if (cancelled || state.revision === lastRevision) {
        return;
      }
      lastRevision = state.revision;
      onStateRef.current?.(state);
      void reactor.setBackendPlugins(
        state.plugins.filter((plugin) => plugin.enabled).map((plugin) => plugin.name),
      );
    };

    // The first answer comes from a plain request rather than from the stream,
    // so a host is in step even where EventSource is unavailable.
    const poll = () =>
      fetch(`${backend}/plugins/state`)
        .then((response) => (response.ok ? response.json() : undefined))
        .then((state) => state && apply(state as BackendPluginState))
        .catch(() => {
          // Unreachable is not "said no". Keep what we last knew.
        });

    void poll();

    if (typeof EventSource === 'undefined') {
      const timer = setInterval(poll, pollMs);
      return () => {
        cancelled = true;
        clearInterval(timer);
      };
    }

    const source = new EventSource(`${backend}/events/stream`);
    source.onmessage = (message) => {
      try {
        apply(JSON.parse(message.data) as BackendPluginState);
      } catch {
        // A malformed frame is one frame, not a reason to stop listening.
      }
    };
    // EventSource reconnects on its own; the poll is what closes the gap while
    // it is down, since a change during the outage has no event to replay.
    const timer = setInterval(poll, pollMs);

    return () => {
      cancelled = true;
      clearInterval(timer);
      source.close();
    };
  }, [backend, reactor, pollMs]);
}

export function useReactorEvent(event: string | undefined): void {
  const reactorPlatform = useReactorPlatform();
  useEffect(() => {
    if (!event) {
      return;
    }
    void reactorPlatform.fire(event);
  }, [reactorPlatform, event]);
}

export type ReactorSlotProps = {
  slot: string;
  props?: Record<string, unknown>;
};

/**
 * What would render in a slot, right now.
 *
 * `ReactorSlot` renders them; this answers the question a host asks *before*
 * rendering — is there anything here at all? A sidebar column, a toolbar
 * separator, a whole panel: chrome that should not be drawn around nothing.
 * Without this a host has to guess, and guessing means drawing an empty frame
 * whenever no plugin happens to fill the slot.
 *
 * Enabled plugins only, and only those whose required backend plugins are
 * available — the same test `ReactorSlot` applies, so the two never disagree.
 */
/**
 * What is contributed to a slot, or nothing when no platform is registered.
 *
 * The tolerant twin of {@link useSlotComponents}, for chrome that may render
 * before the workspace inside it has built its reactor.
 */
export function useOptionalSlotComponents(slot: string): ReactorSlotComponent[] {
  const reactorPlatform = useOptionalReactorPlatform();
  const slots = useSlotComponentsFrom(reactorPlatform, slot);
  return slots;
}

export function useSlotComponents(slot: string): ReactorSlotComponent[] {
  const reactorPlatform = useReactorPlatform();
  return useSlotComponentsFrom(reactorPlatform, slot);
}

function useSlotComponentsFrom(
  reactorPlatform: ReactorPlatform | null,
  slot: string,
): ReactorSlotComponent[] {
  const isBackendPluginAvailable = useBackendPluginAvailability();
  const snapshot = useSyncExternalStore(
    // A hook cannot be skipped, so with no platform this subscribes to nothing
    // and reports a constant — and re-runs when one is registered, because the
    // store holding it is what this component read to get here.
    reactorPlatform ? reactorPlatform.subscribe : NO_SUBSCRIPTION,
    () => (reactorPlatform ? reactorPlatform.getRevision() : -1),
  );

  return useMemo(() => {
    const out: ReactorSlotComponent[] = [];
    if (!reactorPlatform) {
      // Nothing registered yet. Chrome drawn around a workspace renders before
      // the workspace has built its platform, and an empty slot is the honest
      // answer until it has.
      return out;
    }

    function hasRequiredBackendPlugins(requiredPlugins: string[]): boolean {
      return requiredPlugins.every((pluginName) => isBackendPluginAvailable(pluginName));
    }

    for (const pluginName of reactorPlatform.listPlugins()) {
      if (!reactorPlatform.isEnabled(pluginName)) {
        continue;
      }

      const backendRequirements = reactorPlatform.getRequiredBackendPlugins(pluginName);
      if (!hasRequiredBackendPlugins(backendRequirements)) {
        continue;
      }

      const output = reactorPlatform.getOutput<ReactorReactOutput>(pluginName);
      for (const component of output?.components ?? []) {
        const componentBackendRequirements = component.requiredBackendPlugins ?? [];
        if (component.slot === slot && hasRequiredBackendPlugins(componentBackendRequirements)) {
          out.push(component);
        }
      }
    }
    // Stable: an `order` moves a component, and unordered ones keep the plugin
    // order they always had.
    return out
      .map((component, index) => ({ component, index }))
      .sort(
        (a, b) =>
          (a.component.order ?? 0) - (b.component.order ?? 0) || a.index - b.index,
      )
      .map((entry) => entry.component);
  }, [reactorPlatform, slot, snapshot, isBackendPluginAvailable]);
}

export function ReactorSlot({ slot, props = {} }: ReactorSlotProps) {
  // Tolerant, because a slot is legitimately rendered by chrome around a
  // workspace — outside the reactor, and before it exists. An empty slot is
  // the right answer then, and it fills in when a platform registers.
  const components = useOptionalSlotComponents(slot);

  return (
    <>
      {components.map((entry) => {
        const Component = entry.Component;
        return <Component key={`${entry.slot}:${entry.id}`} {...props} />;
      })}
    </>
  );
}
