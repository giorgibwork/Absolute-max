"""Regression tests for anti-surrender Stop gate, bilingual research query routing, and 403 public API rescue."""
from __future__ import annotations

import pathlib
import tempfile
import unittest
from unittest.mock import patch

from adapters.antigem.stop_verify import _audit_anti_surrender
from omega_core import constitution
from omega_core.non_consensus_v2 import decompose_move37_axes
from omega_core.omni_fetch import _try_domain_api_fetch
from omega_core.research import (
    NONTECH_CJK_COLLISION_RX,
    expand_japanese_query,
    expand_russian_query,
    extract_english_query,
    native_chinese_query,
    native_russian_query,
)


class AntiSurrenderAndResearchRoutingTest(unittest.TestCase):
    def test_mandate_present_in_immutable_constitution(self) -> None:
        joined = "\n".join(constitution.DEFAULT_CONSTRAINTS)
        self.assertIn("Autonomous tool-upgrade & anti-surrender mandate", joined)

    def test_cjk_mixed_query_produces_clean_en_cn_ru_queries(self) -> None:
        q = "红米K70 澎湃OS3 触控 跟手性 温控 锁帧 Roblox 120fps ClientAppSettings"
        en_q = extract_english_query(q, max_terms=4)
        zh_q = native_chinese_query(q, max_terms=4)
        ru_q = expand_russian_query(q)
        nru_q = native_russian_query(q, max_terms=3)
        ja_q = expand_japanese_query(q)

        self.assertNotIn("红米", en_q)
        self.assertNotIn("澎湃", en_q)
        self.assertIn("HyperOS", en_q)
        self.assertNotIn("ThePaper", ru_q)
        self.assertNotIn("Киральность", ru_q)
        self.assertNotIn("ThePaper", ja_q)
        self.assertNotIn("红米", nru_q)
        self.assertIn("红米K70", zh_q)

    def test_clientappsettings_does_not_misclassify_as_cashflow(self) -> None:
        q = "红米K70 澎湃OS3 触控 跟手性 温控 锁帧 Roblox 120fps ClientAppSettings"
        axes = decompose_move37_axes(q, use_llm=False)
        self.assertEqual(axes.get("domain"), "software_systems")
        for ax in axes.get("axes") or []:
            self.assertNotIn("forhire", str(ax).lower())

    def test_nontech_cjk_collision_filter_blocks_opera_and_classifieds(self) -> None:
        self.assertIsNotNone(NONTECH_CJK_COLLISION_RX.search("民族歌剧融入音乐教育的美育路径探索——以《洪流澎湃》为例"))
        self.assertIsNotNone(NONTECH_CJK_COLLISION_RX.search("送几个红米 Note 和红米 2 的 F 码"))
        self.assertIsNone(NONTECH_CJK_COLLISION_RX.search("红米K70 澎湃OS3 触控采样率 温控调度实测"))

    def test_anti_surrender_blocks_partial_403_and_allows_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = pathlib.Path(td) / "bad.jsonl"
            bad.write_text(
                '<USER_REQUEST>deep research k70</USER_REQUEST>\n'
                '{"readiness_status": "PARTIAL", "stop_reason": "partial_multi_index_evidence (6/38 indexes)", "errors": ["fetch:v2ex:all tiers failed: http_403"]}\n',
                encoding="utf-8",
            )
            r_bad = _audit_anti_surrender(
                str(bad),
                "Background CN/RU research finished (PARTIAL, 6/38 indexes; V2EX returned 403). UNVERIFIED.",
            )
            self.assertTrue(r_bad["block"])

            ok = pathlib.Path(td) / "ok.jsonl"
            ok.write_text(
                bad.read_text(encoding="utf-8") + '{"tool": "edit_file"}\n{"readiness_status": "VERIFIED"}\n',
                encoding="utf-8",
            )
            r_ok = _audit_anti_surrender(
                str(ok),
                "Fixed 403 wall and re-ran; got VERIFIED results.",
            )
            self.assertFalse(r_ok["block"])

    def test_domain_api_rescue_v2ex(self) -> None:
        def _fake_http_json(url: str, timeout: int = 8):
            if "topics/show.json" in url:
                return 200, [{"title": "Redmi K70 HyperOS 3 touch test", "content": "Detailed 2160Hz touch sampling benchmark and thermal notes."}]
            if "replies/show.json" in url:
                return 200, [{"content": "Disabling edge suppression helped significantly on HyperOS 3."}]
            return 404, None

        with patch("omega_core.omni_fetch._http_json", side_effect=_fake_http_json):
            title, text, final_u, _links, eng = _try_domain_api_fetch("https://www.v2ex.com/t/1094213")
        self.assertEqual(eng, "v2ex_public_api")
        self.assertIn("Redmi K70", title)
        self.assertIn("2160Hz", text)
        self.assertEqual(final_u, "https://www.v2ex.com/t/1094213")


if __name__ == "__main__":
    unittest.main()
