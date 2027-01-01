"""The card program: one run writes one card for each item of the run record to the board of the local Gitea server.

    ontofactory crew --repo PATH

A card is an issue in the repository ontofactory/<[crew] repository>. card() computes it from the item alone: a title,
a body whose first line names the item, one stage label, the label needs/person while a person must act, and open or
closed. run() lists the issues once, finds the card of each item by the first line of its body, and sends what
differs, each write in a call of its own. A card that equals the computed card costs no call. The names that start
with stage/ and the name needs/person are the program's, so it takes each label of these names off that it does not
want. It sends no PUT of labels: a PUT sets the labels of a card to the names of its list that the server knows, so it
takes each label of a person off the card.

A run sends no call while the kill switch, runner.STOP_FILE, exists, or while another holder has the shift lease or
the checkout lease. It holds both leases until its work on the items ends, and it writes its run line after that. At
RUN_LIMIT_S after its start it starts no item and no call. CALL_LIMIT_S limits each socket operation of a call, not a
whole call. A call with no answer and the status 401 end the run. Each other answer to a call of an item that is not
the wanted one fails that item, and the run goes on with the next item. An answer to a call of the list that is not
the wanted one fails the list, and the run ends with no write.

The program reads the run record with the runner's loader, and it does not read the factory log. It writes one file,
its log crew.log in the folder of the token file: one line for each call, one for each failed item and one for the
run. It does not make that folder. No line holds the token, its Basic pair, a header or the body of an answer.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from contextlib import ExitStack, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from .. import config as config_mod
from ..engine import gitea
from . import runner as runner_mod
from . import shift
from .checkout_lease import CheckoutBusy, checkout_lease
from .model import STAGES, Item, load

CALL_LIMIT_S = 10  # of each socket operation of a call, not of a whole call
RUN_LIMIT_S = 90  # from the start of a run: at this time or later the run starts no item and no call
_ITEM_LINE = "item: "  # the first line of a body is this and the item id: a card is found by it
_LAST_LINE = "ontofactory crew writes this text, and writes it again when it differs. Put a note in a comment."
_ID = re.compile("[A-Za-z0-9_][A-Za-z0-9_.-]*")  # each id that the runner takes has this form
_STOP = "STOP is set"


class Card(NamedTuple):
    """The card of one item as the program wants it on the board."""

    title: str
    body: str
    labels: tuple[str, ...]  # the stage label, then needs/person when the card needs it
    state: str  # open or closed


class _Failed(Exception):
    """The work on one item failed. The text says what failed. The run goes on with the next item."""


class _Ended(Exception):
    """The run ends before its last item. The text is the reason."""


class _Refused(Exception):
    """The client refused a call: its call() raised a ValueError and left no record in its list of calls, so nothing
    went out. The text is the client's. It is a kind of its own, so that no other ValueError is taken for a
    refusal."""


def _plain(text: str) -> str:
    """text as one line that the server stores as it was sent: a NUL is a space, a character that UTF-8 cannot hold
    is ?, and each run of white space is one space, with none at the ends."""
    return " ".join(text.replace("\x00", " ").encode("utf-8", "replace").decode("utf-8").split())


def first_line(text: str) -> str:
    """The part of text before its first line break, with the white space at its ends cut. A person who edits a body
    in a browser can leave CR LF line ends there, so a CR ends the line too."""
    return re.split("[\r\n]", text, maxsplit=1)[0].strip()


def card(item: Item) -> Card:
    """The card of item, from the item alone. Raises ValueError for an item that gets no card: one whose id is not
    of the runner's form, which could come back from the server in another form and get a new card at each run, and
    one with a field of another type than the record's contract, which the loader does not check."""
    if not isinstance(item.id, str) or not _ID.fullmatch(item.id):
        raise ValueError("the item id is not of the form that the runner takes")
    if not (isinstance(item.title, str) and isinstance(item.issue_url, str) and isinstance(item.metrics, dict)
            and (item.pr_url is None or isinstance(item.pr_url, str))
            and (item.route is None or isinstance(item.route, dict))):
        raise ValueError("the item has a field of the wrong type")
    # the server cuts a title of more than 255 bytes by a rule of its own, and an edit adds a comment to the card
    title = _plain(f"{item.id} {item.title}").encode("utf-8")[:255].decode("utf-8", "ignore").rstrip()
    verify = item.stage("verify")
    verified = item.metrics.get("verified_sha") if verify and verify.status == "passed" else None
    lines = [_ITEM_LINE + item.id]
    for name, value in (("GitHub issue", item.issue_url), ("GitHub pull request", item.pr_url),
                        ("verified head", verified)):
        if isinstance(value, str) and (value := _plain(value)):
            lines.append(f"{name}: {value}")
    human = item.done("route") and (item.route or {}).get("lane") == "human"  # the first line of Runner.pending
    at = "route" if human else next((name for name in STAGES if not item.done(name)), STAGES[-1])
    stage = item.stage(at)
    status = stage.status if stage else None
    person = human or status in ("failed", "running") or (status == "waiting" and at in shift.PERSON)
    closed = not human and all(item.done(name) for name in STAGES)
    return Card(title, "\n".join([*lines, _LAST_LINE]),
                (gitea.STAGE_LABEL + at, *([gitea.PERSON_LABEL] if person else [])), "closed" if closed else "open")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _labels(value: object) -> bool:
    """Whether value is a list of labels as the server gives them: each an object with a name and an id."""
    return isinstance(value, list) and all(
        isinstance(label, dict) and isinstance(label.get("name"), str) and _whole(label.get("id")) for label in value)


_FIELDS = (  # the fields of a card that the program reads, in the order in which it checks them
    ("number", _whole),
    ("title", lambda value: isinstance(value, str)),
    ("body", lambda value: value is None or isinstance(value, str)),
    ("state", lambda value: value in ("open", "closed")),
    ("content_version", _whole),
    ("labels", _labels),
)


def _fault(row: object) -> str | None:
    """What keeps row from being a card of the server, as the end of a sentence, or None for a row that is one."""
    if not isinstance(row, dict):
        return "is no object"
    return next((f"has no usable {name}" for name, usable in _FIELDS if name not in row or not usable(row[name])),
                None)


class _Board(gitea.Gitea):
    """The client of one run. Each call of the run goes through call(), the pages of the list too."""

    timeout = CALL_LIMIT_S

    def __init__(self, token: str, repo: Path, age: Callable[[], float]) -> None:
        super().__init__(token)
        self.repo, self.age = repo, age  # age() gives the seconds since the start of the run
        self.log = None  # the program's log, which run() opens after the token is read
        self.item: str | None = None  # the name of the item whose calls go out; None for the calls of the list

    def mask(self, text: str) -> str:
        """text with *** for each occurrence of the token and of its Basic pair."""
        for secret in (self._token, self._basic):
            text = text.replace(secret, "***")
        return text

    def plain(self, text: str, limit: int = 200) -> str:
        """text as a part of a line: through the mask, then as one line, then cut to limit characters. The name of an
        item, a <what>, a <reason> and the text of an error go through this function before they go into a line,
        each where it is not fixed text of the program. So such a part holds no token, also when the run record
        holds one."""
        return _plain(self.mask(text))[:limit]  # the mask before the cut: a token that crosses it would stay in part

    def say(self, text: str) -> None:
        """One line of the program's log, written and flushed now: a run that the shift kills leaves its lines. The
        whole line goes through the mask before the write, because the path of a call and the name of the checkout
        folder do not go through plain()."""
        line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {self.repo.name}: {text}\n"
        self.log.write(self.mask(line))
        self.log.flush()

    def in_time(self) -> None:
        """Reads the clock, and ends the run at its limit: from then on it starts no item and no call."""
        if self.age() >= RUN_LIMIT_S:
            raise _Ended(f"the limit of {RUN_LIMIT_S} s")

    def call(self, method: str, path: str, body: dict | None = None, basic: bool = False) -> tuple[int, object]:
        """The client's call, which is not sent while STOP is set or at the limit of the run, with its line in the
        log. Four kinds of call have no line: one that STOP held back, one that the limit held back, one that the
        client refused, which is a ValueError of the client's call() that left no record in its list of calls, and
        one that an interrupt ended, because an interrupt is no Exception. Each other call has its line before this
        returns or raises an Exception, unless the write of that line raises an error: that error then comes out of
        this function. Where the client's call() raised, the line has a dash for the status, also for a ValueError
        after the client recorded the call, and after the write of the line the error goes on as it is."""
        if runner_mod.STOP_FILE.exists():
            raise _Ended(_STOP)
        self.in_time()
        whom = "" if self.item is None else f" for {self.item}"
        recorded = len(self.calls)
        try:
            status, data = super().call(method, path, body, basic)
        except Exception as exc:
            if isinstance(exc, ValueError) and len(self.calls) == recorded:  # a refusal: nothing went out, no line
                raise _Refused(str(exc)) from None
            self.say(f"{method} {path} -{whom}")  # a call with no answer has a dash, and so has each other error
            raise
        self.say(f"{method} {path} {status}{whom}")
        return status, data

    def send(self, wanted: int, method: str, path: str, body: dict | None = None) -> object:
        """One call of an item: the data of an answer with the wanted status. The status 401 is the answer to a
        token that the server does not know, so it ends the run. Each other status fails the item."""
        status, data = self.call(method, path, body)
        if status == 401:
            raise _Ended("the server refused the token (status 401)")
        if status != wanted:
            raise _Failed(f"{method} {path}: status {status}")
        return data


def _write(board: _Board, base: str, want: Card, found: dict | None) -> str:
    """Sends what differs between found, the card on the board, and want: `made`, `changed` or `as they were`.
    The state edit to open comes first and the one to closed last, so the other edits go to an open card, and a label
    that the server lacks does not keep the card of a restarted item closed."""
    before = len(board.calls)
    made = found is None
    if made:
        found = board.send(201, "POST", f"{base}/issues", {"title": want.title, "body": want.body})
        if fault := _fault(found):
            raise _Failed(f"the answer to POST {base}/issues {fault}")
    issue = f"{base}/issues/{found['number']}"
    if found["state"] == "closed" and want.state == "open":
        board.send(201, "PATCH", issue, {"state": "open"})
    if found["body"] != want.body:  # with the version of the read: a 409 says that the card changed since
        board.send(201, "PATCH", issue, {"body": want.body, "content_version": found["content_version"]})
    if found["title"] != want.title:
        board.send(201, "PATCH", issue, {"title": want.title})
    labels = found["labels"]
    if lacks := [name for name in want.labels if name not in {label["name"] for label in labels}]:
        labels = board.send(200, "POST", f"{issue}/labels", {"labels": lacks})
        if not _labels(labels):
            raise _Failed(f"the answer to POST {issue}/labels "
                          + ("has no usable labels" if isinstance(labels, list) else "is no list"))
        # the server drops a name that it does not know and still answers 200
        if lacks := [name for name in lacks if name not in {label["name"] for label in labels}]:
            raise _Failed(f"the server has no label {lacks[0]}: run tools/gitea_setup.py")
    # a wanted name that a person took off between the list and the POST has no id here: the next run adds it again
    keep = {min((label["id"] for label in labels if label["name"] == name), default=None) for name in want.labels}
    for extra in sorted({label["id"] for label in labels if label["id"] not in keep and (
            label["name"].startswith(gitea.STAGE_LABEL) or label["name"] == gitea.PERSON_LABEL)}):
        board.send(204, "DELETE", f"{issue}/labels/{extra}")
    if found["state"] == "open" and want.state == "closed":
        board.send(201, "PATCH", issue, {"state": "closed"})
    return "made" if made else "changed" if len(board.calls) > before else "as they were"


def _three(names: list[str]) -> str:
    """The first three names of a list, and the count of the rest."""
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _steps(repo: Path, name: str, board: _Board) -> tuple[str, int]:
    """Steps 4 to 10 of a run, under both leases from the time that it has them: the run line and the exit code."""
    if runner_mod.STOP_FILE.exists():
        return f"{_STOP}: no call", 0
    with shift.lease() as held, ExitStack() as leases:
        if not held:
            return "the shift lease is taken: no call", 0
        try:  # only the taking: a CheckoutBusy that comes from inside the work is no taken lease
            leases.enter_context(checkout_lease(repo))
        except CheckoutBusy:
            return "the checkout lease is taken: no call", 0
        try:
            items = load(repo / runner_mod.RECORD_FILE).items
        except Exception as exc:  # each Exception of the load: the loader and the JSON reader raise several kinds
            return f"the run record cannot be read: {type(exc).__name__}: {board.plain(str(exc))}: no call", 1
        ids = [item.id for item in items if isinstance(item.id, str) and _ID.fullmatch(item.id)]
        if twice := next((one for one in ids if ids.count(one) > 1), None):
            return f"the run record cannot be read: two items have the id {board.plain(twice, 80)}: no call", 1
        base = f"/repos/{gitea.ORG}/{name}"
        try:
            rows = board.pages(f"{base}/issues?state=all&type=issues")
        except _Ended as exc:
            return f"the list of cards ended: {exc}: no write", 0 if str(exc) == _STOP else 1
        except (gitea.GiteaError, _Refused) as exc:  # the client refuses a repository named statuses
            return f"the list of cards failed: {board.plain(str(exc))}: no write", 1
        if fault := next(filter(None, map(_fault, rows)), None):
            return f"the list of cards failed: a row of the list {fault}: no write", 1
        cards: dict[int, dict] = {}
        for row in rows:  # a card that a person makes while the run reads the pages puts one row on two pages
            cards.setdefault(row["number"], row)
        found: dict[str, dict] = {}
        for number in sorted(cards):  # of two cards with one first line, the lowest number is the card of the item
            found.setdefault(first_line(cards[number]["body"] or ""), cards[number])
        counts, failed, ended, stopped = dict.fromkeys(("made", "changed", "as they were"), 0), [], "", False
        for place, item in enumerate(items, 1):
            # an id that is empty as a part of a line names no item, so such an item is named by its place too
            board.item = (board.plain(item.id, 80) if isinstance(item.id, str) else "") or f"item {place}"
            try:
                board.in_time()
                try:
                    want = card(item)
                except ValueError as exc:
                    raise _Failed(str(exc)) from None
                counts[_write(board, base, want, found.get(_ITEM_LINE + item.id))] += 1
            except _Failed as exc:
                what = board.plain(str(exc))
                failed.append(f"{board.item} ({what})")
                board.say(f"failed for {board.item}: {what}")
            except (_Ended, gitea.GiteaError) as exc:  # a GiteaError here is a call with no answer
                stopped = str(exc) == _STOP
                ended = f"; ended at {board.item}: {board.plain(str(exc))}; {len(items) - place + 1} items not done"
                break
        owned = {found[line]["number"] for item in items
                 if isinstance(item.id, str) and (line := _ITEM_LINE + item.id) in found}
        alone = sorted(number for number, row in cards.items() if row["state"] == "open" and number not in owned and (
            first_line(row["body"] or "").startswith(_ITEM_LINE)
            or any(label["name"].startswith(gitea.STAGE_LABEL) for label in row["labels"])))
        said = f"{len(items)} items: " + ", ".join(f"{count} {kind}" for kind, count in counts.items())
        if failed:
            said += f", {len(failed)} failed: " + _three(failed)
        said += ended
        if alone:
            said += "; open cards with no item: " + _three([f"#{number}" for number in alone])
        return said, 0 if not failed and (not ended or stopped) else 1


def run(repo: Path, config: config_mod.Config, clock: Callable[[], float] = time.monotonic) -> tuple[str, int]:
    """One run for the checkout repo with its loaded config: (one line that says what the run did, the exit code).
    Raises ValueError, with no call and no log line, while [crew] repository is empty or the token file of crew-board
    gives no token: cli.main prints its text and exits 2."""
    start = clock()
    if not config.crew.repository:
        raise ValueError("[crew] repository is empty: the card program is off")
    folder = config_mod.GITEA_DIR  # looked up now, so that the tests' fixture moves it
    try:  # the setup tool writes the token and one line feed
        token = (folder / "crew-board.token").read_text(encoding="utf-8").strip()
        board = _Board(token, repo, lambda: clock() - start)
    except (OSError, ValueError):  # never the value, and no part of it
        raise ValueError(f"no token of crew-board in {folder}: run tools/gitea_setup.py") from None
    try:
        board.log = open(folder / "crew.log", "a", encoding="utf-8", errors="replace")
    except OSError:
        return f"the log crew.log in {folder} cannot be opened: no call", 1
    try:
        try:
            said, code = _steps(repo, config.crew.repository, board)
        except Exception as exc:  # the type alone: the program does not know what the text of the error holds
            said, code = f"the run failed: {type(exc).__name__}", 1
        with suppress(Exception):  # an error from this write changes neither the line nor the code
            board.say(f"run: {said}")
    finally:
        with suppress(Exception):  # an error from the close does not either
            board.log.close()
    return said, code
