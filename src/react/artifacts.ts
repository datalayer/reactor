/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The artifact openers plugins contributed, for a component that lists
 * artifacts: which one opens what, live as plugins come and go.
 *
 * @module react/artifacts
 */

import { useCallback } from 'react';
import {
  ArtifactOpeners,
  resolveArtifactOpener,
  type ArtifactOpener,
  type ArtifactOpenerResolution,
  type ArtifactRef,
} from '../core/artifacts';
import type { Contribution } from '../core/contributions';
import { useContributions } from './host';

/** Every opener contributed to the platform this tree is mounted in, live. */
export function useArtifactOpeners(): Contribution<ArtifactOpener>[] {
  return useContributions(ArtifactOpeners);
}

/**
 * Which opener takes an artifact, or why none does — a function, re-made when
 * a plugin that opens artifacts is switched on or off.
 */
export function useArtifactOpenerResolver(): (
  ref: Pick<ArtifactRef, 'type'>,
) => ArtifactOpenerResolution {
  const openers = useArtifactOpeners();
  return useCallback((ref) => resolveArtifactOpener(openers, ref), [openers]);
}
