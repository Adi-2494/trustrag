"""
P8-AC1 / P8-AC4 / P8-AC5: cloud compose shape, secrets, and runbook assertions.

Tests check docker-compose.cloud.yml, .env.cloud.example, .gitignore/.dockerignore,
and docs/deploy/oracle-tailscale.md. None of these files exist yet; every test fails
at FileNotFoundError / AssertionError, which is the correct "tests first" failure mode.
"""

import re
from pathlib import Path

import pytest
import yaml

CLOUD_COMPOSE = Path("docker-compose.cloud.yml")
CLOUD_ENV_EXAMPLE = Path(".env.cloud.example")
RUNBOOK = Path("docs/deploy/oracle-tailscale.md")
DEFAULT_COMPOSE = Path("docker-compose.yml")
GITIGNORE = Path(".gitignore")
DOCKERIGNORE = Path(".dockerignore")

# Cloud compose shape from section 2.6
CLOUD_SERVICE_NAME = "trustrag"
CLOUD_PORT_PUBLISH = "127.0.0.1:7861:7860"
CLOUD_NETWORK = "trustrag-cloud"
CLOUD_UVICORN_CMD = ["uvicorn", "src.ui_server:app", "--host", "0.0.0.0", "--port", "7860", "--no-proxy-headers"]  # noqa: S104
CLOUD_ENV_FILE = ".env.cloud"
TOKEN_PATH_DEFAULT = "/etc/trustrag/claude_token"
TOKEN_MOUNT_TARGET = "/run/secrets/claude_code_oauth_token"

# Ports used by the default compose (from docker-compose.yml)
DEFAULT_PORTS = {"7860", "8000", "8001", "8002"}


def _load_cloud_compose():
    if not CLOUD_COMPOSE.exists():
        pytest.fail(f"{CLOUD_COMPOSE} does not exist — docker-compose.cloud.yml not yet created by devops")
    return yaml.safe_load(CLOUD_COMPOSE.read_text(encoding="utf-8"))


def _load_default_compose():
    return yaml.safe_load(DEFAULT_COMPOSE.read_text(encoding="utf-8"))


def _as_list(value):
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def _all_published_ports(compose):
    """Extract all published port bindings from a compose file (string form)."""
    ports = set()
    for svc in compose.get("services", {}).values():
        for p in _as_list(svc.get("ports")):
            ports.add(str(p))
    return ports


# ---------------------------------------------------------------------------
# P8-AC1 compose shape tests
# ---------------------------------------------------------------------------


def test_cloud_compose_publishes_only_loopback_and_one_service(monkeypatch):
    """P8-AC1 / threat 64 / 72: cloud compose has exactly one service and publishes the loopback port only."""
    compose = _load_cloud_compose()
    services = compose.get("services", {})

    assert CLOUD_SERVICE_NAME in services, (
        f"Cloud compose must have exactly the service '{CLOUD_SERVICE_NAME}', found: {list(services.keys())}"
    )
    assert len(services) == 1, (
        f"Cloud compose must have exactly one service, found {len(services)}: {list(services.keys())}"
    )

    svc = services[CLOUD_SERVICE_NAME]
    ports = _as_list(svc.get("ports"))
    assert len(ports) >= 1, "Cloud service has no port bindings"
    for port in ports:
        assert str(port).startswith("127.0.0.1:"), f"Cloud compose port must bind to 127.0.0.1 only, got {port!r}"
    assert any(CLOUD_PORT_PUBLISH in str(p) for p in ports), (
        f"Expected port binding {CLOUD_PORT_PUBLISH!r} not found in {ports}"
    )


def test_cloud_compose_runs_ui_server_without_proxy_headers(monkeypatch):
    """P8-AC1: the cloud compose command is exactly the uvicorn src.ui_server:app invocation with --no-proxy-headers."""
    compose = _load_cloud_compose()
    svc = compose["services"][CLOUD_SERVICE_NAME]
    cmd = _as_list(svc.get("command"))
    assert cmd == CLOUD_UVICORN_CMD, (
        f"Cloud compose command mismatch.\nExpected: {CLOUD_UVICORN_CMD!r}\nGot:      {cmd!r}"
    )


def test_cloud_compose_port_differs_from_every_default_compose_port(monkeypatch):
    """P8-AC1 / threat 79: cloud host port 7861 must not appear in the default compose."""
    default = _load_default_compose()
    default_ports = _all_published_ports(default)
    # 7861 must not be in the default compose
    for p in default_ports:
        assert "7861" not in p, f"Cloud host port 7861 appears in the default compose: {p!r}"

    # Cloud compose must use 7861
    cloud = _load_cloud_compose()
    cloud_ports = _all_published_ports(cloud)
    assert any("7861" in p for p in cloud_ports), (
        f"Cloud compose must use port 7861 as the host port, found: {cloud_ports}"
    )


def test_runbook_serve_target_matches_cloud_compose_port(monkeypatch):
    """P8-AC1 / threat 79: the runbook's tailscale serve target matches the cloud compose host port (7861)."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist — runbook not yet created by devops")
    text = RUNBOOK.read_text(encoding="utf-8")
    # The runbook must reference the loopback port 7861 as the serve target
    assert "7861" in text, "Runbook must reference port 7861 as the tailscale serve target"
    assert "127.0.0.1:7861" in text or "http://127.0.0.1:7861" in text, (
        "Runbook must specify http://127.0.0.1:7861 as the tailscale serve target"
    )


def test_cloud_compose_uses_dedicated_network_with_single_service(monkeypatch):
    """P8-AC1 / threat 64 / review M3: a dedicated named network 'trustrag-cloud' with only the trustrag service."""
    compose = _load_cloud_compose()
    networks = compose.get("networks", {})

    assert CLOUD_NETWORK in networks, (
        f"Cloud compose must declare network '{CLOUD_NETWORK}', found: {list(networks.keys())}"
    )

    # The trustrag service must be attached to this network
    svc = compose["services"][CLOUD_SERVICE_NAME]
    svc_networks = svc.get("networks") or []
    if isinstance(svc_networks, dict):
        svc_networks = list(svc_networks.keys())
    assert CLOUD_NETWORK in svc_networks or svc_networks == [], (  # default network or explicit
        f"Service '{CLOUD_SERVICE_NAME}' must be on '{CLOUD_NETWORK}', found: {svc_networks}"
    )

    # No other service should use this network
    for name, other_svc in compose["services"].items():
        if name == CLOUD_SERVICE_NAME:
            continue
        other_nets = other_svc.get("networks") or []
        if isinstance(other_nets, dict):
            other_nets = list(other_nets.keys())
        assert CLOUD_NETWORK not in other_nets, (
            f"Service '{name}' must not be on the dedicated network '{CLOUD_NETWORK}'"
        )


# ---------------------------------------------------------------------------
# P8-AC3 compose explicit settings
# ---------------------------------------------------------------------------


def test_cloud_compose_sets_private_mode_explicitly(monkeypatch):
    """P8-AC3: cloud compose sets DEPLOYMENT_MODE=private_cloud, SSO_MODE=tailscale, ACCOUNTS_ENABLED=true etc."""
    compose = _load_cloud_compose()
    svc = compose["services"][CLOUD_SERVICE_NAME]
    env = svc.get("environment") or {}
    if isinstance(env, list):
        env = {item.split("=", 1)[0]: (item.split("=", 1)[1] if "=" in item else "") for item in env}

    required = {
        "DEPLOYMENT_MODE": "private_cloud",
        "SSO_MODE": "tailscale",
        "ACCOUNTS_ENABLED": "true",
        "VECTOR_STORE": "chroma",
        "STATE_BACKEND": "sqlite",
    }
    for key, expected_value in required.items():
        assert key in env, f"Cloud compose missing explicit environment variable {key!r}"
        actual = str(env[key]).lower()
        assert actual == expected_value.lower(), f"Cloud compose {key}={env[key]!r} but expected {expected_value!r}"


# ---------------------------------------------------------------------------
# P8-AC4 secrets tests
# ---------------------------------------------------------------------------


def test_cloud_compose_mounts_token_read_only_and_sets_no_secret_env(monkeypatch):
    """P8-AC4 / threat 70: token is a read-only bind mount; no secret value in environment: or env_file: (the values)."""
    compose = _load_cloud_compose()
    svc = compose["services"][CLOUD_SERVICE_NAME]

    # Token must be a read-only bind mount
    volumes = _as_list(svc.get("volumes"))
    token_mounts = [v for v in volumes if TOKEN_MOUNT_TARGET in str(v)]
    assert token_mounts, f"Token must be bind-mounted to '{TOKEN_MOUNT_TARGET}', found volumes: {volumes}"
    token_mount_str = str(token_mounts[0])
    assert ":ro" in token_mount_str, f"Token mount must be read-only (:ro), got: {token_mount_str!r}"

    # environment: must contain no secret values (no key/token/password patterns with actual values)
    env = svc.get("environment") or {}
    if isinstance(env, list):
        env = {item.split("=", 1)[0]: (item.split("=", 1)[1] if "=" in item else "") for item in env}
    secret_keys = [k for k in env if any(word in k.upper() for word in ("TOKEN", "SECRET", "PASSWORD", "KEY", "AUTH"))]
    for k in secret_keys:
        v = str(env.get(k, ""))
        # Secret-named keys must either be empty or contain only placeholder text
        assert not v or re.search(r"change|example|placeholder|\$\{", v, re.I), (
            f"Cloud compose environment: sets a non-placeholder secret value for {k!r}={v!r}"
        )


def test_cloud_env_example_contains_no_secret_values(monkeypatch):
    """P8-AC4 / threat 70: .env.cloud.example has only placeholders; no token/key variables are set."""
    if not CLOUD_ENV_EXAMPLE.exists():
        pytest.fail(f"{CLOUD_ENV_EXAMPLE} does not exist — devops has not created it yet")
    text = CLOUD_ENV_EXAMPLE.read_text(encoding="utf-8")
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" in stripped:
            key, _, value = stripped.partition("=")
            key = key.strip()
            value = value.strip()
            # Any secret-named key must have only a placeholder value
            if any(word in key.upper() for word in ("TOKEN", "SECRET", "PASSWORD", "KEY", "AUTH", "OAUTH")):
                assert not value or re.search(r"change|example|placeholder|your_", value, re.I), (
                    f".env.cloud.example sets a non-placeholder value for secret key {key!r}={value!r}"
                )


def test_secret_files_stay_git_and_docker_ignored(monkeypatch):
    """P8-AC4 / P7: .gitignore and .dockerignore still exclude .env, secrets/, *.secret."""
    for ignore_file in [GITIGNORE, DOCKERIGNORE]:
        content = ignore_file.read_text(encoding="utf-8")
        lines = [ln.strip() for ln in content.splitlines()]
        # .env must still be ignored
        assert any(ln in {".env", "*.env"} for ln in lines if not ln.startswith("#")), (
            f"{ignore_file} must still ignore .env"
        )
        # secret files
        assert any("secret" in ln.lower() and not ln.startswith("#") for ln in lines), (
            f"{ignore_file} must ignore secret files"
        )


def test_cloud_compose_env_file_is_not_dot_env_and_is_ignored(monkeypatch):
    """P8-AC4 / review H3: cloud compose reads .env.cloud (not .env); .env.cloud is git- and docker-ignored."""
    compose = _load_cloud_compose()
    svc = compose["services"][CLOUD_SERVICE_NAME]
    env_files = _as_list(svc.get("env_file"))

    assert ".env" not in env_files, "Cloud compose must NOT read .env as its env_file (use .env.cloud instead)"
    assert CLOUD_ENV_FILE in env_files or any(CLOUD_ENV_FILE in str(f) for f in env_files), (
        f"Cloud compose must use '{CLOUD_ENV_FILE}' as its env_file, found: {env_files}"
    )

    # .env.cloud must be ignored
    for ignore_file in [GITIGNORE, DOCKERIGNORE]:
        content = ignore_file.read_text(encoding="utf-8")
        assert ".env.cloud" in content or ".env.*" in content, f"{ignore_file} must ignore '.env.cloud' or '.env.*'"

    # .env.cloud.example must NOT be ignored (must stay in the build context and git)
    gitignore_content = GITIGNORE.read_text(encoding="utf-8")
    # It should not be unconditionally ignored; either not mentioned or whitelisted
    if ".env.*" in gitignore_content:
        assert "!.env*.example" in gitignore_content or "! .env.cloud.example" in gitignore_content, (
            ".gitignore uses .env.* but does not whitelist .env*.example"
        )


def test_cloud_compose_token_path_default_is_outside_home_and_repo(monkeypatch):
    """P8-AC4 / review H3: the token path default (/etc/trustrag/claude_token) is outside $HOME and the repo."""
    # Read as raw text to preserve shell variable syntax (yaml.safe_load strips ${...:-default})
    if not CLOUD_COMPOSE.exists():
        pytest.fail(f"{CLOUD_COMPOSE} does not exist")
    raw_text = CLOUD_COMPOSE.read_text(encoding="utf-8")

    # Find the token volume mount line in the raw text
    token_lines = [line.strip() for line in raw_text.splitlines() if TOKEN_MOUNT_TARGET in line]
    assert token_lines, f"No token mount for '{TOKEN_MOUNT_TARGET}' found in {CLOUD_COMPOSE}"
    token_line = token_lines[0]

    # Extract default value from ${VAR:-/default/path} or ${VAR:-/default/path}:target:ro
    default_match = re.search(r"\$\{[^}]*:-([^}:]+)\}", token_line)
    if default_match:
        default_path = default_match.group(1).strip()
    else:
        # Plain path without variable substitution
        host_part = token_line.split(":")[0].strip().lstrip("- ")
        default_path = host_part

    assert not default_path.startswith("~"), f"Token path default starts with ~/ (inside $HOME): {default_path!r}"
    assert not default_path.startswith("./"), f"Token path default is relative (inside repo): {default_path!r}"
    assert not default_path.startswith("$HOME"), f"Token path default is under $HOME: {default_path!r}"
    # Must be an absolute path outside /home
    assert (
        default_path.startswith("/etc/")
        or default_path.startswith("/run/")
        or (default_path.startswith("/") and not default_path.startswith("/home"))
    ), f"Token path default not outside /home: {default_path!r}"


def test_runbook_never_expands_secret_into_argv(monkeypatch):
    """P8-AC4 / threat 70 / review L2: the runbook never expands a secret value into a command-line argument."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist — runbook not yet created by devops")
    text = RUNBOOK.read_text(encoding="utf-8")

    # The runbook must not contain patterns that would expand a secret into an argument
    # e.g., --password=$TOKEN, -e TOKEN=..., or echo $TOKEN | ...
    forbidden_patterns = [
        # Injecting a secret into a CLI flag
        (r"--password\s*=\s*\$", "password in CLI flag"),
        (r"--token\s*=\s*\$", "token in CLI flag"),
        (r"-e\s+[A-Z_]*TOKEN[A-Z_]*=\$", "token in -e env injection"),
        (r"echo\s+\$[A-Z_]*TOKEN", "echo of token value"),
        (r"printf\s+.*\$[A-Z_]*TOKEN", "printf of token value"),
    ]
    for pattern, description in forbidden_patterns:
        matches = re.findall(pattern, text, re.IGNORECASE)
        assert not matches, f"Runbook has {description} pattern ({pattern!r}): {matches!r}"

    # The plan-approved safe pattern for token inspection is 'grep -cFf /path/to/token -'
    # (reading the token from a file, never expanding it into argv)


# ---------------------------------------------------------------------------
# P8-AC5 runbook content tests
# ---------------------------------------------------------------------------


def test_runbook_covers_required_sections(monkeypatch):
    """P8-AC5 / threat 71: runbook covers every section of 2.7, every V-step V1-V9 incl. V3b/V3c, fail rule, tagging, Funnel attribute, revocation."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist — runbook not yet created by devops")
    text = RUNBOOK.read_text(encoding="utf-8")
    text_lower = text.lower()

    # Every V-step V1–V9 (including V3b and V3c) must appear
    for step in ["V1", "V2", "V3", "V3b", "V3c", "V4", "V5", "V6", "V7", "V8", "V9"]:
        assert step in text, f"Runbook missing verification step {step!r}"

    # The "any 200 = fail, SSO stays off" rule must appear
    assert re.search(r"(200|success|sso_login_succeeded).*fail|fail.*(200|success)", text_lower), (
        "Runbook missing the 'any 200 or sso_login_succeeded = fail, SSO stays off' rule"
    )

    # VM node tagging (review H1)
    assert "tag:trustrag" in text, "Runbook must include the VM node tagging step (tag:trustrag)"

    # Funnel attribute removal (review M6)
    assert re.search(r"funnel", text_lower), "Runbook must address the Funnel node attribute"

    # Revocation step (threat 77)
    assert re.search(r"revok|disable.*account|enable.*account", text_lower), (
        "Runbook must include a device/session revocation step"
    )

    # MFA mention (threat 71)
    assert re.search(r"mfa|multi.factor|two.factor", text_lower), (
        "Runbook must mention MFA for Oracle and identity-provider accounts"
    )

    # Checklist of prerequisites / costs
    assert re.search(r"\$0|free|always free|cost", text_lower), "Runbook must mention the $0 cost and free-tier"


def test_runbook_has_no_pipe_to_shell_and_checks_out_a_commit_sha(monkeypatch):
    """P8-AC5 / threat 76 / review L5: no pipe-to-shell installers in code blocks; code checked out by commit SHA."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist")
    text = RUNBOOK.read_text(encoding="utf-8")

    # Extract only code blocks (between ``` markers) where actual shell commands live.
    # The runbook prose may describe what NOT to do (e.g., "Do not use curl ... | sh"),
    # so we only flag pipe-to-shell patterns inside fenced code blocks.
    code_blocks = re.findall(r"```(?:bash|sh)?\n(.*?)```", text, re.DOTALL)
    combined_code = "\n".join(code_blocks)

    # No pipe-to-shell patterns in actual code blocks
    # (curl ... | bash, wget ... | sh, etc.)
    pipe_to_shell = [
        (r"curl\s+[^#\n]+\|\s*(bash|sh|sudo\s+bash|sudo\s+sh)\b", "curl piped to shell"),
        (r"wget\s+[^#\n]+\|\s*(bash|sh|sudo\s+bash|sudo\s+sh)\b", "wget piped to shell"),
    ]
    for pattern, description in pipe_to_shell:
        matches = re.findall(pattern, combined_code, re.IGNORECASE)
        assert not matches, f"Runbook code block contains {description} ({pattern!r}): {matches!r}"

    # The runbook must reference a git checkout with a placeholder for the full commit SHA.
    # The actual SHA is filled in by the human at deploy time; the runbook shows the pattern
    # git checkout <COMMIT_SHA> or git checkout <full 40-char SHA>.
    assert re.search(r"git\s+checkout\s+(<COMMIT_SHA>|[0-9a-f]{40})", text, re.IGNORECASE), (
        "Runbook must show 'git checkout <COMMIT_SHA>' or a full 40-character SHA example"
    )


def test_runbook_references_existing_repo_files(monkeypatch):
    """P8-AC5: runbook references docker-compose.cloud.yml and .env.cloud.example (files that must exist in the repo)."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist")
    text = RUNBOOK.read_text(encoding="utf-8")

    assert "docker-compose.cloud.yml" in text, "Runbook must reference docker-compose.cloud.yml"
    assert ".env.cloud.example" in text or ".env.cloud" in text, (
        "Runbook must reference .env.cloud.example or .env.cloud"
    )


def test_runbook_removes_funnel_node_attribute(monkeypatch):
    """P8-AC1 / threat 72 / review M6: the runbook removes or denies the Funnel node attribute in the tailnet policy."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist")
    text = RUNBOOK.read_text(encoding="utf-8")
    text_lower = text.lower()

    # The runbook must address Funnel removal or denial
    assert re.search(r"funnel", text_lower), "Runbook must mention the Funnel node attribute"
    assert re.search(r"(remov|deni|no funnel|funnel.*off|funnel.*false)", text_lower), (
        "Runbook must say the Funnel attribute is removed or denied"
    )


def test_runbook_serves_https_only_and_never_enables_funnel(monkeypatch):
    """P8-AC1 / threat 68: runbook only sets up HTTPS via tailscale serve; no HTTP listener, no Funnel enable command."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist")
    text = RUNBOOK.read_text(encoding="utf-8")
    text_lower = text.lower()

    # Must mention HTTPS
    assert "https" in text_lower, "Runbook must mention HTTPS"
    assert "tailscale serve" in text_lower, "Runbook must use tailscale serve"

    # Must not contain commands that ENABLE Funnel.
    # Note: `tailscale funnel status` is allowed (it verifies Funnel is off).
    # Forbidden: `tailscale funnel on`, `tailscale funnel enable`, `tailscale serve --funnel`.
    # We only check code blocks (prose may mention Funnel to say it is forbidden).
    code_blocks = re.findall(r"```(?:bash|sh)?\n(.*?)```", text, re.DOTALL)
    combined_code = "\n".join(code_blocks).lower()

    # These patterns would actually enable Funnel
    funnel_enable_patterns = [
        r"tailscale\s+funnel\s+(?!status|--bg\s+off|false)\w",
        r"tailscale\s+serve\s+.*--funnel",
    ]
    for pattern in funnel_enable_patterns:
        matches = re.findall(pattern, combined_code, re.IGNORECASE)
        assert not matches, f"Runbook code block enables Tailscale Funnel ({pattern!r}): {matches!r}"


def test_runbook_tags_the_vm_node(monkeypatch):
    """P8-AC2 / threat 78 / review H1: the runbook tags the VM node as tag:trustrag."""
    if not RUNBOOK.exists():
        pytest.fail(f"{RUNBOOK} does not exist")
    text = RUNBOOK.read_text(encoding="utf-8")

    assert "tag:trustrag" in text, "Runbook must include the step to tag the VM node as 'tag:trustrag'"
    # The tagging should precede or accompany tailscale up
    assert re.search(r"tailscale\s+up.*tag|tag.*trustrag.*tailscale\s+up", text, re.IGNORECASE | re.DOTALL), (
        "Runbook must run 'tailscale up' with the tag:trustrag tag"
    )


def test_default_compose_and_dockerfile_cmd_unchanged(monkeypatch):
    """P8-AC1: the default docker-compose.yml and Dockerfile CMD are unchanged (local shape unaffected)."""
    default = _load_default_compose()

    # The default compose must still have the api and ui services
    assert "api" in default["services"], "Default compose must still have 'api' service"
    assert "ui" in default["services"], "Default compose must still have 'ui' service"

    # The api service must still use the original command
    api_cmd = _as_list(default["services"]["api"].get("command"))
    assert "api.main:app" in " ".join(api_cmd), (
        "Default compose 'api' service command must still reference api.main:app"
    )

    # The Dockerfile CMD must not reference ui_server (that is only for the cloud shape)
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "ui_server" not in dockerfile, (
        "Dockerfile CMD must not reference src.ui_server (that is only for the cloud shape)"
    )
