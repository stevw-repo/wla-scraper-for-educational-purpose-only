"""Central configuration: hosts, the JSON API, auth, pacing, paths, selectors.

Westlaw Asia is an Angular SPA over a clean JSON REST API at
``launch.westlawasia.com/api/v1/``. Unlike the Lexis scraper this is hit
**directly** — there is no EZproxy host rewrite and no ``identityprofileid``.
Auth is Thomson Reuters OnePass + SAML (HKU as IdP); every API call carries an
``x-umu-token`` JWT read from the SPA's ``sessionStorage``.

Keeping everything that drifts (hosts, the token mechanics, selectors, pacing) in
one file means an SPA/markup change is a single-file edit.
"""

from pathlib import Path

# --- Paths ------------------------------------------------------------------
PKG_DIR = Path(__file__).resolve().parent          # the wla/ package
PROJECT_DIR = PKG_DIR.parent                        # project root (wla-scraper/)
OUTPUT_DIR = PROJECT_DIR / "output"                 # the Markdown/JSONL corpus
STATE_DIR = PROJECT_DIR / ".state"                  # operational state (not corpus)
PROFILE_DIR = STATE_DIR / "profile"                 # persistent Playwright user-data-dir
MANIFEST_PATH = STATE_DIR / "manifest.sqlite"
FAILURES_LOG = STATE_DIR / "failures.log"
SEEDS_FILE = PROJECT_DIR / "seeds.txt"              # one publication tocguid URL per line

# --- Host / API (DIRECT — not host-rewritten) -------------------------------
APP_HOST = "launch.westlawasia.com"
BASE_URL = f"https://{APP_HOST}"
API_BASE = f"{BASE_URL}/api/v1"
API_TOC = f"{API_BASE}/toc"                         # GET {API_TOC}/{guid}  (lazy, per-node)
API_DOC = f"{API_BASE}/documents"                   # GET {API_DOC}/{guid}
API_CIAM_CONFIG = f"{API_BASE}/ciam/config"

# SPA routes (what the browser address bar shows)
ROUTE_TOC_SEARCH = f"{BASE_URL}/search"            # ?tocguid={guid}
ROUTE_DOCUMENT = f"{BASE_URL}/document"            # /{guid}

# --- Auth: the x-umu-token (HS256 JWT, ~1h life) ----------------------------
# The Angular HTTP interceptor reads sessionStorage.getItem("token") and sends it
# as the `x-umu-token` header on every /api/v1 call. We do the same. Cloudflare /
# AWS-ALB cookies ride along automatically via the browser request context.
TOKEN_HEADER = "x-umu-token"
TOKEN_STORAGE_KEY = "token"                         # sessionStorage key
DISABLE_TRAIL_HEADER = "x-umu-disabletrail"         # SPA sends "false"; harmless to mirror
API_ACCEPT = "application/json, text/plain, */*"
TOKEN_SKEW_SECONDS = 120                            # treat token as dead within 2 min of exp

# Login entry: the HKU Library "Westlaw Asia" launch link (Primo link resolver).
# Navigating here runs HKU's institutional flow (IP / existing HKU session via
# lib.hku.hk/hkulauth → SAML) and lands authenticated on launch.westlawasia.com
# WITHOUT the OnePass credential UI. Stable per institution: package_service_id
# identifies Westlaw Asia in HKU's catalog. Set to BASE_URL to force the generic
# OnePass sign-in instead, or replace with your own library launch URL.
LOGIN_ENTRY_URL = (
    "https://julac-hku.primo.exlibrisgroup.com/view/action/uresolver.do"
    "?operation=resolveService&package_service_id=56128852880003414"
    "&institutionId=3414&customerId=3405&VE=true"
)

# Login / SSO host hints: a page whose URL contains any of these is NOT the
# authenticated app (we are mid-SSO or signed out). Kept specific to avoid
# false positives on app pages.
LOGIN_URL_HINTS = (
    "signon.thomsonreuters.com",     # OnePass sign-on
    "trtasso.thomson.com",           # SAML SP startSSO / ACS
    "lib.hku.hk/hkulauth",           # HKU IdP authenticate/redirect
    "ids.hku.hk",                    # HKU SSO credential page
    "/idp/", "shibboleth",
    "onepasslogin",                  # transient post-SSO landing before the app
)
# Block / challenge hints (substring match on a returned HTML challenge page).
BLOCK_TEXT_HINTS = (
    "attention required", "cloudflare", "are you a robot", "access denied",
    "request blocked", "rate limited", "unusual activity",
)
# Cookies the authed context is expected to carry (diagnostics/logging only).
EXPECTED_COOKIES = ("__cf_bm", "__cflb", "AWSALB", "AWSALBCORS", "site", "routesticky")

# --- GUID shape -------------------------------------------------------------
GUID_RE = r"I[0-9A-F]{32}"                          # 'I' + 32 uppercase hex

# --- Pacing (moderate, jittered, serial) ------------------------------------
REQUEST_DELAY_MIN = 2.0
REQUEST_DELAY_MAX = 4.0
NAV_TIMEOUT_MS = 45_000
API_TIMEOUT_MS = 45_000
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 3.0                            # seconds; * 2**attempt

# --- TOC crawl safety -------------------------------------------------------
TOC_MAX_DEPTH = 40                                  # hard recursion cap (cycle/runaway guard)
TOC_MAX_NODES = 200_000                             # global visited-node ceiling
# Multi-chunk document fetch (some infotypes split body into chunks).
CHUNK_PARAM_START = "startChunk"
CHUNK_PARAM_END = "endChunk"

# --- Safeguards (off by default; stop-on-block always on) -------------------
MAX_PER_DAY: int | None = None
MAX_TOTAL: int | None = None
STOP_ON_BLOCK = True

# --- TOC source strategy ----------------------------------------------------
# "api"  → GET /api/v1/toc/{guid} (clean, fast; needs nodes_from_toc pinned to the
#          real JSON shape — see plugins/toc.py).
# "dom"  → render /search?tocguid={guid} and scrape the app-toc-browser anchors
#          (works without a captured TOC JSON; slower, more brittle).
# "auto" → try the API; if a node yields no usable children, fall back to DOM.
TOC_SOURCE = "auto"
SEL_TOC_READY = "app-toc-browser, app-document-node"   # tree-present signal (DOM mode)
SEL_TOC_NODE = "app-document-node a[href*='/document/']"
SEL_TOC_EXPAND = "input.toc-browsing-checkbox"         # hidden expand toggles (DOM mode)
TOC_MAX_EXPAND_PASSES = 120
TOC_EXPAND_SETTLE_MS = 350

# --- Parser behaviour -------------------------------------------------------
MD_HEADING_STYLE = "ATX"          # markdownify heading style ('#')
RELINK_CROSSREFS = False          # unwrap <xref> to text (no local relinking yet)
WLA_PARANUM_STYLE = "bold"        # <h6> "1.010" -> **1.010**  ("heading" | "drop")
STRIP_NAV = True                  # drop prev/next nav block (keep guids as metadata)
PREFER_FOOTNOTE_BLOCK = True      # use fulltext.footnotes block; fall back to inline text

# --- Westlaw content markup (verified against captured document bodies) ------
SEL_BODY_ITEM = "div.item"
SEL_PARA_NUMBER = "h6"
SEL_FNOTE_INLINE = "fnote[type='popup']"     # inline marker; carries its own text
SEL_FNOTE_DEF = "fnote[type='footnotes']"    # definition anchor; text in next span.fnbody
SEL_FNOTE_BODY = "span.fnbody"
SEL_XREF = "xref"                            # cross-ref / prev-next (tuuid attr)
SEL_NAV_BLOCK = "p.text-center"              # only removed when it contains i.provision
SEL_NAV_PREV_ICON = "i.provision.previous"
SEL_NAV_NEXT_ICON = "i.provision.next"

# --- Output records ---------------------------------------------------------
# infotype (e.g. "hk-commonlaw") is a Westlaw content-set tag, NOT a jurisdiction
# (the Singapore Companies Act is tagged hk-commonlaw). Resolve jurisdiction from
# the publication instead: explicit JURISDICTION wins, else a substring map, else
# the default. Keep `infotype` as its own field so the truth is recoverable.
JURISDICTION: str | None = None
JURISDICTION_BY_PUBLICATION = {
    "Companies Act": "Singapore",
    "Law and Practice of Construction Contracts": "Singapore",
    "Essential Criminal Law": "Singapore",
}
JURISDICTION_DEFAULT = "Asia (Westlaw)"
