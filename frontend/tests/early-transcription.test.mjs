import assert from "node:assert/strict";
import { test } from "node:test";
import { createEarlyTranscription, earlyPauseMs } from "../app/early-transcription.ts";

test("WebM uses early recognition by default and the A/B setting accepts only the tested delays", () => {
  const webm = "audio/webm;codecs=opus";
  const defaultMs = earlyPauseMs(webm, "");
  assert.equal(defaultMs, 200);
  assert.equal(earlyPauseMs(webm, "?early_stt=1"), defaultMs);
  assert.equal(earlyPauseMs(webm, "?early_ms=140"), 140);
  assert.equal(earlyPauseMs(webm, "?early_ms=200"), 200);
  assert.equal(earlyPauseMs(webm, "?early_ms=300"), 300);
  assert.equal(earlyPauseMs(webm, "?early_ms=0"), defaultMs);
  assert.equal(earlyPauseMs(webm, "?early_stt=0&early_ms=200"), undefined);
  assert.equal(earlyPauseMs("audio/mp4", "?early_ms=200"), undefined);
});

test("a late reply for the discarded bid cannot replace the corrected bid", async () => {
  const early = createEarlyTranscription();
  const first = Promise.withResolvers();
  early.start(() => first.promise);
  early.cancel();
  early.start(async () => "Предложи 500, нет, 550");
  first.resolve("Предложи 500");
  await Promise.resolve();
  assert.equal(early.takeReady(() => true), "Предложи 500, нет, 550");
  assert.equal(early.takeReady(() => true), undefined);
});

test("a pending early result does not block recognition of the full recording", async () => {
  const early = createEarlyTranscription();
  const pending = Promise.withResolvers();
  early.start(() => pending.promise);
  early.start(() => assert.fail("Duplicate recognition request"));
  assert.equal(early.takeReady(() => true), undefined);
  pending.resolve("Найди выгодный заказ");
  await Promise.resolve();
  assert.equal(early.takeReady(() => true), undefined);
});

test("resumed speech discards the prefix even if the partial result already arrived", async () => {
  const early = createEarlyTranscription();
  let signal;
  early.start(async value => {
    signal = value;
    return "Предложи";
  });
  await Promise.resolve();
  early.cancel();
  assert.ok(signal.aborted);
  assert.equal(early.takeReady(() => true), undefined);
});

test("an undecodable prefix falls back to recognition of the full recording", async () => {
  const early = createEarlyTranscription();
  early.start(async () => { throw new Error("Invalid WebM prefix"); });
  await Promise.resolve();
  assert.equal(early.takeReady(() => true), undefined);
});

test("the shorter silence applies only to a recognized lookup and resets when speech resumes", async () => {
  const isLookup = result => result.fast_end === true;
  const pending = Promise.withResolvers();
  const early = createEarlyTranscription();
  early.start(() => pending.promise);
  assert.equal(early.silenceMs(isLookup), 1000);
  pending.resolve({ fast_end: true });
  await Promise.resolve();
  assert.equal(early.silenceMs(isLookup), 500);
  early.cancel();
  assert.equal(early.silenceMs(isLookup), 1000);
  early.start(async () => ({ fast_end: false }));
  await Promise.resolve();
  assert.equal(early.silenceMs(isLookup), 1000);
  assert.equal(early.takeReady(isLookup), undefined);
});
