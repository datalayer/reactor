/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The tag a host page writes to embed a Reactor application: one script
 * and one custom element.
 *
 *   <script src="https://apps.example/embed/my-app.js" async></script>
 *   <my-app plan="pro"></my-app>
 *
 * The script is the loader ({@link embedLoaderSource}); the element is the
 * application's ({@link defineEmbedElement}). The element's attributes say
 * which application and how it is configured. A tag is public: anybody
 * reads a page's source, so no attribute is a secret. What a visitor may
 * do is decided by the server the application talks to, which checks the
 * page's origin itself.
 *
 * Pure: nothing here touches the DOM.
 *
 * @module embed/tag
 */

/** A custom element's name: lower case, a hyphen in it, as HTML asks. */
export const EMBED_TAG_NAME = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$/;

/** An attribute's name, as a tag writes one. */
export const EMBED_ATTRIBUTE_NAME = /^[a-z][a-z0-9-]*$/;

/** A value written between double quotes in a tag: nothing in it closes the attribute or the tag. */
export function escapeEmbedAttribute(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

/** What a snippet is written from. */
export type EmbedSnippetOptions = {
  /** The loader's address. */
  script: string;
  /** The element's name. */
  tag: string;
  /**
   * The element's attributes, in the order they are written. One with no
   * value (`undefined`, `''`) is left out.
   */
  attributes?: ReadonlyArray<readonly [string, string | undefined]>;
  /** Lines written before the script: HTML comments a host should read. */
  notes?: readonly string[];
  /** The nonce a page with a strict Content-Security-Policy gives its scripts. */
  nonce?: string;
};

/**
 * The snippet a host pastes: the script tag, then the element. A tag or an
 * attribute that is not a name is refused: a snippet is never written from
 * something that could close it.
 */
export function embedSnippet(options: EmbedSnippetOptions): string {
  if (!EMBED_TAG_NAME.test(options.tag)) {
    throw new Error(
      `"${options.tag}" is not a custom element's name: lower case, with a hyphen.`,
    );
  }
  const written = (options.attributes ?? [])
    .filter((entry): entry is readonly [string, string] => Boolean(entry[1]))
    .map(([name, value]) => {
      if (!EMBED_ATTRIBUTE_NAME.test(name)) {
        throw new Error(`"${name}" is not an attribute's name.`);
      }
      return ` ${name}="${escapeEmbedAttribute(value)}"`;
    })
    .join('');
  const nonce = options.nonce
    ? ` nonce="${escapeEmbedAttribute(options.nonce)}"`
    : '';
  return [
    ...(options.notes ?? []),
    `<script src="${escapeEmbedAttribute(options.script)}"${nonce} async></script>`,
    `<${options.tag}${written}></${options.tag}>`,
  ].join('\n');
}

/** What a page with a strict Content-Security-Policy must allow for an embed. */
export type EmbedCsp = {
  'script-src': string[];
  'style-src': string[];
  'connect-src': string[];
  'frame-src': string[];
};

/**
 * The sources a page's Content-Security-Policy must name for an embed:
 * the origin its script, modules and stylesheet come from, the origins the
 * application calls, and those it frames. Each origin once.
 */
export function embedCsp(options: {
  script: string;
  connect?: readonly string[];
  frame?: readonly string[];
}): EmbedCsp {
  const originOf = (address: string): string => new URL(address).origin;
  const once = (list: readonly string[]): string[] => [
    ...new Set(list.map(originOf)),
  ];
  const served = originOf(options.script);
  return {
    'script-src': [served],
    'style-src': [served],
    'connect-src': once([options.script, ...(options.connect ?? [])]),
    'frame-src': once(options.frame ?? []),
  };
}
