"""README 與 docs 的本機相對連結檢查。"""
import re
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r'(?<!!)\[[^\]]*\]\(([^)]+)\)')


def broken_links() -> list[str]:
    problems = []
    for source in [ROOT / 'README.md', *sorted((ROOT / 'docs').rglob('*.md'))]:
        text = source.read_text(encoding='utf-8')
        text = re.sub(r'```.*?```', '', text, flags=re.S)
        for raw in LINK.findall(text):
            target = raw.split(' ', 1)[0].strip('<>')
            if target.startswith(('http:', 'https:', 'mailto:', '#')):
                continue
            path = unquote(target.split('#', 1)[0])
            if path and not (source.parent / path).exists():
                problems.append(f'{source.relative_to(ROOT)}: {target}')
    return problems


class DocLinkTests(unittest.TestCase):
    def test_relative_links(self):
        self.assertEqual(broken_links(), [])


if __name__ == '__main__':
    unittest.main()
