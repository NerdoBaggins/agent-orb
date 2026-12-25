"""Reading a reply's markdown and splitting it into sentences before speaking."""
import re

from markdown_it import MarkdownIt

SAMPLE_RATE = 16_000
TAP_S = 0.3


LONG_SENTENCE_WORDS = 20
OPENING_WORDS = 12
PIECE_MIN_WORDS = 4
JOINING_WORDS = frozenset("and but or so because which while when where although though unless until whether".split())


CODE_BLOCK = "There's a code block here; it's in the transcript."
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def _inline_text(token) -> str:
    parts = []
    for child in token.children or ():
        if child.type in ("text", "text_special", "code_inline"):
            parts.append(child.content)
        elif child.type == "image":
            parts.append(_inline_text(child))
        elif child.type in ("softbreak", "hardbreak"):
            parts.append("\n")
    return "".join(parts)


def speakable(text: str) -> str:
    """The words of a reply as they should be heard, read from its markdown: marks dropped, an image read by its alt
    text, a table's rows read as lists of cells, a code block named rather than read."""
    lines: list[str] = []
    row: list[str] | None = None
    for token in MARKDOWN.parse(text):
        if token.type == "inline":
            if row is None:
                lines.append(_inline_text(token))
            else:
                row.append(_inline_text(token).strip())
        elif token.type in ("fence", "code_block"):
            lines.append(CODE_BLOCK)
        elif token.type == "tr_open":
            row = []
        elif token.type == "tr_close":
            lines.append(", ".join(cell for cell in row if cell))
            row = None
    return "\n".join(line.strip() for line in "\n".join(lines).splitlines())


def split_sentences(text: str, min_words: int = 3) -> list[str]:
    """Sentences to render one at a time. A fragment shorter than `min_words` joins its neighbour so a lone
    'Yes.' does not cost a render of its own."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if p.strip()]
    merged: list[str] = []
    carry = ""
    for part in parts:
        if carry:
            part, carry = f"{carry} {part}", ""
        if len(part.split()) < min_words:
            if merged:
                merged[-1] = f"{merged[-1]} {part}"
            else:
                carry = part
        else:
            merged.append(part)
    if carry:
        merged.append(carry)
    return merged


def split_opening(sentence: str) -> list[str]:
    """A long first sentence in pieces to render one at a time, so speech starts before the whole of it is rendered.
    The first piece is short and each next one may be twice the one before, so that it can be rendered while the one
    before it plays. A sentence of up to LONG_SENTENCE_WORDS words is left whole."""
    words = sentence.split()
    if len(words) <= LONG_SENTENCE_WORDS:
        return [sentence]
    pieces: list[str] = []
    limit = OPENING_WORDS
    while len(words) > max(limit, LONG_SENTENCE_WORDS):
        cut = _cut(words, limit)
        pieces.append(" ".join(words[:cut]))
        words = words[cut:]
        limit = 2 * cut
    return [*pieces, " ".join(words)]


def _cut(words: list[str], limit: int) -> int:
    """How many words the next piece takes: up to a punctuation mark within `limit`, else up to the first one soon
    after it, else up to a joining word, else `limit`. Neither side of the cut is under PIECE_MIN_WORDS."""
    last = len(words) - PIECE_MIN_WORDS
    near = range(PIECE_MIN_WORDS, min(limit, last) + 1)
    beyond = range(near.stop, min(limit * 5 // 3, last) + 1)
    marked = [at for at in near if _ends_a_clause(words[at - 1])]
    if marked:
        return marked[-1]
    later = next((at for at in beyond if _ends_a_clause(words[at - 1])), None)
    if later is not None:
        return later
    joined = [at for at in near if words[at].lower() in JOINING_WORDS]
    return joined[-1] if joined else near[-1]


def _ends_a_clause(word: str) -> bool:
    return word == "-" or word.rstrip("\"')]\u201d\u2019").endswith((",", ";", ":", ".", "!", "?", "\u2014", "\u2013"))
