import assert from "node:assert/strict";
import test from "node:test";

import {
  applyApprovalRequest,
  applyApprovalResolved,
  approvalInput,
  approvalLabel,
  awaitingApproval,
  inputNote,
  remainingText,
} from "./toolApproval.mjs";

const CARD = {
  toolCallId: "tu-1",
  toolName: "shell",
  toolType: "builtin",
  input: '{"command": "rm -rf build"}',
  inputTruncated: false,
  expiresAt: 2_000,
};

const conversation = () => [
  { id: "u1", type: "human", content: "빌드 폴더 지워줘" },
  {
    id: "m1",
    type: "ai",
    content: "",
    tool_calls: [{ id: "tu-1", name: "shell", args: {}, status: "pending" }],
  },
];

const callOf = (messages, id = "tu-1") =>
  messages.flatMap((m) => m.tool_calls ?? []).find((c) => c.id === id);

test("a question is attached to the tool call it is about", () => {
  const next = applyApprovalRequest(conversation(), CARD);
  const call = callOf(next);
  assert.deepEqual(call.approvalRequest, {
    toolName: "shell",
    input: '{"command": "rm -rf build"}',
    inputTruncated: false,
    expiresAt: 2_000,
  });
  assert.equal(awaitingApproval(call), true);
});

test("the original conversation is not mutated", () => {
  const before = conversation();
  applyApprovalRequest(before, CARD);
  assert.equal(callOf(before).approvalRequest, undefined);
});

test("a question for a call the chat has not seen yet opens that call", () => {
  const messages = [
    { id: "u1", type: "human", content: "hi" },
    { id: "m1", type: "ai", content: "" },
  ];
  const next = applyApprovalRequest(messages, CARD);
  const call = callOf(next);
  assert.equal(call.name, "shell");
  assert.equal(call.status, "pending");
  assert.deepEqual(call.args, { command: "rm -rf build" });
  assert.equal(awaitingApproval(call), true);
});

test("a question with no assistant message yet opens one", () => {
  const next = applyApprovalRequest([{ id: "u1", type: "human", content: "hi" }], CARD);
  assert.equal(next.at(-1).type, "ai");
  assert.equal(awaitingApproval(callOf(next)), true);
});

test("the answer settles the card", () => {
  const asked = applyApprovalRequest(conversation(), CARD);
  const next = applyApprovalResolved(asked, { toolCallId: "tu-1", decision: "allowed_for_thread" });
  const call = callOf(next);
  assert.equal(call.approval, "allowed_for_thread");
  assert.equal(awaitingApproval(call), false);
});

test("an answer for a call nobody knows changes nothing", () => {
  const messages = conversation();
  assert.equal(applyApprovalResolved(messages, { toolCallId: "nope", decision: "denied" }), messages);
  assert.equal(applyApprovalResolved(messages, {}), messages);
});

test("a replayed question does not reopen a settled card", () => {
  const settled = applyApprovalResolved(applyApprovalRequest(conversation(), CARD), {
    toolCallId: "tu-1",
    decision: "denied",
  });
  const replayed = applyApprovalRequest(settled, CARD);
  assert.equal(replayed, settled);
  assert.equal(awaitingApproval(callOf(replayed)), false);
});

test("a refused or lapsed call is no longer running", () => {
  for (const decision of ["denied", "expired"]) {
    const next = applyApprovalResolved(applyApprovalRequest(conversation(), CARD), {
      toolCallId: "tu-1",
      decision,
    });
    assert.equal(callOf(next).status, "interrupted");
  }
  const allowed = applyApprovalResolved(applyApprovalRequest(conversation(), CARD), {
    toolCallId: "tu-1",
    decision: "allowed",
  });
  assert.equal(callOf(allowed).status, "pending");
});

test("a call saved with its answer is not awaiting one", () => {
  assert.equal(awaitingApproval({ id: "x", approval: "denied" }), false);
  assert.equal(awaitingApproval({ id: "x" }), false);
  assert.equal(awaitingApproval(undefined), false);
});

test("every outcome has a label", () => {
  assert.equal(approvalLabel("allowed"), "허용됨");
  assert.equal(approvalLabel("allowed_for_thread"), "이 대화에서 계속 허용됨");
  assert.equal(approvalLabel("denied"), "거부됨");
  assert.equal(approvalLabel("expired"), "시간 초과로 실행되지 않음");
  assert.equal(approvalLabel("something-new"), null);
  assert.equal(approvalLabel(undefined), null);
});

test("a cut-off input says so", () => {
  assert.equal(inputNote(true), "일부만 표시");
  assert.equal(inputNote(false), null);
});

test("the input is shown as a tree when it is JSON and as text when it is not", () => {
  assert.deepEqual(approvalInput('{"command": "ls"}'), { json: { command: "ls" } });
  // A cut-off input is rarely valid JSON any more.
  assert.deepEqual(approvalInput('{"command": "cat big'), { text: '{"command": "cat big' });
  assert.deepEqual(approvalInput(""), { text: "" });
  assert.deepEqual(approvalInput('"just a string"'), { text: '"just a string"' });
});

test("the time left is said in minutes, then seconds", () => {
  assert.equal(remainingText(2_000, 1_000_000), "16분 남음");
  assert.equal(remainingText(2_000, 1_880_000), "2분 남음");
  assert.equal(remainingText(2_000, 1_955_000), "45초 남음");
  assert.equal(remainingText(2_000, 2_000_000), "곧 만료");
  assert.equal(remainingText(2_000, 2_500_000), "곧 만료");
  assert.equal(remainingText(undefined, 1_000), "");
});

// ChatInterface rebuilds every tool call it draws; found live on 2026-12-13 that
// the rebuilt call had lost the question, so the card never appeared.
test("a tool call rebuilt for display keeps its question and its answer", async () => {
  const { approvalFields } = await import("./toolApproval.mjs");
  const request = { toolName: "shell", input: "{}", inputTruncated: false, expiresAt: 10 };
  assert.deepEqual(approvalFields({ id: "a", approvalRequest: request }), { approvalRequest: request });
  assert.deepEqual(approvalFields({ id: "a", approval: "denied" }), { approval: "denied" });
  assert.deepEqual(
    approvalFields({ id: "a", approvalRequest: request, approval: "allowed" }),
    { approvalRequest: request, approval: "allowed" },
  );
});

test("a tool call that was never asked about gains no approval fields", async () => {
  const { approvalFields } = await import("./toolApproval.mjs");
  assert.deepEqual(approvalFields({ id: "a", name: "shell" }), {});
  assert.deepEqual(approvalFields(undefined), {});
});

test("Stop settles an open question as refused, the way the server stores it", async () => {
  const { closeOpenApprovals, applyApprovalRequest, approvalLabel } = await import("./toolApproval.mjs");
  const asked = applyApprovalRequest(conversation(), CARD);
  const closed = closeOpenApprovals(asked, "denied");
  assert.equal(callOf(closed).approval, "denied");
  assert.equal(callOf(closed).status, "interrupted");
  assert.ok(approvalLabel(callOf(closed).approval));
});

test("a turn that ends by itself with a question open shows the call as not run, without inventing an answer", async () => {
  const { closeOpenApprovals, applyApprovalRequest } = await import("./toolApproval.mjs");
  const closed = closeOpenApprovals(applyApprovalRequest(conversation(), CARD), null);
  assert.equal(callOf(closed).approval, undefined);
  assert.equal(callOf(closed).status, "interrupted");
});

test("closing open questions leaves answered and never-asked calls alone", async () => {
  const { closeOpenApprovals, applyApprovalRequest, applyApprovalResolved } = await import("./toolApproval.mjs");
  const plain = conversation();
  assert.equal(closeOpenApprovals(plain, "denied"), plain);
  const answered = applyApprovalResolved(applyApprovalRequest(conversation(), CARD), { toolCallId: "tu-1", decision: "allowed" });
  assert.equal(closeOpenApprovals(answered, "denied"), answered);
});
