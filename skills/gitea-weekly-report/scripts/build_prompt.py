#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为计划任务生成一次 Gitea 周报所需的完整提示词（不依赖本机固定路径）。

把"计划任务里塞一大段提示词 + 调用外部脚本"改成：
  1）提示词从技能里取（本脚本输出），换设备、换 Agent 都能直接用；
  2）抓取、展开、体检全部走技能脚本，不再手工拼命令。

用法：
  python build_prompt.py                      # 上周自然周
  python build_prompt.py --last-week-start 2026-12-07
  python build_prompt.py --since 2026-12-07 --until 2026-12-14
  python build_prompt.py --orgs esm,game_server --base-url https://gitea.example.com
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

TEMPLATE = """生成 Gitea「上周功能更新」周报，按以下固定流程执行，不要改用其它方式抓取。

## 0. 环境
- 技能目录：{skill_dir}
- 站点：{base_url}
- 组织：{orgs}
- 时间范围：{since} ~ {until}（{basis}）
- 解释器：优先用当前可用的 python3；Windows 上若系统 Python 不可用，使用
  `C:/Users/ay/.workbuddy/binaries/python/versions/3.13.12/python.exe`（仅作回退，换设备时以 `where python` 结果为准）。
- 凭据：脚本自动读 ~/.git-credentials；缺失时用环境变量 GITEA_USER / GITEA_TOKEN，
  不要向用户索要、不要写进命令参数或日志。

## 1. 抓取（一步完成，不要在对话里手工拼 API）
```
python "{scripts}/gitea_weekly.py" {fetch_args}
```
必读输出里的 `RANGE`、`TOTAL_REPOS / ACTIVE / TOTAL_COMMITS`、`VERDICT`、
`DORMANT`（高产仓库停更核验）、`INCOMPLETE`、`WARN`。
- 若 `VERDICT=FETCH_FAILED`，停止写作，先修认证 / 网络 / 站点（401/403=凭据问题，
  404=API 路径缺 /api/v1），**不得**据此写"本周无提交"。
- 若 `INCOMPLETE>0`，周报只能称"可见范围内的部分周报"，并在核验说明里列出缺口。
- `WARN` 中"提交数为 50 的整数倍"必须回到 SKILL.md「分页截断自检」核实后再下结论。

## 2. 展开提交（不要逐个读原始 JSON，上下文会被撑爆）
```
python "{scripts}/digest_commits.py" <上一步输出的 JSON> --md --hide-noise --full-body --out <工作目录>/digest.md
```
只读这个 digest。噪音标记为「（噪音）」的行（镜像版本递增、每日热榜快照等）默认不写成功能点。

## 3. 写作
严格遵守 `{skill_dir}/SKILL.md` 的输出规则与人话化清单，重点是：
- 首行 `# 上周功能更新`，下一行写「按 `{{since}} ~ {{until}}` 整理好了。」（真实日期见第 0 节）。
- 二级标题只写仓库名；有提交的仓库才写。
- **禁止任何版本号**（0.3.190、v1.4.1、Runner 0.1.26 之类）；模型名与阈值数字可留。
- **auto-test 必须拆两个三级小节**：`### 服务端（平台）`、`### 客户端（Runner / 采集端）`，
  采集/执行/截图/性能指标归客户端，用例/调度/页面/接口归服务端。
- 禁止内部黑话（拆层、双轨、门禁、契约、单飞、幂等、代际、冷查询、熔断…），
  必须改写成用户能感知的结果；不确定时看 SKILL.md 的黑话对照表。
- 同一功能的多次提交合并成一条，不要变成提交流水账。
- 末尾列「本周无提交的仓库」清单（按组织分组）+ 原始 JSON 路径 + 数据核验说明。

## 4. 自检（必须执行，出错就改到通过）
```
python "{scripts}/lint_report.py" <周报 md> --inactive-in <抓取 JSON> --strict
```
`ERROR` 必须清零；`WARN` 逐条判断，属于黑话或表述不清的要改写。

## 5. 交付
展示周报 Markdown 与原始 JSON 两个文件，并在回复里用一句话说明本次结论
（几个仓库有提交、高产仓库是否真实停更、有无抓取缺口）。
"""


def build(args: argparse.Namespace) -> str:
    if args.since or args.until:
        if not (args.since and args.until):
            raise SystemExit("--since 与 --until 必须同时提供")
        since, until, basis = args.since, args.until, "指定范围"
        fetch_args = "--since %s --until %s" % (args.since, args.until)
    elif args.last_week_start:
        start = datetime.strptime(args.last_week_start, "%Y-%m-%d")
        end = start + timedelta(days=7)
        since, until = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
        basis = "指定周"
        fetch_args = "--last-week-start %s" % args.last_week_start
    else:
        now = datetime.now(CST)
        this_monday = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0)
        last_monday = this_monday - timedelta(days=7)
        since = last_monday.strftime("%Y-%m-%d")
        until = this_monday.strftime("%Y-%m-%d")
        basis = "自动：上周自然周"
        fetch_args = ""

    fetch_args = " ".join(x for x in [
        fetch_args,
        "--orgs %s" % args.orgs,
        "--base-url %s" % args.base_url,
        "--verify-dormant" if args.verify_dormant else "",
        "--out %s/gitea-weekly-%s_%s-raw.json" % (args.output_dir, since, until),
    ] if x)

    return TEMPLATE.format(
        skill_dir=args.skill_dir,
        scripts=args.skill_dir.rstrip("/\\") + "/scripts",
        base_url=args.base_url,
        orgs=args.orgs,
        since=since,
        until=until,
        basis=basis,
        fetch_args=fetch_args,
        output_dir=args.output_dir,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="输出 Gitea 周报计划任务提示词")
    ap.add_argument("--skill-dir", default=".")
    ap.add_argument("--base-url", default="https://gitea.adesk.com")
    ap.add_argument("--orgs", default="esm,game_server")
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    ap.add_argument("--last-week-start", default=None)
    ap.add_argument("--output-dir", default="./outputs")
    ap.add_argument("--no-verify-dormant", dest="verify_dormant",
                    action="store_false", help="不核验高产仓库停更")
    ap.add_argument("--out", default=None, help="写入文件而不是输出到 stdout")
    args = ap.parse_args()

    text = build(args)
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
