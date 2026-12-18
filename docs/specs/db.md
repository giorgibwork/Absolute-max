# db

An output only satisfies this module if every local database across your OS is rock-solid under heavy parallel use—never corrupting data, never locking up under concurrent reads and writes, and never leaking open resources behind the scenes. Persistence must be invisible, fast, and completely trustworthy on every run. If a database ever locks, corrupts, or drops a committed write, it fails completely.
