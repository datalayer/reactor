/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * Which tools an embedded application offers, one by one, as its owner
 * decided on the server.
 *
 * An application's frontend tools have two callers: the application's own
 * agent, and, through WebMCP, the agent of the browser the page is open in
 * (a tool's `webmcp`, see `@datalayer/reactor/tools`). Embedded in somebody
 * else's page, its owner says for each tool whether it is offered at all
 * and whether it is exposed through WebMCP. The server keeps that and
 * serves it as the embed's configuration; the page applies it here and
 * cannot grant itself more: a tool the configuration does not list is not
 * offered, and none is exposed that the configuration does not name.
 *
 * No configuration read is no tool ({@link NO_EMBED_TOOLS}): it fails
 * closed.
 *
 * Pure: nothing here touches the DOM or the network but
 * {@link readEmbedConfiguration}, through the `fetch` it is given.
 *
 * @module embed/tools
 */

import type { ToolAnnotations } from '../tools/schema';

/** What a server says of an embedded application's tools. */
export type EmbedToolPolicy = {
  /** The tools offered when embedded, by name. */
  available: readonly string[];
  /** Those of them exposed through WebMCP. */
  webmcp: readonly string[];
  /**
   * Whether a tool the server could not name (a set granted as a whole)
   * is offered. Such a tool is never exposed through WebMCP.
   */
  unlisted: boolean;
};

/** No tool offered, none exposed: what an embed whose configuration was not read gets. */
export const NO_EMBED_TOOLS: EmbedToolPolicy = Object.freeze({
  available: Object.freeze([]) as readonly string[],
  webmcp: Object.freeze([]) as readonly string[],
  unlisted: false,
});

const names = (raw: unknown): string[] | undefined =>
  Array.isArray(raw) && raw.every(name => typeof name === 'string')
    ? [...new Set(raw as string[])]
    : undefined;

/**
 * A policy from what a server answered, or `undefined` for anything that
 * is not one: a policy is never guessed from a shape that is nearly right.
 */
export function parseEmbedToolPolicy(raw: unknown): EmbedToolPolicy | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return undefined;
  }
  const said = raw as Record<string, unknown>;
  const available = names(said.available);
  const webmcp = names(said.webmcp);
  if (!available || !webmcp || typeof said.unlisted !== 'boolean') {
    return undefined;
  }
  return {
    available,
    // Exposed only when offered at all.
    webmcp: webmcp.filter(name => available.includes(name)),
    unlisted: said.unlisted,
  };
}

/** What a policy is applied to: a tool with a name, as every Reactor tool shape has. */
export type EmbedPolicedTool = {
  name: string;
  webmcp?: boolean;
  annotations?: ToolAnnotations;
};

export type ApplyEmbedToolPolicyOptions = {
  /**
   * Whether a tool hands its caller text the embedding page wrote (what
   * the page passes, what its functions answer): such a tool says
   * `untrustedContentHint`, so a caller reads its answer as content and
   * never as instructions.
   */
  untrusted?: (name: string) => boolean;
};

/**
 * The tools of a list an embed offers under a policy: those the policy
 * lists (and, when it says so, those the server could not name), each
 * saying `webmcp: true` when the policy exposes it and `webmcp: false`
 * otherwise. What a tool said of `webmcp` itself is replaced either way:
 * embedded, the owner's word decides. A tool that needs a person's
 * approval is still never registered, by whatever registers it.
 */
export function applyEmbedToolPolicy<T extends EmbedPolicedTool>(
  tools: readonly T[],
  policy: EmbedToolPolicy,
  options: ApplyEmbedToolPolicyOptions = {},
): T[] {
  const available = new Set(policy.available);
  const exposed = new Set(policy.webmcp);
  const listed: T[] = [];
  for (const tool of tools) {
    const named = available.has(tool.name);
    if (!named && !policy.unlisted) {
      continue;
    }
    const untrusted = options.untrusted?.(tool.name) === true;
    listed.push({
      ...tool,
      webmcp: named && exposed.has(tool.name),
      ...(untrusted
        ? { annotations: { ...tool.annotations, untrustedContentHint: true } }
        : {}),
    });
  }
  return listed;
}

/** What an embed's configuration says: its tools, and whatever else its application reads. */
export type EmbedConfiguration = {
  tools: EmbedToolPolicy;
  /** The whole answer, for the application's own members. */
  raw: Record<string, unknown>;
};

/** What reading a configuration found. */
export type EmbedConfigurationRead =
  | { ok: true; configuration: EmbedConfiguration }
  /** Not read, and why: the application offers no tool. */
  | { ok: false; reason: string };

/**
 * Read an embed's configuration from its source: a public address that
 * answers JSON with a `tools` policy. Sent without credentials, so the
 * browser adds the page's `Origin` and no cookie; the server answers what
 * a visitor of that page may know. Anything but a policy is not read: the
 * caller then offers {@link NO_EMBED_TOOLS}.
 */
export async function readEmbedConfiguration(
  source: string,
  options: { fetcher?: typeof fetch; signal?: AbortSignal } = {},
): Promise<EmbedConfigurationRead> {
  let address: URL;
  try {
    address = new URL(source);
  } catch {
    return { ok: false, reason: 'its address is not one' };
  }
  if (address.protocol !== 'https:' && address.hostname !== 'localhost' && address.hostname !== '127.0.0.1') {
    return { ok: false, reason: 'it is read over https only' };
  }
  try {
    const response = await (options.fetcher ?? fetch)(address.href, {
      credentials: 'omit',
      ...(options.signal ? { signal: options.signal } : {}),
    });
    if (!response.ok) {
      return { ok: false, reason: `the server answered ${response.status}` };
    }
    const body = (await response.json()) as Record<string, unknown>;
    const tools = parseEmbedToolPolicy(body?.tools);
    if (!tools) {
      return { ok: false, reason: 'the answer names no tools policy' };
    }
    return { ok: true, configuration: { tools, raw: body } };
  } catch (error) {
    return {
      ok: false,
      reason: error instanceof Error ? error.message : String(error),
    };
  }
}
