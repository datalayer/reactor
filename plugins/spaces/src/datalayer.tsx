/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The Datalayer spaces of the person signed in, through `@datalayer/core`:
 * its IAM state says who that is and keeps the token (the same session the
 * page's AI agent signs in with), its configuration says where the services
 * are, and its Spacer client reads and writes. Nothing here names a host.
 *
 * Each artifact type is stored its own way, and the content an opener reads
 * is the one its type is stored in: a deck's specification, a document's or
 * a spreadsheet's model, a notebook's nbformat. Each is written back to the
 * route the platform's own editors save it through.
 *
 * @module datalayer
 */

import type { JSX } from 'react';
import { useCallback, useState } from 'react';
import { Flash } from '@primer/react';
import { Box } from '@datalayer/primer-addons';
import { coreStore, iamStore } from '@datalayer/core/lib/state';
import { spacerRequest, spacerSegment, type SpacerClientOptions } from '@datalayer/core/lib/api/spacer';
import { RunResponseError } from '@datalayer/core/lib/api/DatalayerApi';
import { parseDeckSpec } from '@datalayer/core/lib/hooks/deckSpec';
import { SignInSimple } from '@datalayer/core/lib/views/iam';
import type { ArtifactContent } from '@datalayer/reactor';
import {
  SignedOutError,
  type Space,
  type SpaceArtifact,
  type SpacesSession,
  type SpacesSignInProps,
  type SpacesSource,
} from './source';
import { records, toArtifact, toSpace, type RawRecord } from './records';

/** Where an account is made and a password reset: the form stands on a page that has neither. */
const DATALAYER_SITE = 'https://datalayer.ai';

type Answer = { success?: boolean; message?: string };

const options = (): SpacerClientOptions => ({
  baseUrl: coreStore.getState().configuration.spacerUrl,
  token: iamStore.getState().token,
});

/**
 * One call to Spacer. A 401 is a session that has ended: it is ended here
 * too, so every part of the page that signs in asks again.
 */
const spacer = async <T extends Answer>(path: string, init?: Parameters<typeof spacerRequest>[2]): Promise<T> => {
  if (!iamStore.getState().token) {
    throw new SignedOutError('Sign in to Datalayer to reach your spaces.');
  }
  let answer: T;
  try {
    answer = await spacerRequest<T>(options(), path, init);
  } catch (error) {
    if (error instanceof RunResponseError && error.response.status === 401) {
      iamStore.getState().logout();
      throw new SignedOutError();
    }
    throw error;
  }
  if (answer && answer.success === false) {
    throw new Error(answer.message || 'Datalayer refused the request.');
  }
  return answer;
};

const parseJson = (raw: unknown, what: string): unknown => {
  if (typeof raw !== 'string' || !raw.trim()) {
    throw new Error(`Datalayer holds no content for this ${what}.`);
  }
  try {
    return JSON.parse(raw);
  } catch {
    throw new Error(`The content of this ${what} is not readable.`);
  }
};

/** How each type is read and written, by the routes its own editor uses. */
export const datalayerContent = (artifact: SpaceArtifact): ArtifactContent => {
  const id = spacerSegment(artifact.id);
  switch (artifact.type) {
    case 'deck':
      return {
        read: async () => {
          const answer = await spacer<Answer & { deck?: RawRecord }>(`/decks/${id}`);
          const spec = parseDeckSpec(answer.deck?.model_s);
          if (!spec) {
            throw new Error('Datalayer holds no specification for this deck.');
          }
          return spec;
        },
        write: async (spec) => {
          await spacer(`/decks/${id}/model`, { method: 'PUT', body: { spec } });
        },
      };
    case 'document':
    case 'spreadsheet':
      return {
        read: async () => {
          const answer = await spacer<Answer & { document?: RawRecord }>(`/lexicals/${id}`);
          return parseJson(answer.document?.model_s, artifact.type);
        },
        write: async (model) => {
          await spacer(`/lexicals/${id}/model`, { method: 'PUT', body: { model } });
        },
      };
    case 'notebook':
      return {
        read: async () => {
          const answer = await spacer<Answer & { notebook?: RawRecord }>(`/notebooks/${id}`);
          return parseJson(answer.notebook?.model_s, 'notebook');
        },
        write: async (nbformat) => {
          await spacer(`/notebooks/${id}/model`, { method: 'PUT', body: { nbformat } });
        },
      };
    default:
      return {
        read: async () => {
          throw new Error(`The content of a ${artifact.type} is not read here.`);
        },
      };
  }
};

const session = (): SpacesSession => {
  const { token, user } = iamStore.getState();
  return {
    signedIn: Boolean(token && user),
    handle: (user as { handle?: string } | undefined)?.handle,
  };
};

/**
 * The sign-in form: a password or an API key, checked with IAM and kept by
 * its state — the same session the page's AI agent answers as.
 */
export const DatalayerSignIn = ({ onSignedIn }: SpacesSignInProps): JSX.Element => {
  const [error, setError] = useState<string>();
  const signIn = useCallback(
    (token: string) => {
      setError(undefined);
      iamStore
        .getState()
        .login(token.trim())
        .then(onSignedIn)
        .catch((failure: unknown) => setError(failure instanceof Error ? failure.message : String(failure)));
    },
    [onSignedIn],
  );
  return (
    <Box data-spaces-sign-in="">
      {error ? (
        <Flash variant="danger" sx={{ mb: 3 }}>
          Unable to sign in: {error}
        </Flash>
      ) : null}
      <SignInSimple
        name="Sign in to browse your spaces"
        description="Your spaces, and every deck, document, notebook and spreadsheet in them, one click from this page."
        loginUrl={`${iamStore.getState().iamUrl}/api/iam/v1/login`}
        onSignIn={signIn}
        onApiKeySignIn={signIn}
        apiKey
        fillHeight={false}
        signUpHref={`${DATALAYER_SITE}/signup`}
        forgotPasswordHref={`${DATALAYER_SITE}/password`}
      />
    </Box>
  );
};

/** The spaces of the person signed in to Datalayer. */
export const datalayerSpaces: SpacesSource = {
  id: 'datalayer',
  name: 'Datalayer',
  session,
  subscribe: (listener) => iamStore.subscribe(listener),
  signOut: () => iamStore.getState().logout(),
  SignIn: DatalayerSignIn,
  listSpaces: async () => {
    const answer = await spacer<Answer & { spaces?: unknown }>('/spaces/users/me');
    return records(answer.spaces)
      .map(toSpace)
      .filter((space): space is Space => Boolean(space));
  },
  listArtifacts: async (spaceId) => {
    const answer = await spacer<Answer & { items?: unknown }>(`/spaces/${spacerSegment(spaceId)}/items`);
    return records(answer.items)
      .map((raw) => toArtifact(raw, spaceId))
      .filter((artifact): artifact is SpaceArtifact => Boolean(artifact));
  },
  content: datalayerContent,
};
