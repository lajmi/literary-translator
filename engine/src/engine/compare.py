"""Compare models and batch sizes on one chapter, producing a Markdown report.

Read-only with respect to the project: it reads the chapter's source segments
and never writes to the database. Each (model, batch size, examples on/off) is one
"run" through the same pipeline core as ``engine translate``.

When the chapter has approved segments, every run is scored by its edit rate
against the approved text (character edit distance / length of the approved
text): the experiment of Phase 5 compares runs with and without examples on an
already approved chapter, whose own segments are hidden from retrieval.
"""

from __future__ import annotations

import html
import string
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import product

from engine.memory.context import DEFAULT_BUDGET, Memory
from engine.memory.examples import ExampleFinder
from engine.memory.learning import edit_distance
from engine.pipeline import Progress, chapter_examples, translate_segments
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import Segment


@dataclass
class Run:
    label: str
    model: str
    batch_size: int
    examples: bool = False  # approved translations of similar paragraphs injected
    examples_used: int = 0  # examples found over all requests (before budget trimming)
    texts: dict[int, str] = field(default_factory=dict)  # position -> translation
    errors: dict[int, str] = field(default_factory=dict)  # position -> error
    skipped: set[int] = field(default_factory=set)  # copied as-is
    warnings: dict[int, list[str]] = field(default_factory=dict)  # position -> missing forms
    gender: dict[int, list[str]] = field(default_factory=dict)  # position -> wrong-gender names
    gender_detected: int = 0  # segments with a gender problem before the retry
    retries: int = 0
    requests: int = 0
    fallback_batches: int = 0
    eval_tokens: int = 0
    seconds: float = 0.0  # generation time reported by Ollama
    tokens_per_second: float = 0.0
    wall_seconds: float = 0.0  # includes prompt processing and model loading

    def distances(self, finals: dict[int, str]) -> dict[int, int]:
        """Edit distance to the approved text, per translated approved position."""
        return {
            pos: edit_distance(self.texts[pos], final)
            for pos, final in finals.items()
            if pos in self.texts and pos not in self.skipped
        }

    def edit_rate(self, finals: dict[int, str]) -> float | None:
        """Total edit distance / total length of the approved texts compared."""
        dist = self.distances(finals)
        length = sum(len(finals[p]) for p in dist)
        return sum(dist.values()) / length if length else None


@dataclass
class Comparison:
    chapter_title: str
    chapter_id: int
    segments: list[Segment]
    runs: list[Run]
    num_ctx: int
    temperature: float
    memory_note: str = ""  # e.g. "12 characters, 30 terms, 4 style rules"
    created_at: datetime = field(default_factory=datetime.now)
    finals: dict[int, str] = field(default_factory=dict)  # position -> approved text
    examples_note: str = ""  # e.g. "312 approved segments indexed, threshold 0.75"


def _escape(text: str) -> str:
    """Escape for HTML text content. Quotes are left as-is (quote=False) so
    apostrophes and quotation marks stay readable in the raw Markdown."""
    return html.escape(text, quote=False)


def _label(i: int) -> str:
    return string.ascii_uppercase[i] if i < 26 else f"R{i + 1}"


async def run_comparison(
    segments: Sequence[Segment],
    models: Sequence[str],
    batch_sizes: Sequence[int],
    client_for: Callable[[str], OllamaClient],
    on_event: Callable[[Run, Progress], None] | None = None,
    memory: Memory | None = None,
    context_budget: int = DEFAULT_BUDGET,
    examples_modes: Sequence[bool] = (False,),
    finder: ExampleFinder | None = None,
) -> list[Run]:
    """Translate ``segments`` once per (model, batch size, examples mode), models
    outermost so each model is loaded only once. Raises if a model is not
    available. Examples need ``memory`` and ``finder``."""
    for model in models:
        await client_for(model).check()
    if any(examples_modes) and (finder is None or memory is None):
        raise ValueError("runs with examples need the novel memory and an example finder")
    runs: list[Run] = []
    for model in models:
        client = client_for(model)
        for batch_size, with_examples in product(batch_sizes, examples_modes):
            run = Run(_label(len(runs)), model, batch_size, with_examples)
            find = chapter_examples(finder, {}) if with_examples and finder else None

            async def counted(group, run=run, find=find):
                found = await find(group)
                run.examples_used += len(found)
                return found

            started = time.perf_counter()
            async for ev in translate_segments(
                client,
                segments,
                batch_size=batch_size,
                memory=memory,
                context_budget=context_budget,
                examples=counted if find else None,
            ):
                if ev.event == "segment":
                    run.texts[ev.position] = ev.text
                    if ev.warnings:
                        run.warnings[ev.position] = ev.warnings
                    if ev.gender:
                        run.gender[ev.position] = ev.gender
                    if ev.skipped:
                        run.skipped.add(ev.position)
                elif ev.event == "failed":
                    run.errors[ev.position] = ev.error
                elif ev.event == "group" and ev.fallback:
                    run.fallback_batches += 1
                elif ev.event == "done":
                    run.requests = ev.requests
                    run.retries = ev.retries
                    run.gender_detected = ev.gender_detected
                    run.eval_tokens = ev.eval_tokens
                    run.seconds = ev.seconds
                    run.tokens_per_second = ev.tokens_per_second
                if on_event:
                    on_event(run, ev)
            run.wall_seconds = time.perf_counter() - started
            runs.append(run)
    return runs


def render_markdown(c: Comparison) -> str:
    """Report: settings, a summary table, then every segment with each run's output."""
    positions = [s.index for s in c.segments]
    span = f"{positions[0]}–{positions[-1]}" if positions else "none"
    skipped = len(c.runs[0].skipped) if c.runs else 0
    lines = [
        f"# Translation comparison: {c.chapter_title}",
        "",
        f"- Chapter id: {c.chapter_id}; segments {span} ({len(positions)} segments, "
        f"{skipped} copied as-is)",
        f"- Generated: {c.created_at:%Y-%m-%d %H:%M}",
        f"- Settings: num_ctx {c.num_ctx}, temperature {c.temperature}",
        f"- Novel memory: {c.memory_note or 'not used'}",
        f"- Examples: {c.examples_note or 'not used'}",
        f"- Approved segments to score against: {len(c.finals)}",
        "",
        "## Summary",
        "",
        "| Run | Model | Batch size | Examples | Edit rate vs approved | Requests "
        "| Fallback batches | Failed | Glossary warnings "
        "| Gender errors before retry | Gender warnings | Retries | Gen tokens | Gen time (s) "
        "| tok/s | Wall time (s) |",
        "|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in c.runs:
        rate = r.edit_rate(c.finals)
        lines.append(
            f"| {r.label} | `{r.model}` | {r.batch_size} "
            f"| {f'on ({r.examples_used} found)' if r.examples else 'off'} "
            f"| {'—' if rate is None else f'{rate:.1%}'} "
            f"| {r.requests} | {r.fallback_batches} "
            f"| {len(r.errors)} | {len(r.warnings)} | {r.gender_detected} | {len(r.gender)} "
            f"| {r.retries} | {r.eval_tokens} "
            f"| {r.seconds:.1f} | {r.tokens_per_second:.1f} "
            f"| {r.wall_seconds:.1f} |"
        )
    lines += [
        "",
        "Edit rate vs approved: character edit distance from the run's translation to the "
        "approved text, divided by the length of the approved text (lower is closer). "
        "Gen time and tok/s are Ollama's generation stats. Wall time also includes "
        "prompt processing, fallback retries and model loading (the first run of a model "
        "pays the load).",
        "",
        "## Segments",
        "",
    ]
    for seg in c.segments:
        lines += [
            f"### #{seg.index} · {seg.kind}",
            "",
            f"<blockquote>{_escape(seg.text)}</blockquote>",
            "",
        ]
        if c.runs and seg.index in c.runs[0].skipped:
            lines += ["*Copied as-is (not sent to the model).*", ""]
            continue
        if seg.index in c.finals:
            lines += ["**Approved**", "", f'<p dir="rtl">{_escape(c.finals[seg.index])}</p>', ""]
        for r in c.runs:
            mode = " · examples" if r.examples else ""
            dist = r.distances(c.finals).get(seg.index)
            delta = f" · distance {dist}" if dist is not None else ""
            lines.append(f"**{r.label}** · `{r.model}` · batch {r.batch_size}{mode}{delta}")
            lines.append("")
            if seg.index in r.errors:
                lines.append(f"*Failed:* {_escape(r.errors[seg.index])}")
            else:
                lines.append(f'<p dir="rtl">{_escape(r.texts.get(seg.index, ""))}</p>')
                if seg.index in r.warnings:
                    lines += ["", f"⚠ missing: {', '.join(r.warnings[seg.index])}"]
                if seg.index in r.gender:
                    lines += ["", f"⚠ gender: {', '.join(r.gender[seg.index])}"]
            lines.append("")
    return "\n".join(lines)
