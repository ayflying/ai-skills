#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""周报体检：格式与措辞的确定性检查，避免靠肉眼漏项。

只做机器可判定的规则（版本号、内部黑话、auto-test 分端、空章节、清单缺失等），
语义层面的"是否说人话"仍需人工/模型判断。

用法：
  python lint_report.py ../outputs/2026-12-07_2026-12-14.md --strict
  python lint_report.py report.md --inactive-in raw.json

退出码：0 = 无 ERROR；1 = 存在 ERROR；--strict 时 WARN 也计为失败。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from typing import List, Tuple

# 正文禁止出现的版本号形态：0.3.190 / v1.4.1 / 1.2（纯数字三元组）/ Runner 0.1.26
VERSION_PATTERNS = [
    re.compile(r"\bv\d+\.\d+(\.\d+)?\b", re.I),
    re.compile(r"\b\d+\.\d+\.\d+\b"),
    re.compile(r"\b(?:runner|bridge|客户端|服务端|平台)\s*\d+\.\d+(?:\.\d+)?\b", re.I),
]

# 内部黑话 → 建议改法（命中即 WARN，提示换成用户能懂的说法）
JARGON = {
    "拆层": "合并冗余的代码分层",
    "双轨": "新旧两套实现并存",
    "门禁": "自动检查/校验",
    "契约": "接口约定/设计文档",
    "单飞": "同一请求只打一次上游",
    "幂等": "重复执行不会产生重复效果",
    "代际": "配置版本号（防旧覆盖新）",
    "底座": "基础能力/底层服务",
    "降级": "自动切换到备用方案",
    "熔断": "连续失败自动停止",
    "看门狗": "超时监控",
    "冷查询": "首次打开时的慢查询",
    "原子": "要么全成功要么全不做",
    "收敛": "统一/合并",
    "桩": "占位实现",
    "水位": "容量上限",
    "灰度": "小范围先上线",
    "编排": "部署配置",
    "落库": "写入数据库",
    "反选": "反向筛选",
}

# 允许保留在正文的"像版本号"的数字（模型名、平台版本、阈值）
ALLOWLIST_CONTEXT = [
    re.compile(r"Android\s*\d+", re.I),
    re.compile(r"gpt-image\s*[\d.]+", re.I),
    re.compile(r"seedance\s*[\d.]+", re.I),
    re.compile(r"iOS\s*\d+", re.I),
]


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def strip_code(text: str) -> str:
    """去掉代码块与行内代码，避免把命令、路径误判为正文内容。"""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"`[^`]*`", "", text)
    return text


def check(path: str, inactive_in: str | None) -> Tuple[List[str], List[str]]:
    raw = read(path)
    body = strip_code(raw)
    errors: List[str] = []
    warns: List[str] = []

    lines = raw.splitlines()

    # 1. 标题与时间范围
    if not lines or not lines[0].strip().startswith("# 上周功能更新"):
        errors.append("首行必须是「# 上周功能更新」")
    if "整理好了" not in raw[:400]:
        errors.append("开头缺少时间范围说明行（按 `A ~ B` 整理好了）")

    # 2. 仓库章节
    h2 = [ln[3:].strip() for ln in lines if ln.startswith("## ")]
    if not h2:
        errors.append("没有任何二级标题（仓库章节）")
    for name in h2:
        if "/" in name and not name.startswith("esm /") and not name.startswith("game_server /"):
            warns.append("二级标题「%s」含斜杠，确认是否两个组织同名仓库" % name)

    # 3. 版本号
    for pat in VERSION_PATTERNS:
        for m in pat.finditer(body):
            snippet = body[max(0, m.start() - 30):m.end() + 30].replace("\n", " ")
            if any(a.search(body[max(0, m.start() - 20):m.end() + 20]) for a in ALLOWLIST_CONTEXT):
                continue
            errors.append("正文出现版本号「%s」：…%s…" % (m.group(0), snippet.strip()))

    # 4. 内部黑话
    for word, hint in JARGON.items():
        if word in body:
            idx = body.find(word)
            snippet = body[max(0, idx - 25):idx + 25].replace("\n", " ")
            warns.append("疑似内部黑话「%s」（建议：%s）：…%s…" % (word, hint, snippet.strip()))

    # 5. auto-test 分端
    auto_test_present = any(re.fullmatch(r"auto-test", n) for n in h2)
    if auto_test_present:
        for need in ["### 服务端（平台）", "### 客户端（Runner / 采集端）"]:
            if need not in raw:
                errors.append("auto-test 章节缺少小标题「%s」" % need)

    # 6. 空标题 / 无条目章节（清单类章节允许只有一行汇总，不要求列表项）
    LISTING_SECTIONS = ("无提交", "停更核验")
    current = None
    has_content = False
    for ln in lines + ["## __END__"]:
        if ln.startswith("## "):
            if current and not has_content and not any(k in current for k in LISTING_SECTIONS):
                errors.append("章节「%s」没有任何功能点" % current)
            current = ln[3:].strip()
            has_content = False
        elif ln.strip() and not ln.startswith("#"):
            has_content = True

    # 7. 禁用段落
    if "建议补入的前置成果" in raw:
        errors.append("不得出现「建议补入的前置成果」段落")

    # 8. 无提交清单与原始 JSON 路径
    if "无提交" not in raw and "无提交的仓库" not in raw:
        warns.append("末尾缺少「本周无提交的仓库」清单")
    if ".json" not in raw:
        errors.append("末尾缺少原始 JSON 文件路径")

    # 9. 无提交清单与抓取结果交叉核对
    if inactive_in:
        data = json.loads(read(inactive_in))
        meta = data.get("meta", {})
        inactive = data.get("inactive_by_org", {})
        for org, names in inactive.items():
            missing = [n for n in names if n not in raw]
            if len(missing) == len(names) and names:
                warns.append("无提交清单可能没写全：%s 有 %d 个仓库无提交，正文未出现" % (org, len(names)))
            elif missing:
                warns.append("%s 无提交清单缺 %d 个：%s" % (org, len(missing), "、".join(missing[:5])))
        if meta.get("total_commits") and str(meta["total_commits"]) not in raw:
            warns.append("正文未提及总提交数 %s，建议在核验说明中写出" % meta["total_commits"])
        if meta.get("warnings"):
            warns.append("抓取阶段有告警未处理：%s" % "；".join(meta["warnings"]))

    # 10. 功能点长度
    for ln in lines:
        if re.match(r"^\s*-\s", ln) and len(ln) > 600:
            warns.append("功能点过长（%d 字），建议拆分：%s…" % (len(ln), ln[:40]))

    return errors, warns


def main() -> int:
    ap = argparse.ArgumentParser(description="Gitea 周报格式与措辞体检")
    ap.add_argument("report_md")
    ap.add_argument("--inactive-in", default=None, help="对应抓取 JSON，用于核对无提交清单")
    ap.add_argument("--strict", action="store_true", help="WARN 也视为失败")
    args = ap.parse_args()

    errors, warns = check(args.report_md, args.inactive_in)
    for e in errors:
        print("ERROR  " + e)
    for w in warns:
        print("WARN   " + w)
    print("\nERROR=%d WARN=%d" % (len(errors), len(warns)))
    if errors or (args.strict and warns):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
