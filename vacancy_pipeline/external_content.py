import re

from .external_links import redact_urls


def scrub(value):
    if isinstance(value, str):
        return redact_urls(value)
    if isinstance(value, list):
        return [scrub(item) for item in value]
    if isinstance(value, dict):
        return {redact_urls(key): scrub(item) for key, item in value.items()}
    return value

def fit_sections(text, limit):
    """Budget in UTF-8 bytes. Retain section boundaries and the ends of oversized blocks."""
    if len(text.encode()) <= limit:
        return text, False
    if limit < 32:
        return "", True
    blocks = re.split(r"(?m)(?=^(?:.{1,90}:\s*$|требования|условия|обязанности|requirements|benefits|"
                      r"qualifications|responsibilities|how to apply|salary|location|visa|languages))",text,flags=re.I)
    blocks = [v for v in blocks if v]
    if len(blocks)>30:
        blocks = [text]
    result = [""]*len(blocks)
    left = limit
    for index,i in enumerate(sorted(range(len(blocks)),key=lambda pos:len(blocks[pos].encode()))):
        block = blocks[i]
        size = left//(len(blocks)-index)
        data = block.encode()
        if len(data)>size:
            cut = max(0,(size-7)//2)
            block = (data[:cut].decode("utf8","ignore")+"\n…\n"+data[-cut:].decode("utf8","ignore")) if cut else ""
        result[i] = block
        left -= len(block.encode())
    return "".join(result), True
