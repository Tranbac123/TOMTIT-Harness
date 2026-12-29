"""Reading text files whose encoding is not stated. Also runs inside the task, so it stands alone.

UTF-8 and UTF-16 are recognised directly. Otherwise the four common legacy Vietnamese encodings are tried and
compared by how many words with accents are possible Vietnamese syllables. Text is returned only when one
encoding is clearly right. Bytes it does not define become U+FFFD and are reported by line.
"""

import re
import unicodedata

# Replacements below 0x20, then the characters for 0x80 to 0xFF.
_TABLES = {
    "TCVN3": ({1: "Ú", 2: "Ụ", 4: "Ừ", 5: "Ử", 6: "Ữ", 17: "Ứ", 18: "Ự", 19: "Ỳ", 20: "Ỷ", 21: "Ỹ", 22: "Ý", 23: "Ỵ"},
        "ÀẢÃÁẠẶẬÈẺẼÉẸỆÌỈĨÍỊÒỎÕÓỌỘỜỞỠỚỢÙỦŨ\u00a0ĂÂÊÔƠƯĐăâêôơưđẰ\u0300\u0309\u0303\u0301\u0323àảãáạẲằẳẵắẴ"
        "ẮẦẨẪẤỀặầẩẫấậèỂẻẽéẹềểễếệìỉỄẾỒĩíịòỔỏõóọồổỗốộờởỡớợùỖủũúụừửữứựỳỷỹýỵỐ"),
    "VISCII": ({2: "Ẳ", 5: "Ẵ", 6: "Ẫ", 20: "Ỷ", 25: "Ỹ", 30: "Ỵ"},
        "ẠẮẰẶẤẦẨẬẼẸẾỀỂỄỆỐỒỔỖỘỢỚỜỞỊỎỌỈỦŨỤỲÕắằặấầẩậẽẹếềểễệốồổỗỠƠộờởịỰỨỪỬơớƯ"
        "ÀÁÂÃẢĂẳẵÈÉÊẺÌÍĨỳĐứÒÓÔạỷừửÙÚỹỵÝỡưàáâãảăữẫèéêẻìíĩỉđựòóôõỏọụùúũủýợỮ"),
}
_SYLLABLE = re.compile(
    "(ngh?|[cgknpt]h|gi|qu|tr|[bcdđghklmnprstvx])?"
    "(uyê|uya|uyu|oai|oay|oeo|uây|uôi|ươi|ươu|iêu|yêu|uô|uơ|ươ|iê|yê|ai|ao|au|ay|âu|ây|eo|êu|ia|iu|oa|oă|oe|oi|ôi|ơi"
    "|oo|ua|uâ|uê|ui|uy|ưa|ưi|ưu|[aeiouyăâêôơư])(ch|ng|nh|[cmnpt])?")
_TONES = "\u0300\u0301\u0303\u0309\u0323"


def _possible(word):
    """Whether a word with accents can be a Vietnamese syllable: one tone at most, valid spelling, and no
    capital inside the word, which is typical of text read with the wrong table."""
    if not (word.islower() or word.isupper() or word[1:].islower()):
        return False
    parts = unicodedata.normalize("NFD", word.lower())
    if sum(c in _TONES for c in parts) > 1:
        return False
    return bool(_SYLLABLE.fullmatch(unicodedata.normalize("NFC", "".join(c for c in parts if c not in _TONES))))


def vietnamese_share(text):
    """Share of the words with non-ASCII characters that are possible Vietnamese, and their number."""
    words = [w for w in re.findall(r"[^\W\d_]*[^\x00-\x7f][^\s\x21-\x40\x5b-\x60\x7b-\x7e]*", text)]
    return (sum(map(_possible, words)) / len(words) if words else 0.0), len(words)


def _vni():
    """VNI-Windows writes most vowels as a base letter followed by an accent byte."""
    accents = {"\u0301": 0xF9, "\u0300": 0xF8, "\u0309": 0xFB, "\u0303": 0xF5, "\u0323": 0xEF}
    circumflex = {"": 0xE2, "\u0301": 0xE1, "\u0300": 0xE0, "\u0309": 0xE5, "\u0303": 0xE3, "\u0323": 0xE4}
    breve = {"": 0xEA, "\u0301": 0xE9, "\u0300": 0xE8, "\u0309": 0xFA, "\u0303": 0xFC, "\u0323": 0xEB}
    pairs = {}
    for base, byte in {**{c: ord(c) for c in "aeouy"}, "ơ": 0xF4, "ư": 0xF6}.items():
        pairs[bytes([byte])] = base
        for mark, code in accents.items():
            if (base, mark) != ("y", "\u0323"):
                pairs[bytes([byte, code])] = base + mark
    for base in "aeo":
        pairs |= {bytes([ord(base), code]): base + "\u0302" + mark for mark, code in circumflex.items()}
    pairs |= {bytes([ord("a"), code]): "a\u0306" + mark for mark, code in breve.items()}
    pairs |= {bytes([b]): c for b, c in zip((0xED, 0xEC, 0xE6, 0xF3, 0xF2, 0xEE, 0xF1), "íìỉĩịỵđ")}
    # Capitals use the same scheme, 0x20 lower.
    pairs |= {bytes(b - 0x20 for b in k): v.upper() for k, v in pairs.items()}
    return {k: unicodedata.normalize("NFC", v) for k, v in pairs.items()}


def _decode(raw, name):
    if name == "CP1258":
        return unicodedata.normalize("NFC", raw.decode("cp1258", "replace"))
    if name == "VNI-Windows":
        pairs, out, i = _vni(), [], 0
        while i < len(raw):
            for length in (2, 1):
                if raw[i:i + length] in pairs and len(raw[i:i + length]) == length:
                    out.append(pairs[raw[i:i + length]])
                    break
            else:
                length = 1
                out.append(chr(raw[i]) if raw[i] < 0x80 else "\ufffd")
            i += length
        return "".join(out)
    low, high = _TABLES[name]
    return unicodedata.normalize("NFC", "".join(
        high[b - 0x80] if b >= 0x80 else low.get(b, chr(b)) for b in raw))


def decode_text(raw):
    """Text or None, and one line that states the encoding or why it could not be determined."""
    for mark, name in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if raw.startswith(mark):
            try:
                return raw.decode(name), "Encoding: " + name.upper() + "."
            except UnicodeDecodeError:
                return None, f"The file starts like {name.upper()} but contains invalid bytes. Read the raw bytes."
    try:
        return raw.decode("utf-8"), "Encoding: UTF-8."
    except UnicodeDecodeError as error:
        first = error.start
    if b"\0" in raw:
        return None, "This is not a text file."
    texts = {name: _decode(raw, name) for name in ("TCVN3", "VNI-Windows", "VISCII", "CP1258")}
    shares = {name: vietnamese_share(text) for name, text in texts.items()}
    order = sorted(shares, key=lambda n: shares[n][0], reverse=True)
    best, second = order[:2]
    wrong = {n: round((1 - share) * words) for n, (share, words) in shares.items()}
    summary = ", ".join(f"{n} {shares[n][0]:.0%}" for n in order)
    # Short words can look valid in two encodings, so the runner-up must fail on several of them. A gap of
    # three made no wrong decision in 6,000 random samples and rarely leaves texts of 12 or more words open.
    if shares[best][0] < 0.8 or wrong[second] - wrong[best] < 3:
        return None, (f"Not UTF-8 (first invalid byte at {first}) and the encoding is unclear. Possible Vietnamese words "
                      f"by encoding: {summary}. Read the raw bytes in run_shell and decide from the task's documents.")
    text = texts[best]
    report = (f"Not UTF-8. Decoded as {best}: {shares[best][0]:.0%} of {shares[best][1]} words with accents are possible "
              f"Vietnamese. Next is {second} with {wrong[second]} impossible words against {wrong[best]}.")
    bad = [str(i) for i, line in enumerate(text.split("\n"), 1) if "\ufffd" in line or re.search(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", line)]
    if bad:
        report += (f" Bytes without a normal character on {len(bad)} lines: {', '.join(bad[:30])}. "
                   "They are shown as U+FFFD or a control code, not repaired.")
    return text, report


def page_problems(pages):
    """Limits of text extracted from PDF pages, as sentences. An empty list means none were found."""
    problems = []
    empty = [str(i) for i, text in enumerate(pages, 1) if not text.strip()]
    if empty:
        problems.append(f"No text layer on page {', '.join(empty[:20])}. Use view_image for it.")
    broken, foreign = [], []
    for i, text in enumerate(pages, 1):
        odd = sum(c == "\ufffd" or unicodedata.category(c) == "Co" or (unicodedata.category(c) == "Cc" and c not in "\r\n\t")
                  for c in text)
        share, words = vietnamese_share(text)
        if odd > max(3, 0.02 * len(text)):
            broken.append(str(i))
        elif words >= 8 and share < 0.4:
            foreign.append(str(i))
    if broken:
        problems.append(f"Page {', '.join(broken[:20])} uses a font without a usable character map, so its text is "
                        "unreliable. Use view_image.")
    if foreign:
        problems.append(f"Text on page {', '.join(foreign[:20])} does not look like Vietnamese. If the page shows "
                        "Vietnamese, its font uses an old encoding. Compare with view_image.")
    return problems
