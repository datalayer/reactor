/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The custom element an embedded Reactor application is mounted in.
 *
 * {@link ReactorEmbedElement} is the base: an open shadow root, the
 * application's stylesheet linked inside it (so nothing of its styles
 * reaches the page and nothing of the page's reaches it), a React root in
 * it, the host bridge (`context`, `functions`, events) and a sentence said
 * in place when the application cannot be shown.
 *
 * {@link defineEmbedElement} defines an element from a function that
 * returns the React tree to mount: enough for most applications. An
 * application with more to do (frames, tokens, several sources) extends
 * the base class itself.
 *
 * No member is named after an attribute an application is likely to have:
 * React sets a prop as a property once the element is defined, and a
 * method of that name would be overwritten by a string. The base's own
 * members start with `embed`, but for the two a page sets: `context` and
 * `functions`.
 *
 * @module embed/element
 */

import type { ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import {
  adoptPropertiesSetEarly,
  createEmbedHost,
  type EmbedHostBridge,
  type EmbedHostFunction,
  type EmbedHostState,
} from './host';
import { EMBED_SKELETON_ATTRIBUTE } from './loader';
import { EMBED_TAG_NAME } from './tag';

/** `HTMLElement`, or a stand-in where there is none (a server render): the class is then never defined. */
const ElementBase: typeof HTMLElement =
  typeof HTMLElement === 'undefined'
    ? (class {} as unknown as typeof HTMLElement)
    : HTMLElement;

/** The properties a page may set on every embed element before it is defined. */
export const EMBED_HOST_PROPERTIES = ['context', 'functions'] as const;

/** The base of an embedded application's element. */
export class ReactorEmbedElement extends ElementBase {
  /** The React root in the shadow root, while the application is mounted. */
  protected embedRoot: Root | null = null;
  private readonly embedHostState: EmbedHostState;
  /** Set once the element has entered a page: attributes parsed with it are read then, not one by one. */
  private embedEntered = false;

  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.embedHostState = createEmbedHost(this);
    adoptPropertiesSetEarly(this, this.embedProperties());
  }

  /** The properties adopted when set before the element was defined; a subclass adds its own. */
  protected embedProperties(): readonly string[] {
    return EMBED_HOST_PROPERTIES;
  }

  /** The stylesheet linked in the shadow root; none unless a subclass names one. */
  protected embedStylesheetUrl(): string {
    return '';
  }

  /** The CSS written in the shadow root beside the stylesheet. */
  protected embedCss(_extra?: string): string {
    return _extra ?? '';
  }

  /** What the application holds of its page. */
  protected get embedHost(): EmbedHostBridge {
    return this.embedHostState.bridge;
  }

  /** The values the page passes. */
  get context(): Record<string, unknown> {
    return this.embedHostState.getContext();
  }

  set context(value: Record<string, unknown>) {
    this.embedHostState.setContext(value);
  }

  /** The page's functions the application may call, by name. */
  get functions(): Record<string, EmbedHostFunction> {
    return this.embedHostState.getFunctions();
  }

  set functions(value: Record<string, EmbedHostFunction>) {
    this.embedHostState.setFunctions(value);
  }

  connectedCallback(): void {
    // The loader's skeleton is no longer seen under the shadow root: it goes.
    this.querySelectorAll(`:scope > [${EMBED_SKELETON_ATTRIBUTE}]`).forEach(
      node => node.remove(),
    );
    this.embedEntered = true;
    this.embedConnected();
  }

  disconnectedCallback(): void {
    this.embedEntered = false;
    this.embedDisconnected();
    this.embedUnmount();
  }

  attributeChangedCallback(
    name: string,
    before: string | null,
    after: string | null,
  ): void {
    if (!this.embedEntered || before === after) {
      return;
    }
    this.embedAttributeChanged(name, before, after);
  }

  /** The element entered a page. */
  protected embedConnected(): void {}

  /** The element left its page; the application is unmounted after this. */
  protected embedDisconnected(): void {}

  /** An observed attribute changed while the element is in a page. */
  protected embedAttributeChanged(
    _name: string,
    _before: string | null,
    _after: string | null,
  ): void {}

  /** Unmount the application. */
  protected embedUnmount(): void {
    this.embedRoot?.unmount();
    this.embedRoot = null;
  }

  /** Empty the shadow root and write its stylesheet and CSS again: what anything drawn starts from. */
  protected embedReset(extraCss?: string): ShadowRoot {
    const shadow = this.shadowRoot as ShadowRoot;
    this.embedUnmount();
    shadow.replaceChildren();
    const stylesheet = this.embedStylesheetUrl();
    if (stylesheet) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = stylesheet;
      shadow.appendChild(link);
    }
    const css = this.embedCss(extraCss);
    if (css) {
      const style = document.createElement('style');
      style.textContent = css;
      shadow.appendChild(style);
    }
    return shadow;
  }

  /** Say a sentence in place of the application, as text. */
  protected embedSay(text: string, className = 'reactor-embed-said'): void {
    const shadow = this.embedReset();
    const note = document.createElement('p');
    note.className = className;
    note.setAttribute('role', 'status');
    note.textContent = text;
    shadow.appendChild(note);
  }

  /**
   * Mount a React tree in the shadow root, on a fresh mount point.
   * `wrap` is given the shadow root, for a tree that needs it (a style
   * manager, a portal's container).
   */
  protected embedRender(
    tree: ReactNode | ((shadow: ShadowRoot, mount: HTMLElement) => ReactNode),
    options: { css?: string; className?: string } = {},
  ): void {
    const shadow = this.embedReset(options.css);
    const mount = document.createElement('div');
    mount.className = options.className ?? 'reactor-embed-root';
    shadow.appendChild(mount);
    this.embedRoot = createRoot(mount);
    this.embedRoot.render(
      typeof tree === 'function' ? tree(shadow, mount) : tree,
    );
  }
}

/** What an application's function is given to draw from. */
export type EmbedApplicationContext = {
  /** The element. */
  element: ReactorEmbedElement;
  /** Its observed attributes now, by name; `null` for one not written. */
  attributes: Record<string, string | null>;
  /** The host page: what it passes, its functions, events raised to it. */
  host: EmbedHostBridge;
  /** The shadow root the tree is mounted in. */
  shadow: ShadowRoot;
  /** Aborted when the element leaves the page or is drawn again. */
  signal: AbortSignal;
};

export type DefineEmbedElementOptions = {
  /** The element's name. */
  tag: string;
  /** The attributes the element reads; a change draws it again. */
  attributes?: readonly string[];
  /** A stylesheet linked in the shadow root: the application's own. */
  stylesheet?: string;
  /** CSS written in the shadow root. */
  css?: string;
  /**
   * The React tree to mount, from the element's attributes and its host.
   * May be asynchronous (a configuration read first). What it throws is
   * said in place, as a sentence.
   */
  application: (
    context: EmbedApplicationContext,
  ) => ReactNode | Promise<ReactNode>;
};

/**
 * Define an embedded application's element, once. Returns its class, or
 * `undefined` where there is no `customElements` (a server render); a
 * second call for the same tag returns the class already defined.
 */
export function defineEmbedElement(
  options: DefineEmbedElementOptions,
): CustomElementConstructor | undefined {
  if (typeof window === 'undefined' || !('customElements' in window)) {
    return undefined;
  }
  if (!EMBED_TAG_NAME.test(options.tag)) {
    throw new Error(
      `"${options.tag}" is not a custom element's name: lower case, with a hyphen.`,
    );
  }
  const existing = customElements.get(options.tag);
  if (existing) {
    return existing;
  }
  const observed = [...(options.attributes ?? [])];

  class DefinedEmbedElement extends ReactorEmbedElement {
    static get observedAttributes(): string[] {
      return observed;
    }

    private embedDrawing: AbortController | null = null;

    protected override embedStylesheetUrl(): string {
      return options.stylesheet ?? '';
    }

    protected override embedCss(extra?: string): string {
      return `${options.css ?? ''}${extra ?? ''}`;
    }

    protected override embedConnected(): void {
      void this.embedDraw();
    }

    protected override embedDisconnected(): void {
      this.embedDrawing?.abort();
      this.embedDrawing = null;
    }

    protected override embedAttributeChanged(): void {
      void this.embedDraw();
    }

    private async embedDraw(): Promise<void> {
      this.embedDrawing?.abort();
      const drawing = new AbortController();
      this.embedDrawing = drawing;
      const attributes: Record<string, string | null> = {};
      for (const name of observed) {
        attributes[name] = this.getAttribute(name);
      }
      try {
        const tree = await options.application({
          element: this,
          attributes,
          host: this.embedHost,
          shadow: this.shadowRoot as ShadowRoot,
          signal: drawing.signal,
        });
        // A later draw wins over an earlier one still in flight.
        if (drawing.signal.aborted || !this.isConnected) {
          return;
        }
        this.embedRender(tree);
      } catch (error) {
        if (drawing.signal.aborted || !this.isConnected) {
          return;
        }
        this.embedSay(
          `${options.tag}: ${error instanceof Error ? error.message : String(error)}`,
        );
      }
    }
  }

  customElements.define(options.tag, DefinedEmbedElement);
  return DefinedEmbedElement;
}
