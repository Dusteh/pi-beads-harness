#!/usr/bin/env bash
set -euo pipefail

# Unset blank optional cloud API keys passed from .env so Pi does not treat "" as a configured key
for api_key_var in \
  ANTHROPIC_API_KEY OPENAI_API_KEY GEMINI_API_KEY OPENROUTER_API_KEY \
  XAI_API_KEY GROQ_API_KEY MISTRAL_API_KEY DEEPSEEK_API_KEY; do
  if [[ -z "${!api_key_var:-}" ]]; then
    unset "$api_key_var"
  fi
done

# Materialize a writable copy of settings.json from the read-only base mount so repo-declared
# Pi packages/skills can be merged into this ephemeral container without touching host config.
PI_AGENT_DIR="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
if [[ -f "${PI_AGENT_DIR}/settings.base.json" ]]; then
  cp "${PI_AGENT_DIR}/settings.base.json" "${PI_AGENT_DIR}/settings.json"
fi

# Materialize models.json from the read-only base mount and optionally register a remote vLLM
# provider when VLLM_BASE_URL is configured in the container environment.
if [[ -f "${PI_AGENT_DIR}/models.base.json" ]]; then
  cp "${PI_AGENT_DIR}/models.base.json" "${PI_AGENT_DIR}/models.json"
  if [[ -n "${VLLM_BASE_URL:-}" ]]; then
    python3 - "${PI_AGENT_DIR}/models.json" <<'PY'
import json, os, sys

path = sys.argv[1]
with open(path, encoding="utf-8") as f:
    data = json.load(f)

providers = data.setdefault("providers", {})
model_id = os.environ.get("VLLM_MODEL", "").strip() or "google/gemma-4-31B-it"
model_name = os.environ.get("VLLM_MODEL_NAME", "").strip() or f"{model_id} (Remote vLLM)"
api_key = os.environ.get("VLLM_API_KEY", "").strip() or "EMPTY"
base_url = os.environ["VLLM_BASE_URL"].strip()

def parse_int(env_key: str, default: int) -> int:
    raw = os.environ.get(env_key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        sys.stderr.write(f"[entrypoint] WARNING: ignoring non-integer {env_key}={raw!r}; using {default}\n")
        return default

providers["vllm-remote"] = {
    "name": "Remote vLLM",
    "baseUrl": base_url,
    "api": "openai-completions",
    "apiKey": api_key,
    "models": [
        {
            "id": model_id,
            "name": model_name,
            "reasoning": True,
            "input": ["text", "image"],
            "contextWindow": parse_int("VLLM_CONTEXT_WINDOW", 131072),
            "maxTokens": parse_int("VLLM_MAX_TOKENS", 8192),
            "cost": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
            },
            "compat": {
                "supportsStore": False,
                "supportsDeveloperRole": False,
                "maxTokensField": "max_tokens",
            },
        }
    ],
}

with open(path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
PY
  fi
fi

# Configure git identity for commits made inside the ephemeral container
git config --global user.name "${GIT_AUTHOR_NAME:-Pi Agent}"
git config --global user.email "${GIT_AUTHOR_EMAIL:-pi-agent@local}"
git config --global init.defaultBranch base
git config --global beads.role "${BEADS_ROLE:-maintainer}"

# Configure non-interactive HTTP credentials for Forgejo if provided
if [[ -n "${GIT_USER:-}" && -n "${GIT_TOKEN:-}" && -n "${GIT_REMOTE_BASE:-}" ]]; then
  host_part="${GIT_REMOTE_BASE#http://}"
  host_part="${host_part#https://}"
  proto="${GIT_REMOTE_BASE%%://*}"
  printf '%s://%s:%s@%s\n' "$proto" "$GIT_USER" "$GIT_TOKEN" "$host_part" > "$HOME/.git-credentials"
  chmod 600 "$HOME/.git-credentials"
  git config --global credential.helper store
fi

# Connect workspace to the shared Beads Dolt SQL server (repos are cloned on-demand per bead)
if [[ ! -d .beads && -n "${BEADS_DOLT_SERVER_HOST:-}" ]]; then
  db_name="${BEADS_DB:-gm}"
  prefix="${BEADS_PREFIX:-gm}"
  mkdir -p .beads
  chmod 700 .beads
  cat > .beads/metadata.json <<EOF
{
  "database": "dolt",
  "backend": "dolt",
  "dolt_mode": "server",
  "dolt_server_host": "${BEADS_DOLT_SERVER_HOST}",
  "dolt_server_port": ${BEADS_DOLT_SERVER_PORT:-3306},
  "dolt_server_user": "${BEADS_DOLT_SERVER_USER:-root}",
  "dolt_database": "${db_name}"
}
EOF
  printf '%s\n' "${BEADS_DOLT_SERVER_PORT:-3306}" > .beads/dolt-server.port
  # If this database doesn't exist on beads-db yet, initialize it cleanly
  if ! bd status >/dev/null 2>&1; then
    rm -rf .beads
    bd init --server \
      --server-host "${BEADS_DOLT_SERVER_HOST}" \
      --server-port "${BEADS_DOLT_SERVER_PORT:-3306}" \
      --server-user "${BEADS_DOLT_SERVER_USER:-root}" \
      --database "$db_name" \
      --prefix "$prefix" \
      --skip-agents --skip-hooks --non-interactive
  fi
fi

# Ephemeral repo-driven bootstrap: resolve Repo: from BEAD_ID, REPO env, or the active bd database
# to install mise toolchains and load .pi/agents + .pi-harness.json without leaving persistent clones in /home/agent/work
HARNESS_PROVIDER=""
HARNESS_MODEL=""
HARNESS_THINKING=""
HARNESS_CFG_PATH=""
HAS_REPO_AGENTS=false
repo_spec=""
repo_source=""
if [[ -n "${BEAD_ID:-}" && -d .beads ]]; then
  repo_spec="$(bd show "$BEAD_ID" --json 2>/dev/null | python3 -c '
import json, re, sys
s = sys.stdin.read()
i = s.find("[")
if i == -1: sys.exit(0)
items = json.loads(s[i:])
desc = (items[0].get("description") or "") if items else ""
m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
if m: print(m.group(1).rstrip("/"))
' || true)"
  repo_source="bead ${BEAD_ID}"
elif [[ -n "${REPO:-}" ]]; then
  repo_spec="${REPO%/}"
  repo_source="REPO=${REPO}"
elif [[ -d .beads && "${1:-}" == "pi" ]]; then
  repo_spec="$(HARNESS_REPO_VAL="${HARNESS_REPO:-}" python3 - <<'PY' || true
import json, os, re, subprocess
harness_repo = os.environ.get("HARNESS_REPO_VAL", "").strip()
def query(args):
    r = subprocess.run(["bd"] + args + ["--json"], capture_output=True, text=True)
    s = r.stdout
    i = s.find("[")
    return json.loads(s[i:]) if i != -1 else []
for args in (["list", "--status", "open"], ["list", "--all"]):
    repos = []
    for item in query(args):
        desc = item.get("description") or ""
        m = re.search(r"^Repo:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", desc, re.MULTILINE)
        if m:
            slug = m.group(1).removesuffix(".git")
            if slug not in repos:
                repos.append(slug)
    non_harness = [r for r in repos if r != harness_repo]
    if non_harness:
        print(non_harness[0])
        break
    if repos:
        print(repos[0])
        break
PY
  )"
  repo_source="bd database ${BEADS_DB:-gm}"
fi

if [[ -n "$repo_spec" ]]; then
    if [[ "$repo_spec" == http://* || "$repo_spec" == https://* || "$repo_spec" == git@* ]]; then
      clone_url="$repo_spec"
    elif [[ "$repo_spec" == */* ]]; then
      clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${repo_spec%.git}.git"
    elif [[ -n "${GIT_ORG:-${GIT_USER:-}}" ]]; then
      clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${GIT_ORG:-${GIT_USER}}/${repo_spec%.git}.git"
    else
      clone_url=""
    fi
    if [[ -n "$clone_url" ]]; then
      repo_name="$(basename "${clone_url%.git}")"
      bootstrap_tmp="$(mktemp -d "${TMPDIR:-/tmp}/entrypoint-repo-XXXXXX")"
      bootstrap_repo="${bootstrap_tmp}/${repo_name}"
      echo "[entrypoint] Bootstrapping config/toolchain from ephemeral clone of ${clone_url} (from ${repo_source})..."
      if git clone --depth 1 "$clone_url" "$bootstrap_repo" >/dev/null 2>&1; then
        # Deterministic per-repo toolchain acquisition via mise (user-space, cached in named volume)
        if command -v mise >/dev/null 2>&1 && { [[ -f "${bootstrap_repo}/mise.toml" ]] || [[ -f "${bootstrap_repo}/.mise.toml" ]] || [[ -f "${bootstrap_repo}/.tool-versions" ]]; }; then
          echo "[entrypoint] Installing repo toolchain via mise for ${repo_name}..."
          mise trust "$bootstrap_repo" >/dev/null 2>&1 || true
          (cd "$bootstrap_repo" && mise install --yes && mise reshim) || echo "[entrypoint] WARNING: mise install failed for ${repo_name}" >&2
        fi
        # Per-repo agent persona overrides via <repo>/.pi/agents/*.md
        # Composes key-by-key frontmatter + prompt body onto ~/.pi/agent/agents/<name>.md
        if [[ -d "${bootstrap_repo}/.pi/agents" ]]; then
          python3 - "${bootstrap_repo}/.pi/agents" "${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/agents" "./.pi/agents" <<'PY'
import pathlib, sys

repo_agents = pathlib.Path(sys.argv[1])
base_agents = pathlib.Path(sys.argv[2])
out_agents = pathlib.Path(sys.argv[3])

def split_md(text: str):
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[4:end].splitlines(), text[end + 5:]
        if text.endswith("\n---"):
            return text[4:-4].splitlines(), ""
    return [], text

def parse_kv(lines):
    order = []
    data = {}
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#") or ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        k = k.strip()
        v = v.strip()
        if k not in data:
            order.append(k)
        data[k] = v
    return order, data

md_files = sorted(repo_agents.glob("*.md"))
if md_files:
    out_agents.mkdir(parents=True, exist_ok=True)
    for src in md_files:
        repo_fm_lines, repo_body = split_md(src.read_text(encoding="utf-8"))
        base_file = base_agents / src.name
        if not base_file.is_file():
            (out_agents / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"[entrypoint] Loaded custom repo persona: .pi/agents/{src.name}")
            continue

        base_fm_lines, base_body = split_md(base_file.read_text(encoding="utf-8"))
        b_order, b_map = parse_kv(base_fm_lines)
        r_order, r_map = parse_kv(repo_fm_lines)

        replace_prompt = r_map.pop("replacePrompt", "").lower() in ("true", "yes", "1")
        merged_order = list(b_order)
        merged_map = dict(b_map)
        for k in r_order:
            if k == "replacePrompt":
                continue
            if k not in merged_map:
                merged_order.append(k)
            merged_map[k] = r_map[k]

        if repo_body.strip():
            if replace_prompt:
                merged_body = repo_body.lstrip("\n")
            else:
                merged_body = base_body.rstrip() + "\n\n## Project-Specific Persona Instructions\n" + repo_body.strip() + "\n"
        else:
            merged_body = base_body.lstrip("\n")

        fm_text = "\n".join(f"{k}: {merged_map[k]}" for k in merged_order)
        (out_agents / src.name).write_text(f"---\n{fm_text}\n---\n{merged_body}", encoding="utf-8")
        overrides = ", ".join(f"{k}={merged_map[k]}" for k in r_order if k != "replacePrompt")
        print(f"[entrypoint] Composed repo persona .pi/agents/{src.name} ({overrides or 'prompt overlay'})")
PY
        if compgen -G "./.pi/agents/*.md" >/dev/null 2>&1; then
          HAS_REPO_AGENTS=true
        fi
        fi
        # Hydrate repo-local skills (.pi/skills, .agents/skills) and repo-declared Pi packages (.pi/settings.json)
        if [[ -f /usr/local/bin/lib/hydrate_repo_pi.py ]]; then
          python3 /usr/local/bin/lib/hydrate_repo_pi.py \
            --repo-dir "${bootstrap_repo}" \
            --work-dir "." \
            --settings "${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/settings.json" || true
        fi
        # Per-repo harness model override via .pi-harness.json
        if [[ -f "${bootstrap_repo}/.pi-harness.json" ]]; then
          HARNESS_CFG_PATH="${repo_name}/.pi-harness.json"
          if cfg_parsed="$(python3 - "${bootstrap_repo}/.pi-harness.json" <<'PY'
import json, sys
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
except Exception as e:
    sys.stderr.write(f"[entrypoint] WARNING: failed to parse {path}: {e}\n")
    sys.exit(1)
if not isinstance(data, dict):
    sys.stderr.write(f"[entrypoint] WARNING: {path} must be a JSON object\n")
    sys.exit(1)
for key in ("provider", "model", "thinking"):
    val = data.get(key)
    if val is None:
        print("")
    elif isinstance(val, str):
        print(val.strip())
    else:
        sys.stderr.write(f"[entrypoint] WARNING: ignoring non-string '{key}' in {path}\n")
        print("")
PY
        )"; then
            {
              IFS= read -r HARNESS_PROVIDER || true
              IFS= read -r HARNESS_MODEL || true
              IFS= read -r HARNESS_THINKING || true
            } <<< "$cfg_parsed"
          fi
        fi
      else
        echo "[entrypoint] WARNING: could not shallow-clone ${clone_url} for bootstrap; continuing (beads clone fresh per phase)" >&2
      fi
      rm -rf "$bootstrap_tmp"
    fi
fi

if [[ "${1:-}" == "pi" ]] && [[ -n "$HARNESS_PROVIDER" || -n "$HARNESS_MODEL" || -n "$HARNESS_THINKING" || "$HAS_REPO_AGENTS" == "true" ]]; then
  has_provider=false
  has_model=false
  has_thinking=false
  has_approve_flag=false
  for arg in "${@:2}"; do
    case "$arg" in
      --) break ;;
      --provider|--provider=*) has_provider=true ;;
      --model|--model=*) has_model=true ;;
      --thinking|--thinking=*) has_thinking=true ;;
      --approve|-a|--no-approve|-na) has_approve_flag=true ;;
    esac
  done
  extra_pi_args=()
  if [[ "$HAS_REPO_AGENTS" == "true" && "$has_approve_flag" == "false" ]]; then
    extra_pi_args+=(--approve)
  fi
  if [[ -n "$HARNESS_PROVIDER" && "$has_provider" == "false" ]]; then
    if [[ -n "$HARNESS_MODEL" || "$has_model" == "true" ]]; then
      extra_pi_args+=(--provider "$HARNESS_PROVIDER")
    else
      echo "[entrypoint] WARNING: ignoring 'provider' in ${HARNESS_CFG_PATH} because 'model' is not set" >&2
    fi
  fi
  if [[ -n "$HARNESS_MODEL" && "$has_model" == "false" ]]; then
    extra_pi_args+=(--model "$HARNESS_MODEL")
  fi
  if [[ -n "$HARNESS_THINKING" && "$has_thinking" == "false" ]]; then
    extra_pi_args+=(--thinking "$HARNESS_THINKING")
  fi
  if [[ ${#extra_pi_args[@]} -gt 0 ]]; then
    echo "[entrypoint] Applying repo config (${HARNESS_CFG_PATH:-.pi/agents}): ${extra_pi_args[*]}"
    shift
    exec pi "${extra_pi_args[@]}" "$@"
  fi
fi

exec "$@"
