import assert from "node:assert/strict";
import { test } from "node:test";

import { describeVerification, verdictLabel } from "./verificationText.mjs";

test("a grounded knowledge-base answer says what it was checked against", () => {
  const note = { method: "grounding", verdict: "PASS", score: 0.93, threshold: 0.7 };
  assert.equal(verdictLabel(note), "문서 근거 확인");
  assert.equal(describeVerification(note), " · 참조 문서와 일치 (근거 점수 93%)");
});

test("an answer the documents do not support is a caution with both numbers", () => {
  const note = { method: "grounding", verdict: "WARN", score: 0.12, threshold: 0.7 };
  assert.equal(verdictLabel(note), "문서 근거 부족");
  assert.equal(
    describeVerification(note),
    " · 참조 문서에서 확인되지 않는 내용이 있을 수 있습니다 (근거 점수 12%, 기준 70%)"
  );
});

test("a long answer says only its first part was checked", () => {
  const note = { method: "grounding", verdict: "PASS", score: 1, threshold: 0.7, partial: true };
  assert.equal(describeVerification(note), " · 참조 문서와 일치 (근거 점수 100%) · 앞부분만 검사");
});

test("the runtime's own notes keep their wording", () => {
  assert.equal(verdictLabel({ verdict: "PASS" }), null);
  assert.equal(describeVerification({ verdict: "PASS", k: 3, agreement: 1 }), " · 후보 3개 실행, 합의도 100%");
  assert.equal(describeVerification({ verdict: "WARN", k: 3, n_valid: 2, tie: true }), " · 3개 중 2개 실행 성공, 결과가 갈렸습니다");
  assert.equal(describeVerification({ verdict: "PASS" }), "");
});
