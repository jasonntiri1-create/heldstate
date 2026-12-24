# SQLite replay results

Heldstate improved from 515 to 3,107 decisions per second in a four-worker
local synthetic replay. At 100,000 decisions, p95 fell 96% from 47.33 to
1.76 ms and p99 fell from 126.85 to 2.13 ms. Heldstate and the native
comparison each recovered 38,464 attributable actions and held 61,536.
Native reached 7,551 decisions per second and 0.765 ms p95.

Separate receipt and projection measurements reached 0.526 and 0.724 ms p95.
Durable writes and the combined path remain above one millisecond. Production
latency and distributed correctness remain unverified.

[Baseline](../local-replay/replay.csv) | [Optimized run](replay.csv) | [Method](README.md)
