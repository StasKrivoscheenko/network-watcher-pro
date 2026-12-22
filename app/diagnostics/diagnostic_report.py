"""Export of diagnostic results."""

from __future__ import annotations

from dataclasses import asdict
from html import escape
from pathlib import Path

from app import APP_NAME
from app.diagnostics.diagnostic_engine import DiagnosticRun
from app.services.export_service import write_json
from app.services.formatting import when


def to_text(run: DiagnosticRun) -> str:
    lines = [f"{APP_NAME}: diagnostic results", f"{run.mode}, {when(run.timestamp)}", ""]
    for n, f in enumerate(run.findings, 1):
        lines += [f"{n}. {f.title}", f"   Severity: {f.severity}. Confidence: {f.confidence}.", f"   {f.explanation}", f"   Suggestion: {f.suggestion}"]
        lines += [f"   Evidence: {e}" for e in f.evidence]
        if f.uncertainty:
            lines.append(f"   Uncertainty: {f.uncertainty}")
        lines.append("")
    return "\n".join(lines)


def export_diagnostics(run: DiagnosticRun, path: Path) -> None:
    if path.suffix.lower() == ".json":
        write_json(path, asdict(run))
    elif path.suffix.lower() == ".html":
        path.write_text(f"<!DOCTYPE html><meta charset='utf-8'><title>Diagnostic results</title><pre style='font:14px Segoe UI;white-space:pre-wrap'>{escape(to_text(run))}</pre>", encoding="utf-8")
    else:
        path.write_text(to_text(run), encoding="utf-8")
