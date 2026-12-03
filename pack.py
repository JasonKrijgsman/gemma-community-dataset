#!/usr/bin/env python3
"""Package your Gemma 4 Developer Agent competition work for the community dataset.

Standard library only. Python 3.9 or newer. No network use except `upload` and `publish`.

    python pack.py                      interactive mode for people
    python pack.py scan DIR [DIR ...]   find your material, write pack-plan.json
    python pack.py build                copy, scrub and split it into ./contribution
    python pack.py check DIR            validate a built bucket (public or private)
    python pack.py upload [--yes]       upload ONE private Kaggle dataset (both folders)
    python pack.py publish [--yes]      optional: publish public/ as your own public dataset,
                                        after the curator approved exactly that folder

Nothing leaves your machine until you run `upload --yes`. The upload is private and shared
only with the curator. Nothing becomes public before the curator has checked it: `publish`
reads the curator's approval list, a public Kaggle dataset only the curator's account can
write, and needs an entry for your Kaggle username and the exact checksum of public/.
Links (symbolic links, junctions) are never followed. Coding agents: read CONTRIBUTE.md first.

Principle: everything starts private. An item goes public only when it passes every test.
"""
from __future__ import annotations

import argparse
import codecs
import collections
import datetime as _dt
import getpass
import hashlib
import html
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib
from pathlib import Path

TOOL_VERSION = "0.2.0"
COLLECTION = "gemma4-agent-community"
CURATOR_KAGGLE = "jasonkrijgsman"
COMPETITION = "gemma-4-developer-agent"
GUIDE = "CONTRIBUTE.md in the gemma-community-dataset repository"
PUBLIC_LICENCE = "CC-BY-4.0"
SLUG_MAX = 50
PRIVATE_SUFFIX = "-private"
# The curator's approval list: a PUBLIC Kaggle dataset that only the curator's account can
# write. Its approvals.json is a list of {"owner", "sha256", "approved_utc"}: the contributor's
# Kaggle username and the SHA-256 of the public/SHA256SUMS the curator checked. `publish`
# downloads it read-only and needs a matching entry. No local approval file is ever trusted.
APPROVALS_DATASET = f"{CURATOR_KAGGLE}/{COLLECTION}-approvals"
APPROVALS_FILE = "approvals.json"

# ----------------------------------------------------------------------------- model names

# Models whose terms restrict using their output to train other models. Their attempts and
# training rows stay out of the open release. A vendor or family word anywhere in the name
# counts, so "OpenAI GPT-5", "us.anthropic.claude-sonnet-4", "ft:gpt-4o-mini:org::x" and
# "opus" are all restricted. This test runs before every other model test.
RESTRICTED_MODEL = re.compile(
    r"(open[\s_-]?ai|anthropic|claude|chatgpt|gpt|gemini|grok|codex|opus|sonnet|haiku|davinci|babbage"
    r"|(?<![a-z0-9])o[1-9](?![0-9]))", re.I)
# gpt-oss is OpenAI's open-weight family; it is removed before the restricted test.
OPEN_OPENAI = re.compile(r"(?:open[\s_-]?ai[\s/._:-]*)?gpt[\s_.-]?oss", re.I)
GEMMA_MODEL = re.compile(r"gemma", re.I)
# Open-weight families whose output may be shared and trained on (check each licence).
OPEN_MODEL = re.compile(r"(deepseek|qwen|glm|kimi|llama|mistral|mixtral|devstral|codestral|minimax|nemotron|"
                        r"gpt[\s_.-]?oss|phi-?\d|olmo|granite|falcon|yi-|internlm|starcoder|seed-oss|hermes)", re.I)
# Leading API-router segments such as LiteLLM's "openai/" (an OpenAI-compatible endpoint, often a
# local vLLM). They are dropped before the tests; the rest of the name still has to pass.
ROUTER_SEGMENTS = {"openai", "custom_openai", "openai_like", "text-completion-openai", "azure", "azure_ai",
                   "bedrock", "openrouter", "hosted_vllm", "vllm", "ollama", "ollama_chat", "together_ai",
                   "fireworks_ai", "deepinfra", "groq", "vertex_ai", "litellm_proxy", "nebius", "huggingface",
                   "lm_studio", "llamafile", "llama_cpp", "llamacpp", "localai", "local", "sglang", "tgi",
                   "text-generation-inference", "anyscale", "replicate", "sambanova", "cerebras", "novita",
                   "friendliai", "lambda_ai", "featherless_ai", "nscale", "watsonx", "cloudflare", "databricks"}
# Router segments of hosted vendor APIs. A name behind one of them ("azure/prod-chat") is a
# vendor deployment, so an adapter alias never applies to it (R3-13). The other router
# segments (openai/, hosted_vllm/, ollama/ ...) usually point at a local server.
VENDOR_ROUTERS = {"azure", "azure_ai", "bedrock", "vertex_ai", "vertex", "openrouter", "together_ai",
                  "fireworks_ai", "deepinfra", "groq", "anyscale", "replicate", "sambanova", "cerebras", "novita",
                  "friendliai", "lambda_ai", "featherless_ai", "nscale", "watsonx", "cloudflare", "databricks",
                  "nebius", "huggingface", "text-completion-openai", "sagemaker", "anthropic", "gemini", "mistral",
                  "cohere", "perplexity", "xai", "deepseek", "moonshot"}
LOCAL_ROUTERS = ROUTER_SEGMENTS - VENDOR_ROUTERS
# Words of cloud deployment names. An adapter alias holding one is refused: "prod-chat" on a
# vendor's cloud is not a LoRA adapter.
DEPLOYMENT_WORDS = re.compile(r"(?i)(?<![a-z])(?:deploy(?:ment)?s?|endpoints?|prod(?:uction)?|staging|azure|aoai|"
                              r"bedrock|vertex|sagemaker|foundry|arn|serverless|provisioned|inference[-_]?profiles?|"
                              r"ptu)(?![a-z])")
# A task statement written by people (an issue on GitHub) has statement_author "human".
HUMAN_AUTHORS = {"human", "humans", "people"}
# Router and server names that contain a model word ("ollama" holds "llama"). They are removed
# anywhere in a name before the open-model test, so "ollama/x" or "my-llamacpp-box" proves nothing.
ROUTER_WORDS = re.compile(r"(?i)(?<![a-z0-9])(?:ollama(?:_chat)?|llama[_.\-]?cpp|llamafile|hosted_vllm|"
                          r"together_ai|litellm(?:_proxy)?)(?![a-z0-9])")
# Bare family and vendor words. A user or machine name equal to one of these is not replaced
# (it would rewrite model names); names that only contain one ("gemma-rig") are replaced.
FAMILY_WORDS = {"openai", "anthropic", "claude", "chatgpt", "gemini", "grok", "codex", "opus", "sonnet", "haiku",
                "gemma", "deepseek", "qwen", "kimi", "llama", "mistral", "mixtral", "devstral", "codestral",
                "minimax", "nemotron", "gpt-oss", "olmo", "granite", "falcon", "internlm", "starcoder",
                "seed-oss", "hermes", "davinci", "babbage", "google", "meta", "nvidia", "moonshot", "zhipu",
                "alibaba", "mistralai", "xai"} | ROUTER_SEGMENTS
# JSON or YAML keys whose value names a model (R2-4). Values under them are model-checked.
MODEL_KEYS = {"model", "model_name", "modelname", "model_id", "modelid", "model_version", "model_path",
              "llm_model", "llm_name", "deployment_name", "teacher", "teacher_model", "teacher_models",
              "base_model", "base_model_name_or_path", "served_model_name", "agent_model", "policy_model",
              "generator_model", "completion_model", "chat_model",
              # Who wrote a task statement or a row (R3-3), and helper models of an agent (R3-4).
              "generated_by", "generator", "written_by", "rewritten_by", "synthesized_by", "statement_model",
              "statement_author", "source_model", "rewrite_model", "annotator_model", "judge_model",
              "reviewer_model", "planner_model", "critic_model", "subagent_model", "sub_agent_model"}
# Containers whose nested "model" keys name the model (OpenHands' llm_config, LiteLLM params).
MODEL_CONTAINERS = {"llm_config", "llm", "llm_params", "litellm_params", "model_config", "generation_config"}
# A model key as a JSON key (after a quote, escaped or not) or at the start of a YAML line.
# Python assignments such as "model = MyModel()" are not model names and do not match.
MODEL_KEY_VALUE = re.compile(
    r"(?im)(?:^[ \t\-]*|\\{0,3}[\"'])(" + "|".join(sorted(MODEL_KEYS, key=len, reverse=True)) +
    r")(?:\\{0,3}[\"'])?[ \t]*:[ \t]*(?:\\{0,3}[\"'])?([\w/~.][\w.:/@+\-]{0,160})")
# Versioned ids of restricted models, searched in free text: every public text file, task
# rows, training rows and adapter cards. "claude-sonnet-4", "Claude Sonnet", "GPT 4", "GPT-5.5",
# "gemini-2.5-pro", "Gemini 2.5 Pro" and "ChatGPT" all count.
RESTRICTED_ID = re.compile(
    r"(?i)(?<![\w.\-])(?:claude[\s\-]?(?:\d|instant|opus|sonnet|haiku)[\w.\-]*|gpt[\s\-]?(?:3\.5|4|5)[\w.\-]*|"
    r"chatgpt(?:-[\w.\-]+)?(?![\w])|o[1-9]-(?:mini|pro|preview)[\w.\-]*|gemini[\s\-](?:\d|pro|flash|exp|ultra)[\w.\-]*|"
    r"grok-\d[\w.\-]*|text-davinci-\d+|codex-mini[\w.\-]*)")
PUBLIC_KINDS = ("gemma", "open-teacher")
BUCKETS = ("public", "private")

ROOT_CONFIGS = ("agent.yaml", "agent.yml", "root_agent.yaml", "root_agent.yml")
PACKAGE_CONFIGS = ROOT_CONFIGS + ("eval_config.yaml", "eval_config.yml")
PACKAGE_SUBDIRS = ("prompts", "configs", "sub_agents", "skills")
PACKAGE_EXTS = {".yaml", ".yml", ".md", ".txt", ".py", ".json"}
PACKAGE_FILE_MAX = 2 * 1024 ** 2
TEXT_EXTS = {".json", ".jsonl", ".log", ".txt", ".md", ".patch", ".diff", ".yaml", ".yml", ".tsv", ".svg",
             ".py", ".csv", ".toml", ".cfg", ".ini", ".sh", ".xml", ".html", ".ipynb"}
TEXT_NAMES = {"SHA256SUMS"}
# Data formats an extra may hold besides text. They cannot be searched, so they stay private.
DATA_EXTS = {".parquet", ".arrow", ".feather", ".png", ".jpg", ".jpeg", ".pdf"}
SNAPSHOT_EXTS = (".tgz", ".tar.gz", ".tar", ".tar.zst", ".zip")
# Binary members a public repository snapshot may hold (images and fonts). Any other member
# that is not searchable text keeps the snapshot private.
SNAPSHOT_BINARY_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".bmp", ".webp", ".tif", ".tiff",
                        ".woff", ".woff2", ".ttf", ".otf", ".eot"}
SNAPSHOT_MEMBER_MAX = 64 * 1024 ** 2
# Written by a build that passed every check; ties the result to each bucket's SHA256SUMS.
PASS_MARKER = "BUILD-PASSED.json"
# Written first by every build, so `build --force` replaces only a contribution folder (R3-12).
BUILD_MARKER = "PACK-CONTRIBUTION.json"
# The share card preview (when cards.py is present): local only, outside both buckets, their
# checksums and the upload.
PREVIEW_DIR = "preview"
CONTRIBUTION_ENTRIES = {"public", "private", "SUMMARY.md", "dataset-metadata.json", PASS_MARKER, BUILD_MARKER,
                        "REVIEW-patch-hits.json", PREVIEW_DIR}
# Larger traces are not parsed (they stay private as an unknown model); larger leftover files
# are not copied. Every copy streams, so file size never decides memory use.
TRACE_READ_MAX = 512 * 1024 ** 2
LEFTOVER_MAX = 512 * 1024 ** 2
# The standard subfolders of a harness results folder.
RESULT_SUBDIRS = ("traces", "patches", "test_outputs", "logs")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "site-packages", ".cache",
             ".npm", ".cargo", ".rustup", "proc", "sys", "dev", ".Trash", "Library", "AppData",
             "$Recycle.Bin", "snap", ".local", "dist-packages", ".mypy_cache", ".pytest_cache"}
RESULT_DIR_NAMES = {"traces", "patches", "test_outputs", "logs", "results", "runs", "outputs"}
REPEAT_SEG = re.compile(r"^(?:r|run|rep|repeat|seed|try|attempt)[-_]?\d+$", re.I)
CHECKPOINT_DIR = re.compile(r"^(?:checkpoint|ckpt|step|global_step|epoch)[-_]?\d+$", re.I)

# Credential files and databases are never copied, into either bucket.
FORBIDDEN_DIRS = {".git", ".ssh", ".aws", ".kaggle", ".gnupg", ".docker", ".azure", "gcloud"}
CREDENTIAL_NAME = re.compile(
    r"(?i)^(?:\.env(?:\..*)?|.+\.env|id_(?:rsa|dsa|ecdsa|ed25519)(?:\..*)?|.+\.(?:pem|key|p12|pfx|jks|keystore|ppk|kdbx)"
    r"|[._]?netrc|\.pgpass|\.pypirc|\.npmrc|\.git-credentials|\.htpasswd|kaggle\.json|credentials.*|.*credentials\.json"
    r"|kaggle[\s_\-]*(?:\(\d+\)|\d+)\.json|secrets?\.(?:toml|ya?ml|json|ini|cfg)"
    r"|client_secret.*\.json|.*service[-_]account.*\.json)$")
DATABASE_EXTS = {".sqlite", ".sqlite3", ".db", ".db3", ".duckdb", ".mdb", ".accdb", ".ldb", ".sqlite-wal",
                 ".sqlite-shm", ".db-wal", ".db-shm", ".db-journal", ".sqlite-journal"}

# ----------------------------------------------------------------------------- competition keys

# Keys of the competition tasks. A task or attempt that matches goes to the private bucket.
# This file holds none: they are built at run time from the competition's own tasks.jsonl
# (see load_competition_tasks and GEMMA_COMPETITION_TASKS below), because unsalted hashes of
# guessable strings such as task ids and base commits can be reversed by trying candidates,
# and competition data must not reach anyone who has not accepted the rules.
# Identity keys are sha256(...)[:16] of
#   "in:<task name>:<number>", "rc:<owner/repo>@<base commit first 12>" and "bc:<base commit first 12>".
# "bs:<base commit first 7>" (short commit ids) is an identity key too.
# Statement keys work on the "squashed" statement: escapes undone (JSON, \x, HTML entities,
# percent-encoding), lower case, letters and digits only, no spaces. So line wraps, hyphen
# breaks, quote marks and entities change nothing. Windows of STATEMENT_WINDOW characters start
# at word starts about every STATEMENT_STEP characters of the whole statement; a statement
# shorter than one window is one key. STATEMENT_KEYS holds sha256("sw:" + window)[:16]; STATEMENT_PREFIXES holds a cheap filter,
# crc32("sp:" + first STATEMENT_PREFIX characters of the window); STATEMENT_LENGTHS the window lengths.
# No task text is stored. Without a task list nothing can be recognised, so build sends
# everything to the private bucket and check refuses a public bucket (fail closed).
# BEGIN COMPETITION KEYS
# Empty on purpose: competition-derived values never go into this repository.
COMPETITION_KEYS = frozenset()
IDENTITY_FILTER = frozenset()
STATEMENT_PREFIXES = frozenset()
STATEMENT_KEYS = frozenset()
STATEMENT_LENGTHS = frozenset()
# END COMPETITION KEYS

STATEMENT_MIN_WORDS = 4
# An excerpt of STATEMENT_WINDOW squashed characters (roughly 90 to 120 characters of text) from
# the start of a statement is found, and of about WINDOW + STEP + one word from anywhere in it.
# The whole statement is keyed (R3-9); STATEMENT_SPAN only guards against a runaway input.
STATEMENT_WINDOW = 70
STATEMENT_STEP = 30
STATEMENT_SPAN = 10 ** 6
STATEMENT_PREFIX = 16

# Added at run time from the competition's own tasks.jsonl: the contributor's copy
# (--competition-tasks) or the file named by COMPETITION_TASKS_ENV, read when pack is imported.
EXTRA_KEYS = set()
EXTRA_PREFIXES = set()
EXTRA_STATEMENTS = set()
EXTRA_LENGTHS = set()
COMPETITION_TASKS_ENV = "GEMMA_COMPETITION_TASKS"
# The reason every item stays private, and the check error, when no task list was loaded.
NO_TASK_LIST = "competition task list not given"
NO_TASK_LIST_CHECK = ("cannot verify without the competition task list (pass --competition-tasks to scan, "
                      f"or set {COMPETITION_TASKS_ENV} to the competition's tasks.jsonl)")

# Large files are read in pieces. Matches across a boundary fall inside the overlap.
CHUNK_CHARS = 4 * 1024 ** 2
CHUNK_OVERLAP = 64 * 1024

# Byte-order marks. A file without one must be valid UTF-8 without NUL bytes to be searchable.
BOMS = ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe\x00\x00", "utf-32-le"), (b"\x00\x00\xfe\xff", "utf-32-be"),
        (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


class Unsearchable(ValueError):
    """A text file the content checks cannot read: invalid UTF-8 (without a byte-order mark)
    or NUL bytes. Such a file stays private and is refused in the public bucket."""


# ----------------------------------------------------------------------------- helpers

def now_utc() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def short(text: str, n: int = 12) -> str:
    return sha256_bytes(text.encode("utf-8", "surrogatepass"))[:n]


def key_hash(key: str) -> str:
    return sha256_bytes(key.encode("utf-8", "surrogatepass"))[:16]


def safe_size(path: Path) -> int:
    """File size, or 0 for a broken link or an unreadable file."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


# Windows reparse tags of a symbolic link and a mount point (directory junction).
_LINK_TAGS = {0xA000000C, 0xA0000003}


def is_link(path) -> bool:
    """True for a symbolic link or a Windows junction. Links are never followed (R3-7):
    a log linked to ~/.bash_history must not be read, copied or published."""
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return getattr(st, "st_reparse_tag", 0) in _LINK_TAGS


def plain_file(path) -> bool:
    """A regular file that is not a link."""
    try:
        return not is_link(path) and Path(path).is_file()
    except OSError:
        return False


def is_text_file(path: Path) -> bool:
    return path.suffix.lower() in TEXT_EXTS or path.name in TEXT_NAMES


def forbidden_file(parts) -> bool:
    """True for credential files, anything under a credential folder, and databases."""
    parts = [str(p) for p in parts]
    if not parts:
        return False
    if any(p in FORBIDDEN_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    if CREDENTIAL_NAME.match(name):
        return True
    low = name.lower()
    return any(low.endswith(ext) for ext in DATABASE_EXTS)


def read_json(path: Path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def first_jsonl_row(path: Path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    return json.loads(line)
    except (OSError, ValueError):
        return None
    return None


def iter_jsonl(path: Path):
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def text_encoding(head: bytes):
    """(codec, length of the byte-order mark) for the first bytes of a file."""
    for bom, codec in BOMS:
        if head.startswith(bom):
            return codec, len(bom)
    return "utf-8", 0


def iter_jsonl_raw(path: Path):
    """(original line bytes without the line ending, parsed row) for each JSON object line.

    UTF-8 lines are returned byte for byte. A file with a UTF-16 or UTF-32 byte-order mark is
    decoded and its lines returned as UTF-8 (same text, so patches inside still apply)."""
    with open(path, "rb") as f:
        head = f.read(4)
    codec, skip = text_encoding(head)
    if codec == "utf-8":
        with open(path, "rb") as f:
            f.seek(skip)
            lines = iter(f)
            yield from _jsonl_lines(lines)
    else:
        with open(path, encoding=codec, errors="replace", newline="") as f:
            text = f.read().lstrip("﻿")
        yield from _jsonl_lines(line.encode("utf-8", "surrogatepass") for line in text.split("\n"))


def _jsonl_lines(lines):
    for line in lines:
        raw = line.rstrip(b"\r\n")
        if not raw.strip():
            continue
        try:
            row = json.loads(raw.decode("utf-8", "surrogateescape"))
        except ValueError:
            continue
        if isinstance(row, dict):
            yield raw, row


def iter_text_chunks(path: Path, strict: bool = True):
    """(offset, text) pieces of a text file of any size, overlapping by CHUNK_OVERLAP.

    The file is decoded by its byte-order mark (UTF-8, UTF-16, UTF-32) and as UTF-8 without
    one. With strict=True, invalid text or a NUL byte raises Unsearchable: such a file cannot
    be searched, so it stays private. With strict=False bad bytes are replaced."""
    with open(path, "rb") as f:
        codec, skip = text_encoding(f.read(4))
        f.seek(skip)
        decoder = codecs.getincrementaldecoder(codec)(errors="strict" if strict else "replace")
        tail, consumed = "", 0
        while True:
            raw = f.read(CHUNK_CHARS)
            try:
                data = decoder.decode(raw, final=not raw)
            except UnicodeDecodeError:
                raise Unsearchable(f"not valid {codec.upper()} text") from None
            if strict and "\x00" in data:
                raise Unsearchable("holds NUL bytes")
            if data:
                yield consumed - len(tail), tail + data
                consumed += len(data)
                tail = data[-CHUNK_OVERLAP:] if CHUNK_OVERLAP else ""
            if not raw:
                break


def text_problem(path: Path):
    """Why a text file cannot be searched, or None."""
    try:
        for _ in iter_text_chunks(path):
            pass
    except Unsearchable as e:
        return f"cannot be searched ({e})"
    except OSError:
        return "cannot be read"
    return None


def bytes_problem(data: bytes):
    """Why some bytes are not searchable text, or None (byte-order marks decoded)."""
    codec, skip = text_encoding(data[:4])
    try:
        text = data[skip:].decode(codec)
    except UnicodeDecodeError:
        return f"not valid {codec.upper()} text", None
    if "\x00" in text:
        return "holds NUL bytes", None
    return None, text


def read_text_any(path: Path):
    """(text, keep_bytes) of a whole text file. UTF-8 without a byte-order mark is read with
    surrogateescape, so writing it back with the same handler keeps every byte; files with a
    byte-order mark are decoded by it (keep_bytes False: write them as UTF-8)."""
    with open(path, "rb") as f:
        data = f.read()
    codec, skip = text_encoding(data[:4])
    if codec == "utf-8":
        return data[skip:].decode("utf-8", "surrogateescape"), skip == 0
    return data[skip:].decode(codec, "replace"), False


def _cut_point(buf: str) -> int:
    """Where a streamed text may be cut without splitting what a cleaning rule matches: after
    the last line end, else after the last "},", else after the last space. 0 means read on (an
    open private-key block, or no safe place yet)."""
    begin, end = buf.rfind("-----BEGIN"), buf.rfind("-----END")
    if begin > end and len(buf) < 4 * CHUNK_CHARS:
        return 0
    half = len(buf) // 2
    for sep in ("\n", "},", " "):
        i = buf.rfind(sep)
        if i >= half:
            return i + len(sep)
    return len(buf) if len(buf) >= 2 * CHUNK_CHARS else 0


def stream_text(src: Path, dst: Path, transform) -> None:
    """Copy a text file through transform() in pieces, so a log of any size never sits in
    memory whole (R3-12). UTF-8 without a byte-order mark keeps every byte it does not change;
    UTF-16 and UTF-32 are decoded by their byte-order mark and written as UTF-8."""
    with open(src, "rb") as fin:
        codec, skip = text_encoding(fin.read(4))
        fin.seek(skip)
        keep = codec == "utf-8" and skip == 0
        decoder = codecs.getincrementaldecoder(codec)(errors="surrogateescape" if codec == "utf-8" else "replace")
        with open(dst, "w", encoding="utf-8", errors="surrogateescape" if keep else "replace", newline="") as fout:
            buf = ""
            while True:
                raw = fin.read(CHUNK_CHARS)
                buf += decoder.decode(raw, final=not raw)
                if not raw:
                    if buf:
                        fout.write(transform(buf))
                    break
                if len(buf) < CHUNK_CHARS:
                    continue
                cut = _cut_point(buf)
                if cut:
                    fout.write(transform(buf[:cut]))
                    buf = buf[cut:]


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False, sort_keys=True)
        f.write("\n")


def write_text(path: Path, text: str) -> None:
    """Path.write_text(newline=...) needs Python 3.10, so open the file directly."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def strings_in(obj):
    """Every string inside a JSON value."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings_in(v)


# ----------------------------------------------------------------------------- models

def _strip_router(name: str) -> str:
    parts = name.split("/")
    while len(parts) > 1 and parts[0].strip().lower() in ROUTER_SEGMENTS:
        parts = parts[1:]
    return "/".join(parts)


def model_kind(model) -> str:
    """gemma, open-teacher, restricted-teacher or unknown. Unknown material stays private.

    Router prefixes ("openai/", "ollama/", "hosted_vllm/") are dropped first, and router or
    server words are removed anywhere, so "ollama/my-model" is unknown, not a Llama."""
    if not isinstance(model, str) or not model.strip():
        return "unknown"
    name = ROUTER_WORDS.sub(" ", _strip_router(model.strip()))
    if RESTRICTED_MODEL.search(OPEN_OPENAI.sub(" ", name)):
        return "restricted-teacher"
    if GEMMA_MODEL.search(name):
        return "gemma"
    if OPEN_MODEL.search(name):
        return "open-teacher"
    return "unknown"


def combined_kind(names) -> str:
    """One kind for a set of model names: restricted wins, then unknown; none at all is unknown."""
    return merge_kinds(model_kind(n) for n in names)


def merge_kinds(kinds) -> str:
    kinds = set(kinds)
    if not kinds:
        return "unknown"
    if "restricted-teacher" in kinds:
        return "restricted-teacher"
    if "unknown" in kinds:
        return "unknown"
    return "gemma" if kinds == {"gemma"} else "open-teacher"


def package_model(pkg: Path):
    """Base model and adapter names declared in a package's YAML files (no YAML parser needed).

    Only the files that build copies are read, so check() finds the same answer in the bucket."""
    pkg = Path(pkg)
    models, adapters = set(), set()
    for rel in package_files(pkg):
        if rel.suffix.lower() not in (".yaml", ".yml") or (len(rel.parts) > 1 and rel.parts[0] != "sub_agents"):
            continue
        p = pkg / rel
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        models |= {m.strip("'\"").split("/")[-1] for m in re.findall(r"(?m)^\s*model:\s*(\S+)", text)}
        adapters |= {a.strip("'\"") for a in re.findall(r"(?m)^\s*adapter:\s*(\S+)", text)}
    return (sorted(models)[0] if len(models) == 1 else None), sorted(adapters)


def alias_key(name):
    """The lower-case name an adapter alias is looked up by, or None when no alias may apply:
    a name behind a hosted vendor's router ("azure/prod-chat") is a vendor deployment. Local
    router prefixes ("openai/", "hosted_vllm/") are dropped, nothing else (R3-13)."""
    if not isinstance(name, str) or not name.strip():
        return None
    parts = [p.strip().lower() for p in name.strip().split("/")]
    if any(p in VENDOR_ROUTERS for p in parts):
        return None
    while len(parts) > 1 and parts[0] in LOCAL_ROUTERS:
        parts = parts[1:]
    return "/".join(parts) or None


def alias_problem(alias):
    """Why a name cannot be an adapter alias, or None. Restricted names, names behind a hosted
    vendor's router and cloud deployment names ("prod-chat", "my-deployment") are refused:
    if in doubt the attempt stays private."""
    key = alias_key(alias)
    if key is None:
        return "names a hosted vendor deployment" if isinstance(alias, str) and alias.strip() else "is empty"
    if model_kind(alias) == "restricted-teacher":
        return "is a restricted model name"
    if DEPLOYMENT_WORDS.search(key):
        return "looks like a cloud deployment name"
    return None


def package_aliases(pkg) -> dict:
    """Adapter alias (lower case) -> the package's base model. A LoRA served under an alias
    reports the alias as its model name, so the alias stands for the base model. Only an
    alias that passes alias_problem() counts."""
    if not pkg:
        return {}
    pkg = Path(pkg)
    if not pkg.is_dir() or is_link(pkg):
        return {}
    base, adapters = package_model(pkg)
    if not base:
        return {}
    return {alias_key(a): base for a in adapters if not alias_problem(a)}


def clean_aliases(raw):
    """(aliases, refused) from a plan's or run.json's model_aliases map: alias key -> base
    model. A name that fails alias_problem() can never be an alias."""
    aliases, refused = {}, []
    if not isinstance(raw, dict):
        return aliases, refused
    for alias, base in raw.items():
        if not isinstance(alias, str) or not alias.strip() or not isinstance(base, str) or not base.strip():
            refused.append(str(alias))
        elif alias_problem(alias):
            refused.append(alias)
        else:
            aliases[alias_key(alias)] = base.strip()
    return aliases, refused


def resolve_models(names, aliases=None):
    out = []
    for n in names:
        if not isinstance(n, str):
            n = json.dumps(n)
        base = None
        if aliases and model_kind(n) != "restricted-teacher":
            k = alias_key(n)
            base = aliases.get(k) if k else None
        out.append(base or n)
    return out


def aliases_used(names, aliases):
    """The aliases that changed a name: {name: base model}."""
    return {n: r for n, r in zip(names, resolve_models(names, aliases))
            if isinstance(n, str) and r != n}


def models_in_json(obj, out=None, inside_container=False):
    """Model names held in a parsed JSON value under MODEL_KEYS (and "model" keys inside
    containers such as llm_config). Message, observation and tool-call text is not read."""
    out = set() if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = k.lower() if isinstance(k, str) else ""
            if key in ("message", "messages", "observation", "tool_calls", "content", "arguments", "results",
                       "history", "text", "prompt", "completion", "output", "input"):
                continue
            if key in MODEL_KEYS or (inside_container and key in ("name", "id", "path")):
                for s in ([v] if isinstance(v, str) else v if isinstance(v, list) else []):
                    if isinstance(s, str) and s.strip():
                        out.add(s.strip())
                if isinstance(v, dict):
                    models_in_json(v, out, True)
            else:
                models_in_json(v, out, key in MODEL_CONTAINERS)
    elif isinstance(obj, list):
        for v in obj:
            models_in_json(v, out, inside_container)
    return out


def text_model_names(text: str):
    """Model names in free text: values after model keys (model: x, "model_name": "x") and
    versioned restricted ids (claude-sonnet-4, gpt-4o, gemini-2.5-pro)."""
    names = {m.group(2).rstrip(".,:") for m in MODEL_KEY_VALUE.finditer(text)}
    names |= {m.group(0) for m in RESTRICTED_ID.finditer(text)}
    return {n for n in names if n}


def restricted_names(text: str) -> list:
    """Names of models with restrictive terms anywhere in a text (R3-4): output of a sub-agent,
    a judge or a few-shot example quoted in a tool observation, a log or a package."""
    if not isinstance(text, str) or not text:
        return []
    return sorted(n for n in text_model_names(text) if model_kind(n) == "restricted-teacher")


def file_restricted_names(path: Path) -> list:
    """restricted_names() over a whole text file of any size."""
    names = set()
    try:
        for _, chunk in iter_text_chunks(path, strict=False):
            names.update(restricted_names(chunk))
    except OSError:
        return ["(unreadable file)"]
    return sorted(names)


def statement_author_reasons(value) -> list:
    """Why a task set's statement_author keeps its rows private, or []: it must say "human"
    (issues written by people) or name Gemma or a recognised open model (R3-3)."""
    authors = _as_list(value)
    if not authors:
        return ["statement_author not set"]
    for a in authors:
        if not isinstance(a, str) or not a.strip():
            return ["statement_author not set"]
        if a.strip().lower() in HUMAN_AUTHORS:
            continue
        if model_kind(a) not in PUBLIC_KINDS:
            return [f"statement_author {a.strip()!r} is not 'human', Gemma or a recognised open model"]
    return []


def row_model_problems(raw_text: str, row) -> list:
    """Model names in one task row (R3-3): values under model keys that are not Gemma, an open
    model or "human", and restricted names anywhere in the line."""
    names = sorted(models_in_json(row)) if isinstance(row, (dict, list)) else []
    bad = [n for n in non_public_models(names) if n.strip().lower() not in HUMAN_AUTHORS]
    return sorted(set(bad) | set(restricted_names(raw_text)))


def file_model_problems(path: Path, aliases=None):
    """Model names in a text file that are not Gemma or a recognised open model. JSON and
    JSON-lines files are parsed and walked as well as searched as text."""
    names = set()
    try:
        for _, chunk in iter_text_chunks(path, strict=False):
            names |= text_model_names(chunk)
    except OSError:
        return ["(unreadable file)"]
    if path.suffix.lower() in (".json", ".jsonl", ".ipynb"):
        try:
            if path.suffix.lower() == ".jsonl":
                for _, row in iter_jsonl_raw(path):
                    models_in_json(row, names)
            elif safe_size(path) <= 256 * 1024 ** 2:
                text, _ = read_text_any(path)
                models_in_json(json.loads(text), names)
        except (OSError, ValueError):
            pass
    return sorted(non_public_models(sorted(names), aliases))


def non_public_models(names, aliases=None):
    """Model names that are not Gemma or a recognised open family, after alias resolution."""
    bad = []
    for raw, res in zip(names, resolve_models(names, aliases)):
        if model_kind(res) not in PUBLIC_KINDS:
            bad.append(raw if isinstance(raw, str) else json.dumps(raw))
    return bad


# ----------------------------------------------------------------------------- competition tasks

ID_SPLIT = re.compile(r"[_\-.#/:](\d+)(?!\d)")
ID_FORM = re.compile(r"^([A-Za-z0-9][\w.\-/]*?)[_-](\d+)$")
FREE_TOKEN = re.compile(r"[\w.\-/#:]+")
# "widget 123", "widget #123", "widget PR 123", "widget pull request #123", "widget issue 123":
# a word and a number of two digits or more, maybe with PR, pull request or issue between (R3-9).
WORD_NUMBER = re.compile(r"(?<![\w.\-])([A-Za-z][\w.\-]{1,60})[ \t]+(?:(?i:pr|pull[ \t]+request|pull|"
                         r"issues?|bug|ticket|mr|merge[ \t]+request)[ \t]*)?#?(\d{2,9})(?![\w.])")
# Base commits: 12 or more lower-case hex digits.
HEX_RUN = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{12,64}(?![0-9a-fA-F])")
# Short commit ids: 7 to 11 lower-case hex digits with a digit and a letter, as a whole token
# ("HEAD is now at c4f2a1b"). Tested against "bs:" keys of the first 7 characters (R3-9).
SHORT_HEX = re.compile(r"(?<![0-9A-Za-z_])(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,11}(?![0-9A-Za-z_])")
_PCT = re.compile(r"(?:%[0-9A-Fa-f]{2})+")
NAME_PARTS = 6
LONG_TOKEN = 200
_DIGIT = re.compile(r"\d")
_UESC = re.compile(r"\\u([0-9a-fA-F]{4})")
_XESC = re.compile(r"\\x([0-9a-fA-F]{2})")
_CESC = re.compile(r"\\+[ntr]")
_WORD = re.compile(r"[^\W_]+")
_HEX12 = re.compile(r"^[0-9a-f]{12,}$")
_HEX7 = re.compile(r"^[0-9a-f]{7,}$")
EXTRA_FILTER = set()


def _id_name(prefix: str) -> str:
    name = re.split(r"__|/", prefix)[-1]
    return re.sub(r"[\s_.\-]+", "-", name.lower()).strip("-")


def _number(digits: str) -> str:
    return str(int(digits))


def parse_task_id(instance_id) -> bool:
    """True when the id is a name plus a number, like widget_7 or acme__widget-7."""
    if not isinstance(instance_id, str):
        return False
    m = ID_FORM.match(instance_id.strip())
    return bool(m and re.search(r"[^\W\d_]", m.group(1)))


def _crc(text: str) -> int:
    return zlib.crc32(text.encode("utf-8", "surrogatepass"))


def key_strings(instance_id=None, repo=None, base_commit=None, all_splits: bool = False) -> set:
    """Identity key texts for a task (hashed by task_keys).

    The key list holds one key per task name (the text before the last number). To test a
    name, all_splits=True tries every number after a separator (_ - . # / :), each with every
    run of words that ends before it. So demo_1_r2, demo-1-2, acme_demo_1, trace_demo_1,
    widget-pr-123 and acme/widget/pull/123 all match their task.
    """
    keys = set()
    commit = base_commit.strip().lower() if isinstance(base_commit, str) else ""
    if isinstance(repo, str) and repo.strip() and commit:
        keys.add(f"rc:{repo.strip().lower()}@{commit[:12]}")
    if _HEX12.match(commit):
        keys.add(f"bc:{commit[:12]}")
    if _HEX7.match(commit):
        keys.add(f"bs:{commit[:7]}")
    if isinstance(instance_id, str) and instance_id.strip():
        iid = instance_id.strip()
        if all_splits:
            splits = [(iid[:m.start()], m.group(1)) for m in ID_SPLIT.finditer(iid)]
        else:
            m = re.match(r"^(.*?)[_-](\d+)$", iid)
            splits = [(m.group(1), m.group(2))] if m else []
        repo_name = _id_name(repo.split("/")[-1]) if isinstance(repo, str) and repo.strip() else ""
        for prefix, digits in splits:
            number = _number(digits)
            if all_splits:
                parts = [p for p in re.split(r"[_\-.#/:\s]+", prefix[-96:].lower()) if p][-NAME_PARTS:]
                names = {"-".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 1, len(parts) + 1)}
            else:
                names = {_id_name(prefix)}
            for name in names:
                if name:
                    keys.add(f"in:{name}:{number}")
            if repo_name:
                keys.add(f"in:{repo_name}:{number}")
    return keys


def task_keys(instance_id=None, repo=None, base_commit=None, all_splits: bool = False) -> set:
    """Hashed identity keys for a task."""
    return {key_hash(k) for k in key_strings(instance_id, repo, base_commit, all_splits)}


def _known_key(texts) -> bool:
    """True when one of the key texts is a competition key. A crc32 filter skips most hashing."""
    unfiltered = bool(EXTRA_KEYS) and not EXTRA_FILTER  # keys added without their filter values
    for k in texts:
        c = _crc(k)
        if c in IDENTITY_FILTER or c in EXTRA_FILTER or unfiltered:
            h = key_hash(k)
            if h in COMPETITION_KEYS or h in EXTRA_KEYS:
                return True
    return False


def is_competition_task(instance_id=None, repo=None, base_commit=None) -> bool:
    return _known_key(key_strings(instance_id, repo, base_commit, all_splits=True))


def competition_row_kind(row) -> str | None:
    """"organiser" for a copy of a competition task (its id, repository and number, or its
    statement), "base" for an own task that only shares a competition base commit, else None.
    Copies are dropped (the organiser holds them); "base" rows go to the private bucket (R3-10)."""
    if not isinstance(row, dict):
        return None
    if _known_key(key_strings(row.get("instance_id"), row.get("repo"), None, all_splits=True)) or \
            has_competition_statement(row.get("problem_statement")):
        return "organiser"
    if _known_key(key_strings(None, row.get("repo"), row.get("base_commit"))):
        return "base"
    return None


def _pct_decode(m) -> str:
    return bytes.fromhex(m.group(0).replace("%", "")).decode("utf-8", "replace")


def _unescape(text: str) -> str:
    """Undo JSON (\\u00e9, \\n), Python (\\x27), HTML (&#39;, &amp;) and URL (%20) escapes."""
    text = _UESC.sub(lambda m: chr(int(m.group(1), 16)), text)
    text = _XESC.sub(lambda m: chr(int(m.group(1), 16)), text)
    if "&" in text:
        text = html.unescape(text)
    if "%" in text:
        text = _PCT.sub(_pct_decode, text)
    return _CESC.sub(" ", text)


def norm_words(text: str):
    """Lower-case words of a text, escapes undone first, so a statement matches inside a raw
    JSON file, a Python repr or an HTML page as well as inside a parsed string."""
    return _WORD.findall(_unescape(text).lower())


def squash(text: str):
    """(letters and digits only, lower case, no spaces; offsets of the word starts in it).

    Line wraps inside words, hyphen breaks, quote marks ("> ") and punctuation disappear, so
    a statement wrapped at 60 characters still matches."""
    words = norm_words(text)
    starts, pos = [], 0
    for w in words:
        starts.append(pos)
        pos += len(w)
    return "".join(words), starts


def _pkey(text: str) -> int:
    return _crc("sp:" + text)


def statement_keys(text):
    """(prefix filter values, window keys, window lengths) for one problem statement, or None
    when it is too short to key safely."""
    if not isinstance(text, str):
        return None
    sq, starts = squash(text)
    n = len(sq)
    if len(starts) < STATEMENT_MIN_WORDS or n < STATEMENT_PREFIX:
        return None
    if n <= STATEMENT_WINDOW:
        windows = [(0, n)]
    else:
        windows, nxt, last = [], 0, 0
        for s in starts:
            if s > STATEMENT_SPAN or s + STATEMENT_WINDOW > n:
                break
            last = s
            if s >= nxt:
                windows.append((s, STATEMENT_WINDOW))
                nxt = s + STATEMENT_STEP
        # The ending is keyed too: from the last word start that leaves a whole window to the
        # end, so a quote of a statement's last sentence is found (R3-9).
        if last and (last, STATEMENT_WINDOW) not in windows:
            windows.append((last, n - last))
    prefixes = {_pkey(sq[s:s + STATEMENT_PREFIX]) for s, _ in windows}
    keys = {key_hash("sw:" + sq[s:s + length]) for s, length in windows}
    return prefixes, keys, {length for _, length in windows}


def has_competition_statement(text) -> bool:
    """True when a text holds an excerpt of a competition problem statement.

    Every word start of the squashed text is a candidate. The crc32 of the next 16 characters
    filters the candidates; the hash of the next window (or the shorter statement) decides."""
    prefixes = STATEMENT_PREFIXES | EXTRA_PREFIXES if EXTRA_PREFIXES else STATEMENT_PREFIXES
    if not prefixes or not isinstance(text, str) or not text:
        return False
    sq, starts = squash(text)
    n = len(sq)
    keys = STATEMENT_KEYS | EXTRA_STATEMENTS if EXTRA_STATEMENTS else STATEMENT_KEYS
    lengths = sorted(set(STATEMENT_LENGTHS) | EXTRA_LENGTHS)
    width = STATEMENT_PREFIX
    for a in starts:
        if a + width > n:
            break
        if _pkey(sq[a:a + width]) in prefixes:
            for length in lengths:
                if a + length <= n and key_hash("sw:" + sq[a:a + length]) in keys:
                    return True
    return False


def _token_candidates(tok: str):
    if len(tok) <= LONG_TOKEN:
        yield tok
        return
    segs = tok.split("/")  # long paths: test runs of up to three segments
    for i in range(len(segs)):
        for j in range(i + 1, min(i + 3, len(segs)) + 1):
            cand = "/".join(segs[i:j])
            if len(cand) <= LONG_TOKEN:
                yield cand


def free_text_competition_id(text: str):
    """A competition task id or base commit mentioned anywhere in free text, or None.

    Every number after a separator is tried with every run of words before it, so
    trace_fastapi_15661, runs/fastapi__fastapi-15661/x, widget-pr-123, "widget 123",
    "widget PR 123", github.com/acme/widget/pull/123 (also percent-encoded), acme/widget@<base
    commit> and short commit ids such as c4f2a1b are all found."""
    if not (COMPETITION_KEYS or EXTRA_KEYS):
        return None
    text = _unescape(text) if "\\" in text or "&" in text or "%" in text else text
    for tok in FREE_TOKEN.finditer(text):
        t = tok.group(0)
        if not _DIGIT.search(t):
            continue
        for cand in _token_candidates(t):
            if _DIGIT.search(cand) and is_competition_task(cand):
                return cand
    for m in WORD_NUMBER.finditer(text):
        cand = f"{m.group(1)}-{m.group(2)}"
        if is_competition_task(cand):
            return cand
    for m in HEX_RUN.finditer(text):
        if _known_key([f"bc:{m.group(0)[:12]}"]):
            return m.group(0)[:12]
    for m in SHORT_HEX.finditer(text):
        if _known_key([f"bs:{m.group(0)[:7]}"]):
            return m.group(0)
    return None


def competition_keys_loaded() -> bool:
    """True when the competition's task list was loaded, so its tasks can be recognised."""
    return bool(COMPETITION_KEYS or EXTRA_KEYS)


def text_competition_hit(text: str):
    """Why a text must stay private: a competition task id or statement in it, or NO_TASK_LIST
    when no task list was loaded. Every route to the public bucket asks this (or
    file_competition_hit), so without the list nothing goes public (fail closed)."""
    if not competition_keys_loaded():
        return NO_TASK_LIST
    if free_text_competition_id(text):
        return "competition task id"
    if has_competition_statement(text):
        return "competition problem statement"
    return None


def file_competition_hit(path: Path):
    """Why a text file must stay private (competition id or statement, a file that cannot
    be searched, or no task list loaded), or None."""
    if is_link(path):
        return "link"
    if not competition_keys_loaded():
        return NO_TASK_LIST
    try:
        for _, chunk in iter_text_chunks(path):
            hit = text_competition_hit(chunk)
            if hit:
                return hit
    except Unsearchable as e:
        return f"file that cannot be searched ({e})"
    except OSError:
        return "unreadable file"
    return None


def file_content_reasons(path: Path, rel: str = None) -> list:
    """Why a public text file must stay private: competition material in its name (rel, R3-2)
    or text, a file that cannot be searched, or a restricted model name in it (R3-4)."""
    reasons = []
    if rel:
        hit = text_competition_hit(rel)
        if hit and hit != NO_TASK_LIST:  # the file test below gives NO_TASK_LIST once
            reasons.append(f"{hit} in a file name")
    hit = file_competition_hit(path)
    if hit:
        reasons.append(hit)
    names = file_restricted_names(path) if not is_link(path) else []
    if names:
        reasons.append("names a restricted model (" + ", ".join(names[:3]) + ")")
    return reasons


def reset_competition_extras() -> None:
    for s in (EXTRA_KEYS, EXTRA_PREFIXES, EXTRA_STATEMENTS, EXTRA_LENGTHS, EXTRA_FILTER):
        s.clear()


def load_competition_tasks(path) -> int:
    """Add keys from the competition's own tasks.jsonl, if the contributor has it. These keys
    exist only in memory; nothing derived from the task list is ever written to a file."""
    if not path:
        return 0
    n = 0
    per_statement = []
    for row in iter_jsonl(Path(path)):
        if not isinstance(row, dict):
            continue
        texts = key_strings(row.get("instance_id"), row.get("repo"), row.get("base_commit"))
        EXTRA_KEYS.update(key_hash(k) for k in texts)
        EXTRA_FILTER.update(_crc(k) for k in texts)
        parts = statement_keys(row.get("problem_statement"))
        if parts:
            per_statement.append(parts)
        n += 1
    # Windows shared by two statements are issue-template boilerplate ("Describe the bug ..."),
    # which own tasks share too. They are dropped, unless a statement would keep no window.
    seen = collections.Counter(k for parts in per_statement for k in parts[1])
    for prefixes, keys, lengths in per_statement:
        EXTRA_PREFIXES.update(prefixes)
        EXTRA_STATEMENTS.update({k for k in keys if seen[k] == 1} or keys)
        EXTRA_LENGTHS.update(lengths)
    return n


def load_env_competition_tasks() -> int:
    """Load the task list named by COMPETITION_TASKS_ENV, if set. Runs when pack is imported,
    so collect.py, pipeline.py and recognition.py recognise competition tasks without code of
    their own. A file that cannot be read loads nothing, which keeps everything private."""
    path = os.environ.get(COMPETITION_TASKS_ENV, "").strip()
    if not path:
        return 0
    try:
        n = load_competition_tasks(path)
    except OSError as e:
        print(f"warning: {COMPETITION_TASKS_ENV} names a file that cannot be read ({e.__class__.__name__}); "
              "competition tasks are not recognised, so nothing can go public", file=sys.stderr)
        return 0
    if not n:
        print(f"warning: {COMPETITION_TASKS_ENV} names a file without task rows; "
              "competition tasks are not recognised, so nothing can go public", file=sys.stderr)
    return n


load_env_competition_tasks()


# ----------------------------------------------------------------------------- traces

def trace_info(path: Path) -> dict:
    """Models, hash, schema, metrics and a competition-statement flag for one trace file.

    Models come from every step's model_name, every step's extra.model_version, the
    top-level agent.model_name and any other model key outside message and tool text
    (models_in_json). The task prompt (user and system steps) is searched for competition
    problem statements. An unreadable trace counts as an unknown model.
    """
    info = {"sha": None, "models": set(), "schema": None, "statement": False, "metrics": {}}
    if is_link(path):
        info["models"].add("(linked trace)")
        return info
    if safe_size(path) > TRACE_READ_MAX:
        try:
            info["sha"] = sha256_file(path)
        except OSError:
            pass
        info["models"].add("(trace too large to read)")
        return info
    try:
        data = path.read_bytes()
    except OSError:
        info["models"].add("(unreadable trace)")
        return info
    info["sha"] = sha256_bytes(data)
    codec, skip = text_encoding(data[:4])
    try:
        doc = json.loads(data[skip:].decode(codec, "replace"))
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        info["models"].add("(unreadable trace)")
        return info
    info["schema"] = doc.get("schema_version")

    def add(v):
        if v is None or v == "":
            return
        info["models"].add(v if isinstance(v, str) else json.dumps(v, sort_keys=True))

    for name in models_in_json(doc):
        add(name)
    agent = doc.get("agent")
    if isinstance(agent, dict):
        add(agent.get("model_name"))
    prompt = []
    for step in doc.get("steps") or []:
        if not isinstance(step, dict):
            continue
        add(step.get("model_name"))
        extra = step.get("extra")
        if isinstance(extra, dict):
            add(extra.get("model_version"))
        event = extra.get("event_type") if isinstance(extra, dict) else None
        if step.get("source") in ("user", "system") or event in ("task_prompt", "system_instruction"):
            prompt.extend(strings_in(step.get("message")))
    info["statement"] = any(has_competition_statement(s) for s in prompt)
    fm = doc.get("final_metrics")
    if isinstance(fm, dict):
        info["metrics"] = {"tokens_prompt": fm.get("total_prompt_tokens"),
                           "tokens_completion": fm.get("total_completion_tokens"),
                           "steps": fm.get("total_steps")}
    return info


def route_attempt(iid, row, info, plan_model, aliases, plan_aliases=None):
    """Reasons an attempt must stay private (empty list: it may go public), its model names
    and their combined kind (adapter aliases resolved).

    aliases come from the agent package that goes public with the run; check() finds them in
    the bucket. plan_aliases (from pack-plan.json) only label the model: check() never trusts
    them, so an attempt that needs one stays private (R3-13)."""
    reasons = []
    if not parse_task_id(iid):
        reasons.append("task id is not a name plus a number")
    if is_competition_task(iid, row.get("repo"), row.get("base_commit")):
        reasons.append("competition task")
    names = sorted(info["models"]) if info else []
    if plan_model:
        names.append(plan_model)
    kind = combined_kind(resolve_models(names, aliases))
    if plan_aliases and kind not in PUBLIC_KINDS:
        both = dict(plan_aliases)
        both.update(aliases or {})
        labelled = combined_kind(resolve_models(names, both))
        if labelled in PUBLIC_KINDS:
            reasons.append("model named only by an alias from the plan (no agent package declares it)")
            kind = labelled
    if kind == "restricted-teacher":
        reasons.append("restricted model")
    elif kind == "unknown":
        reasons.append("unknown or missing model")
    if info and info["statement"]:
        reasons.append("competition problem statement")
    return reasons, sorted(set(n if isinstance(n, str) else json.dumps(n) for n in names)), kind


def attempt_file_reasons(files) -> list:
    """Reasons from the content of an attempt's files: competition ids and statements in the
    trace, log and test output (logs and tool observations quote the task too), restricted
    model names in them (a sub-agent's or judge's output, R3-4), and files that cannot be
    searched. Patches are code: only searchability and secrets are tested."""
    reasons = []
    for k in ("trace", "log", "test_output"):
        p = files.get(k)
        if p:
            hit = file_competition_hit(p)
            if hit:
                reasons.append(hit)
            names = file_restricted_names(p)
            if names:
                reasons.append("names a restricted model in its files")
    patch = files.get("patch")
    if patch and is_text_file(patch):
        problem = text_problem(patch)
        if problem:
            reasons.append(f"patch {problem}")
        else:
            try:
                if any(find_secrets(chunk) for _, chunk in iter_text_chunks(patch, strict=False)):
                    # Patches are never changed. A secret-like string keeps the attempt private,
                    # even when the person accepted it (R3-6).
                    reasons.append("patch holds a secret-like string")
            except OSError:
                reasons.append("patch cannot be read")
    return reasons


# ----------------------------------------------------------------------------- scrubbing

SECRET_RULES = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
     "[REDACTED PRIVATE KEY]"),
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"), "[REDACTED]"),
    ("openai-key", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{32,}"), "[REDACTED]"),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}"), "[REDACTED]"),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"), "[REDACTED]"),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED]"),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[REDACTED]"),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "[REDACTED]"),
    ("kaggle-token", re.compile(r"\bKGAT_[A-Za-z0-9]{20,}"), "[REDACTED]"),
    # Quotes may be escaped: kaggle.json printed inside a JSON trace reads {\"key\": \"...\"}.
    ("kaggle-json", re.compile(r'(\\{0,3}"key\\{0,3}"\s*:\s*\\{0,3}")[0-9a-f]{32}(?![0-9a-f])'), r"\1[REDACTED]"),
    # KEY=..., "KEY": "...", os.environ["KEY"] = "..." and setdefault("KEY", "...") (R3-5).
    ("env-secret", re.compile(
        r"(?i)\b((?:KAGGLE_KEY|KAGGLE_API_TOKEN|HF_TOKEN|HUGGING_FACE_HUB_TOKEN|HUGGINGFACE_TOKEN|OPENAI_API_KEY|"
        r"ANTHROPIC_API_KEY|GEMINI_API_KEY|GOOGLE_API_KEY|WANDB_API_KEY|DEEPSEEK_API_KEY|MOONSHOT_API_KEY|"
        r"MISTRAL_API_KEY|OPENROUTER_API_KEY|GITHUB_TOKEN|GH_TOKEN|NGROK_AUTHTOKEN|AWS_SECRET_ACCESS_KEY)"
        r"(?:\\{0,3}[\"'])?(?:\s*\])?\s*(?:[=:]|,(?=\s*\\{0,3}[\"']))\s*(?:\\{0,3}[\"'])?)(?![$%<{\[])"
        r"[^\s\"'\\,}]{8,}"), r"\1[REDACTED]"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[REDACTED]"),
    ("groq-key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}"), "[REDACTED]"),
    ("together-key", re.compile(r"\btgp_v1_[A-Za-z0-9_\-]{20,}"), "[REDACTED]"),
    ("nvidia-key", re.compile(r"\bnvapi-[A-Za-z0-9_\-]{20,}"), "[REDACTED]"),
    ("google-oauth-token", re.compile(r"\bya29\.[A-Za-z0-9_\-]{20,}"), "[REDACTED]"),
    ("google-refresh-token", re.compile(r"(?<![\w/])1//0[A-Za-z0-9_\-]{20,}"), "[REDACTED]"),
    ("url-credentials", re.compile(r"(\b[a-z][a-z0-9+.\-]{1,15}://)[^/\s:@\"']+:[^/\s@\"']+@", re.I),
     r"\1[REDACTED]@"),
    # A bearer token with or without its header name.
    ("bearer-token", re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9_\-.=+/~]{16,}"), r"\1[REDACTED]"),
    ("basic-auth", re.compile(r"(?i)(\bauthorization\\{0,3}[\"']?\s*[:=]\s*\\{0,3}[\"']?\s*basic\s+)"
                              r"[A-Za-z0-9+/=._\-]{8,}"), r"\1[REDACTED]"),
    ("basic-auth", re.compile(r"(?i)(\bbasic\s+)(?=[A-Za-z0-9+/]*[0-9+/])[A-Za-z0-9+/]{16,}={0,2}(?![\w+/=])"),
     r"\1[REDACTED]"),
    ("netrc-password", re.compile(r"(?i)(\b(?:machine\s+\S+|default)(?:\s+login\s+\S+)?\s+password\s+)"
                                  r"[^\s\"'\\]{4,}"), r"\1[REDACTED]"),
    ("wandb-login", re.compile(r"(?i)(\bwandb\s+login\s+(?:--?[\w\-]+\s+)*)[A-Za-z0-9_\-]{20,}"), r"\1[REDACTED]"),
    # Any *_API_KEY, *_TOKEN, *_SECRET or *_PASSWORD assignment (also api_key: or "password": "...").
    # The value must hold a digit and a letter, so references such as $VAR or os.environ[...]
    # and plain words stay.
    ("assigned-secret", re.compile(
        r"(?i)(\b(?:[a-z0-9]+_)*(?:api_?key|apikey|access_?key|secret_?key|client_?secret|secret|auth_?token|"
        r"access_?token|refresh_?token|id_?token|token|password|passwd)(?:\\{0,3}[\"'])?(?:\s*\])?\s*"
        r"(?:[=:]|,(?=\s*\\{0,3}[\"']))\s*(?:\\{0,3}[\"'])?)"
        r"(?=[^\s\"'\\,;}]*\d)(?=[^\s\"'\\,;}]*[a-z])[^\s\"'\\,;}$%<{(\[)\]]{8,}"), r"\1[REDACTED]"),
]

_SEP = r"(?:\\{1,4}|(?:\\?/){1,3})"
_NCH = r"(?:\\u[0-9a-fA-F]{4}|[^/\\\s\"':*?<>|,;()\[\]{}])"
_SEG = r"[\w.\-]{1,40}"
# A path that starts here: not inside a word or another path. A drive letter may come first.
# A JSON escape (\n, \t, \r) right before also counts as a start: traces store observations
# as JSON strings, so a prompt or path at the start of an output line reads "...\nalice@box:~$".
_ESC = r"(?<=\\[ntr])"
# ...and a match never starts on the letter of such an escape ("\nalice" is not "nalice").
_NOT_ESC = r"(?!(?<=\\)[ntrbfu])"
_PATH_START = r"(?:" + _ESC + r"|(?<![\w.\-~/\\]))(?:[A-Za-z]:)?"
# Folders of a repository that may be called home or users (Django's users app, a home view).
_NOT_REPO = (r"(?!(?:testbed|workspace|repo|app|apps|src|lib|libs|tests?|templates|static|site-packages|"
             r"node_modules|views|api|docs)" + _SEP + r")")
# Home folders: /home/x and /Users/x, also below other roots such as /gpfs/home/x, /data/home/x,
# /scratch/users/x, /mnt/c/Users/x, C:\Users\x and \\wsl.localhost\Ubuntu\home\x, with JSON
# escapes (\\, \/, \u00e9) allowed.
_HOME_ROOTS = (
    _PATH_START + _SEP + r"(?:" + _NOT_REPO + _SEG + _SEP + r"){0,2}(?:home|homes)" + _SEP
    + r"|" + _PATH_START + _SEP + r"(?:(?:scratch|data|nfs|gpfs|lustre|shared|global|work|mnt" + _SEP
    + r"[a-z])" + _SEP + r")?users" + _SEP
    + r"|wsl(?:\.localhost|\$)" + _SEP + r"[^\\/\s\"']{1,64}" + _SEP + r"home" + _SEP)
# A Windows or macOS profile folder whose name holds spaces: C:\Users\Alice Smith\...
HOME_PATH_SPACED = re.compile(
    r"(?i)(" + _PATH_START + _SEP + r"(?:mnt" + _SEP + r"[a-z]" + _SEP + r")?users" + _SEP + r")"
    r"(" + _NCH + r"+(?: " + _NCH + r"+){1,3})(?=[\\/])")
HOME_PATH = re.compile(r"(?i)((?:" + _HOME_ROOTS + r"))(" + _NCH + r"+)")
# The match never takes the "n" of a JSON "\n" before it (that would leave an invalid escape).
EMAIL = re.compile(r"(?:" + _ESC + r"|(?<![A-Za-z0-9._%+\-])" + _NOT_ESC + r")[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+"
                   r"(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}\b")
# Shell prompts from any machine: bobby@gpubox7:~$, root@4f3a2b:/workspace#
_USER_START = r"(?:" + _ESC + r"|(?<![\w.@\-])" + _NOT_ESC + r")"
SHELL_PROMPT = re.compile(_USER_START + r"([A-Za-z_][\w.\-]{0,31})@([A-Za-z0-9][\w\-]*(?:\.[\w\-]+)*)"
                          r"(?=:(?:~|/|\\|\$|#|\s|$))")
# [alice@login01 ~]$ (bash on clusters), alice@Alices-MacBook-Pro ~ % (zsh on a Mac),
# alice@gpubox7 ~/gemma> (fish) and alice@DESKTOP-7Q2M MINGW64 ~/gemma (Git Bash, R3-8).
SHELL_PROMPT_BRACKET = re.compile(r"(?<=\[)([A-Za-z_][\w.\-]{0,31})@([A-Za-z0-9][\w.\-]{0,62})(?=[ \]:])")
SHELL_PROMPT_ZSH = re.compile(_USER_START + r"([A-Za-z_][\w.\-]{0,31})@([A-Za-z0-9][\w\-]*(?:\.[\w\-]+)*)"
                              r"(?= (?:\S{1,80} ?[%$#>](?:\s|$)|(?:MINGW(?:32|64)|MSYS|UCRT64|CLANG(?:32|64|ARM64)"
                              r"|CYGWIN)\b))")
# ssh alice@gpubox7, scp -P 2222 f alice@host:x, rsync ... alice@host (R3-8).
SSH_TARGET = re.compile(r"(?i)(?:" + _ESC + r"|(?<!\w))(?:ssh|scp|sftp|rsync|mosh|sshfs|ssh-copy-id|autossh)\b"
                        r"[^\n@|;&]{0,160}?" + _USER_START + r"([A-Za-z_][\w.\-]{0,31})@([A-Za-z0-9][\w.\-]{0,62})")
# alice@34.120.5.6 anywhere: a user name on a machine named by its address.
USER_AT_IP = re.compile(_USER_START + r"([A-Za-z_][\w.\-]{0,31})@((?:\d{1,3}\.){3}\d{1,3})(?![\w.])")
SHELL_PROMPTS = (SHELL_PROMPT, SHELL_PROMPT_BRACKET, SHELL_PROMPT_ZSH, SSH_TARGET, USER_AT_IP)
# A folder with a person's name at a drive root: D:\Alice Smith\... (R3-8).
DRIVE_NAME_DIR = re.compile(r"(?:" + _ESC + r"|(?<![\w]))([A-Za-z]:(?:\\{1,4}|/))"
                            r"([A-Z][a-z][\w'\-]*(?: [A-Z][a-z][\w'\-]*){1,3})(?=\\|/)")
DRIVE_NAME_KEEP = {"program files", "program data", "windows kits", "system volume information", "my documents",
                   "steam library", "google drive", "my drive", "shared drives", "visual studio", "android sdk",
                   "user"}
# A macOS volume name: /Volumes/Alice Smith SSD/... (R3-8).
VOLUME_NAME = re.compile(r"(?:" + _ESC + r"|(?<![\w.\-~/\\]))(\\?/Volumes\\?/)([^/\\\n\"'<>|*?:]{1,64}?)(?=\\?/)")
# A Windows network share host: \\ALICE-PC\runs (R3-8). Written with two or four backslashes.
UNC_HOST = re.compile(r"(?:" + _ESC + r"|(?<![\w\\:/.]))((?:\\\\){1,2})([A-Za-z][\w\-]{1,62})(?=\\{1,4}[\w$.\-])")
UNC_KEEP = {"host", "localhost", "wsl"}
# An e-mail address with its @ percent-encoded: alice.smith%40gmail.com (R3-8).
EMAIL_PCT = re.compile(r"(?:" + _ESC + r"|(?<![A-Za-z0-9._%+\-])" + _NOT_ESC + r")[A-Za-z0-9._+\-]+%40[A-Za-z0-9\-]+"
                       r"(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}\b")
# Tunnel host names point at one person's machine: 34-120-5-6.ngrok-free.app (R3-8).
TUNNEL_HOST = re.compile(r"(?i)(?<![\w\-.])([a-z0-9][a-z0-9\-]{0,62})\.(?=(?:ngrok-free\.app|ngrok-free\.dev|ngrok\.app|"
                         r"ngrok\.dev|ngrok\.io|trycloudflare\.com|loca\.lt|serveo\.net|gradio\.live|proxy\.runpod\.net|"
                         r"lhr\.life|localhost\.run)\b)")
# An address written with dashes inside a host name: ec2-34-120-5-6.compute-1.amazonaws.com.
DASHED_IP = re.compile(r"(?:(?<=ec2-)|(?<![\d.\-]))(\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3})(?=\.[A-Za-z])")
IPV4 = re.compile(r"(?:" + _ESC + r"|\b)(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6 = re.compile(r"(?:" + _ESC + r"|(?<![\w:.])" + _NOT_ESC + r")(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}"
                  r"(?![\w:]|\.\d)")
KEEP_EMAIL = re.compile(r"(?i)(noreply|no-reply|@example\.(com|org|net)$|^git@|@localhost|@redacted\.invalid$)")
COMMON_WORDS = {"root", "user", "admin", "ubuntu", "runner", "kaggle", "jovyan", "colab", "localhost",
                "test", "home", "users", "default", "guest", "codespace", "vscode", "docker"}
PLACEHOLDER_NAMES = COMMON_WORDS | {"user", "shared", "public"}


def _public_ip(text: str) -> bool:
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return False
    if addr.version == 6:
        return bool(addr.is_global)
    return not (addr.is_private or addr.is_loopback or addr.is_unspecified or addr.is_link_local
                or addr.is_reserved or addr.is_multicast)


def _unc_name(name: str) -> bool:
    """True for a host name in \\\\HOST\\share that names a machine: not a placeholder, and
    either NetBIOS style (capitals, digits, hyphens: ALICE-PC) or holding a digit or a hyphen
    without starting like an escape. So escaped text such as \\\\u2502, \\\\x1F, \\\\nAssertionError
    or LaTeX \\\\alpha inside a JSON string stays as it is."""
    if name.lower() in UNC_KEEP or re.match(r"[uUxX][0-9A-Fa-f]{2,}", name):  # u2502, U0001F1E6, x1F escapes
        return False
    if re.fullmatch(r"[A-Z0-9\-]*[A-Z][A-Z0-9\-]*", name):
        return True
    return bool(re.search(r"[0-9\-]", name)) and not re.match(r"[bfnrtuvx0-9]", name)


def _dashed_public(text: str) -> bool:
    return _public_ip(text.replace("-", "."))


def find_personal(text: str):
    """Personal details the scrubber replaces: (rule, offset) for each one still present."""
    hits = []
    for rx in (HOME_PATH_SPACED, HOME_PATH):
        for m in rx.finditer(text):
            if m.group(2).lower() not in PLACEHOLDER_NAMES:
                hits.append(("home-path", m.start()))
    for m in DRIVE_NAME_DIR.finditer(text):
        if m.group(2).lower() not in DRIVE_NAME_KEEP:
            hits.append(("home-path", m.start(2)))
    for m in VOLUME_NAME.finditer(text):
        if m.group(2) != "volume":
            hits.append(("home-path", m.start(2)))
    for m in UNC_HOST.finditer(text):
        if _unc_name(m.group(2)):
            hits.append(("host-name", m.start(2)))
    for m in EMAIL.finditer(text):
        if not KEEP_EMAIL.search(m.group(0)):
            hits.append(("email", m.start()))
    for m in EMAIL_PCT.finditer(text):
        if not KEEP_EMAIL.search(m.group(0).replace("%40", "@")):
            hits.append(("email", m.start()))
    for m in TUNNEL_HOST.finditer(text):
        if m.group(1).lower() != "tunnel":
            hits.append(("host-name", m.start()))
    for rx in SHELL_PROMPTS:
        for m in rx.finditer(text):
            if m.group(1).lower() not in PLACEHOLDER_NAMES or m.group(2).lower() != "host":
                hits.append(("shell-prompt", m.start(1)))
    for m in DASHED_IP.finditer(text):
        if _dashed_public(m.group(1)):
            hits.append(("public-ip", m.start()))
    for rx in (IPV4, IPV6):
        for m in rx.finditer(text):
            if _public_ip(m.group(0)):
                hits.append(("public-ip", m.start()))
    return hits


def local_names(extra_words=()):
    names = {getpass.getuser(), socket.gethostname().split(".")[0]}
    for var in ("USER", "USERNAME", "LOGNAME", "COMPUTERNAME", "HOSTNAME"):
        names.add(os.environ.get(var) or "")
    names.update(w.strip() for w in extra_words if isinstance(w, str))
    # Only a bare family or vendor word (a machine called "gemma") is left out: replacing it
    # would rewrite model names in traces. Names that contain one (gemma-rig, claude-dupont)
    # are replaced like any other; home folders are replaced by the path rules anyway.
    return sorted(w for w in names if w and len(w) >= 4 and w.lower() not in COMMON_WORDS
                  and w.lower() not in FAMILY_WORDS)


class Scrubber:
    """Removes secrets and personal details from logs, traces, metadata and other text.

    Code (agent patches, task rows) is never altered, because a changed patch no longer
    applies. Secret-like strings and personal details in agent patches are recorded in
    `code_hits` and stop the build until the person accepts them. Every change is counted.
    """

    def __init__(self, extra_words=()):
        self.counts = collections.Counter()
        self.kept = collections.Counter()
        self.skipped = collections.Counter()
        self.code_hits = []  # (attempt id, [rule names])
        words = set()
        for w in local_names(extra_words):
            words.add(w)
            escaped = json.dumps(w)[1:-1]  # how the name appears in a JSON file written as ASCII
            if escaped != w:
                words.add(escaped)
        self.word_re = None
        if words:
            alt = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
            self.word_re = re.compile(r"(?i)(?:" + _ESC + r"|(?<![A-Za-z0-9_])" + _NOT_ESC + r")(" + alt +
                                      r")(?![A-Za-z0-9_])")

    def _sub(self, name, rx, repl, text):
        new, n = rx.subn(repl, text)
        if n:
            self.counts[name] += n
        return new

    def secrets(self, text: str) -> str:
        for name, rx, repl in SECRET_RULES:
            text = self._sub(name, rx, repl, text)
        return text

    def personal(self, text: str) -> str:
        def home(m):
            if m.group(2).lower() == "user":
                return m.group(0)
            self.counts["home-path"] += 1
            return m.group(1) + "user"

        text = HOME_PATH_SPACED.sub(home, text)
        text = HOME_PATH.sub(home, text)

        def group2(placeholder, keep, rule):
            """Replace group 2 of a match with placeholder, unless keep(group 2)."""
            def sub(m):
                if keep(m.group(2)):
                    return m.group(0)
                self.counts[rule] += 1
                s = m.start(0)
                return m.group(0)[:m.start(2) - s] + placeholder + m.group(0)[m.end(2) - s:]
            return sub

        text = DRIVE_NAME_DIR.sub(group2("user", lambda v: v.lower() in DRIVE_NAME_KEEP, "home-path"), text)
        text = VOLUME_NAME.sub(group2("volume", lambda v: v == "volume", "home-path"), text)
        text = UNC_HOST.sub(group2("host", lambda v: not _unc_name(v), "host-name"), text)

        def email(m):
            if KEEP_EMAIL.search(m.group(0)):
                return m.group(0)
            self.counts["email"] += 1
            return "email@redacted.invalid"

        text = EMAIL.sub(email, text)

        def email_pct(m):
            if KEEP_EMAIL.search(m.group(0).replace("%40", "@")):
                return m.group(0)
            self.counts["email"] += 1
            return "email%40redacted.invalid"

        text = EMAIL_PCT.sub(email_pct, text)

        def tunnel(m):
            if m.group(1).lower() == "tunnel":
                return m.group(0)
            self.counts["host-name"] += 1
            return "tunnel."

        text = TUNNEL_HOST.sub(tunnel, text)

        def prompt(m):
            if m.group(1).lower() == "user" and m.group(2).lower() == "host":
                return m.group(0)
            self.counts["shell-prompt"] += 1
            s = m.start(0)  # SSH_TARGET's match starts at the command; keep it
            return m.group(0)[:m.start(1) - s] + "user@host" + m.group(0)[m.end(2) - s:]

        for rx in SHELL_PROMPTS:
            text = rx.sub(prompt, text)

        def dashed(m):
            if not _dashed_public(m.group(1)):
                return m.group(0)
            self.counts["public-ip"] += 1
            return "0-0-0-0"

        text = DASHED_IP.sub(dashed, text)

        def ip(m):
            if not _public_ip(m.group(0)):
                return m.group(0)
            self.counts["public-ip"] += 1
            return "0.0.0.0" if "." in m.group(0) else "::"

        text = IPV4.sub(ip, text)
        text = IPV6.sub(ip, text)
        if self.word_re:
            text = self._sub("username-or-host", self.word_re, "user", text)
        return text

    def text(self, text: str) -> str:
        return self.personal(self.secrets(text))

    def obj(self, o):
        """Clean every string inside a metadata value, keys included."""
        if isinstance(o, str):
            return self.text(o)
        if isinstance(o, list):
            return [self.obj(v) for v in o]
        if isinstance(o, dict):
            return {(self.text(k) if isinstance(k, str) else k): self.obj(v) for k, v in o.items()}
        return o

    def hits(self, text: str) -> list:
        """Names of the secret, personal and local-name rules that match a text."""
        found = find_secrets(text) + find_personal(text)
        if self.word_re:
            found += [("username-or-host", m.start()) for m in self.word_re.finditer(text)]
        return sorted({h[0] for h in found})

    def copy(self, src: Path, dst: Path, code: bool = False, label=None) -> bool:
        """Copy one file. Text is cleaned; code is copied unchanged but checked.
        Links and credential files and databases are never copied. Text with a UTF-16 or
        UTF-32 byte-order mark is decoded and written as UTF-8. Every copy streams."""
        src, dst = Path(src), Path(dst)
        if is_link(src):
            self.skipped["links (never followed)"] += 1
            return False
        if forbidden_file(src.parts[-1:]) or forbidden_file(dst.parts[-1:]):
            self.skipped["credential or database files"] += 1
            return False
        if not src.is_file():
            self.skipped["files that could not be read"] += 1
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if code:
                shutil.copyfile(src, dst)
                if is_text_file(src):
                    found = set()
                    for _, chunk in iter_text_chunks(src, strict=False):
                        found.update(self.hits(chunk))
                    if found:
                        self.code_hits.append((label, sorted(found)))
                return True
            if is_text_file(src):
                stream_text(src, dst, self.text)
            else:
                shutil.copyfile(src, dst)
        except OSError:
            self.skipped["files that could not be read"] += 1
            try:
                dst.unlink()
            except OSError:
                pass
            return False
        return True


def find_secrets(text: str):
    hits = []
    for name, rx, _ in SECRET_RULES:
        for m in rx.finditer(text):
            if "[REDACTED" in m.group(0):
                continue
            hits.append((name, m.start()))
    return hits


# ----------------------------------------------------------------------------- scanning

def walk(roots, max_depth=12):
    for root in roots:
        root = Path(root).expanduser().resolve()
        if not root.exists():
            print(f"  skipped (not found): {root}", file=sys.stderr)
            continue
        if is_link(root):
            print(f"  skipped (a link, never followed): {root}", file=sys.stderr)
            continue
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            depth = len(Path(dirpath).parts) - base_depth
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                           and depth < max_depth and not is_link(os.path.join(dirpath, d))]
            yield Path(dirpath), dirnames, filenames


def walk_files(root: Path, skip_hidden: bool = True):
    """Regular files below a folder. Links (and junctions) are never followed."""
    if is_link(root):
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not (skip_hidden and d.startswith("."))
                             and not is_link(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if plain_file(p):
                yield p


def _sub_dir(path: Path, sub: str):
    """A standard subfolder of a results folder, or None when it is missing or a link."""
    d = path / sub
    return d if d.is_dir() and not is_link(d) else None


def is_results_dir(path: Path, filenames) -> bool:
    if "task_results.jsonl" in filenames and plain_file(path / "task_results.jsonl"):
        return True
    traces = _sub_dir(path, "traces")
    try:
        return bool(traces) and any(plain_file(p) for p in traces.glob("trace_*.json"))
    except OSError:
        return False


def results_attempts(path: Path, problems=None):
    """Yield one (instance id, task_results row, files) per attempt in a harness results folder.

    Links are never followed. A task_results.jsonl that cannot be read is noted in problems
    (a list) and the attempts still come from their trace and patch files (R3-12)."""
    rows = {}
    tr = path / "task_results.jsonl"
    if plain_file(tr):
        try:
            for row in iter_jsonl(tr):
                iid = row.get("instance_id") if isinstance(row, dict) else None
                if isinstance(iid, str) and iid:
                    rows[iid] = row  # the last line for an instance wins
        except OSError:
            if problems is not None:
                problems.append(f"{tr}: cannot be read")
    ids = set(rows)
    for sub, pat in (("traces", "trace_*.json"), ("patches", "*.patch")):
        d = _sub_dir(path, sub)
        if d:
            try:
                for p in d.glob(pat):
                    if plain_file(p):
                        ids.add(p.stem[len("trace_"):] if sub == "traces" else p.stem)
            except OSError:
                if problems is not None:
                    problems.append(f"{d}: cannot be read")
    dirs = {sub: _sub_dir(path, sub) for sub in RESULT_SUBDIRS}
    for iid in sorted(ids):
        files = {
            "trace": dirs["traces"] / f"trace_{iid}.json" if dirs["traces"] else None,
            "patch": dirs["patches"] / f"{iid}.patch" if dirs["patches"] else None,
            "test_output": dirs["test_outputs"] / f"{iid}.log" if dirs["test_outputs"] else None,
            "log": dirs["logs"] / f"{iid}.log" if dirs["logs"] else None,
        }
        yield iid, rows.get(iid, {}), {k: v for k, v in files.items() if v is not None and plain_file(v)}


def leftover_files(path: Path, used) -> list:
    """Files in a results folder that no attempt uses (R3-10): run-level files beside
    task_results.jsonl and unknown files in traces/, patches/, test_outputs/ and logs/
    (renamed or gzipped traces, test_outputs/<id>.txt). Links are never followed. Other
    subfolders are left to the scan, which finds nested runs and packages there."""
    used = {Path(p).resolve() for p in used}
    out = []
    try:
        top = sorted(path.iterdir())
    except OSError:
        return out
    for p in top:
        if p.name in ("task_results.jsonl",) + PACKAGE_CONFIGS or not plain_file(p):
            continue
        if p.resolve() not in used:
            out.append(p)
    for sub in RESULT_SUBDIRS:
        d = _sub_dir(path, sub)
        if d:
            out += [p for p in walk_files(d, skip_hidden=False) if p.resolve() not in used]
    return out


def trace_model(trace_path: Path):
    """The first model name in a trace and its schema (kept for older callers)."""
    info = trace_info(trace_path)
    models = sorted(info["models"])
    return (models[0] if models else None), info["schema"]


def group_key(path: Path, instance_ids, digits: bool = False) -> str:
    """Folder pattern shared by the attempts of one run: task names and repeat labels become *.

    With digits=True every number also becomes # (used to merge numbered task batches).
    """
    ids = [i.lower() for i in instance_ids if isinstance(i, str) and i]
    parts = []
    for seg in path.parts:
        low = seg.lower()
        if REPEAT_SEG.match(seg) or any(i in low for i in ids):
            parts.append("*")
        elif digits:
            parts.append(re.sub(r"\d+", "#", seg))
        else:
            parts.append(seg)
    return Path(*parts).as_posix()


def repeat_label(path: Path) -> str | None:
    labels = [seg for seg in path.parts if REPEAT_SEG.match(seg)]
    return labels[-1] if labels else None


def find_package_dir(path: Path, levels: int = 5):
    cur = path
    for _ in range(levels):
        for cand in (cur, cur / "package", cur / "submission", cur / "agent"):
            if cand.is_dir() and not is_link(cand) and any(plain_file(cand / c) for c in ROOT_CONFIGS):
                return cand
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def package_files(pkg: Path):
    """The configuration files of an agent package: the root config, eval_config.yaml, and text
    files under prompts/, configs/, sub_agents/ and skills/. Folders holding results are never read."""
    out = []
    if is_link(pkg):
        return out
    for name in PACKAGE_CONFIGS:
        p = pkg / name
        if plain_file(p):
            out.append(Path(name))
    for sub in PACKAGE_SUBDIRS:
        base = pkg / sub
        if not base.is_dir() or is_link(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dp = Path(dirpath)
            if is_results_dir(dp, set(filenames)):
                dirnames[:] = []
                continue
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and d not in RESULT_DIR_NAMES
                                 and d != "adapters" and not d.startswith(".") and not is_link(dp / d))
            for name in sorted(filenames):
                p = dp / name
                rel = p.relative_to(pkg)
                if not plain_file(p) or p.suffix.lower() not in PACKAGE_EXTS:
                    continue
                if forbidden_file(rel.parts) or safe_size(p) > PACKAGE_FILE_MAX:
                    continue
                out.append(rel)
    return sorted(out)


def package_id(pkg: Path) -> str:
    h = hashlib.sha256()
    for rel in package_files(pkg):
        h.update(rel.as_posix().encode())
        h.update(b"\0")
        try:
            h.update((pkg / rel).read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:12]


def sniff_jsonl(path: Path):
    row = first_jsonl_row(path)
    if not isinstance(row, dict):
        return None
    if {"instance_id", "repo", "base_commit"} <= row.keys() and ("problem_statement" in row or "patch" in row):
        return "tasks"
    if row.keys() & {"url", "status_code", "method", "request_index", "max_tokens", "tool_choice", "stream"}:
        return "request_log"  # raw model API traffic: duplicates the traces, not training rows
    if "messages" in row or "conversations" in row or ("prompt" in row and "completion" in row):
        return "training"
    if "idea" in row and ("result" in row or "effect" in row):
        return "experiments"
    return None


def sniff_csv(path: Path):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            header = f.readline().strip().lower()
    except OSError:
        return None
    if header.startswith("ref,") and "publicscore" in header and "privatescore" in header:
        return "uploads"
    return None


def zip_has_package(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as z:
            names = {Path(n).name for n in z.namelist() if n.count("/") <= 1}
    except (zipfile.BadZipFile, OSError):
        return False
    return any(c in names for c in ROOT_CONFIGS)


def count_lines(path: Path) -> int:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


FINGERPRINT_BYTES = 1024 ** 2


def adapter_fingerprint(path: Path, filenames) -> str:
    """A cheap content fingerprint of an adapter folder: the adapter_config.json hash and, for
    each weights file, its size and the SHA-256 of its first and last MiB. Copies of the same
    adapter in many package folders get the same fingerprint without reading whole files."""
    h = hashlib.sha256()
    try:
        if is_link(path / "adapter_config.json"):
            raise OSError("link")
        h.update(sha256_file(path / "adapter_config.json").encode())
    except OSError:
        h.update(b"no-config")
    parts = []
    for f in filenames:
        if not (f.endswith(".safetensors") or f.endswith(".bin")):
            continue
        p = path / f
        if is_link(p):
            continue
        try:
            size = p.stat().st_size
            with open(p, "rb") as fh:
                head = hashlib.sha256(fh.read(FINGERPRINT_BYTES)).hexdigest()
                fh.seek(max(0, size - FINGERPRINT_BYTES))
                tail = hashlib.sha256(fh.read(FINGERPRINT_BYTES)).hexdigest()
        except OSError:
            continue
        parts.append(f"{size}:{head}:{tail}")
    for part in sorted(parts):
        h.update(b"\0" + part.encode())
    return h.hexdigest()


def adapter_entry(path: Path, filenames, in_package: bool, fingerprint: str = None) -> dict:
    cfg = (read_json(path / "adapter_config.json", {}) if not is_link(path / "adapter_config.json") else {}) or {}
    cfg = cfg if isinstance(cfg, dict) else {}
    weights = [f for f in filenames if (f.endswith(".safetensors") or f.endswith(".bin")) and not is_link(path / f)]
    aid = short(fingerprint) if fingerprint else short(str(path) + json.dumps(cfg, sort_keys=True))
    return {"id": aid, "path": str(path), "copies": [], "include": True,
            "include_weights": in_package, "weights_size": sum(safe_size(path / f) for f in weights),
            "base_model": cfg.get("base_model_name_or_path"), "rank": cfg.get("r"),
            "alpha": cfg.get("lora_alpha"), "target_modules": cfg.get("target_modules"),
            "training_set": None, "teacher_models": None, "trained_on_competition_tasks": None,
            "results": None}


def scan(roots, out_plan: Path, competition_tasks=None):
    loaded = load_competition_tasks(competition_tasks)
    if loaded:
        print(f"Read {loaded} competition task rows from {competition_tasks}.")
    elif not competition_keys_loaded():
        print("No competition task list given (--competition-tasks). Competition tasks cannot be "
              "recognised, so build will keep everything private.")
    runs = collections.OrderedDict()
    task_groups = collections.OrderedDict()
    packages, adapters, training, uploads, notes, zips = {}, {}, [], [], [], []
    checkpoints = collections.defaultdict(list)
    seen_traces = set()
    print(f"Scanning {len(roots)} folder(s) ...")
    n_dirs = 0
    for path, dirnames, filenames in walk(roots):
        n_dirs += 1
        if n_dirs % 5000 == 0:
            print(f"  {n_dirs} folders read ...")
        fset = set(filenames)
        if is_results_dir(path, fset):
            read_problems = []
            attempts = list(results_attempts(path, read_problems))
            for problem in read_problems:
                print(f"  {problem}; its attempts are read from their files", file=sys.stderr)
            if attempts:
                gk = group_key(path, [a[0] for a in attempts])
                run = runs.setdefault(gk, {"dirs": [], "attempts": 0, "duplicates": 0, "schema": None,
                                           "models": collections.Counter(), "without_model": 0,
                                           "package_dir": None, "competition": 0, "own": 0})
                run["dirs"].append(str(path))
                for iid, row, files in attempts:
                    info = trace_info(files["trace"]) if "trace" in files else None
                    if info and info["sha"]:
                        # The same trace on another task is another attempt (R2-14).
                        if (info["sha"], iid) in seen_traces:
                            run["duplicates"] += 1  # a copy of an attempt already counted
                            continue
                        seen_traces.add((info["sha"], iid))
                    run["attempts"] += 1
                    if is_competition_task(iid, row.get("repo"), row.get("base_commit")) or \
                            (info and info["statement"]):
                        run["competition"] += 1
                    else:
                        run["own"] += 1
                    if info:
                        run["schema"] = run["schema"] or info["schema"]
                        run["models"].update(info["models"])
                    if not info or not info["models"]:
                        run["without_model"] += 1
                if not run["package_dir"]:
                    pkg = find_package_dir(path)
                    if pkg:
                        run["package_dir"] = str(pkg)
            dirnames[:] = [d for d in dirnames if d not in ("traces", "patches", "test_outputs", "logs")]
        if any(c in fset for c in ROOT_CONFIGS):
            pid = package_id(path)
            packages.setdefault(pid, {"id": pid, "path": str(path), "include": True,
                                      "kaggle_refs": [], "submission_zip_sha256": None, "description": None})
        if "adapter_config.json" in fset:
            if CHECKPOINT_DIR.match(path.name):
                checkpoints[str(path.parent)].append((path, list(filenames)))
            else:
                # Weights default on only for adapters inside an agent package (what was submitted).
                # Loose copies default off; the agent turns on the final ones.
                in_package = path.parent.name == "adapters" and any(
                    plain_file(path.parent.parent / c) for c in ROOT_CONFIGS)
                fp = adapter_fingerprint(path, filenames)
                entry = adapters.get(short(fp))
                if entry:  # a copy of an adapter already found: one entry lists every copy
                    entry["copies"].append(str(path))
                    entry["include_weights"] = entry["include_weights"] or in_package
                else:
                    entry = adapter_entry(path, filenames, in_package, fp)
                    adapters[entry["id"]] = entry
        for name in filenames:
            p = path / name
            low = name.lower()
            if is_link(p):
                continue  # links are never followed (R3-7)
            if low.endswith(".jsonl") and name != "task_results.jsonl":
                kind = sniff_jsonl(p)
                if kind == "tasks":
                    try:
                        rows = [r for r in iter_jsonl(p) if isinstance(r, dict)]
                    except OSError:
                        print(f"  {p}: cannot be read", file=sys.stderr)
                        continue
                    ids = [r.get("instance_id", "") for r in rows]
                    gk = group_key(path, ids, digits=True) + "/" + re.sub(r"\d+", "#", name)
                    g = task_groups.setdefault(gk, {"paths": [], "ids": set(), "competition": set(),
                                                    "base": set(), "snapshots_dirs": []})
                    g["paths"].append(str(p))
                    for r in rows:
                        iid = r.get("instance_id")
                        iid = iid if isinstance(iid, str) else json.dumps(iid)
                        g["ids"].add(iid)
                        which = competition_row_kind(r)
                        if which == "organiser":
                            g["competition"].add(iid)
                        elif which == "base":
                            g["base"].add(iid)
                    snaps = path / "snapshots"
                    if snaps.is_dir() and not is_link(snaps):
                        g["snapshots_dirs"].append(str(snaps))
                elif kind == "training":
                    training.append({"id": short(str(p)), "path": str(p), "include": True,
                                     "rows": count_lines(p), "teacher_models": None, "task_source": None,
                                     "filter": None, "used_for_adapters": None})
                elif kind == "experiments":
                    notes.append({"id": short(str(p)), "path": str(p), "include": True, "kind": "experiments"})
            elif low.endswith(".csv") and sniff_csv(p) == "uploads":
                uploads.append({"id": short(str(p)), "path": str(p), "include": True})
            elif low.endswith(".zip") and 0 < safe_size(p) < 4 * 1024 ** 3 and zip_has_package(p):
                try:
                    zips.append({"path": str(p), "sha256": sha256_file(p), "size": safe_size(p)})
                except OSError:
                    pass

    # Training checkpoints: one line per training folder instead of one adapter each.
    for parent, cps in checkpoints.items():
        owner = next((a for a in adapters.values() if a["path"] == parent or parent in a["copies"]), None)
        if owner:
            owner["checkpoints"] = len(cps)
            continue
        latest_path, latest_files = max(cps, key=lambda c: int(re.findall(r"\d+", c[0].name)[-1]))
        fp = adapter_fingerprint(latest_path, latest_files)
        if short(fp) in adapters:
            adapters[short(fp)]["copies"].append(str(latest_path))
            continue
        entry = adapter_entry(latest_path, latest_files, False, fp)
        entry.update({"include": False, "checkpoints": len(cps),
                      "note": f"latest of {len(cps)} training checkpoints in {parent}; others not listed"})
        adapters[entry["id"]] = entry
    distinct = sum(a["weights_size"] for a in adapters.values())
    with_copies = sum(a["weights_size"] * (1 + len(a["copies"])) for a in adapters.values())
    n_copies = sum(len(a["copies"]) for a in adapters.values())

    plan_runs = []
    for gk, run in runs.items():
        models = sorted(run["models"])
        aliases = package_aliases(run["package_dir"])
        kind = combined_kind(resolve_models(models, aliases)) if not run["without_model"] else "unknown"
        plan_runs.append({
            "id": short(gk), "group": gk, "dirs": run["dirs"], "include": True,
            "attempts": run["attempts"], "duplicate_attempts": run["duplicates"],
            "competition_attempts": run["competition"], "own_attempts": run["own"],
            "attempts_without_model": run["without_model"],
            # The run model is filled only when every trace names the same model; attempts
            # without a model name must not inherit a guess.
            "models": dict(run["models"]),
            "model": models[0] if len(models) == 1 and not run["without_model"] else None,
            "model_kind": kind, "trace_schema": run["schema"],
            "package_id": package_id(Path(run["package_dir"])) if run["package_dir"] else None,
            "adapter_id": None, "harness": "swegemma", "harness_version": None,
            "hardware": None, "purpose": None, "date": None, "notes": None,
        })
        if run["package_dir"]:
            pid = plan_runs[-1]["package_id"]
            packages.setdefault(pid, {"id": pid, "path": run["package_dir"], "include": True,
                                      "kaggle_refs": [], "submission_zip_sha256": None,
                                      "description": None})
    # A file holding only copies of competition tasks is the organiser's data: excluded from the
    # start. Own tasks that only share a competition base commit go to the private bucket (R3-10).
    tasks = [{"id": short(gk), "group": gk, "paths": g["paths"],
              "include": len(g["competition"]) < len(g["ids"]),
              "rows": len(g["ids"]), "competition_rows": len(g["competition"]),
              "competition_base_rows": len(g["base"]),
              "snapshots_dirs": g["snapshots_dirs"], "include_snapshots": True,
              "source": None, "licence": None, "how_built": None, "statement_author": None}
             for gk, g in task_groups.items()]
    plan = {
        "tool_version": TOOL_VERSION,
        "created_utc": now_utc(),
        "roots": [str(Path(r).expanduser().resolve()) for r in roots],
        "competition_tasks_file": str(Path(competition_tasks).resolve()) if competition_tasks else None,
        # contact goes only into the private dataset (build), never into a public file.
        "contributor": {"kaggle_username": None, "credit_name": None, "team_name": None,
                        "contact_ok": None, "co_author_ok": None, "public_counts_ok": None,
                        "affiliation": None, "contact": None, "local_names": []},
        "consent": {"public_licence": PUBLIC_LICENCE, "share_private_with": CURATOR_KAGGLE,
                    "approved_by_person": False},
        "accept_patch_hits": [],
        # Adapter alias -> base model, for LoRA runs whose traces name the alias and that have no
        # package beside them. A restricted model name can never be an alias.
        "model_aliases": {},
        "runs": plan_runs,
        "packages": list(packages.values()),
        "submission_zips": zips,
        "adapters": list(adapters.values()),
        "adapter_weights": {"distinct_bytes": distinct, "with_copies_bytes": with_copies, "copies": n_copies},
        "task_sets": tasks,
        "training_sets": training,
        "uploads": uploads,
        "notes": notes,
        "extras": [],
        "todo": [
            "Fill contributor.* (ask the person once).",
            "Put other user names and machine names (rented GPU machines, Colab, a second PC) in "
            "contributor.local_names.",
            "Fill null fields where your files say the answer; leave null when unknown. Never guess.",
            "Set include=false for anything the person does not want to share.",
            "Link runs to packages and adapters (package_id, adapter_id) where the scan could not.",
            "If traces name an adapter alias instead of a model and no package declares it, add the alias "
            "and its base model to model_aliases, for example {\"localization-a\": \"gemma-4-31b-it\"}. "
            "Such attempts stay private; they count as the base model for the curator.",
            "Set statement_author for each task set: \"human\" when people wrote the issues, otherwise the "
            "model that wrote them. Rows stay private unless it is \"human\", Gemma or an open model.",
            "Write notes/experiments.jsonl from git history and notes, then add it under notes.",
            "Add the Kaggle upload list: kaggle competitions submissions -c " + COMPETITION + " --csv",
        ],
    }
    write_json(out_plan, plan)
    total = sum(r["attempts"] for r in plan_runs)
    dups = sum(r["duplicate_attempts"] for r in plan_runs)
    print(f"Found {len(plan_runs)} runs with {total} attempts ({dups} copies of the same attempts skipped), "
          f"{len(packages)} agent packages, {len(adapters)} adapters, {len(tasks)} task files, "
          f"{len(training)} training files, {len(uploads)} upload lists, {len(zips)} submission archives.")
    if adapters:
        print(f"Adapters: {len(adapters)} distinct, {n_copies} more copies listed under them; weights "
              f"{human_size(distinct)} distinct ({human_size(with_copies)} counting every copy).")
    print(f"Wrote {out_plan}. Review it, then run: python pack.py build")
    return plan


# ----------------------------------------------------------------------------- building

FILE_LAYOUT = {"trace": ("traces", ".json"), "patch": ("patches", ".patch"),
               "test_output": ("test_outputs", ".log"), "log": ("logs", ".log")}


class Bucket:
    def __init__(self, root: Path, name: str):
        self.root, self.name = root / name, name
        self.counts = collections.Counter()
        self.items = collections.defaultdict(list)

    def path(self, *parts) -> Path:
        return self.root.joinpath(*parts)


def _as_list(v):
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def teacher_reasons(teachers) -> list:
    teachers = _as_list(teachers)
    if not teachers:
        return ["teacher_models not named"]
    kind = combined_kind(teachers)
    if kind == "restricted-teacher":
        return ["restricted teacher model"]
    if kind == "unknown":
        return ["teacher model not recognised as Gemma or open"]
    return []


def dataset_slug(user, private: bool) -> str:
    """Kaggle slug, at most 50 characters. The private slug always keeps its suffix, so it
    never equals the public one."""
    base = re.sub(r"[^a-z0-9-]+", "-", f"{COLLECTION}-{(user or 'you').lower()}").strip("-")
    base = base[:SLUG_MAX - len(PRIVATE_SUFFIX)].rstrip("-")
    return base + (PRIVATE_SUFFIX if private else "")


def dataset_metadata(user, private: bool) -> dict:
    """Kaggle dataset-metadata.json. The private dataset holds the whole contribution folder;
    the public one (only after the curator's approval) holds public/ alone."""
    title = f"Gemma agent community {'private ' if private else ''}data"[:50]
    return {"title": title, "id": f"{user or 'YOUR_KAGGLE_USERNAME'}/{dataset_slug(user, private)}",
            "subtitle": f"{COLLECTION}: runs, tasks and adapters from the Gemma 4 agent competition"[:80],
            "licenses": [{"name": "other" if private else PUBLIC_LICENCE}], "keywords": []}


def content_hit_names(text: str, scrub=None) -> list:
    """Secret and personal rules that match a text (plus local names when a Scrubber is given)."""
    if scrub is not None:
        return scrub.hits(text)
    return sorted({h[0] for h in find_secrets(text) + find_personal(text)})


def task_row_reasons(raw: bytes, scrub=None, row=None) -> list:
    """Why one task row (its raw line) must stay private, or []: not valid UTF-8, a secret, a
    personal detail or local name, a competition id or statement anywhere in the line, or a
    model name that is not Gemma or open (a statement written by GPT, R3-3)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ["row is not valid UTF-8"]
    if "\x00" in text:
        return ["row holds NUL bytes"]
    reasons = [f"row holds {name}" for name in content_hit_names(text, scrub)]
    hit = text_competition_hit(text)
    if hit:
        reasons.append(hit if hit == NO_TASK_LIST else f"row holds {hit}")
    if row is None:
        try:
            row = json.loads(text)
        except ValueError:
            row = None
    if row_model_problems(text, row):
        reasons.append("row names a model that is not Gemma or open")
    return reasons


def _member_problem(name: str, size: int, read, scrub=None):
    """Why one archive member keeps a snapshot private, as "reason: member", or None."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if name.startswith(("/", "\\")) or ".." in parts or re.match(r"^[A-Za-z]:", name):
        return f"unsafe member path: {name}"
    if forbidden_file(parts):
        return f"holds a credential file or database: {name}"
    hit = text_competition_hit(name)
    if hit:
        return f"{hit} in a member name: {name}"
    if size > SNAPSHOT_MEMBER_MAX:
        return f"member too large to search: {name}"
    problem, text = bytes_problem(read())
    if problem:
        if Path(name).suffix.lower() in SNAPSHOT_BINARY_EXTS:
            return None
        return f"holds a file that cannot be searched: {name}"
    found = content_hit_names(text, scrub)
    if found:
        return f"holds {', '.join(found)}: {name}"
    hit = text_competition_hit(text)
    if hit:
        return f"holds {hit}: {name}"
    return None


def snapshot_problems(path: Path, scrub=None) -> list:
    """Why a repository snapshot archive must stay private ([] when it may be public). Every
    member name and every text member is scanned like any other public text. Links, unsafe
    paths, credential files and binary members other than images and fonts keep it private."""
    low = path.name.lower()
    try:
        if low.endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    if info.is_dir():
                        continue
                    r = _member_problem(info.filename, info.file_size, lambda: z.read(info), scrub)
                    if r:
                        return [r]
        elif low.endswith((".tar", ".tar.gz", ".tgz")):
            with tarfile.open(path, "r:*") as t:
                for m in t:
                    if m.isdir():
                        continue
                    if not m.isfile():
                        return [f"holds a link or special file: {m.name}"]
                    r = _member_problem(m.name, m.size, lambda: t.extractfile(m).read(), scrub)
                    if r:
                        return [r]
        else:
            return [f"archive format cannot be opened with the standard library: {path.name}"]
    except (OSError, EOFError, RuntimeError, ValueError, zipfile.BadZipFile, tarfile.TarError):
        return [f"archive cannot be read: {path.name}"]
    return []


def verify_checksums(root: Path) -> list:
    """Problems with a bucket's SHA256SUMS: missing, a file not listed, a listed file missing
    or changed. Every file in a bucket must be listed."""
    root = Path(root)
    sums = root / "SHA256SUMS"
    if not sums.is_file():
        return ["SHA256SUMS missing"]
    listed = {}
    with open(sums, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            digest, _, rel = line.partition("  ")
            listed[rel] = digest
    problems = []
    present = set()
    for p in sorted(root.rglob("*")):
        link = is_link(p)
        if p.is_file() and p.name != "SHA256SUMS" or link:
            rel = p.relative_to(root).as_posix()
            present.add(rel)
            if rel not in listed:
                problems.append(f"{rel}: not listed in SHA256SUMS")
            elif link:
                problems.append(f"{rel}: a link (links are never followed)")
            elif sha256_file(p) != listed[rel]:
                problems.append(f"{rel}: changed since SHA256SUMS was written")
    for rel in sorted(set(listed) - present):
        problems.append(f"{rel}: listed in SHA256SUMS but missing")
    return problems


def contribution_folder_problem(out: Path):
    """Why `build --force` must not delete out, or None (R3-12). Only an empty folder or a
    folder that a build made (its marker or summary, and nothing but contribution entries)
    may be replaced, so `build --force --out X` never deletes an unrelated folder."""
    out = Path(out)
    if is_link(out):
        return f"{out} is a link"
    if not out.is_dir():
        return f"{out} is not a folder"
    try:
        names = {p.name for p in out.iterdir()}
    except OSError:
        return f"{out} cannot be read"
    if not names:
        return None
    marker = read_json(out / BUILD_MARKER)
    made = (isinstance(marker, dict) and marker.get("collection") == COLLECTION) or "SUMMARY.md" in names
    other = sorted(names - CONTRIBUTION_ENTRIES)
    if not made or other:
        return (f"{out} does not look like a contribution folder made by pack.py"
                + (f" (it holds {', '.join(other[:5])})" if other else "") + ". Choose another --out or remove it yourself.")
    return None


def default_cards():
    """cards.py next to this file, or None."""
    path = Path(__file__).resolve().with_name("cards.py")
    return path if path.is_file() else None


def preview_cards(out: Path, contributor: dict, cards_path) -> list:
    """The optional share card preview: cards.py draws it from this build's own attempt records
    into out/preview, outside both buckets, their checksums and the upload. A failure only prints
    a note; the build result stands."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("pack_preview_cards", str(cards_path))
        cards = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cards)
        rows = [dict(r, bucket=name) for name in BUCKETS
                for f in sorted((out / name).glob("runs/*/attempts.jsonl")) for r in iter_jsonl(f)
                if isinstance(r, dict)]
        return cards.write_preview(out / PREVIEW_DIR, rows, contributor)
    except Exception as e:  # noqa: BLE001  (the preview must never break a build)
        print(f"Preview card skipped: {e}")
        return []


def build(plan_path: Path, out: Path, force: bool = False, cards=None):
    plan = read_json(plan_path)
    if not plan:
        sys.exit(f"Cannot read {plan_path}. Run `python pack.py scan DIR` first.")
    if out.exists() or is_link(out):
        if not force:
            sys.exit(f"{out} exists. Remove it or pass --force.")
        problem = contribution_folder_problem(out)
        if problem:
            sys.exit(f"build --force refused: {problem}")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    write_json(out / BUILD_MARKER, {"collection": COLLECTION, "tool_version": TOOL_VERSION})
    contributor = plan.get("contributor") or {}
    scrub = Scrubber(_as_list(contributor.get("local_names")))
    pub, priv = Bucket(out, "public"), Bucket(out, "private")
    warnings = []
    private_why = collections.Counter()
    load_competition_tasks(plan.get("competition_tasks_file"))

    def meta_reasons(obj) -> list:
        """Why metadata written into a public file must keep its item private: competition
        material or a restricted model name in any of its strings (check() reads them too)."""
        text = json.dumps(obj, ensure_ascii=False)
        reasons = []
        hit = text_competition_hit(text)
        if hit:
            reasons.append(hit if hit == NO_TASK_LIST else f"{hit} in its description")
        if restricted_names(text):
            reasons.append("its description names a restricted model")
        return reasons

    # Agent packages: configuration text only. Public only without competition material in a
    # file name or text and without a restricted model name (few-shot examples, R3-2, R3-4).
    pkg_by_id = {p["id"]: p for p in plan.get("packages", []) if p.get("include")}
    pkg_reason = {}
    used_pkgs = set()

    def package_private_reason(pid):
        if pid not in pkg_reason:
            p = pkg_by_id.get(pid)
            reason = None if p else "package not included"
            if p:
                src = Path(p["path"])
                if is_link(src):
                    reason = "package folder is a link"
                for rel in package_files(src) if not reason else []:
                    found = file_content_reasons(src / rel, rel.as_posix())
                    if found:
                        reason = found[0]
                        break
                if not reason:
                    found = meta_reasons(scrub.obj({k: p.get(k) for k in ("kaggle_refs", "description")}))
                    reason = found[0] if found else None
            pkg_reason[pid] = reason
        return pkg_reason[pid]

    def copy_package(pid, bucket):
        p = pkg_by_id.get(pid)
        if not p or (bucket.name, pid) in used_pkgs:
            return
        if bucket is pub and package_private_reason(pid):
            return
        used_pkgs.add((bucket.name, pid))
        src = Path(p["path"])
        for rel in package_files(src):
            scrub.copy(src / rel, bucket.path("packages", pid, rel))
        meta = scrub.obj({k: p.get(k) for k in ("kaggle_refs", "submission_zip_sha256", "description")})
        meta["id"] = pid
        write_json(bucket.path("packages", pid, "package.json"), meta)
        bucket.counts["packages"] += 1

    # Adapter aliases. Only the agent package's own aliases can make an attempt public (check()
    # finds them in the bucket); aliases from the plan label the model of private attempts.
    # Restricted names, vendor deployments and cloud deployment names are never aliases (R3-13).
    plan_aliases, refused_aliases = clean_aliases(plan.get("model_aliases"))
    for alias in refused_aliases:
        warnings.append(f"model_aliases: {alias!r} cannot be an alias ({alias_problem(alias) or 'no base model'})")

    # Files the plan lists elsewhere are not leftovers of a run.
    listed = set()
    for key in ("training_sets", "uploads", "notes", "extras", "task_sets"):
        for item in plan.get(key) or []:
            for p in ([item.get("path")] + list(item.get("paths") or [])):
                if isinstance(p, str) and p:
                    listed.add(os.path.normcase(os.path.abspath(p)))

    # Runs: route every attempt on its own, then drop copies of the same attempt.
    runs_by_id = collections.OrderedDict()
    attempts = collections.OrderedDict()
    leftovers = collections.defaultdict(list)
    copies = 0
    for run in plan.get("runs", []):
        if not run.get("include"):
            continue
        runs_by_id[run["id"]] = run
        pid = run.get("package_id")
        aliases = {}
        if pid in pkg_by_id and not package_private_reason(pid):
            aliases = package_aliases(pkg_by_id[pid]["path"])
        run_meta = scrub.obj({k: run.get(k) for k in ("model", "adapter_id", "harness", "harness_version",
                                                      "trace_schema", "hardware", "purpose", "date", "notes")})
        run_reasons = meta_reasons(dict(run_meta, source_hint=scrub.text(run.get("group", ""))))
        for d in run.get("dirs", []):
            dpath = Path(d)
            if is_link(dpath) or not dpath.is_dir():
                warnings.append(f"run {run['id']}: {scrub.text(str(dpath))} is missing or a link, skipped")
                continue
            rep = repeat_label(dpath)
            used_files = [dpath / "task_results.jsonl"]
            read_problems = []
            for iid, row, files in results_attempts(dpath, read_problems):
                used_files += list(files.values())
                info = trace_info(files["trace"]) if "trace" in files else None
                if info and info["sha"]:
                    # Trace bytes plus the task: the same trace on two tasks is two attempts.
                    aid = short(f"{info['sha']}:{iid}", 16)
                else:
                    aid = short(f"{dpath.resolve().as_posix()}:{iid}", 16)
                reasons, models, kind = route_attempt(iid, row, info, run.get("model"), aliases, plan_aliases)
                reasons += attempt_file_reasons(files) + run_reasons
                used = aliases_used(models, dict(plan_aliases, **aliases))
                rec = attempts.get(aid)
                if rec is not None:
                    copies += 1
                    rec["reasons"].update(reasons)  # one private copy keeps every copy private
                    rec["models"] = sorted(set(rec["models"]) | set(models))
                    rec["kind"] = merge_kinds([rec["kind"], kind])
                    rec["aliases"].update(used)
                    continue
                attempts[aid] = {"run": run["id"], "iid": iid, "row": row, "files": files, "rep": rep,
                                 "reasons": set(reasons), "models": models, "kind": kind, "aliases": used,
                                 "metrics": info["metrics"] if info else {}}
            for problem in read_problems:
                warnings.append(f"run {run['id']}: {scrub.text(problem)}; attempts read from their files")
            # Files no attempt uses go to the private bucket, never nowhere (R3-10).
            leftovers[run["id"]] += [(dpath, p) for p in leftover_files(dpath, used_files)
                                     if os.path.normcase(os.path.abspath(p)) not in listed]

    per_run = collections.OrderedDict()
    run_aliases = {}
    for aid, rec in attempts.items():
        row = rec["row"]
        entry = scrub.obj({
            "instance_id": rec["iid"], "repo": row.get("repo"), "base_commit": row.get("base_commit"),
            "repeat": rec["rep"], "models": rec["models"],
            "resolved": row.get("resolved"), "test_exit_code": row.get("test_exit_code"),
            "duration_seconds": row.get("duration_seconds"), "tool_calls": row.get("tool_calls"),
            "llm_calls": row.get("total_llm_calls"), "patch_size": row.get("agent_patch_size"),
            "error": row.get("error"),
        })
        if not rec["reasons"]:
            # The attempt row goes into a public attempts.jsonl: its text is searched too.
            rec["reasons"].update(r.replace("its description", "its attempt record") for r in
                                  meta_reasons({k: v for k, v in entry.items() if k != "models"}))
        bucket = priv if rec["reasons"] else pub
        for r in rec["reasons"]:
            private_why[r] += 1
        entry.update(rec["metrics"])
        entry.update({
            "attempt_id": aid, "run_id": rec["run"], "model_kind": rec["kind"],
            "competition_task": any(r.startswith("competition") for r in rec["reasons"]),
            "private_reasons": sorted(rec["reasons"]),
        })
        entry["files"] = {}
        for k, src in rec["files"].items():
            sub, ext = FILE_LAYOUT[k]
            rel = Path("runs", rec["run"], sub, aid + ext)
            if scrub.copy(src, bucket.path(rel), code=(k == "patch"), label=aid):
                entry["files"][k] = rel.as_posix()
        per_run.setdefault((bucket.name, rec["run"]), (bucket, []))[1].append(entry)
        run_aliases.setdefault((bucket.name, rec["run"]), {}).update(rec["aliases"])

    for (bname, run_id), (bucket, rows) in per_run.items():
        run = runs_by_id[run_id]
        models = sorted({m for r in rows for m in r["models"]})
        pid = run.get("package_id")
        if pid:
            copy_package(pid, bucket)
        meta = scrub.obj({k: run.get(k) for k in ("model", "adapter_id", "harness", "harness_version",
                                                  "trace_schema", "hardware", "purpose", "date", "notes")})
        meta.update({"models": models, "source_hint": scrub.text(run.get("group", ""))})
        # The aliases these attempts needed, so check() resolves them the same way.
        meta["model_aliases"] = scrub.obj(dict(sorted(run_aliases.get((bname, run_id), {}).items())))
        meta.update({"id": run_id, "package_id": pid if (bucket.name, pid) in used_pkgs else None,
                     "model_kind": merge_kinds(r["model_kind"] for r in rows),
                     "restricted_teacher": any(r["model_kind"] == "restricted-teacher" for r in rows),
                     "attempts": len(rows), "resolved": sum(1 for r in rows if r.get("resolved") is True)})
        write_json(bucket.path("runs", run_id, "run.json"), meta)
        with open(bucket.path("runs", run_id, "attempts.jsonl"), "w", encoding="utf-8", newline="\n") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
        bucket.counts["runs"] += 1
        bucket.counts["attempts"] += len(rows)
        bucket.counts["resolved"] += meta["resolved"]
        for r in rows:
            bucket.items["models"].extend(r["models"] or ["unknown"])
    if copies:
        scrub.kept["copies of the same attempt, packed once"] += copies

    # Agent patches are never altered. Secret-like strings in them need the person's look.
    accepted = set(plan.get("accept_patch_hits") or [])
    open_hits = [h for h in scrub.code_hits if h[0] not in accepted]
    if open_hits:
        write_json(out / "REVIEW-patch-hits.json", [{"attempt_id": a, "rules": r} for a, r in open_hits])

    # Packages that no run referenced: public only when they pass, private otherwise.
    for pid in pkg_by_id:
        if not any(pid == u[1] for u in used_pkgs):
            copy_package(pid, priv if package_private_reason(pid) else pub)

    # Training sets: public only for own tasks, named open teachers and no competition material.
    training_public = {}
    for tr in plan.get("training_sets", []):
        if not tr.get("include"):
            continue
        src = Path(tr["path"])
        if forbidden_file(src.parts[-1:]):
            warnings.append(f"training set {tr['id']}: credential or database file, skipped")
            continue
        if not plain_file(src):
            warnings.append(f"training set {tr['id']}: missing or a link (links are never followed), skipped")
            continue
        reasons = []
        if tr.get("task_source") != "own":
            reasons.append("task_source is not 'own'")
        reasons += teacher_reasons(tr.get("teacher_models"))
        hit = file_competition_hit(src)
        if hit:
            reasons.append(hit)
        # The rows themselves may name the model that wrote them ("model": "claude-..."), R2-4.
        bad_models = file_model_problems(src)
        if bad_models:
            reasons.append("rows name a model that is not Gemma or open: " + ", ".join(bad_models[:3]))
        meta = scrub.obj({k: tr.get(k) for k in ("id", "teacher_models", "task_source", "filter",
                                                  "used_for_adapters", "notes")})
        if not reasons:
            reasons += meta_reasons({k: v for k, v in meta.items() if k != "teacher_models"})
        bucket = priv if reasons else pub
        training_public[tr["id"]] = not reasons
        if reasons:
            warnings.append(f"training set {tr['id']}: kept private ({'; '.join(reasons)})")
        dst = bucket.path("training", tr["id"])
        scrub.copy(src, dst / "rows.jsonl")
        meta.update({"rows": tr.get("rows"), "restricted_teacher": "restricted teacher model" in reasons,
                     "private_reasons": reasons})
        write_json(dst / "training.json", meta)
        bucket.counts["training_sets"] += 1
        bucket.counts["training_rows"] += tr.get("rows") or 0

    # Adapters: public only with trained_on_competition_tasks false and named open teachers.
    for ad in plan.get("adapters", []):
        if not ad.get("include"):
            continue
        reasons = []
        if ad.get("trained_on_competition_tasks") is not False:
            reasons.append("trained_on_competition_tasks is not false")
        reasons += teacher_reasons(ad.get("teacher_models"))
        if model_kind(ad.get("base_model")) not in PUBLIC_KINDS:
            reasons.append("base model not recognised as Gemma or open")
        if ad.get("training_set") in training_public and not training_public[ad["training_set"]]:
            reasons.append("its training set is private")
        src = Path(ad["path"])
        try:
            listing = sorted(src.iterdir()) if src.is_dir() and not is_link(src) else []
        except OSError:
            listing = []
        members = [p for p in listing if plain_file(p) and not forbidden_file(p.parts[-1:])]
        texts = [p for p in members if p.suffix in (".json", ".md", ".txt", ".yaml", ".yml")]
        # Model cards and adapter.json fields may quote competition tasks or name a teacher (R2-3).
        meta_text = json.dumps({k: ad.get(k) for k in ("results", "notes", "base_model")}, ensure_ascii=False)
        hit = text_competition_hit(meta_text) or next(filter(None, (file_competition_hit(p) for p in texts)), None) \
            or next(filter(None, (text_competition_hit(p.name) for p in members)), None)
        if hit:
            reasons.append(hit)
        if restricted_names(meta_text):
            reasons.append("its description names a restricted model")
        bad_models = sorted({m for p in texts for m in file_model_problems(p)})
        if bad_models:
            reasons.append("its files name a model that is not Gemma or open: " + ", ".join(bad_models[:3]))
        bucket = priv if reasons else pub
        if reasons:
            warnings.append(f"adapter {ad['id']}: kept private ({'; '.join(reasons)})")
        weights = {}
        for p in members:
            if p in texts:
                scrub.copy(p, bucket.path("adapters", ad["id"], p.name))
            elif p.suffix == ".safetensors" and ad.get("include_weights"):
                scrub.copy(p, bucket.path("adapters", ad["id"], p.name))
                weights[p.name] = sha256_file(p)
        meta = scrub.obj({k: ad.get(k) for k in ("id", "base_model", "rank", "alpha", "target_modules",
                                                  "training_set", "teacher_models",
                                                  "trained_on_competition_tasks", "results",
                                                  "include_weights", "notes")})
        meta.update({"restricted_teacher": "restricted teacher model" in reasons, "weights_sha256": weights,
                     "private_reasons": reasons})
        write_json(bucket.path("adapters", ad["id"], "adapter.json"), meta)
        bucket.counts["adapters"] += 1

    # Task sets: copies of competition tasks are dropped (the organiser holds them). Own rows
    # that only share a competition base commit go to the private bucket (R3-10). The other
    # rows copy public repositories and are written byte for byte, so their patches still
    # apply. A row with a secret, a personal detail, a competition id or statement or a model
    # name that is not Gemma or open anywhere in its line goes to the private bucket, and so
    # does every row of a set whose statement_author is not "human", Gemma or an open model
    # (R3-3), and a snapshot whose member names or text fail the same scans (R2-1).
    seen_rows = set()
    for ts in plan.get("task_sets", []):
        if not ts.get("include"):
            continue
        rows_by = {"public": [], "private": []}
        ids_by = {"public": set(), "private": set()}
        why = collections.Counter()
        dropped = set()
        ts_meta = scrub.obj({k: ts.get(k) for k in ("id", "source", "licence", "how_built", "notes",
                                                    "statement_author")})
        set_reasons = statement_author_reasons(ts.get("statement_author")) + meta_reasons(ts_meta)
        for path in ts.get("paths") or [ts.get("path")]:
            if not isinstance(path, str) or not plain_file(Path(path)):
                warnings.append(f"task set {ts['id']}: {scrub.text(str(path))} is missing or a link, skipped")
                continue
            try:
                rows = list(iter_jsonl_raw(Path(path)))
            except OSError:
                warnings.append(f"task set {ts['id']}: cannot read {scrub.text(str(path))}")
                continue
            for raw, row in rows:
                iid = row.get("instance_id")
                which = competition_row_kind(row)
                if which == "organiser":
                    dropped.add(json.dumps(iid))
                    continue
                key = json.dumps([iid, row.get("repo"), row.get("base_commit")], sort_keys=True)
                if key in seen_rows:
                    continue
                seen_rows.add(key)
                reasons = task_row_reasons(raw, scrub, row) + set_reasons
                if which == "base":
                    reasons.append("row shares a competition base commit")
                where = "private" if reasons else "public"
                why.update(reasons)
                rows_by[where].append(raw)
                ids_by[where].add(iid if isinstance(iid, str) else json.dumps(iid))
        snaps = {"public": [], "private": []}
        if ts.get("include_snapshots", True):
            for sdir in ts.get("snapshots_dirs") or []:
                sdir = Path(sdir)
                try:
                    listing = sorted(sdir.iterdir()) if sdir.is_dir() and not is_link(sdir) else []
                except OSError:
                    listing = []
                for p in listing:
                    if not plain_file(p) or forbidden_file(p.parts[-1:]):
                        continue
                    if not p.name.lower().endswith(SNAPSHOT_EXTS):
                        continue
                    stem = p.name.split(".")[0]
                    if stem in ids_by["public"]:
                        problems = snapshot_problems(p, scrub)
                        why.update("snapshot " + x.split(":")[0] for x in problems)
                        snaps["private" if problems else "public"].append(p)
                    elif stem in ids_by["private"]:
                        snaps["private"].append(p)
        if not any(rows_by.values()) and not any(snaps.values()):
            warnings.append(f"task set {ts['id']}: no own tasks left ({len(dropped)} copies of competition "
                            "tasks dropped), skipped")
            continue
        if dropped:
            warnings.append(f"task set {ts['id']}: {len(dropped)} copies of competition tasks dropped "
                            "(the organiser holds them)")
        for bucket in (pub, priv):
            rows, files = rows_by[bucket.name], snaps[bucket.name]
            if not rows and not files:
                continue
            dst = bucket.path("tasks", ts["id"])
            dst.mkdir(parents=True, exist_ok=True)
            if rows:
                with open(dst / "tasks.jsonl", "wb") as f:
                    for raw in rows:
                        f.write(raw + b"\n")
            for p in files:
                if not (dst / "snapshots" / p.name).exists():
                    (dst / "snapshots").mkdir(exist_ok=True)
                    shutil.copyfile(p, dst / "snapshots" / p.name)
            meta = dict(ts_meta)
            meta.update({"rows": len(rows), "competition_rows_dropped": len(dropped), "snapshots": len(files)})
            if bucket is priv:
                meta["private_reasons"] = dict(why)
            write_json(dst / "task_set.json", meta)
            bucket.counts["task_sets"] += 1
            bucket.counts["tasks"] += len(rows)
        if why:
            n_private = len(rows_by["private"]) + len(snaps["private"])
            warnings.append(f"task set {ts['id']}: {n_private} row(s) or snapshot(s) kept private ("
                            + "; ".join(f"{k} {v}" for k, v in why.most_common(4)) + ")")
        if not ts.get("source") or not ts.get("licence"):
            warnings.append(f"task set {ts['id']}: source or licence missing")

    # Kaggle upload lists: public unless marked private or holding competition material or a
    # restricted model name (a submission described as "GPT-5 teacher").
    def text_item_bucket(src: Path, marked_private: bool):
        reasons = ["marked private"] if marked_private else []
        if not is_text_file(src):
            reasons.append("not a text file")
        else:
            reasons += file_content_reasons(src)
        return (priv if reasons else pub), reasons

    for up in plan.get("uploads", []):
        if up.get("include"):
            src = Path(up["path"])
            target, reasons = text_item_bucket(src, bool(up.get("private")))
            if scrub.copy(src, target.path("uploads", f"{up['id']}.csv")):
                target.counts["upload_lists"] += 1
    # Notes are always private, whatever the plan says: free text can name anything, so the
    # curator decides later what to publish.
    for note in plan.get("notes", []):
        if note.get("include"):
            src = Path(note["path"])
            if note.get("private") is False:
                warnings.append(f"note {note['id']}: notes are always private; the curator decides later")
            if scrub.copy(src, priv.path("notes", f"{note['id']}{src.suffix}")):
                priv.counts["notes"] += 1

    # Extras: text and a few data formats only. Always private, whatever the plan says: other
    # formats can hold anything (R2-4), so the curator decides later.
    for ex in plan.get("extras", []):
        if not ex.get("include"):
            continue
        src = Path(ex["path"])
        eid = ex.get("id") or short(str(src))
        files = [src] if src.is_file() else list(walk_files(src)) if src.is_dir() else []
        keep = []
        for p in files:
            rel = Path(p.name) if src.is_file() else p.relative_to(src)
            if forbidden_file(rel.parts):
                scrub.skipped["credential or database files"] += 1
            elif is_text_file(p) or p.suffix.lower() in DATA_EXTS:
                keep.append((p, rel))
            else:
                scrub.skipped["extra files of other types"] += 1
        target = priv
        if ex.get("private") is False:
            warnings.append(f"extra {eid}: extras are always private; the curator decides later")
        for p, rel in keep:
            scrub.copy(p, target.path("extras", eid, rel))
        meta = scrub.obj({k: ex.get(k) for k in ("id", "description", "format")})
        write_json(target.path("extras", eid, "extra.json"), meta)
        target.counts["extras"] += 1

    # Files in run folders that no attempt uses (renamed or gzipped traces, test_outputs/*.txt,
    # run-level files) go to the private bucket as an extra per run, never nowhere (R3-10).
    seen_left = set()
    for run_id, items in leftovers.items():
        eid = f"leftovers-{run_id}"
        n = skipped_big = 0
        for dpath, p in items:
            size = safe_size(p)
            if size > LEFTOVER_MAX:
                skipped_big += 1
                continue
            try:
                digest = sha256_file(p)
            except OSError:
                continue
            if digest in seen_left:
                continue
            seen_left.add(digest)
            rel = Path(short(dpath.resolve().as_posix(), 8), p.relative_to(dpath))  # one folder per run folder
            if scrub.copy(p, priv.path("extras", eid, rel)):
                n += 1
        if n:
            write_json(priv.path("extras", eid, "extra.json"), {
                "id": eid, "format": "as found in the run folder",
                "description": f"files in the folders of run {run_id} that pack.py does not recognise; "
                               "kept private for the curator"})
            priv.counts["extras"] += 1
            warnings.append(f"run {run_id}: {n} file(s) the tool does not recognise kept private in extras/{eid}")
        if skipped_big:
            warnings.append(f"run {run_id}: {skipped_big} unrecognised file(s) over {human_size(LEFTOVER_MAX)} "
                            "not copied")

    # Contribution records, checksums and Kaggle metadata.
    user = contributor.get("kaggle_username")
    contact = contact_value(contributor.get("contact"))
    if contact:
        priv.root.mkdir(parents=True, exist_ok=True)  # a private dataset holds the contact, if nothing else
    for bucket in (pub, priv):
        if not bucket.root.exists():
            continue
        fields = {k: contributor.get(k) for k in ("kaggle_username", "credit_name", "team_name", "contact_ok",
                                                  "co_author_ok", "public_counts_ok", "affiliation")}
        if bucket is priv and contact:
            fields["contact"] = contact
        record = {
            "collection": COLLECTION, "tool_version": TOOL_VERSION, "created_utc": now_utc(),
            "bucket": bucket.name, "contributor": fields,
            "licence": PUBLIC_LICENCE if bucket.name == "public" else "shared-privately",
            "share_private_with": CURATOR_KAGGLE if bucket.name == "private" else None,
            "counts": dict(bucket.counts),
            "models": scrub.obj(dict(collections.Counter(bucket.items["models"]))),
            "accepted_patch_hits": sorted(accepted),
        }
        if bucket is priv:
            record["private_reasons"] = dict(private_why)
        write_json(bucket.path("contribution.json"), record)
        # public: used only by `publish`, after the curator approved exactly this folder.
        # private: the same id as the one private dataset `upload` creates.
        write_json(bucket.path("dataset-metadata.json"), dataset_metadata(user, private=bucket is priv))
        write_checksums(bucket.root)
    # `upload` sends this whole folder (public/, private/, SUMMARY.md, the pass marker) as ONE
    # private dataset, shared with the curator.
    write_json(out / "dataset-metadata.json", dataset_metadata(user, private=True))

    summary = write_summary(out, plan, pub, priv, scrub, warnings, private_why)
    problems = []
    if open_hits:
        problems.append(f"{len(open_hits)} agent patch(es) contain secret-like strings or personal details. "
                        f"Show {out / 'REVIEW-patch-hits.json'} and the patches to the person. Exclude the "
                        "run, or add the attempt ids to accept_patch_hits in the plan if they are harmless.")
    for bucket in (pub, priv):
        if bucket.root.exists():
            problems += [f"{bucket.name}: {e}" for e in check(bucket.root, quiet=True)[0]]
    print(summary)
    if problems:
        print("\nCheck failed:")
        for p in problems:
            print("  " + p)
        sys.exit(1)
    # The pass marker ties this result to each bucket's checksums; upload refuses without it.
    write_json(out / PASS_MARKER, {
        "collection": COLLECTION, "tool_version": TOOL_VERSION, "created_utc": now_utc(),
        "buckets": {b.name: sha256_file(b.path("SHA256SUMS")) for b in (pub, priv) if b.root.exists()}})
    print(f"Built {out}. Show {out / 'SUMMARY.md'} to the person before any upload.")
    if cards and preview_cards(out, contributor, cards):
        print(f"Preview of the share card, from this build's own grades: {out / PREVIEW_DIR}. It stays on "
              "this machine. The full card, with rare fixes, follows after the curator's regrade.")


def write_checksums(root: Path):
    lines = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p != root / "SHA256SUMS":
            lines.append(f"{sha256_file(p)}  {p.relative_to(root).as_posix()}")
    write_text(root / "SHA256SUMS", "\n".join(lines) + "\n")


def dir_size(root: Path) -> int:
    return sum(safe_size(p) for p in root.rglob("*") if p.is_file()) if root.exists() else 0


def write_summary(out, plan, pub, priv, scrub, warnings, private_why=None) -> str:
    c = plan.get("contributor") or {}
    lines = [
        "# What will be shared",
        "",
        f"Contributor: {c.get('credit_name') or '(not set)'} (Kaggle: {c.get('kaggle_username') or '(not set)'})",
        f"Contact given: {'yes, in the private dataset only' if contact_value(c.get('contact')) else 'no'}",
        "Counts from private attempts on the dataset page and your card: "
        + {True: "yes", False: "no"}.get(c.get("public_counts_ok"), "no (not answered)"),
        f"Built: {now_utc()} with pack.py {TOOL_VERSION}",
        "",
        "## Public part (may become public after the curator's check, licence " + PUBLIC_LICENCE + ")",
        "",
    ]
    if not competition_keys_loaded():
        lines += ["The competition task list was not given, so competition tasks cannot be recognised and",
                  "everything went to the private part. To let items pass to the public part, run",
                  "`python pack.py scan ... --competition-tasks PATH/TO/tasks.jsonl` (the competition's own",
                  f"file) or set {COMPETITION_TASKS_ENV} to it, then build again.", ""]
    for b in (pub, priv):
        if b is priv:
            lines += ["", f"## Private part (only Kaggle user {CURATOR_KAGGLE} sees it)", "",
                      "Everything starts private. An item goes public only when it passes every test:",
                      "no competition task, no model with restrictive terms, no unknown model, no",
                      "secret or personal detail in a task row or snapshot. Notes and extras always stay",
                      "private; the curator decides later.", ""]
        if not b.root.exists():
            lines.append("Nothing.")
            continue
        parts = ", ".join(f"{d.name} {human_size(dir_size(d))}" for d in sorted(b.root.iterdir()) if d.is_dir())
        lines.append(f"Size: {human_size(dir_size(b.root))} ({parts})")
        for k, v in sorted(b.counts.items()):
            lines.append(f"- {k.replace('_', ' ')}: {v}")
        models = collections.Counter(b.items["models"])
        if models:
            lines.append("- models: " + ", ".join(f"{scrub.text(m)} ({n} attempts)" for m, n in models.most_common()))
        if b is priv and private_why:
            lines.append("- attempts kept private because of: " +
                         ", ".join(f"{k} ({v})" for k, v in private_why.most_common()))
    lines += ["", "## Cleaning done", ""]
    if scrub.counts:
        lines += [f"- {k}: {v} replaced" for k, v in sorted(scrub.counts.items())]
    else:
        lines.append("- nothing needed replacing")
    lines += [f"- {k}: {v}" for k, v in sorted(scrub.kept.items())]
    lines += [f"- {k} not copied: {v}" for k, v in sorted(scrub.skipped.items())]
    lines += ["", "Secrets, home folders, e-mail addresses, public IP addresses, shell prompts and your",
              "user and machine names were replaced in logs, traces and descriptions. Agent patches",
              "and task rows are never changed, so they still apply. A task row or snapshot with a",
              "secret-like string, a personal detail or competition material goes to the private part",
              "instead, and so does an attempt whose patch holds a secret-like string. Credential",
              "files and databases are never copied, and links are never followed."]
    if warnings:
        lines += ["", "## Warnings", ""] + [f"- {scrub.text(w)}" for w in warnings]
    lines += ["", "## Next step", "",
              "If this looks right, the person says yes, then: python pack.py upload --yes",
              f"That uploads ONE private Kaggle dataset with both parts. Then share it with {CURATOR_KAGGLE}.",
              "Nothing becomes public until the curator has checked it. Later, `python pack.py publish`",
              "can publish the public part as your own dataset, once the curator's approval list names",
              "your Kaggle username and this exact public part."]
    text = "\n".join(lines) + "\n"
    write_text(out / "SUMMARY.md", text)
    return text


# ----------------------------------------------------------------------------- checking

def _allowed_public_binary(rel: Path) -> bool:
    parts = rel.parts
    if len(parts) == 3 and parts[0] == "adapters" and rel.suffix == ".safetensors":
        return True
    return len(parts) == 4 and parts[0] == "tasks" and parts[2] == "snapshots" and \
        rel.name.lower().endswith(SNAPSHOT_EXTS)


def contact_value(v):
    """The contributor's contact (e-mail or other way to reach them), or None. Shorter values
    than five characters are ignored: they cannot be searched for safely."""
    return v.strip() if isinstance(v, str) and len(v.strip()) >= 5 else None


def _ref_inside(root: Path, base: Path, rel):
    """The file a reference points at, or None when it is not a plain relative path that stays
    inside base (absolute paths, '..', drive letters and backslashes are refused)."""
    if not isinstance(rel, str) or not rel or "\\" in rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    p = Path(root).joinpath(*parts)
    try:
        p.resolve().relative_to(Path(base).resolve())
    except (ValueError, OSError):
        return None
    return p


def check(root: Path, quiet: bool = False, expected: str = None):
    """Validate a built bucket. Every routing decision is derived again from the files;
    stored kinds and flags are never trusted. Neither is the bucket label: the bucket to
    check against comes from the caller (expected) or the folder name, never the label alone."""
    root = Path(root)
    errors, warns = [], []
    rec = read_json(root / "contribution.json")
    if not isinstance(rec, dict):
        return [f"{root}: contribution.json missing or unreadable"], warns
    if rec.get("collection") != COLLECTION:
        errors.append("contribution.json: wrong collection")
    if expected is not None and expected not in BUCKETS:
        raise ValueError(f"expected must be one of {BUCKETS}")
    # A folder named public or private, or after a private dataset (slug ending in -private),
    # says which bucket it is. Any other folder is checked as public, the stricter bucket.
    if root.name in BUCKETS:
        folder = root.name
    elif root.name.lower().endswith(PRIVATE_SUFFIX):
        folder = "private"
    else:
        folder = None
    if expected and folder and expected != folder:
        errors.append(f"the folder is named {root.name}, but the {expected} bucket was expected")
    want = expected or folder
    if want is None:
        want = "public"
        warns.append("the folder name says neither public nor private; checked as public")
    if rec.get("bucket") != want:
        errors.append(f"contribution.json says bucket {rec.get('bucket')!r}, but this is the {want} bucket")
    public = want == "public" or rec.get("bucket") == "public"
    if public and not competition_keys_loaded():
        # Fail closed: without the task list no competition task can be recognised. This one
        # error stands for the per-file NO_TASK_LIST hits, which are not repeated below.
        errors.append(NO_TASK_LIST_CHECK)
    if not (rec.get("contributor") or {}).get("kaggle_username"):
        warns.append("contributor.kaggle_username is not set")
    contact = None
    if public:
        if "contact" in rec or "contact" in (rec.get("contributor") or {}):
            errors.append("contribution.json: a contact field does not belong in the public bucket")
        sibling = read_json(root.parent / "private" / "contribution.json")
        contact = contact_value(((sibling or {}).get("contributor") or {}).get("contact")
                                if isinstance(sibling, dict) else None)

    files = []
    if is_link(root):
        return [f"{root} is a link; links are never followed"], warns
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for d in list(dirnames):
            if is_link(os.path.join(dirpath, d)):
                errors.append(f"link in the bucket: {Path(dirpath, d).relative_to(root).as_posix()}")
                dirnames.remove(d)  # never followed
        for name in filenames:
            p = Path(dirpath) / name
            rel = p.relative_to(root)
            if is_link(p):
                errors.append(f"link in the bucket: {rel.as_posix()}")
                continue
            files.append(p)
            if forbidden_file(rel.parts):
                errors.append(f"credential file or database in the bucket: {rel.as_posix()}")
            elif public and rel.parts[0] in ("notes", "extras"):
                errors.append(f"{rel.as_posix()}: notes and extras are always private")
            elif public and not is_text_file(p) and not _allowed_public_binary(rel):
                errors.append(f"{rel.as_posix()}: a file that cannot be searched does not belong in the public bucket")

    # Runs and attempts. Every file in a run folder must be listed in attempts.jsonl, and every
    # reference must stay inside its run folder (collect.py reads what the references name).
    seen_ids = {}
    runs_dir = root / "runs"
    for run_dir in sorted(runs_dir.iterdir()) if runs_dir.is_dir() else []:
        if not run_dir.is_dir():
            errors.append(f"runs/{run_dir.name}: a file where a run folder belongs")
            continue
        meta = read_json(run_dir / "run.json")
        if not isinstance(meta, dict):
            errors.append(f"{run_dir.name}: run.json missing")
            continue
        pid = meta.get("package_id")
        pkg = _ref_inside(root, root / "packages", f"packages/{pid}") if isinstance(pid, str) and pid else None
        # Aliases come only from the agent package included in this bucket. The model_aliases
        # in run.json are never trusted on their own (R3-13).
        aliases = package_aliases(pkg) if public and pkg else {}
        declared, refused = clean_aliases(meta.get("model_aliases"))
        for alias in refused:
            errors.append(f"{run_dir.name}: model_aliases entry {alias!r} cannot be an alias "
                          f"({alias_problem(alias) or 'no base model'})")
        if not public:
            aliases.update(declared)
        if public:
            if meta.get("restricted_teacher"):
                errors.append(f"{run_dir.name}: restricted-teacher run in the public bucket")
            run_names = [n for n in [meta.get("model")] + _as_list(meta.get("models")) if n]
            for bad in non_public_models(run_names, aliases):
                errors.append(f"{run_dir.name}: model {bad!r} is not Gemma or a recognised open model")
        att = run_dir / "attempts.jsonl"
        if not att.exists():
            errors.append(f"{run_dir.name}: attempts.jsonl missing")
            continue
        referenced = set()
        for row in iter_jsonl(att):
            if not isinstance(row, dict):
                errors.append(f"{run_dir.name}: unreadable attempt row")
                continue
            aid = row.get("attempt_id")
            if aid in seen_ids:
                errors.append(f"{run_dir.name}: duplicate attempt {aid}")
            seen_ids[aid] = run_dir.name
            rel_files = row.get("files") or {}
            if not isinstance(rel_files, dict):
                errors.append(f"{run_dir.name}: attempt {aid} has an unreadable files field")
                rel_files = {}
            paths = {}
            for k, rel in rel_files.items():
                p = _ref_inside(root, run_dir, rel)
                if p is None:
                    errors.append(f"{run_dir.name}: attempt {aid} refers to {rel!r}, outside its run folder")
                elif not p.is_file():
                    errors.append(f"{run_dir.name}: missing file {rel}")
                else:
                    referenced.add(p.resolve())
                    paths[k] = p
            if not public:
                continue
            iid = row.get("instance_id")
            if is_competition_task(iid, row.get("repo"), row.get("base_commit")):
                errors.append(f"{run_dir.name}: competition task {iid} in the public bucket")
            elif not parse_task_id(iid):
                errors.append(f"{run_dir.name}: task id {iid!r} is not a name plus a number")
            names = [n for n in _as_list(row.get("models")) if n]
            if meta.get("model"):
                names.append(meta["model"])
            if "trace" in paths:
                names += sorted(trace_info(paths["trace"])["models"])
            if not names:
                errors.append(f"{run_dir.name}: attempt {aid} has no model name")
            for bad in non_public_models(names, aliases):
                errors.append(f"{run_dir.name}: attempt {aid} used {bad!r}, not Gemma or a recognised open model")
        for p in sorted(run_dir.rglob("*")):
            if is_link(p) or not p.is_file() or (p.parent == run_dir and p.name in ("run.json", "attempts.jsonl")):
                continue
            if p.resolve() not in referenced:
                errors.append(f"{p.relative_to(root).as_posix()}: not listed in attempts.jsonl")
            if public and p.parent.name == "traces":
                # Every trace is model-checked, listed or not.
                for bad in non_public_models(sorted(trace_info(p)["models"]), aliases):
                    errors.append(f"{p.relative_to(root).as_posix()}: names {bad!r}, not Gemma or a recognised open model")

    if public:
        for ad in sorted((root / "adapters").glob("*/adapter.json")) if (root / "adapters").exists() else []:
            meta = read_json(ad, {}) or {}
            name = ad.parent.name
            if meta.get("trained_on_competition_tasks") is not False:
                errors.append(f"adapter {name}: trained_on_competition_tasks is not false")
            for r in teacher_reasons(meta.get("teacher_models")):
                errors.append(f"adapter {name}: {r}")
            if model_kind(meta.get("base_model")) not in PUBLIC_KINDS:
                errors.append(f"adapter {name}: base model not recognised as Gemma or open")
        for p in files:
            rel = p.relative_to(root)
            if rel.parts[0] in ("adapters", "training") and is_text_file(p) and p.name != "training.json":
                for bad in file_model_problems(p):
                    errors.append(f"{rel.as_posix()}: names {bad!r}, not Gemma or a recognised open model")
        for tj in sorted((root / "training").glob("*/training.json")) if (root / "training").exists() else []:
            meta = read_json(tj, {}) or {}
            name = tj.parent.name
            if meta.get("task_source") != "own":
                errors.append(f"training set {name}: task_source is not 'own'")
            for r in teacher_reasons(meta.get("teacher_models")):
                errors.append(f"training set {name}: {r}")
        for tf in sorted((root / "tasks").glob("*/tasks.jsonl")) if (root / "tasks").exists() else []:
            for raw, row in iter_jsonl_raw(tf):
                if is_competition_task(row.get("instance_id"), row.get("repo"), row.get("base_commit")) or \
                        has_competition_statement(row.get("problem_statement")):
                    errors.append(f"{tf.parent.name}: competition task {row.get('instance_id')} in public tasks")
                bad = row_model_problems(raw.decode("utf-8", "replace"), row)
                if bad:
                    errors.append(f"{tf.parent.name}: task {row.get('instance_id')} names {bad[0]!r}, "
                                  "not Gemma or a recognised open model")
        for tj in sorted((root / "tasks").glob("*/task_set.json")) if (root / "tasks").exists() else []:
            meta = read_json(tj, {}) or {}
            if (tj.parent / "tasks.jsonl").exists():
                for r in statement_author_reasons(meta.get("statement_author") if isinstance(meta, dict) else None):
                    errors.append(f"task set {tj.parent.name}: {r}")
        for p in files:
            rel = p.relative_to(root)
            # Competition material in every file name, SHA256SUMS included (R3-2).
            hit = text_competition_hit(rel.as_posix())
            if hit and hit != NO_TASK_LIST:
                errors.append(f"{hit} in the file name {rel.as_posix()}")
            if _allowed_public_binary(rel) and rel.parts[0] == "tasks":
                for problem in snapshot_problems(p):
                    if not problem.startswith(NO_TASK_LIST):
                        errors.append(f"{rel.as_posix()}: {problem}")
            # Competition material and restricted model names in every public text file except
            # agent patches (code written by the attempt's own model), R3-2 and R3-4.
            elif is_text_file(p) and not (len(rel.parts) == 4 and rel.parts[0] == "runs" and rel.parts[2] == "patches"):
                hit = file_competition_hit(p)
                if hit and hit != NO_TASK_LIST:
                    errors.append(f"{hit} in {rel.as_posix()}")
                for name in file_restricted_names(p):
                    errors.append(f"{rel.as_posix()}: names {name!r}, a model with restrictive terms")

    # Secrets in every text file of any size; personal details in public text. Public text must
    # be searchable (UTF-8, or a byte-order mark, and no NUL bytes). Private task rows and
    # snapshots are copies of repositories that went private because of what they hold.
    # Accepted agent patches are searched too (R3-6). In them a personal detail is a warning (the
    # person looked at it); a secret-like string is an error in the public bucket, because build
    # keeps such attempts private, and a warning in the private one.
    accepted = set(_as_list(rec.get("accepted_patch_hits")))
    for p in files:
        rel = p.relative_to(root).parts
        if not is_text_file(p):
            continue
        if not public and rel and rel[0] == "tasks" and (p.name == "tasks.jsonl" or "snapshots" in rel):
            continue
        if len(rel) == 4 and rel[0] == "runs" and rel[2] == "patches" and p.stem in accepted:
            try:
                kinds = set()
                for _, chunk in iter_text_chunks(p, strict=False):
                    kinds.update("secret" for _ in find_secrets(chunk))
                    kinds.update("personal detail" for _ in find_personal(chunk))
            except OSError:
                errors.append(f"cannot read {p.relative_to(root).as_posix()}")
                continue
            where = p.relative_to(root).as_posix()
            if "secret" in kinds and public:
                errors.append(f"possible secret in the accepted patch {where}: an attempt whose patch holds a "
                              "secret-like string stays private")
            elif "secret" in kinds:
                warns.append(f"accepted patch {where} holds a secret-like string")
            if "personal detail" in kinds:
                warns.append(f"accepted patch {where} holds a personal detail")
            continue
        found = set()
        try:
            for offset, chunk in iter_text_chunks(p, strict=public):
                hits = find_secrets(chunk)
                if public:
                    hits += find_personal(chunk)
                    if contact and contact.lower() in chunk.lower():
                        hits.append(("contact", chunk.lower().index(contact.lower())))
                for name, pos in hits:
                    found.add((name, offset + pos))
        except Unsearchable as e:
            errors.append(f"{p.relative_to(root).as_posix()}: cannot be searched ({e}), so it cannot be public")
            continue
        except OSError:
            errors.append(f"cannot read {p.relative_to(root).as_posix()}")
            continue
        for name, pos in sorted(found, key=lambda h: h[1]):
            what = "secret" if any(name == r[0] for r in SECRET_RULES) else "personal detail"
            errors.append(f"possible {what} ({name}) left in {p.relative_to(root).as_posix()} at offset {pos}")
    if not quiet:
        for w in warns:
            print("warning: " + w)
        for e in errors:
            print("error: " + e)
        print("OK" if not errors else f"{len(errors)} error(s)")
    return errors, warns


# ----------------------------------------------------------------------------- uploading

def kaggle_cmd():
    exe = shutil.which("kaggle")
    if exe:
        return [exe]
    return [sys.executable, "-m", "kaggle"]


def bucket_has_data(root: Path) -> bool:
    """True when a bucket holds more than its own records."""
    own = {"contribution.json", "dataset-metadata.json", "SHA256SUMS"}
    return root.is_dir() and any(p.is_file() and p.relative_to(root).as_posix() not in own for p in root.rglob("*"))


def verify_build(out: Path) -> list:
    """Why the contribution folder may not be uploaded, or []. It needs the pass marker of a
    build that passed, no REVIEW file, unchanged checksums in both buckets, and a passing
    check of both buckets (each against its folder name) before anything is sent."""
    out = Path(out)
    problems = []
    marker = read_json(out / PASS_MARKER)
    if not isinstance(marker, dict) or not isinstance(marker.get("buckets"), dict):
        return [f"no {PASS_MARKER}: the last build did not pass. Run `python pack.py build --force` "
                "and fix every error it lists."]
    for review in sorted(out.glob("REVIEW*")):
        problems.append(f"{review.name} is present: the build stopped for the person's review")
    names = set(marker["buckets"]) | {n for n in BUCKETS if (out / n).exists()}
    for name in BUCKETS:
        if name not in names:
            continue
        root = out / name
        if not root.is_dir():
            problems.append(f"{name}/ is missing, but the build wrote it")
            continue
        sums = root / "SHA256SUMS"
        if not sums.is_file() or marker["buckets"].get(name) != sha256_file(sums):
            problems.append(f"{name}/ changed after the build passed (SHA256SUMS differs from {PASS_MARKER})")
        problems += [f"{name}: {e}" for e in verify_checksums(root)]
        problems += [f"{name}: {e}" for e in check(root, quiet=True, expected=name)[0]]
    return problems


def _run_kaggle(cmd, yes: bool, what: str):
    print(("Running: " if yes else "Would run: ") + " ".join(cmd))
    if yes:
        res = subprocess.run(cmd)
        if res.returncode != 0:
            sys.exit(f"Kaggle upload of the {what} failed.")


def _dataset_exists(ref: str, yes: bool) -> bool:
    if not yes:
        return False
    return subprocess.run(kaggle_cmd() + ["datasets", "status", ref], capture_output=True, text=True).returncode == 0


def dataset_is_private(ref: str):
    """True when Kaggle says the dataset is private, False when it says public, None when that
    cannot be read. Uses `kaggle datasets metadata` (read-only) and its isPrivate field; the
    Kaggle CLI leaves the field out when it is false, so only an explicit true counts."""
    tmp = Path(tempfile.mkdtemp(prefix="pack-meta-"))
    try:
        res = subprocess.run(kaggle_cmd() + ["datasets", "metadata", "-d", ref, "-p", str(tmp)],
                             capture_output=True, text=True)
        if res.returncode != 0:
            return None
        meta = read_json(tmp / "dataset-metadata.json")
        if not isinstance(meta, dict):
            return None
        info = meta.get("info") if isinstance(meta.get("info"), dict) else meta
        value = info.get("isPrivate", info.get("is_private"))
        if value is True or str(value).lower() == "true":
            return True
        return False if (value is not None or info.get("id") or info.get("title")) else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def kaggle_username():
    """The account the Kaggle command line tool is signed in as (`kaggle config view`), or None."""
    try:
        res = subprocess.run(kaggle_cmd() + ["config", "view"], capture_output=True, text=True)
    except OSError:
        return None
    m = re.search(r"(?m)^\s*-?\s*username:\s*(\S+)", getattr(res, "stdout", "") or "")
    return m.group(1) if m and m.group(1).lower() != "none" else None


def upload(out: Path, yes: bool):
    """Create or version ONE private Kaggle dataset holding the whole contribution folder
    (public/, private/, SUMMARY.md and the pass marker). Nothing is public after this.
    An existing dataset is versioned only while Kaggle says it is private (R3-11)."""
    out = Path(out)
    problems = verify_build(out)
    if problems:
        sys.exit("Upload refused:\n  " + "\n  ".join(problems))
    meta = read_json(out / "dataset-metadata.json")
    ref = (meta or {}).get("id") or ""
    if not ref or ref.startswith("YOUR_KAGGLE_USERNAME"):
        sys.exit("Set contributor.kaggle_username in pack-plan.json and rebuild.")
    if _dataset_exists(ref, yes):
        private = dataset_is_private(ref)
        if private is not True:
            sys.exit(f"Upload refused: https://www.kaggle.com/datasets/{ref} is "
                     + ("public now" if private is False else "an existing dataset whose privacy could not be read")
                     + ". A new version would publish competition material. Open its settings and make it private "
                     "(or delete it on Kaggle), then run upload again.")
        # Kaggle keeps old versions downloadable; a new version deletes them.
        cmd = kaggle_cmd() + ["datasets", "version", "-p", str(out), "-m", f"pack.py {TOOL_VERSION} {now_utc()}",
                              "--dir-mode", "zip", "--delete-old-versions"]
    else:
        if not yes:
            print(f"Would check first that {ref} is private, if it exists already.")
        cmd = kaggle_cmd() + ["datasets", "create", "-p", str(out), "--dir-mode", "zip"]  # private by default
    held = None
    if yes and (out / PREVIEW_DIR).is_dir() and not is_link(out / PREVIEW_DIR):
        # The share card preview stays on this machine: set aside while Kaggle reads the folder.
        held = out.parent / f".{out.name}-{PREVIEW_DIR}-held"
        if held.exists():
            shutil.rmtree(held, ignore_errors=True)
        (out / PREVIEW_DIR).rename(held)
    try:
        _run_kaggle(cmd, yes, "private dataset")
    finally:
        if held is not None and held.is_dir() and not (out / PREVIEW_DIR).exists():
            held.rename(out / PREVIEW_DIR)
    url = f"https://www.kaggle.com/datasets/{ref}"
    print(f"\nOne manual step: open {url}/settings, choose Sharing, and add the Kaggle user "
          f"'{CURATOR_KAGGLE}' as a viewer. Only that account will see it. Nothing is public.")
    public_meta = read_json(out / "public" / "dataset-metadata.json") or {}
    if public_meta.get("id") and _dataset_exists(public_meta["id"], yes):
        print(f"\nAn older public dataset is still online: https://www.kaggle.com/datasets/{public_meta['id']}. "
              "It stays online until you delete it on Kaggle (Settings, Delete) or replace it with "
              "`python pack.py publish` after the curator's approval.")
    if not yes:
        print("\nDry run. Add --yes after the person has approved SUMMARY.md.")
    print("Kaggle keeps old versions of a dataset. If something secret was ever uploaded, delete "
          "the whole dataset on Kaggle (Settings, Delete), then build and upload again.")


def fetch_approvals() -> list:
    """The curator's approval list, downloaded read-only from the public dataset
    APPROVALS_DATASET, which only the curator's Kaggle account can write. Refuses (SystemExit)
    when it cannot be downloaded or read. No local file and no other dataset is ever used."""
    tmp = Path(tempfile.mkdtemp(prefix="pack-approvals-"))
    try:
        res = subprocess.run(kaggle_cmd() + ["datasets", "download", "-d", APPROVALS_DATASET, "-p", str(tmp),
                                             "--unzip"], capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit(f"Publish refused: the curator's approval list ({APPROVALS_DATASET}) could not be downloaded.")
        target = tmp / APPROVALS_FILE
        if not plain_file(target):
            for z in sorted(tmp.glob("*.zip")):  # an older Kaggle CLI may keep the archive
                try:
                    with zipfile.ZipFile(z) as zf:
                        if APPROVALS_FILE in zf.namelist():
                            target.write_bytes(zf.read(APPROVALS_FILE))
                            break
                except (OSError, zipfile.BadZipFile):
                    continue
        data = read_json(target) if plain_file(target) else None
        if isinstance(data, dict):
            data = data.get("approvals")
        if not isinstance(data, list):
            sys.exit(f"Publish refused: the curator's approval list ({APPROVALS_DATASET}) cannot be read.")
        return data
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def approval_matches(entries, owner: str, sha256: str) -> bool:
    """True when the list holds an entry for exactly this owner (case-insensitive) and hash."""
    owner = (owner or "").strip().lower()
    return bool(owner and sha256) and any(
        isinstance(e, dict) and str(e.get("owner") or "").strip().lower() == owner and e.get("sha256") == sha256
        for e in entries)


def publish(out: Path, yes: bool):
    """Publish public/ alone as the contributor's own public dataset. Only when the curator's
    approval list (a public dataset only the curator's account can write) holds an entry for
    the contributor's own Kaggle username and the SHA-256 of exactly this public/SHA256SUMS.
    The checksums pin every file of public/, including the dataset id in its metadata."""
    out = Path(out)
    pub = out / "public"
    problems = verify_build(out)
    if not bucket_has_data(pub):
        problems.append("there is nothing public to publish. An older public dataset stays online until "
                        "you delete it on Kaggle (Settings, Delete).")
    sums = pub / "SHA256SUMS"
    actual = sha256_file(sums) if plain_file(sums) else None
    rec = read_json(pub / "contribution.json") or {}
    user = str((rec.get("contributor") or {}).get("kaggle_username") or "").strip()
    ref = (read_json(pub / "dataset-metadata.json") or {}).get("id") or ""
    if not user:
        problems.append("contributor.kaggle_username is not set")
    elif not ref or ref.split("/")[0].lower() != user.lower():
        problems.append(f"public/dataset-metadata.json names {ref!r}, not a dataset of Kaggle user {user!r}")
    if problems:
        sys.exit("Publish refused:\n  " + "\n  ".join(problems))
    if not yes:
        print(f"Would download the curator's approval list: kaggle datasets download -d {APPROVALS_DATASET}")
        print(f"Would publish only if it names Kaggle user {user} and SHA-256 {actual} of public/SHA256SUMS.")
    else:
        signed_in = kaggle_username()
        if signed_in and signed_in.lower() != user.lower():
            sys.exit(f"Publish refused: the Kaggle command line tool is signed in as {signed_in!r}, "
                     f"but this contribution belongs to {user!r}.")
        if not approval_matches(fetch_approvals(), user, actual):
            sys.exit(f"Publish refused: the curator's approval list has no entry for Kaggle user {user!r} with "
                     "this exact public folder (SHA-256 of public/SHA256SUMS). Upload this build privately and "
                     "ask the curator to approve it. After any rebuild, a new approval is needed.")
    if _dataset_exists(ref, yes):
        cmd = kaggle_cmd() + ["datasets", "version", "-p", str(pub), "-m", f"pack.py {TOOL_VERSION} {now_utc()}",
                              "--dir-mode", "zip", "--delete-old-versions"]
    else:
        cmd = kaggle_cmd() + ["datasets", "create", "-p", str(pub), "--dir-mode", "zip", "--public"]
    _run_kaggle(cmd, yes, "public dataset")
    print(f"\nPublic dataset: https://www.kaggle.com/datasets/{ref}")
    if not yes:
        print("\nDry run. Add --yes after the person has said yes to publishing.")


# ----------------------------------------------------------------------------- interactive

def ask(prompt, default=None):
    suffix = f" [{default}]" if default else ""
    ans = input(f"{prompt}{suffix}: ").strip()
    return ans or default


def interactive():
    print(__doc__)
    print("This walks you through it. Nothing is uploaded without your yes.\n")
    roots = ask("Folders with your competition work, separated by commas", str(Path.home()))
    roots = [r.strip() for r in roots.split(",") if r.strip()]
    plan_path = Path("pack-plan.json")
    plan = scan(roots, plan_path)
    plan["contributor"]["kaggle_username"] = ask("Your Kaggle username")
    plan["contributor"]["credit_name"] = ask("Name to credit", plan["contributor"]["kaggle_username"])
    plan["contributor"]["team_name"] = ask("Team name on the leaderboard", "")
    names = ask("Other user or machine names in your files (rented GPU machines, Colab), separated by commas", "")
    plan["contributor"]["local_names"] = [n.strip() for n in (names or "").split(",") if n.strip()]
    # No pre-ticked answers: consent must be an explicit "y" (Planet49, C-673/17).
    plan["contributor"]["co_author_ok"] = (ask("List you as a co-author of the dataset paper? Type y or n") or "").lower() == "y"
    plan["contributor"]["contact_ok"] = (ask("May the curator contact you about it? Type y or n") or "").lower() == "y"
    write_json(plan_path, plan)
    build(plan_path, Path("contribution"), force=True, cards=default_cards())
    if ask("Upload now? (y/n)", "n") == "y":
        plan["consent"]["approved_by_person"] = True
        write_json(plan_path, plan)
        upload(Path("contribution"), yes=True)


# ----------------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Package Gemma agent competition work for the community dataset.")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("scan", help="find material and write pack-plan.json")
    s.add_argument("roots", nargs="+")
    s.add_argument("--plan", default="pack-plan.json")
    s.add_argument("--competition-tasks", help="the competition's tasks.jsonl, if you have it")
    b = sub.add_parser("build", help="copy, scrub and split into the contribution folder")
    b.add_argument("--plan", default="pack-plan.json")
    b.add_argument("--out", default="contribution")
    b.add_argument("--force", action="store_true")
    b.add_argument("--cards", help="cards.py for the share card preview (default: cards.py next to pack.py, "
                                   "if it is there)")
    c = sub.add_parser("check", help="validate a built bucket")
    c.add_argument("dir")
    c.add_argument("--bucket", choices=BUCKETS, help="the bucket to expect (default: the folder name)")
    u = sub.add_parser("upload", help="create or update ONE private Kaggle dataset, shared with the curator")
    u.add_argument("--out", default="contribution")
    u.add_argument("--yes", action="store_true")
    pb = sub.add_parser("publish", help="publish public/ as your own public dataset, once the curator's "
                                        "approval list names you and this exact public/")
    pb.add_argument("--out", default="contribution")
    pb.add_argument("--yes", action="store_true")
    # check, upload and publish verify the public part again, so they need the same competition
    # task list the scan used: from --competition-tasks, or the path the plan recorded.
    for p in (c, u, pb):
        p.add_argument("--plan", default="pack-plan.json")
        p.add_argument("--competition-tasks", help="the competition's tasks.jsonl (default: the one the plan names)")
    sub.add_parser("version")
    args = ap.parse_args(argv)
    if args.cmd is None:
        return interactive()
    if args.cmd == "scan":
        scan(args.roots, Path(args.plan), args.competition_tasks)
    elif args.cmd == "build":
        build(Path(args.plan), Path(args.out), force=args.force,
              cards=Path(args.cards) if args.cards else default_cards())
    elif args.cmd in ("check", "upload", "publish"):
        tasks_file = args.competition_tasks
        if not tasks_file:
            plan = read_json(Path(args.plan)) if Path(args.plan).exists() else None
            tasks_file = (plan or {}).get("competition_tasks_file") if isinstance(plan, dict) else None
        if tasks_file and Path(tasks_file).exists():
            load_competition_tasks(tasks_file)
        if args.cmd == "check":
            errors, _ = check(Path(args.dir), expected=args.bucket)
            sys.exit(1 if errors else 0)
        elif args.cmd == "upload":
            upload(Path(args.out), args.yes)
        else:
            publish(Path(args.out), args.yes)
    elif args.cmd == "version":
        print(TOOL_VERSION)


if __name__ == "__main__":
    main()
