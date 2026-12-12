"""Normalizace a kontrola identifikátorů (RHE 1.1, oddíl VII).

IČO: 8 číslic, kontrolní číslice podle vah 8..2 a mod 11.
LEI: ISO 17442, 20 znaků [A-Z0-9], poslední dvě číslice = kontrolní součet ISO 7064 MOD 97-10.
DIČ (CZ): "CZ" + 8 až 10 číslic; pro právnické osoby CZ + IČO.
"""
import re

from .resolution import normalize_address, normalize_name

__all__ = ["ico_valid", "ico_with_check", "lei_valid", "lei_with_check", "cz_vat_valid", "standard_record",
           "normalize_name", "normalize_address"]


def _ico_check_digit(first7: str) -> int:
    s = sum(int(d) * w for d, w in zip(first7, range(8, 1, -1)))
    return (11 - s % 11) % 10


def ico_with_check(first7: str) -> str:
    if not re.fullmatch(r"\d{7}", first7):
        raise ValueError(f"IČO base must be 7 digits: {first7!r}")
    return first7 + str(_ico_check_digit(first7))


def ico_valid(ico: str | None) -> bool:
    return bool(ico) and re.fullmatch(r"\d{8}", ico) is not None and int(ico[7]) == _ico_check_digit(ico[:7])


def _lei_num(s: str) -> int:
    return int("".join(str(int(c, 36)) for c in s))


def lei_with_check(first18: str) -> str:
    if not re.fullmatch(r"[A-Z0-9]{18}", first18):
        raise ValueError(f"LEI base must be 18 chars [A-Z0-9]: {first18!r}")
    return first18 + f"{98 - _lei_num(first18 + '00') % 97:02d}"


def lei_valid(lei: str | None) -> bool:
    return bool(lei) and re.fullmatch(r"[A-Z0-9]{18}[0-9]{2}", lei) is not None and _lei_num(lei) % 97 == 1


def cz_vat_valid(vat: str | None) -> bool:
    if not vat or re.fullmatch(r"CZ\d{8,10}", vat) is None:
        return False
    return ico_valid(vat[2:]) if len(vat) == 10 else True


def standard_record(source: str, external_id: str, record_type: str, raw: dict, published_at: str,
                    data_quality: float) -> dict:
    """Jednotný záznam konektoru (oddíl VII). raw_record se ukládá beze změny."""
    if not 0 <= data_quality <= 1:
        raise ValueError(f"data_quality={data_quality} is outside 0–1")
    return {"source": source, "external_id": external_id, "record_type": record_type,
            "entity_name": raw.get("name"), "country": "CZ", "published_at": published_at,
            "data_quality": data_quality, "raw_record": raw, "evidence_status": "SYNTHETIC"}
