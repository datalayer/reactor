/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/** One plugin holds an artifact, another opens it; neither knows the other. */

import { describe, expect, it, vi } from 'vitest';
import { buildReactorFromPlugins } from '../reactor';
import { contribution, definePlugin } from '../../index';
import {
  ArtifactOpeners,
  artifactOpeners,
  openArtifact,
  resolveArtifactOpener,
  type ArtifactOpener,
  type OpenArtifactRequest,
} from '../artifacts';

const request = (type: string): OpenArtifactRequest => ({
  id: 'a1',
  type,
  name: 'Quarterly review',
  location: { id: 's1', name: 'Team' },
  source: 'test',
  content: { read: async () => ({ slides: [] }) },
});

const platform = async (...openers: { name: string; opener: ArtifactOpener }[]) => {
  const reactor = buildReactorFromPlugins(
    openers.map(({ name, opener }) =>
      definePlugin({ name, contributes: [contribution(ArtifactOpeners, opener, { id: name })] }),
    ),
  );
  reactor.start();
  await reactor.whenReady();
  return reactor;
};

describe('resolveArtifactOpener', () => {
  it('names the opener of a type, and says why when there is none', async () => {
    const decks: ArtifactOpener = { types: ['deck'], label: 'Open in Decks', open: () => undefined };
    const reactor = await platform({ name: '@x/decks', opener: decks });
    const found = resolveArtifactOpener(artifactOpeners(reactor), { type: 'deck' });
    expect(found.ok && found.opener.plugin).toBe('@x/decks');
    expect(resolveArtifactOpener(artifactOpeners(reactor), { type: 'notebook' })).toEqual({
      ok: false,
      reason: 'No application here opens notebooks.',
    });
    expect(resolveArtifactOpener([], { type: '' })).toMatchObject({ ok: false });
  });

  it('takes the first opener, in contribution order, that names the type', async () => {
    const first: ArtifactOpener = { types: ['notebook'], label: 'First', open: () => undefined };
    const second: ArtifactOpener = { types: ['notebook', 'cell'], label: 'Second', open: () => undefined };
    const reactor = await platform({ name: '@x/a', opener: first }, { name: '@x/b', opener: second });
    const notebook = resolveArtifactOpener(artifactOpeners(reactor), { type: 'notebook' });
    const cell = resolveArtifactOpener(artifactOpeners(reactor), { type: 'cell' });
    expect(notebook.ok && notebook.opener.value.label).toBe('First');
    expect(cell.ok && cell.opener.value.label).toBe('Second');
  });
});

describe('openArtifact', () => {
  it('hands the request to the opener and says who opened it', async () => {
    const open = vi.fn(async (req: OpenArtifactRequest) => {
      expect(await req.content.read()).toEqual({ slides: [] });
    });
    const reactor = await platform({ name: '@x/decks', opener: { types: ['deck'], label: 'Decks', open } });
    await expect(openArtifact(reactor, request('deck'))).resolves.toEqual({
      plugin: '@x/decks',
      opener: '@x/decks',
    });
    expect(open).toHaveBeenCalledTimes(1);
    expect(open.mock.calls[0][0]).toMatchObject({ id: 'a1', type: 'deck', location: { id: 's1' } });
  });

  it('rejects with the reason when nothing opens the type, and with the opener’s error', async () => {
    const reactor = await platform({
      name: '@x/docs',
      opener: {
        types: ['document'],
        label: 'Docs',
        open: () => {
          throw new Error('The document is empty.');
        },
      },
    });
    await expect(openArtifact(reactor, request('deck'))).rejects.toThrow('No application here opens decks.');
    await expect(openArtifact(reactor, request('document'))).rejects.toThrow('The document is empty.');
  });

  it('forgets an opener with the plugin that contributed it', async () => {
    const reactor = await platform({
      name: '@x/decks',
      opener: { types: ['deck'], label: 'Decks', open: () => undefined },
    });
    reactor.disable('@x/decks');
    expect(resolveArtifactOpener(artifactOpeners(reactor), { type: 'deck' }).ok).toBe(false);
  });
});
