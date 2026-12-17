"""Render the architecture page's hand-drawn diagrams to SVG files under docs/src/images.

Mermaid lays out small graphs well and dense ones badly, so the four diagrams that carry the most
structure are drawn here, on a fixed grid, in the site's palette: purple for the control plane,
teal for the data plane, amber for hardware, and blue for what the user brings.

    python scripts/render_diagrams.py          rewrite the SVG files
    python scripts/render_diagrams.py --check  fail when a file differs from what this script draws
"""

import argparse
import itertools
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from xml.sax.saxutils import escape

IMAGES = Path(__file__).parent.parent / "docs" / "src" / "images"
FONT = "Inter, Roboto, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
INK = "#1f2328"
MUTED = "#57606a"
LINE = "#57606a"

Tone = Literal["neutral", "cp", "dp", "hw", "you", "inside", "good", "bad", "later"]


@dataclass(frozen=True)
class Palette:
    band_fill: str
    band_stroke: str
    label: str
    card_stroke: str
    chip_fill: str
    chip_ink: str


TONES: dict[Tone, Palette] = {
    "neutral": Palette("#f6f8fa", "#d0d7de", MUTED, "#8c959f", "#f6f8fa", INK),
    "cp": Palette("#faf5ff", "#c7a3e6", "#5b089b", "#5b089b", "#f3e8fd", "#41066e"),
    "dp": Palette("#eef8f6", "#8fd1c4", "#00695c", "#00796b", "#e0f2f1", "#004d40"),
    "hw": Palette("#fff8ec", "#f0c27a", "#9a5b00", "#b26a00", "#fff4e0", "#6b3f00"),
    "you": Palette("#f4f8ff", "#a8c7fa", "#1a56c4", "#1a73e8", "#e8f0fe", "#0b3d91"),
    "inside": Palette("#fffaf0", "#f0c27a", "#9a5b00", "#b26a00", "#fff4e0", "#6b3f00"),
    "good": Palette("#e6f4ea", "#2e7d32", "#1b5e20", "#2e7d32", "#e6f4ea", "#1b5e20"),
    "bad": Palette("#fdecea", "#c62828", "#b71c1c", "#c62828", "#fdecea", "#b71c1c"),
    "later": Palette("#ffffff", "#8c959f", MUTED, "#8c959f", "#ffffff", MUTED),
}


@dataclass
class Canvas:
    """An SVG drawing. Shapes are painted in call order, and arrows are painted last, on top."""

    width: int
    height: int
    title: str
    description: str
    shapes: list[str] = field(default_factory=list)
    arrows: list[str] = field(default_factory=list)

    def text(
        self,
        x: float,
        y: float,
        s: str,
        *,
        size: int = 12,
        weight: int = 400,
        fill: str = MUTED,
        anchor: Literal["start", "middle", "end"] = "start",
        spacing: float = 0,
    ) -> None:
        tracking = f' letter-spacing="{spacing}"' if spacing else ""
        self.shapes.append(
            f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}"{tracking}>{escape(s)}</text>'
        )

    def rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        fill: str,
        stroke: str,
        radius: float = 10,
        dashed: bool = False,
    ) -> None:
        dash = ' stroke-dasharray="5 4"' if dashed else ""
        self.shapes.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="1.2"{dash}/>'
        )

    def band(self, x: float, y: float, w: float, h: float, label: str, tone: Tone) -> None:
        p = TONES[tone]
        self.rect(x, y, w, h, fill=p.band_fill, stroke=p.band_stroke, radius=14)
        self.text(x + 16, y + 22, label.upper(), size=11, weight=700, fill=p.label, spacing=1.2)

    def card(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        lines: Sequence[str] = (),
        *,
        tone: Tone = "neutral",
        fill: str = "#ffffff",
    ) -> None:
        p = TONES[tone]
        later = tone == "later"
        self.rect(x, y, w, h, fill=fill, stroke=p.card_stroke, dashed=later)
        block = 18 + 17 * len(lines)
        top = y + (h - block) / 2 + 14
        self.text(
            x + w / 2,
            top,
            title,
            size=14,
            weight=600,
            fill=MUTED if later else INK,
            anchor="middle",
        )
        for i, line in enumerate(lines):
            self.text(x + w / 2, top + 19 + 17 * i, line, anchor="middle")

    def store(self, x: float, y: float, w: float, h: float, title: str, line: str) -> None:
        ry = 8
        self.shapes.append(
            f'<path d="M{x},{y + ry} a{w / 2},{ry} 0 0,0 {w},0 a{w / 2},{ry} 0 0,0 {-w},0 '
            f'v{h - 2 * ry} a{w / 2},{ry} 0 0,0 {w},0 v{-(h - 2 * ry)}" '
            f'fill="#f6f8fa" stroke="{MUTED}" stroke-width="1.2"/>'
        )
        self.text(x + w / 2, y + h / 2 + 4, title, size=14, weight=600, fill=INK, anchor="middle")
        self.text(x + w / 2, y + h / 2 + 22, line, anchor="middle")

    def chip(self, x: float, y: float, w: float, label: str, tone: Tone) -> None:
        p = TONES[tone]
        self.rect(
            x, y, w, 26, fill=p.chip_fill, stroke=p.card_stroke, radius=13, dashed=tone == "later"
        )
        self.text(x + w / 2, y + 17, label, weight=500, fill=p.chip_ink, anchor="middle")

    def arrow(self, *points: tuple[float, float], color: str = LINE, dashed: bool = False) -> None:
        dash = ' stroke-dasharray="4 4"' if dashed else ""
        marker = "head-bad" if color == TONES["bad"].card_stroke else "head"
        path = " L".join(f"{x},{y}" for x, y in points)
        self.arrows.append(
            f'<path d="M{path}" fill="none" stroke="{color}" stroke-width="1.6" '
            f'stroke-linejoin="round" marker-end="url(#{marker})"{dash}/>'
        )

    def line(self, *points: tuple[float, float], color: str = LINE) -> None:
        path = " L".join(f"{x},{y}" for x, y in points)
        self.arrows.append(f'<path d="M{path}" fill="none" stroke="{color}" stroke-width="1.6"/>')

    def svg(self) -> str:
        heads = "".join(
            f'<marker id="{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
            f'markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{color}"/></marker>'
            for name, color in (("head", LINE), ("head-bad", TONES["bad"].card_stroke))
        )
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.width} {self.height}" '
            f'width="{self.width}" height="{self.height}" font-family="{FONT}" role="img" '
            f'aria-labelledby="title desc">'
            f'<title id="title">{escape(self.title)}</title>'
            f'<desc id="desc">{escape(self.description)}</desc>'
            f"<defs>{heads}</defs>"
            f'<rect width="{self.width}" height="{self.height}" rx="12" fill="#ffffff"/>'
            + "".join(self.shapes)
            + "".join(self.arrows)
            + "</svg>\n"
        )


def columns(left: float, right: float, count: int, gap: float = 24) -> list[tuple[float, float]]:
    """Split [left, right] into `count` equal columns, returning each column's x and width."""
    width = (right - left - gap * (count - 1)) / count
    return [(left + i * (width + gap), width) for i in range(count)]


def architecture() -> Canvas:
    c = Canvas(
        1200,
        884,
        "SwiftArena architecture on AWS",
        "People and tools reach the control plane's API. The control plane holds the evaluators, "
        "scheduler, leaderboard, and model gateway to Amazon Bedrock, with Amazon S3 and "
        "DynamoDB. The scheduler creates JobSets through Kueue on Amazon EKS: a model "
        "deployment and an evaluator per engine stage. Evaluators upload reports to S3. The "
        "pools run on EC2 instances with NVIDIA GPUs and on Trn2 instances, with Inferentia 2 "
        "later.",
    )
    three = columns(36, 1164, 3)
    four = columns(36, 1164, 4)

    c.band(20, 20, 1160, 100, "People and tools", "neutral")
    for (x, w), (title, line) in zip(
        three,
        [
            ("Browser UI", "campaigns, experiments, leaderboard"),
            ("CLI and API clients", "swiftarena campaign, plugin push"),
            ("Outside proposers", "OpenEvolve, ShinkaEvolve, scripts"),
        ],
        strict=True,
    ):
        c.card(x, 52, w, 54, title, [line])
        c.arrow((x + w - 60, 106), (x + w - 60, 180))
    c.text(730, 146, "HTTPS through an internal ALB, OIDC login")

    c.band(20, 150, 1160, 270, "Control plane  ·  decides what runs", "cp")
    c.rect(36, 182, 1128, 44, fill="#5b089b", stroke="#5b089b")
    c.text(
        600,
        209,
        "API and UI   ·   FastAPI   ·   OIDC for people   ·   client credentials for machines"
        "   ·   pod-bound tokens for workers",
        size=13,
        weight=500,
        fill="#ffffff",
        anchor="middle",
    )
    for (x, w), (title, line) in zip(
        four,
        [
            ("Evaluator service", "two axes: accuracy and performance"),
            ("Scheduler", "tasks, budgets, leases, retries"),
            ("Leaderboard", "notebook, lineage, verified wins only"),
            ("Model gateway", "Amazon Bedrock, metered per session"),
        ],
        strict=True,
    ):
        c.card(x, 244, w, 70, title, [line], tone="cp")
    c.store(four[0][0], 332, four[0][1], 72, "Amazon S3", "reports, traces, plugins")
    c.store(four[2][0], 332, four[2][1], 72, "Amazon DynamoDB", "campaigns, tasks, sessions")

    sched_x = four[1][0] + four[1][1] / 2
    c.arrow((sched_x, 314), (sched_x, 448))
    c.text(sched_x + 10, 440, "create JobSets")
    c.rect(324, 450, 716, 44, fill="#ffffff", stroke=MUTED)
    c.text(
        682,
        477,
        "Amazon EKS   ·   Kueue and JobSet   ·   a LocalQueue per campaign",
        size=13,
        weight=500,
        fill=INK,
        anchor="middle",
    )
    c.arrow((1110, 560), (1110, 316))
    c.text(1102, 442, "model calls", anchor="end")
    c.arrow((270, 558), (270, 406))
    c.text(262, 440, "reports, by", anchor="end")
    c.text(262, 456, "presigned URL", anchor="end")

    c.band(20, 524, 1160, 220, "Data plane  ·  EKS node pools", "dp")
    (bx, _), (cx, _), (dx, _) = three
    for x in (370, 600, 960):
        c.arrow((x, 494), (x, 558))
    for x, w in three:
        c.rect(x, 560, w, 166, fill="#ffffff", stroke=TONES["dp"].card_stroke)
    c.text(bx + 20, 586, "Benchmark pool  ·  one JobSet per stage", size=14, weight=600, fill=INK)
    c.chip(bx + 20, 600, 138, "model deployment", "inside")
    c.chip(bx + 166, 600, 86, "evaluator", "dp")
    c.chip(bx + 260, 600, 92, "kernel pod", "inside")
    for i, line in enumerate(
        [
            "whole GPUs on tainted nodes",
            "baseline and candidate interleaved on one device",
            "evaluator on the same node: accuracy and perf",
            "model deployments have no egress",
        ]
    ):
        c.text(bx + 20, 650 + 19 * i, line)
    c.text(cx + 20, 586, "Compile pool  ·  CPU", size=14, weight=600, fill=INK)
    c.chip(cx + 20, 600, 60, "static", "dp")
    for i, line in enumerate(["diff checks and class limits", "no candidate code runs here"]):
        c.text(cx + 20, 650 + 19 * i, line)
    c.text(dx + 20, 586, "Dev pool  ·  researcher sessions", size=14, weight=600, fill=INK)
    c.chip(dx + 20, 600, 104, "Claude Code", "you")
    c.chip(dx + 132, 600, 70, "Codex", "you")
    c.chip(dx + 210, 600, 112, "your plugins", "you")
    c.chip(dx + 20, 634, 124, "swiftarena-lab", "cp")
    c.chip(dx + 152, 634, 98, "integration", "dp")
    for i, line in enumerate(["egress to the API and gateway only", "whole devices"]):
        c.text(dx + 20, 688 + 19 * i, line)

    c.band(20, 774, 1160, 90, "Hardware  ·  EC2 instances, whole devices", "hw")
    for (x, w), label, tone in zip(
        four,
        [
            "P5, P5e, P6  ·  H100, H200, B200",
            "G6e  ·  L40S",
            "Trn2  ·  Trainium 2",
            "Inf2  ·  later",
        ],
        ["hw", "hw", "hw", "later"],
        strict=True,
    ):
        later = tone == "later"
        c.rect(x, 808, w, 44, fill="#ffffff", stroke=TONES["hw"].card_stroke, dashed=later)
        c.text(
            x + w / 2,
            835,
            label,
            size=13,
            weight=500,
            fill=MUTED if later else INK,
            anchor="middle",
        )
    return c


def plugins() -> Canvas:
    c = Canvas(
        1200,
        560,
        "What you bring and what the platform runs",
        "You bring a researcher spec, plugins, and optionally your own agent. The scheduler starts "
        "the researcher pod from the spec, and object storage mounts the pushed plugins read-only. "
        "The agent in the pod calls models through the metered gateway and submits experiments to "
        "the evaluators.",
    )
    four = columns(36, 1164, 4)
    c.band(20, 20, 1160, 120, "You bring", "you")
    (x1, w1), (x2, w2), (x3, w3), (x4, w4) = four
    c.card(x1, 52, w1, 70, "Researcher spec", ["agent, model, instructions"], tone="you")
    c.card(
        x2,
        52,
        w2,
        70,
        "Plugins",
        ["skills, subagents, commands,", "hooks, local MCP servers"],
        tone="you",
    )
    c.card(
        x3,
        52,
        w3,
        70,
        "Your own agent",
        ["optional: a Researcher that", "passes its contract suite"],
        tone="you",
    )
    c.card(
        x4,
        52,
        w4,
        70,
        "Budgets and goal",
        ["tokens, device hours,", "metric, minimum effect"],
        tone="you",
    )

    c.band(20, 180, 1160, 120, "The platform runs", "cp")
    c.card(x1, 212, w1, 70, "Scheduler", ["devices, budgets, deadlines"], tone="cp")
    c.store(x2, 212, w2, 72, "Amazon S3", "plugins, pinned by digest")
    c.card(x3, 212, w3, 70, "Model gateway", ["key per session, metered"], tone="cp")
    c.card(x4, 212, w4, 70, "Evaluators and leaderboard", ["verdicts, reports, lineage"], tone="cp")

    c.arrow((x1 + w1 - 60, 122), (x1 + w1 - 60, 210))
    c.arrow((x2 + w2 / 2, 122), (x2 + w2 / 2, 210))
    c.text(x2 + w2 / 2 + 10, 166, "plugin push")
    c.arrow((x4 + w4 / 2, 122), (x4 + w4 / 2, 210))

    c.band(20, 340, 1160, 200, "Researcher pod", "dp")
    c.rect(36, 372, 1128, 150, fill="#ffffff", stroke=TONES["dp"].card_stroke)
    c.text(60, 402, "Claude Code or Codex", size=16, weight=600, fill=INK)
    c.text(
        60,
        424,
        "runs headless on its own device, in the dev pool, with egress to the API and the "
        "gateway only",
    )
    c.chip(60, 446, 220, "your plugins  ·  read-only", "you")
    c.chip(292, 446, 228, "swiftarena-lab  ·  built in", "cp")
    c.chip(532, 446, 210, "engine source at the pin", "neutral")
    c.text(
        60,
        500,
        "swiftarena lab: bench · profile · submit · show · notebook · leaderboard · report-problem",
    )

    c.arrow((x1 + w1 - 60, 282), (x1 + w1 - 60, 370))
    c.text(x1 + w1 - 70, 326, "starts the session", anchor="end")
    c.arrow((x2 + w2 / 2, 284), (x2 + w2 / 2, 370))
    c.text(x2 + w2 / 2 + 10, 326, "mounted read-only")
    c.arrow((x3 + w3 / 2, 370), (x3 + w3 / 2, 284))
    c.text(x3 + w3 / 2 + 10, 326, "model calls")
    c.arrow((x4 + w4 / 2, 370), (x4 + w4 / 2, 284))
    c.text(x4 + w4 / 2 + 10, 326, "lab submit")
    return c


def evaluator_ladder() -> Canvas:
    c = Canvas(
        1200,
        372,
        "The evaluators' stage ladder",
        "A submitted experiment runs static, correctness, and micro, which can reject but never "
        "accept, then integration, e2e, attribution, and confirm, which are measured from outside "
        "the engine. Any stage can reject it. A candidate that passes confirm is verified, and "
        "promotion comes later.",
    )
    stages: list[tuple[str, str, str, str, Tone]] = [
        ("static", "diff, paths,", "class limits", "compile pool", "dp"),
        ("correctness", "hidden inputs,", "anti-cheat", "bench pool", "inside"),
        ("micro", "interleaved A/B,", "noise bar", "bench pool", "inside"),
        ("integration", "pinned engine,", "accuracy gate", "dev pool", "dp"),
        ("e2e", "serving bench", "on the trace", "bench pool", "dp"),
        ("attribution", "predicted vs", "measured gain", "control plane", "dp"),
        ("confirm", "fresh runs,", "second device", "another node", "dp"),
    ]
    start_w, end_w, gap = 92, 92, 14
    stage_w = (1200 - 40 - start_w - end_w - gap * 8) / 7
    xs = [20 + start_w + gap + i * (stage_w + gap) for i in range(7)]
    top, height = 76, 112

    filters_right = xs[2] + stage_w
    c.band(
        xs[0] - 8, 20, filters_right - xs[0] + 16, 182, "Cheap filters  ·  reject only", "inside"
    )
    c.band(
        xs[3] - 8,
        20,
        xs[6] + stage_w - xs[3] + 16,
        182,
        "Measured from outside the engine  ·  can verify",
        "dp",
    )

    c.card(20, top + 30, start_w, 52, "Submitted", tone="neutral", fill="#f6f8fa")
    for x, (name, line1, line2, where, tone) in zip(xs, stages, strict=True):
        p = TONES[tone]
        c.rect(x, top, stage_w, height, fill=p.chip_fill, stroke=p.card_stroke)
        c.text(x + stage_w / 2, top + 28, name, size=14, weight=600, fill=INK, anchor="middle")
        c.text(x + stage_w / 2, top + 50, line1, anchor="middle")
        c.text(x + stage_w / 2, top + 67, line2, anchor="middle")
        c.text(
            x + stage_w / 2,
            top + 96,
            where,
            size=11,
            weight=600,
            fill=p.label,
            anchor="middle",
            spacing=0.4,
        )
    end_x = xs[6] + stage_w + gap
    good = TONES["good"]
    c.rect(end_x, top + 30, end_w, 52, fill=good.chip_fill, stroke=good.card_stroke, radius=26)
    c.text(
        end_x + end_w / 2,
        top + 61,
        "Verified",
        size=14,
        weight=600,
        fill=good.label,
        anchor="middle",
    )
    c.card(end_x - 40, 244, end_w + 40, 52, "Promotion", ["shadow or canary, later"], tone="later")
    c.arrow((end_x + end_w / 2, top + 82), (end_x + end_w / 2, 242), dashed=True)

    c.arrow((20 + start_w, top + 56), (xs[0], top + 56))
    for left, right in itertools.pairwise(xs):
        c.arrow((left + stage_w, top + 56), (right, top + 56))
    c.arrow((xs[6] + stage_w, top + 56), (end_x, top + 56))

    bad = TONES["bad"]
    rail = 226
    for x in xs:
        c.line((x + stage_w / 2, top + height), (x + stage_w / 2, rail), color=bad.card_stroke)
    c.line((xs[0] + stage_w / 2, rail), (xs[6] + stage_w / 2, rail), color=bad.card_stroke)
    mid = (xs[0] + xs[6] + stage_w) / 2
    c.arrow((mid, rail), (mid, 254), color=bad.card_stroke)
    c.rect(mid - 210, 256, 420, 40, fill=bad.chip_fill, stroke=bad.card_stroke, radius=20)
    c.text(
        mid,
        281,
        "Rejected, no gain, or held for a person",
        size=13,
        weight=600,
        fill=bad.label,
        anchor="middle",
    )

    legend: list[tuple[float, Tone, str]] = [
        (20, "inside", "amber: the candidate's code runs in the process that measures it"),
        (560, "dp", "teal: a trusted container measures the engine from outside"),
    ]
    for x, tone, label in legend:
        p = TONES[tone]
        c.rect(x, 326, 16, 16, fill=p.chip_fill, stroke=p.card_stroke, radius=4)
        c.text(x + 24, 339, label)
    return c


def deployment() -> Canvas:
    c = Canvas(
        1200,
        720,
        "SwiftArena on AWS",
        "People reach the API through an internal ALB. In one VPC with private subnets, Amazon "
        "EKS runs the control plane in swiftarena-system, Kueue and JobSet, and one namespace per "
        "team, on EC2 node pools that Karpenter manages. Amazon S3, DynamoDB, SQS, Bedrock, ECR, "
        "Secrets Manager, and KMS stay private to the VPC. People and machines log in "
        "through Amazon Cognito or the owner's OIDC provider.",
    )
    c.card(36, 20, 220, 60, "People and machines", ["browser, CLI, API clients"])
    c.card(904, 20, 260, 60, "Amazon Cognito", ["or your own OIDC provider"], tone="you")

    c.rect(20, 104, 1160, 600, fill="#ffffff", stroke="#8c959f", radius=16)
    c.text(
        36,
        126,
        "AWS ACCOUNT  ·  ONE VPC, PRIVATE SUBNETS",
        size=11,
        weight=700,
        fill=MUTED,
        spacing=1.2,
    )
    c.rect(36, 140, 220, 36, fill="#ffffff", stroke=MUTED)
    c.text(
        146, 163, "Internal ALB  ·  inbound CIDRs", size=13, weight=500, fill=INK, anchor="middle"
    )
    c.arrow((146, 80), (146, 138))

    c.rect(36, 192, 1128, 330, fill="#ffffff", stroke=MUTED, radius=14)
    c.text(52, 214, "AMAZON EKS", size=11, weight=700, fill=MUTED, spacing=1.2)
    c.band(52, 226, 548, 182, "swiftarena-system", "cp")
    (ax, aw), (bx, bw) = columns(68, 584, 2, gap=16)
    c.card(ax, 258, aw, 60, "API and UI", ["FastAPI, presigns uploads"], tone="cp")
    c.card(bx, 258, bw, 60, "Scheduler", ["reconciler, reads SQS"], tone="cp")
    c.card(ax, 332, aw, 60, "Evaluator service", ["verdicts on two axes"], tone="cp")
    c.card(bx, 332, bw, 60, "Model gateway", ["Bedrock, metered"], tone="cp")
    c.arrow((240, 176), (240, 256))
    c.arrow((ax + aw - 40, 256), (ax + aw - 40, 92), (1034, 92), (1034, 82))
    c.text(700, 86, "verify tokens", anchor="middle")

    c.card(624, 258, 156, 60, "Kueue, JobSet", ["admission, fair share"])
    c.arrow((bx + bw, 288), (622, 288))

    c.band(804, 226, 344, 182, "One namespace per team", "dp")
    c.card(820, 258, 312, 60, "Engine stages", ["model deployment + evaluator"], tone="dp")
    c.card(820, 332, 312, 60, "Researcher sessions", ["egress to API and gateway only"], tone="dp")
    c.arrow((780, 288), (818, 288))

    c.band(52, 424, 1096, 84, "EC2 node pools  ·  Karpenter", "hw")
    for (x, w), label in zip(
        columns(68, 1132, 5, gap=14),
        [
            "P5, P6  ·  H100, B200",
            "G6e  ·  L40S",
            "Trn2  ·  Trainium 2",
            "CPU  ·  compile, system",
            "device plugins, clock lock",
        ],
        strict=True,
    ):
        c.rect(x, 456, w, 36, fill="#ffffff", stroke=TONES["hw"].card_stroke)
        c.text(x + w / 2, 479, label, size=12, weight=500, fill=INK, anchor="middle")

    c.band(36, 540, 1128, 148, "AWS services  ·  private, through VPC endpoints", "neutral")
    services = [
        ("Amazon S3", ["reports, plugins", "no public access"]),
        ("Amazon DynamoDB", ["campaign state", "PITR, protected"]),
        ("Amazon SQS", ["report events", "for the scheduler"]),
        ("Amazon ECR", ["images, pinned by digest"]),
        ("Amazon Bedrock", ["researcher models", "gateway role only"]),
        ("Secrets Manager", ["OIDC client secret"]),
        ("AWS KMS", ["keys for S3, DynamoDB"]),
    ]
    for (x, w), (title, lines) in zip(columns(52, 1148, 7, gap=12), services, strict=True):
        c.card(x, 574, w, 96, title, lines)
    return c


def collaboration() -> Canvas:
    c = Canvas(
        1200,
        324,
        "How researchers collaborate",
        "Researchers in one campaign read and write findings in a shared notebook, submit "
        "experiments that name their parents, and read the leaderboard. The evaluators run the "
        "experiments with hidden tests, seeds, and references that no researcher sees, and its "
        "verdicts feed the leaderboard.",
    )
    rows = [52, 132, 212]
    c.band(20, 20, 340, 284, "Researchers in one campaign", "you")
    for y, (title, line) in zip(
        rows,
        [
            ("Claude Code", "kernel specialist"),
            ("Codex", "serving-flag specialist"),
            ("OpenEvolve", "outside proposer"),
        ],
        strict=True,
    ):
        c.card(36, y, 308, 64, title, [line], tone="you")

    c.band(520, 20, 340, 284, "Shared in the control plane", "cp")
    c.store(536, rows[0], 308, 66, "Notebook", "findings, append-only")
    c.store(536, rows[1], 308, 66, "Experiments", "candidates with parent links")
    c.card(536, rows[2], 308, 64, "Leaderboard", ["verified results only"], tone="cp")

    bad = TONES["bad"]
    c.rect(940, 20, 240, 284, fill=bad.band_fill, stroke=bad.card_stroke, radius=14, dashed=True)
    c.text(956, 42, "EVALUATORS ONLY", size=11, weight=700, fill=bad.label, spacing=1.2)
    c.card(956, rows[1], 208, 64, "Evaluators", ["hidden tests, seeds,", "references"], tone="bad")
    c.text(1084, 262, "never enters a", anchor="middle")
    c.text(1084, 280, "researcher pod", anchor="middle")

    c.arrow((360, rows[0] + 26), (534, rows[0] + 26))
    c.arrow((534, rows[0] + 44), (362, rows[0] + 44))
    c.text(440, rows[0] + 18, "read and write findings", anchor="middle")
    c.arrow((360, rows[1] + 33), (534, rows[1] + 33))
    c.text(440, rows[1] + 25, "submit, naming parents", anchor="middle")
    c.arrow((534, rows[2] + 32), (362, rows[2] + 32))
    c.text(440, rows[2] + 24, "read verdicts", anchor="middle")
    c.arrow((844, rows[1] + 33), (954, rows[1] + 33))
    c.text(898, rows[1] + 25, "stage Jobs", anchor="middle")
    c.arrow((1000, rows[1] + 64), (1000, rows[2] + 32), (846, rows[2] + 32))
    c.text(898, rows[2] + 24, "verdicts", anchor="middle")
    return c


def scheduler() -> Canvas:
    c = Canvas(
        1200,
        384,
        "Scheduler and workers",
        "The scheduler reads tasks from DynamoDB, whose ids come from their inputs, and creates "
        "a JobSet in the campaign's Kueue LocalQueue. Kueue admits it through the team's "
        "ClusterQueue onto a pool's ResourceFlavor: the dev, benchmark, or compile pool. Workers "
        "renew leases, and reports arrive as S3 events.",
    )
    rows = [56, 136, 216]
    c.band(20, 20, 300, 284, "Control plane", "cp")
    c.store(36, rows[0], 268, 70, "Tasks in DynamoDB", "id from the input fingerprint")
    c.card(36, rows[2] - 20, 268, 70, "Scheduler", ["reconcile loop, leases"], tone="cp")
    c.arrow((170, rows[0] + 70), (170, rows[2] - 22))

    c.band(420, 20, 360, 284, "Kueue", "neutral")
    for y, (title, line) in zip(
        rows,
        [
            ("LocalQueue", "one per campaign"),
            ("ClusterQueue", "per team and work class"),
            ("ResourceFlavor", "one per pool"),
        ],
        strict=True,
    ):
        c.card(436, y, 328, 60, title, [line])
    c.arrow((600, rows[0] + 60), (600, rows[1] - 2))
    c.arrow((600, rows[1] + 60), (600, rows[2] - 2))
    c.arrow((304, rows[2] + 15), (400, rows[2] + 15), (400, rows[0] + 30), (434, rows[0] + 30))
    c.text(352, rows[2] + 7, "create JobSet", anchor="middle")

    c.band(860, 20, 320, 284, "Node pools", "dp")
    for y, (title, line) in zip(
        rows,
        [
            ("Dev pool", "researchers, integration"),
            ("Benchmark pool", "model deployment + evaluator"),
            ("Compile pool", "CPU, no network"),
        ],
        strict=True,
    ):
        c.card(876, y, 288, 60, title, [line], tone="dp")
    c.line((764, rows[2] + 30), (820, rows[2] + 30), (820, rows[0] + 30))
    for y in rows:
        c.arrow((820, y + 30), (874, y + 30))

    c.arrow((1020, 304), (1020, 344), (170, 344), (170, rows[2] + 52), dashed=True)
    c.text(
        600,
        336,
        "heartbeats and lease renewals; reports arrive as S3 events through SQS",
        anchor="middle",
    )
    return c


DIAGRAMS: dict[str, Callable[[], Canvas]] = {
    "architecture.svg": architecture,
    "plugins.svg": plugins,
    "collaboration.svg": collaboration,
    "scheduler.svg": scheduler,
    "evaluator-ladder.svg": evaluator_ladder,
    "deployment.svg": deployment,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--check", action="store_true", help="fail when a file is stale")
    args = parser.parse_args(argv)
    stale = []
    for name, draw in DIAGRAMS.items():
        path = IMAGES / name
        svg = draw().svg()
        if args.check:
            if not path.exists() or path.read_text() != svg:
                stale.append(name)
        else:
            path.write_text(svg)
    if stale:
        names = ", ".join(stale)
        print(f"Stale diagrams: {names}. Run python scripts/render_diagrams.py.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
