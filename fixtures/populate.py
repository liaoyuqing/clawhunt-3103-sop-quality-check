#!/usr/bin/env python3
"""数据集加载脚本的公共实现：建表、清空、按数据集插入虚构数据。

用法（一般通过 populate_bad.py / populate_clean.py / populate_warnings.py 调用）：
    python fixtures/populate.py --dataset bad --schema sop_demo --create-schema

加载会写库（TRUNCATE + INSERT），这是准备数据的一步；检查脚本本身仍然只读。
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fixtures.datasets import (  # noqa: E402
    DATASETS,
    EXPECTED_DIR,
    ConfigError,
    apply_dataset,
    checked_schema_name,
    create_schema,
)


def run(dataset, argv=None):
    parser = argparse.ArgumentParser(description="加载虚构 SOP 数据集：" + dataset)
    parser.add_argument("--dsn", default=None, help="连接串；缺省读环境变量 SOP_DB_DSN")
    parser.add_argument("--schema", default="sop_demo", help="目标 schema，默认 sop_demo")
    parser.add_argument("--create-schema", action="store_true", help="目标 schema 不存在时先创建")
    args = parser.parse_args(argv)
    dsn = (args.dsn or os.environ.get("SOP_DB_DSN", "")).strip()
    if not dsn:
        print("[config] 缺少连接串：请设置环境变量 SOP_DB_DSN 或传 --dsn", file=sys.stderr)
        return 2
    # search_path 作为连接参数传入，不接受参数占位符，只能拼标识符，所以先按白名单校验 schema 名：
    # 只允许 ^[A-Za-z_][A-Za-z0-9_]*$（最长 63 字符），不合法直接退出码 2，不连库。
    try:
        checked_schema_name(args.schema)
    except ConfigError as exc:
        print("[config] " + str(exc), file=sys.stderr)
        return 2
    if args.create_schema:
        create_schema(dsn, args.schema)
    try:
        rows = apply_dataset(dsn, args.schema, dataset)
    except Exception as exc:
        print("[load] 加载失败：" + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return 1
    expected = json.loads((EXPECTED_DIR / (dataset + ".json")).read_text(encoding="utf-8"))
    print("[load] dataset=" + dataset + " schema=" + args.schema)
    print(
        "[load] instances=" + str(len(rows["sop_instance"]))
        + " steps=" + str(len(rows["sop_step_run"]))
        + " sites=" + str(len(rows["site"]))
        + " staff=" + str(len(rows["staff_account"]))
    )
    print("[expect] " + json.dumps(expected.get("rules", expected), ensure_ascii=False, sort_keys=True))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="加载虚构 SOP 数据集")
    parser.add_argument("--dataset", required=True, choices=DATASETS)
    known, rest = parser.parse_known_args(argv)
    return run(known.dataset, rest)


if __name__ == "__main__":
    sys.exit(main())
