[![Datalayer](https://images.datalayer.io/legacy/datalayer-25.svg)](https://datalayer.ai)

# 🗂️ `@datalayer/reactor-spaces`

The reader's Datalayer spaces in a Reactor application: browse them as a tree
or a list, and open an artifact of a space in whichever plugin of the
application opens its type.

## What it draws

- **A sidebar section, "Spaces".** Signed out, it says what it is for and
  offers to sign in. Signed in, it shows the spaces and what they hold, a
  filter by name or type, and a toggle between two views:
  - **Tree**: each space, then its artifacts grouped by type (the types the
    application opens first, and unfolded), then the artifacts;
  - **List**: the artifacts of one space, picked above the list, sorted by
    last change or name.
- **A wide view** (the expand button): a dialog with the spaces on the left and
  the artifacts of the chosen one as a table — name, type, last change, and an
  _Open in …_ button.
- **A sign-in dialog**, with the Datalayer sign-in form.

An artifact is opened by a click (or Enter). One no plugin of the application
opens stays in the views, muted, and says why: _No application here opens
spreadsheets._ Nothing is hidden.

## How an artifact is opened

The contract lives in `@datalayer/reactor`: a plugin that opens a type of
artifact contributes an `ArtifactOpener` to the `ArtifactOpeners` point.

```ts
import { ArtifactOpeners, contribution, definePlugin } from '@datalayer/reactor';

export const DecksPlugin = definePlugin({
  id: 'decks',
  contributes: [
    contribution(ArtifactOpeners, {
      id: 'decks',
      value: {
        types: ['deck'],
        label: 'Open in Decks',
        open: async request => {
          const spec = await request.content.read();
          // show it; when request.content.write is given, save back through it
        },
      },
    }),
  ],
});
```

The request carries the artifact (`id`, `type`, `name`, the space it is in as
`location`, and `source`) and its `content`: `read()` returns it, and
`write(content)`, when given, saves it back to the space. Without `write` the
plugin opens a copy and says so. `openArtifact(reactor, request)` and
`resolveArtifactOpener(openers, ref)` are the same contract without React;
`useArtifactOpeners()` and `useArtifactOpenerResolver()` with it.

The Datalayer applications open these types:

| Type | Opened by |
| --- | --- |
| `deck` | Decks (`@datalayer/decks/plugin`) |
| `document` | Docs (`@datalayer/docs/lib/plugin`) |
| `spreadsheet` | Cells (`@datalayer/cells/plugin`) |
| `notebook` | Notebooks (`@datalayer/jupyter-react/plugin`) |

## Sign-in

The Datalayer source (`datalayerSpaces`) reads the session of
`@datalayer/core`'s IAM store: the same one the page's agent uses, so signing
in once serves both. A request the platform refuses as unauthorized signs the
reader out, and the section offers to sign in again.

The source is pluggable: `configurePlugin(SpacesPlugin, { source })` takes any
`SpacesSource` (its session, the spaces, their artifacts, and how to read and
write one), which is how the tests run without a platform.

## Commands and agent tools

| Command | Agent tool | Does |
| --- | --- | --- |
| `spaces.browse` | — | the wide view |
| `spaces.signIn` | — | the sign-in dialog |
| `spaces.listSpaces` | `spaces_list_spaces` | the reader's spaces |
| `spaces.listArtifacts` | `spaces_list_artifacts` | the artifacts of a space (`{ space }`: its id, handle or name), with whether the application opens each |
| `spaces.openArtifact` | `spaces_open_artifact` | open one (`{ space, id }`) in the plugin that opens its type |

## Using it

```tsx
import { buildReactorFromPlugins, configurePlugin } from '@datalayer/reactor';
import { SpacesPlugin } from '@datalayer/reactor-spaces';

const reactor = buildReactorFromPlugins([
  // ... the plugins that open artifacts
  configurePlugin(SpacesPlugin, { slot: 'sidebar', order: 0 }),
]);
```

Options: `slot` (`sidebar`) and `order` (0) of the section, `title`
(`Spaces`), `dialogSlot` (`root`) where the dialogs mount, and `source`.

Unlike the other plugins here, this one depends on a backend: the Datalayer
platform, through `@datalayer/core` (a peer dependency). Another backend is
another `SpacesSource`.
