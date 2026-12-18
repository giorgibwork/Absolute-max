# bg_supervisor

An output only satisfies this module if long-running background jobs behave like disciplined, observable workers under total command—launching cleanly, signaling readiness the exact instant they are live, keeping throwaway scratch files completely separate from real work, and shutting down without leaving zombie clutter behind. Zero blind waiting, zero guesswork about whether something is still alive, and zero leftover mess on your phone. If a background task silently dies, hangs untracked, or pollutes your workspace, it fails completely.
