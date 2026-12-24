/**
 * What a turn the server would not start leaves behind in the chat.
 *
 * A 4xx answer to the stream request comes before the run is claimed: the turn
 * did not run and nothing was saved, so the message can come off the screen and
 * go back into the box. A 5xx, a gateway timeout or a dropped connection says
 * nothing of the kind — the run lives on the server and may be going on — so
 * those keep the message where it is; sending it again could run it twice.
 */

/** @param {unknown} error */
export function isRefusal(error) {
  const name = error && typeof error === "object" ? error.name : undefined;
  return name === "TurnRefusedError" || name === "RunInFlightError";
}

/**
 * The conversation without the message this turn showed before the server answered.
 * @template {{ type?: string }} M
 * @param {M[]} messages
 * @returns {M[]}
 */
export function withoutUnsentTurn(messages) {
  const last = messages[messages.length - 1];
  return last && last.type === "human" ? messages.slice(0, -1) : messages;
}
