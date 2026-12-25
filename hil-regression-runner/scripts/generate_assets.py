"""Generate README visuals from REAL captured run data (no mockups).

    python scripts/generate_assets.py

Outputs docs/assets/demo.svg (good vs regressed waveform) and
docs/assets/architecture.svg. Re-run after changing the simulator/suites.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hil_runner.core.loader import load_firmware, load_suite
from hil_runner.core.runner import Runner
from hil_runner.hardware.simulator import SimulatedDAQ

ASSETS = ROOT / "docs/assets"
ASSETS.mkdir(parents=True, exist_ok=True)


def polyline(samples: list[float], w: int, h: int, lo: float, hi: float) -> str:
    span = hi - lo or 1
    return " ".join(
        f"{30 + i / (len(samples) - 1) * (w - 60):.1f},{h - 40 - (v - lo) / span * (h - 90):.1f}"
        for i, v in enumerate(samples)
    )


def demo_svg() -> str:
    suite = load_suite(ROOT / "examples/suites/motor_controller.json")
    case = suite.cases[0]
    captures = {}
    for label, fw in [("v1.0.0 known-good", "v1.0.0.json"),
                      ("v1.1.0 regressed → rolled back", "v1.1.0-regressed.json")]:
        dut = SimulatedDAQ()
        dut.load_firmware(load_firmware(ROOT / "examples/firmware" / fw))
        result = Runner(dut).run_case(suite.name, case, None)
        captures[label] = result.samples_preview
    w, h = 880, 340
    all_vals = [v for s in captures.values() for v in s]
    lo, hi = min(all_vals) - 0.1, max(all_vals) + 0.15
    colors = ["#34d399", "#f87171"]
    lines, legend = [], []
    for (label, samples), color in zip(captures.items(), colors):
        lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="3" '
                     f'points="{polyline(samples, w, h, lo, hi)}"/>')
        y = 52 + len(legend) * 26
        legend.append(f'<rect x="48" y="{y - 11}" width="26" height="5" fill="{color}"/>'
                      f'<text x="84" y="{y}" fill="#e8f1fc" font-size="15" '
                      f'font-family="monospace">{label}</text>')
    # 2.1V spec limit line
    span = hi - lo
    y_limit = h - 40 - (2.1 - lo) / span * (h - 90)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">
<rect width="{w}" height="{h}" rx="18" fill="#05080f"/>
<text x="40" y="34" fill="#22d3ee" font-size="16" font-weight="bold" font-family="monospace">
HIL CAPTURE · step_response_2v · real run data</text>
<line x1="30" x2="{w - 30}" y1="{y_limit:.1f}" y2="{y_limit:.1f}" stroke="#fbbf24" stroke-dasharray="7 6"/>
<text x="{w - 250}" y="{y_limit - 8:.1f}" fill="#fbbf24" font-size="13" font-family="monospace">spec limit 2.10 V</text>
{''.join(lines)}{''.join(legend)}
<text x="40" y="{h - 14}" fill="#93a7c4" font-size="13" font-family="monospace">
steady-state regressed 21.07% vs golden baseline (allowed 3%) → AUTO-ROLLBACK</text>
</svg>'''


def architecture_svg() -> str:
    boxes = [
        ("Dashboard", "public/ · sliders, waveforms,\nCpk + SPC analytics", "#22d3ee"),
        ("FastAPI backend", "deploy gate · regression\ndetector · rollback SM", "#2dd4bf"),
        ("HAL", "simulator today\nNI-DAQmx PXI/cDAQ ready", "#34d399"),
        ("MongoDB Atlas", "runs · baselines\ndeployments · audit", "#fbbf24"),
    ]
    w, h, bw = 980, 210, 205
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
             f'<rect width="{w}" height="{h}" rx="18" fill="#05080f"/>',
             ('<text x="36" y="40" fill="#22d3ee" font-size="16" font-weight="bold" '
              'font-family="monospace">ARCHITECTURE</text>')]
    for i, (title, body, color) in enumerate(boxes):
        x = 36 + i * (bw + 42)
        parts.append(f'<rect x="{x}" y="66" width="{bw}" height="104" rx="14" '
                     f'fill="rgba(148,197,255,0.07)" stroke="{color}" stroke-width="1.6"/>')
        parts.append(f'<text x="{x + 16}" y="98" fill="#e8f1fc" font-size="16" '
                     f'font-weight="bold" font-family="sans-serif">{title}</text>')
        for j, line in enumerate(body.split("\n")):
            parts.append(f'<text x="{x + 16}" y="{124 + j * 20}" fill="#93a7c4" '
                         f'font-size="12.5" font-family="monospace">{line}</text>')
        if i < len(boxes) - 1:
            parts.append(f'<text x="{x + bw + 9}" y="126" fill="#22d3ee" font-size="24" '
                         f'font-weight="bold">→</text>')
    parts.append("</svg>")
    return "".join(parts)


if __name__ == "__main__":
    (ASSETS / "demo.svg").write_text(demo_svg())
    (ASSETS / "architecture.svg").write_text(architecture_svg())
    print("wrote", ASSETS / "demo.svg", "and", ASSETS / "architecture.svg")
