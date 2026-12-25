"""Week summary with the person's own AI, run locally (`/__gittan/summarize`).

The web view sends the week's rows (date, project, hours, tag, title, and
optionally the session's evidence lines: commit messages, AI chat titles) to
`gittan serve`; this module builds a prompt and pipes it to a command the
person configured on this machine, for example ``ollama run llama3.2`` (fully
local) or ``claude -p`` (their own Claude account). The command comes from
local configuration only, never from the request. The data stays on the
machine only if the chosen command runs locally (Ollama); ``claude -p`` sends
the prompt to the person's own Claude account.

Configuration, first match wins:

- ``GITTAN_SUMMARIZE_CMD`` (environment), e.g. ``ollama run llama3.2``
- ``<gittan data dir>/summarize.json``: ``{"command": ["ollama", "run", "llama3.2"]}``

The prompt follows the house style of Gittan's hour reports: plain language,
hours per project with what was done, a short "also included" list, and a
reminder that tracked hours are a floor, not a ceiling. It holds no customer
names or private details; those come only from the rows sent with the request.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Optional

from core.config import gittan_data_dir

MAX_ROWS = 400
# Per row: what the session's events say (commit messages, AI chat titles, page
# titles). Capped so a busy week cannot blow the prompt up.
MAX_EVIDENCE_PER_ROW = 12
MAX_EVIDENCE_CHARS = 400  # room for the first sentences of a pull request description
MAX_EVIDENCE_TOTAL = 600
URL_RE = re.compile(r"https?://\S+")
TIMEOUT_S = 180

PROMPTS = {
    "sv": (
        "Du skriver en kort veckosammanfattning av arbetstid för en konsult som fakturerar timmar. "
        "Skriv på svenska, sakligt och utan hype, emojis eller utropstecken. Använd bara uppgifterna nedan; "
        "hitta aldrig på timmar, kunder eller arbete. Använd decimalkomma (1,5 h).\n"
        "Format:\n"
        "1. En mening med veckans totala timmar.\n"
        "2. 2–6 punkter i formen '- **Projekt (N h)**: vad som gjordes', grupperade per projekt, störst först.\n"
        "3. Vid behov 'I dessa timmar ingår även:' med korta punkter för mindre arbete.\n"
        "4. En rad 'Att granska:' om något ser udda ut (mycket långa dagar, rader utan projekt eller tagg).\n"
        "5. Sista raden: 'Spårad tid är ett golv, inte ett tak: lägg till tid utanför datorn (möten, mejl, telefon) innan du fakturerar.'\n"
        "Högst 160 ord."
    ),
    "en": (
        "You write a short weekly time-review summary for a consultant who bills hours. Plain English, "
        "no hype, no emojis. Use only the data below; never invent hours, clients or work.\n"
        "Format:\n"
        "1. One sentence with the week's total hours.\n"
        "2. 2-6 bullets '- **Project (N h)**: what was done', grouped by project, largest first.\n"
        "3. If useful, 'Also included:' with short bullets for smaller work.\n"
        "4. One line 'To review:' for anything odd (very long days, rows without project or tag).\n"
        "5. Last line: 'Tracked time is a floor, not a ceiling: add time spent away from the computer (meetings, mail, calls) before invoicing.'\n"
        "At most 160 words."
    ),
}

# ``"purpose": "invoice"``: the text a consultant puts on the invoice draft for
# the customer to read. Customer-facing, so no review notes or internal detail.
INVOICE_PROMPTS = {
    "sv": (
        "Du skriver fakturatext till en kund åt en konsult som fakturerar timmar. Kunden läser texten på fakturan. "
        "Skriv på svenska, sakligt och kort, utan hype, emojis eller utropstecken. Använd bara uppgifterna nedan; "
        "hitta aldrig på timmar eller arbete. Använd decimalkomma (1,5 h). Skriv inga belopp eller timpriser.\n"
        "Format:\n"
        "1. En rubrikrad: 'Konsultarbete <period>'.\n"
        "2. 2–6 punkter i formen '- Projekt (N h): vad som gjordes', i ett språk kunden förstår, störst först.\n"
        "3. Inga interna detaljer: inga filnamn, commit-id, verktygsnamn eller anteckningar om granskning.\n"
        "Högst 100 ord."
    ),
    "en": (
        "You write invoice text for a customer on behalf of a consultant who bills hours. The customer reads it on "
        "the invoice. Plain English, short, no hype or emojis. Use only the data below; never invent hours or work. "
        "Do not write amounts or rates.\n"
        "Format:\n"
        "1. A heading line: 'Consulting work <period>'.\n"
        "2. 2-6 bullets '- Project (N h): what was done', in words the customer understands, largest first.\n"
        "3. No internal detail: no file names, commit ids, tool names or review notes.\n"
        "At most 100 words."
    ),
}


EVIDENCE_NOTE = {
    "sv": (
        "Under vissa rader står 'Underlag:' med vad som syntes i arbetet (commit-meddelanden, texter från "
        "GitHub, AI-chattarnas titlar, sidtitlar). Använd underlaget för att beskriva vad som gjordes; citera det inte rakt av och "
        "skriv aldrig ut länkar, id:n eller tekniska fragment."
    ),
    "en": (
        "Some rows have 'Evidence:' lines with what was seen during the work (commit messages, text from "
        "GitHub, AI chat titles, page titles). Use them to describe what was done; do not quote them verbatim and never print links, ids "
        "or technical fragments."
    ),
}


def clean_evidence(raw: object) -> list[str]:
    """A row's evidence lines, cleaned and capped; raises SummarizeError on a bad shape."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(e, str) for e in raw):
        raise SummarizeError("evidence must be a list of strings")
    out: list[str] = []
    for item in raw:
        text = clean_cell(URL_RE.sub("", item), MAX_EVIDENCE_CHARS).strip(" —-")
        if text and text not in out:
            out.append(text)
        if len(out) >= MAX_EVIDENCE_PER_ROW:
            break
    return out


class SummarizeError(ValueError):
    """Bad request or no usable summarize command."""


def configured_command(data_dir: Optional[Path] = None) -> Optional[list[str]]:
    env = os.environ.get("GITTAN_SUMMARIZE_CMD", "").strip()
    if env:
        try:
            return shlex.split(env)
        except ValueError as exc:
            raise SummarizeError(f"GITTAN_SUMMARIZE_CMD cannot be read: {exc}") from exc
    path = (data_dir or gittan_data_dir()) / "summarize.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SummarizeError(f"{path.name} is not valid JSON: {exc}") from exc
    command = data.get("command") if isinstance(data, dict) else None
    if isinstance(command, str):
        try:
            command = shlex.split(command)
        except ValueError as exc:
            raise SummarizeError(f"{path.name}: command cannot be read: {exc}") from exc
    # An argument may be empty (`--tools ""`); the program may not.
    if not isinstance(command, list) or not command or not all(isinstance(p, str) for p in command) or not command[0]:
        raise SummarizeError(f'{path.name} needs {{"command": ["program", "arg", ...]}}')
    return command


def clean_cell(value: object, limit: int) -> str:
    return " ".join(str(value if value is not None else "").split())[:limit].replace("|", "/")


def build_prompt(body: dict) -> str:
    """Prompt text from the request body; raises SummarizeError on a bad body."""
    rows = body.get("rows")
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise SummarizeError(f"rows must be a list of 1-{MAX_ROWS} entries")
    language = body.get("language", "sv")
    if not isinstance(language, str) or language not in PROMPTS:
        raise SummarizeError("language must be sv or en")
    purpose = body.get("purpose", "week")
    if purpose not in ("week", "invoice"):
        raise SummarizeError("purpose must be week or invoice")
    prompts = INVOICE_PROMPTS if purpose == "invoice" else PROMPTS
    lines = []
    total = 0.0
    evidence_left = MAX_EVIDENCE_TOTAL
    for row in rows:
        if not isinstance(row, dict):
            raise SummarizeError("each row must be an object")
        hours = row.get("hours")
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 <= hours <= 24:
            raise SummarizeError("hours must be a number from 0 to 24")
        total += float(hours)
        lines.append(
            f"{clean_cell(row.get('date'), 10)} | {clean_cell(row.get('project'), 60)} | {float(hours):.2f}h | "
            f"{clean_cell(row.get('tag'), 20)} | {clean_cell(row.get('title'), 140)}"
        )
        for item in clean_evidence(row.get("evidence"))[:evidence_left]:
            lines.append(f"    {'Underlag' if language == 'sv' else 'Evidence'}: {item}")
            evidence_left -= 1
    period = clean_cell(body.get("range") or "", 80) or "this week"
    note = f"\n{EVIDENCE_NOTE[language]}" if evidence_left < MAX_EVIDENCE_TOTAL else ""
    return (
        f"{prompts[language]}{note}\n\nPeriod: {period}\nTotal: {total:.2f} h\n\n"
        "Time entries (date | project | hours | tag | title):\n" + "\n".join(lines) + "\n"
    )


def run_ai(prompt: str, data_dir: Optional[Path] = None) -> dict:
    """Run the configured command with ``prompt`` on stdin. Returns the bridge answer."""
    command = configured_command(data_dir)
    if command is None:
        return {
            "ok": False,
            "configured": False,
            "error": "No AI command configured. Set GITTAN_SUMMARIZE_CMD (e.g. 'ollama run llama3.2' or 'claude -p') "
            "or write ~/.gittan/summarize.json, then restart gittan serve.",
        }
    try:
        done = subprocess.run(command, input=prompt, capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except FileNotFoundError:
        return {"ok": False, "configured": True, "error": f"Command not found: {command[0]}"}
    except OSError as exc:
        return {"ok": False, "configured": True, "error": f"Could not run {command[0]}: {exc}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "configured": True, "error": f"{command[0]} took longer than {TIMEOUT_S} seconds"}
    text = done.stdout.strip()
    if done.returncode != 0 or not text:
        # `claude -p` prints its own errors, such as an expired sign-in, on stdout.
        reason = done.stderr.strip() or text or f"{command[0]} gave no output (exit code {done.returncode})"
        return {"ok": False, "configured": True, "error": reason[:2000]}
    return {"ok": True, "configured": True, "text": text, "engine": Path(command[0]).name}


def summarize(body: dict, data_dir: Optional[Path] = None) -> dict:
    """Week summary or invoice text for the rows in ``body``, from the configured command."""
    if configured_command(data_dir) is None:
        return run_ai("", data_dir)  # says how to configure one, before the rows are judged
    return run_ai(build_prompt(body), data_dir)
