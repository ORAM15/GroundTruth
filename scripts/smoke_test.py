#!/usr/bin/env python3
"""Post-deploy smoke test for GroundTruth (issue #96, Phase 6a).

Synthetic data only. Runs a fixed, transfer-conscious sequence against a
deployed base URL and prints PASS/FAIL per check:

  1. health          GET  /health            -> 200 {"status": "ok"}
  2. ready           GET  /ready             -> 200 (evidence store answers)
  3. documents       GET  /api/v1/documents  -> 200 list
  4. upload          POST /api/v1/documents  -> small synthetic PDF stored
                     (content-addressed: reruns are duplicates, not copies)
  5. cited_query     POST /api/v1/query      -> ANSWERED, fact + citation
                     naming the synthetic document, scoped to it alone
  6. decline         POST /api/v1/query      -> ABSTAIN on an absent fact,
                     no citations invented
  7. scope_exclusion POST /api/v1/query      -> the smoke fact asked while
                     scoped to a *different* document must not be answered
                     from, or cite, the smoke document

Exit codes: 0 = every check passed, 1 = at least one check failed,
2 = usage/configuration error (no checks run). A check that cannot run
because an earlier one failed is reported FAIL, never skipped into a
false pass. The script sends no credentials and prints no response
bodies beyond short decision/status summaries, so its output is safe to
paste into an issue or chat.

Usage:
    python3 scripts/smoke_test.py --base-url https://groundtruth-nf8i.onrender.com
    GT_SMOKE_BASE_URL=https://... python3 scripts/smoke_test.py --json

Runbook: docs/operations/POST_DEPLOY_SMOKE.md
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

SMOKE_FILENAME = "gt_smoke_synthetic.pdf"
SMOKE_TITLE = "gt_smoke_synthetic"
SMOKE_FACT_CODE = "smoke-orchid-4815"
SMOKE_QUESTION = "What is the GroundTruth smoke beacon code?"
ABSENT_QUESTION = "What is the GroundTruth smoke submarine captain's birthday?"
CHECK_NAMES = (
    "health",
    "ready",
    "documents",
    "upload",
    "cited_query",
    "decline",
    "scope_exclusion",
)

# transport(method, url, body_bytes|None, headers, timeout) -> (status, parsed_json|None)
Transport = Callable[[str, str, bytes | None, dict[str, str], float], tuple[int, Any]]


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


@dataclass
class SmokeReport:
    base_url: str
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.results) == len(CHECK_NAMES) and all(r.passed for r in self.results)

    def add(self, name: str, passed: bool, detail: str) -> bool:
        self.results.append(CheckResult(name, passed, detail))
        return passed

    def fail_remaining(self, reason: str) -> None:
        done = {r.name for r in self.results}
        for name in CHECK_NAMES:
            if name not in done:
                self.results.append(CheckResult(name, False, f"not run: {reason}"))


def synthetic_pdf_bytes(code: str = SMOKE_FACT_CODE, noun: str = "beacon") -> bytes:
    """One-page synthetic PDF carrying the smoke fact (deterministic, so
    the content-addressed store treats reruns as duplicates)."""
    lines = [
        "GroundTruth post-deploy smoke document (synthetic).",
        f"The GroundTruth smoke {noun} code is {code}.",
        "This document exists only to prove upload, retrieval, citation,",
        "decline and scope behaviour after a deploy. It is not real data.",
    ]
    stream = "BT /F1 12 Tf 72 720 Td 16 TL " + " ".join(
        f"({line}) Tj T*" for line in lines
    ) + " ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
         b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream.encode() + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF"
    ).encode()
    return bytes(out)


def urllib_transport(
    method: str, url: str, body: bytes | None, headers: dict[str, str], timeout: float
) -> tuple[int, Any]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, _parse_json(raw)
    except urllib.error.HTTPError as exc:
        return exc.code, _parse_json(exc.read())
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # Class name only: messages can carry host/connection details.
        raise SmokeTransportError(type(exc).__name__) from None


class SmokeTransportError(Exception):
    """Network-level failure, carrying only the exception class name."""


def _clean(value: Any) -> str:
    """Server-supplied strings printed in details are flattened and
    truncated so a hostile/buggy response cannot forge PASS lines."""
    return re.sub(r"[^A-Za-z0-9_. -]", "?", str(value))[:40]


def _parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return None


class SmokeRunner:
    def __init__(
        self,
        base_url: str,
        transport: Transport = urllib_transport,
        timeout: float = 90.0,
        poll_seconds: float = 5.0,
        max_polls: int = 24,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.transport = transport
        self.timeout = timeout
        self.poll_seconds = poll_seconds
        self.max_polls = max_polls
        self.sleep = sleep
        self.report = SmokeReport(self.base)

    def _call(
        self, method: str, path: str, body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        return self.transport(
            method, self.base + path, body, headers or {}, self.timeout
        )

    def _json_call(self, path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        return self._call(
            "POST", path, json.dumps(payload).encode(),
            {"Content-Type": "application/json"},
        )

    def run(self) -> SmokeReport:
        try:
            self._run_checks()
        except SmokeTransportError as exc:
            self.report.fail_remaining(f"transport error ({exc})")
        except Exception as exc:  # noqa: BLE001 - a smoke crash is a FAIL, never a pass
            self.report.fail_remaining(f"smoke error ({type(exc).__name__})")
        return self.report

    def _run_checks(self) -> None:
        report = self.report

        status, body = self._call("GET", "/health")
        if not report.add(
            "health", status == 200 and isinstance(body, dict)
            and body.get("status") == "ok",
            f"GET /health -> {status}",
        ):
            return report.fail_remaining("health check failed")

        status, body = self._call("GET", "/ready")
        if not report.add(
            "ready", status == 200 and isinstance(body, dict)
            and body.get("status") == "ready",
            f"GET /ready -> {status}"
            + (" (store unavailable/not configured)" if status == 503 else ""),
        ):
            return report.fail_remaining("readiness check failed")

        status, body = self._call("GET", "/api/v1/documents")
        documents = body if isinstance(body, list) and all(
            isinstance(d, dict) and d.get("document_id") for d in body
        ) else None
        if not report.add(
            "documents", status == 200 and documents is not None,
            f"GET /api/v1/documents -> {status}"
            + (f", {len(documents)} document(s)" if documents is not None else ""),
        ):
            return report.fail_remaining("documents list failed")
        assert documents is not None

        smoke_id = self._upload()
        if smoke_id is None:
            return report.fail_remaining("upload failed")

        if not self._cited_query(smoke_id):
            return report.fail_remaining("cited query failed")

        if not self._decline(smoke_id):
            return report.fail_remaining("decline check failed")

        self._scope_exclusion(smoke_id, documents)

    def _upload(self) -> str | None:
        boundary = f"gt-smoke-{uuid.uuid4().hex}"
        pdf = synthetic_pdf_bytes()
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; '
            f'filename="{SMOKE_FILENAME}"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        status, payload = self._call(
            "POST", "/api/v1/documents", body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        if not isinstance(payload, dict) or not payload.get("document_id"):
            self.report.add("upload", False, f"POST /api/v1/documents -> {status}")
            return None
        document_id = str(payload["document_id"])
        if status == 200 and payload.get("status") in ("stored", "duplicate") \
                and isinstance(payload.get("chunks"), int) \
                and payload["chunks"] > 0:
            self.report.add(
                "upload", True,
                f"synthetic stored ({_clean(payload.get('status'))}, "
                f"{payload.get('chunks')} chunk(s))",
            )
            return document_id
        if status == 202:  # large-upload path: poll ingestion, bounded
            for _ in range(self.max_polls):
                self.sleep(self.poll_seconds)
                poll_status, poll = self._call(
                    "GET", f"/api/v1/documents/{document_id}/ingestion"
                )
                if poll_status == 200 and isinstance(poll, dict):
                    if poll.get("status") == "succeeded":
                        self.report.add("upload", True, "synthetic stored after polling")
                        return document_id
                    if poll.get("status") in ("failed", "interrupted"):
                        break
            self.report.add("upload", False, "ingestion did not succeed while polling")
            return None
        self.report.add("upload", False, f"POST /api/v1/documents -> {status}")
        return None

    def _query(self, question: str, document_ids: list[str]) -> tuple[int, Any]:
        return self._json_call(
            "/api/v1/query",
            {"question": question, "document_ids": document_ids, "top_k": 5},
        )

    def _cited_query(self, smoke_id: str) -> bool:
        status, payload = self._query(SMOKE_QUESTION, [smoke_id])
        if status != 200 or not isinstance(payload, dict):
            return self.report.add("cited_query", False, f"query -> {status}")
        answer = payload.get("answer") or ""
        citations = payload.get("citations") or []
        cited_smoke = any(
            isinstance(c, dict) and c.get("document_id") == smoke_id
            and c.get("chunk_id") and isinstance(c.get("page_start"), int)
            for c in citations
        )
        ok = (
            payload.get("decision") == "ANSWERED"
            and SMOKE_FACT_CODE in answer
            and cited_smoke
        )
        return self.report.add(
            "cited_query", ok,
            f"decision={_clean(payload.get('decision'))}, fact in answer="
            f"{SMOKE_FACT_CODE in answer}, smoke citation={cited_smoke}",
        )

    def _decline(self, smoke_id: str) -> bool:
        status, payload = self._query(ABSENT_QUESTION, [smoke_id])
        if status != 200 or not isinstance(payload, dict):
            return self.report.add("decline", False, f"query -> {status}")
        ok = (
            payload.get("decision") == "ABSTAIN"
            and not payload.get("answer")
            and not (payload.get("citations") or [])
            and not (payload.get("evidence") or [])
        )
        return self.report.add(
            "decline", ok,
            f"decision={_clean(payload.get('decision'))}, "
            f"answer={'set' if payload.get('answer') else 'empty'}, "
            f"citations={len(payload.get('citations') or [])}, "
            f"evidence={len(payload.get('evidence') or [])}",
        )

    def _scope_exclusion(self, smoke_id: str, documents: list[Any]) -> bool:
        other = next(
            (
                d for d in documents
                if isinstance(d, dict)
                and d.get("document_id") not in (None, smoke_id)
                and d.get("status", "stored") == "stored"
            ),
            None,
        )
        if other is None:
            # Fresh library: upload a second, fact-free synthetic so the
            # exclusion check still runs for real instead of skipping.
            other_id = self._upload_second_synthetic()
            if other_id is None:
                return self.report.add(
                    "scope_exclusion", False,
                    "no second document available and second upload failed",
                )
        else:
            other_id = str(other["document_id"])
        status, payload = self._query(SMOKE_QUESTION, [other_id])
        if status != 200 or not isinstance(payload, dict):
            return self.report.add("scope_exclusion", False, f"query -> {status}")
        answer = payload.get("answer") or ""
        leaked_citation = any(
            isinstance(c, dict) and c.get("document_id") == smoke_id
            for c in (payload.get("citations") or [])
        )
        leaked_evidence = any(
            isinstance(e, dict) and e.get("document_id") == smoke_id
            for e in (payload.get("evidence") or [])
        )
        scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
        scope_searched = bool(scope.get("documents")) and not scope.get(
            "excluded_documents"
        )
        ok = (
            payload.get("decision") in ("ANSWERED", "PARTIAL", "ABSTAIN")
            and scope_searched
            and SMOKE_FACT_CODE not in answer
            and not leaked_citation
            and not leaked_evidence
        )
        return self.report.add(
            "scope_exclusion", ok,
            f"decision={_clean(payload.get('decision'))}, fact leaked="
            f"{SMOKE_FACT_CODE in answer}, citation leaked={leaked_citation}, "
            f"evidence leaked={leaked_evidence}, scope searched={scope_searched}",
        )

    def _upload_second_synthetic(self) -> str | None:
        boundary = f"gt-smoke-{uuid.uuid4().hex}"
        pdf = synthetic_pdf_bytes(code="smoke-other-0000", noun="marker")
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; '
            'filename="gt_smoke_other_synthetic.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        status, payload = self._call(
            "POST", "/api/v1/documents", body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        if not isinstance(payload, dict) or not payload.get("document_id"):
            return None
        other_id = str(payload["document_id"])
        if status == 200 and payload.get("status") in ("stored", "duplicate"):
            return other_id
        if status == 202:
            for _ in range(self.max_polls):
                self.sleep(self.poll_seconds)
                poll_status, poll = self._call(
                    "GET", f"/api/v1/documents/{other_id}/ingestion"
                )
                if poll_status == 200 and isinstance(poll, dict):
                    if poll.get("status") == "succeeded":
                        return other_id
                    if poll.get("status") in ("failed", "interrupted"):
                        return None
        return None


def main(
    argv: list[str] | None = None, transport: Transport = urllib_transport
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--base-url", default=os.environ.get("GT_SMOKE_BASE_URL", ""),
        help="deployed base URL (or set GT_SMOKE_BASE_URL)",
    )
    parser.add_argument(
        "--timeout", type=float, default=90.0,
        help="per-request timeout seconds (cold start can take ~60s)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)
    parsed = urllib.parse.urlsplit(args.base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        parser.error("--base-url must start with http:// or https://")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        # The report prints the base URL; credentials must never ride
        # along into output that gets pasted into issues.
        parser.error("--base-url must not contain credentials or a query string")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive")

    report = SmokeRunner(args.base_url, transport=transport,
                         timeout=args.timeout).run()
    if args.json:
        print(json.dumps({
            "base_url": report.base_url,
            "passed": report.passed,
            "checks": [
                {"name": r.name, "passed": r.passed, "detail": r.detail}
                for r in report.results
            ],
        }, indent=2))
    else:
        print(f"GroundTruth smoke test against {report.base_url}")
        for result in report.results:
            print(f"{'PASS' if result.passed else 'FAIL'}  "
                  f"{result.name:<16} {result.detail}")
        print("SMOKE PASS" if report.passed else "SMOKE FAIL")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
