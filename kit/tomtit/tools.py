"""Task-scoped tools. Only environment.exec runs commands, inside the task."""

import ast
import asyncio
import base64
import json
import re
import shlex
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from urllib.parse import parse_qsl, unquote, urlsplit

from .browser import SITE_PAGE, actions_of, browse
from .constraints import absent, violations
from .gui import FINISH, SCREEN, Gui, gui_scope
from .ledger import LEDGER, tidy, times_asked

TOOLS = [{"type": "function", "function": {
    "name": "run_shell",
    "description": "Run one Python command in the task. Provide Python source directly "
                   "or use a python3 heredoc. Plain data variables (lists, dicts, text, numbers, dates) are "
                   "kept for later calls. Functions are not, keep those with save_as.",
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string"},
        "save_as": {"type": "string", "description": "Remember this successful Python block under a short name."},
        "use": {"type": "array", "items": {"type": "string"},
                "description": "Run previously saved blocks in order before this command."}},
                   "required": ["command"], "additionalProperties": False},
}}]

VIEW = {"type": "function", "function": {
    "name": "view_image",
    "description": "Inspect an input image or one PDF page visually. Use the absolute path from the inventory. The last two "
                   "pictures stay visible, earlier ones are replaced by notes of what they show.",
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string"}, "page": {"type": "integer", "minimum": 1},
        "original": {"type": "boolean", "description": "Show the picture again although its notes exist, to check a detail."}},
        "required": ["path"], "additionalProperties": False},
}}
READ_IMAGES = {"type": "function", "function": {
    "name": "read_images",
    "description": "Read up to 8 pictures or scanned PDF pages in one step. Each is transcribed on its own and the text of all is "
                   "returned. Use this first when several pictures matter, and view_image only to check a detail yourself.",
    "parameters": {"type": "object", "properties": {
        "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8,
                  "description": "Absolute paths. For a page of a PDF add # and its number, such as /app/files/scan.pdf#2."},
        "look_for": {"type": "string", "description": "What to pay attention to, such as handwritten corrections or totals."}},
        "required": ["paths"], "additionalProperties": False},
}}
MAX_PAGES = 40  # pages read by one web_read call
FILES = "/tmp/tomtit-files/"  # attachments downloaded from the task site
WHEELS = Path(__file__).parent / "wheels"
TEXTCODEC = (Path(__file__).parent / "textcodec.py").read_text(encoding="utf-8")  # also runs in the task
VARIABLES = (Path(__file__).parent / "variables.py").read_text(encoding="utf-8")
TEXTS = (".pdf", ".txt", ".csv", ".xml")
IMAGES = (".png", ".jpg", ".jpeg", ".webp")
READ_PDF = {"type": "function", "function": {
    "name": "read_pdf",
    "description": "Read a PDF, TXT, CSV or XML in the input inventory, or an attachment via its observed URL.",
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string"}, "offset": {"type": "integer", "minimum": 0}},
        "required": ["path"], "additionalProperties": False},
}}

WEB_READ = {"type": "function", "function": {
    "name": "web_read",
    "description": "Read one or more listed local HTML pages with the task session. Follow visible links only. "
                   "Attachments are saved in the task and their path is reported.",
    "parameters": {"type": "object", "properties": {
        "urls_from": {"type": "string", "description": "Instead of urls: the name of a list of full URLs that a script "
                                                       f"kept. Reads the next {MAX_PAGES} unread ones."},
        "urls": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_PAGES,
                 "description": f"Up to {MAX_PAGES} full URLs seen on earlier pages. Pick the ones the task needs."},
        "offset": {"type": "integer", "minimum": 0},
        "all_pages": {"type": "boolean", "description": "With the one url of a list that is split into numbered pages: read all its "
                                                        "pages into web_pages in one step. Then filter them with run_shell."},
        "follow": {"type": "string", "description": f"Additionally read up to {MAX_PAGES} unread links from these pages whose path starts with this prefix, "
                                  "in page order. To read chosen links only, list them in urls."}},
        "additionalProperties": False},
}}
WEB_SUBMIT = {"type": "function", "function": {
    "name": "web_submit",
    "description": "Submit one observed POST form once. Supply visible field names and string values. "
                   "The tool preserves hidden fields. Check the resulting page before proceeding.",
    "parameters": {"type": "object", "properties": {
        "form": {"type": "integer"}, "fields": {"type": "object", "additionalProperties": {"type": "string"}},
        "repeat": {"type": "string", "description": "Only if the task asks for the very same submission several times: "
                                                    "the exact words of the task that say so."}},
        "required": ["form", "fields"], "additionalProperties": False},
}}


@dataclass
class Web:
    start: str
    writable: bool
    links: set = field(default_factory=set)
    visited: set = field(default_factory=set)
    forms: list = field(default_factory=list)
    submitted: set = field(default_factory=set)
    questioned: set = field(default_factory=set)  # submissions refused once for the model to confirm
    files: dict = field(default_factory=dict)
    pending: int = 0  # form that still has to confirm the last submission
    shells: set = field(default_factory=set)  # pages that are empty without JavaScript
    browser: bool = False  # a page was seen that needs the browser, or has controls outside its POST forms
    shown: str = ""  # page whose numbered controls the model saw last
    changed: int = 0  # requests of the last browser step that the site accepted
    task: str = ""  # the instruction
    unsure: set = field(default_factory=set)  # submissions with an unknown outcome, which may still be under way
    reread: bool = False  # the site was read since the last submission that went wrong
    unresolved: int = 0  # submissions whose outcome is still unknown, according to the log in the task container
    outcomes: list = field(default_factory=list)  # accepted, refused, unsent, failed or unknown, for every submission of both tools

    linked: Counter = field(default_factory=Counter)  # link -> number of pages read that show it

    def __post_init__(self):
        self.links.add(self.start)

    def saw(self, page):
        """Register a page that was read, and its links."""
        if page["url"] not in self.visited:
            self.linked.update(set(page["links"]))
        self.visited.add(page["url"])
        self.links.update(page["links"])

    def reconciled(self, answer, read):
        """Take over what the log in the task container knows after a step. Returns a note for the model."""
        self.reread = self.reread or read
        self.unresolved = answer.get("unresolved", 0)
        found = answer.get("found") or []
        return (("\n[The submission with the unknown outcome was saved: its values are in a new row of " + " ".join(dict.fromkeys(found))
                 + ". Do not send it again.]" if found else "")
                + ("\n[" + str(self.unresolved) + " submission(s) with an unknown outcome. " + UNRESOLVED + "]" if self.unresolved and read else ""))

    def unread_menu(self):
        """Pages that most of the pages read link to, but that were never read. Pages that end the session are left out."""
        often = max(3, 2 * len(self.visited) / 3)
        return sorted(u for u, n in self.linked.items() if n >= often and u not in self.visited and u.split("#")[0] not in self.files
                      and not re.search(r"log-?out|sign-?out|dang-?xuat|thoat|đăng xuất", unquote(u), re.I))


def web_scope(instruction):
    if re.search(r"\.gui_token|DISPLAY\s*=|xdotool|chromium|màn hình|desktop|\bGUI\b|browser|gui\.local",
                 instruction, re.I):
        raise ValueError("GUI tasks require a separate driver")
    urls = set(re.findall(r"https?://[\w./:?-]+", instruction))
    if not urls and "/app/.session" not in instruction:
        return None
    if len(urls) != 1 or "/app/.session" not in instruction:
        raise ValueError("Expected a single task URL and session")
    start = urls.pop().rstrip(".,")
    parts = urlsplit(start)
    if parts.scheme != "http" or parts.netloc not in {
        "shop.local:8080", "mail.local:8080", "erp.local:8080"
    }:
        raise ValueError("Unsupported web origin")
    writable = bool(re.search(r"trả lời đúng|gửi thư|gửi đúng|hãy xử lý|cập nhật|duyệt|lập phiếu|tạo đơn",
                              instruction, re.I))
    if re.search(r"không tạo, sửa|chỉ đọc|chỉ tra cứu|read.only|không (?:được )?(?:sửa|thay đổi) .*trên trang",
                 instruction, re.I):
        writable = False
    return Web(start, writable, task=instruction)


@dataclass(frozen=True)
class Contract:
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    web: Web | None = None
    roots: tuple[str, ...] = ()
    gui: Gui | None = None

    @property
    def scope(self):
        """Readable files, and folders ending in a slash."""
        return (self.roots or self.inputs) + ((FILES,) if self.web else ())

    @classmethod
    def parse(cls, instruction):
        gui = gui_scope(instruction)
        web = None if gui else web_scope(instruction)
        paths = dict.fromkeys(re.findall(r"/app/[\w-]+/[\w./-]*", instruction))
        inputs, outputs = [], []
        for path in paths:
            path = path.rstrip(".,")
            parts = PurePosixPath(path).parts
            if (len(parts) < 3 or parts[2] in {"tests", "solution", "verifier", "agent"}
                    or any(p.startswith(".") for p in path.split("/"))):
                continue
            if parts[2] == "output":
                if re.search(r"\.[A-Za-z0-9]{1,5}$", path) or (path.endswith("/") and len(parts) > 3):
                    outputs.append(path)
            elif path.endswith("/") or PurePosixPath(path).suffix:
                inputs.append(path)
        if not outputs and not gui:  # a screen task may keep its answer inside the application
            raise ValueError("No supported explicit output path")
        return cls(tuple(inputs), tuple(outputs), web, gui=gui)

    def tools(self):
        tools = [SCREEN, FINISH] if self.gui else []
        if self.web:
            tools.append(WEB_READ)
            if self.web.writable:
                tools.append(WEB_SUBMIT)
            if self.web.browser:
                tools.append(SITE_PAGE)
        tools.extend(TOOLS)
        if self.web or any(p.lower().endswith(TEXTS) for p in self.inputs):
            tools.append(READ_PDF)
        if self.web or any(p.lower().endswith(IMAGES + (".pdf",)) for p in self.inputs):
            tools += [VIEW, READ_IMAGES]
        return tools


_WALK = """
from pathlib import Path
def walk(roots):
    found = []
    for name in roots:
        root = Path(name)
        for p in sorted(root.rglob('*')) if name.endswith('/') else [root]:
            if (p.is_file() and p.resolve() == p and not any(s.startswith('.') for s in p.parts)
                    and not any(c in str(p) for c in '\\r\\n')):
                found.append(str(p))
            if len(found) >= 2000:
                break
    return list(dict.fromkeys(found))
"""
_INVENTORY = "import json, sys" + _WALK + "print(json.dumps(walk(sys.argv[1:])))"
MODULES = ("openpyxl", "csv", "json", "datetime", "decimal", "math", "re", "collections", "pprint",
           "codecs", "itertools", "pathlib", "shutil", "tarfile", "gzip", "zipfile", "hashlib", "io",
           "unicodedata", "xml")


class _DropUnused(ast.NodeTransformer):
    """Remove imports of blocked modules that the code never refers to."""

    def __init__(self, tree):
        self.used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        self.changed = False

    def visit_Import(self, node):
        keep = [a for a in node.names if a.name.split(".")[0] in MODULES
                or (a.asname or a.name.split(".")[0]) in self.used]
        self.changed |= len(keep) != len(node.names)
        return ast.copy_location(ast.Import(names=keep), node) if keep else None

    def visit_ImportFrom(self, node):
        if (node.level or (node.module or "").split(".")[0] in MODULES
                or any(a.name == "*" or (a.asname or a.name) in self.used for a in node.names)):
            return node
        self.changed = True
        return None


# Characters of one script, of a script with its saved blocks, and bytes once quoted for the command line of the task
# container, where Linux takes at most 131072 bytes in one argument, this file's own wrapper included.
SCRIPT, SCRIPT_TOTAL, SCRIPT_BYTES = 24000, 36000, 90000


def validate(arguments):
    args = json.loads(arguments)
    if not isinstance(args, dict) or set(args) - {"command", "save_as", "use"}:
        raise ValueError("run_shell takes only command, save_as and use.")
    names = args.get("use", [])
    if not isinstance(names, list) or len(names) > 6:
        raise ValueError("use must be a JSON array of at most 6 saved block names.")
    for name in names + ([args["save_as"]] if "save_as" in args else []):
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,31}", name):
            raise ValueError("Block names need 1 to 32 letters, digits or underscores, starting with a letter.")
    if len(set(names)) != len(names):
        raise ValueError("Each saved block can appear only once in use.")
    if "command" not in args:
        raise ValueError("command is missing.")
    cmd = args["command"]
    if not isinstance(cmd, str) or not cmd or "\0" in cmd:
        raise ValueError("command must be a text with Python source.")
    if len(cmd) > SCRIPT:
        raise ValueError(f"The script has {len(cmd)} characters, {SCRIPT} are possible. Do not copy data into code: kept variables, "
                         "text_file(path) and pdf_text(path) hold it already. Split the rest with save_as and use.")
    block = re.fullmatch(r"python3\s*<<\s*['\"]?PY['\"]?\s*\n(.*?)\nPY", cmd.strip(), re.S)
    if block:
        code = block[1]
    elif cmd.strip().startswith("python3"):
        parts = shlex.split(cmd)
        if len(parts) != 3 or parts[:2] != ["python3", "-c"]:
            raise ValueError("Pass Python source directly in command.")
        code = parts[2]
    else:
        code = cmd.strip()
    tree = ast.parse(code)
    cleaner = _DropUnused(tree)
    tree = cleaner.visit(tree)
    if not tree.body:
        raise ValueError("The command has only comments or unused imports, so nothing would run. "
                         "Write statements, or call the other tool you need directly.")
    if all(isinstance(node, ast.Expr) and not isinstance(node.value, ast.Call) for node in tree.body):
        raise ValueError("The command has no effect. Write executable Python statements.")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [n.name for n in node.names] if isinstance(node, ast.Import) else [node.module]
            bad = [m or "." for m in modules if not m or m.split(".")[0] not in MODULES]
            if getattr(node, "level", 0) or bad:
                raise ValueError(f"Import not available: {', '.join(bad) or 'relative import'}. Use only "
                                 f"{', '.join(MODULES)}. pdf_text, input_files and web_pages need no import.")
        if isinstance(node, ast.Name) and node.id in {
            "eval", "exec", "compile", "getattr", "setattr", "globals", "locals", "vars", "breakpoint",
        }:
            raise ValueError(f"{node.id} is not available. Write the code directly.")
        if isinstance(node, (ast.Attribute, ast.Name, ast.alias)):
            name = getattr(node, "attr", getattr(node, "id", getattr(node, "name", "")))
            if (name.startswith("_") and name != "_") or name in {
                "os", "sys", "subprocess", "socket", "ctypes", "importlib", "builtins"}:
                raise ValueError(f"{name} is not available. System and private names are blocked.")
    if cleaner.changed:
        code = ast.unparse(ast.fix_missing_locations(tree))
        ast.parse(code)
    return code


async def prepare(environment, contract, deadline):
    # A named input file makes its folder readable. Annexes often sit beside it.
    roots = []
    for path in contract.inputs:
        parent = str(PurePosixPath(path).parent) + "/"
        roots.append(path if path.endswith("/") or parent == "/app/" else parent)
    roots = tuple(dict.fromkeys(roots))
    if roots:
        result = await execute(environment, _INVENTORY, roots, deadline)
        if result.return_code:
            raise RuntimeError("Unable to enumerate task inputs")
        contract = replace(contract, inputs=tuple(json.loads(result.stdout)), roots=roots)
    # Only fixed packages, installed inside the task. No model-supplied pip.
    packages = {}
    if contract.web or any(p.endswith(".xlsx") for p in contract.inputs + contract.outputs):
        packages["openpyxl"] = "openpyxl==3.1.5 et-xmlfile==2.0.0"
    if contract.web or any(p.lower().endswith(".pdf") for p in contract.inputs):
        packages["pypdfium2"] = "pypdfium2==4.30.0"
    if contract.gui or VIEW in contract.tools():
        packages["PIL"] = "pillow==11.3.0"
    if contract.web:
        packages["bs4"] = "beautifulsoup4==4.13.5 soupsieve==2.8 typing-extensions==4.15.0"
    if not packages:
        return contract
    limit = min(60, int(deadline - time.monotonic()))
    if limit < 1:
        raise TimeoutError("Dependency deadline reached")
    probe = ("python3 -I -B -c 'import sys; sys.path.insert(0, \"/tmp/tomtit-deps\"); "
             f"import {', '.join(packages)}' 2>/dev/null")
    pins = " ".join(packages.values())
    async with asyncio.timeout(limit):
        # Bundled wheels need no network. PyPI is only a fallback for another Python version.
        unpack = "false"
        if hasattr(environment, "upload_dir"):
            try:
                await environment.upload_dir(WHEELS, "/tmp/tomtit-wheels")
                unpack = " && ".join(
                    f"python3 -I -m zipfile -e /tmp/tomtit-wheels/{pin.split('==')[0].replace('-', '_')}-*.whl "
                    "/tmp/tomtit-deps" for pin in pins.split())
            except (OSError, RuntimeError):
                pass
        result = await environment.exec(
            command=f"{probe} || {{ {unpack} && {probe}; }} || "
                    "python3 -I -m pip --isolated install -q --no-input --no-cache-dir "
                    "--disable-pip-version-check --retries 1 --timeout 10 --only-binary=:all: "
                    "--index-url https://pypi.org/simple --target /tmp/tomtit-deps " + pins,
            cwd="/app", timeout_sec=limit,
        )
    if result.return_code:
        error = ((result.stdout or "") + (result.stderr or "")).lower()
        reason = next((s for s in ("no module named pip", "certificate", "timed out",
                                  "network", "no matching distribution") if s in error), "pip error")
        raise RuntimeError(f"Task dependency unavailable ({reason})")
    return contract


_VIEW = """
import base64, io, sys
from pathlib import Path
from PIL import Image, ImageOps
path = Path(sys.argv[1])
if not path.is_file() or path.resolve() != path or path.stat().st_size > 24_000_000:
    sys.exit('Invalid input')
if path.suffix.lower() == '.pdf':
    import pypdfium2 as pdf
    page = pdf.PdfDocument(path.read_bytes())[int(sys.argv[2])-1]
    image = page.render(scale=min(2, 1800/max(page.get_size()))).to_pil()
else:
    image = ImageOps.exif_transpose(Image.open(path))
image.thumbnail((1800,1800))
buf = io.BytesIO()
image.convert('RGB').save(buf, 'JPEG', quality=90)
print(base64.b64encode(buf.getvalue()).decode('ascii'))
"""


def readable(contract):
    return contract.inputs + (tuple(contract.web.files.values()) if contract.web else ())


def observed_attachment(contract, path):
    """The link for a file name that is not an input, if exactly one link seen on the task site has that name.
    Nothing is guessed: without such a link the result is None, and several of them are an error."""
    name = PurePosixPath(path).name if isinstance(path, str) else ""
    if not contract.web or path in readable(contract) or path in contract.web.links or not PurePosixPath(name).suffix:
        return None
    if "://" in path:  # a full address must have been seen exactly as given
        return None
    site = urlsplit(contract.web.start)
    found = sorted(link for link in contract.web.links if (parts := urlsplit(link)).scheme == site.scheme
                   and parts.netloc == site.netloc and name in
                   [PurePosixPath(unquote(parts.path)).name, *(v for _, v in parse_qsl(parts.query))])
    if len(found) > 1:
        raise ValueError(f"{len(found)} attachments are named {name}: " + " ".join(found[:5]) + ". Give the full address.")
    return found[0] if found else None


async def view_image(call, environment, contract, deadline, notes=None):
    """The picture, or the notes made from it when it was viewed before."""
    args = json.loads(call.function.arguments)
    if not isinstance(args, dict) or set(args) - {"path", "page", "original"}:
        raise ValueError("view_image takes only path, page and original.")
    path, page = args.get("path"), args.get("page", 1)
    if (link := observed_attachment(contract, path)) and link not in contract.web.files:
        raise ValueError(f"This is the attachment {link}. Open it with web_read first, then view it by that address.")
    path = link or path
    if contract.web and path in contract.web.files:
        path = contract.web.files[path]
    if (path not in readable(contract) or not path.lower().endswith(IMAGES + (".pdf",))
            or type(page) is not int or page < 1 or (page != 1 and not path.lower().endswith(".pdf"))):
        raise ValueError("view_image needs the exact path of an input image or PDF, and a page number for PDFs only.")
    if (note := (notes or {}).get(f"{path} page {page}")) and args.get("original") is not True:
        return f"Image {path} page {page} was viewed before. Notes made from it:\n{note}", None
    result = await execute(environment, _VIEW, [path, str(page)], deadline)
    data = (result.stdout or "").strip()
    if result.return_code or not data or len(data) > 4_000_000:
        raise ValueError("The image could not be opened, or the PDF has no such page.")
    jpeg = base64.b64decode(data, validate=True)
    if not (jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")):
        raise ValueError("Incomplete image")
    return f"Image {path} page {page}", "data:image/jpeg;base64," + data


# Text of one listed document, with the encoding or the limits of the extraction.
_READ = TEXTCODEC + """
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
if not path.is_file() or path.resolve() != path:
    sys.exit('Not a regular file.')
raw = path.read_bytes()
if raw.startswith(b'%PDF-') or sys.argv[1].lower().endswith('.pdf'):
    import pypdfium2 as pdf
    try:
        doc = pdf.PdfDocument(raw)
    except pdf.PdfiumError as error:
        sys.exit('PDF needs a password.' if 'assword' in str(error) else 'PDF is damaged or not a PDF.')
    pages = [page.get_textpage().get_text_bounded() for page in doc]
    doc.close()
    text, notes = '\\n'.join(pages), ' '.join(page_problems(pages))
else:
    text, notes = decode_text(raw)
    if notes == 'Encoding: UTF-8.':
        notes = ''
    if text is None:
        text = 'First bytes: ' + repr(raw[:300])
print(json.dumps({'text': text[:200000], 'notes': notes}))
"""


async def read_pdf(call, environment, contract, deadline):
    args = json.loads(call.function.arguments)
    if not isinstance(args, dict) or set(args) - {"path", "offset"}:
        raise ValueError("read_pdf takes only path and offset.")
    path, offset = args.get("path"), args.get("offset", 0)
    if not isinstance(path, str) or type(offset) is not int or offset < 0:
        raise ValueError("path must be a string and offset a whole number from 0.")
    if link := observed_attachment(contract, path):
        found = SimpleNamespace(function=SimpleNamespace(name="read_pdf", arguments=json.dumps({**args, "path": link})))
        text, ok = await web_action(found, environment, contract.web, deadline)
        return f"[{path} is not an input file. This is the attachment of that name: {link}]\n{text}", ok
    if contract.web and path in contract.web.links:
        return await web_action(call, environment, contract.web, deadline)
    if not path.lower().endswith(TEXTS):
        raise ValueError(f"read_pdf opens only {', '.join(TEXTS)} inputs. Use run_shell or view_image for other files.")
    if path not in readable(contract):
        return "Not an input file. Use an exact path from input_files or a full observed attachment URL.", False
    result = await execute(environment, _READ, [path], deadline)
    if result.return_code:
        reason = (((result.stdout or "") + (result.stderr or "")).strip().splitlines() or ["unknown error"])[-1][:200]
        return f"The document could not be read: {reason}", False
    document = json.loads(result.stdout)
    text, notes = document["text"].strip(), document["notes"]
    chunk = text[offset:offset + 6000]
    if len(text) > offset + 6000:
        chunk += f"\n[More text at offset={offset + 6000}]"
    if "Decoded as" in notes:
        notes += f" In run_shell, text_file('{path}') returns this decoded text, so no conversion table is needed there."
    if notes:
        chunk = f"[{notes}]\n" + chunk
    return chunk or "The file is empty.", bool(text) or not path.lower().endswith(".pdf")


# Page cache, written only by _WEB. One JSON line per page, so a stopped request keeps what it has
# read. A later line for the same page replaces the earlier one.
_PAGES = """
def load_pages():
    import json, os
    pages = {}
    if os.path.isfile('/tmp/tomtit-pages.json'):
        with open('/tmp/tomtit-pages.json', encoding='utf-8') as f:
            for line in f:
                try:
                    page = json.loads(line)
                    pages[page.pop('url')] = page
                except ValueError:  # blank, or cut off by a timeout
                    pass
    return pages
"""
_SEEN = _PAGES + """
import json
print(json.dumps([{'url': u, 'links': p.get('links', []), 'file': p.get('file')} for u, p in load_pages().items()]))
"""

# The session, hidden fields and response headers stay inside the task.
_WEB = _PAGES + LEDGER + """
import sys, urllib.request as http
start = time.monotonic()
from bs4 import BeautifulSoup
from pathlib import Path
request = json.loads(sys.argv[1])
origin = url.urlsplit(request['urls'][0])
POSTED = Path('/tmp/tomtit-posted')  # with hidden fields, so scripts cannot read it
cookie = Path('/app/.session').read_text().strip()
if not cookie.startswith('session=') or any(v in cookie for v in '\\r\\n'):
    sys.exit('Invalid session')
def allowed(address):
    target = url.urlsplit(address)
    return target.scheme == origin.scheme and target.netloc == origin.netloc
class Redirect(http.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl) or code not in (301, 302, 303):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)
opener = http.build_opener(http.ProxyHandler({}), Redirect)
def fetch(address, data=None):
    if not allowed(address):
        raise ValueError('Outside task origin')
    req = http.Request(address, data=data, headers={'Cookie': cookie})
    with opener.open(req, timeout=8) as response:
        body = response.read(10000001)
        kind = response.headers.get_content_type()
        if len(body) > (2000000 if kind == 'text/html' else 10000000):
            raise ValueError('Page too large')
        if kind != 'text/html':
            return response.geturl(), attachment(response, kind, body)
        return response.geturl(), BeautifulSoup(body, 'html.parser')
def suffix_of(kind, body):
    for start, suffix in ((b'%PDF-', '.pdf'), (b'\\x89PNG', '.png'), (b'\\xff\\xd8\\xff', '.jpg'), (b'\\x1f\\x8b', '.gz')):
        if body.startswith(start):
            return suffix
    if body[:4] == b'RIFF' and body[8:12] == b'WEBP':
        return '.webp'
    if body.startswith(b'PK'):
        import io, zipfile
        try:
            names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        except zipfile.BadZipFile:
            names = []
        return next((s for part, s in (('xl/', '.xlsx'), ('word/', '.docx'), ('ppt/', '.pptx'))
                     if any(n.startswith(part) for n in names)), '.zip')
    return {'text/csv': '.csv', 'text/plain': '.txt', 'application/json': '.json', 'text/xml': '.xml',
            'application/xml': '.xml'}.get(kind, '')
def attachment(response, kind, body):
    # The name the site gives: in the header, the path or a parameter such as ?name=list.pdf. The bytes stay as they are.
    parts = url.urlsplit(response.geturl())
    given = [response.headers.get_filename() or '', url.unquote(parts.path).split('/')[-1]]
    given += [value.split('/')[-1] for _, value in url.parse_qsl(parts.query)]
    name = next((n for n in given if re.search(r'\\.[A-Za-z][A-Za-z0-9]{1,4}$', n)), '')
    name = name or (given[0] or given[1] or 'attachment') + suffix_of(kind, body)
    original = name
    name = re.sub(r'[^\\w.-]', '_', name).lstrip('.') or 'attachment'
    folder = Path('/tmp/tomtit-files/')
    folder.mkdir(exist_ok=True)
    path = folder / name
    if path.exists() and path.read_bytes() != body:
        path = folder / (hashlib.sha256(body).hexdigest()[:8] + '_' + name)
    path.write_bytes(body)
    text = ''
    if body.startswith(b'%PDF-'):
        import pypdfium2 as pdf
        doc = pdf.PdfDocument(body)
        text = '\\n'.join(page.get_textpage().get_text_bounded() for page in doc)
        doc.close()
    elif kind.startswith('text/') or kind.endswith(('xml', 'json')):
        text = body.decode('utf-8-sig', 'replace')
    return {'file': str(path), 'name': original, 'text': text or 'No text. Use view_image for images and scans, or run_shell.'}
def fields(form):
    return [e for e in form.select('[name]') if e.name in ('textarea','select','input','button')
            and not e.has_attr('disabled') and e.get('type','').lower() not in ('hidden','password','file')]
def describe(address, page, posted=''):
    if isinstance(page, dict):
        return {'url':address, 'links':[], 'forms':[], 'tables':[], **page}
    tables = [[[' '.join(cell.stripped_strings) for cell in row.find_all(['th', 'td'])]
               for row in table.find_all('tr')] for table in page.find_all('table')]
    scripts = bool(page.select('script'))
    loose = any(not (form := e.find_parent('form')) or form.get('method','').lower() != 'post'
                for e in page.select('button,select,textarea,input:not([type=hidden])'))
    for tag in page.select('script,style,template,[hidden],input[type=hidden]'):
        if tag.name != 'input':
            tag.decompose()
    links = []
    for tag in page.select('a[href]'):
        link = url.urldefrag(url.urljoin(address, tag['href']))[0]
        if allowed(link) and link != address:
            links.append(link)
            tag.append(' [' + link + ']')
    forms = []
    for idx, form in enumerate(page.select('form')):
        if form.get('method','').lower() != 'post':
            continue
        action = url.urljoin(address, form.get('action',''))
        if not allowed(action):
            continue
        controls = {}
        for e in fields(form):
            values = [o.get('value',o.text) for o in e.select('option')]
            value = values or e.get('value',e.get('placeholder',''))
            if e['name'] in controls and (e.name == 'button' or e.get('type','').lower() in ('radio','checkbox','submit')):
                # Several buttons or choices share one name. All of them are shown, none is chosen here.
                before = controls[e['name']]
                value = (before if isinstance(before, list) else [before]) + [value]
            controls[e['name']] = value
        forms.append([address, idx, action, controls, posted])
    for tag in page.select('tr,li,p,br,h1,h2,h3,div'):
        tag.append('\\n')
    text = '\\n'.join(' '.join(row.split()) for row in page.get_text(' ').splitlines() if row.strip())
    return {'url':address, 'links':list(dict.fromkeys(links)), 'forms':forms, 'text':text, 'tables':tables,
            'shell': scripts and not links and not forms and len(text) < 300, 'loose': loose}
def value_of(e):
    if e.name == 'select':
        options = e.select('option')
        chosen = [o for o in options if o.has_attr('selected')] or options[:1]
        return chosen[0].get('value', chosen[0].text) if chosen else ''
    return e.text if e.name == 'textarea' else e.get('value', '')
def label_of(form, name, value):
    # Both spellings of a chosen option: lists show its label, requests carry its code.
    options = form.select('select[name="' + name.replace('"', '') + '"] option')
    return [value] + [o.text for o in options if o.get('value', o.text) == value]
def as_browser(form, supplied):
    # All fields a browser would send, so the same request is recognized whichever tool sends it.
    pairs = []
    for e in form.select('input[name],select[name],textarea[name]'):
        kind = e.get('type','').lower()
        if e['name'] in supplied or e.has_attr('disabled') or kind in ('submit','button','image','reset','file','password'):
            continue
        if kind not in ('radio','checkbox') or e.has_attr('checked'):
            pairs.append((e['name'], value_of(e) or ('on' if kind == 'checkbox' else '')))
    return pairs + list(supplied.items())
def submit():
    try:
        address, action, data, keys, entry = prepare_form()
    except Exception as error:  # nothing has left yet
        sys.exit('UNSENT ' + type(error).__name__ + ': ' + str(error)[:200])
    book(keys, outcome='unknown', **entry)
    try:
        return send(address, action, data, keys)
    except http.HTTPError as error:
        code, where = error.code, url.urldefrag(error.geturl() or '')[0]
        own, text = where == url.urldefrag(action)[0], words(error)
        outcome = 'refused' if 400 <= code < 500 and code != 408 and own else 'failed' if own and not_saved(code, text) else 'unknown'
        if outcome != 'unknown':
            book(keys, outcome=outcome)
        sys.exit(outcome.upper() + ' ' + str(code) + ' ' + text[:300])
    except http.URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            book(keys, outcome='unsent')
            sys.exit('UNSENT the site did not answer')
        raise
def words(error):
    # What the site says on an error page, without its menu.
    try:
        page = BeautifulSoup(error.read(200000), 'html.parser')
    except Exception:
        return ''
    for tag in page.select('script,style,title,nav,a'):
        tag.decompose()
    return ' '.join(page.get_text(' ').split()).replace(cookie, '').replace(cookie.partition('=')[2], '')
def prepare_form():
    address, idx, action, controls, posted = request['form']
    if posted:  # a page that only exists as the answer to a submission, such as a confirmation
        actual, page = address, BeautifulSoup((POSTED / posted).read_bytes(), 'html.parser')
    else:
        actual, page = fetch(address)
    form = page.select('form')[idx]
    if actual != address or form.get('method','').lower() != 'post' or url.urljoin(actual,form.get('action','')) != action:
        raise ValueError('Form changed')
    visible = {e['name'] for e in fields(form)}
    supplied = request['fields']
    if not set(supplied) <= visible or not set(supplied) <= set(controls):
        raise ValueError('Invalid fields')
    known = ' '.join(p.get('text', '') for p in load_pages().values()) + str(controls) + str(page)
    unseen = [c for c in request['codes'] if c.strip() not in known]
    if unseen:
        sys.exit('UNSEEN ' + ', '.join(unseen))
    # The same request again is a mistake, unless the record was changed to something else in between or the task asks for it.
    now = {e['name']: tidy(value_of(e)) for e in fields(form) if e['name'] in supplied}
    keys = [request['signature'], identity('POST', action, as_browser(form, supplied))]
    data = [(e['name'],e.get('value','')) for e in form.select('input[type=hidden][name]')]
    if before := earlier(keys):
        accepted = before['outcome'] == 'accepted'
        changed = accepted and before.get('before') not in (None, now) and any(v and v != tidy(supplied[k]) for k, v in now.items())
        more = resend(before) if request['reread'] else {}
        if not more and not changed and not (accepted and before.get('times', 1) < request['repeat']):
            sys.exit('DUPLICATE ' + before['outcome'] + ' ' + before.get('tool', '') + ' again' * bool(before.get('resent')))
        if not more:
            more = {'rows': {}}  # sent before, so a row with its values proves nothing
            store({k: e for k, e in sent().items() if not e.get('parent') or e['parent'] != before.get('answer')})
    else:
        values = [label_of(form, name, value) for name, value in supplied.items()]
        if not supplied:  # a confirmation carries the values of the submission before it
            values = next((e.get('sent', []) for e in sent().values() if posted and e.get('answer') == posted), [])
        more = {'sent': values, **traces(values, {u: p.get('tables', []) for u, p in load_pages().items()})}
    data.extend(supplied.items())
    return address, action, data, keys, {'tool': 'web_submit', 'before': now, 'parent': posted, **more}
def send(address, action, data, keys):
    supplied = request['fields']
    actual, page = fetch(action, url.urlencode(data).encode())
    book(keys, outcome='accepted')
    if isinstance(page, dict):
        return describe(actual, page)
    body = str(page).encode()
    name = hashlib.sha256(actual.encode() + body).hexdigest()
    POSTED.mkdir(mode=0o700, exist_ok=True)
    (POSTED / name).write_bytes(body)
    book(keys, answer=name)
    posted = name if actual == action else ''
    # A confirmation carries the same submission on: only buttons are left, and it goes to the same address or
    # holds the values just sent.
    sent = {v for v in supplied.values() if v.strip()}
    confirm = None
    for idx, form in enumerate(page.select('form')):
        held = {e.get('value','') for e in form.select('input[type=hidden]')}
        if (posted and form.get('method','').lower() == 'post' and held
                and all(e.name == 'button' or e.get('type','').lower() == 'submit' for e in fields(form))
                and (url.urljoin(actual, form.get('action','')) == action or sent and sent <= held)):
            confirm = idx
            break
    return {**describe(actual, page, posted), 'confirm': confirm}
pages, unread, failed, known, found = [], [], [], [], []
def keep(page):
    line = json.dumps(page, ensure_ascii=False)
    if cookie in line or cookie.partition('=')[2] in line:
        sys.exit('Session redacted')
    line = json.dumps({k: page[k] for k in ('url','text','links','tables','file') if k in page}
                      | {'forms': [{'action': f[2], 'fields': f[3]} for f in page['forms']]}, ensure_ascii=False)
    with open('/tmp/tomtit-pages.json', 'a', encoding='utf-8') as cache:
        cache.write('\\n' + line + '\\n')
    tables = page.pop('tables')
    if request.get('all_pages'):
        page['rows'], page['head'] = sum(len(t) for t in tables), max(tables, key=len)[0] if any(tables) else []
    pages.append(page)
def read(addresses):
    for address in addresses:
        if time.monotonic() - start > request.get('budget', 40):
            unread.append(address)
            continue
        try:
            page = describe(*fetch(address))
        except Exception:
            failed.append(address)
            continue
        if reconcile(page['url'], page['tables']):
            found.append(page['url'])
        if request.get('all_pages'):
            # The first page often has a second address. Its rows must not count twice.
            if page['tables'] and page['tables'] in known:
                continue
            known.append(page['tables'])
        keep(page)
try:
    prefix = request.get('follow')
    remaining = 0
    if 'form' in request:
        keep(submit())
    elif request.get('all_pages'):
        # Page by page along the links that the pages read so far show.
        base = request['urls'][0]
        def parts(link):
            found = url.urlsplit(link)
            return found[:3], dict(url.parse_qsl(found.query, keep_blank_values=True))
        def same_list(link):
            (place, query), (other, new) = parts(base), parts(link)
            changed = [k for k in query.keys() | new.keys() if query.get(k) != new.get(k)]
            return (place == other and len(changed) == 1 and new.get(changed[0], '').isdigit()
                    and query.get(changed[0], '1').isdigit())
        done, waiting = set(), [base]
        while waiting and len(done) < 150:
            address = waiting.pop(0)
            done.add(address)
            count = len(pages)
            read([address])
            if len(pages) > count:
                page = pages[-1]
                waiting += [link for link in page['links'] if same_list(link) and link not in done and link not in waiting]
                if count:
                    page.update(text=page['text'][:200], forms=[])
        remaining = len(waiting)
    elif prefix:
        # Slow list pages are not parsed again to find their links.
        cached = load_pages() if request['reuse'] else {}
        read([a for a in request['urls'] if a not in cached])
        listed = [link for a in request['urls'] if a in cached for link in cached[a]['links']]
        listed += [link for page in pages for link in page['links']]
        seen = set(load_pages())
        links = [link for link in dict.fromkeys(listed)
                 if url.urlsplit(link).path.startswith(prefix) and link not in seen]
        read(links[:request['limit']])
        remaining = len(links[request['limit']:])
        if not links and not pages:
            pages.append({'url': request['urls'][0], 'links': [], 'forms': [], 'text': 'No unread links match follow.'})
    else:
        read(request['urls'])
    if not pages:
        sys.exit('Nothing read')
    if unread or failed or remaining or found or unresolved():
        pages.append({'unread': unread, 'failed': failed, 'remaining': remaining, 'found': found, 'unresolved': unresolved()})
    print(json.dumps(pages, ensure_ascii=False))
except Exception:
    sys.exit('Web request failed')
"""


def list_pages(address, links):
    """Links to other pages of the same list: the same address, but one number in the query differs."""
    def parts(link):
        found = urlsplit(link)
        return found[:3], dict(parse_qsl(found.query, keep_blank_values=True))
    base, query = parts(address)
    found = {}
    for link in links:
        place, other = parts(link)
        changed = [k for k in query.keys() | other.keys() if query.get(k) != other.get(k)]
        if place == base and len(changed) == 1 and other.get(changed[0], "").isdigit() and query.get(changed[0], "1").isdigit():
            found[link] = int(other[changed[0]])
    return found


# One kept variable as JSON, if it is a list of strings.
_LIST = VARIABLES + """
import sys
with open('/tmp/tomtit-variables.json', encoding='utf-8') as f:
    value = load_variables(f.read())[0].get(sys.argv[1])
ok = isinstance(value, (list, tuple, set)) and all(isinstance(v, str) for v in value)
print(json.dumps(list(value) if ok else None))
"""


async def kept_urls(name, environment, web, deadline):
    if not isinstance(name, str) or not name.isidentifier():
        raise ValueError("urls_from must be the name of a kept variable.")
    result = await execute(environment, _LIST, [name], deadline)
    urls = json.loads(result.stdout) if not result.return_code else None
    if not urls:
        raise ValueError(f"No kept list of URL strings named {name}. Build it with run_shell first.")
    unread = [u for u in dict.fromkeys(urls) if u not in web.visited]
    if not unread:
        raise ValueError(f"All {len(urls)} pages of {name} are already in web_pages.")
    return unread


def check_payload(fields, form, required):
    """Compare the exact outgoing text with the stated requirements. Returns errors and questions."""
    errors, questions = [], []
    for value in fields.values():
        errors += violations(value, [r for r in required if r.source == "instruction"])
        questions += violations(value, [r for r in required if r.source != "instruction"])
    text = max(fields.values(), key=len, default="")
    stated = [r for r in required if r.source == "instruction"]
    if stated and ("\n" in text or len(text) > 120) and (missing := absent(text, stated)):
        questions.append("the text has no line labelled " + ", ".join(missing))
    return errors, questions


async def web_action(call, environment, web, deadline, required=()):
    args = json.loads(call.function.arguments)
    if not web or not isinstance(args, dict):
        raise ValueError("No website is available for this task." if not web else "Arguments must be a JSON object.")
    if call.function.name == "read_pdf":
        args = {"urls": [args["path"]], "offset": args.get("offset", 0)}
    posting = call.function.name == "web_submit"
    if posting:
        idx, fields = args.get("form"), args.get("fields")
        if not web.writable:
            raise ValueError("This task does not allow changes on the site.")
        if not {"form", "fields"} <= set(args) <= {"form", "fields", "repeat"} or not isinstance(fields, dict):
            raise ValueError('web_submit takes form (a number) and fields (an object), such as '
                             '{"form": 1, "fields": {"name": "value"}}.')
        if type(idx) is not int or not 1 <= idx <= len(web.forms):
            known = "; ".join(f"{i} on {f[0]} with {', '.join(f[3]) or 'no fields'}" for i, f in
                              list(enumerate(web.forms, 1))[-6:])
            raise ValueError(f"No form {idx}. Forms seen so far: {known or 'none'}. Read the page that shows the form.")
        form = web.forms[idx - 1]
        if unknown := set(fields) - set(form[3]):
            raise ValueError(f"Form {idx} has no field {', '.join(sorted(unknown))}. Its fields: {', '.join(form[3])}.")
        if wrong := [k for k, v in fields.items() if not isinstance(v, str)]:
            raise ValueError(f"Field values must be strings: {', '.join(wrong)}.")
        if len(json.dumps(fields)) > 8000:
            raise ValueError("The field values exceed 8000 characters.")
        repeat = times_asked(args.get("repeat"), web.task)
        signature = json.dumps([form[:3], form[4:], {k: tidy(v) for k, v in fields.items()}], sort_keys=True)
        if signature in web.unsure and not web.reread:
            raise ValueError(already_sent("unknown web_submit"))
        errors, questions = check_payload(fields, form, required)
        if errors:
            raise ValueError("Not sent. " + "; ".join(errors) + ".")
        confirmed = signature in web.questioned
        if questions and not confirmed:
            web.questioned.add(signature)
            raise ValueError("Not sent yet: " + "; ".join(questions) + ". Correct it. If it is right as it is, send the "
                             "same call again.")
        web.submitted.add(signature)
        # An e-mail address should come from the site or a document, not from memory. A code may follow from the
        # request, such as another size of a product, and the site checks it.
        codes = [] if confirmed else [v for v in fields.values() if re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", v.strip())]
        request = {"urls": [form[0]], "form": form, "fields": fields, "codes": codes, "signature": signature,
                   "repeat": repeat, "reread": web.reread}
    else:
        left = 0
        if "urls_from" in args:
            if "urls" in args:
                raise ValueError("Use either urls or urls_from.")
            unread = await kept_urls(args.pop("urls_from"), environment, web, deadline)
            args["urls"], left = unread[:MAX_PAGES], len(unread[MAX_PAGES:])
        urls = args.get("urls")
        if (set(args) - {"urls", "offset", "follow", "all_pages"} or type(args.get("all_pages", False)) is not bool or not isinstance(urls, list)
                or not all(isinstance(u, str) for u in urls)):
            raise ValueError('urls must be a JSON array of strings, and follow and offset are separate arguments, '
                             f'such as {{"urls": ["{web.start}"], "follow": "/path/"}}.')
        if not 1 <= len(urls) <= MAX_PAGES:
            raise ValueError(f"web_read takes 1 to {MAX_PAGES} URLs per call, not {len(urls)}. Split them.")
        if unseen := [u for u in urls if u not in web.links]:
            raise ValueError(f"{len(unseen)} of {len(urls)} URLs did not appear as a link on any page read so far: "
                             + " ".join(u[:200] for u in unseen[:3]) + ". Read the page that links to them first.")
        request = {"urls": urls}
        if args.get("all_pages"):
            if len(urls) != 1 or "follow" in args or rendered(web, urls[0]):
                raise ValueError("all_pages needs exactly one url of a list with numbered pages, and no follow. Lists that need a "
                                 "browser are loaded with web_page.")
            request["all_pages"] = True
        if any(rendered(web, u) for u in urls):
            return await read_rendered(args, environment, web, urls, left, deadline)
        if "follow" in args:
            prefix = args["follow"]
            if isinstance(prefix, str) and len(prefix) >= 2 and prefix[0] == prefix[-1] and prefix[0] in "\"'":
                prefix = prefix[1:-1]
            if isinstance(prefix, str) and prefix.startswith("http://"):
                parts = urlsplit(prefix)
                if parts.netloc != urlsplit(web.start).netloc or parts.query or parts.fragment:
                    raise ValueError("follow must stay on the task site and have no query.")
                prefix = parts.path
            if not isinstance(prefix, str) or not re.fullmatch(r"/[\w./-]{2,150}", prefix):
                raise ValueError("follow must be a path prefix of at least 3 characters, such as /orders/.")
            # After a site change the cached lists may be out of date.
            request.update(follow=prefix, limit=MAX_PAGES, reuse=not web.submitted)
    offset = args.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a whole number from 0.")
    # Large pages are slow to parse. Reading stops early enough to report what is still unread.
    limit = min(60, deadline - time.monotonic())
    request["budget"] = max(5, limit - 20)
    try:
        result = await execute(environment, _WEB, [json.dumps(request)], deadline, cap=30 if posting else 60)
    except TimeoutError:
        if not posting:
            return await recover(environment, web, request["urls"], deadline)
        result = None
    # The environment may return the message of a stopped script in either stream.
    message = (result.stdout or "") + (getattr(result, "stderr", None) or "") if result else ""
    if posting and result and result.return_code and "UNSEEN " in message:
        web.submitted.discard(signature)
        web.questioned.add(signature)
        raise ValueError(f"Not sent yet: {message.split('UNSEEN ', 1)[1].strip()[:300]} is not on the pages read so "
                         "far. Check it for a typing error. If it comes from the task or a document, it is fine: send the "
                         "same call again.")
    if posting and result and result.return_code:
        for outcome in ("DUPLICATE ", "UNSENT ", "REFUSED ", "FAILED "):
            if outcome not in message:
                continue
            reason = message.split(outcome, 1)[1].strip()[:350]
            if outcome == "DUPLICATE ":
                raise ValueError(already_sent(reason))
            web.submitted.discard(signature)
            web.outcomes.append(outcome.strip().lower())
            if outcome == "FAILED ":
                web.reread = False
                return (f"The site answered with an error and said that this was not saved (HTTP {reason}). Read the page again first. "
                        "If the change is still missing, the same call can be sent once more, but never a third time."), False
            if outcome == "UNSENT ":
                return f"Not sent: {reason}. Nothing changed on the site. Read the page with the form again.", False
            return (f"The site refused this submission (HTTP {reason}). It was not saved. Correct the values, or read the "
                    "page again."), False
    if posting:
        failed = result is None or bool(result.return_code)
        web.outcomes.append("unknown" if failed else "accepted")
        if failed:
            web.unsure.add(signature)
            web.reread, web.unresolved = False, max(1, web.unresolved)
        else:
            web.unsure.discard(signature)
    if result is None or result.return_code:
        said = message.split("UNKNOWN ", 1)[1].strip()[:350] if "UNKNOWN " in message else ""
        return ("POST outcome unknown" + (f" (HTTP {said})" if said else "") + ". Re-read the page before any further action. " + UNRESOLVED
                if posting else "Web read failed. Try a single observed page."), False
    pages = json.loads(result.stdout)
    rest = pages.pop() if "url" not in pages[-1] else {}
    note = web.reconciled(rest, read=not posting and len(rest.get("failed", [])) + len(rest.get("unread", [])) < len(request["urls"]))
    if not posting and left:
        rest["listed"] = left
    if shells := [p["url"] for p in pages if p.get("shell")]:
        web.shells.update(shells)
        web.visited.update(shells)
        web.browser = True
        return await read_rendered({}, environment, web, shells, left, deadline)
    if any(p.get("loose") for p in pages):
        web.browser = True
    summary = []
    web.pending = 0
    if request.get("all_pages"):
        for page in pages:
            web.saw(page)
        rows = sum(p.get("rows", 0) for p in pages)
        missing = rest.get("unread", []) + rest.get("failed", [])
        return (f"Read {len(pages)} pages of this list into web_pages, {rows} table rows in all, header rows included. "
                f"Columns: {pages[0].get('head')}. First page: {pages[0]['url']}, last page: {pages[-1]['url']}.\n"
                + pages[0]["text"][:1500]
                + (f"\n[Not read: {' '.join(missing[:20])}]" if missing else "")
                + (f"\n[{rest['remaining']} known pages of the list are still unread.]" if rest.get("remaining") else "")
                + "\n[Filter the rows of all pages with run_shell. Links to details can be read with web_read.]" + note), True
    for page in pages:
        web.saw(page)
        text = page["text"]
        if page.get("file"):
            web.files[page["url"]] = page["file"]
            named = "" if page["file"].endswith("/" + page.get("name", "")) else f" (named {page.get('name')} on the site)"
            text = f"Saved as {page['file']}{named}\n" + text
        if len(pages) > 1:
            text = text[:max(150, min(550, 7000 // len(pages)))]
        elif not offset and len(text) > 4000:
            text = (text[:1800] + "\n[Full page and tables cached. Inspect them using "
                    "web_pages in run_shell. Use follow for visible detail links.]\n" + text[-500:])
        summary.append(page["url"] + "\n" + text)
        if web.writable:
            for form in page["forms"]:
                if form not in web.forms:
                    web.forms.append(form)
                summary.append(f"POST form {web.forms.index(form)+1} {form[2]} {form[3]}")
                if page.get("confirm") == form[1] and posting:
                    web.pending = web.forms.index(form) + 1
        if len(pages) == 1 and not posting and (more := list_pages(page["url"], page["links"])):
            summary.append(f"[This list has more pages, up to number {max(more.values())}. To search or count in it, call web_read "
                           "with this url and all_pages true: one step reads all of them into web_pages.]")
        if page.get("loose") and len(pages) == 1:
            summary.append("[This page has controls outside a POST form, such as a search field. web_page can use them.]")
    text = "\n".join(summary)
    chunk = text[offset:offset+8000]
    if len(text) > offset+8000:
        chunk += f"\n[Truncated. Read with offset={offset+8000}]"
    chunk += unopened(web, pages)
    if rest.get("unread"):
        chunk += "\n[Out of time. Request these again: " + " ".join(rest["unread"]) + "]"
    if rest.get("remaining"):
        chunk += f"\n[{rest['remaining']} more unread links match follow. Repeat the call, or list only the needed URLs.]"
    if rest.get("listed"):
        chunk += f"\n[{rest['listed']} more unread URLs in the list. Repeat the call.]"
    if rest.get("failed"):
        chunk += "\n[Could not be read: " + " ".join(rest["failed"]) + "]"
    if web.pending:
        chunk += (f"\n[The site shows form {web.pending} to confirm this submission, so it is probably not saved yet. Compare the "
                  f"values above with the task. If they are right, submit form {web.pending} once, then read the record again.]")
    return f"Cached {len(web.visited)} pages in web_pages.\n" + chunk + note, True


# A record that is missing right after an error is no proof: a slow site may save it later.
UNRESOLVED = ("A record that is not there yet does not prove that nothing was saved, it can appear later. Do not send it again, also not "
              "with other words. Go on with the rest, then read the page again and report it as unclear if it is still missing.")


def already_sent(reason):
    """Refusal of a submission that is in the log. The reason is its outcome and the tool that sent it."""
    outcome, _, tool = reason.partition(" ")
    tool, _, again = tool.partition(" ")
    state = "the site accepted it" if outcome == "accepted" else "its outcome is unknown"
    if outcome == "failed":
        return ("Not sent. The site said that the same submission was not saved. " + ("It was already sent once more. Do not send it again, "
                "and report that the site did not save it." if again else "Read the page again before you send it once more."))
    if outcome == "unknown":
        return f"Not sent. The same was already sent{' with ' + tool if tool else ''}, and {state}. Read the record again. " + UNRESOLVED
    return (f"Not sent. The same was already sent{' with ' + tool if tool else ''}, and {state}. Read the record again to see "
            "its effect. Only if the task itself asks for the same submission several times, add repeat with its exact words.")


def unopened(web, pages):
    """Linked files of these pages that were not opened. A shortened page does not show its links."""
    files = [u for p in pages for u in p["links"] if u not in web.files and u.split("#")[0] not in web.files
             and re.search(r"\.(pdf|png|jpe?g|webp|xlsx|csv|txt|xml|docx|zip|json)$", unquote(u.split("#")[0]), re.I)]
    files = list(dict.fromkeys(files))
    return (f"\n[Linked files not opened yet, read them with web_read if the task needs them: {' '.join(files[:15])}"
            + (f" and {len(files) - 15} more" if len(files) > 15 else "") + "]") if files else ""


def rendered(web, address):
    """Whether this page only exists with JavaScript."""
    return address.split("#")[0] in web.shells


def shorten(page):
    """The page for the model. The full text is in web_pages, and controls in the part left out are still listed."""
    text = page["text"]
    if len(text) <= 6500:
        return text
    head, tail = text[:4500], text[-800:]
    left = [c for c in page["controls"] if c not in head and c not in tail]
    return (head + "\n[Part left out. The full text and tables are in web_pages.]\n" + tail
            + ("\nControls in the part left out: " + " ".join(left[:30])[:1500] if left else ""))


def register(web, answer, read=True):
    for page in answer["pages"]:
        web.saw(page)
    web.links.update(answer["extra"])
    if {"unknown", "failed"} & set(answer.get("outcomes", [])):
        web.reread = False
    return web.reconciled(answer, read and bool(answer["pages"]))


async def read_rendered(args, environment, web, urls, left, deadline):
    """web_read for pages that need JavaScript. Same rules: only links that were seen, nothing is changed."""
    prefix, note = args.get("follow"), ""
    if prefix is not None and (not isinstance(prefix, str) or len(prefix.strip("\"' ")) < 2):
        raise ValueError("follow must be the start of the links to read, as shown on the page.")
    plain = [u for u in urls if not rendered(web, u)]
    urls = [u for u in urls if rendered(web, u)]
    try:
        answer = await browse(environment, execute, web, urls, [], deadline)
        known = register(web, answer)
        if prefix:
            prefix = prefix.strip("\"' ")
            start = prefix if "://" in prefix else web.start.split("#")[0].rstrip("/") + "/" + prefix.lstrip("/")
            starts = (start, web.start.split("#")[0].rstrip("/") + "/#/" + prefix.lstrip("/#"))
            links = [u for p in answer["pages"] for u in p["links"]]
            links = [u for u in dict.fromkeys(links) if u.startswith(starts) and u not in web.visited and rendered(web, u)]
            if links:
                more = await browse(environment, execute, web, links[:MAX_PAGES], [], deadline)
                known = register(web, more) or known
                answer = {**more, "pages": answer["pages"] + more["pages"], "failed": answer["failed"] + more["failed"]}
                left += len(links[MAX_PAGES:])
            else:
                note = "\nNo unread links match follow."
    except TimeoutError:
        web.shown = ""
        return "Web read timed out. Request fewer pages.", False
    pages = answer["pages"]
    web.shown = pages[0]["url"] if len(pages) == 1 else ""
    if not pages:
        return "Could not be read: " + " ".join(answer["failed"]), False
    text = "\n".join(p["url"] + "\n" + (shorten(p) if len(pages) == 1 else p["text"][:max(150, min(550, 7000 // len(pages)))])
                     for p in pages) + note + unopened(web, pages)
    if len(pages) == 1 and any(c for c in pages[0]["controls"]):
        text += "\n[Numbered controls can be used with web_page.]"
    for name, urls in (("Request these again", answer["unread"] + plain), ("Could not be read", answer["failed"])):
        if urls:
            text += f"\n[{name}: " + " ".join(urls) + "]"
    if left:
        text += f"\n[{left} more unread pages. Repeat the call.]"
    return f"Cached {len(web.visited)} pages in web_pages.\n" + text + known, True


async def page_action(call, environment, web, deadline, required=()):
    """One browser step of the model: open a page, or use controls of the page it saw last."""
    args = json.loads(call.function.arguments)
    if not web or not web.browser or not isinstance(args, dict) or set(args) - {"url", "actions", "repeat"}:
        raise ValueError("web_page takes only url, actions and repeat, and only on sites that need a browser.")
    web.changed, actions, address = 0, actions_of(args.get("actions") or []), args.get("url")
    if address is not None and address not in web.links:
        raise ValueError("This address did not appear as a link on any page read so far. Read the page that links to it first.")
    if actions and address in (web.shown, None) and web.shown:
        address = None
    elif actions:
        raise ValueError("Open the page first without actions. Then use the control numbers it shows.")
    elif address is None and not web.shown:
        raise ValueError("Give the url of the page to open.")
    texts = {str(a["control"]): a["text"] for a in actions if a["do"] in ("fill", "select")}
    if texts:
        errors, questions = check_payload(texts, None, required)
        if errors:
            raise ValueError("Nothing was done. " + "; ".join(errors) + ".")
        signature = json.dumps([web.shown, texts], sort_keys=True)
        if questions and signature not in web.questioned:
            web.questioned.add(signature)
            raise ValueError("Nothing was done yet: " + "; ".join(questions) + ". Correct it. If it is right as it is, send "
                             "the same call again.")
    try:
        answer = await browse(environment, execute, web, [address] if address else [], actions, deadline,
                              times_asked(args.get("repeat"), web.task))
    except TimeoutError:
        web.shown = ""
        web.outcomes += ["unknown"] * bool(actions)
        web.reread, web.unresolved = web.reread and not actions, web.unresolved + bool(actions)
        return ("Timed out. The outcome is unknown. Open the page again and check it before any further action." if actions
                else "The page did not load in time."), False
    known = register(web, answer, read=bool(address) and not actions)
    web.changed = len(answer["changes"])
    web.outcomes += answer.get("outcomes", [])
    if not answer["pages"]:
        return "The page could not be opened.", False
    page = answer["pages"][-1]
    web.shown = page["url"]
    lines = [f"{answer['did']} of {len(actions)} actions done."] if actions else []
    lines += [answer["problem"]] if answer["problem"] else []
    lines += ["Sent: " + "; ".join(answer["changes"]) + "."] if answer["changes"] else []
    lines += ["Note: " + "; ".join(answer["notes"]) + "."] if answer["notes"] else []
    if answer["uncertain"]:
        lines.append("Open the record again before any further action. Do not repeat the save.")
    text = "\n".join([*lines, page["url"], shorten(page)]) + known
    return text, not answer["problem"] and not answer["uncertain"]


async def recover(environment, web, urls, deadline):
    """Register the pages and links that a stopped request had already read and cached."""
    result = await execute(environment, _SEEN, [], deadline)
    if result.return_code:
        return "Web read timed out. Request fewer pages.", False
    before = set(web.visited)
    for page in json.loads(result.stdout):
        web.saw(page)
        if page["file"]:
            web.files[page["url"]] = page["file"]
    unread = [u for u in urls if u not in web.visited - before]  # an old copy is not a new read
    text = f"Timed out. {len(web.visited)} pages are cached in web_pages and their links can be read with web_read."
    if unread:
        text += "\nNot read in this call: " + " ".join(unread)
    return text, len(web.visited) > len(before)


# Run inside the official container only. Limit accidental reads/writes even for
# dynamically assembled paths. openpyxl needs private scratch space to save.
_WRAPPER = TEXTCODEC + VARIABLES + "import os, sys, tempfile, json, shutil" + _PAGES + _WALK + """
scope, outputs = sys.argv[1].splitlines(), sys.argv[2].splitlines()
inputs = walk(scope)
web_pages = load_pages() if len(sys.argv) > 4 else {}
if any(p.endswith('.xlsx') for p in inputs + outputs):
    import openpyxl
if any(p.lower().endswith('.pdf') for p in inputs):
    import pypdfium2 as pdf
shutil._use_fd_functions = False  # keep full paths visible to the guard
def split(paths):
    return ({os.path.realpath(p) for p in paths if not p.endswith('/')},
            tuple(os.path.realpath(p) + '/' for p in paths if p.endswith('/')))
in_files, in_dirs = split(scope)
out_files, out_dirs = split(outputs)
parents = {os.path.dirname(p.rstrip('/')) for p in (*out_files, *out_dirs)}
def text_file(path):
    if path not in inputs:
        raise ValueError('Expected a listed input file')
    with open(path, 'rb') as f:
        text, notes = decode_text(f.read())
    if text is None:
        raise ValueError(notes)
    if notes != 'Encoding: UTF-8.':
        print('[' + path + ': ' + notes + ']')
    return text
def pdf_text(path):
    if path not in inputs or not path.lower().endswith('.pdf'):
        raise ValueError('Expected a listed PDF')
    with open(path, 'rb') as f:
        doc = pdf.PdfDocument(f.read())
    try:
        return '\\n'.join(page.get_textpage().get_text_bounded() for page in doc)
    finally:
        doc.close()
# Opened before the guard, which then keeps scripts away from it.
store = open('/tmp/tomtit-variables.json', 'a+', encoding='utf-8')
store.seek(0)
kept_before, warning = load_variables(store.read())
secrets = []
if os.path.isfile('/app/.session'):
    with open('/app/.session') as f:
        secrets = [f.read().strip().partition('=')[2]]
scratch = os.path.realpath(tempfile.mkdtemp())
tempfile.tempdir = scratch
libraries = tuple(os.path.realpath(p) + '/' for p in sys.path if p)
def writable(path):
    return (path == scratch or path.startswith((scratch + '/', *out_dirs)) or path in out_files
            or path + '/' in out_dirs)
def guard(event, args):
    if event == 'ctypes.create_string_buffer':  # PDFium text decoding
        return
    if event == 'open':
        path, _, flags = args
        if isinstance(path, int):
            return
        path = os.path.realpath(os.fsdecode(path))
        writing = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        if writable(path):
            return
        if not writing and (path in in_files or path.startswith((*in_dirs, *libraries))
                            and not os.path.basename(path).startswith('.')):
            return
        raise PermissionError('Path outside task contract')
    if event in ('os.listdir', 'os.scandir'):
        path = os.path.realpath(os.fsdecode(args[0] or '.'))
        if (writable(path) or path in parents or path == os.path.realpath('/app')
                or (path + '/').startswith((*in_dirs, *libraries))):
            return
        raise PermissionError('Folder outside task contract')
    if event in ('os.remove', 'os.rmdir', 'os.mkdir', 'os.rename', 'os.chmod', 'os.chown', 'os.utime',
                 'os.truncate'):
        paths = [os.path.realpath(os.fsdecode(p)) for p in args[:2 if event == 'os.rename' else 1]]
        if all(writable(p) or (event == 'os.mkdir' and p in parents) for p in paths):
            return
        raise PermissionError('Path outside task contract')
    if event.startswith(('subprocess.', 'socket.', 'ctypes.')) or event in (
        'os.system','os.exec','os.spawn','os.link','os.symlink','os.chdir','os.fork','os.posix_spawn'):
        raise PermissionError('Operation outside task contract')
sys.addaudithook(guard)
import codecs, csv, hashlib, io, itertools, math, re, unicodedata
fixed = {'pdf_text': pdf_text, 'text_file': text_file, 'input_files': tuple(inputs), 'web_pages': web_pages}
space = {'json': json, 'csv': csv, 're': re, 'math': math, 'io': io, 'collections': collections, 'codecs': codecs,
         'itertools': itertools, 'hashlib': hashlib, 'unicodedata': unicodedata, **kept_before, **fixed}
if warning:
    print(warning)
try:
    exec(sys.argv[3], space)
finally:
    # Values assigned before an error are kept too, so the next call can continue from there.
    text, kept, left = dump_variables(space, fixed, secrets)
    store.seek(0)
    store.truncate()
    store.write(text)
    store.close()
    kept = [name for name in kept if name not in kept_before]
    if kept:
        print('[Kept for later calls: ' + ', '.join(kept[:25]) + (' and more' if len(kept) > 25 else '') + ']')
    if left:
        print('[Not kept: ' + ', '.join(left[:10]) + ']')
"""

_CHECK = """
import csv, hashlib, json, os, sys, zipfile
def digest(path):
    # The content only: saving a workbook again changes its time stamps.
    if path.endswith('/'):
        return [[f, digest(os.path.join(d, f))] for d, _, files in sorted(os.walk(path)) for f in sorted(files)]
    if path.endswith('.xlsx') and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            return [[i.filename, i.CRC] for i in z.infolist() if not i.filename.startswith('docProps/')]
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()
def check(path):
    if path.endswith('/'):
        if os.path.islink(path.rstrip('/')) or not os.path.isdir(path):
            return 'missing'
        return '' if any(files for _, _, files in os.walk(path)) else 'empty folder'
    if os.path.islink(path) or not os.path.isfile(path):
        return 'missing'
    if not os.path.getsize(path):
        return 'empty'
    if path.endswith('.xlsx'):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True)
        found = any(v is not None for s in wb for row in s.values for v in row)
        wb.close()
        return '' if found else 'no data'
    start = {'.pdf': b'%PDF', '.docx': b'PK', '.pptx': b'PK', '.zip': b'PK', '.png': b'\\x89PNG', '.jpg': b'\\xff\\xd8', '.gz': b'\\x1f\\x8b'}
    if (suffix := os.path.splitext(path)[1].lower()) in start:
        with open(path, 'rb') as f:
            return '' if f.read(4).startswith(start[suffix]) else 'not a ' + suffix[1:] + ' file'
    with open(path, encoding='utf-8-sig', newline='') as f:
        if path.endswith('.json'):
            json.load(f)
        elif path.endswith('.csv'):
            return '' if any(csv.reader(f, strict=True)) else 'empty'
        elif not f.read().strip():
            return 'empty'
    return ''
report = {}
for path in sys.argv[1:]:
    try:
        report[path] = check(path)
    except Exception:
        report[path] = 'unreadable'
state = []
for path in sys.argv[1:]:
    try:
        state.append([path, digest(path)])
    except (OSError, ValueError, zipfile.BadZipFile):
        state.append([path, None])
print(json.dumps([report, hashlib.sha256(json.dumps(state).encode()).hexdigest()]))
"""


async def execute(environment, script, args, deadline, cap=30):
    limit = min(cap, int(deadline - time.monotonic()))
    if limit < 1:
        raise TimeoutError("Task deadline reached")
    # The runner only stops waiting for a slow command. The alarm also ends the process in the task,
    # so it cannot change files or the site later.
    script = (f"import signal, sys\nsignal.alarm({max(1, limit - 2)})\n"
              "sys.path.insert(0, '/tmp/tomtit-deps')\n" + script)
    command = shlex.join(["python3", "-I", "-B", "-c", script, *args])
    try:
        async with asyncio.timeout(limit):
            result = await environment.exec(command=command, cwd="/app", timeout_sec=limit)
    except RuntimeError as exc:
        if "timed out" in str(exc):  # raised by the environment when its own timer fires first
            raise TimeoutError("Command time limit reached") from None
        raise
    if result.return_code in (-14, 142):  # SIGALRM
        raise TimeoutError("Command time limit reached")
    return result


_KEPT = VARIABLES + """
import os
path = '/tmp/tomtit-variables.json'
text = open(path, encoding='utf-8').read() if os.path.isfile(path) else ''
print(json.dumps(list(load_variables(text)[0])))
"""


async def kept_names(environment, deadline):
    """Names of the variables kept from earlier scripts of this task."""
    result = await execute(environment, _KEPT, [], deadline)
    return json.loads(result.stdout) if not result.return_code else []


def failing_line(code, output):
    """The line of the script an error points to. The traceback shows only its number, counted with the saved blocks."""
    lines = code.splitlines()
    for number, place in reversed(re.findall(r'File "<string>", line (\d+), in (\S+)', output)[1:]):
        if place not in ("guard", "text_file", "pdf_text") and int(number) <= len(lines):
            return f"\nLine {number} is: {lines[int(number) - 1].strip()[:200]}"
    return ""


def typed_again(command, blocks, used):
    """Saved blocks whose lines stand in a script again although use would bring them."""
    lines = {line.strip() for line in command.splitlines() if len(line.strip()) > 15}
    return [name for name, block in blocks.items() if name not in used
            and len(lines & {line.strip() for line in block.splitlines()}) >= 10]


async def dispatch(call, environment, contract, deadline, blocks=None):
    if call.function.name != "run_shell":
        raise ValueError("Unsupported tool")
    code = validate(call.function.arguments)
    options = json.loads(call.function.arguments)
    blocks = {} if blocks is None else blocks
    names, hint = options.get("use", []), ""
    if unknown := [n for n in names if n not in blocks]:
        # A kept variable is there without use, so naming it there is no reason to refuse the script.
        kept = await kept_names(environment, deadline)
        if lost := [n for n in unknown if n not in kept]:
            raise ValueError("No saved block named " + ", ".join(lost) + ". Saved: " + (", ".join(blocks) or "none") +
                             ". Kept variables are available without use" + (": " + ", ".join(kept[:25]) if kept else "") + ".")
        names = [n for n in names if n in blocks]
        hint += f"\n[{', '.join(unknown)}: kept data, always available without use.]"
    if again := typed_again(code, blocks, names):
        hint += f"\n[This script repeats lines of the saved block {', '.join(again)}. Next time pass use: {json.dumps(again)} instead.]"
    if names:
        code = "\n".join([*(blocks[name] for name in names), code])
        if len(code) > SCRIPT_TOTAL:
            raise ValueError(f"The command and its saved blocks have {len(code)} characters, {SCRIPT_TOTAL} are possible. Use fewer blocks.")
    if (length := len(shlex.quote(code).encode())) > SCRIPT_BYTES:
        raise ValueError(f"The script needs {length} bytes, {SCRIPT_BYTES} are possible. Split it with save_as, without data inside the code.")
    args = ["\n".join(contract.scope), "\n".join(contract.outputs), code]
    if contract.web:
        args.append("web")
    try:
        result = await execute(environment, _WRAPPER, args, deadline)
    except TimeoutError:
        if deadline - time.monotonic() < 2:
            raise
        return ("Timed out. The command was stopped and may have written only part of its files. "
                "Process less data per call.", False)
    output = (result.stdout or "") + (result.stderr or "")
    if result.return_code and "NameError: name" in output:
        output += ("\nOnly plain data such as lists, dicts, text, numbers and dates is kept between calls. Functions are "
                   "not. Define it here, or use a block kept with save_as.")
    if result.return_code:
        output += failing_line(code, output)
    if result.return_code and "PermissionError: Path outside" in output and ".session" in code:
        output += ("\nThe session file is not needed. web_read opens the pages of the site with it, starting at "
                   f"{contract.web.start}." if contract.web else "")
    if len(output) > 5000:
        output = output[:3000] + "\n[truncated]\n" + output[-1900:]
    if result.return_code == 0 and "save_as" in options:
        name = options["save_as"]
        blocks[name] = validate(call.function.arguments)
        output += f"\nSaved block {name}. Available: {', '.join(blocks)}"
    output += hint
    return f"exit={result.return_code}\n{output}", result.return_code == 0


async def output_state(environment, contract, deadline):
    """Problem per required output, empty when present and readable, and a digest of their content."""
    result = await execute(environment, _CHECK, contract.outputs, deadline)
    if result.return_code:
        return dict.fromkeys(contract.outputs, "unknown"), ""
    return tuple(json.loads(result.stdout))


async def inspect_outputs(environment, contract, deadline):
    return (await output_state(environment, contract, deadline))[0]


async def json_outputs(environment, contract, deadline):
    """Contents of the JSON outputs by path, for advice about value forms."""
    paths = [p for p in contract.outputs if p.endswith(".json")]
    script = ("import json\ndata = {}\nfor path in sys.argv[1:]:\n    try:\n        text = open(path, encoding='utf-8-sig')"
              ".read(200000)\n        data[path] = json.loads(text)\n    except (OSError, ValueError):\n        pass\n"
              "print(json.dumps(data))")
    result = await execute(environment, script, paths, deadline)
    return json.loads(result.stdout) if not result.return_code else {}


async def output_texts(environment, contract, deadline):
    """Texts of the JSON and CSV outputs by path. Large ones are left out."""
    script = ("import json, os\ndata = {}\nfor path in sys.argv[1:]:\n    names = [path] if not path.endswith('/') else [os.path.join(d, f) for d, _, n in "
              "os.walk(path) for f in n]\n    for name in names[:50]:\n        try:\n            if name.endswith(('.json', '.csv')) and os.path.getsize(name) <= 90000:\n"
              "                data[name] = open(name, encoding='utf-8', newline='').read()\n        except (OSError, ValueError):\n            pass\nprint(json.dumps(data))")
    result = await execute(environment, script, contract.outputs, deadline)
    return json.loads(result.stdout) if not result.return_code else {}


async def rewrite(environment, path, text, deadline):
    """Replace a text output as a whole. A stopped write leaves the old file."""
    script = ("import os\npath, text = sys.argv[1:]\npart = path + '.part'\nopen(part, 'w', encoding='utf-8', newline='').write(text)\nos.replace(part, path)")
    return not (await execute(environment, script, [path, text], deadline)).return_code


async def written(environment, contract, codes, deadline):
    """Which of these codes stand in the text outputs."""
    script = ("import json, os\nfound = set()\ncodes = json.loads(sys.argv[1])\nfor path in sys.argv[2:]:\n    files = [path] if not "
              "path.endswith('/') else [os.path.join(d, f) for d, _, names in os.walk(path) for f in names]\n    for name in files[:200]:\n"
              "        try:\n            text = open(name, encoding='utf-8-sig').read(2000000)\n        except (OSError, ValueError):\n"
              "            continue\n        found |= {c for c in codes if c in text}\nprint(json.dumps(sorted(found)))")
    result = await execute(environment, script, [json.dumps(sorted(codes)), *contract.outputs], deadline)
    return json.loads(result.stdout) if not result.return_code else []


async def verify(environment, contract, deadline):
    return not any((await inspect_outputs(environment, contract, deadline)).values())
