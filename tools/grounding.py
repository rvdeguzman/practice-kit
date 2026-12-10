"""Index the course sources in GCP Agent Search and check the quiz answer key against them.

    python tools/grounding.py ingest   # sync sources to Cloud Storage, index them, export parsed text
    python tools/grounding.py audit    # answer every quiz question from the sources; list disagreements

Settings live in `grounding.toml` at the repo root. Billing goes through Agent Search SKUs (layout
parser per page, Enterprise search query with its generated answer), which the GenAI App Builder
credit covers; no call here goes to the Gemini API itself. Auth is `gcloud auth print-access-token`.
Output goes to `$PRACTICE_DATA/grounding/` (default `data/grounding/`): `parsed/` (source text with
page spans), `audit.md`, `audit.jsonl`.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("PRACTICE_DATA") or ROOT / "data") / "grounding"
DISCOVERY = "https://discoveryengine.googleapis.com"
STORAGE = "https://storage.googleapis.com"
SUPPORTED = {".pdf", ".docx", ".pptx", ".html", ".txt"}
IMPORT_BATCH = 100  # inputUris limit per import call
JUDGE_INTERVAL = 6.5  # seconds per answer call: a new project's quota is 10 generated answers a minute


@dataclass(frozen=True)
class Config:
    project: str
    data_store: str
    sources_root: Path
    sources: tuple[str, ...]
    claims: str

    @property
    def bucket(self) -> str:
        return f"{self.project}-sources"

    @property
    def store_path(self) -> str:
        return f"projects/{self.project}/locations/global/collections/default_collection/dataStores/{self.data_store}"

    def uri(self, relpath: str) -> str:
        return f"gs://{self.bucket}/{self.data_store}/{relpath}"

    def relpath(self, uri: str) -> str:
        return uri.removeprefix(f"gs://{self.bucket}/{self.data_store}/")


def load_config() -> Config:
    raw = tomllib.loads((ROOT / "grounding.toml").read_text())
    if not raw.get("project"):
        sys.exit("grounding.toml: set `project` to your GCP project id (see README, GCP grounding)")
    return Config(raw["project"], raw["data_store"], (ROOT / raw["sources_root"]).resolve(),
                  tuple(raw["sources"]), raw["claims"])


class Gcp:
    """REST calls with a gcloud access token, fetched again when the API reports it expired."""

    def __init__(self, project: str):
        self.project = project
        self._token = ""

    def token(self, *, renew: bool = False) -> str:
        if renew or not self._token:
            self._token = subprocess.run(["gcloud", "auth", "print-access-token"], check=True,
                                         capture_output=True, text=True).stdout.strip()
        return self._token

    def call(self, method: str, url: str, body: object = None, *, raw: bytes | None = None,
             missing_ok: bool = False) -> dict | None:
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        for attempt in range(6):
            request = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": f"Bearer {self.token()}", "x-goog-user-project": self.project,
                "Content-Type": "application/octet-stream" if raw is not None else "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=300) as response:
                    text = response.read()
                    return json.loads(text) if text else {}
            except urllib.error.HTTPError as error:
                if error.code == 404 and missing_ok:
                    return None
                if error.code == 401 and attempt < 5:  # gcloud hands out its cached token, which may be near expiry
                    self.token(renew=True)
                    continue
                if error.code == 429 and attempt < 5:  # per-minute quota: wait for the window to roll over
                    time.sleep(15 * (attempt + 1))
                    continue
                if error.code in (500, 502, 503, 504) and attempt < 5:
                    time.sleep(2 ** attempt)
                    continue
                raise SystemExit(f"{method} {url}: HTTP {error.code}\n{error.read().decode()[:2000]}")
        raise AssertionError("unreachable")

    def pages(self, url: str, key: str) -> list[dict]:
        items, token = [], ""
        while True:
            sep = "&" if "?" in url else "?"
            page = self.call("GET", url + (f"{sep}pageToken={urllib.parse.quote(token)}" if token else ""))
            items += page.get(key, [])
            token = page.get("nextPageToken", "")
            if not token:
                return items

    def wait(self, operation: str, label: str) -> dict:
        start = time.time()
        while True:
            op = self.call("GET", f"{DISCOVERY}/v1/{operation}")
            if op.get("done"):
                if "error" in op:
                    raise SystemExit(f"{label} failed: {op['error']}")
                return op
            meta = op.get("metadata", {})
            print(f"  {label}: {meta.get('successCount', 0)}/{meta.get('totalCount', '?')} after "
                  f"{int(time.time() - start)}s", flush=True)
            time.sleep(30)


# ---- ingest -------------------------------------------------------------------------------------

def local_sources(config: Config) -> dict[str, Path]:
    found = {}
    for pattern in config.sources:
        for path in sorted(config.sources_root.glob(pattern)):
            if path.is_file() and path.suffix.lower() in SUPPORTED:
                found[path.relative_to(config.sources_root).as_posix()] = path
    if not found:
        sys.exit(f"no sources match {list(config.sources)} under {config.sources_root}")
    return found


def md5_b64(path: Path) -> str:
    return base64.b64encode(hashlib.md5(path.read_bytes()).digest()).decode()


@dataclass(frozen=True)
class SyncPlan:
    upload: tuple[str, ...]  # relpaths whose object is missing or differs
    delete_objects: tuple[str, ...]  # relpaths whose local file is gone
    delete_documents: tuple[str, ...]  # document names whose source is gone
    index: tuple[str, ...]  # relpaths to (re)import: never indexed, or indexed before the object changed


def plan_sync(local_md5: dict[str, str], objects: dict[str, dict], documents: dict[str, dict]) -> SyncPlan:
    """Pure diff of local files, bucket objects, and indexed documents, all keyed by relpath.

    `objects[rel]` holds `md5Hash` and `updated`; `documents[rel]` holds `name` and `indexTime`.
    An uploaded file always gets reindexed; a file whose upload landed but whose import never
    finished is caught by its index time, so an interrupted run converges on the next one.
    """
    upload = tuple(rel for rel, md5 in local_md5.items() if objects.get(rel, {}).get("md5Hash") != md5)
    stale = tuple(rel for rel in local_md5 if rel not in upload and (
        rel not in documents or documents[rel].get("indexTime", "") < objects[rel]["updated"]))
    return SyncPlan(
        upload=upload,
        delete_objects=tuple(rel for rel in objects if rel not in local_md5),
        delete_documents=tuple(doc["name"] for rel, doc in documents.items() if rel not in local_md5),
        index=tuple(sorted(upload + stale)),
    )


def ensure_store(gcp: Gcp, config: Config) -> None:
    if gcp.call("GET", f"{STORAGE}/storage/v1/b/{config.bucket}", missing_ok=True) is None:
        print(f"creating bucket gs://{config.bucket}")
        gcp.call("POST", f"{STORAGE}/storage/v1/b?project={config.project}", {
            "name": config.bucket, "location": "US",
            "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": True}}})
    if gcp.call("GET", f"{DISCOVERY}/v1/{config.store_path}", missing_ok=True) is None:
        print(f"creating data store {config.data_store}")
        parent = config.store_path.rpartition("/dataStores/")[0]
        op = gcp.call("POST", f"{DISCOVERY}/v1/{parent}/dataStores?dataStoreId={config.data_store}", {
            "displayName": config.data_store, "industryVertical": "GENERIC",
            "solutionTypes": ["SOLUTION_TYPE_SEARCH"], "contentConfig": "CONTENT_REQUIRED",
            "documentProcessingConfig": {
                "defaultParsingConfig": {"layoutParsingConfig": {}},
                "chunkingConfig": {"layoutBasedChunkingConfig": {"chunkSize": 500, "includeAncestorHeadings": True}},
            }})
        if not op.get("done"):
            gcp.wait(op["name"], "create data store")


def ensure_engine(gcp: Gcp, config: Config) -> None:
    """The Enterprise search app over the data store; the answer method needs one."""
    engine = config.store_path.replace("/dataStores/", "/engines/")
    if gcp.call("GET", f"{DISCOVERY}/v1/{engine}", missing_ok=True) is None:
        print(f"creating search app {config.data_store}")
        parent = engine.rpartition("/engines/")[0]
        op = gcp.call("POST", f"{DISCOVERY}/v1/{parent}/engines?engineId={config.data_store}", {
            "displayName": config.data_store, "dataStoreIds": [config.data_store],
            "solutionType": "SOLUTION_TYPE_SEARCH", "industryVertical": "GENERIC",
            "searchEngineConfig": {"searchTier": "SEARCH_TIER_ENTERPRISE", "searchAddOns": ["SEARCH_ADD_ON_LLM"]}})
        if not op.get("done"):
            gcp.wait(op["name"], "create search app")


def remote_objects(gcp: Gcp, config: Config) -> dict[str, dict]:
    prefix = urllib.parse.quote(f"{config.data_store}/", safe="")
    items = gcp.pages(f"{STORAGE}/storage/v1/b/{config.bucket}/o?prefix={prefix}", "items")
    return {item["name"].removeprefix(f"{config.data_store}/"): item for item in items}


def indexed_documents(gcp: Gcp, config: Config) -> dict[str, dict]:
    docs = gcp.pages(f"{DISCOVERY}/v1/{config.store_path}/branches/0/documents?pageSize=1000", "documents")
    return {config.relpath(doc["content"]["uri"]): doc for doc in docs if "uri" in doc.get("content", {})}


def export_parsed(gcp: Gcp, config: Config, documents: dict[str, dict]) -> int:
    """Write each document's layout-parsed chunks as Markdown, headed by page span."""
    written = 0
    for rel, doc in documents.items():
        target = OUT / "parsed" / f"{rel}.md"
        stamp = f"<!-- {rel}, indexed {doc.get('indexTime', '')} -->"
        if target.exists() and target.read_text().partition("\n")[0] == stamp:
            continue
        processed = gcp.call("GET", f"{DISCOVERY}/v1alpha/{doc['name']}:getProcessedDocument"
                                    "?processedDocumentType=CHUNKED_DOCUMENT")
        chunks = json.loads(processed["jsonData"])["chunkedDocument"]["chunks"]
        parts = [stamp]
        for chunk in chunks:
            span = chunk.get("pageSpan", {})
            pages = f"p. {span.get('pageStart', '?')}" + (
                f"–{span['pageEnd']}" if span.get("pageEnd", span.get("pageStart")) != span.get("pageStart") else "")
            parts.append(f"## {pages}\n\n{chunk['content'].strip()}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n\n".join(parts) + "\n")
        written += 1
    return written


def finish_running_imports(gcp: Gcp, config: Config) -> None:
    """Wait for an import an interrupted run left going, so this run does not parse those files again."""
    for op in gcp.pages(f"{DISCOVERY}/v1/{config.store_path}/branches/0/operations", "operations"):
        if not op.get("done") and "/operations/import-documents-" in op["name"]:
            gcp.wait(op["name"], "earlier import")


def ingest(config: Config) -> None:
    gcp = Gcp(config.project)
    ensure_store(gcp, config)
    files = local_sources(config)
    finish_running_imports(gcp, config)
    objects, documents = remote_objects(gcp, config), indexed_documents(gcp, config)
    plan = plan_sync({rel: md5_b64(path) for rel, path in files.items()}, objects, documents)
    print(f"{len(files)} sources: upload {len(plan.upload)}, index {len(plan.index)}, "
          f"remove {len(plan.delete_objects)} objects and {len(plan.delete_documents)} documents")
    for rel in plan.upload:
        name = urllib.parse.quote(f"{config.data_store}/{rel}", safe="")
        gcp.call("POST", f"{STORAGE}/upload/storage/v1/b/{config.bucket}/o?uploadType=media&name={name}",
                 raw=files[rel].read_bytes())
    for rel in plan.delete_objects:
        gcp.call("DELETE", f"{STORAGE}/storage/v1/b/{config.bucket}/o/"
                           + urllib.parse.quote(f"{config.data_store}/{rel}", safe=""), missing_ok=True)
    for name in plan.delete_documents:
        gcp.call("DELETE", f"{DISCOVERY}/v1/{name}", missing_ok=True)
    failed = 0
    for start in range(0, len(plan.index), IMPORT_BATCH):
        batch = plan.index[start:start + IMPORT_BATCH]
        op = gcp.call("POST", f"{DISCOVERY}/v1/{config.store_path}/branches/0/documents:import", {
            "gcsSource": {"inputUris": [config.uri(rel) for rel in batch], "dataSchema": "content"},
            "reconciliationMode": "INCREMENTAL"})
        done = gcp.wait(op["name"], f"import {start + len(batch)}/{len(plan.index)}")
        failed += int(done.get("metadata", {}).get("failureCount", 0))
        for sample in done.get("response", {}).get("errorSamples", []):
            print(f"  error: {sample.get('message')}")
    documents = indexed_documents(gcp, config)
    print(f"exported {export_parsed(gcp, config, documents)} parsed documents to {OUT / 'parsed'}")
    if failed:
        sys.exit(f"{failed} documents failed to import")


# ---- audit --------------------------------------------------------------------------------------
#
# Each quiz question goes to the Agent Search answer method without its key: Gemini, behind the
# Enterprise search app, answers it from the indexed sources only. The audit lists every question
# where that answer disagrees with the key. (A support score from check grounding was tried first;
# it scored a statement and its negation alike, so it cannot tell a right key from a wrong one.)

def load_claims(config: Config) -> list[dict]:
    """The repo's claims provider returns dicts with `id`, `prompt`, `choices`, `key`, and `where`.

    `prompt` is a statement to judge (choices TRUE, FALSE) or a question with its options lettered
    (choices A, B, ...); `key` is the keyed choice.
    """
    module, _, function = config.claims.partition(":")
    claims = list(getattr(importlib.import_module(module), function)())
    ids = [claim["id"] for claim in claims]
    if len(set(ids)) != len(ids):
        sys.exit("claims provider returned duplicate ids")
    for claim in claims:
        if not (all(isinstance(claim.get(k), str) and claim[k] for k in ("id", "prompt", "key", "where"))
                and claim["key"] in claim.get("choices", ())):
            sys.exit(f"claim {claim.get('id')!r} needs id, prompt, where, choices, and a key among the choices")
    return claims


def preamble(choices: list[str]) -> str:
    return ("You check a course's exam answer key. Using only the search results, begin your reply with exactly "
            f"one word: {', '.join(choices)}, or UNKNOWN when the search results do not decide it. "
            + ("TRUE means the statement is true, FALSE that it is false. " if choices == ["TRUE", "FALSE"]
               else "The word is the letter of the correct option. ")
            + "Then give one sentence of reason.")


def parse_verdict(text: str, choices: list[str]) -> str | None:
    """The choice the reply opens with, or None for UNKNOWN, an empty reply, or anything else.

    The choice must stand alone: "A summary could not be generated" opens with the article "A".
    """
    opening = re.match(r"\W*(\w+)\b(?![ \t]+\w)", text)
    word = opening[1].upper() if opening else ""
    return word if word in choices else None


def judge(gcp: Gcp, config: Config, claim: dict) -> dict:
    engine = config.store_path.replace("/dataStores/", "/engines/")
    reply = gcp.call("POST", f"{DISCOVERY}/v1/{engine}/servingConfigs/default_search:answer", {
        "query": {"text": claim["prompt"]},
        "answerGenerationSpec": {
            "promptSpec": {"preamble": preamble(claim["choices"])}, "modelSpec": {"modelVersion": "stable"},
            "ignoreNonAnswerSeekingQuery": False, "ignoreLowRelevantContent": False, "includeCitations": True},
    }).get("answer", {})
    text = reply.get("answerText", "")
    sources = dict.fromkeys(config.relpath(ref["chunkInfo"]["documentMetadata"]["uri"])
                            for ref in reply.get("references", []) if "chunkInfo" in ref)
    verdict = None if reply.get("answerSkippedReasons") else parse_verdict(text, claim["choices"])
    return {"verdict": verdict, "reply": text, "sources": list(sources)}


def write_report(results: list[dict]) -> Path:
    disagree = [r for r in results if r["verdict"] not in (None, r["key"])]
    undecided = [r for r in results if r["verdict"] is None]
    lines = [
        "# Answer-key audit", "",
        f"{len(results)} questions answered from the indexed sources without their key: "
        f"{len(results) - len(disagree) - len(undecided)} agree, {len(disagree)} disagree, "
        f"{len(undecided)} undecided.", "",
        "A disagreement is a lead, not a verdict: check the key against the cited sources by hand.", "",
        "## Disagreements", "",
    ]
    for r in disagree:
        lines += [f"### `{r['id']}`: key {r['key']}, sources say {r['verdict']}", "", r["where"], "",
                  *(f"> {line}" for line in r["prompt"].splitlines()), "", r["reply"], ""]
        lines += [f"- `{path}`" for path in r["sources"]] + [""]
    lines += ["## Undecided", "", ", ".join(f"`{r['id']}`" for r in undecided) or "none", ""]
    report = OUT / "audit.md"
    report.write_text("\n".join(lines))
    return report


def audit(config: Config, fresh: bool) -> None:
    gcp = Gcp(config.project)
    ensure_engine(gcp, config)
    claims = load_claims(config)
    documents = indexed_documents(gcp, config)
    if not documents:
        sys.exit("nothing indexed yet; run `make ingest` first")
    revision = json.dumps(sorted((d["name"], d.get("indexTime", "")) for d in documents.values()))

    def key(claim: dict) -> str:
        return hashlib.sha256(json.dumps([revision, preamble(claim["choices"]), claim["prompt"]]).encode()).hexdigest()

    cache_path = OUT / "audit.jsonl"
    OUT.mkdir(parents=True, exist_ok=True)
    cached = {} if fresh or not cache_path.exists() else {
        row["cache"]: row for row in map(json.loads, cache_path.read_text().splitlines())}
    pending = [claim for claim in claims if key(claim) not in cached]
    minutes = len(pending) * JUDGE_INTERVAL / 60
    print(f"{len(claims)} questions, {len(claims) - len(pending)} cached, judging {len(pending)} "
          f"(~{minutes:.0f} min at the project's answer quota)", flush=True)
    with cache_path.open("a") as log:  # append as we go, so an interrupted run keeps what it paid for
        for done, claim in enumerate(pending, 1):
            started = time.time()
            row = {"cache": key(claim), **claim, **judge(gcp, config, claim)}
            cached[row["cache"]] = row
            log.write(json.dumps(row) + "\n")
            log.flush()
            if done % 25 == 0:
                print(f"  {done}/{len(pending)}", flush=True)
            time.sleep(max(0.0, JUDGE_INTERVAL - (time.time() - started)))
    results = [cached[key(claim)] for claim in claims]
    cache_path.write_text("".join(json.dumps(row) + "\n" for row in results))
    print(f"report: {write_report(results)}")


def main() -> None:
    sys.path.insert(0, str(ROOT))
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ingest", help="sync sources, index them, export parsed text")
    audit_parser = sub.add_parser("audit", help="check quiz claims against the indexed sources")
    audit_parser.add_argument("--fresh", action="store_true", help="ignore cached results")
    args = parser.parse_args()
    config = load_config()
    if args.command == "ingest":
        ingest(config)
    else:
        audit(config, args.fresh)


if __name__ == "__main__":
    main()
