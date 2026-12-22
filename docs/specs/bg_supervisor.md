# bg_supervisor

An output only satisfies this module if long-running background jobs behave like disciplined, observable workers under total command—launching cleanly, signaling readiness the moment they are live, keeping throwaway temporary outputs completely separate from real work, and shutting down without leaving leftover background clutter behind. Zero blind waiting, zero guesswork about whether something is still alive, and zero leftover mess on your phone. If a background task silently dies, hangs untracked, or pollutes your workspace, it fails completely.
