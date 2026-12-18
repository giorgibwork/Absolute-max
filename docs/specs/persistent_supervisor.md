# persistent_supervisor

An output only satisfies this module if multiple parallel autonomous workers execute safely in isolated workspaces, never step on each other's changes, and merge back only clean, verified wins. Supervision must multiply your throughput cleanly without ever creating merge chaos or silent corruption. If parallel workers collide or merge broken code, it fails completely.
