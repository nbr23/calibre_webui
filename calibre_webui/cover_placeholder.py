import hashlib
import re
import unicodedata
from functools import lru_cache
from itertools import islice
from xml.sax.saxutils import escape as xml_escape

from flask import Response
from PIL import ImageFont


PALETTES = (
    ('#f8efdf', '#332823', '#a04842', '#cc9b8f'),
    ('#f4efe0', '#252931', '#38556e', '#9cabb7'),
    ('#f5eddb', '#333226', '#586647', '#a7ad8d'),
    ('#f7ecde', '#342623', '#834c36', '#c89c86'),
    ('#f1eadf', '#312631', '#71516c', '#b8a1b3'),
    ('#f6efde', '#332d22', '#746037', '#c0ad83'),
    ('#f2ebde', '#2b2e2a', '#3e635d', '#9bb2a8'),
    ('#f6ead8', '#38282e', '#843f50', '#c799a1'),
    ('#f5eddd', '#2c2928', '#595651', '#ada79a'),
    ('#fbf1db', '#362a25', '#985434', '#cca285'),
    ('#efece3', '#282931', '#4d5878', '#9da5be'),
    ('#f5ecd9', '#312927', '#634c38', '#b39a81'),
)
SERIF = 'FreeSerif, Times New Roman, Liberation Serif, DejaVu Serif, serif'
SANS = 'DejaVu Sans, Helvetica, Arial, sans-serif'
DEFAULT_FONT = ImageFont.load_default(size=100)
INVALID_XML = re.compile(r'[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')


@lru_cache(maxsize=4)
def _font(family, bold):
    name = 'DejaVuSerif' if family == SERIF else 'DejaVuSans'
    dejavu = name + ('-Bold.ttf' if bold else '.ttf')
    files = ('FreeSerifBold.ttf' if bold else 'FreeSerif.ttf', dejavu) if family == SERIF else (dejavu,)
    for filename in files:
        try:
            return ImageFont.truetype(filename, size=100)
        except OSError:
            continue
    return DEFAULT_FONT


@lru_cache(maxsize=4096)
def _advance(char, font):
    if unicodedata.combining(char) or unicodedata.category(char) == 'Cf':
        return 0
    if unicodedata.east_asian_width(char) in ('W', 'F'):
        return 1
    if unicodedata.bidirectional(char) in ('R', 'AL'):
        font = _font(SANS, True)
    if font is DEFAULT_FONT:
        char = unicodedata.normalize('NFD', char)[0]
        if not char.isascii():
            return 1.3
        return max(0.39, font.getlength(char) / 100 * 1.16)
    return font.getlength(char) / 100


def _width(text, font, spacing):
    return sum(_advance(char, font) + spacing for char in text)


def _lines(words, limit, split_words, font, spacing):
    line = ''
    for word in words:
        if line and _width(f'{line} {word}', font, spacing) <= limit:
            line += ' ' + word
            continue
        if line:
            yield line
        line = word
        if split_words and _width(word, font, spacing) > limit:
            line = ''
            used = 0
            for char in word:
                advance = _advance(char, font) + spacing
                if used + advance > limit:
                    yield line
                    line = ''
                    used = 0
                line += char
                used += advance
    if line:
        yield line


def _lettering(text, x, top, width, height, sizes, color, family, *, centered=True, bold=False, tracking=0):
    font = _font(family, bold)
    words = text.split()
    for size in sizes:
        leading = round(size * 1.12)
        count = max(1, height // leading)
        limit = width / (size * 1.05)
        spacing = tracking / size
        last_size = size == sizes[-1]
        lines = list(islice(_lines(words, limit, last_size, font, spacing), count + 1))
        fits = len(lines) <= count and all(_width(line, font, spacing) <= limit for line in lines)
        short_line = len(lines) > 1 and any(len(line) <= 3 for line in lines)
        if last_size or (fits and (size <= 36 or not short_line)):
            break
    if len(lines) > count:
        lines = lines[:count]
        last = lines[-1]
        while last and _width(last + '…', font, spacing) > limit:
            last = last[:-1]
        lines[-1] = last.rstrip() + '…'

    anchor = 'middle' if centered else 'start'
    baseline = top + size + (height - len(lines) * leading) // 2
    spans = ''.join(
        f'<tspan x="{x}" y="{baseline + i * leading}">{xml_escape(line)}</tspan>'
        for i, line in enumerate(lines)
    )
    return (
        f'<text fill="{color}" font-family="{family}" font-size="{size}" '
        f'font-weight="{700 if bold else 400}" letter-spacing="{tracking}" text-anchor="{anchor}">{spans}</text>'
    )


def _title(text, color, top, *, height=182, x=180, width=264, family=SERIF, caps=False, centered=True, bold=True):
    return _lettering(
        text.upper() if caps else text, x, top, width, height, (67, 58, 50, 43, 36, 30, 25, 21), color, family,
        centered=centered, bold=bold, tracking=0.8 if caps else 0,
    )


def _author(text, color, top, *, x=180, width=260, family=SERIF, caps=True, centered=True):
    return _lettering(
        text.upper() if caps else text, x, top, width, 60, (26, 23, 20, 17), color, family,
        centered=centered, bold=caps, tracking=1.2 if caps else 0,
    )


def _frame(inset, color, weight):
    return (
        f'<rect x="{inset}" y="{inset}" width="{360 - 2 * inset}" height="{540 - 2 * inset}" '
        f'fill="none" stroke="{color}" stroke-width="{weight}"/>'
    )


def _rule(y, width, color, weight=2):
    return f'<path d="M{(360 - width) / 2:g} {y}h{width}" stroke="{color}" stroke-width="{weight}"/>'


def _double_rule(colors, variant, title, author):
    _, ink, accent, tint = colors
    inset = 26 + variant % 5
    return (
        f'{_frame(inset, ink, 2)}{_frame(inset + 7, tint, 2)}'
        f'{_author(author, ink, 85)}'
        f'{_title(title, accent, 152, caps=True)}'
        f'{_rule(445, 42, accent)}'
    )


def _cloth_edge(colors, variant, title, author):
    _, ink, accent, _ = colors
    edge = 12 + variant % 8
    return (
        f'{_frame(edge / 2, accent, edge)}'
        f'{_frame(edge + 6, accent, 1)}'
        f'{_author(author, ink, 103, family=SANS)}'
        f'{_title(title, accent, 170, family=SANS, caps=True)}'
        f'{_rule(438, 22, accent, 3)}'
    )


def _footband(colors, variant, title, author):
    paper, ink, accent, tint = colors
    edge = 406 + variant % 21
    return (
        f'{_frame(27, tint, 2)}'
        f'<path d="M0 {edge}h360v{540 - edge}H0Z" fill="{accent}"/>'
        f'{_rule(edge + 12, 302, paper, 1)}'
        f'{_title(title, ink, 112, height=235)}'
        f'{_author(author, paper, (edge + 540 - 60) // 2 + 4, family=SANS)}'
    )


def _spine(colors, variant, title, author):
    _, ink, accent, tint = colors
    edge = 23 + variant % 9
    return (
        f'<path d="M0 0h{edge}v540H0Z" fill="{accent}"/>'
        f'<path d="M{edge + 5} 0v540 M56 92h266 M56 449h266" stroke="{tint}" stroke-width="2"/>'
        f'{_author(author, ink, 108, x=189, width=246, caps=False)}'
        f'{_title(title, accent, 180, height=190, x=189, width=246)}'
    )


def _corner_rules(colors, variant, title, author):
    _, ink, accent, tint = colors
    corner = 39 + variant % 12
    return (
        f'{_frame(23, tint, 1)}'
        f'<path d="M23 {23 + corner}V23h{corner} M{337 - corner} 23h{corner}v{corner} '
        f'M23 {517 - corner}v{corner}h{corner} M{337 - corner} 517h{corner}v-{corner}" '
        f'fill="none" stroke="{accent}" stroke-width="4"/>'
        f'{_title(title, ink, 119, height=219)}'
        f'{_rule(358, 46, accent)}'
        f'{_author(author, ink, 375, caps=False)}'
    )


def _label(colors, variant, title, author):
    paper, ink, accent, tint = colors
    inset = 26 + variant % 7
    return (
        f'<rect width="360" height="540" fill="{accent}"/>'
        f'{_frame(12, tint, 1)}'
        f'<rect x="{inset}" y="94" width="{360 - 2 * inset}" height="349" fill="{paper}"/>'
        f'{_author(author, ink, 121)}'
        f'{_title(title, accent, 192, height=197, caps=True)}'
        f'{_rule(406, 34, accent)}'
    )


def _open_rules(colors, variant, title, author):
    _, ink, accent, tint = colors
    rule = 158 + variant % 43
    return (
        f'{_rule(96, 37, accent, 4)}'
        f'{_author(author, ink, 113)}'
        f'{_rule(181, rule, tint)}'
        f'{_title(title, accent, 187, height=208, caps=True)}'
        f'{_rule(431, rule, tint)}{_rule(441, 37, accent, 4)}'
    )


def _endpapers(colors, variant, title, author):
    _, ink, accent, tint = colors
    edge = 64 + variant % 22
    return (
        f'<path d="M0 0h360v{edge}H0Z M0 {540 - edge}h360v{edge}H0Z" fill="{tint}"/>'
        f'<path d="M0 {edge + 6}h360 M0 {534 - edge}h360" stroke="{accent}" stroke-width="2"/>'
        f'{_author(author, ink, 107, caps=False)}'
        f'{_title(title, ink, 176, height=211, bold=False)}'
        f'{_rule(416, 52, accent)}'
    )


def _offset_rules(colors, variant, title, author):
    _, ink, accent, tint = colors
    length = 112 + variant % 36
    return (
        f'<path d="M32 72h{length} M32 455h{length}" stroke="{accent}" stroke-width="5"/>'
        f'<path d="M32 82v363 M32 469h296" stroke="{tint}" stroke-width="2"/>'
        f'{_author(author, ink, 96, x=52, width=248, family=SANS, centered=False)}'
        f'{_title(title, accent, 156, x=52, width=248, height=232, centered=False)}'
    )


def _chamfered_frame(colors, variant, title, author):
    _, ink, accent, tint = colors
    cut = 43 + variant % 11
    return (
        f'<path d="M{cut} 32H{360 - cut}L328 {cut}V{540 - cut}L{360 - cut} 508H{cut}L32 {540 - cut}V{cut}Z" '
        f'fill="none" stroke="{accent}" stroke-width="2"/>'
        f'{_title(title, ink, 122, height=211)}'
        f'<path d="M143 357h29 M188 357h29 M175 357l5 -4 5 4 -5 4Z" stroke="{tint}" '
        'stroke-width="2" fill="none"/>'
        f'{_author(author, accent, 379)}'
    )


DESIGNS = (
    _double_rule,
    _cloth_edge,
    _footband,
    _spine,
    _corner_rules,
    _label,
    _open_rules,
    _endpapers,
    _offset_rules,
    _chamfered_frame,
)


def _svg(book_id, title, authors):
    digest = hashlib.sha256(str(book_id).encode()).digest()
    design = DESIGNS[digest[0] % len(DESIGNS)]
    colors = PALETTES[digest[1] % len(PALETTES)]
    title = INVALID_XML.sub('', title or '').strip() or 'Untitled'
    author = INVALID_XML.sub('', (authors or '').partition(';')[0]).strip() or 'Unknown author'
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="360" height="540" viewBox="0 0 360 540">'
        f'<rect width="360" height="540" fill="{colors[0]}"/>'
        f'{design(colors, digest[2], title, author)}</svg>'
    )


def cover_placeholder_response(book_id, title=None, authors=None):
    resp = Response(_svg(book_id, title, authors), mimetype='image/svg+xml')
    resp.headers['Cache-Control'] = 'public, max-age=3600'
    return resp
