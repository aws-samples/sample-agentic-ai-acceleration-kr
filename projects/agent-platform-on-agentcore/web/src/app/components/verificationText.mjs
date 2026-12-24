/**
 * The words of a verification note (VerificationNote.tsx).
 *
 * Two kinds reach the chat. The runtime's own, for a figure it computed several
 * ways (`k`, `agreement`, `tie`); and the server's grounding check, which
 * compared an answer that used a knowledge base with the text it retrieved
 * (`method: "grounding"`, `score`, `threshold`). Each clause is omitted when its
 * field is missing, so a note that carries only a verdict still reads cleanly.
 */

const percent = (ratio) => `${Math.round(ratio * 100)}%`;

/**
 * A label that replaces the generic verdict label, or null to keep it.
 * @param {{ method?: string, verdict?: string }} v
 */
export function verdictLabel(v) {
  if (v.method !== "grounding") return null;
  return (v.verdict || "").toUpperCase() === "PASS" ? "문서 근거 확인" : "문서 근거 부족";
}

/**
 * The evidence, in words; starts with " · " or is empty.
 * @param {Record<string, any>} v
 */
export function describeVerification(v) {
  if (v.method === "grounding") return describeGrounding(v);

  const parts = [];
  if (typeof v.k === "number" && v.k > 1) {
    parts.push(
      typeof v.n_valid === "number" && v.n_valid !== v.k
        ? `${v.k}개 중 ${v.n_valid}개 실행 성공`
        : `후보 ${v.k}개 실행`
    );
  }
  // Agreement is a ratio; shown as a percentage because that is how a reader
  // judges "most of them agreed".
  if (typeof v.agreement === "number") parts.push(`합의도 ${percent(v.agreement)}`);
  if (v.tie) parts.push("결과가 갈렸습니다");
  if (v.order_sensitive) parts.push("정렬 순서에 민감한 질의");
  return parts.length > 0 ? ` · ${parts.join(", ")}` : "";
}

function describeGrounding(v) {
  const passed = (v.verdict || "").toUpperCase() === "PASS";
  const numbers = [];
  if (typeof v.score === "number") numbers.push(`근거 점수 ${percent(v.score)}`);
  if (!passed && typeof v.threshold === "number") numbers.push(`기준 ${percent(v.threshold)}`);
  const sentence = passed ? "참조 문서와 일치" : "참조 문서에서 확인되지 않는 내용이 있을 수 있습니다";
  const tail = numbers.length > 0 ? ` (${numbers.join(", ")})` : "";
  return ` · ${sentence}${tail}${v.partial ? " · 앞부분만 검사" : ""}`;
}
