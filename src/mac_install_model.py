"""Mac 安裝器使用既有的模型清單與 SHA-256 驗證。"""
from __future__ import annotations

import argparse
from pathlib import Path

from src.model_download import ModelDownloader, dependencies, verify_file


def ensure_model(name: str, folder: Path, *, dry_run: bool = False) -> str:
    manifest = dependencies()
    if name not in manifest["models"]:
        raise ValueError("僅支援清單中的 small 或 medium 模型。")
    spec = manifest["models"][name]
    target = folder / spec["filename"]
    if dry_run:
        return "將下載並核對 SHA-256" if not target.exists() else "將核對既有模型的 SHA-256"
    folder.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if verify_file(name, manifest=manifest, folder=folder):
            return "略過（已安裝且通過 SHA-256 驗證）"
        target.unlink(missing_ok=True)
        raise ValueError("既有模型 SHA-256 或大小不符，已刪除該模型；請重新執行安裝器。")
    ModelDownloader(manifest=manifest, folder=folder).download(name)
    return "完成（SHA-256 驗證通過）"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        print(ensure_model(args.model, args.folder, dry_run=args.dry_run))
        return 0
    except (OSError, ValueError) as exc:
        print(f"失敗：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
