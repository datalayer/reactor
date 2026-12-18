/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * Spaces and artifacts as Datalayer's Spacer answers them: its records carry
 * their fields under Solr names (`uid`, `name_t`, `type_s`…). Kept apart from
 * the source so they are read without the platform's client.
 *
 * @module records
 */

import type { Space, SpaceArtifact } from './source';

export type RawRecord = Record<string, unknown>;

const text = (value: unknown): string | undefined => (typeof value === 'string' && value ? value : undefined);
export const records = (value: unknown): RawRecord[] =>
  (Array.isArray(value) ? value : value ? [value] : []).filter(
    (entry): entry is RawRecord => Boolean(entry) && typeof entry === 'object',
  );

/** A space as Spacer answers it. */
export const toSpace = (raw: RawRecord): Space | undefined => {
  const id = text(raw.uid);
  if (!id) {
    return undefined;
  }
  return {
    id,
    name: text(raw.name_t) ?? text(raw.handle_s) ?? id,
    handle: text(raw.handle_s),
    description: text(raw.description_t),
    public: raw.public_b === true,
  };
};

/** An artifact of a space as Spacer answers it; none for a record that says not what it is. */
export const toArtifact = (raw: RawRecord, spaceId: string): SpaceArtifact | undefined => {
  const id = text(raw.uid);
  const type = text(raw.type_s);
  if (!id || !type) {
    return undefined;
  }
  return {
    id,
    type,
    name: text(raw.name_t) ?? text(raw.handle_s) ?? `Untitled ${type}`,
    description: text(raw.description_t),
    modified: text(raw.last_update_ts_dt) ?? text(raw.creation_ts_dt),
    spaceId,
  };
};
