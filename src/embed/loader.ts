/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The loader: the one script a host page writes to embed a Reactor
 * application.
 *
 * A classic script of about a kilobyte, with no dependency. It imports the
 * application's module from beside itself; that module defines the custom
 * element ({@link defineEmbedElement}) and imports what it needs in turn.
 * A host writes one script tag, `async`, and no `type="module"`.
 *
 * Until the module arrives, each inline element holds a skeleton, in the
 * light DOM: the element's shadow root hides it the moment the module
 * defines the element. When the module does not load, each element says so
 * in a sentence, and the console once.
 *
 * It registers no global of its own. It reads no configuration and holds no
 * credential: the element does the reading, from the server that decides.
 *
 * An application's build writes the loader with {@link embedLoaderSource}:
 * the text of {@link runEmbedLoader}, called with the application's
 * options. The function is self-contained for that reason: it names nothing
 * outside its own body but the browser's globals.
 *
 * @module embed/loader
 */

/** What an application's loader is written with. */
export type EmbedLoaderOptions = {
  /** The custom element's name. */
  tag: string;
  /** The application's module, beside the loader: `my-app-main.js`. */
  module: string;
  /** What the application is called in the sentences a person reads: `the agent`. `the application` by default. */
  noun?: string;
  /**
   * The attribute that says how the element sits in the page, and its
   * value for an element drawn in place. An element in any other mode gets
   * no skeleton: it draws nothing in the page until it opens. `mode` and
   * `inline` by default.
   */
  modeAttribute?: string;
  inlineMode?: string;
  /** The attribute naming an inline element's height in pixels, and the height without it. `height` and 480 by default. */
  heightAttribute?: string;
  height?: number;
  /**
   * Globals the module needs declared before it is evaluated, set only
   * when the page has none of that name: a bundled dependency that assigns
   * to a bare global at the top of an ES module.
   */
  globals?: Record<string, unknown>;
};

/** The attribute a loader's skeleton carries; the element removes what carries it. */
export const EMBED_SKELETON_ATTRIBUTE = 'data-reactor-embed-skeleton';

/**
 * Run the loader in the page. Self-contained: see the module's words.
 */
export function runEmbedLoader(options: EmbedLoaderOptions): void {
  const tag = options.tag;
  const noun = options.noun || 'the application';
  const modeAttribute = options.modeAttribute || 'mode';
  const inlineMode = options.inlineMode || 'inline';
  const heightAttribute = options.heightAttribute || 'height';
  const SKELETON = 'data-reactor-embed-skeleton';
  const LOADED = 'data-reactor-embed-loader';
  const script = document.currentScript as HTMLScriptElement | null;
  if (!script || !script.src) {
    console.error(
      `${tag}: the script has to be loaded by a script tag with a src, so it knows where its module is.`,
    );
    return;
  }
  // The same tag pasted twice: the first one loads, the others do nothing.
  const root = document.documentElement;
  const loaded = (root.getAttribute(LOADED) || '').split(' ');
  if (loaded.indexOf(tag) >= 0) {
    return;
  }
  root.setAttribute(LOADED, loaded.concat(tag).join(' ').trim());
  const scope = window as unknown as Record<string, unknown>;
  const globals = options.globals || {};
  for (const name of Object.keys(globals)) {
    if (scope[name] === undefined) {
      scope[name] = globals[name];
    }
  }
  const style = document.createElement('style');
  if (script.nonce) {
    style.nonce = script.nonce;
  }
  style.textContent =
    '@keyframes reactor-embed-pulse{0%,100%{opacity:1}50%{opacity:.45}}' +
    `[${SKELETON}]>span{display:block;height:14px;border-radius:6px;background:#eaeef2;animation:reactor-embed-pulse 1.4s ease-in-out infinite}` +
    `@media (prefers-reduced-motion:reduce){[${SKELETON}]>span{animation:none}}`;
  document.head.appendChild(style);
  const placeholder = (element: Element): void => {
    const mode = element.getAttribute(modeAttribute);
    if (
      element.shadowRoot ||
      (mode && mode !== inlineMode) ||
      element.querySelector(`:scope > [${SKELETON}]`)
    ) {
      return;
    }
    const height = Number.parseInt(
      element.getAttribute(heightAttribute) || '',
      10,
    );
    const box = document.createElement('div');
    box.setAttribute(SKELETON, '');
    box.setAttribute('role', 'status');
    box.setAttribute('aria-busy', 'true');
    box.setAttribute('aria-label', `Loading ${noun}`);
    box.style.cssText =
      'display:flex;flex-direction:column;gap:12px;padding:16px;border:1px solid #d0d7de;border-radius:12px;background:#fff;' +
      `min-height:${Number.isFinite(height) && height > 0 ? height : options.height || 480}px;box-sizing:border-box`;
    for (const width of ['40%', '72%', '58%', '64%']) {
      const bar = document.createElement('span');
      bar.style.width = width;
      box.appendChild(bar);
    }
    element.appendChild(box);
  };
  document.querySelectorAll(tag).forEach(placeholder);
  // Elements a page adds while the module is on its way get one too.
  const watch = new MutationObserver(records => {
    for (const record of records) {
      record.addedNodes.forEach(node => {
        if (node instanceof Element) {
          if (node.localName === tag) {
            placeholder(node);
          }
          node.querySelectorAll(tag).forEach(placeholder);
        }
      });
    }
  });
  watch.observe(root, { childList: true, subtree: true });
  const main = new URL(options.module, script.src).href;
  import(/* @vite-ignore */ /* webpackIgnore: true */ main)
    .finally(() => watch.disconnect())
    .catch((error: unknown) => {
      const reason = error instanceof Error ? error.message : String(error);
      const subject = noun.charAt(0).toUpperCase() + noun.slice(1);
      const sentence = `${subject} could not be loaded: ${main} did not load (${reason}).`;
      console.error(`${tag}: ${sentence}`);
      document.querySelectorAll(tag).forEach(element => {
        if (element.shadowRoot) {
          return;
        }
        const said = document.createElement('p');
        said.textContent = sentence;
        element.attachShadow({ mode: 'open' }).appendChild(said);
      });
    });
}

/**
 * The loader as the text of a classic script, for an application's build
 * to write beside its module (and minify): {@link runEmbedLoader} called
 * with `options`. Refused when an option is not what a loader can carry.
 */
export function embedLoaderSource(options: EmbedLoaderOptions): string {
  if (!/^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$/.test(options.tag)) {
    throw new Error(
      `"${options.tag}" is not a custom element's name: lower case, with a hyphen.`,
    );
  }
  if (!/^[A-Za-z0-9._-]+\.m?js$/.test(options.module)) {
    throw new Error(
      `"${options.module}" is not a module beside the loader: a file name ending in .js.`,
    );
  }
  // `<` written as an escape: the text can be inlined in a page.
  const said = JSON.stringify(options).replace(/</g, '\\u003c');
  return `(${runEmbedLoader.toString()})(${said});\n`;
}
