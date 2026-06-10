"""Background worker that owns the Playwright session and runs scrape jobs.

Sync Playwright must live on a single thread, so ALL browser work happens here.
HTTP handlers never touch the session — they only enqueue commands / set flags
(thread-safe) and read :meth:`ScrapeWorker.snapshot`.

The publication's table of contents is shown as a LAZY TREE: the root's children
load on selecting a publication; any node with children can be expanded on demand
(one ``/api/v1/toc`` call). The user ticks specific nodes (chapters, or whole
sub-trees) and scrapes them. Scraping a node fetches its document(s) and expands
chapter-index docs into their section docs; output is saved per chapter.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque

from .. import config
from ..core import urls
from ..core.exceptions import SessionExpired
from ..core.kernel import create_default_kernel
from ..core.models import Document, split_number_heading
from ..core.session import WlaSession
from ..plugins.runner import RunControls

_BUSY = {"logging_in", "listing", "scraping", "paused", "stopping"}


class WorkerControls(RunControls):
    """Routes runner hooks to the worker (events → state/log; pause/stop → flags)."""

    def __init__(self, worker: "ScrapeWorker"):
        super().__init__(session=worker.session)
        self.w = worker

    def stopped(self) -> bool:
        return self.w._stop.is_set()

    def wait_if_paused(self) -> None:
        was_paused = False
        while self.w._pause.is_set() and not self.w._stop.is_set():
            if not was_paused:
                self.w._set(activity="paused")
                was_paused = True
            time.sleep(0.3)
        if was_paused and not self.w._stop.is_set():
            self.w._set(activity="scraping")

    def reauth(self) -> None:
        try:
            self.session.ensure_token_fresh()
        except SessionExpired:
            self.w._login_loop("session expired — sign in again in the browser window")

    def event(self, kind: str, **data) -> None:
        self.w._on_event(kind, data)


class ScrapeWorker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.session: WlaSession | None = None
        self.kernel = None
        self.controls: WorkerControls | None = None
        self._q: queue.Queue = queue.Queue()
        self._pause = threading.Event()
        self._stop = threading.Event()
        self._login_confirm = threading.Event()
        self._shutdown = threading.Event()
        self._lock = threading.RLock()
        self._pending = False          # a guarded job is queued-but-not-finished
        self._log: deque[str] = deque(maxlen=300)
        # --- TOC tree state (guarded by _lock) ---
        self._nodes: dict[str, dict] = {}       # toc_guid -> node
        self._root_order: list[str] = []        # root child toc_guids (order)
        self._child_order: dict[str, list[str]] = {}   # parent toc_guid -> child order
        self._state = {
            "logged_in": False,
            "activity": "idle",
            "publication": None,
            "publication_url": None,
            "root_tocguid": None,
            "current": "",
            "overall": {"done": 0, "failed": 0, "total": 0, "title": None},
            "pacing": {"min": config.REQUEST_DELAY_MIN, "max": config.REQUEST_DELAY_MAX},
        }

    # --- thread-safe API for the HTTP handlers ----------------------------

    def submit(self, cmd: str, **kw) -> None:
        self._q.put((cmd, kw))

    def busy(self) -> bool:
        with self._lock:
            return self._pending or self._state["activity"] in _BUSY

    def try_reserve(self) -> bool:
        """Atomically claim the worker for a guarded job. Returns False if one is
        already queued/running. Closes the gap between the busy-check and the job
        actually starting (the worker flips `activity` only on dequeue)."""
        with self._lock:
            if self._pending or self._state["activity"] in _BUSY:
                return False
            self._pending = True
            return True

    def release(self) -> None:
        """Drop a reservation that was claimed but not submitted (validation fail)."""
        with self._lock:
            self._pending = False

    def pause(self) -> None:
        self._pause.set()

    def resume(self) -> None:
        self._pause.clear()

    def stop(self) -> None:
        self._stop.set()
        self._pause.clear()

    def confirm_login(self) -> None:
        self._login_confirm.set()

    def set_pacing(self, mn: float, mx: float) -> None:
        mn = max(0.0, float(mn))
        mx = max(mn, float(mx))
        config.REQUEST_DELAY_MIN, config.REQUEST_DELAY_MAX = mn, mx
        self._set(pacing={"min": mn, "max": mx})
        self._log_line(f"pacing set to {mn:g}–{mx:g}s")

    def snapshot(self) -> dict:
        with self._lock:
            st = {k: (dict(v) if isinstance(v, dict) else v)
                  for k, v in self._state.items()}
            st["tree"] = self._visible_rows_locked()
            st["log"] = list(self._log)
            st["paused"] = self._pause.is_set()
            st["can_confirm_login"] = self._state["activity"] == "logging_in"
        return st

    def _visible_rows_locked(self) -> list[dict]:
        """Flatten the tree (DFS) into visible rows; callers hold _lock."""
        rows: list[dict] = []

        def emit(guid: str) -> None:
            n = self._nodes.get(guid)
            if not n:
                return
            rows.append({
                "nodeid": n["toc_guid"], "label": n["label"], "depth": n["depth"],
                "has_children": n["has_children"], "expanded": n["expanded"],
                "loaded": n["loaded"], "is_doc": bool(n["doc_guid"]),
                "done": n.get("done", 0), "failed": n.get("failed", 0),
                "total": n.get("total"), "status": n.get("status", "not started"),
            })
            if n["expanded"]:
                for c in self._child_order.get(guid, []):
                    emit(c)

        for g in self._root_order:
            emit(g)
        return rows

    # --- worker thread ----------------------------------------------------

    def run(self) -> None:
        self.session = WlaSession(headless=False)
        self.kernel = create_default_kernel(session=self.session)
        self.controls = WorkerControls(self)
        while not self._shutdown.is_set():
            try:
                cmd, kw = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._dispatch(cmd, kw)
            except Exception as exc:  # noqa: BLE001 — never let a job kill the worker
                self._log_line(f"error in {cmd}: {type(exc).__name__}: {exc}")
            finally:
                self._stop.clear()
                self._pause.clear()
                with self._lock:
                    self._state.update(activity="idle", current="")
                    if self._q.empty():
                        self._pending = False   # release once no more guarded work queued

    def _dispatch(self, cmd: str, kw: dict) -> None:
        if cmd == "login":
            self._login_loop("sign in to Westlaw Asia in the browser window")
        elif cmd == "publication":
            self._set_publication(kw["url"])
        elif cmd == "expand":
            self._expand_node(kw["nodeid"])
        elif cmd == "collapse":
            self._collapse_node(kw["nodeid"])
        elif cmd == "scrape_all":
            self._scrape_nodes(list(self._root_order))
        elif cmd == "scrape_selected":
            self._scrape_nodes(kw.get("nodeids") or [])
        elif cmd == "scrape_node":
            self._scrape_nodes([kw["nodeid"]])
        elif cmd == "retry":
            self._do_retry(kw.get("nodeid"))
        elif cmd == "build":
            self._build()

    def _login_loop(self, reason: str) -> None:
        # remember what we were doing: a mid-scrape reauth must NOT report "idle"
        # (that would unblock the busy-guard and disable Pause/Stop in the UI).
        with self._lock:
            prior = self._state["activity"]
        resume = prior if prior in ("scraping", "paused") else "idle"
        self._set(activity="logging_in")
        self._log_line(reason)
        self._login_confirm.clear()
        self.session.begin_login()
        authed = False
        while not self._shutdown.is_set():
            if self.session.is_authed():
                authed = True
                break
            if self._login_confirm.is_set():
                break
            time.sleep(1.0)
        self._login_confirm.clear()
        if not authed:
            authed = self.session.is_logged_in()
        self._set(logged_in=authed, activity=resume)
        self._log_line("login confirmed" if authed
                       else "could not confirm login — please try Log in again")

    # --- TOC tree ---------------------------------------------------------

    def _set_publication(self, url: str) -> None:
        if not self.session.is_authed():
            self._login_loop("sign in to load the publication")
        self._set(activity="listing")
        self._log_line("loading publication TOC …")
        toc = self.kernel["toc"]
        toc.publication = None
        tocguid = urls.parse_seed(url).get("tocguid")
        if not tocguid:
            self._set(activity="idle")
            self._log_line("not a publication TOC URL (need …/search?tocguid=…)")
            return
        children = self._list_children(tocguid)
        with self._lock:
            self._nodes = {}
            self._child_order = {}
            self._root_order = []
            for c in children:
                self._nodes[c.toc_guid] = self._new_node(c, parent=None, depth=0)
                self._root_order.append(c.toc_guid)
            self._state.update(publication=toc.publication or "(publication)",
                               publication_url=url, root_tocguid=tocguid)
        self._apply_manifest_counts()
        self._set(activity="idle")
        self._log_line(f"{len(children)} top-level entries in "
                       f"{self._state['publication']}")

    def _expand_node(self, toc_guid: str) -> None:
        with self._lock:
            node = self._nodes.get(toc_guid)
            loaded = node and node["loaded"]
            depth = node["depth"] if node else 0
        if not node or not node["has_children"]:
            return
        if not loaded:
            if not self.session.is_authed():
                self._login_loop("sign in to expand the table of contents")
            self._set(activity="listing")
            children = self._list_children(toc_guid)
            with self._lock:
                order = []
                for c in children:
                    self._nodes[c.toc_guid] = self._new_node(c, parent=toc_guid,
                                                             depth=depth + 1)
                    order.append(c.toc_guid)
                self._child_order[toc_guid] = order
                self._nodes[toc_guid]["loaded"] = True
                self._nodes[toc_guid]["expanded"] = True
            self._apply_manifest_counts()
            self._set(activity="idle")
        else:
            with self._lock:
                self._nodes[toc_guid]["expanded"] = True

    def _collapse_node(self, toc_guid: str) -> None:
        with self._lock:
            if toc_guid in self._nodes:
                self._nodes[toc_guid]["expanded"] = False

    def _list_children(self, toc_guid: str):
        toc = self.kernel["toc"]
        try:
            return toc.list_children(toc_guid)
        except SessionExpired:
            self.controls.reauth()
            return toc.list_children(toc_guid)

    @staticmethod
    def _new_node(c, parent, depth) -> dict:
        return {"toc_guid": c.toc_guid, "doc_guid": c.doc_guid, "label": c.label,
                "has_children": c.has_children, "parent": parent, "depth": depth,
                "loaded": False, "expanded": False,
                "done": 0, "failed": 0, "total": None, "status": "not started"}

    # --- scraping ---------------------------------------------------------

    def _scrape_nodes(self, toc_guids: list[str], only_failed: bool = False) -> None:
        if not toc_guids:
            self._log_line("nothing selected")
            return
        if not self.session.is_authed():
            self._login_loop("sign in to scrape")
        runner = self.kernel["runner"]
        self._set(activity="scraping")
        for g in toc_guids:
            if self.controls.stopped():
                break
            self.controls.wait_if_paused()
            if self.controls.stopped():
                break
            with self._lock:
                node = self._nodes.get(g)
                label = node["label"] if node else g
            if not node:
                continue
            self._set(activity="scraping", current=f"harvesting {label} …")
            self._log_line(f"▶ {label}")
            try:
                entries = self._entries_for_node(node)
            except Exception as exc:  # noqa: BLE001
                self._log_line(f"harvest failed for {label}: {exc}")
                continue
            runner.scrape_documents(entries, self.controls, only_failed=only_failed)
            self._apply_manifest_counts()

    def _entries_for_node(self, node: dict) -> list[Document]:
        """The entry Documents to feed the runner for a selected tree node:
        a doc node → itself (the runner expands a chapter index into sections);
        a pure container → its doc-bearing TOC descendants."""
        pub = self._state["publication"]
        if node["doc_guid"]:
            number, heading = split_number_heading(node["label"])
            return [Document(
                guid=node["doc_guid"], publication=pub,
                chapter=heading or node["label"], number=number, heading=heading,
                hierarchy=self._ancestor_labels(node), toc_guid=node["toc_guid"],
                source_url=urls.build_document_url(node["doc_guid"]),
                ord=0, is_branch=node["has_children"])]
        toc = self.kernel["toc"]
        try:
            return toc.walk(node["toc_guid"], publication=pub)
        except SessionExpired:
            self.controls.reauth()
            return toc.walk(node["toc_guid"], publication=pub)

    def _ancestor_labels(self, node: dict) -> list[str]:
        """Labels of a node's doc-bearing ancestors (root→parent) for breadcrumbs,
        mirroring walk()'s rule of skipping pure structural containers."""
        labels: list[str] = []
        with self._lock:
            cur = self._nodes.get(node.get("parent")) if node.get("parent") else None
            guard = 0
            while cur and guard < 50:
                if cur["doc_guid"]:
                    labels.append(cur["label"])
                cur = self._nodes.get(cur.get("parent")) if cur.get("parent") else None
                guard += 1
        labels.reverse()
        return labels

    def _do_retry(self, nodeid: str | None) -> None:
        if nodeid:
            self._scrape_nodes([nodeid], only_failed=True)
            return
        with self._lock:
            nids = [g for g, n in self._nodes.items() if n.get("failed")]
        if not nids:
            self._log_line("no failures to retry")
            return
        self._scrape_nodes(nids, only_failed=True)

    def _build(self) -> None:
        runner = self.kernel["runner"]
        stats = self.kernel["writer"].compile_jsonl(runner.manifest.done_records())
        self._log_line(f"built corpus: {stats['records']} records across "
                       f"{stats.get('chapters', 0)} chapter file(s)")

    # --- event handling + state -------------------------------------------

    def _on_event(self, kind: str, data: dict) -> None:
        if kind == "section":
            self._set(current=data["label"], overall={
                "done": data["done"], "failed": data["failed"],
                "total": data["total"], "title": data.get("title")})
            self._log_line(f"✓ {data.get('title')}: {data['label'][:70]}")
        elif kind == "fail":
            self._log_line(f"✗ {data.get('title')}: {data.get('label', '')[:48]} — "
                           f"{data.get('error', '')[:80]}")
        elif kind == "info":
            self._log_line(data.get("msg", ""))
        elif kind == "done":
            self._log_line(f"finished: {data['done']} written, {data['failed']} "
                           f"failed, {data['skipped']} skipped")

    def _apply_manifest_counts(self) -> None:
        """Update per-node progress from the manifest (keyed by chapter heading).
        Runs on the worker thread; mutates node fields under the lock."""
        tc = self.kernel["runner"].manifest.title_counts()
        with self._lock:
            for n in self._nodes.values():
                head = split_number_heading(n["label"])[1] or n["label"]
                c = tc.get(head)
                if c:
                    n.update(done=c["done"], failed=c["failed"], total=c["total"],
                             status=self._status_of(c["done"], c["failed"], c["total"]))

    @staticmethod
    def _status_of(done: int, failed: int, total) -> str:
        if not total:
            return "in progress" if (done or failed) else "not started"
        if total - done - failed <= 0:
            return "complete" if failed == 0 else "has failures"
        return "in progress" if (done or failed) else "not started"

    def _set(self, **kw) -> None:
        with self._lock:
            self._state.update(kw)

    def _log_line(self, msg: str) -> None:
        if not msg:
            return
        with self._lock:
            self._log.append(f"{time.strftime('%H:%M:%S')}  {msg}")
