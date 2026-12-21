/*
 * Copyright (c) 2026-Present Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * Embed a Reactor application in any web page: one script tag and one
 * custom element.
 *
 * - `tag`: the snippet a host pastes, and what its Content-Security-Policy
 *   must allow;
 * - `loader`: the script the tag loads;
 * - `element`: the custom element the application is mounted in, in a
 *   shadow root;
 * - `host`: the bridge between the page and the application;
 * - `tools`: which of the application's tools are offered when embedded,
 *   and which are exposed through WebMCP, as its server says.
 *
 * @module embed
 */

export * from './tag';
export * from './loader';
export * from './host';
export * from './tools';
export * from './element';
