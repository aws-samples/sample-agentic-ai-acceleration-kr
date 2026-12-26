/**
 * Requests sent while a turn is running. The server keeps them on the
 * conversation and starts each when the one before it finishes; these helpers
 * keep the screen in step with that. See turnQueue.test.mjs.
 *
 * @typedef {{ id: string, type: string }} Msg
 * @typedef {{ message: any, config?: Record<string, unknown> }} QueuedTurn
 */

/**
 * What is still waiting. The server's list may be older than the screen: a
 * request it names can have started, and be in the transcript, by now.
 *
 * @param {QueuedTurn[] | undefined} queued
 * @param {Array<{ id?: string }>} messages
 * @returns {QueuedTurn[]}
 */
export function stillWaiting(queued, messages) {
  const shown = new Set(messages.map((m) => m?.id));
  return (Array.isArray(queued) ? queued : []).filter((q) => !shown.has(q.message.id));
}

/**
 * A run was joined: its `run_baseline` names the question it answers. If that
 * question was waiting here, it moves from the queue into the conversation.
 *
 * @template {{ id?: string }} M
 * @param {M[]} messages
 * @param {QueuedTurn[]} queued
 * @param {string[] | undefined} baselineIds
 * @returns {{ messages: M[], queued: QueuedTurn[] }}
 */
export function promoteStarted(messages, queued, baselineIds) {
  const ids = new Set(Array.isArray(baselineIds) ? baselineIds : []);
  const started = queued.filter((q) => ids.has(q.message.id));
  if (started.length === 0) return { messages, queued };
  const shown = new Set(messages.map((m) => m?.id));
  return {
    messages: [...messages, ...started.map((q) => q.message).filter((m) => !shown.has(m.id))],
    queued: queued.filter((q) => !ids.has(q.message.id)),
  };
}

/**
 * Join the next run once the server has started it. Between two turns there is
 * a moment with no run to join (the first gives the conversation back, the
 * second claims it), so "nothing running" is asked again a few times.
 *
 * @template T
 * @param {() => Promise<T>} attach
 * @param {{ isIdle: (error: unknown) => boolean, signal: AbortSignal, tries?: number, delayMs?: number }} options
 * @returns {Promise<T | null>} null when no run came: the queue is on hold
 */
export async function attachWhenStarted(attach, { isIdle, signal, tries = 8, delayMs = 500 }) {
  for (let attempt = 0; attempt < tries && !signal.aborted; attempt++) {
    if (attempt > 0) await new Promise((resolve) => setTimeout(resolve, delayMs));
    if (signal.aborted) return null;
    try {
      return await attach();
    } catch (error) {
      if (!isIdle(error)) throw error;
    }
  }
  return null;
}
