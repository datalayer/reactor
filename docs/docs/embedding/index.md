---
title: Embedding
description: Put a Reactor application on any web page with one script tag and one custom element.
---

# Embedding a Reactor application

A Reactor application can be put on any web page, on a site you do not build, with one script tag and one custom element:

```html
<script src="https://apps.example/embed/counter-app.js" async></script>
<counter-app start="3"></counter-app>
```

`@datalayer/reactor/embed` is the part of the core package that does this. It has no dependency beyond React, and nothing in it is specific to one kind of application: an agent, a dashboard and a form are embedded the same way.

| Part | What it is |
| --- | --- |
| The tag | The snippet a site owner pastes: a script and an element. `embedSnippet` writes it, with every attribute escaped. |
| The loader | The script the tag loads: about a kilobyte, no dependency. It imports your application's module from beside itself. |
| The element | A custom element with an open shadow root. Your React tree is mounted inside it, with your stylesheet, so your styles and the page's do not touch. |
| The host bridge | How the page and the application talk: properties on the element, events from it. |
| The tools policy | Which of the application's tools are offered when embedded, and which are exposed through WebMCP, as your server says. |

## A minimal application

One module defines the element. This one is a counter, not an agent.

```tsx title="src/embed/counter-app.tsx"
import { useState } from 'react';
import { defineEmbedElement, type EmbedHostBridge } from '@datalayer/reactor/embed';

function Counter({ start, host }: { start: number; host: EmbedHostBridge }) {
  const [count, setCount] = useState(start);
  return (
    <button
      onClick={() => {
        setCount(count + 1);
        // The page hears it: element.addEventListener('counted', …)
        host.emit('counted', { count: count + 1 });
      }}
    >
      Counted {count}
    </button>
  );
}

defineEmbedElement({
  tag: 'counter-app',
  // A change to one of these draws the application again.
  attributes: ['start'],
  // Linked inside the shadow root: nothing of it reaches the page.
  stylesheet: new URL('counter-app.css', import.meta.url).href,
  application: ({ attributes, host }) => (
    <Counter start={Number(attributes.start ?? 0)} host={host} />
  ),
});
```

`application` may be asynchronous: read a configuration first, then return the tree. What it throws is shown in place of the application as one sentence of text.

Your build writes the loader beside the module. `embedLoaderSource` returns it as the text of a classic script; minify it and emit it under the name the tag will use:

```ts title="vite.embed.config.ts (a plugin's generateBundle)"
import { embedLoaderSource } from '@datalayer/reactor/embed';

this.emitFile({
  type: 'asset',
  fileName: 'counter-app.js',
  source: embedLoaderSource({
    tag: 'counter-app',
    module: 'counter-app-main.js',
    noun: 'the counter',
  }),
});
```

Build the module as an ES module named `counter-app-main.js`, with relative URLs (`base: './'` in Vite), so the folder can be served from any origin. Because the module is fetched as a module from another origin, the server that hosts the folder must answer `Access-Control-Allow-Origin`.

## The tag

`embedSnippet` writes what a site owner pastes. Use it wherever you show the snippet, so the text is always the same:

```ts
import { embedSnippet } from '@datalayer/reactor/embed';

embedSnippet({
  script: 'https://apps.example/embed/counter-app.js',
  tag: 'counter-app',
  attributes: [['start', '3']],
});
```

- Every attribute value is escaped; an attribute with no value is left out.
- A tag or attribute that is not a valid name is refused.
- A tag is public. **Never put a key or a token in the snippet you show**: whatever a visitor may do is decided by your server, which checks the page's `Origin` itself.

### Strict Content-Security-Policy

For a site with a strict policy, pass `nonce` to `embedSnippet` (the loader copies the nonce to the one style element it adds), and use `embedCsp` to list the sources the policy must allow:

```ts
import { embedCsp } from '@datalayer/reactor/embed';

embedCsp({
  script: 'https://apps.example/embed/counter-app.js',
  connect: ['https://api.example'],
});
// { 'script-src': ['https://apps.example'], 'style-src': [...], 'connect-src': [...], 'frame-src': [] }
```

## What the loader does

1. It finds its own address (`document.currentScript`) and stops, with one console line, when it was not loaded by a script tag with a `src`.
2. Included twice for the same element, the second copy does nothing.
3. It draws a skeleton in each inline element, so the page does not jump when the application arrives. An element whose `mode` attribute is not `inline` gets none.
4. It imports the module from beside itself. If the import fails, each element says so in one sentence and the console once. Nothing else on the page is touched.

It defines no global of its own, reads no configuration and holds no credential. The `globals` option declares globals your bundle needs before it is evaluated, and never replaces one the page already has.

## The page and the application

The application is mounted in the page itself, so both share one JavaScript context. No messages cross windows.

```js
const app = document.querySelector('counter-app');
app.context = { user: { name: 'Ada' } };            // values the page passes
app.functions = { open_ticket: async args => { /* … */ } }; // functions it offers
app.addEventListener('counted', event => console.log(event.detail));
```

Inside the application, `host.context()` and `host.functions` always give the newest values, `host.call(name, args)` calls a function of the page, and `host.emit(type, detail)` raises an event that bubbles out of the shadow root.

A page may set `context` and `functions` before the script has loaded; the element takes them over when it is defined.

:::caution What the page says is a claim
Anybody's page can set any `context`. Treat it, and whatever `functions` return, as untrusted content. Ask your server for anything that must be true, such as who the user is.
:::

## Tools, and WebMCP

A Reactor tool can be offered to the application's own agent and, with `webmcp`, to the agent of the visitor's browser (see [Agent tools](../agent-tools/index.md)). When the application is embedded on somebody else's page, its owner should decide both, tool by tool, on the server.

The embed's configuration is a public JSON document your server answers:

```json
{ "tools": { "available": ["read_cart"], "webmcp": ["read_cart"], "unlisted": false } }
```

```ts
import { NO_EMBED_TOOLS, applyEmbedToolPolicy, readEmbedConfiguration } from '@datalayer/reactor/embed';

const read = await readEmbedConfiguration('https://api.example/embed/shop/config');
const policy = read.ok ? read.configuration.tools : NO_EMBED_TOOLS;
const offered = applyEmbedToolPolicy(tools, policy, {
  untrusted: name => name.startsWith('host_'),
});
```

- `readEmbedConfiguration` sends no credentials, so the browser adds the page's `Origin` and no cookie. Over plain HTTP it reads nothing, except on localhost.
- It fails closed. A configuration that is not read, or is not exactly a policy, gives `NO_EMBED_TOOLS`: no tool offered, none exposed.
- `applyEmbedToolPolicy` keeps only the tools the server lists and sets `webmcp` on each one explicitly, replacing whatever the tool said itself. The page cannot grant itself more.
- `unlisted: true` keeps tools the server could not name; they are never exposed through WebMCP.
- `untrusted` marks tools whose answers come from the page with `untrustedContentHint`.

Your server is where the rules live: answer only for an application that is published as embedded, refuse an `Origin` you do not allow, never list a tool that needs a person's approval under `webmcp`, and rate-limit the route.

## Who the visitor is

The embed contract does not carry a credential. Two models fit on top of it, and an application chooses:

- **A token from the host's server.** The site's backend asks your API for a short-lived token for each visit and the page sets it on the element (an attribute or a property your element defines).
- **A token minted for an allowed site.** Your server mints a visit token itself for a page whose `Origin` is on the owner's list.

Either way the check is your server's, where a session is opened, not the loader's.

## Extending the element

An application with more to do than draw one tree extends `ReactorEmbedElement` and uses its members directly: `embedReset()`, `embedRender(tree, { css, className })`, `embedSay(text)`, `embedHost`, and the `embedConnected`, `embedDisconnected` and `embedAttributeChanged` hooks. The base's own members all start with `embed`, apart from `context` and `functions`, so they never collide with an attribute name.

## Exports

| Export | Use |
| --- | --- |
| `embedSnippet`, `embedCsp`, `escapeEmbedAttribute` | The tag and its policy sources |
| `embedLoaderSource`, `runEmbedLoader`, `EMBED_SKELETON_ATTRIBUTE` | The loader |
| `defineEmbedElement`, `ReactorEmbedElement` | The element |
| `createEmbedHost`, `adoptPropertiesSetEarly` | The host bridge |
| `readEmbedConfiguration`, `parseEmbedToolPolicy`, `applyEmbedToolPolicy`, `NO_EMBED_TOOLS` | The tools policy |
