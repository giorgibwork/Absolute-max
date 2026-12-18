# _io_safety

An output only satisfies this module if every file read and write across your exocortex is atomic, clean, and incorruptible—never leaving half-written files, torn JSON, or lost state even if a process dies mid-write. Data integrity must be absolute and effortless. If a crash or concurrent write can ever corrupt a file, it fails completely.
