"""
TrustRAG - the Streamlit UI. It contains no pipeline logic: every action goes to a backend, which is either
the in-process `TrustRAGService` or, when TRUSTRAG_API_URL is set, the TrustRAG HTTP API.
Run with:  streamlit run app.py

P8 (private_cloud mode): this file is also used by `src/ui_server.py` as an ASGI app under uvicorn.
When DEPLOYMENT_MODE=private_cloud, this script refuses to render unless `src.deployment.SERVED_BY_UI_SERVER`
is True (set by `src/ui_server.py` before building the app), ensuring the middleware and lifespan run.
"""

import contextlib
import hashlib
import hmac
import time
from typing import Any

import streamlit as st

from src import config, llm
from src.accounts import LoginFailed, LoginRateLimited
from src.api_client import backend_from_environment
from src.generator import is_refusal
from src.llm import LLMError
from src.loader import LoaderError
from src.observability import setup_logging
from src.safety import safe_markdown, sanitize_filename
from src.service import NotAuthenticated, UploadRejected, WorkspaceLimitReached, WorkspaceNotFound
from src.state import StorageUnavailable

st.set_page_config(page_title="TrustRAG", page_icon="🛡️", layout="wide")
setup_logging(config.LOG_LEVEL)


# ---------------------------------------------------------------------------
# P8: private_cloud mode guard (ADR 0016, threat 80)
# ---------------------------------------------------------------------------
# This check runs once per process (Streamlit re-runs the script on each interaction,
# but module-level globals are only evaluated once at startup). The check is a no-op
# in local mode (review M2).
_PRIVATE_MODE_CHECKED: bool = False


def _check_private_mode_once() -> None:
    """Call deployment.check_private_mode() once per process in private_cloud mode."""
    global _PRIVATE_MODE_CHECKED  # noqa: PLW0603 — flag is set once per process to avoid duplicate calls
    if _PRIVATE_MODE_CHECKED:
        return
    from src import deployment  # local import avoids circular at module level

    deployment.check_private_mode()
    _PRIVATE_MODE_CHECKED = True


# Refuse to render in private_cloud mode unless the middleware and lifespan are in place.
if config.DEPLOYMENT_MODE == "private_cloud":
    from src import deployment as _deployment

    if not _deployment.SERVED_BY_UI_SERVER:
        st.error(config.PRIVATE_MODE_REFUSAL)
        st.stop()
    _check_private_mode_once()


# ---------------------------------------------------------------------------
# P8: SSO header seam (ADR 0017)
# ---------------------------------------------------------------------------
# The seam function `_get_identity_headers()` returns an object with `get_all(key)`.
# In production (src/ui_server.py), it delegates to `st.context.headers`.
# Under AppTest (and when overridden by tests via monkeypatch.setattr(app, ...)), it
# returns an empty mapping or a test-controlled mapping.
# This attribute MUST be named exactly `_get_identity_headers` (qa-engineer asserts it).


class _EmptyHeaders:
    """Fallback header mapping returned when not running under the cloud UI server."""

    def get_all(self, key: str) -> list[str]:
        return []


def _get_identity_headers() -> Any:
    """Return the current request's header mapping for SSO identity extraction.

    In production (st.App under uvicorn), delegates to `st.context.headers`.
    Under AppTest or streamlit run, returns an empty mapping (SSO won't fire).
    Tests override this via: monkeypatch.setattr(app_module, '_get_identity_headers', lambda: ...)

    Implementation note: Streamlit's AppTest runs the script in a fresh `__main__` namespace via
    exec(), so this function is re-created each run.  To allow tests to patch it via
    `monkeypatch.setattr(app_module, '_get_identity_headers', ...)`, we look up `sys.modules["app"]`
    and delegate to whatever function is stored there when it differs from ourselves.  In production
    (no monkeypatch) the imported function also calls `st.context.headers`, so there is no regression
    (ADR 0017, plan 2.4, review M5).
    """
    import sys

    _self_module = sys.modules.get("app")
    if _self_module is not None:
        _module_fn = getattr(_self_module, "_get_identity_headers", None)
        if _module_fn is not None and _module_fn is not _get_identity_headers:
            # The test has patched the module attribute; use the patched version.
            return _module_fn()  # type: ignore[no-any-return]
    try:
        return st.context.headers
    except Exception:  # st.context.headers may not be available outside a session
        return _EmptyHeaders()


@st.cache_resource
def get_backend() -> Any:
    return backend_from_environment()


class StorageGuard:
    """Wraps the backend so a server-mode storage outage shows one fixed message instead of a traceback (P7).

    The in-process service raises `StorageUnavailable` (driver text is only its `__cause__`); nothing from it is shown.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._inner, name)
        if not callable(attribute):
            return attribute

        def guarded(*args: Any, **kwargs: Any) -> Any:
            try:
                return attribute(*args, **kwargs)
            except StorageUnavailable:
                st.error(config.STORAGE_UNAVAILABLE_MESSAGE)
                st.stop()

        return guarded


backend = StorageGuard(get_backend())


# ---------------------------------------------------------------------------
# Optional password gate (set APP_PASSWORD in .env to turn it on)
# ---------------------------------------------------------------------------
def require_password() -> None:
    """Stop the page until the right password is entered. Wrong guesses trigger a short lockout."""
    if not config.APP_PASSWORD or st.session_state.get("authenticated"):
        return
    st.title("🛡️ TrustRAG")
    locked_until = st.session_state.get("locked_until", 0)
    if time.time() < locked_until:
        st.error(f"Too many wrong passwords. Try again in {int(locked_until - time.time()) + 1} seconds.")
        st.stop()
    with st.form("login"):
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")
    if submitted:
        # compare_digest takes the same time for any wrong password, so it can't be guessed by timing.
        if hmac.compare_digest(password.encode(), config.APP_PASSWORD.encode()):
            st.session_state.authenticated = True
            st.session_state.failed_logins = 0
            st.rerun()
        st.session_state.failed_logins = st.session_state.get("failed_logins", 0) + 1
        if st.session_state.failed_logins >= config.MAX_LOGIN_ATTEMPTS:
            st.session_state.locked_until = time.time() + config.LOGIN_LOCKOUT_SECONDS
            st.session_state.failed_logins = 0
        st.error("Wrong password.")
    st.stop()


require_password()

# ---------------------------------------------------------------------------
# Optional accounts (set ACCOUNTS_ENABLED in .env to turn them on). With the flag off none of this runs and the page
# behaves exactly as in v1.0: one anonymous workspace per browser session, created on the first load.
# ---------------------------------------------------------------------------
KEEP_ON_RESET = {"authenticated", "failed_logins", "locked_until"}  # the APP_PASSWORD gate must survive a reset
RESET_ON_SWITCH = ("last_result", "scan_reports", "processed_files", "files_added")


def clear_session_state() -> None:
    """Forget everything about the previous user (token, answers, sources, file hashes), except the password gate."""
    for key in list(st.session_state.keys()):
        if key not in KEEP_ON_RESET:
            del st.session_state[key]


def restart_signed_out(notice: str | None = None) -> None:
    """Back to the sign-in page. Never falls back to anonymous mode: that would show another kind of data."""
    clear_session_state()
    if notice:
        st.session_state.notice = notice
    st.rerun()


def select_workspace(workspace: str) -> None:
    """Make `workspace` current and drop everything that belonged to the previous one."""
    st.session_state.workspace = workspace
    st.session_state.last_result = None
    st.session_state.scan_reports = {}
    st.session_state.processed_files = set()
    st.session_state.files_added = 0
    st.session_state.uploader_key = st.session_state.get("uploader_key", 0) + 1  # a fresh, empty upload box


def show_sign_in_page() -> None:
    """The choice page: sign in, or carry on without an account. Stops the script."""
    st.title("🛡️ TrustRAG")
    notice = st.session_state.pop("notice", None)
    if notice:
        st.info(notice)
    st.subheader("Sign in")
    with st.form("signin_form"):
        username = st.text_input("Username", key="signin_username")
        password = st.text_input("Password", type="password", key="signin_password")
        submitted = st.form_submit_button("Sign in", key="signin_submit")
    if submitted:
        # The IP address is used as a per-client key for the sign-in limit; when Streamlit doesn't know it, send none.
        client_key = st.context.ip_address
        try:
            if client_key is None:
                info = backend.login(username, password)
            else:
                info = backend.login(username, password, client_key=client_key)
        except (LoginFailed, LoginRateLimited) as e:
            st.error(str(e))  # fixed, friendly texts that never echo the input
        else:
            clear_session_state()  # also removes the typed password from the page state
            st.session_state.session = info["token"]
            st.session_state.username = info["username"]
            st.rerun()
    st.divider()
    st.caption("Or use TrustRAG for this browser session only. Your documents are not saved to an account.")
    if st.button("Continue without an account", key="continue_anonymous"):
        st.session_state.anonymous = True
        st.rerun()
    st.stop()


SESSION: str | None = None  # the account session token (None = anonymous), kept only in st.session_state
OWNED: list[str] = []  # the signed-in account's workspaces

# ---------------------------------------------------------------------------
# P8: SSO identity gate (ADR 0017). Only active when SSO_MODE=tailscale.
# When SSO_MODE=off this entire block is skipped and behaviour is identical to pre-P8.
# ---------------------------------------------------------------------------
if config.SSO_MODE == "tailscale" and config.ACCOUNTS_ENABLED:
    # Read the identity header through the seam (tests override _get_identity_headers).
    from src.sso import IdentityRefused, identity_from_headers

    _sso_signed_out = st.session_state.get("sso_signed_out", False)

    if not st.session_state.get("session") and not _sso_signed_out:
        # Attempt to sign in automatically from the identity header.
        try:
            _identity = identity_from_headers(_get_identity_headers())
            # Sign in via the backend's SSO method.
            _sso_info = backend.login_trusted_identity(_identity)
            clear_session_state()
            st.session_state.session = _sso_info["token"]
            st.session_state.username = _sso_info["username"]
            st.rerun()
        except IdentityRefused:
            # Identity missing, refused, or no account: show the fixed access-refused page.
            # No password form, no anonymous fallback (plan 2.4, section 2.1).
            st.title("🛡️ TrustRAG")
            st.error("Access refused. Please contact the administrator if you believe this is an error.")
            st.stop()
        except Exception:
            # Unexpected backend fault (not an identity refusal): show a distinct fixed message.
            # Still fail-closed: no session is created and no content is shown.
            # st.stop() / st.rerun() are BaseException subclasses (not Exception) so they propagate.
            st.title("🛡️ TrustRAG")
            st.error("A temporary error occurred. Please try again later.")
            st.stop()

    SESSION = st.session_state.get("session")
    if SESSION:
        # Validate the existing session; handle expiry without auto-re-sign-in (SPEC-GAP-101).
        try:
            OWNED = [w["workspace"] for w in backend.list_workspaces(session=SESSION)["workspaces"]]
            if not OWNED:
                OWNED = [backend.new_workspace(session=SESSION)]
        except NotAuthenticated:
            # Session expired: clear state but do NOT immediately re-sign-in with the identity.
            # The sso_signed_out flag prevents auto-sign-in on the next render.
            clear_session_state()
            st.session_state.sso_signed_out = True
            st.session_state.notice = "Your session has ended. Please reload the page to sign in again."
            st.rerun()
        except WorkspaceLimitReached as e:
            st.error(str(e))
            st.stop()
        if st.session_state.get("workspace") not in OWNED:
            select_workspace(OWNED[0])

elif config.ACCOUNTS_ENABLED:
    # SSO_MODE=off — original P6/P7 behaviour, no changes.
    if not st.session_state.get("session") and not st.session_state.get("anonymous"):
        show_sign_in_page()
    SESSION = st.session_state.get("session")
    if SESSION:
        try:
            OWNED = [w["workspace"] for w in backend.list_workspaces(session=SESSION)["workspaces"]]
            if not OWNED:
                OWNED = [backend.new_workspace(session=SESSION)]  # a new account starts with one workspace
        except NotAuthenticated:
            restart_signed_out("Your session has ended. Please sign in again.")
        except WorkspaceLimitReached as e:
            st.error(str(e))
            st.stop()
        if st.session_state.get("workspace") not in OWNED:
            select_workspace(OWNED[0])


def backend_call(method: str, *args: Any, **kwargs: Any) -> Any:
    """Call a workspace method of the backend, handling an ended session or a vanished workspace cleanly."""
    try:
        return getattr(backend, method)(WORKSPACE, *args, session=SESSION, **kwargs)
    except NotAuthenticated:
        restart_signed_out("Your session has ended. Please sign in again.")
    except WorkspaceNotFound:
        st.session_state.pop("workspace", None)  # a new one is created (or chosen) on the next run
        st.rerun()


# st.session_state survives Streamlit's re-runs (the script re-runs on every click).
if "workspace" not in st.session_state:
    # Each browser session gets its own private document store; old, abandoned ones are cleaned up.
    st.session_state.workspace = backend.new_workspace()
if "processed_files" not in st.session_state:
    st.session_state.processed_files = set()  # hashes of files already added
if "last_result" not in st.session_state:
    st.session_state.last_result = None  # the most recent question + answer
if "scan_reports" not in st.session_state:
    st.session_state.scan_reports = {}  # file name -> injection scan report
if "uploader_key" not in st.session_state:
    st.session_state.uploader_key = 0  # changing this gives a fresh, empty upload box
if "question_times" not in st.session_state:
    st.session_state.question_times = []  # when this session asked questions (for the hourly limit)
if "files_added" not in st.session_state:
    st.session_state.files_added = 0

WORKSPACE = st.session_state.workspace


def file_hash(data: bytes) -> str:
    """A fingerprint of the file's contents, so we can recognise the same file again."""
    return hashlib.sha256(data).hexdigest()


def trust_color(score: float) -> str:
    """Green >= 80%, orange 50-79%, red < 50% (thresholds live in config.py)."""
    if score >= config.TRUST_GREEN:
        return "green"
    if score >= config.TRUST_ORANGE:
        return "orange"
    return "red"


def show_verification(verification: Any) -> None:
    """Show the trust score and the claim-by-claim fact-check."""
    st.subheader("🔍 Fact-check")
    if verification is None:
        st.warning("The answer could not be fact-checked this time, so treat it with extra care.")
        return
    if verification["refused"]:
        st.success("Correctly refused – no unsupported claims.")
        return
    score = verification["trust_score"]
    if score is None:
        st.info("No factual claims were found in the answer to check.")
        return

    color = trust_color(score)
    st.markdown(f"### Trust score: :{color}[{score:.0f}%]")
    st.progress(score / 100)
    st.caption(
        "The trust score shows how well the answer is backed by the documents you uploaded. "
        "It can't tell whether those documents are themselves correct."
    )

    icons = {"SUPPORTED": "✅", "PARTIALLY_SUPPORTED": "⚠️", "NOT_SUPPORTED": "❌"}
    for claim in verification["claims"]:
        # Everything below comes from the model, so it is made safe before rendering (no images or links).
        st.markdown(f"{icons[claim['status']]} **{safe_markdown(claim['claim'])}**")
        if claim["quote"]:
            source = f"{claim['file_name']}, p.{claim['page']}" if claim["file_name"] else "source unknown"
            note = "" if claim["quote_found"] else " *(quote not found word-for-word in the sources)*"
            st.caption(f"“{safe_markdown(claim['quote'])}” — {safe_markdown(str(source))}{note}")
        elif claim["reason"]:
            st.caption(safe_markdown(claim["reason"]))


def process_upload(uploaded_file: Any, excluded_risks: list[str]) -> None:
    """Load -> chunk -> injection scan -> store one uploaded PDF, with friendly errors."""
    data = uploaded_file.getvalue()
    name = sanitize_filename(uploaded_file.name)  # the file name is untrusted too
    fingerprint = file_hash(data)
    # Include the exclusion setting, so changing it re-processes the file (scan results are cached = free).
    key = f"{fingerprint}:{','.join(sorted(excluded_risks))}"
    if key in st.session_state.processed_files:
        return  # already done in this session with these settings

    if st.session_state.files_added >= config.MAX_FILES_PER_SESSION:
        st.error(f"{name}: you can add up to {config.MAX_FILES_PER_SESSION} files per session.")
        return

    with st.spinner(f"Reading and security-scanning {name}..."):
        progress = st.empty()
        try:
            result = backend_call(
                "upload",
                name,
                data,
                excluded_risks,
                on_progress=lambda done, total: progress.caption(f"Security scan: batch {done} of {total} checked"),
            )
        except (LoaderError, LLMError, UploadRejected) as e:
            st.error(f"{name}: {e}")
            return
        finally:
            progress.empty()

    report = result["report"]
    st.session_state.scan_reports[name] = report
    st.session_state.processed_files.add(key)
    st.session_state.files_added += 1
    st.success(f"✅ Successfully read {name}")
    removed = result["chunks_removed"]
    if removed:
        st.warning(f"🛡️ {removed} suspicious section(s) removed from {name}. See the Security report.")


def show_security_report() -> None:
    """Show what the injection scanner found in each uploaded file."""
    reports = st.session_state.scan_reports
    if not reports:
        return
    total_flagged = sum(len(r["flagged"]) for r in reports.values())
    title = (
        f"🛡️ Security report: 🔴 {total_flagged} suspicious section(s) found (click to view)"
        if total_flagged
        else "🛡️ Security report: no prompt-injection attempts found"
    )
    with st.expander(title):
        icons = {"HIGH": "🔴", "MEDIUM": "🟠", "LOW": "🟡"}
        for file_name, report in reports.items():
            st.markdown(f"**{file_name}**: {report['scanned']} sections scanned, {len(report['flagged'])} flagged")
            if not report["llm_checked"]:
                st.caption(
                    f"AI checked {report.get('ai_checked', 0)} of {report['scanned']} sections (a temporary error "
                    "affected the rest; the rule-based scan covered them). To retry, click 'Clear all documents' "
                    "and upload the file again - sections already checked are reused for free."
                )
            for item in report["flagged"]:
                excluded = item["risk"] in report["excluded_risks"]
                status = "removed from the index" if excluded else "kept in the index"
                st.markdown(f"{icons[item['risk']]} **{item['risk']} risk**, page {item['page']} · *{status}*")
                if item["rules"]:
                    st.caption("Matched rules: " + ", ".join(item["rules"]))
                if item["reason"]:
                    st.caption("AI reason: " + safe_markdown(item["reason"]))
                st.text(item["text"][:300] + ("..." if len(item["text"]) > 300 else ""))
            st.divider()


def question_limit_reached() -> bool:
    """True if this session asked MAX_QUESTIONS_PER_HOUR questions in the last hour."""
    now = time.time()
    st.session_state.question_times = [t for t in st.session_state.question_times if now - t < 3600]
    return len(st.session_state.question_times) >= config.MAX_QUESTIONS_PER_HOUR


# ---------------------------------------------------------------------------
# Sidebar: upload documents, see what is loaded, API usage
# ---------------------------------------------------------------------------
def on_workspace_change() -> None:
    select_workspace(st.session_state.workspace_select)


def show_account_controls() -> None:
    """Who is signed in, sign out, and which of the account's workspaces is open."""
    st.caption(f"Signed in as **{safe_markdown(str(st.session_state.get('username', '')))}**")
    if st.button("Sign out", key="sign_out"):
        # Already ended on the server, or the API is unreachable: the local state is cleared either way.
        with contextlib.suppress(NotAuthenticated, LLMError):
            backend.logout(SESSION or "")
        # In SSO mode, prevent auto re-sign-in after explicit sign-out (SPEC-GAP-101).
        if config.SSO_MODE == "tailscale":
            clear_session_state()
            st.session_state.sso_signed_out = True
            st.rerun()
        restart_signed_out()
    st.session_state.workspace_select = WORKSPACE  # keep the box in step with the current workspace
    st.selectbox(
        "Workspace",
        options=OWNED,
        key="workspace_select",
        format_func=lambda w: f"Workspace {OWNED.index(w) + 1}",
        on_change=on_workspace_change,
    )
    if st.button("➕ New workspace", key="new_workspace"):
        try:
            select_workspace(backend.new_workspace(session=SESSION))
        except WorkspaceLimitReached as e:
            st.error(str(e))
        except NotAuthenticated:
            restart_signed_out("Your session has ended. Please sign in again.")
        else:
            st.rerun()
    st.divider()


with st.sidebar:
    if SESSION:
        show_account_controls()
    st.header("📄 Documents")
    upload_area = st.container()  # filled below, once we know the security setting

    st.subheader("🛡️ Security")
    required = config.DEFAULT_EXCLUDED_RISKS  # set by the administrator; users can't remove these
    st.caption(f"Always removed: {', '.join(required) or 'none'} risk sections (set by the administrator).")
    extra = st.multiselect(
        "Also remove",
        options=[r for r in ["HIGH", "MEDIUM", "LOW"] if r not in required],
        help="Uploaded documents are scanned for hidden prompt-injection attacks before they are indexed. "
        "You can make this stricter, but not weaker.",
    )
    excluded_risks = sorted(set(required) | set(extra), key=["HIGH", "MEDIUM", "LOW"].index)

    with upload_area:
        uploaded_files = st.file_uploader(
            "Upload PDFs",
            type="pdf",
            accept_multiple_files=True,
            key=f"uploader_{st.session_state.uploader_key}",
        )
        for uploaded_file in uploaded_files or []:
            process_upload(uploaded_file, excluded_risks)

    st.divider()
    files = backend_call("list_files")
    if files:
        st.caption("Your documents (private to this session):")
        for name in files:
            st.text(f"• {name}")
        if st.button("🗑️ Clear all documents"):
            backend_call("clear_documents")  # empties the workspace, keeps it (and its owner)
            st.session_state.processed_files = set()
            st.session_state.last_result = None
            st.session_state.scan_reports = {}
            st.session_state.files_added = 0
            st.session_state.uploader_key += 1  # also empty the upload box, so files aren't re-added
            st.rerun()
    else:
        st.caption("No documents yet.")

    st.divider()
    st.metric("API calls (since app started)", llm.get_call_count())

# ---------------------------------------------------------------------------
# Main area: ask a question, show the answer
# ---------------------------------------------------------------------------
st.title("🛡️ TrustRAG")
st.write("Ask questions about your PDFs. Answers come only from your documents, with page citations.")

key_problem = llm.missing_key_message()
if key_problem:
    st.error(key_problem)
    st.stop()  # nothing else works without a key

show_security_report()

# A form lets the user press Enter to submit.
with st.form("question_form"):
    question = st.text_input("Your question", placeholder="e.g. How many days of annual leave do I get?", max_chars=500)
    asked = st.form_submit_button("Ask")

if asked:
    if not question.strip():
        st.warning("Please type a question first.")
    elif backend_call("count") == 0:
        st.warning("Please upload at least one PDF first.")
    elif question_limit_reached():
        st.warning(f"You've asked {config.MAX_QUESTIONS_PER_HOUR} questions in the last hour. Please wait a while.")
    else:
        st.session_state.question_times.append(time.time())
        try:
            with st.spinner(
                "Searching your documents, writing an answer and fact-checking it (usually 5–15 seconds)..."
            ):
                st.session_state.last_result = backend_call("ask", question)
            st.rerun()  # re-run so the sidebar API counter shows the new number
        except LLMError as e:
            st.error(str(e))

result = st.session_state.last_result
if result:
    st.subheader("Answer")
    st.caption(
        f"Question: {safe_markdown(result['question'])} · answered and fact-checked in {result.get('seconds', '?')}s"
    )
    if is_refusal(result["answer"]):
        st.info(result["answer"])
    else:
        st.markdown(safe_markdown(result["answer"]))  # no images/links from the model

    show_verification(result.get("verification"))

    with st.expander(f"📚 Sources used ({len(result['chunks'])} chunks)"):
        for chunk in result["chunks"]:
            match = f"distance {chunk['distance']}" if chunk.get("distance") is not None else "keyword match"
            st.markdown(f"**{chunk['file_name']}, page {chunk['page']}** · {match}")
            st.text(chunk["text"])
            st.divider()
