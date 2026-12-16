"""Production-shadow mirror tests (Layer 1).

Clones a read-only shadow of the *real* home artifacts (MIND_MODEL.md,
OBSERVATIONS.md, pinned_constraints.json, ~/.gemini/config/skills/,
events.jsonl sample) — falling back to realistic >2600-char dirty fixtures
when a live file is absent on this device — then drives the real
``route_invocation()`` under a clean-slate default environment
(``OMEGA_VERBOSE_ROUTER`` removed) with a FULL >2500-char payload.

Assertions that matter in production:
- ``<depth_contract`` and ``<attention_heads_max`` survive the 2800-char
  injection budget (they are anchors and must never be evicted).
- ``<jit_forged_skills>`` is present and non-empty with zero TypeError
  (the router must not crash on dirty real-world text).
- ``[Omega->CODING]`` / ``[Omega->APEX]`` / ``[Omega->OM]`` directives fire
  by default (router caps at 2 unseen intents per turn, so the OM turn
  follows on the same conversation after CODING+APEX were injected).
- Real X/GitHub UI chrome replayed through
  ``observational_memory.strip_ui_boilerplate`` leaks zero boilerplate.
"""
from __future__ import annotations

import importlib.util
import os
import unittest
from pathlib import Path

from tests._isolation import IsolatedOmegaTest

REPO = Path(__file__).resolve().parent.parent
HOME = Path.home()

_MIND_CANDIDATES = [
    Path("/sdcard/Documents/OmegaVault/omega_shared/mind/MIND_MODEL.md"),
    HOME / ".antigem/state/MIND_MODEL.md",
    HOME / ".antigem/memory/MIND_MODEL.md",
]
_OBS_CANDIDATES = [
    Path("/sdcard/Documents/OmegaVault/omega_shared/om/OBSERVATIONS.md"),
    HOME / ".antigem/state/OBSERVATIONS.md",
    HOME / ".antigem/memory/OBSERVATIONS.md",
]
_PINNED_CANDIDATES = [
    HOME / ".antigem/memory/pinned_constraints.json",
    HOME / ".antigem/memory/global/pinned_constraints.json",
]
_EVENTS_CANDIDATES = [
    Path("/sdcard/Documents/OmegaVault/omega_shared/mind/events.jsonl"),
    HOME / ".antigem/state/events.jsonl",
]

# Realistic dirty fixtures, used only when the live artifact is absent.
# Each is deliberately >2600 chars combined and salted with the exact UI
# chrome strings that used to leak through observational memory.
_DIRTY_FIXTURE = (
    "You must be signed in to continue · Explain this post with Grok · "
    "Post options · Home · Explore · Notifications · Messages · "
    "Subscribe to unlock new features · Show more replies · "
    "Repost · Quote · Like · View · Share · Bookmarks · Lists · Profile · "
    "More · GitHub · Issues · Pull requests · Actions · Projects · Security · "
    "Insights · Code · Commits · Branches · Tags · armwrestling training "
    "log: pronation work, rising, cupping, backpressure progression notes. "
    "Watch the wrist angle, keep the elbow anchored, drive through the "
    "lat. Session notes with timestamps, perceived exertion, and recovery "
    "status recorded after every workout for later review by the mirror. "
) * 6

_FILLER = (
    "shadow mirror note: real bytes were cloned read-only where present; "
    "missing artifacts are represented by dirty fixtures so the router is "
    "exercised on realistic hostile text, never on toy strings. "
)


def _read_first(candidates: list[Path], limit: int) -> str:
    for path in candidates:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8", errors="ignore")[:limit]
        except OSError:
            continue
    return ""


def _events_sample(limit: int = 1200) -> str:
    for path in _EVENTS_CANDIDATES:
        try:
            if path.is_file():
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[-40:]
                return "\n".join(lines)[:limit]
        except OSError:
            continue
    return ""


def _shadow_payload() -> str:
    mind = _read_first(_MIND_CANDIDATES, 1200)
    obs = _read_first(_OBS_CANDIDATES, 1600)
    pinned = _read_first(_PINNED_CANDIDATES, 600)
    skills_dir = HOME / ".gemini" / "config" / "skills"
    skills = ""
    try:
        if skills_dir.is_dir():
            skills = "skills: " + ", ".join(sorted(p.name for p in skills_dir.iterdir()))
    except OSError:
        skills = ""
    events = _events_sample()
    payload = "\n".join(
        part for part in (mind, obs, pinned, skills, events) if part.strip()
    )
    if len(payload) < 2600:
        payload = payload + "\n" + _DIRTY_FIXTURE
    while len(payload) < 2600:
        payload += _FILLER
    return payload


def _extract_text(result: object) -> str:
    if not isinstance(result, dict):
        return ""
    parts: list[str] = []
    for step in result.get("injectSteps") or []:
        if isinstance(step, dict):
            msg = step.get("systemMessage") or {}
            if isinstance(msg, dict):
                parts.append(str(msg.get("systemMessage") or ""))
    return "\n".join(parts)


class ProdShadowRouteTests(IsolatedOmegaTest):
    """route_invocation under clean-slate defaults on a >2500-char payload."""

    def setUp(self) -> None:
        super().setUp()
        self._saved_verbose = os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
        self.addCleanup(self._restore_verbose)

    def _restore_verbose(self) -> None:
        os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
        if self._saved_verbose is not None:
            os.environ["OMEGA_VERBOSE_ROUTER"] = self._saved_verbose

    def test_full_payload_anchors_directives_and_jit_skills(self) -> None:
        from omega_core import get_paths
        from omega_core.router import route_invocation

        self.assertNotIn("OMEGA_VERBOSE_ROUTER", os.environ)
        shadow = _shadow_payload()
        self.assertGreater(len(shadow), 2500, "shadow payload must exceed the 2500-char floor")

        paths = get_paths()
        conv = "prodshadow1"
        # Turn 1: CODING + APEX triggers (build / apex strategy / monetize).
        turn1 = (
            shadow
            + "\nPlease build and fix the apex strategy decision to monetize "
              "clients and revenue for the next quarter."
        )
        res1 = route_invocation(
            {"lastUserInput": turn1, "conversationId": conv}, paths=paths
        )
        text1 = _extract_text(res1)
        self.assertTrue(text1, "route_invocation returned no injection on turn 1")
        # Anchors must survive the 2800-char budget eviction.
        self.assertIn("<depth_contract", text1)
        self.assertIn("<attention_heads_max", text1)
        # JIT forged skills present and non-empty (zero TypeError by reaching here).
        self.assertIn("<jit_forged_skills>", text1)
        self.assertIn("</jit_forged_skills>", text1)
        jit_body = text1.split("<jit_forged_skills>", 1)[1].split("</jit_forged_skills>", 1)[0]
        self.assertGreater(len(jit_body.strip()), 20, "jit_forged_skills block must be non-empty")
        self.assertIn("[Omega->CODING]", text1)
        self.assertIn("[Omega->APEX]", text1)

        # Turn 2 (same conversation): OM intent was capped out on turn 1
        # (2 unseen intents/turn); now CODING/APEX are seen, so OM fires.
        turn2 = (
            ("shadow memory filler text for the second turn. " * 30)
            + "Please remember our past context and earlier history here."
        )
        res2 = route_invocation(
            {"lastUserInput": turn2, "conversationId": conv}, paths=paths
        )
        text2 = _extract_text(res2)
        combined = text1 + "\n" + text2
        self.assertIn("[Omega->OM]", combined)
        self.assertIn("<depth_contract", combined)
        self.assertIn("<attention_heads_max", combined)


class StripUiBoilerplateTests(unittest.TestCase):
    def _load_strip_fn(self):
        path = REPO / "exocortex" / "observational_memory.py"
        spec = importlib.util.spec_from_file_location("om_shadow_observational_memory", path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        fn = getattr(module, "strip_ui_boilerplate", None)
        self.assertIsNotNone(fn, "observational_memory.strip_ui_boilerplate missing")
        return fn

    def test_x_ui_chrome_never_leaks(self) -> None:
        strip = self._load_strip_fn()
        # Exact real X/GitHub chrome variants captured in the production
        # stripper's regex table (mind_mirror/observational_memory).
        dirty_samples = [
            (
                "You must be signed in to fork a repository. Explain this post with Grok. "
                "Post options. Subscribe to unlock new features. Show more replies. "
                "Elon spotted a heavy signal about open models and recursive improvement"
            ),
            (
                "Home Explore Notifications Messages Bookmarks Lists Profile More "
                "Post options · armwrestling pronation training felt strong today"
            ),
            (
                "GitHub · Issues · Pull requests · Actions · Projects · Security · "
                "Insights · Code · Commits · You must be signed in to change notification settings"
            ),
        ]
        banned = ("You must be signed in", "Explain this post with Grok", "Post options")
        for sample in dirty_samples:
            out = strip(sample)
            for leak in banned:
                self.assertNotIn(leak, out, f"boilerplate leaked through strip: {leak!r} in {out!r}")
        # Meaningful content survives on the X sample.
        out0 = strip(dirty_samples[0])
        self.assertIn("open models", out0)


class ConfigDriftWarningTests(unittest.TestCase):
    """_config_drift_warning must fire when a watched config's mtime moves."""

    def test_mutating_watched_config_mtime_triggers_drift_warning(self) -> None:
        import tempfile
        import time
        from unittest.mock import patch

        from omega_core import router

        tmp_base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        fd, cfg_name = tempfile.mkstemp(prefix="omega_cfg_drift_", suffix=".md", dir=tmp_base)
        os.close(fd)
        cfg = Path(cfg_name)
        self.addCleanup(lambda: cfg.unlink(missing_ok=True))
        cfg.write_text("watched config v1\n", encoding="utf-8")
        st: dict = {}
        with patch.object(router, "KV_WATCHED_CONFIGS", (str(cfg),)):
            # First call only snapshots mtimes; no warning yet.
            first = router._config_drift_warning(st)
            self.assertEqual(first, "")
            self.assertIn(str(cfg), st["cfg_mtimes"])
            # Mutate the watched config: content change + strictly newer mtime.
            time.sleep(0.02)
            cfg.write_text("watched config v2 mutated mid-chat\n", encoding="utf-8")
            future = time.time() + 5
            os.utime(cfg, (future, future))
            second = router._config_drift_warning(st)
            self.assertIn("config changed mid-chat", second)
            self.assertIn(cfg.name, second)
            # Warns once: an unchanged snapshot does not re-warn.
            third = router._config_drift_warning(st)
            self.assertEqual(third, "")

    def test_kv_switch_warning_tracks_truncation_growth_and_model_switch(self) -> None:
        import json
        import tempfile

        from omega_core import router

        tmp_base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        fd, tr_name = tempfile.mkstemp(prefix="omega_kv_tr_", suffix=".jsonl", dir=tmp_base)
        os.close(fd)
        tr = Path(tr_name)
        self.addCleanup(lambda: tr.unlink(missing_ok=True))

        def _row(model: str) -> str:
            return json.dumps({"model": model}) + "\n"

        # 1. Single model: no switch warning, offset advances.
        tr.write_text(_row("gemini-4-neon"), encoding="utf-8")
        st: dict = {}
        self.assertEqual(router._kv_switch_warning("c1", st, transcript_path=str(tr)), "")
        self.assertEqual(st.get("kv_models_seen"), ["gemini-4-neon"])
        offset1 = st.get("kv_transcript_offset", 0)
        self.assertGreater(offset1, 0)

        # 2. Same file size (size == offset): no re-read, no warning.
        self.assertEqual(router._kv_switch_warning("c1", st, transcript_path=str(tr)), "")

        # 3. File grows (size > offset) with a second model: must fire warning once.
        with tr.open("a", encoding="utf-8") as fh:
            fh.write(_row("opencode/deepseek-v4.1-flash-free"))
        warn = router._kv_switch_warning("c1", st, transcript_path=str(tr))
        self.assertIn("mid-chat model switch", warn)
        self.assertIn("gemini-4-neon", warn)
        # Same model list does not re-warn.
        self.assertEqual(router._kv_switch_warning("c1", st, transcript_path=str(tr)), "")

        # 4. File truncated (size < offset): resets cursor and tracks new model cleanly.
        tr.write_text(_row("m1") + _row("m2"), encoding="utf-8")
        self.assertLess(tr.stat().st_size, st.get("kv_transcript_offset", 0))
        warn2 = router._kv_switch_warning("c1", st, transcript_path=str(tr))
        self.assertIn("m1", warn2)
        self.assertIn("m2", warn2)


if __name__ == "__main__":
    unittest.main()
