"""One bounded, detached shadow batch; never mutate executable scan results."""
import asyncio
import copy
import json
import time

from ai.scanner_review import review_setup


class ShadowReviewWorker:
    def __init__(self, *, concurrency=2):
        if not isinstance(concurrency, int) or isinstance(concurrency, bool) or concurrency < 1:
            raise ValueError('concurrency must be a positive integer')
        self.concurrency = concurrency
        self.task = None
        self.closed = False
        self.submitted = self.completed = self.skipped = self.failed = 0
        self.last_error = None
        self.last_result = None

    def submit(self, brain, scores, board_provider, store=None):
        """Skip a busy batch instead of accumulating old signal reviews."""
        if self.closed or (self.task is not None and not self.task.done()):
            self.skipped += 1
            for score in scores:
                score.ai_review = {'mode': 'shadow', 'state': 'skipped_busy' if not self.closed else 'closed'}
            return False
        snapshots = copy.deepcopy(scores)
        requested_ms = int(time.time() * 1000)
        for score in scores:
            score.ai_review = {'mode': 'shadow', 'state': 'queued', 'requested_ms': requested_ms}
        self.submitted += 1
        self.task = asyncio.create_task(self._review(brain, snapshots, board_provider, store, requested_ms))
        return True

    async def _review(self, brain, scores, board_provider, store, requested_ms):
        try:
            board = await asyncio.to_thread(board_provider)
            board_observed_ms = int(time.time() * 1000)
            semaphore = asyncio.Semaphore(self.concurrency)

            async def one(score):
                async with semaphore:
                    return await review_setup(brain, score, board, mode='shadow')

            audits = await asyncio.gather(*(one(score) for score in scores))
            result = {'requested_ms': requested_ms, 'board_observed_ms': board_observed_ms,
                      'completed_ms': int(time.time() * 1000),
                      'audit_only': True, 'audits': {s.symbol: a for s, a in zip(scores, audits)}}
            if store is not None:
                await asyncio.to_thread(store.set_metadata, 'ai_scanner_shadow_v2',
                                        json.dumps(result, allow_nan=False))
            self.last_result = result
            self.completed += 1
            self.last_error = None
        except Exception as exc:
            self.failed += 1
            self.last_error = type(exc).__name__

    async def close(self):
        self.closed = True
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def status(self):
        return {'busy': self.task is not None and not self.task.done(),
                'submitted': self.submitted, 'completed': self.completed,
                'skipped': self.skipped, 'failed': self.failed, 'last_error': self.last_error}
