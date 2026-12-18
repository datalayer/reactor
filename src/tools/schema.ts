/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * What a tool is, said once for every host: its names, what the model is
 * told, the JSON Schema of what it takes, and the operation that does it.
 *
 * Moved here from `@datalayer/jupyter-react/tools` (6 November 2026): the
 * notebook was the first document with tools, and the shape it settled on is
 * the one a Lexical document, a deck, a sheet and an arena share. The
 * reactor is where every host reads one vocabulary, so the vocabulary lives
 * here and the notebook's definitions import it.
 *
 * @module tools/schema
 */

/** How a host presents a tool: confirmations, invocation lines, ranking. */
export interface ToolConfig<TParams = unknown> {
  /** Confirmation message from parameters */
  confirmationMessage?: (params: TParams) => string;
  /** Invocation message from parameters */
  invocationMessage?: (params: TParams) => string;
  /** Require user confirmation */
  requiresConfirmation?: boolean;
  /** Can be referenced in prompts */
  canBeReferencedInPrompt?: boolean;
  /** Priority for suggestion ranking */
  priority?: 'low' | 'medium' | 'high';
  /** Platform-specific config extensions */
  [key: string]: unknown;
}

/**
 * What a tool says of its own effects, in WebMCP's words (`ToolAnnotations`
 * of https://webmachinelearning.github.io/webmcp/): hints a caller reads
 * before it calls, never a protection of the handler.
 */
export type ToolAnnotations = {
  /** It reads and changes nothing. */
  readOnlyHint?: boolean;
  /** What it answers holds content the page's author did not write (a person's, another site's). */
  untrustedContentHint?: boolean;
  /**
   * What it does is significant or cannot be undone: a deletion, a
   * publication, a payment. A host that exposes tools by default leaves it
   * out unless the tool says `webmcp: true` itself.
   */
  consequentialHint?: boolean;
};

/**
 * The JSON Schema a tool's parameters are described with. A type literal,
 * not an interface: a host that takes any JSON Schema (`Record<string,
 * unknown>`) takes it as it is.
 */
export type ToolParameters = {
  type: 'object';
  properties: Record<string, unknown>;
  required?: string[];
};

/** One tool, as a model is told it and as a host runs it. */
export interface ToolDefinition<TParams = unknown> {
  /** Vendor-prefixed tool name (e.g., "datalayer_insertCell") */
  name: string;
  /** Display name */
  displayName: string;
  /** User-facing reference name (e.g., "insertCell") */
  toolReferenceName: string;
  /** Tool description */
  description: string;
  /** JSON Schema for parameters */
  parameters: ToolParameters;
  /** Operation handler name */
  operation: string;
  /** Tool configuration */
  config?: ToolConfig<TParams>;
  /** Categorization tags */
  tags?: string[];
  /** What it says of its own effects: read-only, untrusted content, consequential. */
  annotations?: ToolAnnotations;
  /**
   * Whether a browser's agent may call it too, through WebMCP, while the
   * page is open: `true` offers it, `false` never does, and left out it
   * follows its host's default (the platform's `webmcp` option). A tool
   * whose `config.requiresConfirmation` is set is never offered: a browser's
   * agent has nobody to ask.
   */
  webmcp?: boolean;
  /**
   * The tool streams: its call returns at once, *subscribed*, and the host
   * keeps pushing events until the subscription ends — an arena saying
   * where the ball is, rather than waiting to be asked. Its operation has a
   * `subscribe` beside its `execute`.
   */
  streams?: boolean;
}
