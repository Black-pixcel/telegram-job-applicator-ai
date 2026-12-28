"""Deterministic summaries of structured vacancy fields and explicit wording."""

import re
from collections import Counter, defaultdict
from statistics import mean, median, quantiles


ROLES = {
    "Backend Python Developer": r"backend.*python|python.*backend|б[эе]кенд.*python|python.*б[эе]кенд",
    "Analytics Engineer": r"analytics engineer|инженер аналитик[иу]",
    "Data Engineer": r"data engineer|инженер[аы]? данных|дата инженер",
    "Product Analyst": r"product analy|продуктов\w* аналитик|аналитик[аеи]? продукт",
    "BI Developer": r"bi\W+develop|разработчик\w*\s+bi|bi\W+разработчик|power bi.*разработчик",
    "BI Analyst": r"bi\W+analys|bi\W+аналитик|аналитик[аеи]?\s+bi|power bi.*аналитик",
    "Data Analyst": r"data analys|аналитик[аеи]? данных|дата аналитик",
    "Data Scientist": r"data scient|дата сайентист|дата саентист|специалист по data science",
    "ML Engineer": r"\bml\b.*engineer|machine learning engineer|ml\W+инженер|инженер.*машинн\w+ обуч",
    "Business Analyst": r"business analys|бизнес[ -]аналитик",
    "System Analyst": r"systems? analys|системн\w* аналитик",
    "Python Developer": r"python.*develop|develop.*python|python.*разработ|разработ.*python|^python$",
}
LEVELS = {
    "Intern": r"intern|стаж[её]р\w*|стажировк\w*",
    "Junior": r"junior|jr|джуниор\w*|младш\w*",
    "Middle": r"middle|mid.level|мидл\w*",
    "Senior": r"senior|sr|сеньор\w*|старш\w*",
    "Lead": r"lead|principal|staff|head|тимлид\w*|ведущ\w*|руководител\w*",
}
GEOGRAPHIES = {
    "Россия": r"россия|россии|рф|russia|москва|москве|moscow|спб|санкт.петербург\w*|st\.? petersburg|новосибирск\w*|екатеринбург\w*|казань|казани",
    "США": r"сша|usa|us|u\.s\.|united states|new york|нью.йорк|california",
    "Европа": (
        r"европ\w*|europe|eu|ес|eea|uk|united kingdom|великобритани\w*|англи\w*|лондон|london|"
        r"germany|германи\w*|berlin|берлин|france|франци\w*|paris|париж|spain|испани\w*|"
        r"portugal|португали\w*|italy|итали\w*|poland|польш\w*|warsaw|варшав\w*|"
        r"netherlands|нидерланд\w*|amsterdam|амстердам|austria|австри\w*|switzerland|швейцари\w*|"
        r"ireland|ирланди\w*|belgium|бельги\w*|denmark|дани\w*|sweden|швеци\w*|finland|финлянди\w*|"
        r"norway|норвеги\w*|iceland|исланди\w*|greece|греци\w*|cyprus|кипр\w*|malta|мальт\w*|"
        r"czech\w*|чехи\w*|slovakia|словаки\w*|slovenia|словени\w*|hungary|венгри\w*|"
        r"romania|румыни\w*|bulgaria|болгари\w*|croatia|хорвати\w*|serbia|серби\w*|"
        r"montenegro|черногори\w*|albania|албани\w*|estonia|эстони\w*|latvia|латви\w*|"
        r"lithuania|литв\w*|ukraine|украин\w*|luxembourg|люксембург\w*|"
        r"macedonia|македони\w*|bosnia|босни\w*"
    ),
    "Казахстан": r"казахстан\w*|kazakhstan|алматы|almaty|астан\w*|astana",
    "Узбекистан": r"узбекистан\w*|uzbekistan|ташкент\w*|tashkent",
    "Другие страны СНГ": r"снг|cis|беларус\w*|белорус\w*|belarus|минск\w*|армени\w*|armenia|ереван\w*|азербайджан\w*|azerbaijan|киргиз\w*|кыргыз\w*|kyrgyzstan|таджикистан\w*|tajikistan|туркменистан\w*|turkmenistan|молд[оа]в\w*|moldova",
    "Другие страны": (
        r"canada|канад\w*|brazil|бразили\w*|argentina|аргентин\w*|mexico|мексик\w*|"
        r"australia|австрали\w*|new zealand|новая зеландия|china|кита\w*|japan|япони\w*|"
        r"korea|коре\w*|india|инди[яию]|singapore|сингапур\w*|thailand|таиланд\w*|"
        r"vietnam|вьетнам\w*|indonesia|индонези\w*|malaysia|малайзи\w*|philippines|филиппин\w*|"
        r"uae|оаэ|dubai|дуба[йеи]|israel|израил\w*|turkey|türkiye|турци\w*|istanbul|стамбул\w*|"
        r"georgia|грузи\w*|тбилиси|tbilisi|egypt|егип\w*|south africa|юар|qatar|катар\w*"
    ),
    "Международные": r"worldwide|global|anywhere|international|международн\w*|по всему миру|из любой страны|без привязки к стране",
}
# Positive patterns require an explicit condition. Conflicting evidence remains unknown.
FLAGS = {
    "relocation": (
        r"relocation (package|support|assistance|provided|available)|(?:пакет|помощь) (?:с|при|для) (?:релокаци\w*|переезд\w*)|(?:оплачиваем|поддерживаем|предоставляем) (?:релокаци\w*|переезд\w*)|релокация (?:возможна|предусмотрена|оплачивается)",
        r"no relocation|without relocation|релокация не (?:предусмотрена|поддерживается)|без релокации",
    ),
    "visa_sponsorship": (
        r"visa sponsorship (?:available|provided|offered)|(?:offer|provide) visa sponsorship|визов\w* спонсорство (?:есть|предусмотрен\w*|возможн\w*)|спонсируем виз\w*",
        r"no visa sponsorship|without visa sponsorship|visa sponsorship (?:is )?(?:not|unavailable)|без визового спонсорства|визовое спонсорство не",
    ),
    "work_permit_support": (
        r"(?:help|assist\w*|support) with (?:a )?work permit|помо\w+ (?:с|в) оформлени\w* разрешения на работу",
        r"no work permit support|must (?:already )?have (?:a )?work permit|не (?:помогаем|поможем) .*разрешени\w+ на работу",
    ),
    "remote_from_russia": (
        r"remote (?:within|from|across) russia|удал[её]н\w* (?:работа )?из (?:россии|рф)|удал[её]нная работа по россии|можно работать из (?:россии|рф)",
        r"(?:except|excluding) russia|(?:за исключением|кроме) (?:россии|рф)|(?:из россии|из рф) (?:нельзя|невозможно)|удал[её]н\w* (?:только )?(?:вне|за пределами) (?:россии|рф)",
    ),
    "russian_speaking_team": (
        r"russian.speaking team|русскоязычн\w* команд\w*|в команде говорят по.русски",
        r"no russian.speaking (?:team|colleagues)|нерусскоязычн\w* команд\w*|в команде не говорят по.русски",
    ),
    "english_required": (
        r"english (?:is )?(?:required|mandatory)|(?:fluent|advanced) english|english\s*:?\s*(?:[abc][12]|upper.intermediate)\b|английск\w* (?:язык )?(?:обязателен|обязательно|от\b|не ниже|[abc][12]\b)|требуется английск",
        r"english (?:is )?not required|no english required|английск\w* (?:язык )?не (?:нужен|требуется|обязателен)",
    ),
}
EMPLOYMENT = {
    "full_time": r"full[ -]?time|полная занятость|полный рабочий день",
    "part_time": r"part[ -]?time|частичная занятость|неполный рабочий день",
    "contract": r"contractor|freelance|фриланс|проектная занятость",
}


def matches(pattern, text):
    return bool(re.search(r"(?<!\w)(?:" + pattern + r")(?!\w)", text, re.IGNORECASE))


def profile(item):
    title = item.get("title") or ""
    location = item.get("location") or ""
    detail = "\n".join([item.get("vacancy_text") or "", *item.get("requirements", [])])
    geo = [name for name, pattern in GEOGRAPHIES.items() if matches(pattern, location) and (
        # E.g. "worldwide except Russia" does not assert Russian availability.
        name != "Россия" or not matches(FLAGS["remote_from_russia"][1], location)
    )]
    if len(geo) > 1 and "Международные" in geo:
        geo.remove("Международные")
    flags = {}
    for name, (positive, negative) in FLAGS.items():
        # There is no affirmative evidence when the only positive match is
        # inside an explicit negation.
        text = f"{location}\n{detail}"
        no = matches(negative, text)
        remainder = re.sub(r"(?<!\w)(?:" + negative + r")(?!\w)", "", text, flags=re.IGNORECASE)
        yes = matches(positive, remainder)
        flags[name] = "unknown" if yes == no else "yes" if yes else "no"
    employment = [key for key, pattern in EMPLOYMENT.items() if matches(pattern, detail)]
    return {
        "role": next((name for name, pattern in ROLES.items() if matches(pattern, title)),
                     "other" if title.strip() else "unknown"),
        "level": next((name for name, pattern in reversed(LEVELS.items()) if matches(pattern, title)), "unknown"),
        "geographies": geo or ["unknown"], "international": any(x != "Россия" for x in geo) if geo else None,
        "work_format": item.get("work_format") or "unknown", "flags": flags,
        "employment": employment[0] if len(employment) == 1 else "unknown",
    }


def salary_summary(items):
    listed, unspecified = 0, 0
    currencies, groups = Counter(), defaultdict(list)
    periods = {
        "month": "month", "monthly": "month", "месяц": "month",
        "year": "year", "annual": "year", "yearly": "year", "год": "year",
        "hour": "hour", "hourly": "hour", "час": "hour",
        "week": "week", "weekly": "week", "неделя": "week",
        "day": "day", "daily": "day", "день": "day",
    }
    for item in items:
        if not (salary := item["salary"]):
            continue
        listed += 1
        currency = (salary.get("currency") or "").strip().upper()
        currency = {"RUR": "RUB", "₽": "RUB", "€": "EUR"}.get(currency, currency)
        currency = currency if re.fullmatch(r"[A-Z]{3}", currency) else "unknown"
        currencies[currency] += 1
        raw_period = (salary.get("period") or "").strip().casefold()
        period = periods.get(raw_period) or periods.get(raw_period.removeprefix("per ").removeprefix("в "))
        lo, hi = salary.get("min"), salary.get("max")
        if currency == "unknown" or not period or salary.get("tax") not in {"gross", "net"}:
            unspecified += 1
            continue
        if lo is not None and hi is not None and lo <= hi:
            kind, value = ("fixed", lo) if lo == hi else ("range_midpoint", (lo + hi) / 2)
        elif (lo is None) != (hi is None):
            kind, value = ("lower_bound", lo) if lo is not None else ("upper_bound", hi)
        else:
            unspecified += 1
            continue
        groups[currency, period, salary["tax"], item["employment"], kind].append(value)
    result = []
    for (currency, period, tax, employment, kind), amounts in sorted(groups.items()):
        p25, _, p75 = quantiles(amounts, n=4, method="inclusive") if len(amounts) > 1 else amounts * 3
        result.append(dict(currency=currency, period=period, tax=tax, employment=employment, metric=kind,
                           count=len(amounts), mean=mean(amounts), median=median(amounts), min=min(amounts),
                           max=max(amounts), p25=p25, p75=p75))
    return {"count": listed, "rate": listed / len(items) if items else None,
            "currencies": dict(currencies), "unusable_for_amounts": unspecified, "groups": result}
