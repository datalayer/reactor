/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * `@datalayer/reactor-spaces` — the signed-in person's spaces, in any
 * Reactor shell, and the artifacts in them opened by whichever plugin opens
 * their type.
 *
 * The plugin adds:
 *
 * - **a sidebar section**: the spaces as a tree (space, type, artifact) or
 *   as the list of one space (name, type, last change), a filter, and the
 *   sign-in when nobody is signed in;
 * - **a wide browser**, over the page: the spaces on the left, a table of
 *   the chosen one's artifacts on the right, or the whole tree;
 * - **commands**, and the same as agent tools: list the spaces, list what a
 *   space holds, open an artifact, browse, sign in.
 *
 * It opens nothing itself. An artifact is handed to the reactor's
 * `ArtifactOpeners` point, where the decks, documents, notebooks and
 * workbooks plugins say which types they open; one nobody opens is shown,
 * disabled, with the reason.
 *
 * Where the spaces come from is a `SpacesSource`: Datalayer's, through
 * `@datalayer/core`, unless the host hands in another.
 *
 * @module
 */

import type { JSX } from 'react';
import {
  AgentTools,
  contribution,
  defineAgentTools,
  definePlugin,
  openArtifact,
  resolveArtifactOpener,
  artifactOpeners,
} from '@datalayer/reactor';
import type { ReactorReactOutput } from '@datalayer/reactor/react';
import { SpacesPanel } from './SpacesPanel';
import { SpacesDialogs } from './SpacesBrowser';
import { datalayerSpaces } from './datalayer';
import type { Space, SpaceArtifact, SpacesSource } from './source';
import {
  beginBrowsing,
  beginSignIn,
  configureSpacesSource,
  getSpacesState,
  loadArtifacts,
  loadSpaces,
  openSpaceArtifact,
} from './store';

export const SPACES_PLUGIN_NAME = '@datalayer/reactor-spaces';

/** The commands, by id. */
export const SPACES_COMMANDS = {
  browse: 'spaces.browse',
  signIn: 'spaces.signIn',
  listSpaces: 'spaces.listSpaces',
  listArtifacts: 'spaces.listArtifacts',
  openArtifact: 'spaces.openArtifact',
} as const;

const SPACE_PARAMETER = {
  type: 'string',
  description: 'The space: its id, handle or name, as spaces_list_spaces lists it.',
};

/** What an agent may do with the spaces. */
export const SPACES_AGENT_TOOLS = defineAgentTools({
  id: 'spaces',
  name: 'Spaces',
  plugin: SPACES_PLUGIN_NAME,
  description: 'The signed-in person’s spaces: list them, list what one holds, open an artifact here.',
  commands: [
    {
      name: 'spaces_list_spaces',
      command: SPACES_COMMANDS.listSpaces,
      description: 'List the spaces of the person signed in: id, handle, name, description.',
      annotations: { readOnlyHint: true },
    },
    {
      name: 'spaces_list_artifacts',
      command: SPACES_COMMANDS.listArtifacts,
      description:
        'List the artifacts of one space: id, type, name, last change, and whether this application opens it (`opens`) or why not (`reason`).',
      parameters: {
        type: 'object',
        properties: { space: SPACE_PARAMETER },
        required: ['space'],
      },
      annotations: { readOnlyHint: true },
    },
    {
      name: 'spaces_open_artifact',
      command: SPACES_COMMANDS.openArtifact,
      description:
        'Open an artifact of a space in this application, by its id as spaces_list_artifacts lists it. Only an artifact whose `opens` is set opens here.',
      parameters: {
        type: 'object',
        properties: {
          space: SPACE_PARAMETER,
          id: { type: 'string', description: 'The artifact’s id.' },
        },
        required: ['space', 'id'],
      },
    },
  ],
});

export type SpacesPluginConfig = {
  /** Where the section renders. */
  slot: string;
  /**
   * Its place among that slot's components; 0 by default, where equal orders
   * keep plugin order: list the plugin after the application's own to have
   * the section under its list.
   */
  order: number;
  /** Its heading. */
  title: string;
  /** Where the dialogs mount; a slot the host renders once, at the root. */
  dialogSlot: string;
  /** Where the spaces come from. */
  source: SpacesSource;
};

const textOf = (value: unknown): string | undefined =>
  typeof value === 'string' && value.trim() ? value.trim() : undefined;

const signedIn = (): void => {
  if (!getSpacesState().session.signedIn) {
    throw new Error('Nobody is signed in: ask the person to sign in from the Spaces section of the sidebar.');
  }
};

/** A space by id, handle or name, read first if need be. */
const findSpace = async (named: unknown): Promise<Space> => {
  const wanted = textOf(named);
  if (!wanted) {
    throw new Error('Which space? Pass `space`: its id, handle or name, as spaces_list_spaces lists it.');
  }
  const spaces = await loadSpaces();
  const lower = wanted.toLowerCase();
  const space =
    spaces.find((s) => s.id === wanted) ??
    spaces.find((s) => s.handle?.toLowerCase() === lower) ??
    spaces.find((s) => s.name.toLowerCase() === lower);
  if (!space) {
    throw new Error(`There is no space ${wanted}. The spaces are: ${spaces.map((s) => s.name).join(', ') || 'none'}.`);
  }
  return space;
};

export const SpacesPlugin = definePlugin<SpacesPluginConfig, unknown, ReactorReactOutput>({
  name: SPACES_PLUGIN_NAME,
  version: '1.0.0',
  displayName: 'Spaces',
  description: 'Your spaces, as a tree or a list, and their artifacts opened here — once you sign in.',
  octicon: 'project-symlink',
  emoji: '\u{1F5C2}\u{FE0F}',
  config: {
    slot: 'sidebar',
    order: 0,
    title: 'Spaces',
    dialogSlot: 'root',
    source: datalayerSpaces,
  },
  contributes: [contribution(AgentTools, SPACES_AGENT_TOOLS, { id: 'spaces' })],
  register: ({ registerCommand, reactor }) => {
    const undo = [
      registerCommand({
        id: SPACES_COMMANDS.browse,
        name: 'Browse the spaces',
        description: 'Your spaces and their artifacts, in a wide view',
        category: 'Spaces',
        execute: () => (getSpacesState().session.signedIn ? beginBrowsing() : beginSignIn()),
      }),
      registerCommand({
        id: SPACES_COMMANDS.signIn,
        name: 'Sign in to browse the spaces',
        category: 'Spaces',
        execute: beginSignIn,
      }),
      registerCommand<void, Space[]>({
        id: SPACES_COMMANDS.listSpaces,
        name: 'List the spaces',
        description: 'The spaces of the person signed in',
        category: 'Spaces',
        execute: async () => {
          signedIn();
          return loadSpaces();
        },
      }),
      registerCommand<
        { space: string } | undefined,
        (SpaceArtifact & { opens: string | null; reason?: string })[]
      >({
        id: SPACES_COMMANDS.listArtifacts,
        name: 'List the artifacts of a space',
        category: 'Spaces',
        execute: async (argument) => {
          signedIn();
          const space = await findSpace(argument?.space);
          const artifacts = await loadArtifacts(space.id);
          const openers = artifactOpeners(reactor);
          return artifacts.map((artifact) => {
            const resolution = resolveArtifactOpener(openers, artifact);
            return resolution.ok
              ? { ...artifact, opens: resolution.opener.value.label }
              : { ...artifact, opens: null, reason: resolution.reason };
          });
        },
      }),
      registerCommand<{ space: string; id: string } | undefined, { ok: boolean; error?: string; plugin?: string }>({
        id: SPACES_COMMANDS.openArtifact,
        name: 'Open an artifact of a space',
        category: 'Spaces',
        execute: async (argument) => {
          signedIn();
          const space = await findSpace(argument?.space);
          const id = textOf(argument?.id);
          if (!id) {
            return { ok: false, error: 'Which artifact? Pass its `id`, as spaces_list_artifacts lists it.' };
          }
          const artifact = (await loadArtifacts(space.id)).find((candidate) => candidate.id === id);
          if (!artifact) {
            return { ok: false, error: `The space ${space.name} holds no artifact ${id}.` };
          }
          return openSpaceArtifact(artifact, (request) => openArtifact(reactor, request));
        },
      }),
    ];
    return () => undo.forEach((dispose) => dispose());
  },
  build: ({ config }) => {
    configureSpacesSource(config.source);
    const Panel = (): JSX.Element => <SpacesPanel title={config.title} />;
    return {
      components: [
        { id: 'spaces-panel', slot: config.slot, order: config.order, Component: Panel },
        { id: 'spaces-dialogs', slot: config.dialogSlot, Component: SpacesDialogs as () => JSX.Element },
      ],
    };
  },
});

export { datalayerSpaces, DatalayerSignIn, datalayerContent } from './datalayer';
export { toArtifact, toSpace } from './records';
export * from './source';
export * from './store';
export { SpacesPanel } from './SpacesPanel';
export { SpacesDialogs } from './SpacesBrowser';
export default SpacesPlugin;
