import { expect, test } from "bun:test";

import {
  orderedInterfaces,
  parameterFields,
  parameterProblem,
  parameterValues,
} from "../../src/bokucho/web/assets/screens/model_settings.js";

test("interfaces follow the order their providers are offered in", () => {
  const providers = [{ key: "gemini" }, { key: "claude" }];
  const interfaces = [
    { id: "claude-review", provider: "claude" },
    { id: "gemini-production", provider: "gemini" },
    { id: "retired", provider: "retired-provider" },
    { id: "gemini-batch", provider: "gemini" },
  ];

  expect(orderedInterfaces(providers, interfaces).map((item) => item.id)).toEqual([
    "gemini-production",
    "gemini-batch",
    "claude-review",
    "retired",
  ]);
});

test("a new interface starts from the backend's request settings", () => {
  expect(parameterFields(null)).toEqual({
    rpm: "0",
    tpm: "0",
    rpd: "0",
    batch_size: "20",
    max_request_tokens: "10240",
    context_units: "3",
    concurrency: "1",
    temperature: "",
    thinking_level: "",
  });
});

test("a saved interface's request settings come back unchanged from the form", () => {
  const item = {
    rpm: 15,
    tpm: 1000000,
    rpd: 1500,
    batch_size: 40,
    max_request_tokens: 8192,
    context_units: 5,
    concurrency: 2,
    temperature: 0.3,
    thinking_level: "low",
  };

  expect(parameterValues(parameterFields(item))).toEqual(item);
});

test("an unset temperature and thinking level stay with the provider", () => {
  const values = parameterValues(
    parameterFields({ temperature: null, thinking_level: null }),
  );

  expect(values.temperature).toBeNull();
  expect(values.thinking_level).toBeNull();
});

test("a cleared count is saved as zero, and cleared concurrency as one request", () => {
  const fields = parameterFields(null);
  for (const key of ["rpm", "batch_size", "context_units", "concurrency"]) fields[key] = " ";

  const values = parameterValues(fields);

  expect([values.rpm, values.batch_size, values.context_units]).toEqual([0, 0, 0]);
  expect(values.concurrency).toBe(1);
});

test("request settings the backend would refuse are caught before saving", () => {
  const fields = (changes) => ({ ...parameterFields(null), ...changes });

  expect(parameterProblem(fields({ rpm: "1.5" }))).toMatchObject({ key: "rpm", min: 0, max: null });
  expect(parameterProblem(fields({ tpm: "-1" }))).toMatchObject({ key: "tpm" });
  expect(parameterProblem(fields({ concurrency: "17" }))).toMatchObject({ key: "concurrency", max: 16 });
  expect(parameterProblem(fields({ temperature: "2.5" }))).toMatchObject({ key: "temperature", whole: false });
});

test("whole counts, a fractional temperature and blank fields are accepted", () => {
  const fields = {
    ...parameterFields(null),
    rpm: "",
    max_request_tokens: "1000",
    concurrency: "16",
    temperature: "1.5",
  };

  expect(parameterProblem(fields)).toBeNull();
});
