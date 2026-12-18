/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

// @vitest-environment jsdom

import { act, createElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  EMBED_SKELETON_ATTRIBUTE,
  NO_EMBED_TOOLS,
  adoptPropertiesSetEarly,
  applyEmbedToolPolicy,
  createEmbedHost,
  defineEmbedElement,
  embedCsp,
  embedLoaderSource,
  embedSnippet,
  parseEmbedToolPolicy,
  readEmbedConfiguration,
  runEmbedLoader,
} from '../index';

const settle = async (): Promise<void> => {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 0));
  });
};

afterEach(() => {
  document.body.replaceChildren();
  document.head.replaceChildren();
  document.documentElement.removeAttribute('data-reactor-embed-loader');
  vi.restoreAllMocks();
});

describe('the tag', () => {
  it('writes one script and one element, attributes escaped and empty ones left out', () => {
    expect(
      embedSnippet({
        script: 'https://apps.example/embed/my-app.js',
        tag: 'my-app',
        attributes: [
          ['plan', 'pro'],
          ['title', 'a "b" <c> & d'],
          ['theme', undefined],
        ],
      }),
    ).toBe(
      '<script src="https://apps.example/embed/my-app.js" async></script>\n' +
        '<my-app plan="pro" title="a &quot;b&quot; &lt;c&gt; &amp; d"></my-app>',
    );
  });

  it('writes the nonce of a page with a strict policy, and its notes first', () => {
    const snippet = embedSnippet({
      script: 'https://apps.example/embed/my-app.js',
      tag: 'my-app',
      nonce: 'r4nd"om',
      notes: ['<!-- read me -->'],
    });
    expect(snippet.split('\n')[0]).toBe('<!-- read me -->');
    expect(snippet).toContain('nonce="r4nd&quot;om" async');
  });

  it('refuses a tag or an attribute that is not a name', () => {
    expect(() => embedSnippet({ script: 's.js', tag: 'app' })).toThrow(/custom element/);
    expect(() =>
      embedSnippet({ script: 's.js', tag: 'my-app', attributes: [['on click', 'x']] }),
    ).toThrow(/attribute/);
  });

  it('says what a content security policy must allow, each origin once', () => {
    expect(
      embedCsp({
        script: 'https://apps.example/embed/my-app.js',
        connect: ['https://api.example/v1', 'https://api.example/v2'],
        frame: ['https://apps.example/run'],
      }),
    ).toEqual({
      'script-src': ['https://apps.example'],
      'style-src': ['https://apps.example'],
      'connect-src': ['https://apps.example', 'https://api.example'],
      'frame-src': ['https://apps.example'],
    });
  });
});

describe('the loader', () => {
  const asScript = (src = 'https://apps.example/embed/my-app.js'): void => {
    Object.defineProperty(document, 'currentScript', {
      configurable: true,
      value: Object.assign(document.createElement('script'), { src }),
    });
  };

  it('draws a skeleton in each inline element, and says why nothing came when the module fails', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    document.body.innerHTML = '<my-app></my-app><my-app mode="bubble"></my-app>';
    asScript();
    runEmbedLoader({ tag: 'my-app', module: 'my-app-main.js', noun: 'the shop' });
    const [inline, floating] = [...document.querySelectorAll('my-app')];
    const skeleton = inline.querySelector(`[${EMBED_SKELETON_ATTRIBUTE}]`);
    expect(skeleton?.getAttribute('aria-label')).toBe('Loading the shop');
    expect(floating.childElementCount).toBe(0);
    // No module is served here: the import fails, closed, with one console line.
    await vi.waitFor(() => expect(error).toHaveBeenCalledTimes(1));
    expect(String(error.mock.calls[0][0])).toMatch(
      /^my-app: The shop could not be loaded: https:\/\/apps\.example\/embed\/my-app-main\.js did not load/,
    );
    expect(inline.shadowRoot?.textContent).toMatch(/could not be loaded/);
  });

  it('does nothing the second time the same tag is included', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    document.body.innerHTML = '<my-app></my-app>';
    asScript();
    runEmbedLoader({ tag: 'my-app', module: 'my-app-main.js' });
    runEmbedLoader({ tag: 'my-app', module: 'my-app-main.js' });
    expect(document.head.querySelectorAll('style')).toHaveLength(1);
    expect(document.querySelectorAll(`[${EMBED_SKELETON_ATTRIBUTE}]`)).toHaveLength(1);
  });

  it('declares the globals its module needs, never over the page’s own', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const scope = window as unknown as Record<string, unknown>;
    scope.kept = 'page';
    asScript();
    runEmbedLoader({ tag: 'other-app', module: 'm.js', globals: { kept: 'x', added: '' } });
    expect(scope.kept).toBe('page');
    expect(scope.added).toBe('');
    delete scope.kept;
    delete scope.added;
  });

  it('refuses to run without a script tag to find its module from', () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    Object.defineProperty(document, 'currentScript', { configurable: true, value: null });
    runEmbedLoader({ tag: 'my-app', module: 'my-app-main.js' });
    expect(error).toHaveBeenCalledTimes(1);
    expect(document.head.childElementCount).toBe(0);
  });

  it('is written as a classic script with its options, nothing that closes a script tag', () => {
    const source = embedLoaderSource({ tag: 'my-app', module: 'my-app-main.js', noun: '</script>' });
    expect(source.startsWith('(function runEmbedLoader(')).toBe(true);
    expect(source).toContain('"tag":"my-app"');
    expect(source).not.toContain('</script>');
    expect(() => embedLoaderSource({ tag: 'app', module: 'm.js' })).toThrow(/custom element/);
    expect(() => embedLoaderSource({ tag: 'my-app', module: '../m.js' })).toThrow(/module/);
  });
});

describe('the host bridge', () => {
  it('reads the page’s newest values and functions, and raises events that cross the shadow boundary', async () => {
    const target = document.createElement('div');
    const host = createEmbedHost(target);
    const functions = host.bridge.functions;
    host.setContext({ user: 'ada' });
    host.setFunctions({ open: args => `opened ${String(args.id)}` });
    expect(host.bridge.context()).toEqual({ user: 'ada' });
    expect(host.bridge.functions).toBe(functions);
    await expect(host.bridge.call('open', { id: 7 })).resolves.toBe('opened 7');
    await expect(host.bridge.call('toString')).rejects.toThrow(/offers no function/);
    const heard = vi.fn();
    target.addEventListener('message', event => heard((event as CustomEvent).detail, event.bubbles, event.composed));
    host.bridge.emit('message', { text: 'hi' });
    expect(heard).toHaveBeenCalledWith({ text: 'hi' }, true, true);
  });

  it('hands the setters what the page set before the element was defined', () => {
    let held: unknown;
    class Later {
      set functions(value: unknown) {
        held = value;
      }
    }
    const element = Object.create(Later.prototype) as Record<string, unknown>;
    Object.defineProperty(element, 'functions', { value: { a: 1 }, writable: true, configurable: true, enumerable: true });
    expect(adoptPropertiesSetEarly(element, ['context', 'functions'])).toEqual(['functions']);
    expect(held).toEqual({ a: 1 });
  });
});

describe('the tools of an embed', () => {
  const tools = [
    { name: 'read_cart', webmcp: false },
    { name: 'clear_cart', webmcp: true },
    { name: 'host_context' },
    { name: 'unnamed_by_server', webmcp: true },
  ];

  it('offers only what the server lists, and exposes only what it names', () => {
    const policy = parseEmbedToolPolicy({
      available: ['read_cart', 'host_context'],
      webmcp: ['read_cart', 'clear_cart'],
      unlisted: false,
    });
    expect(policy?.webmcp).toEqual(['read_cart']);
    expect(
      applyEmbedToolPolicy(tools, policy!, { untrusted: name => name.startsWith('host_') }),
    ).toEqual([
      { name: 'read_cart', webmcp: true },
      { name: 'host_context', webmcp: false, annotations: { untrustedContentHint: true } },
    ]);
  });

  it('offers a tool the server could not name only when it says so, and never through WebMCP', () => {
    const listed = applyEmbedToolPolicy(tools, { available: [], webmcp: [], unlisted: true });
    expect(listed.map(tool => tool.name)).toEqual(tools.map(tool => tool.name));
    expect(listed.every(tool => tool.webmcp === false)).toBe(true);
  });

  it('offers nothing without a policy, and takes no shape that is nearly one', () => {
    expect(applyEmbedToolPolicy(tools, NO_EMBED_TOOLS)).toEqual([]);
    expect(parseEmbedToolPolicy({ available: ['a'], webmcp: [] })).toBeUndefined();
    expect(parseEmbedToolPolicy({ available: 'a', webmcp: [], unlisted: true })).toBeUndefined();
    expect(parseEmbedToolPolicy(null)).toBeUndefined();
  });

  it('reads a configuration without credentials, and fails closed', async () => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) =>
      new Response(JSON.stringify({ tools: { available: ['a'], webmcp: [], unlisted: false }, name: 'Shop' })),
    );
    const read = await readEmbedConfiguration('https://api.example/embed/shop', { fetcher: fetcher as typeof fetch });
    expect(read.ok && read.configuration.tools.available).toEqual(['a']);
    expect(read.ok && read.configuration.raw.name).toBe('Shop');
    expect(fetcher.mock.calls[0][1]).toMatchObject({ credentials: 'omit' });
    const refused = async (answer: (...args: never[]) => Promise<Response>, source = 'https://api.example/x') =>
      readEmbedConfiguration(source, { fetcher: answer as unknown as typeof fetch });
    expect((await refused(async () => new Response('{}', { status: 403 }))).ok).toBe(false);
    expect((await refused(async () => new Response('{"tools":{}}'))).ok).toBe(false);
    expect((await refused(async () => new Response('not json'))).ok).toBe(false);
    expect((await refused(async () => { throw new Error('offline'); })).ok).toBe(false);
    expect((await refused(fetcher, 'http://api.example/x')).ok).toBe(false);
    expect((await refused(fetcher, 'nowhere')).ok).toBe(false);
  });
});

describe('the element', () => {
  it('mounts a React application in a shadow root, with its stylesheet, and draws it again on a change', async () => {
    const seen: Array<string | null> = [];
    defineEmbedElement({
      tag: 'counter-app',
      attributes: ['start'],
      stylesheet: 'https://apps.example/embed/counter-app.css',
      css: ':host{display:block}',
      application: ({ attributes, host }) => {
        seen.push(attributes.start);
        return createElement('button', { onClick: () => host.emit('counted', { from: attributes.start }) }, `from ${attributes.start}`);
      },
    });
    document.body.innerHTML = `<counter-app start="3"><div ${EMBED_SKELETON_ATTRIBUTE}></div></counter-app>`;
    const element = document.querySelector('counter-app') as HTMLElement;
    await settle();
    const shadow = element.shadowRoot as ShadowRoot;
    expect(element.querySelector(`[${EMBED_SKELETON_ATTRIBUTE}]`)).toBeNull();
    expect(shadow.querySelector('link')?.getAttribute('href')).toBe('https://apps.example/embed/counter-app.css');
    expect(shadow.querySelector('style')?.textContent).toBe(':host{display:block}');
    expect(shadow.querySelector('button')?.textContent).toBe('from 3');
    const heard = vi.fn();
    document.body.addEventListener('counted', event => heard((event as CustomEvent).detail));
    await act(async () => {
      (shadow.querySelector('button') as HTMLButtonElement).click();
    });
    expect(heard).toHaveBeenCalledWith({ from: '3' });
    element.setAttribute('start', '9');
    await settle();
    expect(shadow.querySelector('button')?.textContent).toBe('from 9');
    expect(seen).toEqual(['3', '9']);
    await act(async () => {
      element.remove();
    });
    expect(shadow.querySelector('button')).toBeNull();
  });

  it('says in place what the application could not do, as text', async () => {
    defineEmbedElement({
      tag: 'broken-app',
      application: async () => {
        throw new Error('<b>no</b> configuration');
      },
    });
    document.body.innerHTML = '<broken-app></broken-app>';
    await settle();
    const said = document.querySelector('broken-app')?.shadowRoot?.querySelector('p');
    expect(said?.textContent).toBe('broken-app: <b>no</b> configuration');
    expect(said?.querySelector('b')).toBeNull();
  });

  it('is defined once', () => {
    const first = defineEmbedElement({ tag: 'once-app', application: () => null });
    expect(defineEmbedElement({ tag: 'once-app', application: () => null })).toBe(first);
    expect(() => defineEmbedElement({ tag: 'bad', application: () => null })).toThrow(/custom element/);
  });
});
