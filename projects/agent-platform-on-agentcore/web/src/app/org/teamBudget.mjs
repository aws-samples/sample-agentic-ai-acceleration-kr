/**
 * How a team's spend today reads against its daily alert and its daily limit.
 * Pure, so the tiers are pinned by teamBudget.test.mjs and shared by the
 * Organization table, the team sheet and the Insights team panel.
 *
 * Two lines, two meanings. The alert is a line the admin drew to watch; nothing
 * happens at it. The limit is enforced by the server: once today's spend
 * reaches it, the team's next turn is refused (services/budget_service.py).
 * These helpers only say which side of each line today is on.
 */

/** Spend at or above this share of the line reads as "근접" before it crosses. */
export const WARN_RATIO = 0.8;

const isSet = (usd) => typeof usd === "number" && usd > 0;

/**
 * @param {number | null | undefined} todayMicros  today's model cost; null when the ledger was not read
 * @param {number | null | undefined} alertUsd     the team's daily alert; null/0 when none is set
 * @param {number | null | undefined} [limitUsd]   the team's daily limit; null/0 when none is set
 * @returns {{ tone: "ok" | "warn" | "error" | "blocked" | "muted", ratio: number | null }}
 *   `blocked` at or over the limit, whatever the alert says. Under it the alert
 *   decides; with a limit and no alert, the limit's own 80% is the "근접" line.
 *   `muted` with a null ratio whenever there is nothing to compare — "no line"
 *   is not "ok".
 */
export function budgetTone(todayMicros, alertUsd, limitUsd) {
  if (todayMicros === null || todayMicros === undefined) return { tone: "muted", ratio: null };
  if (isSet(limitUsd)) {
    const ofLimit = todayMicros / (limitUsd * 1_000_000);
    if (ofLimit >= 1) return { tone: "blocked", ratio: ofLimit };
    if (!isSet(alertUsd)) return { tone: ofLimit >= WARN_RATIO ? "warn" : "ok", ratio: ofLimit };
  }
  if (!isSet(alertUsd)) return { tone: "muted", ratio: null };
  const ratio = todayMicros / (alertUsd * 1_000_000);
  if (ratio >= 1) return { tone: "error", ratio };
  if (ratio >= WARN_RATIO) return { tone: "warn", ratio };
  return { tone: "ok", ratio };
}

/**
 * A dollar amount from micros: cents from $1 up, four places below it, where a
 * day of light use would otherwise read as $0.00. `—` when unknown.
 */
export function formatUsd(micros) {
  if (micros === null || micros === undefined) return "—";
  const usd = micros / 1_000_000;
  return "$" + usd.toFixed(usd >= 1 || usd === 0 ? 2 : 4);
}

/** `$2.50 / 경고 $5.00 · 한도 $20.00`; each line says which one it is, and no line at all is `—`. */
export function formatBudgetCell(todayMicros, alertUsd, limitUsd) {
  const lines = [
    ...(isSet(alertUsd) ? ["경고 $" + alertUsd.toFixed(2)] : []),
    ...(isSet(limitUsd) ? ["한도 $" + limitUsd.toFixed(2)] : []),
  ];
  return formatUsd(todayMicros) + " / " + (lines.length ? lines.join(" · ") : "—");
}

/**
 * What a save sends for an amount input: the new value, `null` to clear it, or
 * `undefined` (leave the field out) when the admin did not touch it. A sheet
 * that re-sent every amount it had loaded would write its stale copy over a
 * limit someone else changed in the meantime.
 *
 * @param {string} input                      the input's text
 * @param {number | null | undefined} loaded  the value the form was filled from
 * @returns {number | null | undefined}
 */
export function changedAmount(input, loaded) {
  const next = input.trim() === "" ? null : Number(input);
  return next === (loaded ?? null) ? undefined : next;
}

// No word for "ok": within budget is the normal state, and a "여유" on every
// row made the ones that need a look ("근접", "초과", "차단") harder to find.
const TONE_LABEL = { warn: "근접", error: "초과", blocked: "차단" };

/** The badge word for a tone, or null when there is nothing to flag. */
export function budgetLabel(tone) {
  return TONE_LABEL[tone] ?? null;
}
