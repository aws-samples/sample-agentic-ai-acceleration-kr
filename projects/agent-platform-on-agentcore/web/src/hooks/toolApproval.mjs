/**
 * Tool confirmation cards — the rules, separated from the hook and the card.
 *
 * A harness whose builder marked a tool asks the person in the chat before it
 * runs that tool. The server sends `toolApprovalRequest` when the question is
 * open and `toolApprovalResolved` once it is answered (by this browser, another
 * tab, a Stop, or the clock). Both are written onto the tool call they are
 * about, so the card sits where the call is and a reopened thread shows what
 * happened from the same field the server stored (`approval`).
 *
 * Plain `.mjs` so `node --test` can exercise it, following applyToolResult.mjs.
 */

const LABELS = {
  allowed: "허용됨",
  allowed_for_thread: "이 대화에서 계속 허용됨",
  denied: "거부됨",
  expired: "시간 초과로 실행되지 않음",
};

/** What the chat says about a settled card, or null for an unknown outcome. */
export function approvalLabel(decision) {
  return LABELS[decision] ?? null;
}

/** Whether this tool call is waiting on the person. */
export function awaitingApproval(toolCall) {
  return Boolean(toolCall?.approvalRequest) && !toolCall?.approval;
}

export function inputNote(inputTruncated) {
  return inputTruncated ? "일부만 표시" : null;
}

/**
 * The input as the card draws it: a tree when it is a JSON object or array,
 * the text itself otherwise (a cut-off input is rarely valid JSON any more).
 */
export function approvalInput(input) {
  const text = typeof input === "string" ? input : "";
  try {
    const parsed = JSON.parse(text);
    if (parsed !== null && typeof parsed === "object") return { json: parsed };
  } catch {
    // not JSON: shown as written
  }
  return { text };
}

/** "3분 남음" for a deadline in epoch seconds and a clock in milliseconds. */
export function remainingText(expiresAt, nowMs) {
  if (typeof expiresAt !== "number") return "";
  const seconds = Math.floor(expiresAt - nowMs / 1000);
  if (seconds <= 0) return "곧 만료";
  if (seconds < 60) return `${seconds}초 남음`;
  return `${Math.floor(seconds / 60)}분 남음`;
}

function findCall(messages, toolCallId) {
  for (let i = messages.length - 1; i >= 0; i--) {
    const calls = messages[i]?.type === "ai" ? messages[i].tool_calls : null;
    if (!Array.isArray(calls)) continue;
    const j = calls.findIndex((call) => call?.id === toolCallId);
    if (j >= 0) return [i, j];
  }
  return null;
}

function withCall(messages, i, j, change) {
  const next = [...messages];
  next[i] = {
    ...messages[i],
    tool_calls: messages[i].tool_calls.map((call, k) => (k === j ? change(call) : call)),
  };
  return next;
}

/**
 * The conversation with the question attached to its tool call.
 *
 * The call is normally there already (its `toolUse` block precedes the hook).
 * When it is not — a reattach that joined late — the call is opened on the last
 * assistant message, so the card always has somewhere to be. A question for a
 * call that is already settled is a replay and changes nothing.
 */
export function applyApprovalRequest(messages, event) {
  if (!Array.isArray(messages)) return [];
  const toolCallId = event?.toolCallId;
  if (!toolCallId) return messages;
  const request = {
    toolName: event.toolName ?? "",
    input: event.input ?? "",
    inputTruncated: Boolean(event.inputTruncated),
    expiresAt: event.expiresAt,
  };

  const found = findCall(messages, toolCallId);
  if (found) {
    const [i, j] = found;
    if (messages[i].tool_calls[j].approval) return messages;
    return withCall(messages, i, j, (call) => ({ ...call, approvalRequest: request }));
  }

  const shown = approvalInput(request.input);
  const call = {
    id: toolCallId,
    name: request.toolName,
    args: shown.json && !Array.isArray(shown.json) ? shown.json : {},
    status: "pending",
    approvalRequest: request,
  };
  const next = [...messages];
  let index = -1;
  for (let i = next.length - 1; i >= 0; i--) {
    if (next[i]?.type === "ai") {
      index = i;
      break;
    }
    if (next[i]?.type === "human") break;
  }
  if (index < 0) {
    next.push({ id: `msg-${toolCallId}`, type: "ai", content: "", tool_calls: [call] });
    return next;
  }
  next[index] = { ...next[index], tool_calls: [...(next[index].tool_calls ?? []), call] };
  return next;
}

/**
 * The conversation with the card settled. A refused or lapsed call will never
 * run, so it stops showing as in progress. Returns the original array for an
 * unknown call, so React can skip the re-render.
 */
export function applyApprovalResolved(messages, event) {
  if (!Array.isArray(messages)) return [];
  const toolCallId = event?.toolCallId;
  const decision = event?.decision;
  if (!toolCallId || !decision) return messages;
  const found = findCall(messages, toolCallId);
  if (!found) return messages;
  const [i, j] = found;
  const refused = decision === "denied" || decision === "expired";
  return withCall(messages, i, j, (call) => ({
    ...call,
    approval: decision,
    status: refused && call.status === "pending" ? "interrupted" : call.status,
  }));
}

/**
 * The confirmation fields of a tool call, for code that rebuilds the call
 * object before drawing it (ChatInterface does). Spread into the rebuilt call;
 * empty for a call nobody was asked about, so such a call is left as it was.
 *
 * @param {{approvalRequest?: object, approval?: string} | null | undefined} toolCall
 */
export function approvalFields(toolCall) {
  const out = {};
  if (toolCall?.approvalRequest) out.approvalRequest = toolCall.approvalRequest;
  if (toolCall?.approval) out.approval = toolCall.approval;
  return out;
}

/**
 * The conversation once its turn is over, with no question left open.
 *
 * A card can only be answered while the turn runs. When the turn ends with one
 * still open, the call it was for did not run: it is shown as interrupted, and
 * — when the person pressed Stop, which the server stores as a refusal — as
 * refused. Without a decision nothing is claimed about the answer.
 *
 * Returns the original array when no question was open.
 *
 * @template M
 * @param {M[] | undefined} messages
 * @param {"denied" | "expired" | null} [decision]
 * @returns {M[]}
 */
export function closeOpenApprovals(messages, decision = null) {
  if (!Array.isArray(messages)) return [];
  let changed = false;
  const next = messages.map((message) => {
    const calls = message?.tool_calls;
    if (!Array.isArray(calls) || !calls.some(awaitingApproval)) return message;
    changed = true;
    return {
      ...message,
      tool_calls: calls.map((call) => {
        if (!awaitingApproval(call)) return call;
        const closed = { ...call, status: "interrupted" };
        if (decision) closed.approval = decision;
        return closed;
      }),
    };
  });
  return changed ? next : messages;
}
