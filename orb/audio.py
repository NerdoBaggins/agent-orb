"""Reading a reply's markdown and splitting it into sentences before speaking."""
import re

from markdown_it import MarkdownIt

SAMPLE_RATE = 16_000
TAP_S = 0.3


LONG_SENTENCE_WORDS = 20
OPENING_WORDS = 12
PIECE_MIN_WORDS = 6
PIECE_GROWTH = 2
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
    if len(sentence.split()) <= LONG_SENTENCE_WORDS:
        return [sentence]
    words = sentence.replace("\u2014", "\u2014 ").split()
    pieces: list[str] = []
    limit = OPENING_WORDS
    while len(words) > limit:
        cut = _cut(words, limit)
        pieces.append(" ".join(words[:cut]))
        words = words[cut:]
        limit = PIECE_GROWTH * cut
    return [*pieces, " ".join(words)]


def _cut(words: list[str], limit: int) -> int:
    allowed = range(PIECE_MIN_WORDS, min(limit, len(words) - PIECE_MIN_WORDS) + 1)
    clause_ends = [at for at in allowed if _ends_a_clause(words[at - 1])]
    before_joining_words = [at for at in allowed if words[at].lower() in JOINING_WORDS]
    return (clause_ends or before_joining_words or allowed)[-1]


def _ends_a_clause(word: str) -> bool:
    return word == "-" or word.rstrip("\"')]\u201d\u2019").endswith((",", ";", ":", "\u2014", "\u2013"))
