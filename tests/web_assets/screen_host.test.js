import { afterEach, beforeEach, expect, test } from "bun:test";

import { createScreenHost } from "../../src/bokucho/web/assets/screen_host.js";

// Only what the host touches: a dataset, being hidden, removal.
const fakeNode = () => ({ dataset: {}, hidden: false, remove() {} });
const fakeContainer = () => ({ ...fakeNode(), append() {}, replaceChildren() {} });

let savedDocument;

beforeEach(() => {
  savedDocument = globalThis.document;
  globalThis.document = { createElement: fakeNode };
});

afterEach(() => {
  globalThis.document = savedDocument;
});

const screenThat = (answer) => ({ mount: () => ({ confirmDiscard: async () => answer }) });

test("a kept screen holding unsaved work can refuse a rebuild", async () => {
  const host = createScreenHost(fakeContainer(), { persistentRoutes: new Set(["model"]) });
  host.show("model", screenThat(false), {});
  host.show("settings", { mount: () => ({}) }, {});

  expect(await host.confirmClear()).toBe(false);
});

test("a rebuild goes ahead once every kept screen lets its work go", async () => {
  const host = createScreenHost(fakeContainer(), { persistentRoutes: new Set(["model"]) });
  host.show("model", screenThat(true), {});
  host.show("settings", { mount: () => ({}) }, {});

  expect(await host.confirmClear()).toBe(true);
});
