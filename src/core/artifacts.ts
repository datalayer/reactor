/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * Opening an artifact: one plugin finds it, another opens it.
 *
 * A plugin that lists artifacts — the decks, documents, notebooks and
 * workbooks kept somewhere — should not know which applications can show
 * them, and a plugin that edits decks should not know where decks are kept.
 * Between the two is this point: an editor contributes an
 * {@link ArtifactOpener} naming the artifact types it opens, and whoever
 * holds an artifact asks the platform to {@link openArtifact} it.
 *
 * The request carries the artifact's content as two functions rather than
 * as data. The opener reads the content when it opens, in whatever form the
 * type is stored in (a deck's specification, a notebook's nbformat), and is
 * handed a `write` when the place it came from takes changes back. An
 * opener given no `write` opens a copy, and says so.
 *
 * An artifact no installed plugin opens is not an error to hide: the reason
 * is part of the answer ({@link resolveArtifactOpener}), so a list can draw
 * the artifact disabled and say why.
 *
 * @module core/artifacts
 */

import { defineContributionPoint, type Contribution } from './contributions';
import type { ReactorPlatformView } from './plugin';

/** What reading the openers needs of a platform: a plugin's phase context has it too. */
type OpenersHolder = Pick<ReactorPlatformView, 'getContributions'>;

/** Where an artifact is kept: a space, a folder, a collection. */
export type ArtifactLocation = {
  id: string;
  /** For a person reading it. */
  name?: string;
  /** A short, address-safe name, when the location has one. */
  handle?: string;
};

/** Which artifact: enough to name it, list it and choose an opener. */
export type ArtifactRef = {
  /** Its id where it is kept. */
  id: string;
  /** What it is: `deck`, `document`, `notebook`, `spreadsheet`… */
  type: string;
  /** For a person reading it. */
  name?: string;
  /** Where it is kept. */
  location?: ArtifactLocation;
  /** Who keeps it: the id of the plugin's source, `datalayer` for instance. */
  source: string;
};

/** The content of an artifact, as its keeper serves it. */
export type ArtifactContent = {
  /** The content, in the form its type is stored in. */
  read: () => Promise<unknown>;
  /**
   * Write the content back, in the same form. Absent when the keeper takes
   * no changes: the opener then opens a copy.
   */
  write?: (content: unknown) => Promise<void>;
};

/** What an opener is handed. */
export type OpenArtifactRequest = ArtifactRef & { content: ArtifactContent };

/** A plugin's offer to open artifacts of some types. */
export type ArtifactOpener = {
  /** The artifact types it opens. */
  types: readonly string[];
  /** What a person is offered: `Open in Decks`. */
  label: string;
  /** Octicon id of the application that opens it. */
  octicon?: string;
  /** Open it: read its content, show it. Rejects with a sentence a person can read. */
  open: (request: OpenArtifactRequest) => Promise<void> | void;
};

/** Where plugins put their openers. Defined once, here, for every host. */
export const ArtifactOpeners = defineContributionPoint<ArtifactOpener>('reactor.artifactOpeners');

/** Which opener takes an artifact, or why none does. */
export type ArtifactOpenerResolution =
  | { ok: true; opener: Contribution<ArtifactOpener> }
  | { ok: false; reason: string };

/** The plural a person reads for a type: `deck` → `decks`. */
const plural = (type: string): string => (type.endsWith('s') ? type : `${type}s`);

/**
 * The opener of an artifact among the ones contributed: the first, in
 * contribution order, that names its type.
 *
 * Takes the contributions rather than the platform so a React host can hand
 * in what `useContributions(ArtifactOpeners)` gave it, and re-render with it.
 */
export function resolveArtifactOpener(
  openers: readonly Contribution<ArtifactOpener>[],
  ref: Pick<ArtifactRef, 'type'>,
): ArtifactOpenerResolution {
  const opener = openers.find((entry) => entry.value.types.includes(ref.type));
  if (opener) {
    return { ok: true, opener };
  }
  return {
    ok: false,
    reason: ref.type
      ? `No application here opens ${plural(ref.type)}.`
      : 'This artifact says not what it is, so nothing here opens it.',
  };
}

/** Every opener contributed to a platform, in contribution order. */
export function artifactOpeners(reactor: OpenersHolder): Contribution<ArtifactOpener>[] {
  return reactor.getContributions(ArtifactOpeners);
}

/** What {@link openArtifact} answers: who opened it. */
export type OpenedArtifact = {
  /** The plugin that opened it. */
  plugin: string;
  /** The opener's id within the point. */
  opener: string;
};

/**
 * Open an artifact with the plugin that opens its type.
 *
 * Rejects with the reason when no plugin does, and with the opener's own
 * error when it fails: a caller shows the message as it is.
 */
export async function openArtifact(
  reactor: OpenersHolder,
  request: OpenArtifactRequest,
): Promise<OpenedArtifact> {
  const resolution = resolveArtifactOpener(artifactOpeners(reactor), request);
  if (!resolution.ok) {
    throw new Error(resolution.reason);
  }
  await resolution.opener.value.open(request);
  return { plugin: resolution.opener.plugin, opener: resolution.opener.id };
}
