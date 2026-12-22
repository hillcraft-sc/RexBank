"""The Help page for the native apps: help.html's sections as simple Markdown (`GET /api/help`).

help.html stays the one place the help is written; this turns each `<section id=...>` into
{"id", "title", "markdown"} with headings, paragraphs, lists, tables and bold kept, and links reduced
to their text (a link to another section keeps its id, so an app can jump there)."""

from html.parser import HTMLParser

SKIP_CLASSES = {"top"}   # "Back to top" links


class _Sections(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sections, self.cur = [], None
        self.block, self.blocks = [], []    # text of the open block, finished blocks of the section
        self.kind, self.list_kind, self.n = None, [], 0
        self.row, self.rows = None, []
        self.skip = 0

    def _flush(self):
        text = " ".join("".join(self.block).split())
        if text and self.cur is not None:
            if self.kind == "h2":
                self.cur["title"] = text.strip("* ")
            elif self.kind == "h3":
                self.blocks.append("### " + text)
            elif self.kind == "li":
                self.n += 1
                self.blocks.append(("%d. " % self.n if self.list_kind and self.list_kind[-1] == "ol" else "- ") + text)
            elif self.kind == "td" and self.row is not None:
                self.row.append(text.replace("|", "/"))
            else:
                self.blocks.append(text)
        self.block, self.kind = [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.skip or (tag == "a" and a.get("class") in SKIP_CLASSES):
            self.skip += 1 if tag == "a" or self.skip else 0
            return
        if tag == "section" and a.get("id"):
            self.cur, self.blocks = {"id": a["id"], "title": a["id"]}, []
        elif self.cur is None:
            return
        elif tag in ("h2", "h3", "p", "li", "td", "dd", "div"):
            self._flush(); self.kind = tag
        elif tag in ("dt", "summary"):
            self._flush(); self.kind = "dt"; self.block.append("**")
        elif tag in ("ul", "ol"):
            self._flush(); self.list_kind.append(tag); self.n = 0
        elif tag == "tr":
            self.row = []
        elif tag in ("b", "strong"):
            self.block.append("**")
        elif tag in ("em", "i"):
            self.block.append("*")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == "a":
                self.skip -= 1
            return
        if self.cur is None:
            return
        if tag in ("b", "strong"):
            self.block.append("**")
        elif tag in ("em", "i"):
            self.block.append("*")
        elif tag in ("h2", "h3", "p", "li", "td", "dd", "div"):
            self._flush()
        elif tag in ("dt", "summary"):
            self.block.append("**")
            self._flush()
        elif tag in ("ul", "ol"):
            self._flush()
            if self.list_kind:
                self.list_kind.pop()
            self.blocks.append("")
        elif tag == "tr" and self.row is not None:
            self._flush()
            self.rows.append(self.row); self.row = None
        elif tag == "table":
            if self.rows:
                width = max(len(r) for r in self.rows)
                self.blocks += ["| " + " | ".join(r + [""] * (width - len(r))) + " |" for r in self.rows[:1]]
                self.blocks.append("|" + "---|" * width)
                self.blocks += ["| " + " | ".join(r + [""] * (width - len(r))) + " |" for r in self.rows[1:]]
                self.blocks.append("")
            self.rows = []
        elif tag == "section":
            self._flush()
            md = "\n".join(b if b == "" or b.startswith(("- ", "|", "### ")) or b[:1].isdigit() and ". " in b[:4] else b + "\n" for b in self.blocks)
            self.cur["markdown"] = "\n".join(line.rstrip() for line in md.strip().splitlines()).replace("\n\n\n", "\n\n")
            self.sections.append(self.cur)
            self.cur = None

    def handle_data(self, data):
        if self.cur is not None and not self.skip and self.kind:
            self.block.append(data)


def sections(html: str) -> list[dict]:
    p = _Sections()
    p.feed(html)
    return p.sections
