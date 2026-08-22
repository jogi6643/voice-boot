"""Text normalization aur SSML (Part 9.4).

Yeh chhota lagta hai par voicebot ki quality mein bada farak daalta hai:
  * "12345" ko "barah hazaar teen sau paintaalis" nahi, ank-dar-ank bolwana
  * "Rs 1,20,000" -> "ek lakh bees hazaar rupaye"
  * "20/08/2026" -> "bees August do hazaar chhabbis"
  * ID/OTP par readback confirmation
"""

from __future__ import annotations

import re

DIGITS_HI = {
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
}
# Hindi numerals 0-99 — TTS ko shabd dena "2 hazaar 26" se natural lagta hai
_HI_UNITS = [
    "shoonya", "ek", "do", "teen", "chaar", "paanch", "chhah", "saat", "aath", "nau",
    "das", "gyarah", "barah", "terah", "chaudah", "pandrah", "solah", "satrah",
    "atharah", "unnees", "bees", "ikkees", "baees", "teees", "chaubees", "pachchees",
    "chhabbis", "sattaees", "atthaees", "untees", "tees", "iktees", "battees",
    "taintees", "chauntees", "paintees", "chhattees", "saintees", "adtees", "untaalees",
    "chaalees", "iktaalees", "bayaalees", "taintaalees", "chauwaalees", "paintaalees",
    "chhiyaalees", "saintaalees", "adtaalees", "unchaas", "pachaas", "ikyaavan",
    "baavan", "tirpan", "chauwan", "pachpan", "chhappan", "sattaavan", "atthaavan",
    "unsaath", "saath", "iksath", "baasath", "tirsath", "chausath", "painsath",
    "chhiyaasath", "sarsath", "adsath", "unhattar", "sattar", "ikhattar", "bahattar",
    "tihattar", "chauhattar", "pachhattar", "chhihattar", "sathattar", "athhattar",
    "unaasi", "assi", "ikyaasi", "bayaasi", "tirasi", "chauraasi", "pachaasi",
    "chhiyaasi", "sattaasi", "atthaasi", "navaasi", "nabbe", "ikyaanave", "baanave",
    "tiraanave", "chauraanave", "panchaanave", "chhiyaanave", "sattaanave",
    "atthaanave", "ninyaanave",
]

MONTHS = {
    1: "January", 2: "February", 3: "March", 4: "April", 5: "May", 6: "June",
    7: "July", 8: "August", 9: "September", 10: "October", 11: "November", 12: "December",
}
_ID_LIKE = re.compile(r"\b\d{4,12}\b")
_DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")
_MONEY = re.compile(r"(?:Rs\.?|₹|INR)\s?([\d,]+)")


def digit_by_digit(number: str) -> str:
    """ID, OTP, phone — hamesha ank-dar-ank."""
    return " ".join(ch for ch in number if ch.isdigit())


def indian_number_words(n: int) -> str:
    """Bharatiya system: lakh/crore, Hindi shabdon mein.

    Doc ka udaharan: 1,20,000 -> "ek lakh bees hazaar", 2026 -> "do hazaar chhabbis".
    """
    if n < 100:
        return _HI_UNITS[n]
    if n >= 10_000_000:
        crore, rest = divmod(n, 10_000_000)
        return f"{indian_number_words(crore)} crore" + (f" {indian_number_words(rest)}" if rest else "")
    if n >= 100_000:
        lakh, rest = divmod(n, 100_000)
        return f"{indian_number_words(lakh)} lakh" + (f" {indian_number_words(rest)}" if rest else "")
    if n >= 1000:
        thousand, rest = divmod(n, 1000)
        return f"{indian_number_words(thousand)} hazaar" + (f" {indian_number_words(rest)}" if rest else "")
    hundred, rest = divmod(n, 100)
    return f"{indian_number_words(hundred)} sau" + (f" {indian_number_words(rest)}" if rest else "")


def normalize_for_speech(text: str) -> str:
    def money(m: re.Match) -> str:
        return f"{indian_number_words(int(m.group(1).replace(',', '')))} rupaye"

    def date(m: re.Match) -> str:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{day} {MONTHS.get(month, month)} {indian_number_words(year)}"

    text = _MONEY.sub(money, text)
    text = _DATE.sub(date, text)
    text = _ID_LIKE.sub(lambda m: digit_by_digit(m.group(0)), text)
    text = re.sub(r"\s+", " ", text)
    # Markdown/emoji phone par bekaar hai
    text = re.sub(r"[*_#`>|]+", "", text)
    return text.strip()


def to_ssml(text: str, *, language: str = "hi-IN", rate: str = "medium") -> str:
    """SSML se pause aur uchcharan control. Numbers par thoda pause diya hai."""
    body = normalize_for_speech(text)
    body = re.sub(r"(\d(?:\s\d)+)", r'<say-as interpret-as="digits">\1</say-as>', body)
    body = body.replace("। ", '।<break time="250ms"/> ')
    body = re.sub(r"(?<=[.?!])\s", '<break time="200ms"/> ', body)
    return (
        f'<speak version="1.0" xml:lang="{language}">'
        f'<prosody rate="{rate}">{body}</prosody></speak>'
    )


def readback_prompt(value: str, *, label: str = "") -> str:
    """Numbers sabse zyada galat sune jaate hain — isliye hamesha confirm."""
    prefix = f"{label} " if label else ""
    return f"Maine {prefix}{digit_by_digit(value)} suna, sahi hai?"


def cap_sentences(text: str, max_sentences: int) -> str:
    """Phone par 5 line sunna yaatna hai — jawab chhota rakho."""
    parts = [p for p in re.split(r"(?<=[.!?।])\s+", text.strip()) if p]
    return " ".join(parts[:max_sentences])
