/** Share the server allocation between uploads and the first turn in one draft. */
export function threadAllocator(threadId, createThread) {
  let pending;
  return () => {
    if (threadId) return Promise.resolve(threadId);
    if (!pending) {
      pending = createThread().then((thread) => thread.thread_id).catch((error) => {
        pending = undefined;
        throw error;
      });
    }
    return pending;
  };
}
