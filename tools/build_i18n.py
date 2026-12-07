"""Embed i18n_strings.T into sleep_pod_dashboard.html (the I18N object). Run from examples/iot_esp32s3."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from i18n_strings import T  # noqa: E402

TOKEN = re.compile(r"#|\{POD\}|\{FLT\}|\{NAME\}|\{X\}")


def to_regex(th: str) -> str:
    out, last = [], 0
    for m in TOKEN.finditer(th):
        out.append(re.escape(th[last:m.start()]))
        out.append({"#": r"(-?\d+(?:\.\d+)?)", "{POD}": r"([A-Z0-9]{2,4}-\d{1,3})", "{FLT}": r"([A-Z0-9]{2,3}\d{1,4})",
                    "{NAME}": r"([^·:()]+?)", "{X}": r"([^·:]+?)"}[m.group()])
        last = m.end()
    out.append(re.escape(th[last:]))
    return "^" + "".join(out) + "$"


exact, patterns = {}, []
for th, en, zh in T:
    if TOKEN.search(th):
        lit = len(TOKEN.sub("", th))
        patterns.append((lit, to_regex(th), re.sub(r"\{(\d)\}", r"$\1", en), re.sub(r"\{(\d)\}", r"$\1", zh)))
    else:
        exact[th] = [en, zh]
patterns.sort(key=lambda p: -p[0])   # most literal text first = most specific first
js_pats = ",".join(f"[new RegExp({json.dumps(r, ensure_ascii=False)}),{json.dumps(e, ensure_ascii=False)},{json.dumps(z, ensure_ascii=False)}]"
                   for _, r, e, z in patterns)
obj = f"const I18N = {{ exact: {json.dumps(exact, ensure_ascii=False)}, patterns: [{js_pats}] }};   /* I18N_DATA */"

html = ROOT / "sleep_pod_dashboard.html"
s = html.read_text(encoding="utf-8")
new, n = re.subn(r"const I18N = \{.*?\};   /\* I18N_DATA \*/", lambda _: obj, s, count=1, flags=re.S)
assert n == 1, "I18N_DATA marker not found"
html.write_text(new, encoding="utf-8", newline="")
print(f"embedded {len(exact)} exact + {len(patterns)} patterns")
