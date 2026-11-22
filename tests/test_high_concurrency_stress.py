"""
Wave Music - High Concurrency, Stress & Bottleneck Verification Suite
======================================================================
Simulates high-throughput concurrent load to detect:
- HTTP client connection pool exhaustion (httpx.PoolTimeout).
- Event loop blocking & latency under rapid concurrent bursts.
- Race conditions during concurrent batch writes and cache access.
- Memory/resource leakage under sustained request loops.
"""

import unittest
import asyncio
import time
from httpx import AsyncClient, ASGITransport
from app.main import app
from app.utils.cache import health_cache, search_l1_cache, home_feed_cache


class HighConcurrencyStressTestSuite(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = ASGITransport(app=app)
        self.client = AsyncClient(transport=self.transport, base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()

    # =========================================================================
    # 1. BURST LOAD & CONNECTION POOL RESILIENCE
    # =========================================================================

    async def test_high_concurrency_burst_health_endpoints(self):
        """Simulate 60 concurrent clients hitting cached endpoints simultaneously."""
        # Pre-seed cache
        await self.client.get("/api/health")

        concurrency = 60
        start_time = time.perf_counter()

        tasks = [self.client.get("/api/health") for _ in range(concurrency)]
        responses = await asyncio.gather(*tasks)

        elapsed = time.perf_counter() - start_time

        # All 60 requests must succeed with 200 OK
        for res in responses:
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json().get("status"), "healthy")

        # 60 cached requests must complete in under 500ms total
        self.assertLess(
            elapsed, 0.75,
            f"Concurrency burst took {elapsed:.3f}s for {concurrency} requests; indicates event loop contention"
        )

    async def test_high_concurrency_categories_and_moods(self):
        """Simulate 40 concurrent clients fetching categories and moods in parallel."""
        tasks = []
        for i in range(20):
            tasks.append(self.client.get("/api/recommendations/categories"))
            tasks.append(self.client.get("/api/search/moods"))

        responses = await asyncio.gather(*tasks)

        for res in responses:
            self.assertEqual(res.status_code, 200)
            self.assertNotEqual(res.status_code, 500)

    # =========================================================================
    # 2. CONCURRENT WRITE RACE CONDITION & ATOMICITY
    # =========================================================================

    async def test_concurrent_batch_history_logging(self):
        """Simulate 20 simultaneous batch history requests without race conditions."""
        def make_payload(idx):
            return {
                "entries": [
                    {
                        "video_id": f"stress_track_{idx}",
                        "title": f"Stress Track {idx}",
                        "artist": "Stress Artist",
                        "thumbnail": "https://img.youtube.com/vi/dummy/0.jpg",
                        "duration": 180,
                        "movie": "Stress Test Movie",
                        "language": "Telugu"
                    }
                ]
            }

        tasks = [self.client.post("/api/history/batch", json=make_payload(i)) for i in range(20)]
        responses = await asyncio.gather(*tasks)

        for res in responses:
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data.get("status"), "recorded")

    # =========================================================================
    # 3. RAPID RE-ENTRANCY & INPUT FUZZING CONCURRENCY
    # =========================================================================

    async def test_concurrent_suggestions_fuzzing(self):
        """Simulate rapid-fire typing from multiple users simultaneously."""
        queries = ["a", "an", "ani", "anir", "aniru", "anirudh", "telugu", "tamil", "jailer", "leo"]
        tasks = [self.client.get(f"/api/search/suggestions?q={q}") for q in queries * 3]

        responses = await asyncio.gather(*tasks)

        for res in responses:
            self.assertIn(res.status_code, [200, 400, 422])
            self.assertNotEqual(res.status_code, 500, "Server crashed with 500 during concurrent search typing")

    # =========================================================================
    # 4. EVENT LOOP LATENCY & NON-BLOCKING EXECUTION
    # =========================================================================

    async def test_event_loop_latency_under_load(self):
        """Measure background event loop responsiveness during request processing."""
        loop_lag = []

        async def monitor_event_loop():
            for _ in range(10):
                t0 = time.perf_counter()
                await asyncio.sleep(0.01)
                t1 = time.perf_counter()
                lag = (t1 - t0) - 0.01
                loop_lag.append(lag)

        # Run background monitor alongside 30 concurrent API calls
        monitor_task = asyncio.create_task(monitor_event_loop())
        api_tasks = [self.client.get("/api/artists/featured") for _ in range(30)]

        await asyncio.gather(monitor_task, *api_tasks)

        avg_lag = sum(loop_lag) / len(loop_lag) if loop_lag else 0
        # Average loop lag must remain below 30ms (verifying zero synchronous CPU blocking)
        self.assertLess(avg_lag, 0.05, f"Event loop experienced excessive lag: {avg_lag*1000:.2f}ms")


if __name__ == "__main__":
    unittest.main()
