"""Digits -> words (English and Burmese). Used as a safety net: the translator is told to write all numbers
as words, and anything that still contains digits is converted here."""
import re

_MY_DIGITS = "၀၁၂၃၄၅၆၇၈၉"
_EN_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
            "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_EN_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_MY_ONES = ["သုည", "တစ်", "နှစ်", "သုံး", "လေး", "ငါး", "ခြောက်", "ခုနစ်", "ရှစ်", "ကိုး"]
# (value, word, takes a dot-below "့" when something follows)
_MY_UNITS = [(10 ** 7, "ကုဋေ", False), (10 ** 6, "သန်း", False), (10 ** 5, "သိန်း", False),
             (10 ** 4, "သောင်း", False), (1000, "ထောင်", True), (100, "ရာ", True), (10, "ဆယ်", True)]


def en_int(n):
    if n < 20:
        return _EN_ONES[n]
    if n < 100:
        return _EN_TENS[n // 10] + ("-" + _EN_ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _EN_ONES[n // 100] + " hundred" + (" " + en_int(n % 100) if n % 100 else "")
    for div, name in ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
        if n >= div:
            return en_int(n // div) + " " + name + (" " + en_int(n % div) if n % div else "")
    return str(n)


def _dot(word):
    """add the dot-below in canonical Unicode order (dot-below BEFORE the asat): ထောင် -> ထောင့်, ရာ -> ရာ့"""
    return word[:-1] + "\u1037\u103a" if word.endswith("\u103a") else word + "\u1037"


def my_int(n):
    if n < 10:
        return _MY_ONES[n]
    for value, word, dot in _MY_UNITS:
        if n >= value:
            q, r = divmod(n, value)
            if value == 10:                                    # ten / eleven ... nineteen
                head = "" if q == 1 else _MY_ONES[q]
                if r == 0:
                    return head + "ဆယ်" if q > 1 else "ဆယ်"
                return head + "ဆယ့်" + _MY_ONES[r]
            head = my_int(q) + (_dot(word) if dot and r else word)
            return head + (my_int(r) if r else "")
    return str(n)


def _digits_one_by_one(s, lang):
    ones = _MY_ONES if lang == "my" else _EN_ONES
    return " ".join(ones[int(c)] for c in s) if lang == "en" else "".join(ones[int(c)] for c in s)


_NUM = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(\s?%)?")


def has_digits(text):
    return bool(re.search(r"[0-9" + _MY_DIGITS + "]", text))


def digits_to_words(text, lang):
    """Replace every number in `text` by words. lang: 'en' or 'my'."""
    text = text.translate({ord(c): str(i) for i, c in enumerate(_MY_DIGITS)})

    def repl(m):
        whole, frac, pct = m.group(1).replace(",", ""), m.group(2), m.group(3)
        if (len(whole) > 1 and whole.startswith("0")) or len(whole) > 12:      # phone numbers, codes
            out = _digits_one_by_one(whole, lang)
        else:
            n = int(whole)
            out = en_int(n) if lang == "en" else my_int(n)
        if frac:
            out += (" point " if lang == "en" else "ဒသမ") + _digits_one_by_one(frac, lang)
        if pct:
            out += " percent" if lang == "en" else "ရာခိုင်နှုန်း"
        pad = " " if lang == "en" else ""
        return pad + out + pad
    out = _NUM.sub(repl, text)
    return re.sub(r"[ \t]{2,}", " ", out).strip() if lang == "en" else out.strip()
