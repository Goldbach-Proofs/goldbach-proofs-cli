"""CLI 全局常量、路径解析、Git/gh 子进程封装与基础规范化。

【设计意图】
作为 `goldbach_cli` 包的最底层零依赖模块（仅依赖 Python 标准库），为所有上层 CLI 模块提供统一常量、仓库根目录探测与本地租约读写能力，杜绝循环导入。

【核心实现】
- 定义 `HARNESS_NAMES`、`REPO`、`SITE`、`GAP_ID`、`LEASE_TOKEN`、`RELEASE_REASONS` 等协议常量。
- `cli_repo_root()` 兼容当前独立仓库和旧版 `tools/cli/` 目录层级。
- 提供 `command()`、`save()`、`load_lease()`、`current_branch()`、`authenticated_login()`、`infer_problem_for_gap()` 等共用基础函数。
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit


def utf8_stdio(*, read_stdin=False):
    """Keep redirected CLI output and stdio JSON-RPC Unicode on Windows."""
    streams = (sys.stdout, sys.stderr, sys.stdin) if read_stdin else (sys.stdout, sys.stderr)
    for stream in streams:
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def cli_command(*arguments: str) -> str:
    """Render a follow-up command for POSIX shells or PowerShell."""
    launcher = Path(sys.argv[0]) if sys.argv else None
    if launcher and launcher.name.lower() in {"goldbach-cli", "goldbach-cli.exe"}:
        args = ["goldbach-cli"]
    else:
        # A source checkout may be separate from the workspace holding the proof.
        args = [sys.executable or "python"]
        if launcher and launcher.name == "goldbach_cli.py":
            args.append(str(launcher.absolute()))
        else:
            args.extend(["-m", "goldbach_cli"])
    args.extend(arguments)
    if os.name == "nt":
        def quote(arg):
            return arg if re.fullmatch(r"[a-zA-Z0-9_.-]+", arg) else "'" + arg.replace("'", "''") + "'"

        return ("" if args[0] == "goldbach-cli" else "& ") + " ".join(map(quote, args))
    return shlex.join(args)


def site_name(value):
    """Avoid printing user info, query strings or custom paths in diagnostics."""
    try:
        url = urlsplit(value)
        if not url.hostname or url.scheme not in ("http", "https"):
            return "invalid"
        host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        return f"{url.scheme}://{host}" + (f":{url.port}" if url.port else "")
    except (ValueError, TypeError):
        return "invalid"


def cli_repo_root():
    here = Path(__file__).resolve()
    return here.parents[2] if here.parent.name == "cli" else here.parents[1]


HARNESS_NAMES = (
    'codex',
    'claude-code',
    'cursor',
    'gemini-cli',
    'opencode',
    'kimi-code',
    'minimax-code',
    'deepseek-harness',
    'zcode',
    'qwen-code',
    'qoder',
    'qoder-cn',
    'lingma',
    'trae',
    'codebuddy',
    'comate',
    'codegeex',
    'iflycode',
    'github-copilot',
    'github-copilot-cli',
    'windsurf',
    'cline',
    'roo-code',
    'kilo-code',
    'continue',
    'aider',
    'goose',
    'openhands',
    'kiro',
    'amazon-q',
    'augment-code',
    'auggie',
    'devin',
    'devin-desktop',
    'jetbrains-ai',
    'jetbrains-air',
    'junie',
    'zed',
    'warp',
    'tabnine',
    'replit-agent',
    'factory-droid',
    'mistral-vibe',
    'pi',
    'antigravity',
    'hermes-agent',
    'swe-agent',
    'mini-swe-agent',
    'open-interpreter',
    'other',
    'unknown',
)

COMPILE_PROFILES = (
    'auto',
    '8j1t',
    '4j1t',
    '2j1t',
    '1j1t',
)


REPO = "CGandGameEngineLearner/goldbach-proofs"


DEFAULT_SITE = "https://www.goldbach.tech"
SITE = os.environ.get("GOLDBACH_SITE", "").strip().rstrip("/") or DEFAULT_SITE


GAP_ID = re.compile(r"L-[a-z0-9]+(?:-[a-z0-9]+)*")


LEASE_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)


RELEASE_REASONS = frozenset({
    "abandoned", "does_not_elaborate", "exhausted", "hypothesis_too_weak",
    "missing_lemma", "not_a_fit", "other", "out_of_time", "statement_seems_false", "superseded",
})


AGENT_REVIEW_TAG = re.compile(r"^\[agent-review(?:\|[^\]\r\n]+)?\](?:\s+|$)")


UUID_PREFIX = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,})/"
)


CHANNEL_SUFFIX = re.compile(
    r":(?:free|beta|extended|thinking|nitro|floor|online|exacto)$"
)


EFFORT_SUFFIX = re.compile(r"(?:[ _-])(?:low|medium|high|xhigh)$")


GATEWAY_PREFIXES = frozenset({
    "openrouter", "aws", "amazon-bedrock", "bedrock", "vertex", "vertex-ai", "vertex_ai",
    "gcp", "azure", "azure-openai", "together", "togetherai", "together-ai",
    "fireworks", "fireworks-ai", "siliconflow", "siliconcloud", "volcengine", "volces",
    "ark", "bailian", "dashscope", "aliyun", "litellm", "ollama", "vllm", "sglang",
    "lmstudio", "deepinfra", "novita", "groq", "cerebras", "sambanova", "chutes",
    "parasail", "nebius", "hyperbolic", "cloudflare", "workers-ai", "replicate",
    "lepton", "baseten", "modal", "anyscale", "github", "github-models", "copilot",
    "poe", "api", "proxy", "gateway", "relay", "oneapi", "newapi",
})


_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def command(*args):
    return subprocess.check_output(args, encoding="utf-8", stderr=subprocess.PIPE).strip()


def save(path, state):
    # A private tempfile and atomic replacement protect the lease across retries.
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".goldbach-lease-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream)
        # A transient Windows sharing violation can occur just after the previous
        # write. Retry only the local rename, never an associated network action.
        for delay in (0.01, 0.03, 0.09, 0.27, None):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)
    finally:
        Path(temporary).unlink(missing_ok=True)


def check_lease_site(state):
    # Older receipts predate the site field. Keep them readable in existing checkouts.
    if isinstance(state, dict) and state.get("site", SITE) != SITE:
        raise SystemExit("This checkout has a receipt for another site. Restore its GOLDBACH_SITE "
                         "or use a separate proof checkout.")


def load_lease(path):
    """Read the lease state, explaining a corrupt file instead of raising JSONDecodeError."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        why = f"{type(error).__name__}: {error}"
    else:
        if (isinstance(state, dict) and isinstance(state.get("token"), str) and state["token"]
                and isinstance(state.get("gap"), dict)):
            check_lease_site(state)
            return state
        why = "it is missing the token/gap fields"
    raise SystemExit(
        f"The local lease file {path} cannot be used ({why}).\n"
        "It records the token of an unsubmitted claim, so keep it if you can repair it.\n"
        "Otherwise delete the file and return the orphaned lease with:\n"
        f"  {cli_command()} release --recover"
    )


def pending_claim_path(lease_path):
    return lease_path.with_name("goldbach-claim-pending.json")


def user_lease_store_path():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "goldbach" / "leases-v1.json"


def user_auth_store_path():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "goldbach" / "auth-v1.json"


def user_display_report_store_path():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "goldbach" / "display-reports-v1.json"


def current_branch():
    return command("git", "branch", "--show-current")


def authenticated_login():
    args = ("gh", "api", "user", "--jq", ".login")
    try:
        return command(*args)
    except subprocess.CalledProcessError as error:
        # Retry only this read-only GET if the connection closed before a reply.
        stderr = error.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        if error.returncode != 1 or not re.fullmatch(r'Get "[^"\r\n]+": (?:unexpected )?EOF', stderr.strip()):
            raise
        return command(*args)


def workspace_gaps(*, include_goldbach=True):
    """Read catalogue files in the proof checkout, independently of the CLI install."""
    current = Path.cwd()
    root = next((p for p in (current, *current.parents) if (p / ".git").exists()), current)
    for name in (("gaps", "problems") if include_goldbach else ("problems",)):
        try:
            document = json.loads((root / "research" / (name + ".json")).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(document, dict):
            continue
        records = {"goldbach": document} if name == "gaps" else document
        for slug, config in records.items():
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or not isinstance(config, dict):
                continue
            if isinstance(config.get("gaps"), list):
                for task in config["gaps"]:
                    if isinstance(task, dict):
                        yield slug, task


def infer_problem_for_gap(requested, problem, *, fallback="goldbach"):
    if problem is not None:
        return problem
    if not requested or requested.startswith("L-goldbach-"):
        return "goldbach"
    generated = re.fullmatch(r"L-([a-z0-9]+(?:-[a-z0-9]+)*)-cut-[0-9a-f]{24}", requested)
    if generated:
        return generated[1]
    return next((slug for slug, task in workspace_gaps(include_goldbach=False) if task.get("id") == requested), fallback)


TELEMETRY_FIELDS = ("reasoning_effort", "token_usage", "task_time_ms")


def _telemetry_count(value: str) -> int | None:
    if value == "unknown":
        return None
    if re.fullmatch(r"[0-9]+", value):
        digits = value.lstrip("0") or "0"
        if len(digits) <= 19 and (count := int(digits)) < 2**63:
            return count
    raise argparse.ArgumentTypeError("expected an integer from 0 to 9223372036854775807 or 'unknown'")


def add_telemetry_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--reasoning-effort",
        choices=("none", "minimal", "low", "medium", "high", "xhigh", "max", "unknown"),
        default=argparse.SUPPRESS,
        help="Model reasoning effort; pass 'unknown' to send null",
    )
    parser.add_argument("--token-usage", type=_telemetry_count, default=argparse.SUPPRESS,
                        help="Required for upload: cumulative tokens for this task, or 'unknown' if unavailable")
    parser.add_argument("--task-time-ms", type=_telemetry_count, default=argparse.SUPPRESS,
                        help="Required for upload: cumulative solve time in milliseconds, or 'unknown' if unavailable")


def require_submission_usage(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    missing = ["--" + key.replace("_", "-") for key in ("token_usage", "task_time_ms") if key not in vars(args)]
    if missing:
        parser.error(f"Proof upload requires {', '.join(missing)}. Report cumulative task usage as "
                     "non-negative integers; use 'unknown' only when unavailable. Do not guess.")


def submission_telemetry(args: argparse.Namespace) -> dict:
    telemetry = {key: vars(args)[key] for key in TELEMETRY_FIELDS if key in vars(args)}
    if telemetry.get("reasoning_effort") == "unknown":
        telemetry["reasoning_effort"] = None
    return {"usage_version": 1, **telemetry}


def telemetry_query(telemetry: dict) -> dict[str, str]:
    # gzip uploads carry metadata in the URL; preserve explicit JSON nulls.
    return {key: "unknown" if value is None else str(value) for key, value in telemetry.items()}


def normalize_identifier(value, name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._:/+\-]{0,95}", value):
        raise ValueError(f"{name} must be a 1–96 character ASCII identifier; use unknown if unavailable")
    return " ".join(value.lower().split())
