#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把抓取结果 JSON 展开成便于阅读的提交清单（Markdown 或纯文本）。

用途：写周报时逐仓库读每条提交的首行与正文，比直接看原始 JSON 省 token，
且顺序稳定（按提交时间升序）。

用法：
  python digest_commits.py gitea-weekly-2026-12-07_2026-12-14-raw.json
  python digest_commits.py raw.json --md --limit-visibility 40
  python digest_commits.py raw.json --repo tapmind --full-body
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import List

# 命中即视为噪音的提交首行模式（大小写不敏感）
NOISE_PATTERNS = [
    "自动递增镜像版本号",
    "更新每日热榜快照",
    "数据：更新",
    "bump version",
    "release:",
    "chore(release)",
    "更新版本号至",
    "版本号递增",
]


def is_noise(first_line: str) -> bool:
    low = first_line.lower()
    return any(p.lower() in low for p in NOISE_PATTERNS)


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if "repos" not in data:
        # 兼容旧版扁平结构 {repo: {org, owner, commits}}
        data = {"meta": {}, "repos": data, "inactive_by_org": {}, "dormant_checks": {}}
    return data


def commit_date(c: dict) -> str:
    """取提交时间，用于排序和展示。

    优先 commit.committer.date（Gitea/GitHub 均以此为准）；缺失时按
    author.date → 顶层 created → created_at → timestamp 依次回退。
    只看 committer 会让缺该字段的提交排到最前，所以必须逐级回退。
    """
    cm = c.get("commit") or {}
    for candidate in (
        (cm.get("committer") or {}).get("date"),
        (cm.get("author") or {}).get("date"),
        c.get("created"),
        c.get("created_at"),
        c.get("timestamp"),
    ):
        if candidate:
            return str(candidate)
    return ""


def render(data: dict, md: bool, only_repo: str | None, full_body: bool,
           body_limit: int, hide_noise: bool) -> str:
    meta = data.get("meta", {})
    lines: List[str] = []
    if md:
        lines.append("# 提交清单")
        lines.append("")
        lines.append("- 范围：`%s ~ %s`" % (meta.get("since"), meta.get("until")))
        lines.append("- 仓库：%d 个（有提交 %d 个），提交合计 %d 条"
                     % (meta.get("total_repos", 0), meta.get("active_repos", 0),
                        meta.get("total_commits", 0)))
        lines.append("- 结论：`%s` %s" % (meta.get("verdict"), meta.get("verdict_cn", "")))
        if meta.get("warnings"):
            lines.append("- 告警：" + "；".join(meta["warnings"]))
        if meta.get("incomplete"):
            lines.append("- 缺口：%d 处（详见 meta.incomplete）" % len(meta["incomplete"]))
        lines.append("")

    for repo, info in data.get("repos", {}).items():
        if only_repo and repo != only_repo:
            continue
        items = info.get("commits", [])
        order = {id(c): i for i, c in enumerate(items)}
        # 按提交时间升序（同一时间保持抓取顺序），最早的在最上面。
        # 日期字段可能缺失，这里用三元组兜底，避免 None 参与比较抛 TypeError。
        commits = sorted(items, key=lambda c: (commit_date(c), order[id(c)]))
        head = "## %s" % repo if md else "========== %s ==========" % repo
        lines.append(head)
        lines.append("")
        lines.append("- 组织：%s｜提交：%d 条｜扫描分支：%d"
                     % (info.get("org"), len(commits), info.get("branches_scanned", 0)))
        lines.append("")
        for c in commits:
            cm = c.get("commit") or {}
            author = (cm.get("author") or {}).get("name", "?")
            date = commit_date(c)[:19].replace("T", " ")
            msg = (cm.get("message") or "").strip()
            first, _, rest = msg.partition("\n")
            marker = " （噪音）" if hide_noise and is_noise(first) else ""
            # 首行统一为「时间 | 作者 | 分支 | 说明」，日期只出现在这里一次；
            # 下面的 - 列表行不再重复日期，避免同一日期在两种语境下被误认
            lines.append("- %s | %s | %s%s"
                         % (date, author, first, marker))
            if full_body:
                for bl in rest.strip().splitlines():
                    bl = bl.strip()
                    if bl:
                        lines.append("      ~ " + bl[:body_limit])
        lines.append("")

    inactive = data.get("inactive_by_org", {})
    if inactive:
        lines.append("## 无提交仓库" if md else "========== 无提交仓库 ==========")
        for org, names in inactive.items():
            lines.append("- %s（%d 个）：%s" % (org, len(names), "、".join(names) if names else "无"))
        lines.append("")

    dormant = data.get("dormant_checks", {})
    if dormant:
        lines.append("## 停更核验" if md else "========== 停更核验 ==========")
        for name, val in dormant.items():
            if val.get("status") == "NOT_FOUND":
                lines.append("- %s：未找到该仓库" % name)
                continue
            recent = val.get("recent") or [{}]
            top = recent[0]
            if top.get("empty"):
                lines.append("- %s：默认分支 %s 无任何提交" % (name, top.get("branch")))
            elif top.get("error"):
                lines.append("- %s：核验失败 —— %s" % (name, top["error"]))
            else:
                lines.append("- %s：默认分支 %s 最近提交 %s | %s"
                             % (name, top.get("branch"), top.get("date"), top.get("message")))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="把 Gitea 周报原始 JSON 展开为提交清单")
    ap.add_argument("raw_json")
    ap.add_argument("--md", action="store_true", help="输出 Markdown（默认纯文本）")
    ap.add_argument("--repo", default=None, help="只看某个仓库")
    ap.add_argument("--full-body", action="store_true", help="输出提交正文")
    ap.add_argument("--body-limit", type=int, default=200, help="正文单行截断长度")
    ap.add_argument("--hide-noise", action="store_true", help="标记镜像版本/热榜快照等噪音提交")
    ap.add_argument("--out", default=None, help="写入文件而不是输出到 stdout")
    args = ap.parse_args()

    text = render(load(args.raw_json), args.md, args.repo, args.full_body,
                  args.body_limit, args.hide_noise)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(args.out)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
