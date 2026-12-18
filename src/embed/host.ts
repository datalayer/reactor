/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The bridge between a host page and the application embedded in it.
 *
 * The application is mounted in the page itself (a shadow root), so the
 * two share one JavaScript context and need no messages between windows:
 * the page sets properties on the element, and listens to its events.
 *
 * - In: `element.context` (values the page passes: its user, the page,
 *   names of its own) and `element.functions` (functions of the page the
 *   application may call, by name). Both are read at each use, so the
 *   newest are used.
 * - Out: DOM events raised on the element, which bubble and cross the
 *   shadow boundary.
 *
 * What the page says is a claim: anybody's page can say anything. An
 * application treats `context` and what `functions` answer as untrusted
 * content, and asks its server for what must be true.
 *
 * @module embed/host
 */

/** A function of the page, as the page gives it. */
export type EmbedHostFunction = (
  args: Record<string, unknown>,
) => unknown | Promise<unknown>;

/** What an embedded application holds of its host page. */
export type EmbedHostBridge = {
  /** What the page passes now. */
  context: () => Record<string, unknown>;
  /** The page's functions, by name: one object, replaced in place, so a holder always sees the newest. */
  functions: Record<string, EmbedHostFunction>;
  /** Raise an event on the element, for the page. */
  emit: (type: string, detail?: unknown) => void;
  /** Call a function of the page; refused in a sentence when the page offers none of that name. */
  call: (name: string, args?: Record<string, unknown>) => Promise<unknown>;
};

/** What the page's side of a bridge is set through: the element's own accessors call these. */
export type EmbedHostState = {
  bridge: EmbedHostBridge;
  getContext: () => Record<string, unknown>;
  setContext: (value: Record<string, unknown> | null | undefined) => void;
  getFunctions: () => Record<string, EmbedHostFunction>;
  setFunctions: (
    value: Record<string, EmbedHostFunction> | null | undefined,
  ) => void;
};

/** A bridge for one element: `emit` dispatches on it. */
export function createEmbedHost(
  target: Pick<EventTarget, 'dispatchEvent'>,
): EmbedHostState {
  let passed: Record<string, unknown> = {};
  const offered: Record<string, EmbedHostFunction> = {};
  const bridge: EmbedHostBridge = {
    context: () => passed,
    functions: offered,
    emit: (type, detail) => {
      target.dispatchEvent(
        new CustomEvent(type, { detail, bubbles: true, composed: true }),
      );
    },
    call: async (name, args = {}) => {
      const fn = Object.prototype.hasOwnProperty.call(offered, name)
        ? offered[name]
        : undefined;
      if (typeof fn !== 'function') {
        throw new Error(`The page offers no function "${name}".`);
      }
      return fn(args);
    },
  };
  return {
    bridge,
    getContext: () => passed,
    setContext: value => {
      passed = { ...(value ?? {}) };
    },
    getFunctions: () => offered,
    setFunctions: value => {
      for (const name of Object.keys(offered)) {
        delete offered[name];
      }
      Object.assign(offered, value ?? {});
    },
  };
}

/**
 * Hand an element's own setters what the page set before it was defined.
 *
 * The loader is `async` and the module is imported after it, so a page
 * that sets `element.functions` right after writing the element sets it on
 * an element not yet upgraded: it becomes an own property, which shadows
 * the class's accessor once the element is defined. Called as the element
 * is constructed. Returns the names adopted.
 */
export function adoptPropertiesSetEarly(
  element: object,
  names: readonly string[],
): string[] {
  const adopted: string[] = [];
  const record = element as Record<string, unknown>;
  for (const name of names) {
    if (Object.prototype.hasOwnProperty.call(element, name)) {
      const value = record[name];
      delete record[name];
      record[name] = value;
      adopted.push(name);
    }
  }
  return adopted;
}
