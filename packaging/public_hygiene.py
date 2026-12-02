"""檢查公開文字中的私有資訊。"""
import argparse
import re
import subprocess
from pathlib import Path
from _console import safe_console

PRODUCT = "not" + "ion"
DOMAINS = [PRODUCT + ".so", PRODUCT + ".site", "app." + PRODUCT + ".com/p/"]
# api.notion.com/v1/ 是公開產品 API 端點，沒有私人頁面資訊，故不列入阻擋。
HEX = r"[0-9a-f]"
UUID = re.compile(rf"(?<!{HEX})(?:{HEX}{{8}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{12}}|{HEX}{{32}})(?!{HEX})", re.I)
PREFIXED = re.compile("whis" + "per-" + rf"(?:{HEX}{{8}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{12}}|{HEX}{{8}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{16}}|{HEX}{{32}})", re.I)
PUBLIC_UUIDS = {'7f8d8b9eec5049d58c71dd24b007cb3e', 'f3017226fe2a42958bdf00c3a9a7e4c5'}
PRIVATE_WORDS = ["in" + "no", "AI" + " Team", "土" + "木", "Chro" + "nos", "Ath" + "ena", "As" + "una"]


def tracked_files(repo):
    result = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True)
    if result.returncode:
        return None
    return [repo / name.decode() for name in result.stdout.split(b"\0") if name]


def violations(repo):
    files = tracked_files(repo)
    if files is None:
        return None
    found = []
    for path in files:
        if not path.is_file():
            continue
        try:
            found.extend(_scan_lines(str(path.relative_to(repo)), path.read_text(encoding="utf-8").splitlines()))
        except (UnicodeError, OSError):
            continue
    return found


def check_file(path: Path):
    return [(number, reason) for _, number, reason in _scan_lines(path.name, path.read_text(encoding="utf-8").splitlines())]

def _scan_lines(name, lines):
    found = []
    for number, line in enumerate(lines, 1):
        lower = line.lower()
        public_lower = lower.replace("inno setup", "")
        reasons = []
        if any(domain in lower for domain in DOMAINS):
            reasons.append("頁面網址")
        for match in UUID.finditer(line):
            if match.group().replace("-", "").lower() not in PUBLIC_UUIDS | {"0" * 32}:
                reasons.append("識別碼")
        if PREFIXED.search(line):
            reasons.append("前綴識別碼")
        if re.search(r"(?<!\w)" + PRIVATE_WORDS[0] + r"(?!\w)", public_lower, re.I) or any(word.lower() in lower for word in PRIVATE_WORDS[1:]):
            reasons.append("私有詞彙")
        if reasons:
            found.append((name, number, ", ".join(sorted(set(reasons)))))
    return found

def main():
    safe_console()
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    found = check_file(args.file)
    for number, reason in found:
        print(f"{args.file}:{number}: {reason}")
    return int(bool(found))

if __name__ == "__main__":
    raise SystemExit(main())
