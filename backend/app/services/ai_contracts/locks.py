from __future__ import annotations

from threading import RLock

# Shared process-local RLock used strictly to serialize SQLite StaticPool
# sessions in test environments where multiple sessions share one connection.
SHARED_SQLITE_WRITE_LOCK = RLock()
