import assert from 'node:assert/strict';
import { test } from 'node:test';
import { threadAllocator } from './threadAllocation.mjs';

test('uploads and first turn share one allocation, including concurrent requests', async () => {
  let calls = 0;
  const ensure = threadAllocator(null, async () => ({ thread_id: `thread-${++calls}` }));
  assert.deepEqual(await Promise.all([ensure(), ensure()]), ['thread-1', 'thread-1']);
  assert.equal(await ensure(), 'thread-1');
  assert.equal(calls, 1);
});

test('a failed allocation can be retried, and reopening an existing thread skips creation', async () => {
  let attempts = 0;
  const create = async () => {
    if (++attempts === 1) throw new Error('unavailable');
    return { thread_id: 'created' };
  };
  assert.equal(await threadAllocator('existing', create)(), 'existing');
  const ensure = threadAllocator(null, create);
  await assert.rejects(ensure, /unavailable/);
  assert.equal(await ensure(), 'created');
});
