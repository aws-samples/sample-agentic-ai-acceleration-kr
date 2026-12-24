/**
 * What an approver confirms before a registry record goes live. The server
 * refuses an approval missing any of these (services/registry_review.py) and
 * keeps the confirmed items in the audit ledger; a server test pins the keys.
 */
export const REVIEW_ITEMS = [
  {
    key: "source",
    label: "출처",
    hint: "누가 만들었고 어디서 배포되는지 확인했습니다.",
  },
  {
    key: "permissions",
    label: "권한 범위",
    hint: "쓰는 툴, 자격 증명, 실행 역할이 용도에 필요한 만큼입니다.",
  },
  {
    key: "network",
    label: "네트워크 접근",
    hint: "호출하는 엔드포인트와 외부로 나가는 데이터를 확인했습니다.",
  },
];

/**
 * True when every item is ticked.
 * @param {Iterable<string>} ticked
 */
export function reviewComplete(ticked) {
  const set = new Set(ticked);
  return REVIEW_ITEMS.every((item) => set.has(item.key));
}
