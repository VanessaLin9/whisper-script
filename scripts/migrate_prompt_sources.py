#!/usr/bin/env python3
"""從舊版追蹤清單建立本機清單，並補齊筆記的必要欄位。"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.platform_support import config_dir, data_dir


def migrate(repo: Path, old_ref: str, config: Path, notes_dir: Path) -> dict[str, int | str]:
    source = subprocess.run(
        ["git", "-C", str(repo), "show", f"{old_ref}:config/prompt_sources.json"],
        check=True, capture_output=True, text=True,
    )
    records = json.loads(source.stdout)["notes"]
    if not isinstance(records, list):
        raise ValueError("舊版提示詞清單格式不正確")
    backup = ""
    if notes_dir.is_dir():
        backup_dir = notes_dir.parent / f"prompt_notes.backup-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
        shutil.copytree(notes_dir, backup_dir)
        backup = str(backup_dir)
    target = config / "prompt_sources.json"
    config.mkdir(parents=True, exist_ok=True)
    created = 0
    try:
        with target.open("x", encoding="utf-8") as handle:
            json.dump({"notes": records}, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            created = 1
    except FileExistsError:
        pass

    updated = 0
    if notes_dir.is_dir():
        for record in records:
            name = record.get("filename", "")
            if not name or Path(name).name != name:
                continue
            path = notes_dir / name
            if not path.is_file():
                continue
            with path.open("rb") as handle:
                first = handle.readline()
                if first.strip() != b"---":
                    fields = [(field, str(record[field])) for field in ("key", "title") if field in record]
                    if not fields:
                        continue
                    temp = path.with_name(path.name + ".migration-tmp")
                    try:
                        with temp.open("xb") as output:
                            output.write(b"---\n")
                            for field, value in fields:
                                output.write(f"{field}: {value}\n".encode("utf-8"))
                            output.write(b"---\n")
                            handle.seek(0)
                            shutil.copyfileobj(handle, output)
                        temp.replace(path)
                    finally:
                        temp.unlink(missing_ok=True)
                    updated += 1
                    continue
                header = [first]
                for line in handle:
                    header.append(line)
                    if line.strip() == b"---":
                        break
                if header[-1].strip() != b"---":
                    continue
                header_text = b"".join(header).decode("utf-8")
                missing = [(field, str(record[field])) for field in ("key", "title")
                           if field in record and not any(line.startswith(field + ":") for line in header_text.splitlines())]
                if not missing:
                    continue
                temp = path.with_name(path.name + ".migration-tmp")
                try:
                    with temp.open("xb") as output:
                        output.write(b"".join(header[:-1]))
                        for field, value in missing:
                            output.write(f"{field}: {value}\n".encode("utf-8"))
                        output.write(header[-1])
                        shutil.copyfileobj(handle, output)
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
                updated += 1
    return {"created": created, "updated": updated, "backup": backup}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-ref", required=True, help="合併前包含舊清單的本機提交")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--config-dir", type=Path)
    parser.add_argument("--notes-dir", type=Path)
    args = parser.parse_args()
    repo = args.repo.resolve()
    result = migrate(repo, args.old_ref,
                     args.config_dir or config_dir(repo),
                     args.notes_dir or data_dir(repo) / "prompt_notes")
    print(f"本機清單建立：{result['created']}；筆記補欄位：{result['updated']}；備份：{result['backup'] or '無筆記'}")


if __name__ == "__main__":
    main()
