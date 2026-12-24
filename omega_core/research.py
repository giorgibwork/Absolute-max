"""Adaptive Multilingual Non-Consensus Research Engine (v8.0 — EN/ZH/JA/RU/KO + GitHub + Hostile Lane).

Implements Doctrine Part V + Giorgi's Non-Consensus & Multilingual standards:
- 5 Orthogonal Search Lanes ($0.00, pure Python stdlib + gh CLI):
  1. Primary Code & Issues Lane: GitHub Issues/PRs (sorted by reactions/comments) + GitHub Repos
  2. Multilingual Deep Ecosystem Lane: CN GitHub + Gitee + V2EX + JP Qiita + RU Habr + auto-expanded ZH/JA/RU terms
  3. Academic & Technical Papers Lane: arXiv (trimmed anchors) + OpenAlex (250M+ works) + Europe PMC + StackExchange
  4. Hostile Failure & Contrarian Lane: HN Comments (fixed non-OR Algolia queries!) + GitHub Issues + Lobsters anti-hype
  5. Practitioner & Live Pulse Lane: HN Stories (pts >= 5) + DDG Instant + in-process local FTS5 (`query_local_corpus`)
- Date-sensitivity guard + Section 20 Anti-Loop verification cache + per-lane health telemetry
- Optional Pure Gemini 4 Parallel Asymmetric Jury (Neon XHigh + Carbon High + Hydrogen XHigh)
"""
from __future__ import annotations

from omega_core import fast_json
import os
import re
import subprocess
import sys
import atexit as _atexit
import threading
import time
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import OmegaPaths, get_paths, tokenize_multilingual


class _LazyAttr:
    __slots__ = ("_loader", "_val")

    def __init__(self, loader):
        object.__setattr__(self, "_loader", loader)
        object.__setattr__(self, "_val", None)

    def _get(self):
        v = object.__getattribute__(self, "_val")
        if v is None:
            v = object.__getattribute__(self, "_loader")()
            object.__setattr__(self, "_val", v)
        return v

    def __getattr__(self, item):
        return getattr(self._get(), item)

    def __call__(self, *a, **kw):
        return self._get()(*a, **kw)

    def __fspath__(self):
        return os.fspath(self._get())

    def __str__(self):
        return str(self._get())


class _LazyUrllib:
    @property
    def parse(self):
        import urllib.parse
        return urllib.parse

    @property
    def request(self):
        import urllib.request
        return urllib.request


urllib = _LazyUrllib()
ET = _LazyAttr(lambda: __import__("xml.etree.ElementTree", fromlist=["fromstring"]))
IntelligenceFabric = _LazyAttr(lambda: __import__("omega_core.fabric", fromlist=["IntelligenceFabric"]).IntelligenceFabric)
AsymmetricJury = _LazyAttr(lambda: __import__("omega_core.jury", fromlist=["AsymmetricJury"]).AsymmetricJury)
KnowledgeFabric = _LazyAttr(lambda: __import__("omega_core.memory", fromlist=["KnowledgeFabric"]).KnowledgeFabric)
connect_vault = _LazyAttr(lambda: __import__("omega_core.memory", fromlist=["connect_vault"]).connect_vault)
ObsidianSync = _LazyAttr(lambda: __import__("omega_core.obsidian", fromlist=["ObsidianSync"]).ObsidianSync)
DEFAULT_VAULT_DIR = os.path.join("/sdcard", "Documents", "OmegaVault")

MODE_CAPS = {
    # NO FAST/SKIM MODE: FAST & STANDARD promote directly to 300-page DEEP Non-Consensus Max;
    # MASSIVE / APEX push to the full 500-page ceiling.
    "FAST": {"max_urls": 500, "timeout_s": 300, "deep_indexes": True, "use_jury": True},
    "STANDARD": {"max_urls": 500, "timeout_s": 300, "deep_indexes": True, "use_jury": True},
    "DEEP": {"max_urls": 500, "timeout_s": 300, "deep_indexes": True, "use_jury": True},
    "MASSIVE": {"max_urls": 500, "timeout_s": 300, "deep_indexes": True, "use_jury": True},
    "APEX": {"max_urls": 500, "timeout_s": 300, "deep_indexes": True, "use_jury": True},
}


def prune_hits_with_decision2(query, hits, *, threshold=0.70):
    """Always-on online Decision-2 semantic prune of research hits before downstream use.

    Skipped (hits unchanged) when ``OMEGA_HOME`` isolation is set, ``OMEGA_PRUNE_HITS_DECISION2=0``,
    or Decision-2 is unavailable/offline. If every hit falls below ``threshold``, keeps up to
    3 top hits (starvation guard) so downstream synthesis is never starved.
    """
    hits_list = list(hits or [])
    if not hits_list:
        return hits_list, {"used": False}
    if os.environ.get("OMEGA_HOME"):
        return hits_list, {"used": False, "skipped": True, "reason": "OMEGA_HOME"}
    if os.environ.get("OMEGA_PRUNE_HITS_DECISION2", "1") == "0":
        return hits_list, {"used": False, "skipped": True, "reason": "disabled"}
    try:
        from .decisions import prune_context_batch

        res = prune_context_batch(str(query or ""), hits_list, threshold=float(threshold))
    except Exception as _exc:
        _omega_swallow("research_prune_decision2", _exc)
        return hits_list, {"used": False, "error": type(_exc).__name__}
    if isinstance(res, dict) and res.get("pruned") and isinstance(res.get("items"), list):
        kept = res["items"]
        starvation_guard = False
        if not kept:
            kept = hits_list[: min(3, len(hits_list))]
            starvation_guard = True
        return kept, {
            "used": True,
            "kept": len(kept),
            "dropped": len(hits_list) - len(kept),
            "starvation_guard": starvation_guard,
            "model": res.get("model"),
        }
    return hits_list, {"used": False, "pruned": False}

DATE_SENSITIVE_RX = re.compile(
    r"\b(?:latest|newest|current|recent|today|now|release|version|2025|2026|2027|price|roadmap|update|benchmark)\b",
    re.IGNORECASE,
)

# Rich Native Chinese Hardware, Android/Xiaomi/Gaming & Technical Practitioner Dictionary
# Format: (pattern, practitioner_terms, high_specificity_relevance_anchors)
# Hardware twin truth: POCO F6 Pro = Redmi K70 (红米K70 / vermeer), Snapdragon 8 Gen 2 = 骁龙8Gen2
CN_CONCEPT_ALIASES: list[tuple[re.Pattern[str], str, tuple[str, ...]]] = [
    # Hardware / Android / Xiaomi / Gaming (highest priority: entity aliases first!)
    (re.compile(r"\b(?:poco\s+f6(?:\s+pro)?|vermeer|redmi\s*k70)\b", re.IGNORECASE), "红米K70", ("红米k70", "k70", "红米")),
    (re.compile(r"\b(?:snapdragon\s*8\s*gen\s*2|sd8g2|8g2|sm8550)\b", re.IGNORECASE), "骁龙8Gen2", ("骁龙8gen2", "8gen2", "骁龙")),
    (re.compile(r"\bhyperos\b", re.IGNORECASE), "澎湃OS", ("澎湃os", "澎湃")),
    (re.compile(r"\bgame\s*turbo\b", re.IGNORECASE), "游戏工具箱", ("游戏工具箱",)),
    (re.compile(r"\b(?:touch\s*sampling|touch\s*latency|touch\s*response|touchscreen|touch)\b", re.IGNORECASE), "触控采样率 2160Hz 触控延迟 跟手性", ("触控采样率", "2160hz", "触控延迟", "触控", "跟手性")),
    (re.compile(r"\b(?:swipe|strafe|sensitivity|flick|edge\s*rejection|ghost\s*touch|dead\s*zone)\b", re.IGNORECASE), "滑屏灵敏度 跟手性 边缘防误触 断触", ("滑屏灵敏度", "滑屏", "跟手性", "边缘防误触", "防误触", "断触")),
    (re.compile(r"\b(?:thermal|throttl\w*|overheat|cooling|temperature)\b", re.IGNORECASE), "温控 降频 锁帧 散热", ("温控", "降频", "锁帧", "散热")),
    (re.compile(r"\b(?:frame\s*pacing|stutter|frametime|jank|fps\s*drop|fps)\b", re.IGNORECASE), "帧率波动 掉帧 调度", ("帧率波动", "帧率", "掉帧")),
    (re.compile(r"\b(?:bufferbloat|jitter|network\s*latency|packet\s*loss|ping)\b", re.IGNORECASE), "网络抖动 延迟 优化", ("网络抖动", "抖动", "延迟")),
    (re.compile(r"\b(?:velocitytracker|inputflinger|surfaceflinger|vsync|hwui)\b", re.IGNORECASE), "触控调度 输入延迟 渲染管线", ("触控调度", "输入延迟", "渲染管线")),
    (re.compile(r"\b(?:xiaomi|miui|shizuku|axmanager|coolapk)\b", re.IGNORECASE), "澎湃OS 酷安 调度 优化", ("澎湃os", "酷安")),
    # AI / Agent / Coding / Scraping
    (re.compile(r"\b(?:agent|harness)\b", re.IGNORECASE), "智能体 工程架构", ()),
    (re.compile(r"\b(?:prompt|context)\b", re.IGNORECASE), "上下文工程 提示词优化", ("上下文工程", "提示词")),
    (re.compile(r"\b(?:scrap\w*|crawler?|crawl)\b", re.IGNORECASE), "爬虫 抓取 解析", ("爬虫", "抓取")),
    (re.compile(r"\bbenchmark\w*\b", re.IGNORECASE), "实测 评测 对比", ()),
    (re.compile(r"\b(?:issue|bug|failure|crash|regression)\b", re.IGNORECASE), "踩坑 问题 缺陷 实测", ()),
    (re.compile(r"\b(?:verif\w*|formal|oracle|proof|calibration)\b", re.IGNORECASE), "形式化验证 评测 校准", ("验证", "评测", "校准")),
    (re.compile(r"\b(?:bayesian|causal|decision|reasoning|inference)\b", re.IGNORECASE), "贝叶斯 因果推断 推理", ("贝叶斯", "因果", "推理")),
    (re.compile(r"\b(?:armwrestl\w*|pronation|cupping|toproll|riser)\b", re.IGNORECASE), "掰手腕 腕力 旋前 扣腕", ("掰手腕", "腕力", "旋前", "扣腕")),
    (re.compile(r"\b(?:tendon|collagen|stiffness|isometric|biomechanic\w*)\b", re.IGNORECASE), "肌腱 生物力学 等长收缩 刚度", ("肌腱", "生物力学", "等长")),
]

# Rich Native Russian Technical, Hardware, Networking & AI Practitioner Dictionary
RU_CONCEPT_ALIASES: list[tuple[re.Pattern[str], str, tuple[str, ...]]] = [
    (re.compile(r"(?:\b(?:poco\s+f6(?:\s+pro)?|vermeer|redmi\s*k70)\b|红米\s*k70|\bk70\b)", re.IGNORECASE), "Redmi K70 POCO F6 Pro", ("k70", "poco", "redmi")),
    (re.compile(r"(?:\b(?:snapdragon\s*8\s*gen\s*2|sd8g2|8g2|sm8550)\b|骁龙\s*8\s*gen\s*2)", re.IGNORECASE), "Snapdragon 8 Gen 2", ("snapdragon", "8 gen 2")),
    (re.compile(r"(?:\b(?:hyperos\s*3?|miui)\b|澎湃\s*os\s*3?)", re.IGNORECASE), "HyperOS MIUI", ("hyperos", "miui")),
    (re.compile(r"(?:\b(?:touch\s*sampling|touch\s*latency|touchscreen|touch|swipe|strafe|sensitivity)\b|触控|跟手性|滑屏|断触)", re.IGNORECASE), "задержка касания тачскрин отзывчивость", ("задержка касания", "касания", "тачскрин")),
    (re.compile(r"(?:\b(?:thermal|throttl\w*|overheat|cooling)\b|温控|降频|散热)", re.IGNORECASE), "троттлинг перегрев охлаждение", ("троттлинг", "перегрев")),
    (re.compile(r"(?:\b(?:frame\s*pacing|stutter|frametime|jank|fps|120fps|240fps)\b|锁帧|掉帧|帧率)", re.IGNORECASE), "фреймтайм просадки 120fps", ("фреймтайм", "просадки", "120fps")),
    (re.compile(r"(?:\b(?:roblox|clientappsettings|fastflag)\b)", re.IGNORECASE), "Roblox 120fps оптимизация", ("roblox", "clientappsettings")),
    (re.compile(r"(?:\b(?:bufferbloat|jitter|network\s*latency|ping)\b|网络抖动|延迟)", re.IGNORECASE), "джиттер задержка сети оптимизация", ("джиттер", "задержка сети")),
    (re.compile(r"\b(?:agent|harness|llm|ai|model)\b", re.IGNORECASE), "ИИ агенты архитектура LLM", ()),
    (re.compile(r"\b(?:prompt|context)\b", re.IGNORECASE), "контекст промпт инженерия", ("промпт",)),
    (re.compile(r"\b(?:scrap\w*|crawl\w*)\b", re.IGNORECASE), "парсинг скрапинг обход", ("парсинг", "скрапинг")),
    (re.compile(r"\bbenchmark\w*\b", re.IGNORECASE), "бенчмарк замеры тестирование", ()),
    (re.compile(r"\b(?:issue|bug|failure|crash)\b", re.IGNORECASE), "проблемы ошибки разбор", ()),
    (re.compile(r"\b(?:optimiz\w*|tuning|latency)\b", re.IGNORECASE), "оптимизация настройка", ()),
]

# Bidirectional CJK -> clean English technical anchor map so English lanes never starve on Chinese queries
_CJK_TO_EN_TECH: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"红米\s*k70", re.IGNORECASE), "Redmi K70 POCO F6 Pro"),
    (re.compile(r"骁龙\s*8\s*gen\s*2", re.IGNORECASE), "Snapdragon 8 Gen 2"),
    (re.compile(r"澎湃\s*os\s*3", re.IGNORECASE), "HyperOS 3"),
    (re.compile(r"澎湃\s*os\s*2", re.IGNORECASE), "HyperOS 2"),
    (re.compile(r"澎湃\s*os", re.IGNORECASE), "HyperOS"),
    (re.compile(r"游戏工具箱", re.IGNORECASE), "Game Turbo"),
    (re.compile(r"触控采样率|触控延迟|触控调度|触控", re.IGNORECASE), "touch latency"),
    (re.compile(r"跟手性|滑屏灵敏度", re.IGNORECASE), "touch responsiveness"),
    (re.compile(r"边缘防误触|防误触", re.IGNORECASE), "edge rejection"),
    (re.compile(r"断触", re.IGNORECASE), "touch drop"),
    (re.compile(r"温控|降频", re.IGNORECASE), "thermal throttle"),
    (re.compile(r"锁帧|掉帧|帧率波动|帧率", re.IGNORECASE), "120fps frame pacing"),
    (re.compile(r"散热", re.IGNORECASE), "cooling"),
    (re.compile(r"酷安", re.IGNORECASE), "Xiaomi"),
    (re.compile(r"调度", re.IGNORECASE), "scheduler"),
]


def _normalize_cjk_tech_terms(text: str) -> str:
    """Replace domain-specific Chinese hardware/OS terms before translation or English search."""
    out = str(text or "")
    for rx, repl in _CJK_TO_EN_TECH:
        out = rx.sub(f" {repl} ", out)
    return re.sub(r"\s+", " ", out).strip()


def extract_english_query(question: str, max_terms: int = 4) -> str:
    """Return a clean ASCII/Latin technical query for English lanes (GitHub/HN/Reddit/arXiv/SO)."""
    norm = _normalize_cjk_tech_terms(question)
    latin_only = re.sub(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff]+", " ", norm)
    latin_only = re.sub(r"\s+", " ", latin_only).strip()
    if latin_only:
        return extract_anchor_terms(latin_only, max_terms=max_terms)
    return extract_anchor_terms(question, max_terms=max_terms)

# Idiomatic Chinese expansion map across 14 technical & personal domains
ZH_TERM_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:poco\s+f6(?:\s+pro)?|vermeer|redmi\s*k70)\b", re.IGNORECASE), "红米K70 触控采样率 温控 澎湃OS 酷安"),
    (re.compile(r"\b(?:hyperos|miui|xiaomi|poco|vermeer|touch\s*sampling|touch\s*latency|touchscreen)\b", re.IGNORECASE), "澎湃OS 触控采样率 温控 调度 延迟 酷安"),
    (re.compile(r"\b(?:android|kernel|termux|lmdb|wal|fsync|flash|ufs|emmc|io_uring)\b", re.IGNORECASE), "Android Linux 内核 性能优化 实测 源码"),
    (re.compile(r"\b(?:agent|harness|memory|llm|ai|model|gemini|antigravity|rag|mcp|prompt)\b", re.IGNORECASE), "智能体 工程架构 上下文工程 实测 优化"),
    (re.compile(r"\b(?:trading|quant|polymarket|kelly|market|crypto|alpha|arbitrage|defi|ton)\b", re.IGNORECASE), "量化 交易 策略 预测市场 实战"),
    (re.compile(r"\b(?:armwrestling|gym|hypertrophy|strength|protein|fat\s*loss|workout|pronation|tendon)\b", re.IGNORECASE), "腕力 力量训练 增肌 减脂 生物力学"),
    (re.compile(r"\b(?:obsidian|knowledge\s*graph|notes|workflow|productivity)\b", re.IGNORECASE), "知识图谱 双链 Obsidian 工作流 配置"),
    (re.compile(r"\b(?:security|audit|injection|sandbox|exploit|vulnerability|auth)\b", re.IGNORECASE), "安全 审计 提示注入 沙箱 防护"),
    (re.compile(r"\b(?:python|rust|go|sqlite|database|performance|benchmark|cache|fts5)\b", re.IGNORECASE), "性能优化 源码 基准测试 踩坑"),
    (re.compile(r"\b(?:react|next|typescript|web|frontend|css|browser|chrome|devtools)\b", re.IGNORECASE), "前端 性能 实战 踩坑 源码"),
    (re.compile(r"\b(?:gpu|cuda|vram|chip|npu|snapdragon|quantization|gguf|vllm)\b", re.IGNORECASE), "骁龙8Gen2 显卡 推理 量化 实测"),
    (re.compile(r"\b(?:docker|kubernetes|cloud|firebase|deploy|ci|github\s*actions|serverless)\b", re.IGNORECASE), "云原生 部署 架构 实战 踩坑"),
    (re.compile(r"\b(?:roblox|tsb|strongest\s+battlegrounds|combo|input[- ]?(?:lag|latency|delay)|frame[- ]?(?:rate|pacing|data|time)|ping|network[- ]?(?:jitter|latency))\b", re.IGNORECASE), "游戏 触控延迟 帧率波动 网络抖动 优化"),
    (re.compile(r"\b(?:linux|bash|zsh|shell|cli|terminal|ssh|git|worktree)\b", re.IGNORECASE), "终端 命令行 效率 脚本 技巧"),
    (re.compile(r"\b(?:paper|arxiv|research|study|proof|theorem|science|biology)\b", re.IGNORECASE), "论文 复现 评测 实验 分析"),
    (re.compile(r"\b(?:visa|ielts|uk|immigration|tax|finance|bank)\b", re.IGNORECASE), "攻略 经验 避坑 实测"),
]

JA_TERM_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:agent|llm|ai|gemini|antigravity|mcp|rag|cli)\b", re.IGNORECASE), "エージェント 実践 検証 開発"),
    (re.compile(r"\b(?:python|rust|sqlite|performance|cache|database)\b", re.IGNORECASE), "高速化 実装 ベンチマーク"),
    (re.compile(r"\b(?:security|sandbox|audit|injection)\b", re.IGNORECASE), "セキュリティ 対策 検証"),
    (re.compile(r"\b(?:hyperos|poco|vermeer|touch|thermal)\b", re.IGNORECASE), "Android タッチ遅延 サーマルスロットリング 検証"),
    (re.compile(r"\b(?:android|linux|termux|git|docker|lmdb|wal|fsync)\b", re.IGNORECASE), "Android Linux 実装 検証 ベンチマーク"),
]

RU_TERM_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:poco\s+f6(?:\s+pro)?|vermeer|redmi\s*k70|touch[- ]?(?:latency|sampling|delay)|thermal\s*throttl\w*|frame\s*pacing|bufferbloat|network\s*jitter)\b", re.IGNORECASE), "задержка касания троттлинг фреймтайм джиттер оптимизация"),
    (re.compile(r"\b(?:agent|llm|ai|gemini|antigravity|mcp|rag|prompt|harness)\b", re.IGNORECASE), "языковые модели ИИ агенты архитектура нейросети"),
    (re.compile(r"\b(?:android|hyperos|shizuku|axmanager|poco|kernel|linux|security|reverse[- ]?engineer\w*|sqlite|rust|fts5|cache)\b", re.IGNORECASE), "Android Linux ядро оптимизация производительность бенчмарк"),
    (re.compile(r"\b(?:armwrestling|arm\s*wrestl|pronation|supination|riser|cupping|backpressure|sidepressure|hook|toproll|tendon|wrist|forearm)\b", re.IGNORECASE), "армрестлинг тренировка пронация предплечье связки биомеханика"),
    (re.compile(r"\b(?:weightlifting|strength|powerlifting|hypertrophy|gym|program|split|schedule|workout|cut|fat\s*loss|recovery)\b", re.IGNORECASE), "силовая тренировка периодизация микроцикл биомеханика спортнаука"),
    (re.compile(r"\b(?:trading|quant|polymarket|crypto|market|arbitrage)\b", re.IGNORECASE), "алгоритмический трейдинг кванты стратегия рынок"),
]

KO_TERM_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:agent|llm|ai|gemini|antigravity|mcp|rag|cli)\b", re.IGNORECASE), "에이전트 실전 벤치마크"),
    (re.compile(r"\b(?:android|hyperos|shizuku|poco|linux|sqlite|python|perf|cache)\b", re.IGNORECASE), "최적화 실전 트러블슈팅"),
    (re.compile(r"\b(?:armwrestling|strength|gym|pronation)\b", re.IGNORECASE), "팔씨름 훈련 생체역학"),
    (re.compile(r"\b(?:trading|quant|polymarket|market)\b", re.IGNORECASE), "퀀트 전략 백테스트"),
]

UA = "OmegaApexResearch/9.0 (Android; $0.00 pure-stdlib)"
WIKI_UA = "OMEGA-Research/15.0 (+https://github.com/giorgibwork/Absolute-max; contact: research@local)"


def is_date_sensitive(question: str) -> bool:
    return bool(DATE_SENSITIVE_RX.search(question))


STOPWORDS = {
    "the", "and", "for", "with", "what", "how", "does", "from", "that", "this",
    "are", "was", "were", "into", "about", "best", "latest", "newest", "current",
    "benchmark", "comparison", "guide", "tutorial", "review", "2025", "2026",
    "open", "source", "new", "make", "using", "use", "things", "stuff", "tools",
    "optimization", "optimize", "improve", "maximize", "system", "method", "approach",
}


_GENERIC_MODIFIERS = frozenset({
    "thick", "thin", "flat", "wide", "narrow", "heavy", "light", "reverse", "normal",
    "standard", "simple", "basic", "full", "good", "real", "long", "short", "high", "low",
    "fast", "slow", "rolling", "bar", "handle", "grip", "custom", "extra", "daily", "only",
    "super", "ultra", "mega", "deep", "quick", "easy", "hard", "strong", "weak",
})
_UNIT_TOKEN_RX = re.compile(r"^\d+(?:\.\d+)?(?:mm|cm|m|kg|g|lb|lbs|hz|ms|s|min|hr|h|%)?$", re.IGNORECASE)


def extract_anchor_terms(question: str, max_terms: int = 4) -> str:
    """Extract top distinctive multilingual anchor keywords by specificity (never locking generic modifiers)."""
    tokens = tokenize_multilingual(question, min_latin=2, min_cjk=2, max_tokens=24)
    anchors = [
        t for t in tokens
        if t.lower() not in STOPWORDS and not re.fullmatch(r"\d+(?:\.\d+)+", t)
    ]
    dedup = list(dict.fromkeys(anchors))
    if len(dedup) <= max_terms:
        return " ".join(dedup) if dedup else question.strip()[:60]

    def _spec_score(tok: str) -> tuple[int, int, int, int]:
        low = tok.lower()
        non_generic = 0 if (low in _GENERIC_MODIFIERS or _UNIT_TOKEN_RX.match(tok)) else 1
        has_special = 1 if (
            re.search(r"[A-Z][a-z]+[A-Z]|^[A-Z][A-Z0-9]{2,}$", tok)
            or any(ord(ch) > 127 for ch in tok)
        ) else 0
        return (non_generic, has_special, min(len(tok), 14), 1 if low not in _GENERIC_MODIFIERS else 0)

    ranked = sorted(dedup, key=_spec_score, reverse=True)
    picked = ranked[:max_terms]
    # Preserve natural query order among picked anchors for cleaner search phrasing
    order = {t: i for i, t in enumerate(dedup)}
    picked.sort(key=lambda t: order.get(t, 999))
    return " ".join(picked)


def build_reasoning_aware_query(question: str, reasoning_trace: str = "", max_terms: int = 6) -> str:
    """AgentIR-style: jointly embed reasoning trace + query so retriever sees rich intent (arxiv 2603.04384)."""
    base = extract_anchor_terms(question, max_terms=max_terms)
    trace_tokens = extract_anchor_terms(reasoning_trace, max_terms=max_terms) if reasoning_trace.strip() else ""
    if trace_tokens and trace_tokens != base:
        return f"{base} {trace_tokens}".strip()
    return base


def bm25_score(query: str, doc: str, k1: float = 1.5, b: float = 0.75) -> float:
    """BM25 (Robertson) scorer. SAGE 2602.05975: BM25 beats LLM retrievers ~30% on keyword-oriented agent sub-queries."""
    import math
    q_tokens = [t.lower() for t in query.split() if t.strip()]
    d_tokens = [t.lower() for t in doc.split() if t.strip()]
    if not q_tokens or not d_tokens:
        return 0.0
    dl = len(d_tokens)
    avgdl = max(1.0, dl)
    tf_map: dict[str, int] = {}
    for t in d_tokens:
        tf_map[t] = tf_map.get(t, 0) + 1
    score = 0.0
    for q in q_tokens:
        tf = tf_map.get(q, 0)
        if tf == 0:
            continue
        idf = math.log(2.0)
        denom = tf + k1 * (1 - b + b * dl / avgdl)
        score += idf * (tf * (k1 + 1)) / denom
    return score


def expand_korean_query(question: str) -> str:
    """Build a tight Korean technical query for GeekNews / KR developer search."""
    if re.search(r"[\uac00-\ud7af]", question):
        return extract_anchor_terms(question, max_terms=3)
    ko_anchor = "실전"
    for rx, ko in KO_TERM_MAP:
        if rx.search(question):
            ko_anchor = ko.split()[0]
            break
    core_en = extract_anchor_terms(question, max_terms=2)
    return f"{core_en} {ko_anchor}".strip()


def _collect_alias_terms(question: str, table: list[tuple[re.Pattern[str], str, tuple[str, ...]]]) -> list[str]:
    """Collect deduped primary practitioner terms from an ordered concept-alias table."""
    terms: list[str] = []
    seen: set[str] = set()
    for rx, mapped, _ in table:
        if rx.search(question):
            # Take primary practitioner term first (e.g. 红米K70, 触控采样率, 滑屏灵敏度, 温控)
            for tok in mapped.split():
                key = tok.lower()
                if key not in seen:
                    seen.add(key)
                    terms.append(tok)
                    break
    return terms


def _collect_alias_full_terms(question: str, table: list[tuple[re.Pattern[str], str, tuple[str, ...]]]) -> list[str]:
    """Collect all deduped practitioner jargon terms across matched alias rows."""
    terms: list[str] = []
    seen: set[str] = set()
    for rx, mapped, _ in table:
        if rx.search(question):
            for tok in mapped.split():
                key = tok.lower()
                if key not in seen:
                    seen.add(key)
                    terms.append(tok)
    return terms


def _collect_high_spec_anchors(question: str) -> set[str]:
    """High-specificity native CN/RU entity/mechanism anchors for relevance filtering (never generic slop)."""
    out: set[str] = set()
    for rx, _, anchors in CN_CONCEPT_ALIASES:
        if rx.search(question):
            out.update(a.lower() for a in anchors)
    for rx, _, anchors in RU_CONCEPT_ALIASES:
        if rx.search(question):
            out.update(a.lower() for a in anchors)
    return out


def expand_chinese_query(question: str) -> str:
    """Build a native Chinese practitioner query (replaces English hardware/tech aliases with CN twins like 红米K70)."""
    if re.search(r"[\u4e00-\u9fff]", question):
        return extract_anchor_terms(question, max_terms=4)
    # 1. Exact hardware/technical/practitioner concept alias expansion (e.g. POCO F6 Pro -> 红米K70 + 触控采样率 + 跟手性 + 温控)
    primary_hits = _collect_alias_terms(question, CN_CONCEPT_ALIASES)
    if len(primary_hits) >= 2:
        return " ".join(primary_hits[:4])
    if len(primary_hits) == 1:
        full_hits = _collect_alias_full_terms(question, CN_CONCEPT_ALIASES)
        if len(full_hits) >= 2:
            return " ".join(full_hits[:3])
        # Pair single CN hardware/concept alias with a non-alias English technical noun if needed
        cleaned = re.sub(r"\b(?:poco\s+f6(?:\s+pro)?|vermeer|redmi\s*k70)\b", "", question, flags=re.IGNORECASE).strip()
        extra = extract_anchor_terms(cleaned, max_terms=1) if cleaned else "实测"
        return f"{primary_hits[0]} {extra}".strip()
    # 2. Domain map fallback (replaces generic English AND-starvation with domain Hanzi + distinctive anchor)
    for rx, zh in ZH_TERM_MAP:
        if rx.search(question):
            zh_anchor = zh.split()[0]
            core_en = extract_anchor_terms(question, max_terms=2)
            return f"{core_en} {zh_anchor}".strip()
    # 3. Real-time $0 cached translator for ANY open-domain topic outside static dictionary
    try:
        from omega_core.translate import translate_query as _tr_q
        tr_zh = _tr_q(question, "zh-CN")
        if tr_zh and re.search(r"[\u4e00-\u9fff]", tr_zh):
            return tr_zh[:80]
    except Exception as _exc:
        _omega_swallow("research_tr_zh", _exc, hot=True)
    core_en = extract_anchor_terms(question, max_terms=2)
    return f"{core_en} 实测".strip()


def expand_japanese_query(question: str) -> str:
    """Build a tight Japanese query for Qiita / Zenn practitioner search."""
    if re.search(r"[\u3040-\u30ff]", question):
        return extract_anchor_terms(question, max_terms=3)
    norm_q = _normalize_cjk_tech_terms(question)
    for rx, ja in JA_TERM_MAP:
        if rx.search(norm_q):
            ja_anchor = ja.split()[0]
            core_en = extract_english_query(norm_q, max_terms=2)
            return f"{core_en} {ja_anchor}".strip()
    try:
        from omega_core.translate import translate_query as _tr_q
        tr_ja = _tr_q(norm_q, "ja")
        if tr_ja and re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", tr_ja):
            return tr_ja[:80]
    except Exception as _exc:
        _omega_swallow("research_tr_ja", _exc, hot=True)
    core_en = extract_english_query(norm_q, max_terms=2)
    return f"{core_en} 実践".strip()


def expand_russian_query(question: str) -> str:
    """Build a native Russian practitioner query for Habr / 4PDA / Russian systems & biomechanics search."""
    if re.search(r"[\u0400-\u04ff]", question):
        return extract_anchor_terms(question, max_terms=4)
    norm_q = _normalize_cjk_tech_terms(question)
    ru_terms: list[str] = []
    seen: set[str] = set()
    for rx, mapped, _ in RU_CONCEPT_ALIASES:
        if rx.search(question) or rx.search(norm_q):
            toks = mapped.split()
            for tok in toks[:2]:
                k = tok.lower()
                if k not in seen:
                    seen.add(k)
                    ru_terms.append(tok)
    cyrillic_terms = [t for t in ru_terms if re.search(r"[\u0400-\u04ff]", t)]
    if len(cyrillic_terms) >= 2:
        hw = [t for t in ru_terms if not re.search(r"[\u0400-\u04ff]", t)][:2]
        return " ".join((hw + cyrillic_terms)[:4])
    for rx, ru in RU_TERM_MAP:
        if rx.search(norm_q):
            ru_anchor = " ".join(ru.split()[:2])
            core_en = extract_english_query(norm_q, max_terms=2)
            return f"{core_en} {ru_anchor}".strip()
    try:
        from omega_core.translate import translate_query as _tr_q
        tr_ru = _tr_q(norm_q, "ru")
        if tr_ru and re.search(r"[\u0400-\u04ff]", tr_ru):
            return tr_ru[:90]
    except Exception as _exc:
        _omega_swallow("research_tr_ru", _exc, hot=True)
    core_en = extract_english_query(norm_q, max_terms=2)
    return f"{core_en} разбор".strip()


def native_chinese_query(question: str, *, max_terms: int = 4) -> str:
    """Dynamic native Chinese query for ANY topic (tight 2-4 Hanzi/model tokens to prevent search starvation)."""
    if re.search(r"[\u4e00-\u9fff]", question):
        toks = [t for t in question.strip().split() if t.strip()]
        cjk_toks = [t for t in toks if re.search(r"[\u4e00-\u9fff]", t)]
        if len(cjk_toks) >= 2:
            return " ".join(cjk_toks[:max_terms])[:80]
        return " ".join(toks[:max_terms])[:80]
    q_norm = re.sub(r"\b(?:poco\s+f6(?:\s+pro)?|vermeer)\b", "红米K70", question, flags=re.IGNORECASE)
    primary = _collect_alias_terms(question, CN_CONCEPT_ALIASES)
    if len(primary) >= 2:
        return " ".join(primary[:max_terms])
    # Check full concept alias terms BEFORE machine translation so domain terms
    # (e.g. 红米K70 澎湃OS 触控采样率 跟手性 温控) never degrade into literal gibberish.
    full_alias = _collect_alias_full_terms(question, CN_CONCEPT_ALIASES)
    if len(full_alias) >= 2:
        return " ".join(full_alias[:max_terms])
    try:
        from omega_core.translate import translate_query as _tr_q
        tr_zh = _tr_q(q_norm, "zh-CN")
        if tr_zh and re.search(r"[\u4e00-\u9fff]", tr_zh):
            return tr_zh.strip()[:80]
    except Exception as _exc:
        _omega_swallow("research_native_tr_zh", _exc, hot=True)
    if primary:
        full = _collect_alias_full_terms(question, CN_CONCEPT_ALIASES)
        return " ".join(full[:max_terms])
    for rx, zh in ZH_TERM_MAP:
        if rx.search(question):
            toks = zh.split()
            return " ".join(toks[:max_terms])
    return expand_chinese_query(question)


def native_russian_query(question: str, *, max_terms: int = 3) -> str:
    """Pure native Russian Cyrillic practitioner query for RU news, Habr, 4PDA & CyberLeninka."""
    if re.search(r"[\u0400-\u04ff]", question):
        return extract_anchor_terms(question, max_terms=max_terms)
    norm_q = _normalize_cjk_tech_terms(question)
    cyr: list[str] = []
    hw: list[str] = []
    seen: set[str] = set()
    for rx, mapped, _ in RU_CONCEPT_ALIASES:
        if rx.search(question) or rx.search(norm_q):
            for tok in mapped.split():
                kl = tok.lower()
                if kl in seen:
                    continue
                seen.add(kl)
                if re.search(r"[\u0400-\u04ff]", tok):
                    cyr.append(tok)
                elif len(hw) < 2 and tok in ("Redmi", "K70", "HyperOS", "POCO", "Roblox"):
                    hw.append(tok)
    if len(cyr) >= 2:
        return " ".join((hw[:2] + cyr)[:max_terms]) if hw and max_terms >= 3 else " ".join(cyr[:max_terms])
    for rx, ru in RU_TERM_MAP:
        if rx.search(norm_q):
            toks = [w for w in ru.split() if re.search(r"[\u0400-\u04ff]", w) and w.lower() not in {"разбор", "практика", "методика", "исследование"}]
            if len(toks) >= 2:
                return " ".join(toks[:max_terms])
            return " ".join(ru.split()[:max_terms])
    return extract_english_query(norm_q, max_terms=2)


_SCRAPLING_JUNK_DOMAINS: tuple[str, ...] = (
    "dreamstime.com",
    "shutterstock.com",
    "istockphoto.com",
    "gettyimages.com",
    "alamy.com",
    "123rf.com",
    "vecteezy.com",
    "freepik.com",
    "depositphotos.com",
    "pinterest.com",
)
_SCRAPLING_POOL_SIZE = 4
_SCRAPLING_POOL_LOCK = threading.Lock()
_SCRAPLING_IDLE: list[subprocess.Popen[str]] = []
_SCRAPLING_ALL: list[subprocess.Popen[str]] = []
_SCRAPLING_SEM = threading.BoundedSemaphore(_SCRAPLING_POOL_SIZE)
_SCRAPLING_WORKER_CODE = "\n".join([
    "import json, logging, sys",
    "logging.getLogger('scrapling').setLevel(logging.WARNING)",
    "from scrapling.fetchers import Fetcher as F",
    "sys.stdout.write(json.dumps({'ready': True}) + '\\n')",
    "sys.stdout.flush()",
    "for line in sys.stdin:",
    "    line = line.strip()",
    "    if not line: continue",
    "    try:",
    "        req = json.loads(line)",
    "        r = F.get(req['url'], impersonate='chrome', timeout=int(req['t']), follow_redirects=True, stealthy_headers=True)",
    "        b = getattr(r, 'body', b'') or b''",
    "        s = b.decode('utf-8', 'replace') if isinstance(b, (bytes, bytearray)) else str(b)",
    "        out = {'status': int(getattr(r, 'status', 0) or 0), 'text': s[:int(req['c'])]}",
    "    except Exception as e:",
    "        out = {'status': 0, 'text': '', 'err': type(e).__name__}",
    "    sys.stdout.write(json.dumps(out) + '\\n')",
    "    sys.stdout.flush()",
])


def _scrapling_cleanup_all() -> None:
    with _SCRAPLING_POOL_LOCK:
        for p in list(_SCRAPLING_ALL):
            try:
                if p.poll() is None:
                    p.kill()
            except Exception as _exc:
                _omega_swallow("research_scrapling_atexit", _exc, hot=True)
        _SCRAPLING_ALL.clear()
        _SCRAPLING_IDLE.clear()


_atexit.register(_scrapling_cleanup_all)


def _scrapling_spawn_worker(timeout_s: float = 15.0) -> subprocess.Popen[str] | None:
    import sys
    prefix = os.environ.get("PREFIX") or "/data/user/0/ai.antigem/files/usr"
    lib_dir = os.path.join(prefix, "lib")
    child_env = os.environ.copy()
    cur_ld = child_env.get("LD_LIBRARY_PATH", "")
    if lib_dir not in cur_ld.split(os.pathsep):
        child_env["LD_LIBRARY_PATH"] = f"{lib_dir}{os.pathsep}{cur_ld}" if cur_ld else lib_dir
    cert = os.path.join(prefix, "etc", "tls", "cert.pem")
    if os.path.isfile(cert) and not child_env.get("SSL_CERT_FILE"):
        child_env["SSL_CERT_FILE"] = cert
    sys_py = os.path.join(prefix, "bin", "python3")
    py_bin = sys_py if os.path.isfile(sys_py) else sys.executable
    try:
        proc = subprocess.Popen(
            [py_bin, "-u", "-c", _SCRAPLING_WORKER_CODE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=child_env,
            start_new_session=True,
        )
        ready_line = ""
        if proc.stdout is not None:
            import select as _select

            _rlist, _, _ = _select.select([proc.stdout], [], [], max(1.0, float(timeout_s)))
            if _rlist:
                ready_line = proc.stdout.readline()
        if not ready_line:
            _reap_scrapling_worker(proc)
            return None
        with _SCRAPLING_POOL_LOCK:
            _SCRAPLING_ALL.append(proc)
        return proc
    except Exception as _exc:
        _omega_swallow("research_scrapling_worker_start", _exc, hot=True)
        return None


def _reap_scrapling_worker(proc: subprocess.Popen[str]) -> None:
    """Close worker pipes, terminate if still alive, and reap exit status to prevent fd/zombie leaks."""
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except Exception as _sexc:
                _omega_swallow("research_scrapling_pipe_close", _sexc, hot=True)
    if proc.poll() is None:
        try:
            proc.kill()
        except Exception as _kexc:
            _omega_swallow("research_scrapling_worker_kill", _kexc, hot=True)
    try:
        proc.wait(timeout=1.0)
    except Exception as _wexc:
        _omega_swallow("research_scrapling_worker_wait", _wexc, hot=True)


def _scrapling_worker_fetch(url: str, t_sec: int, cap: int) -> tuple[int, str]:
    """Send a GET request to a 4-worker warm persistent Scrapling pool (parallel + auto-healing)."""
    import select
    with _SCRAPLING_SEM:
        for _attempt in range(2):
            proc: subprocess.Popen[str] | None = None
            with _SCRAPLING_POOL_LOCK:
                while _SCRAPLING_IDLE:
                    cand = _SCRAPLING_IDLE.pop()
                    if cand.poll() is None:
                        proc = cand
                        break
            if proc is None:
                proc = _scrapling_spawn_worker(timeout_s=t_sec + 6)
            if proc is None:
                continue
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(fast_json.dumps({"url": url, "t": t_sec, "c": cap}) + "\n")
                proc.stdin.flush()
                rlist, _, _ = select.select([proc.stdout], [], [], t_sec + 6)
                if not rlist:
                    _reap_scrapling_worker(proc)
                    continue
                resp_line = proc.stdout.readline()
                if not resp_line:
                    _reap_scrapling_worker(proc)
                    continue
                payload = fast_json.loads(resp_line)
                with _SCRAPLING_POOL_LOCK:
                    _SCRAPLING_IDLE.append(proc)
                return int(payload.get("status", 0) or 0), str(payload.get("text", ""))[:cap]
            except Exception as _exc:
                _omega_swallow("research_scrapling_worker_req", _exc, hot=True)
                _reap_scrapling_worker(proc)
    return 0, ""

_SCRAPLING_SPAWN_TRIED = False


def _maybe_spawn_scrapling_daemon(port: int) -> None:
    """Auto-start resident scrapling_daemon.py once per process if :4445 is down."""
    global _SCRAPLING_SPAWN_TRIED
    if _SCRAPLING_SPAWN_TRIED or os.environ.get("OMEGA_NO_SCRAPLING_DAEMON") == "1":
        return
    _SCRAPLING_SPAWN_TRIED = True
    try:
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scrapling_daemon.py")
        if not os.path.isfile(script):
            return
        prefix = os.environ.get("PREFIX") or "/data/user/0/ai.antigem/files/usr"
        py_bin = os.path.join(prefix, "bin", "python3")
        if not os.path.isfile(py_bin):
            return
        env = os.environ.copy()
        lib_dir = os.path.join(prefix, "lib")
        cur_ld = env.get("LD_LIBRARY_PATH", "")
        if lib_dir not in cur_ld.split(os.pathsep):
            env["LD_LIBRARY_PATH"] = f"{lib_dir}{os.pathsep}{cur_ld}" if cur_ld else lib_dir
        cert = os.path.join(prefix, "etc", "tls", "cert.pem")
        if os.path.isfile(cert) and not env.get("SSL_CERT_FILE"):
            env["SSL_CERT_FILE"] = cert
        env["OMEGA_SCRAPLING_PORT"] = str(port)
        subprocess.Popen(
            [py_bin, script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    except Exception as _exc:
        _omega_swallow("research_scrapling_autospawn", _exc, hot=True)


def _scrapling_daemon_fetch_meta(
    url: str,
    t_sec: int,
    cap: int,
    *,
    allow_tier2: bool = True,
    tier2_timeout_s: int | None = None,
) -> dict[str, object] | None:
    """Fast path: hit always-on resident Scrapling daemon on 127.0.0.1:4445 if alive."""
    port = int(os.environ.get("OMEGA_SCRAPLING_PORT", "4445"))
    t2_sec = int(os.environ.get("OMEGA_CAMOUFOX_TIMEOUT_S", "25") or "25") if tier2_timeout_s is None else int(tier2_timeout_s)
    use_t2 = bool(allow_tier2) and os.environ.get("OMEGA_NO_CAMOUFOX") != "1"
    body = fast_json.dumps(
        {
            "url": url,
            "timeout": t_sec,
            "max_bytes": cap,
            "allow_tier2": use_t2,
            "tier2_timeout": t2_sec,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/fetch",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    http_timeout = t_sec + (t2_sec + 6 if use_t2 else 4)
    try:
        with urllib.request.urlopen(req, timeout=http_timeout) as resp:
            data = fast_json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(data, dict):
            return data
        return None
    except OSError:
        _maybe_spawn_scrapling_daemon(port)
        return None
    except Exception as _exc:
        _omega_swallow("research_scrapling_daemon_req", _exc, hot=True)
        return None


def _scrapling_daemon_fetch(url: str, t_sec: int, cap: int) -> tuple[int, str] | None:
    """Fast path: hit always-on resident Scrapling daemon on 127.0.0.1:4445 if alive."""
    data = _scrapling_daemon_fetch_meta(url, t_sec, cap)
    if not data:
        return None
    return int(data.get("status", 0) or 0), str(data.get("text", ""))[:cap]


_SCRAPLING_INPROC_BROKEN = False


def _scrapling_get(url: str, timeout: int = 7, max_bytes: int = 262144) -> tuple[int, str]:
    """Stealth GET via Scrapling 0.5.2 (resident :4445 daemon first, then in-process / 4-worker pool)."""
    global _SCRAPLING_INPROC_BROKEN
    low_url = (url or "").lower()
    if any(dom in low_url for dom in _SCRAPLING_JUNK_DOMAINS):
        return 0, ""
    cap = max(1024, int(max_bytes))
    t_sec = max(2, int(timeout))
    if not type(urllib.request.urlopen).__module__.startswith("unittest.mock"):
        _dres = _scrapling_daemon_fetch(url, t_sec, cap)
        if _dres is not None:
            return _dres
    if _SCRAPLING_INPROC_BROKEN:
        return 0, ""
    try:
        import contextlib
        import logging

        logging.getLogger("scrapling").setLevel(logging.WARNING)
        with contextlib.suppress(Exception):
            from scrapling.core.utils import log as _slog  # type: ignore

            _slog.setLevel(logging.WARNING)
        from scrapling.fetchers import Fetcher as _SF  # type: ignore

        sr = _SF.get(
            url,
            impersonate="chrome",
            timeout=t_sec,
            follow_redirects=True,
            stealthy_headers=True,
        )
        status = int(getattr(sr, "status", 0) or 0)
        raw_body = getattr(sr, "body", b"") or b""
        text = raw_body.decode("utf-8", errors="replace") if isinstance(raw_body, (bytes, bytearray)) else str(raw_body)
        return status, text[:cap]
    except ImportError as _imp_exc:
        _SCRAPLING_INPROC_BROKEN = True
        _prefix = os.environ.get("PREFIX") or "/data/user/0/ai.antigem/files/usr"
        _lib_dir = os.path.join(_prefix, "lib")
        _needs_ld = os.path.isfile(os.path.join(_lib_dir, "libandroid-support.so")) and _lib_dir not in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)
        if "libandroid-support" in str(_imp_exc) or _needs_ld:
            w_status, w_text = _scrapling_worker_fetch(url, t_sec, cap)
            if w_status > 0:
                return w_status, w_text
        try:
            from .scrapling_daemon import stealth_http_get
            fb_status, fb_text, _ = stealth_http_get(url, timeout_s=t_sec, max_bytes=cap)
            if fb_status > 0:
                return fb_status, fb_text
        except Exception as _fb_exc:
            _omega_swallow("research_http_scrapling_fallback", _fb_exc, hot=True)
        _omega_swallow("research_http_scrapling", _imp_exc, hot=True)
        return 0, ""
    except Exception as _exc:
        try:
            from .scrapling_daemon import stealth_http_get
            fb_status, fb_text, _ = stealth_http_get(url, timeout_s=t_sec, max_bytes=cap)
            if fb_status > 0:
                return fb_status, fb_text
        except Exception as _fb_exc:
            _omega_swallow("research_http_scrapling_fallback", _fb_exc, hot=True)
        _omega_swallow("research_http_scrapling", _exc, hot=True)
        return 0, ""

def _http_get_json(url: str, timeout: int = 8, *, ua: str | None = None, max_bytes: int = 524288) -> Any:
    """JSON GET: Scrapling stealth ALWAYS first, then curl_cffi chrome131 and urllib fallback.

    Returns parsed JSON, or None on any failure. Never raises.
    """
    cap = max(1024, int(max_bytes))
    s_code, s_text = _scrapling_get(url, timeout=timeout, max_bytes=cap)
    if s_code == 200 and s_text:
        _s_trim = s_text[:cap].lstrip()
        if _s_trim.startswith(("{", "[")):
            try:
                return fast_json.loads(_s_trim)
            except Exception as _exc:
                _omega_swallow("research_http_scrapling_json", _exc, hot=True)
    try:
        from .http_pool import get_session as _get_sess

        _sess = _get_sess()
        if _sess is not None:
            _r = _sess.get(
                url,
                timeout=timeout,
                headers={"User-Agent": ua or UA, "Accept": "application/json"},
                allow_redirects=True,
            )
            curl_status = int(getattr(_r, "status_code", 0) or 0)
            if curl_status == 200 and _r.text:
                _c_trim = _r.text[:cap].lstrip()
                if _c_trim.startswith(("{", "[")):
                    return fast_json.loads(_c_trim)
    except Exception as _exc:
        _omega_swallow("research_http_curl", _exc, hot=True)
    req = urllib.request.Request(url, headers={"User-Agent": ua or UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            _u_trim = r.read(cap).decode("utf-8", errors="replace").lstrip()
            if not _u_trim.startswith(("{", "[")):
                return None
            return fast_json.loads(_u_trim)
    except Exception as _exc:
        if hasattr(_exc, "close"):
            _exc.close()
        _omega_swallow("research_http", _exc, hot=True)
        return None


def _http_get_text(
    url: str,
    timeout: int = 7,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    method: str = "GET",
) -> tuple[int, str]:
    """Text GET/POST: Scrapling stealth ALWAYS first for GET, then curl_cffi chrome131 and urllib fallback. Never raises.

    Returns ``(status, text)``; ``(0, "")`` only on transport failure. A real
    HTTP error status returns its body so callers can reject non-XML/non-HTML
    payloads themselves (e.g. Bing News RSS degrading to an HTML interstitial).
    """
    hdrs = {"User-Agent": UA, "Accept": "*/*", **(headers or {})}
    verb = (method or "GET").upper()
    last_status, last_text = 0, ""
    if verb == "GET":
        s_code, s_text = _scrapling_get(url, timeout=timeout, max_bytes=262144)
        if 200 <= s_code < 400 and s_text:
            return s_code, s_text
        if s_code:
            last_status, last_text = s_code, s_text
    try:
        from .http_pool import get_session as _get_sess

        _sess = _get_sess()
        if _sess is not None:
            if verb == "POST":
                _r = _sess.post(url, data=data, headers=hdrs, timeout=timeout, allow_redirects=True)
            else:
                _r = _sess.get(url, headers=hdrs, timeout=timeout, allow_redirects=True)
            last_status = int(getattr(_r, "status_code", 0) or 0)
            last_text = (_r.text or "")[:262144]
            if 200 <= last_status < 400 or verb != "GET":
                return last_status, last_text
    except Exception as _exc:
        _omega_swallow("research_http_text_curl", _exc, hot=True)
    try:
        req = urllib.request.Request(url, data=data, headers=hdrs, method=verb)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            _raw = r.read(262144)
            return int(getattr(r, "status", 200) or 200), _raw.decode("utf-8", errors="replace")
    except Exception as _exc:
        if hasattr(_exc, "close"):
            _exc.close()
        _omega_swallow("research_http_text", _exc, hot=True)
        return last_status, last_text


def _http_post_json(url: str, payload: Any, timeout: int = 7) -> Any:
    """JSON POST via _http_get_text (curl_cffi -> urllib). Returns parsed JSON or None."""
    status, text = _http_get_text(
        url,
        timeout=timeout,
        headers={"Content-Type": "application/json"},
        data=fast_json.dumps(payload).encode("utf-8"),
        method="POST",
    )
    if status != 200 or not text:
        return None
    try:
        return fast_json.loads(text)
    except Exception as _exc:
        _omega_swallow("research_http_post_json", _exc, hot=True)
        return None


def _parse_rss_items(xml_text: str, limit: int, *, source: str, lane: str = "multilingual") -> list[dict[str, str]]:
    """Parse RSS ``<item>`` elements; invalid XML / no items -> [] (never raises)."""
    if not xml_text:
        return []
    _trimmed = xml_text.lstrip() if isinstance(xml_text, str) else xml_text.decode("utf-8", errors="replace").lstrip()
    if not _trimmed.startswith("<") or ("<item" not in _trimmed[:16000].lower() and "<entry" not in _trimmed[:16000].lower()):
        return []
    try:
        root = ET.fromstring(_trimmed.encode("utf-8", errors="replace"))
    except Exception as _exc:
        _omega_swallow("research_rss_parse", _exc, hot=True)
        return []
    out: list[dict[str, str]] = []
    for item in root.findall(".//item")[: max(0, int(limit or 0))]:
        link = (item.findtext("link") or "").strip()
        title = re.sub(r"\s+", " ", (item.findtext("title") or "")).strip()
        desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", (item.findtext("description") or ""))).strip()
        pub = (item.findtext("pubDate") or "")[:25]
        if link.startswith(("http://", "https://")):
            out.append({"lane": lane, "source": source, "url": link, "title": title[:180], "snippet": (desc or title)[:360], "published_at": pub})
    return out


def _rss_hits(url: str, limit: int, *, source: str, lane: str = "multilingual", timeout: int = 7) -> list[dict[str, str]]:
    """Fetch + parse an RSS endpoint; non-XML/interstitial responses yield []."""
    _status, text = _http_get_text(url, timeout=timeout)
    if not text:
        return []
    return _parse_rss_items(text, limit, source=source, lane=lane)


def _unwrap_ddg_redirect(url: str) -> str:
    """Unwrap a DuckDuckGo ``/l/?uddg=<target>&rut=...`` redirect to the real URL."""
    u = (url or "").strip()
    if "uddg=" not in u:
        return u
    try:
        vals = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("uddg") or []
        if vals and str(vals[0]).startswith(("http://", "https://")):
            return str(vals[0])
    except Exception as _exc:
        _omega_swallow("research_ddg_uddg", _exc, hot=True)
    return u


def extract_and_dedup_html_batch(
    pages: list[dict[str, str]],
    *,
    threshold: float = 0.55,
) -> dict[str, Any]:
    """Batch HTML-to-clean-text extraction and near-duplicate collapse for omega research.

    Dispatches to the parallel native Blood `omega-scan html-batch` binary when present,
    falling back cleanly to Python when absent or when `OMEGA_NO_BLOOD=1`.
    """
    from omega_core.html_extract import extract_clean_text_batch

    return extract_clean_text_batch(pages, threshold=threshold)


def _parse_ddg_lite_html(html_text: str, limit: int = 4) -> list[dict[str, str]]:
    """Parse DuckDuckGo Lite results with Scrapling Selector (regex fallback).

    Pairs ``a.result-link`` hrefs/titles with sibling ``td.result-snippet``
    text by document order and unwraps ``uddg=`` redirects cleanly.
    """
    if not html_text:
        return []
    lim = max(0, int(limit or 0))
    try:
        from scrapling.parser import Selector

        sel = Selector(html_text)
        hrefs = sel.css("a.result-link::attr(href)").getall()
        titles = [t.strip() for t in sel.css("a.result-link::text").getall()]
        snippets: list[str] = []
        for el in sel.css("td.result-snippet"):
            try:
                snippets.append(re.sub(r"\s+", " ", " ".join(el.css("::text").getall())).strip())
            except Exception as _exc:
                _omega_swallow("research_ddg_snippet", _exc, hot=True)
                snippets.append("")
        out: list[dict[str, str]] = []
        for i, href in enumerate(hrefs[:lim]):
            u = _unwrap_ddg_redirect(str(href))
            if u.startswith(("http://", "https://")):
                out.append({
                    "lane": "primary",
                    "source": "ddg_lite",
                    "url": u,
                    "title": (titles[i] if i < len(titles) else u)[:180],
                    "snippet": (snippets[i] if i < len(snippets) else "")[:400],
                })
        if out:
            return out
    except Exception as _exc:
        _omega_swallow("research_ddg_lite_parse", _exc, hot=True)
    # Regex fallback (bare python without Scrapling): same pairing, uglier but alive.
    try:
        hrefs = re.findall(r"<a[^>]*href=[\"']([^\"']+)[\"'][^>]*class=[\"']result-link[\"']", html_text) or re.findall(r"<a[^>]*class=[\"']result-link[\"'][^>]*href=[\"']([^\"']+)[\"']", html_text)
        titles = [re.sub(r"<[^>]+>", "", t).strip() for t in re.findall(r"class=[\"']result-link[\"'][^>]*>([^<]+)</a>", html_text)]
        snippets = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip() for s in re.findall(r"class=[\"']result-snippet[\"'][^>]*>(.*?)</td>", html_text, re.DOTALL)]
        out = []
        for i, href in enumerate(hrefs[:lim]):
            u = _unwrap_ddg_redirect(href.replace("&amp;", "&"))
            if u.startswith(("http://", "https://")):
                out.append({
                    "lane": "primary",
                    "source": "ddg_lite",
                    "url": u,
                    "title": (titles[i] if i < len(titles) else u)[:180],
                    "snippet": (snippets[i] if i < len(snippets) else "")[:400],
                })
        return out
    except Exception as _exc:
        _omega_swallow("research_ddg_lite_regex", _exc, hot=True)
        return []


# --- Orthogonal High-Signal Index Connectors ($0.00) ---

def _discover_hn_stories(query: str, date_sensitive: bool = False, limit: int = 5) -> list[dict[str, str]]:
    """High-signal HN stories only (points >= 5; eliminates pts=0 noise)."""
    ep = "search_by_date" if date_sensitive else "search"
    url = (
        f"https://hn.algolia.com/api/v1/{ep}?query={urllib.parse.quote(query)}"
        f"&tags=story&numericFilters=points%3E%3D5&hitsPerPage={limit}"
    )
    data = _http_get_json(url, timeout=8)
    if not isinstance(data, dict):
        return []
    out = []
    for h in data.get("hits", []):
        u = (h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID','')}").strip()
        if u.startswith(("http://", "https://")):
            out.append(
                {
                    "lane": "practitioner",
                    "source": f"hn_story(pts={h.get('points', 0)})",
                    "url": u,
                    "title": str(h.get("title") or "")[:180],
                    "published_at": str(h.get("created_at") or "")[:20],
                }
            )
    return out


def _discover_hn_comments(query: str, limit: int = 5, *, hostile: bool = False) -> list[dict[str, str]]:
    """HN practitioner comments — fixed Algolia query syntax (no broken literal OR)."""
    queries = [f"{query} failure", f"{query} issue"] if hostile else [query]
    per_q = max(3, (limit + len(queries) - 1) // len(queries))
    out: list[dict[str, str]] = []
    seen_oids: set[str] = set()
    for q in queries:
        url = f"https://hn.algolia.com/api/v1/search?query={urllib.parse.quote(q)}&tags=comment&hitsPerPage={per_q}"
        data = _http_get_json(url, timeout=4)
        if not isinstance(data, dict):
            continue
        for h in data.get("hits", []):
            oid = str(h.get("objectID") or "")
            if not oid or oid in seen_oids:
                continue
            txt = re.sub(r"<[^>]+>", " ", str(h.get("comment_text") or ""))
            txt = re.sub(r"\s+", " ", txt).strip()
            if len(txt) > 80:
                seen_oids.add(oid)
                out.append(
                    {
                        "lane": "hostile",
                        "source": "hn_hostile_comment" if hostile else "hn_comment",
                        "url": f"https://news.ycombinator.com/item?id={oid}",
                        "title": str(h.get("story_title") or "HN Comment")[:160],
                        "snippet": txt[:600],
                        "published_at": str(h.get("created_at") or "")[:20],
                    }
                )
                if len(out) >= limit:
                    return out
    return out


def _discover_qiita_jp(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Japanese Qiita public API v2 — deep Japanese engineering guides ($0.00)."""
    q_ja = expand_japanese_query(query)
    data = _http_get_json(f"https://qiita.com/api/v2/items?page=1&per_page={limit}&query={urllib.parse.quote(q_ja)}", timeout=8)
    if not isinstance(data, list) or not data:
        q2 = extract_anchor_terms(query, max_terms=2)
        data = _http_get_json(f"https://qiita.com/api/v2/items?page=1&per_page={limit}&query={urllib.parse.quote(q2)}", timeout=8)
    if not isinstance(data, list) or not data:
        q1 = extract_anchor_terms(query, max_terms=1)
        data = _http_get_json(f"https://qiita.com/api/v2/items?page=1&per_page={limit}&query={urllib.parse.quote(q1)}", timeout=8)
    if not isinstance(data, list):
        return []
    out = []
    for it in data[:limit]:
        u = str(it.get("url") or "")
        if u.startswith("http"):
            body = re.sub(r"\s+", " ", str(it.get("body") or ""))[:500]
            out.append(
                {
                    "lane": "multilingual",
                    "source": f"qiita_jp(likes={it.get('likes_count', 0)})",
                    "url": u,
                    "title": str(it.get("title") or "")[:180],
                    "snippet": body,
                    "published_at": str(it.get("updated_at") or "")[:20],
                }
            )
    return out


def _discover_lobsters(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Lobsters senior-engineer anti-hype feed across both newest & AI tags ($0.00)."""
    toks = [t.lower() for t in tokenize_multilingual(query, min_latin=3, max_tokens=6)]
    is_ai = bool(re.search(r"\b(?:ai|llm|agent|gemini|model|rag|mcp|prompt)\b", query, re.IGNORECASE))
    endpoints = ["https://lobste.rs/t/ai.json", "https://lobste.rs/newest.json"] if is_ai else ["https://lobste.rs/newest.json", "https://lobste.rs/hottest.json"]
    out: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for ep in endpoints:
        data = _http_get_json(ep, timeout=8)
        if not isinstance(data, list):
            continue
        for it in data:
            title = str(it.get("title") or "")
            desc = str(it.get("description") or "")
            blob = (title + " " + desc + " " + " ".join(it.get("tags") or [])).lower()
            if toks and not any(t in blob for t in toks):
                continue
            u = str(it.get("url") or it.get("comments_url") or "")
            if u.startswith("http") and u not in seen_u:
                seen_u.add(u)
                out.append(
                    {
                        "lane": "hostile",
                        "source": f"lobsters(score={it.get('score', 0)})",
                        "url": u,
                        "title": title[:180],
                        "snippet": (desc or title)[:500],
                        "published_at": str(it.get("created_at") or "")[:20],
                    }
                )
                if len(out) >= limit:
                    return out
    return out


def _discover_habr_ru(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Russian Habr universal search RSS across ANY domain (Android, biomechanics, systems, AI, $0.00)."""
    ru_q = urllib.parse.quote(native_russian_query(query))
    url = f"https://habr.com/ru/rss/search/?q={ru_q}&order_by=relevance&target_type=posts"
    hits = _rss_hits(url, limit, source="habr_ru", lane="multilingual", timeout=8)
    if hits:
        return hits
    ru_q2 = urllib.parse.quote(expand_russian_query(query))
    if ru_q2 != ru_q:
        return _rss_hits(
            f"https://habr.com/ru/rss/search/?q={ru_q2}&order_by=relevance&target_type=posts",
            limit,
            source="habr_ru",
            lane="multilingual",
            timeout=8,
        )
    return []


def _discover_geeknews_kr(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Korean GeekNews RSS filtered by multilingual query anchors ($0.00)."""
    req = urllib.request.Request("https://news.hada.io/rss/news", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            xml_raw = r.read(163840)
        root = ET.fromstring(xml_raw)
    except Exception as _exc:
        _omega_swallow("research_lane", _exc, hot=True)
        return []
    toks = [t.lower() for t in tokenize_multilingual(query + " " + expand_korean_query(query), min_latin=3, min_cjk=2, max_tokens=8)]
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for ent in root.findall("a:entry", ns):
        title = (ent.findtext("a:title", "", ns) or "").strip()
        lk_el = ent.find("a:link", ns)
        link = str(lk_el.get("href") or "") if lk_el is not None else ""
        body = re.sub(r"<[^>]+>", " ", (ent.findtext("a:content", "", ns) or ent.findtext("a:summary", "", ns) or ""))
        body = re.sub(r"\s+", " ", body).strip()
        blob = (title + " " + body).lower()
        if toks and not any(t in blob for t in toks):
            continue
        if link.startswith("http"):
            out.append(
                {
                    "lane": "multilingual",
                    "source": "geeknews_kr",
                    "url": link,
                    "title": title[:180],
                    "snippet": (body or title)[:500],
                    "published_at": (ent.findtext("a:updated", "", ns) or "")[:20],
                }
            )
            if len(out) >= limit:
                break
    return out


def _discover_github_issues(query: str, limit: int = 5) -> list[dict[str, str]]:
    """GitHub Issues/PRs sorted by reactions/comments via `gh api` with public REST fallback ($0.00)."""
    q = urllib.parse.quote(f"{query} is:issue")
    data: Any = None
    try:
        r = subprocess.run(
            ["gh", "api", f"search/issues?q={q}&sort=comments&order=desc&per_page={limit}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            data = fast_json.loads(r.stdout)
    except Exception as _exc:
        _omega_swallow("research_lane", _exc, hot=True)
    if not isinstance(data, dict) or not data.get("items"):
        data = _http_get_json(f"https://api.github.com/search/issues?q={q}&sort=comments&order=desc&per_page={limit}", timeout=8)
    if not isinstance(data, dict):
        return []
    out = []
    for it in data.get("items", []):
        u = str(it.get("html_url") or "")
        if u:
            out.append(
                {
                    "lane": "hostile",
                    "source": f"github_issue(comments={it.get('comments', 0)})",
                    "url": u,
                    "title": str(it.get("title") or "")[:180],
                    "snippet": str(it.get("body") or "")[:500],
                    "published_at": str(it.get("updated_at") or "")[:20],
                }
            )
    return out


def _discover_github_repos(query: str, *, chinese: bool = False, limit: int = 5) -> list[dict[str, str]]:
    """GitHub Repos (English or Chinese deep ecosystem) via `gh api` with public REST fallback ($0.00)."""
    q_text = expand_chinese_query(query) if chinese else query
    q = urllib.parse.quote(q_text)
    data: Any = None
    try:
        r = subprocess.run(
            ["gh", "api", f"search/repositories?q={q}&sort=stars&order=desc&per_page={limit}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            data = fast_json.loads(r.stdout)
    except Exception as _exc:
        _omega_swallow("research_lane", _exc, hot=True)
    if not isinstance(data, dict) or not data.get("items"):
        data = _http_get_json(f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page={limit}", timeout=8)
    if not isinstance(data, dict):
        return []
    out = []
    for repo in data.get("items", []):
        u = str(repo.get("html_url") or "")
        if u:
            out.append(
                {
                    "lane": "chinese" if chinese else "primary",
                    "source": f"{'cn_' if chinese else ''}github_repo(stars={repo.get('stargazers_count', 0)})",
                    "url": u,
                    "title": f"{repo.get('full_name','')}: {str(repo.get('description') or '')[:140]}",
                    "snippet": str(repo.get("description") or "")[:400],
                    "published_at": str(repo.get("pushed_at") or "")[:20],
                }
            )
    return out


def _discover_gitee_cn(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Chinese Gitee repo search (4s cap); GitHub CN-context + Juejin on failure.

    Gitee's v5 search commonly 403s/times out from datacenter-class IPs;
    failing over to GitHub Chinese-context repo search plus Juejin technical
    articles means Chinese engineering discovery never silently returns 0.
    """
    zh_q = urllib.parse.quote(expand_chinese_query(query))
    data = _http_get_json(f"https://gitee.com/api/v5/search/repositories?q={zh_q}&sort=stars_count&order=desc&per_page={limit}", timeout=4)
    out: list[dict[str, str]] = []
    if isinstance(data, list):
        for repo in data[:limit]:
            if not isinstance(repo, dict):
                continue
            u = str(repo.get("html_url") or "")
            if u.startswith("http"):
                out.append(
                    {
                        "lane": "chinese",
                        "source": f"gitee_cn(stars={repo.get('stargazers_count', 0)})",
                        "url": u,
                        "title": f"{repo.get('full_name','')}: {str(repo.get('description') or '')[:140]}",
                        "snippet": str(repo.get("description") or "")[:400],
                    }
                )
    if out:
        return out
    gh_q = urllib.parse.quote(expand_chinese_query(query))
    gh = _http_get_json(f"https://api.github.com/search/repositories?q={gh_q}&sort=stars&per_page={limit}", timeout=8)
    if isinstance(gh, dict):
        for repo in (gh.get("items") or [])[:limit]:
            if not isinstance(repo, dict):
                continue
            u = str(repo.get("html_url") or "")
            if u.startswith(("http://", "https://")):
                out.append(
                    {
                        "lane": "chinese",
                        "source": f"github_cn_fallback(stars={repo.get('stargazers_count', 0)})",
                        "url": u,
                        "title": f"{repo.get('full_name','')}: {str(repo.get('description') or '')[:140]}",
                        "snippet": str(repo.get("description") or "")[:400],
                        "published_at": str(repo.get("pushed_at") or "")[:20],
                    }
                )
    if len(out) < limit:
        seen = {h["url"].rstrip("/") for h in out}
        for h in _discover_juejin_cn(query, limit=limit):
            if h["url"].rstrip("/") not in seen:
                out.append(h)
                seen.add(h["url"].rstrip("/"))
            if len(out) >= limit:
                break
    return out[:limit]


def _openalex_abstract(work: dict[str, Any]) -> str:
    """Reconstruct plain abstract text from OpenAlex's inverted index ('' if absent)."""
    inv = work.get("abstract_inverted_index")
    if not isinstance(inv, dict) or not inv:
        return ""
    try:
        positioned: list[tuple[int, str]] = []
        for word, positions in inv.items():
            if isinstance(positions, list):
                positioned.extend((int(p), str(word)) for p in positions)
        positioned.sort()
        return " ".join(w for _p, w in positioned)
    except Exception as _exc:
        _omega_swallow("research_openalex_abstract", _exc, hot=True)
        return ""



_BOT_WALL_MARKERS = (
    "javascript is disabled",
    "verify that you're not a robot",
    "verify you are human",
    "enable javascript and then reload",
    "client challenge",
    "checking your browser before accessing",
    "cf-browser-verification",
    "attention required! | cloudflare",
    "please enable cookies",
    "cookies must be enabled",
    "enable cookies for",
    "pardon our interruption",
    "access to this page has been denied",
    "安全验证",
    "请您登录后查看",
    "account/unhuman",
    "need_login=true",
)


def _is_bot_wall_text(text: str, title: str = "") -> bool:
    """Reject WAF/CAPTCHA/JS-disabled challenge pages before they pollute evidence or passages."""
    blob = f"{title} {text[:1200]}".lower()
    return bool(any(m in blob for m in _BOT_WALL_MARKERS))


def _academic_query_variants(query: str) -> list[str]:
    """Generate progressively relaxed 2-4 term domain-specific academic queries (no generic modifier slicing)."""
    query = re.sub(r"\barmwrestling\b", "arm wrestling", query or "", flags=re.IGNORECASE)
    raw_toks = [
        t for t in re.findall(r"[A-Za-z0-9一-鿿Ѐ-ӿ-]{2,}", query or "")
        if t.lower() not in STOPWORDS and t.lower() not in {"2024", "2025", "2026"}
    ]
    # Drop generic modifiers and bare measurement units so sub-queries stay topically locked
    specific = [t for t in raw_toks if t.lower() not in _GENERIC_MODIFIERS and not _UNIT_TOKEN_RX.match(t)]
    toks = specific if len(specific) >= 2 else raw_toks
    variants: list[str] = []
    if len(toks) <= 4:
        variants.append(" ".join(toks) or query)
    else:
        variants.append(extract_anchor_terms(" ".join(toks), max_terms=4))
        variants.append(extract_anchor_terms(" ".join(toks), max_terms=3))
        variants.append(" ".join(toks[-3:]))
        variants.append(" ".join(toks[:3]))
    # Deduplicate preserving order
    out: list[str] = []
    seen_v: set[str] = set()
    for v in variants:
        v = v.strip()
        if v and v.lower() not in seen_v:
            seen_v.add(v.lower())
            out.append(v)
    return out or [query]


def _discover_openalex(query: str, limit: int = 8, *, language: str = "") -> list[dict[str, str]]:
    """OpenAlex (250M+ scholarly papers, 2025-2026 recency-first relevance ranked, $0 API)."""
    date_filter = "from_publication_date:2024-01-01" if is_date_sensitive(query) else ""
    filters = ",".join(f for f in (f"language:{language}" if language else "", date_filter) if f)
    filter_param = f"&filter={filters}" if filters else ""
    q_variants = _academic_query_variants(query)
    urls = [
        f"https://api.openalex.org/works?search={urllib.parse.quote(q_variants[0])}{filter_param}&per-page={limit}&sort=relevance_score:desc&mailto=research@omega.local",
    ]
    if len(q_variants) > 1:
        urls.append(
            f"https://api.openalex.org/works?search={urllib.parse.quote(q_variants[-1])}{filter_param}&per-page={limit}&sort=relevance_score:desc&mailto=research@omega.local"
        )
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for i, url in enumerate(urls):
        if i > 0:
            time.sleep(0.25)
        data = _http_get_json(url, timeout=6)
        if isinstance(data, dict) and data.get("results"):
            for w in data["results"]:
                wid = str(w.get("id") or "")
                if wid and wid not in seen_ids:
                    seen_ids.add(wid)
                    results.append(w)
            if len(results) >= 3:
                break
    if not results:
        return []
    out = []
    for w in results:
        if not isinstance(w, dict):
            continue
        doi = str(w.get("doi") or "")
        loc = (
            (w.get("primary_location") or {}).get("landing_page_url")
            or (f"https://doi.org/{doi}" if doi and not doi.startswith("http") else "")
            or w.get("id")
            or ""
        )
        if str(loc).startswith("http"):
            try:
                cites = int(w.get("cited_by_count") or 0)
            except (TypeError, ValueError):
                cites = 0
            abstract = _openalex_abstract(w)
            title = str(w.get("title") or "")
            out.append(
                {
                    "lane": "chinese" if language == "zh" else "academic",
                    "source": f"openalex_{'zh' if language == 'zh' else 'en'}(cites={cites})",
                    "url": str(loc),
                    "title": title[:180],
                    "snippet": (f"[cites={cites}|yr={w.get('publication_year', '')}] " + (abstract or title))[:460],
                    "published_at": str(w.get("publication_year") or ""),
                    "leverage_hint": min(10, 3 + cites // 500),
                }
            )
    return out


def _discover_openalex_zh(query: str, limit: int = 6) -> list[dict[str, str]]:
    """Peer-reviewed Chinese-language academic papers via OpenAlex (2024-2026, $0)."""
    res = _discover_openalex(query, limit=limit, language="zh")
    if res:
        return res
    zh_q = native_chinese_query(query, max_terms=3)
    return _discover_openalex(zh_q, limit=limit, language="zh") if zh_q and zh_q != query else []


def _discover_stackexchange(query: str, limit: int = 4) -> list[dict[str, str]]:
    """StackExchange API (StackOverflow high-vote technical answers)."""
    url = (
        f"https://api.stackexchange.com/2.3/search/advanced?order=desc&sort=votes"
        f"&q={urllib.parse.quote(query)}&site=stackoverflow&pagesize={limit}"
    )
    data = _http_get_json(url, timeout=8)
    if not isinstance(data, dict):
        return []
    out = []
    for it in data.get("items", []):
        u = str(it.get("link") or "")
        if u.startswith("http"):
            out.append(
                {
                    "lane": "practitioner",
                    "source": f"stackoverflow(score={it.get('score', 0)})",
                    "url": u,
                    "title": str(it.get("title") or "")[:180],
                }
            )
    return out


def _discover_europe_pmc(query: str, limit: int = 8) -> list[dict[str, str]]:
    """Europe PMC / PubMed free JSON API (biomedical, strength, nutrition, biomechanics)."""
    raw_results: list[dict[str, Any]] = []
    seen_pmids: set[str] = set()
    variants = _academic_query_variants(query)
    try_qs = [variants[0]]
    if len(variants) > 1:
        try_qs.append(variants[-1])
    sort_param = "&sort=P_PDATE_D%20desc" if is_date_sensitive(query) else ""
    for qv in try_qs:
        url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={urllib.parse.quote(qv)}&format=json&resultType=core&pageSize={limit}{sort_param}"
        data = _http_get_json(url, timeout=6)
        if isinstance(data, dict):
            for r in (data.get("resultList") or {}).get("result", []):
                pid = str(r.get("pmid") or r.get("pmcid") or r.get("doi") or "")
                if pid and pid not in seen_pmids:
                    seen_pmids.add(pid)
                    raw_results.append(r)
        if len(raw_results) >= limit:
            break
    if not raw_results:
        return []
    out = []
    for r in raw_results[:limit]:
        pmid = str(r.get("pmid") or "").strip()
        pmcid = str(r.get("pmcid") or "").strip()
        doi = str(r.get("doi") or "").strip()
        if pmid:
            u = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        elif pmcid:
            u = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
        elif doi:
            u = f"https://doi.org/{doi}"
        else:
            u = ""
        if u:
            out.append(
                {
                    "lane": "academic",
                    "source": f"pubmed_epmc(cites={r.get('citedByCount', 0)})",
                    "url": u,
                    "title": str(r.get("title") or "")[:180],
                    "snippet": str(r.get("abstractText") or r.get("title") or "")[:500],
                    "published_at": str(r.get("pubYear") or ""),
                }
            )
    return out


def _discover_ddg(query: str, limit: int = 4) -> list[dict[str, str]]:
    """DuckDuckGo Lite HTML via curl_cffi (chrome131) + Scrapling Selector.

    ``uddg=`` redirect URLs are unwrapped to the real target. The Instant
    Answer JSON API is kept strictly as fallback when Lite yields 0 hits.
    """
    try:
        _status, _html = _http_get_text(
            f"https://lite.duckduckgo.com/lite/?q={urllib.parse.quote(query)}",
            timeout=5,
        )
        hits = _parse_ddg_lite_html(_html, int(limit or 4))
    except Exception as _exc:
        _omega_swallow("research_ddg_lite", _exc, hot=True)
        hits = []
    if hits:
        return hits
    url = f"https://api.duckduckgo.com/?q={urllib.parse.quote(query)}&format=json&no_html=1&skip_disambig=1"
    data = _http_get_json(url, timeout=8)
    if not isinstance(data, dict):
        return []
    out = []
    abs_url = str(data.get("AbstractURL") or "").strip()
    if abs_url.startswith(("http://", "https://")):
        out.append(
            {
                "lane": "primary",
                "source": "ddg_instant",
                "url": abs_url,
                "title": str(data.get("Heading") or query)[:180],
                "snippet": str(data.get("AbstractText") or "")[:400],
            }
        )
    return out[:limit]


def _discover_arxiv(query: str, limit: int = 4) -> list[dict[str, str]]:
    # Domain-aware: arXiv is CS/math/physics. Skip sports/health queries (pure noise),
    # and constrain technical queries to CS categories so generic tokens don't
    # pull off-topic physics papers.
    _dom = _classify_query_domain(query)
    if _dom != "tech_code" and not re.search(
        r"\b(?:arxiv|theorem|proof|quantum|physics|cryptography|algorithm|storage|flash|database|sqlite|lmdb|wal|fsync|kernel|compiler|network|latency|benchmark|memory|cache|distributed)\b",
        query,
        re.IGNORECASE,
    ):
        return []
    _cats = "(cat:cs.AI OR cat:cs.CL OR cat:cs.SE OR cat:cs.LG OR cat:cs.CR OR cat:cs.RO OR cat:cs.DC OR cat:cs.MA OR cat:cs.DB OR cat:cs.OS OR cat:cs.PF OR cat:cs.AR OR cat:cs.NI OR cat:cs.PL)"
    _q_toks = [t for t in re.findall(r"[A-Za-z0-9_-]{2,}", query) if t.lower() not in {"the", "and", "for", "with", "from", "into", "that", "this", "what", "how", "why", "does", "are"}][:4]
    _term_expr = " AND ".join(f"all:{t}" for t in _q_toks) if _q_toks else f"all:{query}"
    _sq = f"{_cats} AND ({_term_expr})"
    url = (
        "https://export.arxiv.org/api/query?"
        f"search_query={urllib.parse.quote(_sq)}&max_results={limit}&sortBy=relevance&sortOrder=descending"
    )
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            xml_raw = r.read(131072)
        root = ET.fromstring(xml_raw)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        out = []
        for entry in root.findall("a:entry", ns):
            eid = (entry.findtext("a:id", "", ns) or "").strip()
            title = re.sub(r"\s+", " ", (entry.findtext("a:title", "", ns) or "")).strip()
            summary = re.sub(r"\s+", " ", (entry.findtext("a:summary", "", ns) or "")).strip()
            pub = (entry.findtext("a:published", "", ns) or "")[:20]
            if eid.startswith(("http://", "https://")):
                out.append(
                    {
                        "lane": "academic",
                        "source": "arxiv",
                        "url": eid,
                        "title": title[:180],
                        "snippet": summary[:500],
                        "published_at": pub,
                    }
                )
        return out
    except Exception as _exc:
        _omega_swallow("research_lane", _exc, hot=True)
        return []


def _discover_google_news(query: str, *, zh: bool = False, limit: int = 5) -> list[dict[str, str]]:
    """Google News RSS index (EN or ZH-CN) — zero-cost Google-indexed discovery."""
    if zh:
        q_text = native_chinese_query(query, max_terms=3)
        params = f"q={urllib.parse.quote(q_text)}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
        hits = _rss_hits(f"https://news.google.com/rss/search?{params}", limit, source="google_news_zh", lane="multilingual", timeout=7)
        if hits:
            return hits
        # Tighter 2-term native Hanzi retry prevents strict-AND starvation on multi-concept queries
        q2 = native_chinese_query(query, max_terms=2)
        if q2 and q2 != q_text:
            params2 = f"q={urllib.parse.quote(q2)}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
            return _rss_hits(f"https://news.google.com/rss/search?{params2}", limit, source="google_news_zh", lane="multilingual", timeout=7)
        return []
    params = f"q={urllib.parse.quote(query)}&hl=en-US&gl=US&ceid=US:en"
    return _rss_hits(f"https://news.google.com/rss/search?{params}", limit, source="google_news_en", lane="practitioner", timeout=7)


def _discover_v2ex_cn(query: str, limit: int = 4) -> list[dict[str, str]]:
    """V2EX full-archive search via SoV2EX JSON API (native Chinese query first); hot+latest fallback."""
    zh_q = native_chinese_query(query, max_terms=2)
    sov_url = f"https://www.sov2ex.com/api/search?q={urllib.parse.quote(zh_q)}&size={limit}"
    data = _http_get_json(sov_url, timeout=8, max_bytes=262144)
    if not (isinstance(data, dict) and data.get("hits")) and zh_q != query:
        data = _http_get_json(f"https://www.sov2ex.com/api/search?q={urllib.parse.quote(query)}&size={limit}", timeout=8, max_bytes=262144)
    sov_out: list[dict[str, str]] = []
    if isinstance(data, dict) and isinstance(data.get("hits"), list):
        for h in data["hits"][:limit]:
            if not isinstance(h, dict):
                continue
            src = h.get("_source")
            if not isinstance(src, dict):
                continue
            tid = str(src.get("id") or h.get("_id") or "").strip()
            if not tid:
                continue
            try:
                replies = int(src.get("replies") or 0)
            except (TypeError, ValueError):
                replies = 0
            content = re.sub(r"\s+", " ", str(src.get("content") or "")).strip()
            sov_out.append({
                "lane": "multilingual",
                "source": "sov2ex_cn",
                "url": f"https://www.v2ex.com/t/{tid}",
                "title": str(src.get("title") or "")[:180],
                "snippet": f"[V2EX replies={replies}] " + content[:320],
                "leverage_hint": min(10, 3 + replies // 10),
            })
    if sov_out:
        return sov_out
    items: list[dict[str, Any]] = []
    for ep in ("https://www.v2ex.com/api/topics/hot.json", "https://www.v2ex.com/api/topics/latest.json"):
        d = _http_get_json(ep, timeout=6)
        if isinstance(d, list):
            items.extend(d)
    if not items:
        return []
    toks = {t.lower() for t in tokenize_multilingual(query + " " + expand_chinese_query(query), min_latin=2, min_cjk=2, max_tokens=20)}
    seen_ids: set[Any] = set()
    scored = []
    for it in items:
        tid = it.get("id")
        if tid in seen_ids:
            continue
        seen_ids.add(tid)
        title = str(it.get("title") or "")
        content = str(it.get("content") or "")[:300]
        blob = (title + " " + content).lower()
        hits = sum(1 for t in toks if t in blob)
        if hits > 0:
            scored.append((hits, int(it.get("replies") or 0), it))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = []
    for _, replies, it in scored[:limit]:
        u = str(it.get("url") or "")
        if u.startswith(("http://", "https://")):
            out.append({
                "lane": "multilingual",
                "source": "v2ex_cn",
                "url": u,
                "title": str(it.get("title") or "")[:180],
                "snippet": f"[V2EX replies={replies}] " + str(it.get("content") or "")[:320],
                "leverage_hint": min(10, 3 + replies // 10),
            })
    return out


_DDG_PACER_LOCK = threading.Lock()
_DDG_LAST_TS = 0.0


def _local_endpoint_reachable(base: str, timeout: float = 0.08) -> bool:
    """Short-circuit unreachable localhost endpoints so optional local engines don't spam error logs."""
    try:
        parsed = urllib.parse.urlparse(base)
        host = (parsed.hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return True
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        import socket as _sock
        with _sock.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _discover_rustxng(query: str, limit: int = 5) -> list[dict[str, str]]:
    """Query local/self-hosted RustXNG (`OMEGA_RUSTXNG_URL` or http://127.0.0.1:29483) via JSON."""
    base = (os.environ.get("OMEGA_RUSTXNG_URL") or "http://127.0.0.1:29483").strip().rstrip("/")
    if not base or not _local_endpoint_reachable(base):
        return []
    site_m = re.search(r"\bsite:([a-zA-Z0-9.-]+)", query)
    site_filter = site_m.group(1).lower() if site_m else ""
    url = f"{base}/search?" + urllib.parse.urlencode({"q": query, "format": "json", "max_results": str(max(1, limit))})
    data = _http_get_json(url, timeout=4)
    if not isinstance(data, dict):
        return []
    out: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for it in data.get("results") or []:
        u = str(it.get("url") or "")
        if not u.startswith(("http://", "https://")) or ":///" in u or u in seen_u:
            continue
        if site_filter and site_filter not in u.lower():
            continue
        seen_u.add(u)
        out.append(
            {
                "lane": "web",
                "source": f"rustxng({it.get('engine', 'meta')})",
                "url": u,
                "title": str(it.get("title") or u)[:180],
                "snippet": str(it.get("content") or "")[:500],
                "published_at": str(it.get("publishedDate") or "")[:20],
            }
        )
        if len(out) >= limit:
            break
    return out


def _discover_searxng(query: str, limit: int = 5) -> list[dict[str, str]]:
    """Query local/self-hosted SearXNG (`OMEGA_SEARXNG_URL` or http://127.0.0.1:8888) via JSON."""
    base = (os.environ.get("OMEGA_SEARXNG_URL") or "http://127.0.0.1:8888").strip().rstrip("/")
    if not base or not _local_endpoint_reachable(base):
        return []
    site_m = re.search(r"\bsite:([a-zA-Z0-9.-]+)", query)
    site_filter = site_m.group(1).lower() if site_m else ""
    url = f"{base}/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
    data = _http_get_json(url, timeout=4)
    if not isinstance(data, dict):
        return []
    out: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for it in data.get("results") or []:
        u = str(it.get("url") or "")
        if not u.startswith(("http://", "https://")) or ":///" in u or u in seen_u:
            continue
        if site_filter and site_filter not in u.lower():
            continue
        seen_u.add(u)
        out.append(
            {
                "lane": "web",
                "source": f"searxng({it.get('engine', 'meta')})",
                "url": u,
                "title": str(it.get("title") or u)[:180],
                "snippet": str(it.get("content") or "")[:500],
                "published_at": str(it.get("publishedDate") or "")[:20],
            }
        )
        if len(out) >= limit:
            break
    return out

def _discover_tavily_free(query: str, limit: int = 5) -> list[dict[str, str]]:
    """Optional $0/mo card-free Tavily API (`TAVILY_API_KEY`, 1,000 credits/mo)."""
    key = (os.environ.get("TAVILY_API_KEY") or "").strip()
    if not key:
        return []
    try:
        body = fast_json.dumps({"api_key": key, "query": query, "max_results": limit, "search_depth": "basic"}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.tavily.com/search",
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = fast_json.loads(resp.read().decode("utf-8", errors="ignore"))
        out: list[dict[str, str]] = []
        for it in (data.get("results") or [])[:limit]:
            u = str(it.get("url") or "")
            if u.startswith("http"):
                out.append(
                    {
                        "lane": "web",
                        "source": "tavily_free",
                        "url": u,
                        "title": str(it.get("title") or u)[:180],
                        "snippet": str(it.get("content") or "")[:500],
                        "published_at": "",
                    }
                )
        return out
    except Exception:
        return []


def _discover_gov_uk(query: str, limit: int = 8) -> list[dict[str, str]]:
    """Official GOV.UK Search API (free, no key, primary UK statutory/caseworker guidance)."""
    import urllib.parse as _up
    import urllib.request as _ur
    hits: list[dict[str, str]] = []
    seen: set[str] = set()
    q_clean = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q_clean:
        return hits
    queries_to_try = [q_clean]
    if len(q_clean.split()) > 6:
        short_q = extract_anchor_terms(q_clean, max_terms=5)
        if short_q and short_q.lower() != q_clean.lower():
            queries_to_try.append(short_q)
    for q_try in queries_to_try:
        try:
            url = f"https://www.gov.uk/api/search.json?q={_up.quote(q_try)}&count={max(1, min(int(limit), 15))}"
            req = _ur.Request(url, headers={"User-Agent": "OmegaResearch/1.0"})
            with _ur.urlopen(req, timeout=8) as resp:
                data = fast_json.loads(resp.read().decode("utf-8", "replace"))
            for it in (data.get("results") or []) if isinstance(data, dict) else []:
                link = str(it.get("link") or "").strip()
                if not link:
                    continue
                full_url = link if link.startswith("http") else f"https://www.gov.uk{link}"
                if full_url in seen:
                    continue
                seen.add(full_url)
                hits.append({
                    "title": str(it.get("title") or full_url)[:180],
                    "url": full_url,
                    "source": "gov_uk",
                    "lane": "primary",
                    "snippet": str(it.get("description") or "")[:320],
                })
                if len(hits) >= limit:
                    break
        except Exception as _exc:
            _omega_swallow("research_gov_uk", _exc)
        if len(hits) >= 3:
            break
    return hits


def _discover_web_index(query: str, limit: int = 5) -> list[dict[str, str]]:
    """Unified $0 web search: Local RustXNG -> Local SearXNG -> Tavily free key -> DDG Lite."""
    global _DDG_LAST_TS
    hits = _discover_rustxng(query, limit=limit)
    if len(hits) >= limit:
        return hits
    sx_hits = _discover_searxng(query, limit=limit)
    if sx_hits:
        seen = {h["url"] for h in hits}
        for h in sx_hits:
            if h["url"] not in seen:
                hits.append(h)
                seen.add(h["url"])
                if len(hits) >= limit:
                    break
    if hits:
        return hits
    hits = _discover_tavily_free(query, limit=limit)
    if hits:
        return hits
    with _DDG_PACER_LOCK:
        wait = 0.45 - (time.monotonic() - _DDG_LAST_TS)
        if wait > 0:
            time.sleep(wait)
        _DDG_LAST_TS = time.monotonic()
    return _discover_ddg(query, limit=limit)


def _discover_cn_forums_search(query: str, limit: int = 5) -> list[dict[str, str]]:
    """Public search-index discovery across CoolApk, Zhihu & Baidu Tieba ($0.00, no login/CAPTCHA bypass)."""
    cn_q = native_chinese_query(query, max_terms=3) or query
    q_short = " ".join(cn_q.split()[:3])
    out: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for tag, site in (("cn_coolapk", "coolapk.com"), ("cn_zhihu", "zhihu.com"), ("cn_tieba", "tieba.baidu.com")):
        hits = _discover_web_index(f"site:{site} {q_short}", limit=6)
        for h in hits:
            u = str(h.get("url") or "")
            if u and u not in seen_u:
                seen_u.add(u)
                item = dict(h)
                item["lane"] = "chinese"
                item["source"] = tag
                out.append(item)
                if len(out) >= limit:
                    return out
    return out


def _discover_ru_forums_search(query: str, limit: int = 5) -> list[dict[str, str]]:
    """Public search-index discovery across Russian practitioner hubs: 4PDA, Habr, iXBT ($0.00)."""
    ru_q = expand_russian_query(query) or native_russian_query(query, max_terms=3)
    q_short = " ".join(ru_q.split()[:4])
    out: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for tag, site in (("ru_4pda", "4pda.to"), ("ru_habr_idx", "habr.com"), ("ru_ixbt", "ixbt.com")):
        hits = _discover_web_index(f"site:{site} {q_short}", limit=4)
        for h in hits:
            u = str(h.get("url") or "")
            if u and u not in seen_u:
                seen_u.add(u)
                item = dict(h)
                item["lane"] = "multilingual"
                item["source"] = tag
                out.append(item)
                if len(out) >= limit:
                    return out
    return out


def _discover_bilibili_cn(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Public search-index discovery for Bilibili technical & training videos ($0.00)."""
    cn_q = native_chinese_query(query, max_terms=3) or query
    q_short = " ".join(cn_q.split()[:3])
    out: list[dict[str, str]] = []
    for h in _discover_web_index(f"site:bilibili.com {q_short}", limit=limit):
        item = dict(h)
        item["lane"] = "chinese"
        item["source"] = "bilibili_cn"
        out.append(item)
    return out[:limit]


def _discover_cnblogs_cn(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Public search-index discovery for CNBlogs Chinese engineering articles ($0.00)."""
    cn_q = native_chinese_query(query, max_terms=3) or query
    q_short = " ".join(cn_q.split()[:3])
    out: list[dict[str, str]] = []
    for h in _discover_web_index(f"site:cnblogs.com {q_short}", limit=limit):
        item = dict(h)
        item["lane"] = "chinese"
        item["source"] = "cnblogs_cn"
        out.append(item)
    return out[:limit]


def _discover_juejin_cn(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Juejin (掘金) Chinese deep engineering articles API (id_type=0 full search)."""
    q_zh = native_chinese_query(query, max_terms=2)
    data = _http_post_json(
        "https://api.juejin.cn/search_api/v1/search",
        {"key_word": q_zh[:60], "id_type": 0, "cursor": "0", "limit": limit, "search_type": 0},
        timeout=7,
    )
    if not (isinstance(data, dict) and (data.get("data") or [])):
        q_alt = expand_chinese_query(query)
        if q_alt and q_alt != q_zh:
            data = _http_post_json(
                "https://api.juejin.cn/search_api/v1/search",
                {"key_word": q_alt[:60], "id_type": 0, "cursor": "0", "limit": limit, "search_type": 0},
                timeout=7,
            )
    if not isinstance(data, dict):
        return []
    out: list[dict[str, str]] = []
    for it in (data.get("data") or [])[:limit]:
        if not isinstance(it, dict):
            continue
        rm = it.get("result_model") or {}
        info = rm.get("article_info") or {} if isinstance(rm, dict) else {}
        if not isinstance(info, dict):
            continue
        aid = str(info.get("article_id") or "")
        title = re.sub(r"<[^>]+>", "", str(info.get("title") or "")).strip()
        brief = re.sub(r"<[^>]+>", "", str(info.get("brief_content") or "")).strip()
        try:
            diggs = int(info.get("digg_count") or 0)
        except (TypeError, ValueError):
            diggs = 0
        if aid:
            out.append({
                "lane": "multilingual",
                "source": "juejin_cn",
                "url": f"https://juejin.cn/post/{aid}",
                "title": title[:180],
                "snippet": brief[:360],
                "leverage_hint": min(10, 4 + diggs // 25),
            })
    return out


def _discover_bing_news_zh(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Bing News Chinese RSS; Juejin CN search, then Google News ZH, on non-RSS.

    Live Bing ZH frequently degrades to an HTML interstitial (no ``<item>``);
    that must never blind the lane, so any empty/invalid Bing response falls
    through to Juejin (``api.juejin.cn/search_api/v1/search``, id_type=0) and
    then Google News ZH RSS.
    """
    q_zh = native_chinese_query(query)
    url = f"https://www.bing.com/news/search?q={urllib.parse.quote(q_zh)}&format=rss&mkt=zh-CN"
    hits = _rss_hits(url, limit, source="bing_news_zh", lane="multilingual", timeout=7)
    if hits:
        return hits
    juejin = _discover_juejin_cn(query, limit=limit)
    if juejin:
        return juejin[:limit]
    return _discover_google_news(query, zh=True, limit=limit)[:limit]


def _discover_huggingface_papers(query: str, limit: int = 4) -> list[dict[str, str]]:
    """HuggingFace Papers search API (limit= keeps the payload under the read cap)."""
    lim = max(1, int(limit))
    url = f"https://huggingface.co/api/papers/search?q={urllib.parse.quote(query)}&limit={lim}"
    data = _http_get_json(url, timeout=7, max_bytes=1048576)
    if not isinstance(data, list) or not data:
        # Daily-papers fallback so a search-endpoint miss never blinds the lane.
        fb = f"https://huggingface.co/api/daily_papers?search={urllib.parse.quote(query)}&limit={lim}"
        data = _http_get_json(fb, timeout=7, max_bytes=1048576)
    if not isinstance(data, list):
        return []
    out = []
    for it in data[:limit]:
        if not isinstance(it, dict):
            continue
        p = it.get("paper") or it
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        title = str(p.get("title") or "")
        summary = str(p.get("summary") or p.get("ai_summary") or "")[:360]
        try:
            upvotes = int(p.get("upvotes") or 0)
        except (TypeError, ValueError):
            upvotes = 0
        if pid:
            out.append({
                "lane": "academic",
                "source": "huggingface_papers",
                "url": f"https://huggingface.co/papers/{pid}",
                "title": title[:180],
                "snippet": f"[HF upvotes={upvotes}] {summary}",
                "leverage_hint": min(10, 4 + upvotes // 15),
            })
    return out


def _discover_semantic_scholar(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Semantic Scholar Graph API; OpenAlex, then Crossref, on 429/error/empty.

    S2's unauthenticated search endpoint rate-limits hard (live HTTP 429);
    failing over seamlessly keeps the academic lane alive instead of empty.
    """
    url = (
        f"https://api.semanticscholar.org/graph/v1/paper/search"
        f"?query={urllib.parse.quote(query)}&year=2024-2026&limit={limit}&fields=title,url,citationCount,year,abstract"
    )
    data = _http_get_json(url, timeout=6)
    if not (isinstance(data, dict) and data.get("data")):
        url_all = (
            f"https://api.semanticscholar.org/graph/v1/paper/search"
            f"?query={urllib.parse.quote(query)}&limit={limit}&fields=title,url,citationCount,year,abstract"
        )
        data = _http_get_json(url_all, timeout=6)
    out: list[dict[str, str]] = []
    if isinstance(data, dict):
        for it in (data.get("data") or [])[:limit]:
            if not isinstance(it, dict):
                continue
            u = str(it.get("url") or "")
            try:
                cites = int(it.get("citationCount") or 0)
            except (TypeError, ValueError):
                cites = 0
            if u.startswith(("http://", "https://")):
                out.append({
                    "lane": "academic",
                    "source": "semantic_scholar",
                    "url": u,
                    "title": str(it.get("title") or "")[:180],
                    "snippet": f"[cites={cites}|yr={it.get('year','')}] " + str(it.get("abstract") or "")[:320],
                    "leverage_hint": min(10, 3 + cites // 50),
                })
    return out


def _discover_crossref(query: str, limit: int = 3) -> list[dict[str, str]]:
    """Crossref peer-reviewed DOI metadata."""
    if is_date_sensitive(query):
        url = f"https://api.crossref.org/works?query={urllib.parse.quote(query)}&filter=from-pub-date:2024-01-01&sort=relevance&rows={limit}"
        data = _http_get_json(url, timeout=6)
        if not (isinstance(data, dict) and ((data.get("message") or {}).get("items"))):
            data = _http_get_json(f"https://api.crossref.org/works?query={urllib.parse.quote(query)}&sort=relevance&rows={limit}", timeout=6)
    else:
        data = _http_get_json(f"https://api.crossref.org/works?query={urllib.parse.quote(query)}&sort=relevance&rows={limit}", timeout=6)
    if not isinstance(data, dict):
        return []
    out = []
    for it in ((data.get("message") or {}).get("items") or [])[:limit]:
        u = str(it.get("URL") or "")
        titles = it.get("title") or []
        title = str(titles[0]) if titles else ""
        cites = int(it.get("is-referenced-by-count") or 0)
        if u.startswith(("http://", "https://")):
            out.append({"lane": "academic", "source": "crossref", "url": u, "title": title[:180], "snippet": f"[DOI cites={cites}] {title[:260]}"})
    return out


def _reddit_item(d: Any, source: str) -> dict[str, str] | None:
    """Normalize any Reddit-ish post dict into the exact _discover_reddit_json item shape."""
    if not isinstance(d, dict):
        return None
    perm = str(d.get("permalink") or d.get("url") or d.get("link") or "")
    if perm.startswith("/"):
        perm = f"https://www.reddit.com{perm}"
    if not perm.startswith(("http://", "https://")):
        return None
    try:
        score = int(d.get("score") or d.get("upvotes") or 0)
    except (TypeError, ValueError):
        score = 0
    body = str(d.get("selftext") or d.get("snippet") or d.get("text") or d.get("body") or d.get("content") or "")
    sub = str(d.get("subreddit") or d.get("sub") or "")
    return {
        "lane": "hostile",
        "source": source,
        "url": perm,
        "title": str(d.get("title") or "")[:180],
        "snippet": f"[r/{sub} score={score}] " + body[:320],
        "leverage_hint": min(10, 3 + score // 30),
    }


def _discover_reddit_arctic(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Arctic Shift failover so Reddit JSON 429/empty never blinds research.

    Fan-out is capped at at most 2 targeted subreddits (with 0.8s spacing on
    the direct tier) so a research sweep stays ~2s instead of ~15s. Tier 1:
    lazy `omega_core.omni_fetch.search_reddit` WITHOUT a full-phrase queries
    filter (that starved recall); Tier 2: direct Arctic Shift recent posts
    per sub WITHOUT a title= param, relevance-ranked client-side.
    """
    _dom0 = _classify_query_domain(query)
    _ql = (query or "").lower()
    if _dom0 == "sports_health":
        _subs0 = ("armwrestling", "weightlifting")
    elif _dom0 == "finance_legal":
        _subs0 = ("UKPersonalFinance", "ukvisa")
    elif any(k in _ql for k in ("poco", "redmi", "k70", "hyperos", "vermeer", "xiaomi", "红米", "澎湃")):
        _subs0 = ("PocoPhones", "HyperOS") if "roblox" not in _ql else ("PocoPhones", "roblox")
    elif _dom0 == "gaming_perf":
        _subs0 = ("roblox", "AndroidGaming")
    elif _dom0 == "tech_code":
        _subs0 = ("LocalLLaMA", "programming")
    else:
        _subs0 = ("AskScience", "explainlikeimfive")
    _subs0 = _subs0[:2]
    toks = {t.lower() for t in tokenize_multilingual(query, min_latin=3, max_tokens=8) if t.lower() not in STOPWORDS}

    def _overlap(it: dict[str, str]) -> int:
        hay = (str(it.get("title") or "") + " " + str(it.get("snippet") or "")).lower()
        return sum(1 for t in toks if t in hay)

    # Tier 1 — omni_fetch.search_reddit (lazy, signature-flexible, <=2 subs)
    try:
        from omega_core import omni_fetch as _of

        _fn = getattr(_of, "search_reddit", None)
        if callable(_fn):
            res: Any = None
            try:
                import inspect

                _params = inspect.signature(_fn).parameters
                _kw: dict[str, Any] = {}
                for _alias in ("query", "q", "topic"):
                    if _alias in _params:
                        _kw[_alias] = query
                        break
                # No queries=[full phrase] filter: omni_fetch substring-matches
                # it and starves recall; rank client-side by token overlap below.
                if "subreddits" in _params:
                    _kw["subreddits"] = list(_subs0[:2])
                elif "subs" in _params:
                    _kw["subs"] = list(_subs0[:2])
                if "days" in _params:
                    _kw["days"] = 7
                for _alias in ("limit", "max_items", "max", "count", "n"):
                    if _alias in _params:
                        _kw[_alias] = limit if _alias == "limit" else max(int(limit) * 5, 10)
                        break
                if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _params.values()):
                    _kw.setdefault("query", query)
                    _kw.setdefault("limit", limit)
                    _kw.setdefault("subreddits", list(_subs0[:2]))
                res = _fn(**_kw) if _kw else _fn(query)
            except (TypeError, ValueError):
                res = _fn(query)
            if isinstance(res, dict):
                for _k in ("items", "posts", "results", "data", "hits"):
                    if isinstance(res.get(_k), list):
                        res = res[_k]
                        break
            if isinstance(res, list):
                out1 = [it for it in (_reddit_item(r, "reddit_arctic") for r in res) if it]
                if out1:
                    out1.sort(key=_overlap, reverse=True)
                    return out1[:limit]
    except Exception as _exc:
        _omega_swallow('research_reddit_arctic', _exc)
    # Tier 2 — direct Arctic Shift recent posts (no title= param), <=2 subs, 0.8s spacing
    subs = _subs0[:2]
    scored: list[tuple[int, int, dict[str, str]]] = []
    _seen_urls: set[str] = set()
    for _idx, sub in enumerate(subs):
        if _idx:
            time.sleep(0.8)
        data = _http_get_json(
            f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={urllib.parse.quote(sub)}&limit=25&sort=desc",
            timeout=7,
        )
        posts = data.get("data") if isinstance(data, dict) else data if isinstance(data, list) else []
        if not isinstance(posts, list):
            continue
        for p in posts:
            it = _reddit_item(p, "reddit_arctic")
            if not it or it["url"] in _seen_urls:
                continue
            _seen_urls.add(it["url"])
            hay = (it["title"] + " " + it["snippet"]).lower()
            overlap = sum(1 for t in toks if t in hay)
            try:
                sc = int((p.get("score") if isinstance(p, dict) else 0) or 0)
            except (TypeError, ValueError):
                sc = 0
            scored.append((overlap, sc, it))
    if not scored:
        return []
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [it for _, _, it in scored[:limit]]


def _discover_reddit_json(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Reddit JSON search — candid real-world practitioner failures & benchmarks.

    On empty/429/error (Reddit JSON is routinely rate-limited), automatically
    fall back to Arctic Shift via `_discover_reddit_arctic` so research NEVER
    goes blind on Reddit 429s. Signature & return item shape unchanged.
    """
    arctic_hits = _discover_reddit_arctic(query, limit=limit)
    if arctic_hits:
        return arctic_hits
    url = f"https://www.reddit.com/search.json?q={urllib.parse.quote(query)}&sort=relevance&limit={limit}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=7) as r:
            data = fast_json.loads(r.read(131072).decode("utf-8", "replace"))
    except Exception as _exc:
        _omega_swallow("research_reddit_json", _exc, hot=True)
        return []
    if not isinstance(data, dict):
        return _discover_reddit_arctic(query, limit=limit)
    out = []
    for ch in ((data.get("data") or {}).get("children") or [])[:limit]:
        d = ch.get("data") or {}
        perm = str(d.get("permalink") or "")
        score = int(d.get("score") or 0)
        if perm:
            out.append({
                "lane": "hostile",
                "source": "reddit_json",
                "url": f"https://www.reddit.com{perm}",
                "title": str(d.get("title") or "")[:180],
                "snippet": f"[r/{d.get('subreddit','')} score={score}] " + str(d.get("selftext") or "")[:320],
                "leverage_hint": min(10, 3 + score // 30),
            })
    return out or _discover_reddit_arctic(query, limit=limit)


def _discover_gitlab_repos(query: str, limit: int = 3) -> list[dict[str, str]]:
    """GitLab public projects API — primary code outside GitHub."""
    url = f"https://gitlab.com/api/v4/projects?search={urllib.parse.quote(query)}&order_by=star_count&sort=desc&per_page={limit}"
    data = _http_get_json(url, timeout=7)
    if not isinstance(data, list):
        return []
    out = []
    for it in data[:limit]:
        u = str(it.get("web_url") or "")
        stars = int(it.get("star_count") or 0)
        if u.startswith(("http://", "https://")):
            out.append({"lane": "primary", "source": "gitlab_repos", "url": u, "title": str(it.get("name_with_namespace") or "")[:180], "snippet": f"[stars={stars}] " + str(it.get("description") or "")[:300]})
    return out


def _discover_wikipedia(query: str, limit: int = 2) -> list[dict[str, str]]:
    """Wikipedia OpenSearch API (Wikimedia-compliant descriptive User-Agent)."""
    _wiki_ua = "OMEGA-Research/15.0 (+https://github.com/giorgibwork/Absolute-max; contact: research@local)"
    _terms: list[str] = []
    for _t in (query, extract_anchor_terms(query, max_terms=1)):
        if _t and _t not in _terms:
            _terms.append(_t)
    for _q in _terms:
        url = f"https://en.wikipedia.org/w/api.php?action=opensearch&search={urllib.parse.quote(_q)}&limit={limit}&format=json"
        try:
            data = _http_get_json(url, timeout=6, ua=_wiki_ua)
        except TypeError as _exc:
            _omega_swallow("research_wikipedia", _exc, hot=True)
            data = _http_get_json(url, timeout=6)
        if not isinstance(data, list) or len(data) < 4:
            continue
        out = []
        for title, desc, link in zip(data[1], data[2], data[3]):
            if str(link).startswith(("http://", "https://")):
                out.append({"lane": "academic", "source": "wikipedia", "url": str(link), "title": str(title)[:180], "snippet": str(desc)[:300]})
        if out:
            return out
    return []


def _discover_dev_to(query: str, limit: int = 3) -> list[dict[str, str]]:
    """Dev.to practitioner articles."""
    tag = re.sub(r"[^a-z0-9]", "", extract_anchor_terms(query, max_terms=1).lower())
    if not tag:
        return []
    data = _http_get_json(f"https://dev.to/api/articles?tag={urllib.parse.quote(tag)}&per_page={limit}", timeout=6)
    if not isinstance(data, list):
        return []
    out = []
    for it in data[:limit]:
        u = str(it.get("url") or "")
        if u.startswith(("http://", "https://")):
            out.append({"lane": "practitioner", "source": "dev_to", "url": u, "title": str(it.get("title") or "")[:180], "snippet": str(it.get("description") or "")[:300]})
    return out


def _discover_npm_registry(query: str, limit: int = 3) -> list[dict[str, str]]:
    """npm Registry search API."""
    data = _http_get_json(f"https://registry.npmjs.org/-/v1/search?text={urllib.parse.quote(query)}&size={limit}", timeout=6)
    if not isinstance(data, dict):
        return []
    out = []
    for obj in (data.get("objects") or [])[:limit]:
        pkg = obj.get("package") or {}
        u = str((pkg.get("links") or {}).get("npm") or "")
        if u.startswith(("http://", "https://")):
            out.append({"lane": "primary", "source": "npm_registry", "url": u, "title": str(pkg.get("name") or "")[:180], "snippet": str(pkg.get("description") or "")[:300]})
    return out


def _discover_crates_io(query: str, limit: int = 3) -> list[dict[str, str]]:
    """Rust crates.io API."""
    data = _http_get_json(f"https://crates.io/api/v1/crates?q={urllib.parse.quote(query)}&per_page={limit}", timeout=6)
    if not isinstance(data, dict):
        return []
    out = []
    for cr in (data.get("crates") or [])[:limit]:
        name = str(cr.get("id") or "")
        dl = int(cr.get("downloads") or 0)
        if name:
            out.append({"lane": "primary", "source": "crates_io", "url": f"https://crates.io/crates/{name}", "title": name[:180], "snippet": f"[downloads={dl}] " + str(cr.get("description") or "")[:300]})
    return out


def _discover_google_news_ru(query: str, limit: int = 5) -> list[dict[str, str]]:
    """Google News Russian RSS index — Russian engineering, sports science & research."""
    ru_q = native_russian_query(query)
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(ru_q)}&hl=ru&gl=RU&ceid=RU:ru"
    return _rss_hits(url, limit, source="google_news_ru", lane="multilingual", timeout=7)


def _discover_bing_news_ru(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Bing News Russian RSS; Habr RU search, then Google News RU, on non-RSS.

    Any response that is not valid XML with ``<item>`` elements (interstitial,
    consent wall, empty feed) falls through instead of blinding the lane.
    """
    ru_q = native_russian_query(query)
    url = f"https://www.bing.com/news/search?q={urllib.parse.quote(ru_q)}&format=rss&mkt=ru-RU"
    hits = _rss_hits(url, limit, source="bing_news_ru", lane="multilingual", timeout=7)
    if hits:
        return hits
    habr = _discover_habr_ru(query, limit=limit)
    if habr:
        return habr[:limit]
    return _discover_google_news_ru(query, limit=limit)[:limit]


def _discover_ru_wikipedia(query: str, limit: int = 3) -> list[dict[str, str]]:
    """Russian Wikipedia OpenSearch (Wikimedia-compliant descriptive User-Agent)."""
    _wiki_ua = "OMEGA-Research/15.0 (+https://github.com/giorgibwork/Absolute-max; contact: research@local)"
    _terms: list[str] = []
    for _t in (native_russian_query(query), extract_anchor_terms(query, max_terms=2)):
        if _t and _t not in _terms:
            _terms.append(_t)
    for _q in _terms:
        url = f"https://ru.wikipedia.org/w/api.php?action=opensearch&search={urllib.parse.quote(_q)}&limit={limit}&format=json"
        try:
            data = _http_get_json(url, timeout=6, ua=_wiki_ua)
        except TypeError as _exc:
            _omega_swallow("research_ru_wikipedia", _exc, hot=True)
            data = _http_get_json(url, timeout=6)
        if not isinstance(data, list) or len(data) < 4:
            continue
        out = []
        for title, desc, link in zip(data[1], data[2], data[3]):
            if str(link).startswith(("http://", "https://")):
                out.append({"lane": "multilingual", "source": "ru_wikipedia", "url": str(link), "title": str(title)[:180], "snippet": str(desc)[:320]})
        if out:
            return out
    return []


def _discover_cyberleninka_ru(query: str, limit: int = 4) -> list[dict[str, str]]:
    """CyberLeninka Russian open-access peer-reviewed academic journals (sports science, biomechanics, CS)."""
    ru_q = native_russian_query(query, max_terms=2)
    data = _http_post_json(
        "https://cyberleninka.ru/api/search",
        {"mode": "articles", "q": ru_q[:80], "size": limit, "from": 0},
        timeout=7,
    )
    if not isinstance(data, dict):
        return []
    try:
        out = []
        anchors = {
            t.lower()
            for t in tokenize_multilingual(query + " " + ru_q, min_latin=3, min_cjk=2, max_tokens=12)
            if t.lower() not in STOPWORDS
        } | _collect_high_spec_anchors(query)
        for art in (data.get("articles") or [])[:limit]:
            link = str(art.get("link") or "")
            if link and not link.startswith("http"):
                link = "https://cyberleninka.ru" + link
            name = re.sub(r"<[^>]+>", "", str(art.get("name") or "")).strip()
            ann = re.sub(r"<[^>]+>", "", str(art.get("annotation") or "")).strip()
            if link.startswith("https://"):
                hay = (name + " " + ann).lower()
                if anchors and not any(a in hay for a in anchors):
                    continue
                out.append({
                    "lane": "academic",
                    "source": "cyberleninka_ru",
                    "url": link,
                    "title": name[:180],
                    "snippet": f"[RU paper {art.get('year','')}] {ann[:320]}",
                    "leverage_hint": 6,
                })
        return out
    except Exception as _exc:
        _omega_swallow("research_lane", _exc, hot=True)
        return []



# --- Anti-Shitty-Research Quality Layer (Domain Routing + Collision Blocker + Relevance Gate) ---
SLOP_DOMAINS = (
    "pinterest.", "facebook.", "instagram.", "tiktok.", "quora.",
    "brainly.", "chegg.", "coursehero.", "scribd.", "slideshare.",
    "w3schools.com", "geeksforgeeks.org",
    "gegnsgym.com", "news.google.com", "sohu.com", "medium.com", "t-nation.com",
)
SPORTS_RX = re.compile(r"\b(?:armwrestl\w*|pronation|supination|tendon\w*|forearm\w*|wrist\w*|hypertrophy|weightlift\w*|powerlift\w*|strength|biomechanic\w*|periodization|workout\w*|gym|muscle\w*|pectoralis|clavicular|sternal|deltoid\w*|bicep\w*|tricep\w*|bench\s*press|squat\w*|deadlift\w*|grip|emg|electromyograph\w*|barbell|dumbbell|pulley|fat\s*loss|diet|nutrition|recovery|athletic\w*|rehab\w*|mobility)\b", re.IGNORECASE)
TECH_RX = re.compile(r"\b(?:python|rust|c\+\+|sqlite|fts5|kernel|linux|android|hyperos|llm|agent|harness|kv\s*cache|rag|mcp|github|code|coding|compiler|scraper|scrapling|http|api|cli|database|benchmark|neural|transformer|docker|gpu)\b", re.IGNORECASE)
MED_COLLISION_RX = re.compile(r"\b(?:ischemia|cultivation|ginkgo|biloba|soil|patient|clinical\s+trial|chemotherapy|carcinoma|tumor|arterial\s+occlusive|arthroplasty|prosthesis|skin\s+graft|cross-finger\s+flap|zone\s+ii\s+flexor|tendon\s+repair|osteotomy|nonunion)\b", re.IGNORECASE)
NONTECH_CJK_COLLISION_RX = re.compile(r"(?:民族歌剧|洪流澎湃|音乐教育|美育路径|tibetan\s+buddhist|regalia|reportage|f\s*码出售|送几个红米|闲鱼发布了|大刀勿扰|二手交易|自降\s*\d+\s*出)", re.IGNORECASE)
ARM_CPU_COLLISION_RX = re.compile(r"(?:ARM体系结构|ARM64|ARMv[789]|Cortex-[AMR]|微处理器|嵌入式|单片机|assembly\s+arm|arm\s+processor|arm\s+architecture)", re.IGNORECASE)
LEGAL_TECH_COLLISION_RX = re.compile(r"(?:pip[\s\-\u2010-\u2015]?boy|pipecolic|performance\s+improvement\s+plan|photovoltaic|solar\s+power|modulenotfounderror|virtualenv|\bvenv\b|pyproject|pypi|fallout|steel\s+pipelines|readme\s+maintenance|renovate|habr\.com)", re.IGNORECASE)


FINANCE_LEGAL_RX = re.compile(
    r"\b(?:visa|immigration|uk\s+spouse|marriage|tax|grant|finance|financial|bank|invest\w*|trading|quant|polymarket|crypto|arbitrage|contract|legal|law|mortgage|startup|revenue|monetize|salary|budget|appendix\s+fm|adequate\s+maintenance|home\s+office|ukvi|dwp|universal\s+credit|income\s+support|fee\s+waiver|gov\.uk)\b",
    re.IGNORECASE,
)
GAMING_PERF_RX = re.compile(
    r"\b(?:roblox|tsb|strongest\s+battlegrounds|saitama|hitbox|frame\s*data|esports|combo\s+guide|m1\s+trade)\b",
    re.IGNORECASE,
)


def _classify_query_domain(query: str) -> str:
    is_sports = bool(SPORTS_RX.search(query))
    is_tech = bool(TECH_RX.search(query))
    is_fin = bool(FINANCE_LEGAL_RX.search(query))
    is_game = bool(GAMING_PERF_RX.search(query))
    if is_sports and not is_tech:
        return "sports_health"
    if is_fin and not is_tech:
        return "finance_legal"
    if is_game and not is_tech:
        return "gaming_perf"
    if is_tech and not is_sports:
        return "tech_code"
    return "general"


def _filter_relevant_hits(query: str, items: list[dict[str, str]], domain: str) -> list[dict[str, str]]:
    """Eliminate off-topic noise, SEO slop, and cross-domain collisions (e.g., ARM CPU on armwrestling, medical on CLI)."""
    # Only the ORIGINAL query defines topical anchors. Cross-lingual expansion words
    # ("AI", "agent", "优化") are deliberately broad discovery terms; using them as
    # relevance anchors let generic Chinese/Russian blog spam pass the filter.
    anchors = {
        t.lower()
        for t in tokenize_multilingual(query, min_latin=2, min_cjk=2, max_tokens=36)
        if t.lower() not in STOPWORDS and t.lower() not in {"оптимизация", "разбор", "практика", "优化", "实战", "踩坑"}
    }
    # Distinctive anchors: length >=3, or non-Latin script, or high-specificity CN/RU entity/mechanism aliases
    # (never broad generic terms like "AI"/"智能体"/"大模型"/"优化" so generic blog spam is still dropped!).
    strong_anchors = {
        a for a in anchors
        if (len(a) >= 3 or any(ord(ch) > 127 for ch in a))
        and a not in {"ai", "llm", "uk", "tsb", "cli", "api", "cpu", "gpu", "os", "thick", "thin", "flat", "wide", "narrow", "heavy", "light", "long", "short", "high", "low", "deep", "fast", "slow", "bar", "grip", "handle", "press", "curl"}
    } | _collect_high_spec_anchors(query)
    is_armwrestling = bool(re.search(r"\b(?:armwrestl|pronation|cupping|toproll|riser|backpressure|sidepressure)\b", query, re.IGNORECASE))
    query_is_med = bool(re.search(r"\b(?:disease|cancer|ischemia|patient|clinical|drug|surgery|hospital)\b", query, re.IGNORECASE))

    kept: list[dict[str, str]] = []
    for it in items:
        # User-supplied primary sources bypass topical filtering by design.
        if str(it.get("source") or "") == "user_explicit_primary":
            kept.append(it)
            continue
        url = str(it.get("url") or "").lower()
        title = str(it.get("title") or "")
        if domain == "finance_legal" and LEGAL_TECH_COLLISION_RX.search(f"{title} {it.get('snippet', '')} {url}"):
            continue
        snip = str(it.get("snippet") or "")
        blob = f"{title} {snip}"
        blob_low = blob.lower()

        # 1. Drop known SEO-slop & walled-garden junk domains
        if any(bad in url for bad in SLOP_DOMAINS):
            continue
        # 2. Block notorious cross-domain collisions
        if is_armwrestling and ARM_CPU_COLLISION_RX.search(blob):
            continue
        if not query_is_med and MED_COLLISION_RX.search(blob):
            continue
        if domain in ("tech_code", "gaming_perf", "general") and NONTECH_CJK_COLLISION_RX.search(blob):
            continue
        # 3. Require at least 1 strong topical anchor match in title or snippet (prevents random HN/Ginkgo/Netflix noise!)
        title_hits = sum(1 for a in strong_anchors if a in title.lower())
        snip_hits = sum(1 for a in strong_anchors if a in blob_low)
        if strong_anchors and title_hits == 0 and snip_hits < 2:
            continue
        it["relevance_hits"] = title_hits * 2 + snip_hits
        kept.append(it)
    return kept


_INDEX_PREC_CACHE: dict[str, float] | None = None
_INDEX_PREC_LOCK = threading.Lock()
_CORPUS_WRITE_LOCK = threading.Lock()


def _sqlite_exec_retry(con: Any, sql: str, params: tuple = (), attempts: int = 3) -> Any:
    """Execute SQLite write with bounded backoff on lock contention."""
    import sqlite3
    delays = (0.05, 0.15, 0.40)
    for i in range(attempts):
        try:
            return con.execute(sql, params)
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or i == attempts - 1:
                raise
            time.sleep(delays[min(i, len(delays) - 1)])


def _get_index_precision(src_name: str) -> float:
    global _INDEX_PREC_CACHE
    cache = _INDEX_PREC_CACHE
    if cache is None:
        with _INDEX_PREC_LOCK:
            cache = _INDEX_PREC_CACHE
            if cache is None:
                loaded: dict[str, float] = {}
                try:
                    import sqlite3
                    edb = get_paths().evolution_db
                    if os.path.isfile(edb):
                        con = sqlite3.connect(f"file:{edb}?mode=ro", uri=True, timeout=10.0)
                        try:
                            con.execute("PRAGMA busy_timeout=10000")
                            has_tbl = con.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='index_precision'"
                            ).fetchone()
                            if has_tbl:
                                for row in con.execute("SELECT source, precision FROM index_precision").fetchall():
                                    loaded[str(row[0])] = float(row[1])
                        finally:
                            con.close()
                except Exception as _exc:
                    _omega_swallow("research", _exc)
                _INDEX_PREC_CACHE = loaded
                cache = loaded
    base = str(src_name).split("(")[0]
    return cache.get(base, 0.85)


# Vision-aligned source tiers: real leverage, not wording.
# 0 = primary code / hostile failure evidence (highest), 1 = CN/RU deep ecosystems,
# 2 = academic/primary papers, 3 = general news/aggregators, 4 = slop/SEO (filtered earlier).
_VISION_TIER: dict[str, int] = {
    "user_explicit_primary": 0,
    "gov_uk": 0, "gov_uk_anchors": 0,
    "searxng": 1, "tavily_free": 1, "web_index": 1, "ddg_lite": 2,
    "github_repos_en": 0, "github_repo": 0, "github_issues": 0, "github_issue": 0,
    "hn_hostile_comments": 0, "hn_hostile_comment": 0,
    "github_repos_cn": 1, "gitee_cn": 1, "v2ex_cn": 1, "juejin_cn": 1,
    "habr_ru": 1, "google_news_ru": 1, "bing_news_ru": 1, "ru_wikipedia": 1,
    "cyberleninka_ru": 1, "google_news_zh": 1, "bing_news_zh": 1,
    "arxiv": 2, "openalex": 2, "semantic_scholar": 2, "crossref": 2,
    "huggingface_papers": 2, "europe_pmc": 2, "qiita_jp": 2, "geeknews_kr": 2,
    "hn_stories_pts5": 3, "hn_story": 3, "reddit_json": 3, "lobsters": 3,
    "stackoverflow": 3, "dev_to": 3, "wikipedia": 3, "npm_registry": 3,
    "crates_io": 3, "google_news_en": 3, "ddg_instant": 3,
}
_EFFECT_RX = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:x|×|%|ms|fps|hz|mb|gb|kb|w|h|kg|reps?|sets?|usd|gel|gbp|nodes?|threads?|qps|rps)\b"
    r"|\b(?:faster|slower|cheaper|fewer|reduced|increased|improved|cut|saved|throughput|latency|latencies|error rate)\b)",
    re.IGNORECASE,
)
_SLOP_RX = re.compile(
    r"(?:\b(?:best practices|top \d+|ultimate guide|2026 complete|you won.t believe|game changer|revolutionary|must.have|exposed|secret unveiled)\b|一键解锁|企业级！|闪亮登场|保姆级|全网最全|免费领取|震撼发布)",
    re.IGNORECASE,
)
_PRIMARY_DOMAINS = (
    "arxiv.org", "pubmed.ncbi.nlm.nih.gov", "europepmc.org", "doi.org",
    "openalex.org", "huggingface.co/papers", "github.com", "cyberleninka.ru",
    "semanticscholar.org", "gov.uk", "nih.gov",
)
_BLOG_SLOP_DOMAINS = (
    "medium.com", "towardsdatascience.com", "dev.to", "linkedin.com",
    "hackernoon.com", "forbes.com", "analyticsvidhya.com",
)


def _vision_tier(item: dict[str, Any]) -> int:
    src = str(item.get("source") or "").split("(")[0]
    lane = str(item.get("lane") or "")
    url = str(item.get("url") or "").lower()
    if str(item.get("source") or "") == "user_explicit_primary":
        return 0
    if lane == "hostile":
        return 0
    if ".gov.uk/" in url or ".gov/" in url or "citizensadvice.org.uk" in url or "legislation.gov.uk" in url:
        return 0
    return _VISION_TIER.get(src, 3)


def _score_leverage(item: dict[str, Any]) -> float:
    """Rank by real-world leverage: source tier + measured effect size + relevance.

    Vision rule from pinned constraints: primary code, CN/RU/hostile failure lanes,
    measured effect size. Never blog wording or vanity counts.
    """
    snip = f"{item.get('title', '')} {item.get('snippet', '')}"
    score = float(item.get("leverage_hint") or 0)
    score += min(12.0, float(item.get("relevance_hits") or 0) * 2.0)
    score += (4 - _vision_tier(item)) * 4.0
    if lane_of(item) == "hostile":
        score += 3.5
    n_effects = len(_EFFECT_RX.findall(snip))
    score += min(8.0, n_effects * 2.5)
    url_l = str(item.get("url") or "").lower()
    if any(dom in url_l for dom in _PRIMARY_DOMAINS):
        score += 4.0
    elif any(dom in url_l for dom in _BLOG_SLOP_DOMAINS):
        score -= 5.0
    pub_s = str(item.get("published_at") or "") + " " + snip
    if "2026" in pub_s:
        score += 4.5
    elif "2025" in pub_s:
        score += 3.0
    elif "2024" in pub_s:
        score += 1.0
    if _SLOP_RX.search(snip) or "amazon associate" in snip.lower() or " - sohu" in snip.lower():
        score -= 12.0
    return score * (0.4 + 0.6 * _get_index_precision(str(item.get("source") or "")))


def lane_of(item: dict[str, Any]) -> str:
    return str(item.get("lane") or "")


_LAST_DISCOVERY_TELEMETRY: dict[str, Any] = {}


def live_discover_multi_index(
    query: str,
    *,
    date_sensitive: bool,
    deep_indexes: bool = True,
    budget_s: float = 10.0,
) -> tuple[list[dict[str, str]], list[str]]:
    """Run parallel high-signal 33-index discovery (Chinese + Russian + Google + Hostile + Academic + Primary)."""
    en_q = extract_english_query(query, max_terms=4)
    anchor_q = extract_english_query(query, max_terms=3)
    anchor_2 = anchor_q
    domain = _classify_query_domain(query)

    # Domain-aware index selection (never run npm/crates/juejin-IT on sports, never run europe_pmc medical on pure coding!)
    tasks: list[tuple[str, Any, tuple]] = [
        ("web_index_full", _discover_web_index, (en_q, 8)),
        ("web_index_anchors", _discover_web_index, (anchor_q, 6)),
        ("google_news_zh", lambda q: _discover_google_news(q, zh=True, limit=5), (query,)),
        ("bing_news_zh", _discover_bing_news_zh, (query, 4)),
        ("google_news_ru", _discover_google_news_ru, (query, 5)),
        ("bing_news_ru", _discover_bing_news_ru, (query, 4)),
        ("cyberleninka_ru", _discover_cyberleninka_ru, (query, 5)),
        ("ru_wikipedia", _discover_ru_wikipedia, (query, 3)),
        ("google_news_en", lambda q: _discover_google_news(q, zh=False, limit=5), (anchor_q,)),
        ("reddit_json", _discover_reddit_json, (anchor_q, 5)),
        ("openalex", _discover_openalex, (en_q, 8)),
        ("openalex_zh", _discover_openalex_zh, (query, 6)),
        ("semantic_scholar", _discover_semantic_scholar, (en_q, 6)),
        ("crossref", _discover_crossref, (anchor_q, 4)),
        ("wikipedia", _discover_wikipedia, (anchor_q, 2)),
    ]
    if re.search(r"\b(?:uk|britain|british|england|gov\.uk|ukvi|home\s+office|appendix\s+fm|dwp|nhs|hmrc|universal\s+credit|income\s+support|pip)\b", query, re.IGNORECASE):
        tasks += [
            ("gov_uk", _discover_gov_uk, (query, 8)),
            ("gov_uk_anchors", _discover_gov_uk, (anchor_q, 6)),
        ]
    if domain not in ("sports_health", "finance_legal"):
        tasks += [
            ("github_repos_cn", lambda q: _discover_github_repos(q, chinese=True, limit=4), (query,)),
            ("gitee_cn", _discover_gitee_cn, (query, 4)),
            ("v2ex_cn", _discover_v2ex_cn, (query, 4)),
            ("juejin_cn", _discover_juejin_cn, (query, 4)),
            ("cn_forums", _discover_cn_forums_search, (query, 5)),
            ("ru_forums", _discover_ru_forums_search, (query, 5)),
            ("bilibili_cn", _discover_bilibili_cn, (query, 4)),
            ("cnblogs_cn", _discover_cnblogs_cn, (query, 4)),
            ("habr_ru", _discover_habr_ru, (query, 4)),
            ("hn_hostile_comments", lambda q: _discover_hn_comments(q, limit=5, hostile=True), (anchor_2,)),
            ("github_issues", _discover_github_issues, (anchor_2, 4)),
            ("github_repos_en", _discover_github_repos, (anchor_q,)),
            ("arxiv", _discover_arxiv, (anchor_q, 4)),
            ("huggingface_papers", _discover_huggingface_papers, (anchor_2, 4)),
            ("hn_stories_pts5", _discover_hn_stories, (anchor_2, date_sensitive, 5)),
            ("qiita_jp", _discover_qiita_jp, (query, 4)),
            ("lobsters", _discover_lobsters, (en_q, 4)),
        ]
    if domain in ("sports_health", "general"):
        tasks += [("europe_pmc", _discover_europe_pmc, (query, 8))]
    if deep_indexes and domain not in ("sports_health", "finance_legal"):
        tasks += [
            ("geeknews_kr", _discover_geeknews_kr, (query, 4)),
            ("stackoverflow", _discover_stackexchange, (anchor_q, 4)),
            ("gitlab_repos", _discover_gitlab_repos, (anchor_2, 3)),
            ("dev_to", _discover_dev_to, (anchor_2, 3)),
            ("npm_registry", _discover_npm_registry, (anchor_2, 3)),
            ("crates_io", _discover_crates_io, (anchor_2, 3)),
            ("ddg_instant", _discover_ddg, (anchor_q, 2)),
        ]
    elif deep_indexes:
        tasks += [("ddg_instant", _discover_ddg, (anchor_q, 2))]

    discovered: list[dict[str, str]] = []
    indexes_used: list[str] = []
    lane_errors: dict[str, str] = {}
    lane_empty: list[str] = []
    # Daemon-thread fan-out: slow external APIs can NEVER block Python process exit.
    import queue as _q
    import threading as _th
    out_q: _q.Queue[tuple[str, list[dict[str, str]] | None, str]] = _q.Queue()

    def _worker(_name: str, _fn: Any, _args: tuple) -> None:
        try:
            _res = _fn(*_args)
            out_q.put((_name, _res if isinstance(_res, list) else None, ""))
        except Exception as _exc:
            _omega_swallow("research", _exc)
            out_q.put((_name, None, f"{type(_exc).__name__}: {str(_exc)[:80]}"))

    for name, fn, args in tasks:
        t = _th.Thread(target=_worker, args=(name, fn, args), daemon=True)
        t.start()

    deadline = time.monotonic() + max(2.0, float(budget_s))
    received = 0
    total_tasks = len(tasks)
    completed_names: set[str] = set()
    while received < total_tasks:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        try:
            name, res, err = out_q.get(timeout=min(0.5, rem))
            received += 1
            completed_names.add(name)
            if err:
                lane_errors[name] = err
            elif res:
                indexes_used.append(name)
                discovered.extend(res)
            else:
                lane_empty.append(name)
        except _q.Empty:
            continue
    timed_out_lanes = [n for n, _, _ in tasks if n not in completed_names]
    _LAST_DISCOVERY_TELEMETRY.clear()
    _LAST_DISCOVERY_TELEMETRY.update({
        "launched": total_tasks,
        "ok": len(indexes_used),
        "empty": len(lane_empty),
        "errors": len(lane_errors),
        "timed_out": len(timed_out_lanes),
        "failed_lanes": dict(list(lane_errors.items())[:10]),
        "timed_out_lanes": timed_out_lanes[:10],
    })
    # Strict Anti-Noise Relevance Filter: drop off-topic hits, SEO slop, and cross-domain collisions
    filtered = _filter_relevant_hits(query, discovered, domain)
    if filtered:
        discovered = filtered
        indexes_used = sorted({str(d.get("source") or "") for d in discovered if d.get("source")})
    else:
        # Universal fail-closed guard across ALL domains: never leak slop or medical collision hits
        query_is_med = bool(re.search(r"\b(?:disease|cancer|ischemia|patient|clinical|drug|surgery|hospital)\b", query, re.IGNORECASE))
        discovered = [
            d for d in discovered
            if not any(bad in str(d.get("url") or "").lower() for bad in SLOP_DOMAINS)
            and (query_is_med or not MED_COLLISION_RX.search(f"{d.get('title','')} {d.get('snippet','')}"))
        ]
        indexes_used = sorted({str(d.get("source") or "") for d in discovered if d.get("source")})
    # EMNLP 2026 Stage-Aware Decomposition + Precision-Weighted Multi-Index RRF + SAGE BM25 IDF
    from .research_pro import rrf_stage_aware_rerank
    discovered = rrf_stage_aware_rerank(
        query,
        discovered,
        source_precision_fn=_get_index_precision,
        leverage_fn=_score_leverage,
    )
    return discovered, sorted(indexes_used)


def _promote_explicit_urls(urls: list[str] | None, discovered: list[dict[str, str]], indexes: list[str]) -> None:
    """Explicit --url sources are first-class results: top_hits, RRF and evidence."""
    already = {str(d.get("url") or "").strip().rstrip("/") for d in discovered}
    for raw in (urls or []):
        u = str(raw or "").strip()
        cu = u.rstrip("/")
        if not u or cu in already:
            continue
        already.add(cu)
        try:
            host = urllib.parse.urlparse(u).netloc or ""
        except Exception as _exc:
            _omega_swallow("research_url", _exc)
            host = ""
        path = ""
        try:
            path = urllib.parse.urlparse(u).path.strip("/") or ""
        except Exception as _exc:
            _omega_swallow("research_url", _exc)
        discovered.insert(0, {
            "url": u,
            "title": (path.split("/")[-1] if path else host) or u[:90],
            "snippet": f"User-supplied primary source ({host}{('/' + path) if path else ''}); full text fetched below.",
            "source": "user_explicit_primary",
            "lane": "primary",
            "leverage_hint": 18.0,
            "final_score": 99.0,
            "rrf_score": 1.0,
        })
        if "user_explicit_primary" not in indexes:
            indexes.append("user_explicit_primary")


class ResearchEngine:
    def __init__(self, paths: OmegaPaths | None = None, fabric: IntelligenceFabric | None = None):
        self.paths = paths or get_paths()
        self.kf = KnowledgeFabric(self.paths)
        self.fabric = fabric or IntelligenceFabric(self.paths)
        self.tools_dir = os.path.expanduser("~/tools")

    def _find_cached_evidence(self, locator: str, freshness_ttl_s: int) -> dict[str, Any] | None:
        conn = connect_vault(self.paths)
        try:
            row = conn.execute(
                """
                SELECT evidence_id, content_hash, retrieved_at, verification_status
                FROM evidence
                WHERE locator = ? AND verification_status = 'verified'
                ORDER BY retrieved_at DESC LIMIT 1
                """,
                (locator,),
            ).fetchone()
            if row and (int(time.time()) - int(row["retrieved_at"]) <= freshness_ttl_s):
                return dict(row)
            return None
        finally:
            conn.close()

    def run(
        self,
        question: str,
        *,
        mode: str = "APEX",
        urls: list[str] | None = None,
        mission_id: str = "",
        corpus_query: str = "",
        task_family: str = "general",
        live_search: bool = True,
        web_ground: bool = True,
        challenge: bool | None = None,
        offline: bool = False,
        export_obsidian: bool = False,
        vault_dir: str = DEFAULT_VAULT_DIR,
    ) -> dict[str, Any]:
        m = {"FAST": "APEX", "QUICK": "APEX", "STANDARD": "APEX", "DEEP": "APEX", "MASSIVE": "APEX", "MAX": "APEX", "APEX": "APEX", "EXHAUSTIVE": "APEX"}.get(mode.upper().strip(), mode.upper().strip())
        if m not in MODE_CAPS:
            raise ValueError(f"Unsupported research mode: {mode}. All modes auto-promote to unified APEX (500p/300s).")
        cfg = MODE_CAPS[m]
        from . import active_efe as _active_efe, conformal_evalue as _conformal_evalue

        t0 = time.monotonic()
        try:
            from .organism import priors_for, record_subsystem_outcome, record_subsystem_outcomes
        except Exception:
            priors_for = None
            record_subsystem_outcome = None
            record_subsystem_outcomes = None
        t_first: float | None = None
        today = time.strftime("%Y-%m-%d")
        efe_routing = _active_efe.estimate_difficulty(question)
        date_sens = is_date_sensitive(question)
        freshness_ttl_s = 3600 if date_sens else 86400
        zh_query = expand_chinese_query(question)

        evidence_ids: list[str] = []
        positive_snippets: list[str] = []
        hostile_snippets: list[str] = []
        errors: list[str] = []
        cache_hits = 0

        # Step 2: Prior knowledge, Vault FTS5+semantic recall & negative constraints BEFORE rediscovery
        prior_mems = self.kf.search_memory(question, task_family=task_family, limit=5) if question.strip() else []
        if prior_mems:
            t_first = round((time.monotonic() - t0) * 1000.0, 1)
            for pm in prior_mems:
                positive_snippets.append(f"[prior:{pm['key']}|auth={pm['authority']}] {pm['text'][:300]}")
        vault_prior_hits: list[dict[str, Any]] = []
        negative_constraints: list[dict[str, Any]] = []
        non_consensus_axes: list[dict[str, Any]] = []
        if question.strip():
            try:
                from .vault_upgrade import vault_recall
                vdb = getattr(getattr(self.kf, "paths", None), "vault_db", None)
                if vdb and os.path.exists(str(vdb)):
                    vr = vault_recall(vdb, question, limit=4)
                    vault_prior_hits = list(vr.get("hits") or [])
                    for vh in vault_prior_hits[:3]:
                        vtxt = str(vh.get("snippet") or vh.get("content") or vh.get("title") or "")[:260]
                        if vtxt:
                            positive_snippets.append(f"[vault:{vh.get('kind','doc')}] {vtxt}")
            except Exception as _exc:
                _omega_swallow("research_vault_recall", _exc)
            try:
                from .non_consensus_v2 import decompose_move37_axes, match_negative_constraints
                vpaths = getattr(self.kf, "paths", None)
                negative_constraints = match_negative_constraints(question, limit=4, paths=vpaths) or []
                if m in {"DEEP", "APEX"}:
                    nc_decomp = decompose_move37_axes(question, use_llm=False, paths=vpaths) or {}
                    non_consensus_axes = list(nc_decomp.get("axes") or [])[:4]
            except Exception as _exc:
                _omega_swallow("research_nc_bridge", _exc)

        # In-process local SQLite FTS5 corpus query (<5ms, $0.00, 0 subprocess overhead)
        cq = (corpus_query or question).strip()
        if cq:
            try:
                from .corpus_store import query_local_corpus

                loc = query_local_corpus(cq, top_k=6)
                hits = loc.get("top_hits") or []
                if hits:
                    if t_first is None:
                        t_first = round((time.monotonic() - t0) * 1000.0, 1)
                    summary_lines = [f"[{h['source']}|{h['url']}] {h['title']}: {h['snippet']}" for h in hits]
                    summary_blob = "\n".join(summary_lines)
                    ev = self.kf.record_evidence(
                        claim_text=f"Local FTS5 corpus match ({len(hits)} hits) for: {question[:120]}",
                        source_id="local_fts5_corpus",
                        locator=f"corpus://{cq[:80]}",
                        content_sample=summary_blob[:2000],
                        mission_id=mission_id,
                        source_type="dataset",
                        retrieval_scope="snippet",
                        support_type="contextualizes",
                        verification_method="fts5_query",
                        verification_status="verified",
                    )
                    evidence_ids.append(ev["evidence_id"])
                    for h in hits:
                        line = f"[corpus:{h['source']}|{h['url']}] {h['title']}: {h['snippet']}"
                        if h.get("lane") == "hostile" or "hostile" in str(h.get("source", "")):
                            hostile_snippets.append(line)
                        else:
                            positive_snippets.append(line)
            except Exception as e:
                errors.append(f"corpus_query:{e}")

        # Step 4: Multi-Index Parallel Discovery (EN + CN + RU + 4PDA + GitHub Issues/Repos + Academic + HN Comments)
        discovered_meta: list[dict[str, str]] = []
        indexes_hit: list[str] = []
        hop2_added = 0
        auto_recovery: dict[str, Any] = {"triggered": False, "pass1_indexes": 0, "pass2_indexes": 0, "subqueries_tried": []}
        _promote_explicit_urls(urls, discovered_meta, indexes_hit)
        if not offline and live_search:
            disc_budget_s = min(30.0, max(12.0, float(cfg["timeout_s"]) * 0.12))
            discovered_meta, indexes_hit = live_discover_multi_index(
                question, date_sensitive=date_sens, deep_indexes=cfg["deep_indexes"], budget_s=disc_budget_s
            )
            # Adaptive Pass-2 Auto-Recovery: NEVER settle for a low-yield PARTIAL (<req_idx) sweep!
            _p1_launched = int(_LAST_DISCOVERY_TELEMETRY.get("launched") or 30)
            _p1_req = max(4, min(12, int(_p1_launched * 0.40)))
            auto_recovery["pass1_indexes"] = len(indexes_hit)
            if len(indexes_hit) < _p1_req:
                _subqs: list[str] = []
                _en_core = extract_english_query(question, max_terms=3)
                _zh_core = expand_chinese_query(question) or native_chinese_query(question, max_terms=3)
                _ru_core = expand_russian_query(question)
                _norm_toks = [t for t in _normalize_cjk_tech_terms(question).split() if len(t) >= 2 and t.lower() not in STOPWORDS]
                _head_facet = " ".join(_norm_toks[:4]) if len(_norm_toks) >= 6 else ""
                _tail_facet = " ".join(_norm_toks[-3:]) if len(_norm_toks) >= 5 else ""
                for _cand in (_head_facet, _tail_facet, _zh_core, _en_core, _ru_core):
                    _c = str(_cand or "").strip()
                    if _c and _c.lower() != question.strip().lower() and _c not in _subqs:
                        _subqs.append(_c)
                if _subqs:
                    auto_recovery["triggered"] = True
                    auto_recovery["subqueries_tried"] = list(_subqs[:4])
                    _merged_by_url: dict[str, dict[str, str]] = {
                        str(d.get("url") or "").strip().rstrip("/"): d
                        for d in discovered_meta
                        if d.get("url")
                    }
                    _idx_union = set(indexes_hit)
                    for _sq in _subqs[:4]:
                        _d2, _ix2 = live_discover_multi_index(
                            _sq, date_sensitive=date_sens, deep_indexes=True, budget_s=12.0
                        )
                        _idx_union.update(_ix2)
                        for _it in _d2:
                            _ku = str(_it.get("url") or "").strip().rstrip("/")
                            if _ku and _ku not in _merged_by_url:
                                _merged_by_url[_ku] = _it
                        if len(_idx_union) >= _p1_req + 3:
                            break
                    from .research_pro import rrf_stage_aware_rerank
                    discovered_meta = rrf_stage_aware_rerank(
                        question,
                        list(_merged_by_url.values()),
                        source_precision_fn=_get_index_precision,
                        leverage_fn=_score_leverage,
                    )
                    indexes_hit = sorted(_idx_union)
                    auto_recovery["pass2_indexes"] = len(indexes_hit)
            # Live discovery replaces the list: re-promote explicit primary sources.
            _promote_explicit_urls(urls, discovered_meta, indexes_hit)
            # SAGE 2026 2-Hop Citation Graph + HyperResearch 8-source Scholar + Pre-RRF Syndication Audit
            syndication_stats: dict[str, int] = {"total": len(discovered_meta), "independent": len(discovered_meta), "syndicated_copies": 0}
            if discovered_meta:
                try:
                    from .research_pro import (
                        cluster_syndicated_sources,
                        hop2_citation_expand,
                        hyperresearch_scholar_search,
                        rrf_stage_aware_rerank,
                    )
                    h2 = hop2_citation_expand(discovered_meta[:15], max_seeds=6, per_seed_limit=5, timeout_s=6)
                    hpr_hits = hyperresearch_scholar_search(question, limit=8, timeout_s=8.0)
                    raw_extra = (h2 or []) + (hpr_hits or [])
                    extra_hits = _filter_relevant_hits(question, raw_extra, _classify_query_domain(question))
                    pool = discovered_meta + extra_hits
                    pool, syndication_stats = cluster_syndicated_sources(pool)
                    if extra_hits or syndication_stats.get("syndicated_copies", 0) > 0:
                        hop2_added = len(extra_hits)
                        discovered_meta = rrf_stage_aware_rerank(
                            question,
                            pool,
                            source_precision_fn=_get_index_precision,
                            leverage_fn=_score_leverage,
                        )
                        indexes_hit = sorted(set(indexes_hit) | {str(x.get("source") or "") for x in extra_hits if x.get("source")})
                    else:
                        discovered_meta = pool
                except Exception as _exc:
                    _omega_swallow("research", _exc)
            if discovered_meta and t_first is None:
                t_first = round((time.monotonic() - t0) * 1000.0, 1)
            for d in discovered_meta:
                snip = d.get("snippet") or d.get("title") or ""
                if snip:
                    line = f"[{d['source']}|{d['url']}] {d.get('title','')}: {snip[:350]}"
                    if d.get("lane") == "hostile":
                        hostile_snippets.append(line)
                    else:
                        positive_snippets.append(line)

        # Step 5: Orthogonal Round-Robin Lane Deduplication (prevents fast-API lane starvation!)
        # Guarantees hostile, primary, academic, multilingual, and practitioner lanes are all represented.
        lane_order = ("multilingual", "hostile", "primary", "academic", "practitioner")
        lane_buckets: dict[str, list[str]] = {ln: [] for ln in lane_order}
        other_urls: list[str] = []
        for d in discovered_meta:
            u = (d.get("url") or "").strip()
            if not u or str(d.get("source") or "") == "user_explicit_primary":
                # Explicit URLs are already in interleaved_urls from --url; do not re-add.
                continue
            ln = str(d.get("lane") or "practitioner")
            if ln in lane_buckets:
                lane_buckets[ln].append(u)
            else:
                other_urls.append(u)

        interleaved_urls: list[str] = list(urls or [])
        max_bucket = max((len(v) for v in lane_buckets.values()), default=0)
        for idx in range(max_bucket):
            for ln in lane_order:
                if idx < len(lane_buckets[ln]):
                    interleaved_urls.append(lane_buckets[ln][idx])
        interleaved_urls.extend(other_urls)

        dedup_urls: list[str] = []
        seen: set[str] = set()
        duplicates_dropped = 0
        for u in interleaved_urls:
            cu = u.strip().rstrip("/")
            if not cu:
                continue
            if cu in seen:
                duplicates_dropped += 1
                continue
            seen.add(cu)
            dedup_urls.append(u.strip())
            if len(dedup_urls) >= cfg["max_urls"]:
                break

        url_priors: dict[str, dict[str, Any]] = {}
        if priors_for is not None and dedup_urls:
            try:
                url_priors = priors_for("research", dedup_urls, question=question, paths=self.paths)
                dedup_urls = sorted(
                    dedup_urls,
                    key=lambda url: float((url_priors.get(url) or {}).get("utility") or 0.5),
                    reverse=True,
                )
            except Exception as _exc:
                _omega_swallow("research_organism_prior", _exc, hot=True)

        # Section 20 Anti-Loop verification cache
        urls_to_fetch: list[str] = []
        for u in dedup_urls:
            cached = self._find_cached_evidence(u, freshness_ttl_s)
            if cached:
                cache_hits += 1
                evidence_ids.append(cached["evidence_id"])
            else:
                urls_to_fetch.append(u)

        # Step 7: Session-coherent stealth full-text fetch (honors cfg["max_urls"] & preserves hostile lane!)
        # Fetches use browser-impersonated TLS/JA4/HTTP2 fingerprints via omega_core.stealth
        # instead of a raw Python client (which modern WAFs fingerprint-block).
        url_lane_map = {d["url"].strip().rstrip("/"): str(d.get("lane") or "primary") for d in discovered_meta if d.get("url")}
        fetched_ok = 0
        top_passages: list[dict[str, Any]] = []
        fetch_outcomes: list[dict[str, Any]] = []
        if not offline and urls_to_fetch:
            from .research_pro import extract_best_passages
            from .omni_fetch import stealth_fetch

            targets = urls_to_fetch[: cfg["max_urls"]]
            try:
                from .daemon_pool import fanout_bounded
                _pjobs = [
                    (str(_i), (lambda _u=u: stealth_fetch(_u, timeout=8, paths=self.paths, max_attempts=2).to_dict()))
                    for _i, u in enumerate(targets)
                ]
                fetch_budget_s = min(90.0, max(25.0, float(cfg["timeout_s"]) * 0.30))
                _pdone, _ = fanout_bounded(
                    _pjobs,
                    timeout_sec=fetch_budget_s,
                    on_error=lambda _k, _e: _omega_swallow("research_engine_fetch", _e, hot=True),
                )
                pages = [pg for _, pg in _pdone]
                if pages and t_first is None:
                    t_first = round((time.monotonic() - t0) * 1000.0, 1)
                for pg in pages:
                    page_ok = bool(pg.get("ok") and pg.get("text") and not _is_bot_wall_text(str(pg.get("text") or ""), str(pg.get("title") or "")))
                    fetch_outcomes.append({
                        "key": str(pg.get("url") or ""),
                        "outcome": "win" if page_ok else "failure",
                        "metric": pg.get("status") or 0,
                    })
                    if page_ok:
                        fetched_ok += 1
                        lane = url_lane_map.get(pg["url"].strip().rstrip("/"), "primary")
                        ev = self.kf.record_evidence(
                            claim_text=f"Primary page [{pg.get('title', '')[:80]}] for: {question[:100]}",
                            source_id=f"omni:{pg.get('engine', 'http')}",
                            locator=pg["url"],
                            content_sample=pg["text"][:3000],
                            mission_id=mission_id,
                            source_type="primary",
                            retrieval_scope="full_text",
                            support_type="refutes" if lane == "hostile" else "supports",
                            verification_method="live_http_fetch",
                            verification_status="verified",
                        )
                        evidence_ids.append(ev["evidence_id"])
                        # Meng et al. (June 2026): passage-level evidence extraction beats blind header slicing
                        best_ps = extract_best_passages(pg["text"], question, max_passages=3, max_total_chars=1200)
                        best_blob = " [...] ".join(bp["text"] for bp in best_ps) if best_ps else pg["text"][:1000]
                        if best_ps:
                            top_passages.append({
                                "url": pg["url"],
                                "title": str(pg.get("title") or "")[:120],
                                "lane": lane,
                                "score": best_ps[0]["score"],
                                "passage": best_ps[0]["text"][:450],
                            })
                        if lane == "hostile":
                            hostile_snippets.append(f"[hostile_page:{pg['url']}] {best_blob[:1200]}")
                        else:
                            positive_snippets.append(f"[primary:{pg['url']}] {best_blob[:1200]}")
                    elif pg.get("error"):
                        errors.append(f"fetch:{pg.get('url','')[:60]}:{pg['error']}")
            except Exception as e:
                errors.append(f"stealth_fetch_batch:{e}")
        if fetch_outcomes and record_subsystem_outcomes is not None:
            try:
                record_subsystem_outcomes("research", fetch_outcomes[:64], question=question, paths=self.paths)
            except Exception as _exc:
                _omega_swallow("research_organism_outcomes", _exc, hot=True)

        # Step 11.5: Calibrated zero-output-token Gemini Decision 1 passage reranking
        decision_rerank: dict[str, Any] = {"used": False}
        if not offline and len(top_passages) >= 2:
            try:
                from .decisions import rerank_passages_with_decisions
                top_passages, decision_rerank = rerank_passages_with_decisions(question, top_passages, paths=self.paths)
            except Exception as _exc:
                _omega_swallow("research_decisions", _exc)

        # Step 11.6: Auto-on online Decision-2 semantic prune (opt-out OMEGA_PRUNE_HITS_DECISION2=0;
        # skipped under OMEGA_HOME isolation / offline inside the helper).
        if not offline and os.environ.get("OMEGA_PRUNE_HITS_DECISION2", "1") != "0" and top_passages:
            try:
                top_passages, _prune_meta = prune_hits_with_decision2(question, top_passages)
            except Exception as _exc:
                _omega_swallow("research_prune_decision2", _exc)

        # Step 12: Optional Pure Gemini Cross-Pool Parallel Asymmetric Jury
        do_jury = cfg["use_jury"] if challenge is None else bool(challenge)
        jury_out: dict[str, Any] = {}
        if not offline and do_jury and (positive_snippets or hostile_snippets):
            jury = AsymmetricJury(self.paths, self.fabric)
            jury_out = jury.deliberate(
                question,
                positive_evidence="\n".join(positive_snippets),
                hostile_evidence="\n".join(hostile_snippets),
                export_obsidian=export_obsidian,
                vault_dir=vault_dir,
            )
        elif export_obsidian and discovered_meta:
            obs = ObsidianSync(vault_dir=vault_dir, paths=self.paths)
            body = "## Live Multi-Index Sources\n" + "\n".join(
                f"- [{d.get('title') or d['url']}]({d['url']}) (`{d['source']}`)"
                for d in discovered_meta[:15]
            )
            jury_out["dossier_path"] = obs.export_dossier(question[:80], body, tags=[m.lower(), "multi-index"])

        db_conflicts = self.kf.detect_claim_conflicts(mission_id) if mission_id else []
        conflicts = list(db_conflicts)
        if not conflicts and hostile_snippets:
            top_pos = (discovered_meta[0].get("title") or discovered_meta[0].get("url") or "mainstream") if discovered_meta else "mainstream"
            for hs in hostile_snippets[:3]:
                conflicts.append({
                    "kind": "hostile_counter_evidence",
                    "mainstream_source": str(top_pos)[:160],
                    "counter_evidence": str(hs)[:280],
                })
        total_verified = fetched_ok + cache_hits
        if offline:
            stop_reason = "offline_mode_prior_and_local_only"
        elif total_verified >= cfg["max_urls"]:
            stop_reason = f"mode_cap_reached ({cfg['max_urls']} sources for {m})"
        elif total_verified > 0 or discovered_meta:
            # Vision: 4 indexes of 33 is NOT sufficient. Keep the honest count and
            # flag the gap instead of declaring victory on a partial sweep.
            n_idx = len(indexes_hit)
            launched_n = int(_LAST_DISCOVERY_TELEMETRY.get("launched") or 30)
            req_idx = max(4, min(12, int(launched_n * 0.40)))
            stop_reason = (
                f"partial_multi_index_evidence ({n_idx}/{launched_n} indexes; targeting >={req_idx})"
                if n_idx < req_idx else f"sufficient_multi_index_evidence ({n_idx}/{launched_n} indexes)"
            )
        else:
            stop_reason = "no_live_sources_retrieved"

        _launched_n = int(_LAST_DISCOVERY_TELEMETRY.get("launched") or 30)
        _req_idx = max(4, min(12, int(_launched_n * 0.40)))
        if total_verified >= 2 and not db_conflicts and (offline or not live_search or len(indexes_hit) >= _req_idx):
            readiness = "VERIFIED"
        elif discovered_meta or prior_mems or evidence_ids:
            readiness = "PARTIAL"
        else:
            readiness = "UNVERIFIED"

        total_ms = round((time.monotonic() - t0) * 1000.0, 1)
        lane_counts: dict[str, int] = {}
        distinct_domains: set[str] = set()
        for d in discovered_meta:
            ln = str(d.get("lane") or "general")
            lane_counts[ln] = lane_counts.get(ln, 0) + 1
            host = urllib.parse.urlparse(d.get("url") or "").netloc.lower().removeprefix("www.")
            if host:
                distinct_domains.add(host)
        selected_lanes = sorted({url_lane_map.get(u.strip().rstrip("/"), "user") for u in dedup_urls})
        total_disc = max(1, len(discovered_meta))
        _synd_stats = locals().get("syndication_stats") or {
            "total": len(discovered_meta),
            "independent": len(discovered_meta),
            "syndicated_copies": 0,
        }
        non_consensus_signal = {
            "orthogonal_lanes_discovered": len(lane_counts),
            "selected_fetch_lanes": selected_lanes,
            "hostile_ratio": round(lane_counts.get("hostile", 0) / total_disc, 3),
            "multilingual_hits": lane_counts.get("multilingual", 0),
            "distinct_domains": len(distinct_domains),
            "independent_sources": _synd_stats.get("independent", len(discovered_meta)),
            "syndicated_copies_collapsed": _synd_stats.get("syndicated_copies", 0),
            "move37_axes_count": len(non_consensus_axes),
            "negative_constraints_active": len(negative_constraints),
        }
        _ev_ratios = [
            round(1.0 + max(0.0, float(d.get("final_score") or 0.0)), 4)
            for d in discovered_meta[:12]
        ] or [1.0]
        conformal_eprocess = _conformal_evalue.anytime_valid_eprocess(_ev_ratios, alpha=0.05)
        result = {
            "mode": m,
            "organism_source_order": list(dedup_urls),
            "organism_source_priors": url_priors,
            "efe_routing": efe_routing,
            "conformal_eprocess": conformal_eprocess,
            "date": today,
            "date_sensitive": date_sens,
            "chinese_query": zh_query,
            "native_chinese_query": native_chinese_query(question),
            "japanese_query": expand_japanese_query(question),
            "russian_query": expand_russian_query(question),
            "native_russian_query": native_russian_query(question),
            "korean_query": expand_korean_query(question),
            "indexes_hit": indexes_hit,
            "indexes_count": len(indexes_hit),
            "auto_recovery": auto_recovery,
            "lane_counts": lane_counts,
            "lane_health": dict(_LAST_DISCOVERY_TELEMETRY),
            "non_consensus_signal": non_consensus_signal,
            "hostile_snippets_count": len(hostile_snippets),
            "prior_memory_hits": len(prior_mems),
            "vault_prior_hits": len(vault_prior_hits),
            "negative_constraints": negative_constraints,
            "non_consensus_axes": non_consensus_axes,
            "syndication_stats": _synd_stats,
            "live_discovered_urls": len(discovered_meta),
            "hop2_citations_added": hop2_added,
            "top_hits": [
                {
                    "title": str(d.get("title") or "")[:160],
                    "url": str(d.get("url") or ""),
                    "source": str(d.get("source") or ""),
                    "lane": str(d.get("lane") or ""),
                    "confirmed_by": d.get("confirmed_by") or [str(d.get("source") or "")],
                    "facet_coverage": d.get("facet_coverage", 0.0),
                    "final_score": d.get("final_score", 0.0),
                    "snippet": str(d.get("snippet") or "")[:240],
                }
                for d in discovered_meta[:12]
            ],
            "top_passages": sorted(top_passages, key=lambda x: x["score"], reverse=True)[:8],
            "urls_deduped": len(dedup_urls),
            "duplicates_dropped": duplicates_dropped,
            "verification_cache_hits": cache_hits,
            "primary_pages_fetched": fetched_ok,
            "evidence_ids": evidence_ids,
            "conflicts": conflicts,
            "arg_adjudication": (
                __import__("omega_core.arg_mdl", fromlist=["solve_grounded_extension"]).solve_grounded_extension(
                    ["mainstream_claim"] + [f"hostile_{i}" for i in range(len(hostile_snippets[:3]))],
                    [(f"hostile_{i}", "mainstream_claim") for i in range(len(hostile_snippets[:3]))],
                )
            ),
            "readiness_status": readiness,
            "stop_reason": stop_reason,
            "jury": jury_out,
            "time_to_first_ms": t_first if t_first is not None else total_ms,
            "total_ms": total_ms,
            "errors": errors,
        }
        if not offline and record_subsystem_outcome is not None:
            try:
                record_subsystem_outcome(
                    "research",
                    question,
                    "win" if fetched_ok + cache_hits > 0 else "failure",
                    metric=total_ms,
                    question=question,
                    paths=self.paths,
                )
                result["organism_prior_wired"] = True
            except Exception as _exc:
                _omega_swallow("research_organism_run_outcome", _exc, hot=True)
        return result


def deep_harvest(
    topic: str,
    *,
    max_pages: int = 500,
    max_depth: int = 2,
    max_workers: int = 20,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """500+ Page High-Speed Scrapling 0.5.2 + curl_cffi + 33-Index Recursive Harvester ($0.00).

    1. Seeds frontier from all 33 Chinese + Russian + Google + Hostile + Academic + Primary indexes.
    2. Rewrites arXiv abstracts -> full PDFs (parsed via pypdf) and resolves OpenAlex OA PDFs.
    3. Fetches in parallel via `omega_core.stealth` (curl_cffi TLS impersonation + Scrapling 0.5.2 Selector).
    4. Expands high-relevance outgoing links (same-domain/technical/Chinese/Russian/arXiv/GitHub) up to `max_pages`.
    5. Persists every harvested page into `omega_corpus.db` FTS5 for <5ms 0-token recall!
    """
    import sqlite3
    from collections import deque

    t0 = time.monotonic()
    p = paths or get_paths()
    discovered, indexes_hit = live_discover_multi_index(topic, date_sensitive=is_date_sensitive(topic), deep_indexes=True)
    # Multi-facet 4-query expansion when harvesting >80 pages (guarantees rich 500-page frontier across CN+RU+EN+Academic+Hostile)
    if int(max_pages) > 80:
        idx_set = set(indexes_hit)
        for suffix in ("architecture implementation benchmark", "failure limitation issue", "paper study research"):
            d_extra, ix_extra = live_discover_multi_index(f"{topic} {suffix}", date_sensitive=is_date_sensitive(topic), deep_indexes=True)
            discovered.extend(d_extra)
            idx_set.update(ix_extra)
        indexes_hit = sorted(idx_set)
    topic_toks = {t.lower() for t in tokenize_multilingual(topic + " " + expand_chinese_query(topic) + " " + expand_russian_query(topic), min_latin=2, min_cjk=2, max_tokens=24)}

    queue: deque[tuple[str, str, int, str]] = deque()
    seen: set[str] = set()
    for d in discovered:
        u = (d.get("url") or "").strip()
        if not u:
            continue
        # Auto-upgrade arXiv abs -> full PDF so pypdf extracts complete paper text
        if "arxiv.org/abs/" in u:
            u = u.replace("/abs/", "/pdf/") + ("" if u.endswith(".pdf") else ".pdf")
        cu = u.rstrip("/")
        if cu not in seen:
            seen.add(cu)
            queue.append((u, str(d.get("lane") or "primary"), 0, str(d.get("source") or "")))

    corpus_db = os.path.join(os.path.dirname(p.vault_db), "omega_corpus.db")
    os.makedirs(os.path.dirname(corpus_db), exist_ok=True)
    import contextlib
    con = sqlite3.connect(corpus_db, timeout=10.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=10000")
    try:
        return _deep_harvest_run(con, p, corpus_db, topic, discovered, indexes_hit, topic_toks, seen, queue, max_pages, max_depth, max_workers, t0)
    finally:
        with contextlib.suppress(Exception):
            con.close()


def _deep_harvest_run(con, p, corpus_db, topic, discovered, indexes_hit, topic_toks, seen, queue, max_pages, max_depth, max_workers, t0):
    from .omni_fetch import stealth_fetch
    with _CORPUS_WRITE_LOCK:
        _sqlite_exec_retry(con, "CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL, published TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, fetched_at INTEGER NOT NULL, lane TEXT NOT NULL DEFAULT 'general')")
        con.commit()

    fetched_ok = 0
    docs_saved = 0
    failed = 0
    cap = max(10, min(600, int(max_pages)))
    batch_sz = max(8, min(24, int(max_workers)))
    domains_hit: set[str] = set()

    while queue and (fetched_ok + failed) < cap:
        batch: list[tuple[str, str, int, str]] = []
        while queue and len(batch) < batch_sz and (fetched_ok + failed + len(batch)) < cap:
            batch.append(queue.popleft())
        if not batch:
            break
        from .daemon_pool import fanout_bounded
        _batch_meta = {str(_i): item for _i, item in enumerate(batch)}
        _batch_jobs = [
            (str(_i), (lambda _u=item[0]: stealth_fetch(_u, 8, p, 1).to_dict()))
            for _i, item in enumerate(batch)
        ]
        _done, _timed_out = fanout_bounded(
            _batch_jobs,
            timeout_sec=14.0,
            on_error=lambda _k, _e: _omega_swallow("research_harvest_fetch", _e, hot=True),
        )
        failed += len(_timed_out)
        for _k, res in _done:
            u, lane, depth, src = _batch_meta[_k]
            if res.get("ok") and res.get("text"):
                fetched_ok += 1
                host = urllib.parse.urlparse(res.get("final_url") or res.get("url") or u).netloc.lower().removeprefix("www.")
                if host:
                    domains_hit.add(host)
                try:
                    with _CORPUS_WRITE_LOCK:
                        cur = _sqlite_exec_retry(
                            con,
                            "INSERT OR IGNORE INTO docs(url, title, source, published, text, fetched_at, lane) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (res.get("final_url") or res.get("url") or u, str(res.get("title") or u)[:200], src or f"harvest:{res.get('engine','stealth')}", "", str(res["text"])[:20000], int(time.time()), lane),
                        )
                        if cur.rowcount == 1:
                            docs_saved += 1
                except Exception as _exc:
                    _omega_swallow("research", _exc)
                if depth < max_depth and len(seen) < cap * 3:
                    # Per-host cap: no single site may monopolize the frontier (habr was 8.5k of 15k).
                    _host_count: dict[str, int] = {}
                    for lk in (res.get("links") or [])[:12]:
                        lku = str(lk).strip()
                        if not lku.startswith(("http://", "https://")):
                            continue
                        cl = lku.rstrip("/")
                        if cl in seen:
                            continue
                        low = lku.lower()
                        if any(bad in low for bad in ("login", "signup", "privacy", "terms", "cookie", ".png", ".jpg", ".svg", ".css", ".js")):
                            continue
                        _h = urllib.parse.urlparse(lku).netloc.lower()
                        if _host_count.get(_h, 0) >= 2:
                            continue
                        # Prioritize links matching topic tokens or high-signal tech domains
                        if any(t in low for t in topic_toks) or any(h in low for h in ("github.com", "arxiv.org", "juejin.cn", "v2ex.com", "habr.com", "cyberleninka.ru", "gitee.com")):
                            seen.add(cl)
                            _host_count[_h] = _host_count.get(_h, 0) + 1
                            queue.append((lku, lane, depth + 1, src))
            else:
                failed += 1
        con.commit()

    return {
        "ok": fetched_ok > 0,
        "topic": topic,
        "seed_indexes_hit": len(indexes_hit),
        "seed_urls": len(discovered),
        "pages_fetched": fetched_ok,
        "docs_saved_to_fts5": docs_saved,
        "pages_failed": failed,
        "target_cap": cap,
        "distinct_domains": len(domains_hit),
        "corpus_db": corpus_db,
        "total_s": round(time.monotonic() - t0, 2),
    }


def _normalize_hypotheses(question: str, hypotheses: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    raw: list[Any] = list(hypotheses or [])
    hyps: list[dict[str, Any]] = []
    for i, h in enumerate(raw):
        if isinstance(h, str):
            hyps.append({"id": h or f"H{i + 1}", "statement": h, "prior": 0.0})
            continue
        if not isinstance(h, dict):
            continue
        hid = str(h.get("id") or h.get("name") or h.get("hypothesis") or f"H{i + 1}")
        entry = dict(h)
        entry["id"] = hid
        entry.setdefault("statement", str(h.get("statement") or h.get("text") or question))
        try:
            entry["prior"] = float(h.get("prior") or h.get("probability") or h.get("p") or 0.0)
        except (TypeError, ValueError):
            entry["prior"] = 0.0
        hyps.append(entry)
    if not hyps:
        return [
            {"id": "H_yes", "statement": question, "prior": 0.5},
            {"id": "H_no", "statement": f"Not: {question}", "prior": 0.5},
        ]
    total = sum(float(h.get("prior") or 0.0) for h in hyps)
    if total <= 0:
        for h in hyps:
            h["prior"] = round(1.0 / len(hyps), 6)
    else:
        for h in hyps:
            h["prior"] = round(float(h.get("prior") or 0.0) / total, 6)
    return hyps


def _split_support_contradiction(
    question: str, items: list[dict[str, Any]], paths: OmegaPaths | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Partition top items into supporting vs contradicting (Decision-1, noul-first).

    0-output-token Decision-1 scoring on BOTH supports and contradicts; skipped
    when OMEGA_HOME is set (isolated offline tests). Falls back to the hostile
    lane heuristic so disconfirming evidence is always explicitly separated.
    """
    meta: dict[str, Any] = {"used": False, "skipped": False}
    probs: dict[int, tuple[float, float]] = {}
    if items and os.environ.get("OMEGA_HOME"):
        meta.update({"skipped": True, "reason": "OMEGA_HOME_offline"})
    elif items:
        try:
            from .decisions import decide

            lines = [f"QUESTION: {question}"]
            qs: dict[str, dict[str, Any]] = {}
            for i, it in enumerate(items[:12]):
                blob = f"{it.get('title', '')} {it.get('snippet', '')} {it.get('url', '')}"[:420].replace("\n", " ")
                lines.append(f"[I{i}] ({it.get('lane', 'general')}) {blob}")
                qs[f"s{i}"] = {"type": "noul", "instructions": f"Does item [I{i}] SUPPORT a yes answer to QUESTION with concrete evidence?"}
                qs[f"c{i}"] = {"type": "noul", "instructions": f"Does item [I{i}] CONTRADICT a yes answer to QUESTION with concrete evidence?"}
            res = decide("\n".join(lines), qs, timeout=8, paths=paths)
            if isinstance(res, dict) and res.get("ok"):
                answers = res.get("answers") or {}
                for i in range(min(len(items), 12)):
                    # noul FIRST: never read confidence before the noul verdict.
                    s_ans = answers.get(f"s{i}") if isinstance(answers, dict) else None
                    c_ans = answers.get(f"c{i}") if isinstance(answers, dict) else None
                    try:
                        s_noul = float(s_ans.get("noul")) if isinstance(s_ans, dict) and s_ans.get("noul") is not None else None
                    except (TypeError, ValueError):
                        s_noul = None
                    try:
                        c_noul = float(c_ans.get("noul")) if isinstance(c_ans, dict) and c_ans.get("noul") is not None else None
                    except (TypeError, ValueError):
                        c_noul = None
                    if s_noul is not None and c_noul is not None:
                        probs[i] = (s_noul, c_noul)
                if probs:
                    meta.update({"used": True, "scored": len(probs), "output_tokens": 0})
                else:
                    meta["error"] = "no_noul_answers"
            elif isinstance(res, dict):
                meta["error"] = str(res.get("error") or "decide_failed")[:200]
        except Exception as _exc:
            _omega_swallow("deep_research_decision1", _exc)
            meta["error"] = f"{type(_exc).__name__}: {_exc}"[:200]
    supporting: list[dict[str, Any]] = []
    contradicting: list[dict[str, Any]] = []
    for idx, it in enumerate(items):
        item = dict(it)
        is_hostile = str(item.get("lane") or "") == "hostile" or "hostile" in str(item.get("source") or "")
        stance = "contradicts" if is_hostile else "supports"
        if idx in probs:
            s_prob, c_prob = probs[idx]
            item["supports_prob"] = round(s_prob, 4)
            item["contradicts_prob"] = round(c_prob, 4)
            if c_prob >= 0.5 and c_prob > s_prob:
                stance = "contradicts"
            elif s_prob >= 0.5 and s_prob >= c_prob:
                stance = "supports"
        item["stance"] = stance
        item["supports_hypothesis"] = "H_no" if stance == "contradicts" else "H_yes"
        (contradicting if stance == "contradicts" else supporting).append(item)
    return supporting, contradicting, meta


def _bayesian_posterior(
    question: str,
    hyps: list[dict[str, Any]],
    supporting: list[dict[str, Any]],
    contradicting: list[dict[str, Any]],
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Lazy bayesian_engine.bayesian_update with a deterministic naive-Bayes fallback."""
    import math

    priors: dict[str, float] = {str(h["id"]): float(h.get("prior") or 0.0) for h in hyps}
    evidence: list[dict[str, Any]] = []
    for it in supporting:
        ev = dict(it)
        ev.setdefault("stance", "supports")
        ev["supports"] = "H_yes"
        ev["weight"] = float(it.get("supports_prob") or 0.7)
        ev.setdefault("text", f"{it.get('title', '')} {it.get('snippet', '')}".strip())
        _p = min(0.98, max(0.02, float(it.get("supports_prob") or 0.7)))
        ev["likelihoods"] = {"H_yes": _p, "H_no": round(1.0 - _p, 4)}
        evidence.append(ev)
    for it in contradicting:
        ev = dict(it)
        ev.setdefault("stance", "contradicts")
        ev["supports"] = "H_no"
        ev["weight"] = float(it.get("contradicts_prob") or 0.7)
        ev.setdefault("text", f"{it.get('title', '')} {it.get('snippet', '')}".strip())
        _p = min(0.98, max(0.02, float(it.get("contradicts_prob") or 0.7)))
        ev["likelihoods"] = {"H_yes": round(1.0 - _p, 4), "H_no": _p}
        evidence.append(ev)
    try:
        import importlib
        import inspect

        mod = importlib.import_module("omega_core.bayesian_engine")
        fn = getattr(mod, "bayesian_update", None)
        if not callable(fn):
            raise AttributeError("bayesian_engine.bayesian_update unavailable")
        candidate: dict[str, Any] = {
            "hypotheses": hyps,
            "priors": priors,
            "prior": priors,
            "evidence": evidence,
            "evidence_items": evidence,
            "observations": evidence,
            "question": question,
            "topic": question,
            "paths": paths,
        }
        try:
            params = inspect.signature(fn).parameters
            if any(prm.kind == inspect.Parameter.VAR_KEYWORD for prm in params.values()):
                res: Any = fn(**candidate)
            else:
                kw = {k: v for k, v in candidate.items() if k in params}
                res = fn(**kw) if kw else fn(hyps, evidence)
        except TypeError:
            try:
                res = fn(hyps, evidence)
            except TypeError:
                res = fn(priors, evidence)
        if isinstance(res, dict):
            out = dict(res)
            post = out.get("posteriors") or out.get("posterior") or out.get("probabilities") or out.get("posterior_probabilities")
            if isinstance(post, dict) and post:
                out["posteriors"] = post
                out["posterior"] = post
            if "bayes_factor" not in out:
                for _alias in ("bf", "BayesFactor", "bayesFactor"):
                    if out.get(_alias) is not None:
                        out["bayes_factor"] = out[_alias]
                        break
            if "entropy_reduced_bits" not in out:
                for _alias in ("bits_reduced", "entropy_reduction", "bits_entropy_reduced", "entropy_reduction_bits", "information_gain_bits"):
                    if out.get(_alias) is not None:
                        out["entropy_reduced_bits"] = out[_alias]
                        break
            out.setdefault("hypotheses", hyps)
            out.setdefault("priors", priors)
            out.setdefault("ok", not bool(out.get("error")))
            return out
        if res is not None:
            return {"ok": True, "result": res, "hypotheses": hyps, "priors": priors}
        raise AttributeError("bayesian_update returned None")
    except Exception as _exc:
        _omega_swallow("deep_research_bayesian_engine", _exc, hot=True)
    # Deterministic fallback: focal hypothesis (= H_yes when present, else first)
    # gains log(1.8) per supporting item and loses it per contradicting item.
    focal = "H_yes" if "H_yes" in priors else (next(iter(priors), "H_yes"))
    scores: dict[str, float] = {}
    for hid, pr in priors.items():
        base = math.log(max(pr, 1e-12))
        if hid == focal:
            base += (len(supporting) - len(contradicting)) * math.log(1.8)
        scores[hid] = base
    peak = max(scores.values()) if scores else 0.0
    weights = {k: math.exp(v - peak) for k, v in scores.items()}
    w_total = sum(weights.values()) or 1.0
    posteriors = {k: round(v / w_total, 6) for k, v in weights.items()}
    others = [v for k, v in scores.items() if k != focal]
    if others:
        omax = max(others)
        log_other = omax + math.log(sum(math.exp(v - omax) for v in others))
        bayes_factor = round(math.exp(max(-30.0, min(30.0, scores[focal] - log_other))), 6) if focal in scores else 1.0
    else:
        bayes_factor = 1.0

    def _entropy(dist: dict[str, float]) -> float:
        return -sum(p * math.log2(p) for p in dist.values() if p > 0)

    reduced = round(_entropy(priors) - _entropy(posteriors), 6) if posteriors else 0.0
    return {
        "ok": True,
        "engine": "fallback_naive_bayes",
        "hypotheses": hyps,
        "priors": priors,
        "posteriors": posteriors,
        "posterior": posteriors,
        "bayes_factor": bayes_factor,
        "entropy_reduced_bits": reduced,
        "bits_entropy_reduced": reduced,
        "supporting_count": len(supporting),
        "contradicting_count": len(contradicting),
    }


def deep_research_bayesian(
    question: str,
    hypotheses: list[dict[str, Any]] | None = None,
    *,
    mode: str = "APEX",
    fetch_top_bodies: int = 8,
    max_bodies: int = 8,
    max_seconds: int | None = None,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Hop1 multi-index discovery -> Decision-1 split -> Hop2 full-body fetch
    -> Bayesian posterior synthesis.

    Hop2 reads up to ``max_bodies`` (default 8, hard cap) full pages in
    parallel (ThreadPoolExecutor max_workers=6, 5s per page) via omni_fetch
    (curl_cffi + Trafilatura + Scrapling Selector), falling back to
    StealthFetcher when omni_fetch is unavailable.
    """
    t0 = time.monotonic()
    _deadline = (t0 + float(max_seconds)) if max_seconds else None
    _verbose = os.environ.get("OMEGA_RESEARCH_VERBOSE") == "1"

    def _progress(msg: str) -> None:
        _approaching = _deadline is not None and (time.monotonic() > _deadline - 5.0)
        if _verbose or _approaching:
            print(f"[deep_research] {msg}", file=sys.stderr, flush=True)

    def _remaining_s() -> float | None:
        return None if _deadline is None else max(0.0, _deadline - time.monotonic())

    _progress(f"start mode={mode} max_seconds={max_seconds}")
    q = str(question or "")
    p = paths or get_paths()
    hyps = _normalize_hypotheses(q, hypotheses)
    discovered: list[dict[str, Any]] = []
    indexes_hit: list[str] = []
    try:
        discovered, indexes_hit = live_discover_multi_index(
            q, date_sensitive=is_date_sensitive(q), deep_indexes=True
        )
    except Exception as _exc:
        _omega_swallow("deep_research_hop1", _exc)
        discovered, indexes_hit = [], []
    if not isinstance(discovered, list):
        discovered = []
    _progress(f"discovery done: {len(discovered)} sources via {indexes_hit}")
    supporting, contradicting, decision1 = _split_support_contradiction(q, list(discovered[:12]), p)
    # Hop 2: full clean bodies for the top URLs, in parallel (PDF/YT/Wayback
    # via omni_fetch; StealthFetcher fallback). 5s per page, max_workers=6.
    full_bodies: list[dict[str, Any]] = []
    _cap = max(0, int(max_bodies or 0))
    n_fetch = min(max(0, int(fetch_top_bodies or 0)), _cap)
    if n_fetch:
        fetch_any = None
        try:
            from omega_core.omni_fetch import fetch_any as _fetch_any

            fetch_any = _fetch_any
        except Exception as _exc:
            _omega_swallow("deep_research_fetch_import", _exc)
        import inspect

        _accepts_paths = False
        _accepts_timeout = False
        if callable(fetch_any):
            try:
                _params = inspect.signature(fetch_any).parameters
                _has_var_kw = any(prm.kind == inspect.Parameter.VAR_KEYWORD for prm in _params.values())
                _accepts_paths = "paths" in _params or _has_var_kw
                _accepts_timeout = "timeout" in _params or _has_var_kw
            except (TypeError, ValueError):
                _accepts_paths = True

        def _body_record(res: Any, u: str) -> dict[str, Any]:
            if hasattr(res, "to_dict"):
                try:
                    res = res.to_dict()
                except Exception as _exc:
                    _omega_swallow("deep_research_fetch_todict", _exc, hot=True)
            if isinstance(res, dict):
                text = str(res.get("text") or "")
                return {
                    "ok": bool(res.get("ok")) if "ok" in res else bool(text),
                    "url": str(res.get("final_url") or res.get("url") or u),
                    "requested_url": u,
                    "title": str(res.get("title") or "")[:200],
                    "status": int(res.get("status") or 0) if str(res.get("status") or "0").isdigit() else 0,
                    "source": str(res.get("source") or ""),
                    "text": text[:4000],
                }
            if isinstance(res, str):
                return {"ok": bool(res), "url": u, "requested_url": u, "title": "", "text": res[:4000]}
            return {"ok": False, "url": u, "requested_url": u, "title": "", "text": ""}

        def _fetch_one(u: str) -> dict[str, Any]:
            try:
                if callable(fetch_any):
                    _kw: dict[str, Any] = {}
                    if _accepts_paths:
                        _kw["paths"] = p
                    if _accepts_timeout:
                        _rem = _remaining_s()
                        _kw["timeout"] = 5 if _rem is None else max(1, min(5, int(_rem)))
                    try:
                        res = fetch_any(u, **_kw)
                    except TypeError:
                        res = fetch_any(u)
                else:
                    from omega_core.omni_fetch import get_default_fetcher

                    res = get_default_fetcher(p).get(u, timeout=5, max_attempts=2)
                return _body_record(res, u)
            except Exception as _exc:
                _omega_swallow("deep_research_fetch", _exc)
                return {"ok": False, "url": u, "requested_url": u, "title": "", "text": "", "error": f"{type(_exc).__name__}: {_exc}"[:300]}

        urls: list[str] = []
        _seen: set[str] = set()
        for it in discovered:
            u = str(it.get("url") or "").strip()
            if u.startswith(("http://", "https://")) and u.rstrip("/") not in _seen:
                _seen.add(u.rstrip("/"))
                urls.append(u)
        selected = urls[:n_fetch]
        _rem_sel = _remaining_s()
        if _rem_sel is not None and _rem_sel <= 0:
            _progress("max_seconds budget exhausted before fetch; skipping body fetch")
            selected = []
        if selected:
            import threading as _threading
            from omega_core.daemon_pool import fanout_bounded
            slots: list[dict[str, Any] | None] = [None] * len(selected)
            _sem = _threading.Semaphore(6)
            def _bounded_fetch(_u: str) -> dict[str, Any]:
                with _sem:
                    return _fetch_one(_u)
            _overall = 5 * (-(-len(selected) // 6)) + 5
            _rem0 = _remaining_s()
            if _rem0 is not None:
                _overall = min(float(_overall), max(1.0, _rem0))
                _progress(f"fetch phase bounded by max_seconds budget: {_overall:.1f}s")
            _jobs = [(str(_i), (lambda _u=u: _bounded_fetch(_u))) for _i, u in enumerate(selected)]
            _done, _ = fanout_bounded(
                _jobs,
                timeout_sec=float(_overall),
                on_error=lambda _k, _e: _omega_swallow("deep_research_fetch_future", _e),
            )
            for _k, _val in _done:
                slots[int(_k)] = _val
            for _i, _rec in enumerate(slots):
                if _rec is None:
                    _rec = {"ok": False, "url": selected[_i], "requested_url": selected[_i], "title": "", "text": "", "error": "timeout_5s_per_page"}
                full_bodies.append(_rec)
    _progress("synthesis starting")
    bayesian = _bayesian_posterior(q, hyps, supporting, contradicting, paths=p)
    from omega_core.tx_gate import audit_research_lanes
    lane_audit = audit_research_lanes(discovered)
    research_plan: dict[str, Any] = {}
    lineage_summary: dict[str, Any] = {
        "total_documents": len(discovered),
        "independent_lines_count": len(discovered),
        "syndicated_duplicates_collapsed": 0,
    }
    try:
        from omega_core.research_institution import deduplicate_evidence_lineage, plan_research_problem

        research_plan = plan_research_problem(q)
        if discovered:
            _lin = deduplicate_evidence_lineage(discovered)
            lineage_summary = {
                "total_documents": int(_lin.get("total_documents", len(discovered))),
                "independent_lines_count": int(_lin.get("independent_lines_count", len(discovered))),
                "syndicated_duplicates_collapsed": int(_lin.get("syndicated_duplicates_collapsed", 0)),
            }
    except Exception as _exc:
        _omega_swallow("deep_research_institution", _exc, hot=True)
    return {
        "ok": True,
        "question": q,
        "mode": str(mode).upper(),
        "sources_count": len(discovered),
        "indexes_hit": indexes_hit,
        "supporting": supporting,
        "contradicting": contradicting,
        "full_bodies": full_bodies,
        "bayesian": bayesian,
        "decision1": decision1,
        "research_plan": research_plan,
        "lineage_summary": lineage_summary,
        "lane_audit": {
            "ok": lane_audit["ok"],
            "status": lane_audit["status"],
            "lanes": lane_audit["lanes"],
            "survivor_count": lane_audit["survivor_count"],
            "dropped_seo": lane_audit["dropped_seo"],
            "dropped_stale": lane_audit["dropped_stale"],
        },
        "max_seconds": max_seconds,
        "timed_out": bool(_deadline is not None and time.monotonic() > _deadline),
        "ms": round((time.monotonic() - t0) * 1000.0, 1),
    }


def retrieve_structured_document(
    source: str,
    query: str,
    *,
    top_k: int = 3,
    follow_cross_refs: bool = True,
) -> dict[str, Any]:
    """Retrieve exact trie-verified sections from a structured document path or text via StructureAwareRetriever."""
    from omega_core.research_institution import StructureAwareRetriever

    expanded = os.path.expanduser(source)
    if os.path.isfile(expanded):
        with open(expanded, encoding="utf-8", errors="replace") as fh:
            doc_text = fh.read()
        source_id = os.path.basename(expanded)
    else:
        doc_text = source
        source_id = "inline_document"
    retriever = StructureAwareRetriever(doc_text, source_id=source_id)
    return retriever.retrieve(query, top_k=top_k, follow_cross_refs=follow_cross_refs)
