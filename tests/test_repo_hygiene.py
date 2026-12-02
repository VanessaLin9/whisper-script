"""檢查追蹤檔案是否意外含有私有頁面識別資訊。"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


PRODUCT = "not" + "ion"
DOMAINS = [PRODUCT + ".so", PRODUCT + ".site", "app." + PRODUCT + ".com/p/"]
# api.notion.com/v1/ 是公開產品 API 端點，沒有私人頁面資訊，故不列入阻擋。
HEX = r"[0-9a-f]"
UUID = re.compile(rf"(?<!{HEX})(?:{HEX}{{8}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{12}}|{HEX}{{32}})(?!{HEX})", re.I)
PREFIXED = re.compile("whis" + "per-" + rf"(?:{HEX}{{8}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{12}}|{HEX}{{8}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{16}}|{HEX}{{32}})", re.I)
# Microsoft 公開識別碼：WebView2 固定下載網址的路徑段、WebView2 Runtime 的 EdgeUpdate 用戶端代碼。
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
            lines = path.read_text(encoding="utf-8").splitlines()
        except (UnicodeError, OSError):
            continue
        for number, line in enumerate(lines, 1):
            lower = line.lower()
            public_lower = lower.replace("inno setup", "")
            reasons = []
            if any(domain in lower for domain in DOMAINS):
                reasons.append("頁面網址")
            for match in UUID.finditer(line):
                value = match.group().replace("-", "").lower()
                if value != "0" * 32 and value not in PUBLIC_UUIDS:  # 全零 UUID 是測試假值。
                    reasons.append("識別碼")
            if PREFIXED.search(line):
                reasons.append("前綴識別碼")
            if re.search(r"(?<!\w)" + PRIVATE_WORDS[0] + r"(?!\w)", public_lower, re.I) or any(word.lower() in lower for word in PRIVATE_WORDS[1:]):
                reasons.append("私有詞彙")
            if reasons:
                found.append((str(path.relative_to(repo)), number, ", ".join(sorted(set(reasons)))))
    return found


class RepoHygieneTests(unittest.TestCase):
    def test_current_repo(self):
        root = Path(__file__).resolve().parents[1]
        found = violations(root)
        if found is None:
            self.skipTest("目前目錄不是 git 工作目錄，略過追蹤檔案檢查")
        self.assertEqual(found, [], "\n".join(f"{path}:{line}: {reason}" for path, line, reason in found))

    def test_fake_repo_detects_private_page_patterns(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            file = root / "sample.txt"
            file.write_text("https://not" + "ion.so/page\n" + "11111111-1111-" + "1111-1111-111111111111\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "sample.txt"], check=True)
            found = violations(root)
            self.assertEqual([(item[0], item[1]) for item in found], [("sample.txt", 1), ("sample.txt", 2)])

    def test_fake_values_and_hash_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "sample.txt").write_text("00000000-0000-0000-0000-000000000000\n" + "a" * 64 + "\nexample-page-id\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "sample.txt"], check=True)
            self.assertEqual(violations(root), [])

    def test_public_identifiers_case_insensitive_and_other_identifier_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "sample.txt").write_text(
                "7F8D8B9E-EC50-49D5-8C71-DD24B007CB3E\n"
                "F3017226FE2A42958BDF00C3A9A7E4C5\n"
                "1234567890ABCDEF" + "1234567890ABCDEF\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "sample.txt"], check=True)
            self.assertEqual([(path, line) for path, line, _ in violations(root)], [("sample.txt", 3)])


if __name__ == "__main__":
    unittest.main()
