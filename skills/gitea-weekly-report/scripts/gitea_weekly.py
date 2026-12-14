#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gitea 周报抓取脚本（技能内置版）。

按指定时间窗口抓取一个或多个 Gitea 组织的提交记录，输出结构化 JSON，
供上层 Agent 撰写用户可读的功能周报。

设计要点（均为踩过的坑，改动前务必先读同目录 SKILL.md）：
- API 路径必须带 /api/v1，否则全部 404，会被误判成"本周无提交"。
- 仓库清单优先走 /repos/search：站点 token 常缺 read:organization，
  /orgs/{org}/repos 会 403，而 search 仍能列出该 owner 的私有仓库。
- commits 接口单页有硬上限（本站为 50），末页判定必须以"第一页实际条数"
  为基准，不能拿请求里的 limit 当页大小，否则提交被静默截断。
- 401/403 一律不重试：重试会加剧 Gitea 的登录失败保护，把账号临时锁死。
- 站点证书过期会让请求抛 CERTIFICATE_VERIFY_FAILED，很像鉴权失败；
  需先探测 /version，把 TLS 故障与凭据故障分开报告。

只依赖 Python 标准库（3.9+），无需安装第三方包。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

DEFAULT_BASE_URL = "https://gitea.adesk.com"
DEFAULT_ORGS = ["esm", "game_server"]
CST = timezone(timedelta(hours=8))
# 往常高产的仓库：命中 0 条时必须单独核验，避免把抓取故障误报成"本周无提交"
DEFAULT_HIGH_YIELD = ["auto-ad", "auto-test", "fastad", "ad-insight"]
PAGE_GUARD = 200  # 单接口最大翻页数，防止死循环

BASE = DEFAULT_BASE_URL  # 运行时按 --base-url 重写
USE_INSECURE = False


# --------------------------------------------------------------------------
# TLS / 凭据 / 底层请求
# --------------------------------------------------------------------------

def _ctx() -> ssl.SSLContext:
    return ssl._create_unverified_context() if USE_INSECURE else ssl.create_default_context()


def ensure_ssl() -> None:
    """探测 /version：证书过期时降级为不校验并告警，避免误报为凭据失效。"""
    global USE_INSECURE
    try:
        with urllib.request.urlopen(BASE + "/api/v1/version", timeout=20) as r:
            r.read()
    except Exception as exc:  # noqa: BLE001 - 需要区分证书问题与其它网络问题
        msg = str(exc)
        if "CERTIFICATE_VERIFY_FAILED" in msg or "certificate" in msg.lower():
            USE_INSECURE = True
            print("SSL_WARN: 站点证书校验失败，已降级为不校验继续抓取", file=sys.stderr)
            print("  %s" % msg, file=sys.stderr)
            print("  属站点运维问题（证书未续签），不要据此判断凭据失效", file=sys.stderr)
        else:
            print("SSL_WARN: /version 探测失败：%s" % msg, file=sys.stderr)


def load_creds(base_url: str) -> List[Tuple[str, str]]:
    """从 ~/.git-credentials 读取 host 匹配的 (user, token) 候选。

    兼容 UTF-8 与 UTF-16(LE) 混写：含 NUL 字节的行按 UTF-16 解码。
    踩过的坑——用 PowerShell 追加的行是 UTF-16，按 UTF-8 读会整行失败，
    结果长期拿着第一条已过期凭据在跑，现象是莫名其妙的 401/403。
    """
    host = urllib.parse.urlparse(base_url).netloc
    path = os.path.expanduser("~/.git-credentials")
    if not os.path.exists(path):
        return []
    with open(path, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-8", errors="ignore")
    for chunk in raw.split(b"\n"):
        if b"\x00" in chunk:
            text += "\n" + chunk.decode("utf-16-le", errors="ignore")

    creds: List[Tuple[str, str]] = []
    seen = set()
    for line in text.splitlines():
        line = line.strip().lstrip("\ufeff")
        if host not in line:
            continue
        m = re.match(r"https?://([^:/]+):([^@]+)@", line)
        if not m:
            continue
        pair = (urllib.parse.unquote(m.group(1)), urllib.parse.unquote(m.group(2)))
        if pair not in seen:
            seen.add(pair)
            creds.append(pair)
    return creds


def api(path: str, params: Optional[dict], user: str, token: str, retry: int = 3):
    """带认证的 GET；401/403 立即返回错误标记（不重试）。"""
    url = BASE + "/api/v1" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/json")
    auth = base64.b64encode(("%s:%s" % (user or "", token or "")).encode()).decode()
    req.add_header("Authorization", "Basic " + auth)

    last = ""
    for _ in range(max(1, retry)):
        try:
            with urllib.request.urlopen(req, timeout=60, context=_ctx()) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "ignore")[:200]
            except Exception:  # noqa: BLE001
                pass
            last = "HTTP %s %s %s" % (exc.code, path, detail)
            if exc.code in (401, 403):
                return {"__error__": last}
            time.sleep(1.5)
        except Exception as exc:  # noqa: BLE001
            last = "%s %s" % (path, exc)
            time.sleep(1.5)
    return {"__error__": last}


def pick_cred(creds: List[Tuple[str, str]]) -> Tuple[Optional[Tuple[str, str]], str]:
    """逐个试探凭据，返回 ((user, token), 最后错误)。

    本站 token 常只有 write:repository、缺 read:user，/api/v1/user 会 403，
    不能用它做自检；改用 /repos/search 探测真实抓取能力。
    """
    last = ""
    for user, token in creds:
        r = api("/repos/search", {"limit": 1}, user, token, retry=1)
        if isinstance(r, dict) and r.get("__error__"):
            last = r["__error__"]
            continue
        return (user, token), ""
    return None, last


# --------------------------------------------------------------------------
# 仓库 / 分支 / 提交
# --------------------------------------------------------------------------

def list_repos(org: str, user: str, token: str) -> Tuple[List[dict], str]:
    """返回 (repo 列表, 错误串)。错误必须与"该组织确实没有仓库"区分开。"""
    repos: List[dict] = []
    error = ""

    page = 1
    while page <= PAGE_GUARD:
        d = api("/repos/search", {"limit": 50, "page": page}, user, token)
        if isinstance(d, dict) and d.get("__error__"):
            error = d["__error__"]
            break
        items = (d or {}).get("data", []) if isinstance(d, dict) else []
        if not items:
            break
        for item in items:
            owner = ((item.get("owner") or {}).get("login") or "").lower()
            if owner == org.lower():
                repos.append(item)
        if len(items) < 50:
            break
        page += 1

    if not repos:  # search 拿不到该 owner 时回退到 orgs 接口
        page = 1
        while page <= PAGE_GUARD:
            d = api("/orgs/%s/repos" % org, {"limit": 50, "page": page}, user, token)
            if isinstance(d, dict) and d.get("__error__"):
                error = "%s（回退 /orgs 接口同样失败）" % d["__error__"]
                break
            if not isinstance(d, list) or not d:
                break
            repos.extend(d)
            if len(d) < 50:
                break
            page += 1

    dedup = {r.get("full_name"): r for r in repos}
    return list(dedup.values()), error


def list_branches(owner: str, repo: str, user: str, token: str) -> Tuple[List[str], str]:
    """分页读取全部分支名；失败返回 (已取到的分支, 错误串)。"""
    names: List[str] = []
    page = 1
    page_size = None
    while page <= PAGE_GUARD:
        d = api("/repos/%s/%s/branches" % (owner, repo), {"limit": 100, "page": page}, user, token)
        if isinstance(d, dict) and d.get("__error__"):
            return names, d["__error__"]
        if not isinstance(d, list) or not d:
            break
        names.extend(b.get("name") for b in d if b.get("name"))
        if page_size is None:
            page_size = len(d)
        if len(d) < page_size:
            break
        page += 1
    return names, ""


def fetch_commits(owner: str, repo: str, since: str, until: str,
                  branch: str, user: str, token: str) -> Tuple[List[dict], str]:
    """分页拉取 [since, until] 内提交，按实际页大小判末页。"""
    got: List[dict] = []
    page = 1
    page_size = None
    while page <= PAGE_GUARD:
        d = api("/repos/%s/%s/commits" % (owner, repo),
                {"limit": 100, "page": page, "sha": branch, "since": since, "until": until},
                user, token)
        if isinstance(d, dict) and d.get("__error__"):
            return got, d["__error__"]
        if not isinstance(d, list) or not d:
            break
        for c in d:
            date = ((c.get("commit") or {}).get("committer") or {}).get("date") or ""
            # 服务端可能忽略 since/until，客户端再按左闭右开过滤一次
            if date and not (since <= date < until):
                continue
            got.append(c)
        if page_size is None:
            page_size = len(d)
        if len(d) < page_size:
            break
        page += 1
    return got, ""


def probe_recent(owner: str, repo: str, user: str, token: str, limit: int = 5) -> List[dict]:
    """查询默认分支最近若干条提交，用于区分真实停更与抓取故障。"""
    detail = api("/repos/%s/%s" % (owner, repo), None, user, token)
    branch = "master"
    if isinstance(detail, dict) and not detail.get("__error__"):
        branch = detail.get("default_branch") or branch
    d = api("/repos/%s/%s/commits" % (owner, repo), {"limit": limit, "sha": branch}, user, token)
    if isinstance(d, dict) and d.get("__error__"):
        return [{"error": d["__error__"], "branch": branch}]
    if not isinstance(d, list):
        return [{"error": "unexpected response", "branch": branch}]
    out = []
    for c in d[:limit]:
        cm = c.get("commit") or {}
        out.append({
            "branch": branch,
            "date": ((cm.get("committer") or {}).get("date") or "")[:19],
            "message": (cm.get("message") or "").strip().splitlines()[0][:80] if cm.get("message") else "",
        })
    return out or [{"branch": branch, "empty": True}]


# --------------------------------------------------------------------------
# 时间窗口
# --------------------------------------------------------------------------

def default_range(now: Optional[datetime] = None) -> Tuple[str, str]:
    """上周自然周（北京时间周一 00:00 起，左闭右开）。"""
    now = now or datetime.now(CST)
    this_monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    last_monday = this_monday - timedelta(days=7)
    fmt = "%Y-%m-%dT00:00:00+08:00"
    return last_monday.strftime(fmt), this_monday.strftime(fmt)


def resolve_range(args: argparse.Namespace) -> Tuple[str, str, str]:
    """返回 (since, until, 判定依据)。"""
    if args.since or args.until:
        if not (args.since and args.until):
            raise SystemExit("--since 与 --until 必须同时提供")
        since = args.since + "T00:00:00+08:00"
        until = args.until + "T00:00:00+08:00"
        return since, until, "user"
    if args.last_week_start:  # 计划任务场景：显式指定"哪一周的周一"
        start = datetime.strptime(args.last_week_start, "%Y-%m-%d").replace(tzinfo=CST)
        end = start + timedelta(days=7)
        fmt = "%Y-%m-%dT00:00:00+08:00"
        return start.strftime(fmt), end.strftime(fmt), "week"
    since, until = default_range()
    return since, until, "auto"


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def build_report(args: argparse.Namespace) -> int:
    global BASE
    BASE = args.base_url.rstrip("/")

    orgs = [o.strip() for o in args.orgs.split(",") if o.strip()]
    high_yield = [r.strip() for r in args.high_yield.split(",") if r.strip()]

    if args.token:
        creds = [(args.user or "", args.token)]
    else:
        creds = load_creds(BASE)
    if not creds:
        print("NO_CREDENTIAL: 未找到 %s 的凭据（可用 --user/--token 或环境变量 "
              "GITEA_USER/GITEA_TOKEN 提供）" % urllib.parse.urlparse(BASE).netloc,
              file=sys.stderr)
        return 1

    if not args.no_ssl_check:
        ensure_ssl()

    picked, err = pick_cred(creds)
    if not picked:
        print("AUTH_FAILED: %d 条候选凭据全部不可用" % len(creds), file=sys.stderr)
        print("  %s" % (err or ""), file=sys.stderr)
        print("  401 = token 无效/已删除；403 = token 缺 scope，或账号被登录保护临时锁定",
              file=sys.stderr)
        if "prohibited from signing in" in err:
            print("  属临时锁定，勿密集重试", file=sys.stderr)
        print("  这是凭据级故障，禁止据此得出「本期无提交」结论", file=sys.stderr)
        return 2
    user, token = picked
    if not args.quiet:
        print("AUTH_OK: user=%s（候选 %d 条，选定第 %d 条可用）"
              % (user, len(creds), creds.index(picked) + 1), file=sys.stderr)

    since, until, basis = resolve_range(args)
    if not args.quiet:
        print("RANGE: %s ~ %s (%s)" % (since, until, basis), file=sys.stderr)

    result: Dict[str, dict] = {}
    started = time.time()
    incomplete: List[str] = []
    org_errors: Dict[str, str] = {}
    repo_index: Dict[str, Tuple[str, str, str]] = {}   # name -> (org, owner, default_branch)
    active: Dict[str, int] = {}
    inactive: Dict[str, List[str]] = {o: [] for o in orgs}

    for org in orgs:
        repos, e = list_repos(org, user, token)
        if e:
            org_errors[org] = e
            if not args.quiet:
                print("[%s] REPO_LIST_FAILED -> %s" % (org, e), file=sys.stderr)
            continue
        if not args.quiet:
            print("[%s] repos=%d" % (org, len(repos)), file=sys.stderr)

        for r in repos:
            name = r.get("name")
            if not name:
                continue
            owner = (r.get("owner") or {}).get("login") or org
            repo_index[name] = (org, owner, r.get("default_branch") or "master")

            branches, berr = list_branches(owner, name, user, token)
            if berr:
                incomplete.append("%s/%s 分支列表: %s" % (org, name, berr))
            if not branches:
                branches = [repo_index[name][2]]

            by_sha: Dict[str, dict] = {}
            branch_stats: Dict[str, int] = {}
            for b in branches:
                commits, cerr = fetch_commits(owner, name, since, until, b, user, token)
                if cerr:
                    incomplete.append("%s/%s@%s 提交: %s" % (org, name, b, cerr))
                branch_stats[b] = len(commits)
                for c in commits:
                    sha = c.get("sha")
                    if not sha:
                        continue
                    c["__branch__"] = b
                    by_sha.setdefault(sha, c)

            if by_sha:
                result[name] = {
                    "org": org,
                    "owner": owner,
                    "default_branch": repo_index[name][2],
                    "branches_scanned": len(branches),
                    "branch_stats": branch_stats,
                    "commits": list(by_sha.values()),
                }
                active[name] = len(by_sha)
            else:
                inactive[org].append(name)

            if not args.quiet:
                print("  %-24s branches=%-3d commits=%d"
                      % (name, len(branches), len(by_sha)), file=sys.stderr)

    total = sum(len(v["commits"]) for v in result.values())

    # ---- 结论定性 ----
    if total == 0 and (org_errors or not repo_index):
        verdict, verdict_cn = "FETCH_FAILED", "抓取失败，禁止解读为「本期无提交」"
    elif total == 0:
        verdict, verdict_cn = "NO_COMMITS", "仓库清单已拉取（共 %d 个），本期确实无提交" % len(repo_index)
    else:
        verdict, verdict_cn = "OK", "抓取正常"

    # ---- 分页完整性自检 ----
    warnings: List[str] = []
    for name, n in active.items():
        if n % 50 == 0:
            warnings.append("%s 提交数 %d（50 的整数倍），需确认是否被单页上限截断" % (name, n))
    for name, info in result.items():
        shas = [c.get("sha") for c in info["commits"]]
        if len(set(shas)) != len(shas):
            warnings.append("%s 去重异常：uniq_sha != len(commits)" % name)

    # ---- 高产仓库停更核验 ----
    dormant: Dict[str, dict] = {}
    if args.verify_dormant:
        for name in high_yield:
            if name in active:
                continue
            hit = repo_index.get(name)
            if not hit:
                dormant[name] = {"status": "NOT_FOUND", "note": "未在任何组织找到该仓库"}
                continue
            org, owner, _ = hit
            recent = probe_recent(owner, name, user, token)
            dormant[name] = {"status": "DORMANT" if "date" in recent[0] else "UNKNOWN",
                             "org": org, "recent": recent}

    payload = {
        "meta": {
            "base_url": BASE,
            "orgs": orgs,
            "since": since,
            "until": until,
            "range_basis": basis,
            "generated_at": datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
            "elapsed_sec": round(time.time() - started, 1),
            "user": user,
            "total_repos": len(repo_index),
            "active_repos": len(active),
            "total_commits": total,
            "verdict": verdict,
            "verdict_cn": verdict_cn,
            "org_errors": org_errors,
            "incomplete": incomplete,
            "warnings": warnings,
        },
        "repos": {k: v for k, v in sorted(result.items(), key=lambda kv: -len(kv[1]["commits"]))},
        "inactive_by_org": {o: sorted(v) for o, v in inactive.items()},
        "dormant_checks": dormant,
    }

    out = args.out or os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "gitea-weekly-%s_%s-raw.json" % (since[:10], until[:10]))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    if not args.quiet:
        print("TOTAL_REPOS=%d ACTIVE=%d TOTAL_COMMITS=%d"
              % (len(repo_index), len(active), total), file=sys.stderr)
        print("VERDICT=%s  %s" % (verdict, verdict_cn), file=sys.stderr)
        for w in warnings:
            print("  WARN: %s" % w, file=sys.stderr)
        for key, val in dormant.items():
            if val["status"] == "NOT_FOUND":
                print("  DORMANT %-12s %s" % (key, val["note"]), file=sys.stderr)
                continue
            head = val["recent"][0]
            print("  DORMANT %-12s 默认分支=%s 最近提交=%s | %s"
                  % (key, head.get("branch"), head.get("date", "-"), head.get("message", "-")),
                  file=sys.stderr)
        if incomplete:
            print("  INCOMPLETE=%d 见输出 JSON 的 meta.incomplete" % len(incomplete), file=sys.stderr)

    print(out)
    if args.strict and (verdict == "FETCH_FAILED" or incomplete):
        return 3
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="抓取 Gitea 组织提交并输出周报用 JSON",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  gitea_weekly.py --orgs esm,game_server --verify-dormant\n"
               "  gitea_weekly.py --since 2026-12-07 --until 2026-12-14 --out /tmp/w.json")
    ap.add_argument("--base-url", default=os.environ.get("GITEA_BASE_URL", DEFAULT_BASE_URL),
                    help="Gitea 站点地址，默认取环境变量 GITEA_BASE_URL 或 %s" % DEFAULT_BASE_URL)
    ap.add_argument("--orgs", default=",".join(DEFAULT_ORGS), help="逗号分隔的组织名")
    ap.add_argument("--since", default=None, help="开始日期 YYYY-MM-DD（含）")
    ap.add_argument("--until", default=None, help="结束日期 YYYY-MM-DD（不含）")
    ap.add_argument("--last-week-start", default=None,
                    help="直接指定某一周的周一 YYYY-MM-DD，取该周一到下周一（计划任务用）")
    ap.add_argument("--high-yield", default=",".join(DEFAULT_HIGH_YIELD),
                    help="高产仓库清单，0 条时单独核验")
    ap.add_argument("--verify-dormant", action="store_true", help="核验高产仓库 0 提交的原因")
    ap.add_argument("--out", default=None, help="输出 JSON 路径")
    ap.add_argument("--user", default=os.environ.get("GITEA_USER"), help="用户名（优先于凭据文件）")
    ap.add_argument("--token", default=os.environ.get("GITEA_TOKEN"), help="访问令牌（优先于凭据文件）")
    ap.add_argument("--no-ssl-check", action="store_true", help="跳过证书探测")
    ap.add_argument("--strict", action="store_true", help="抓取失败或存在缺口时以非零码退出")
    ap.add_argument("--quiet", action="store_true", help="只在新 stdout 输出结果 JSON 路径")
    args = ap.parse_args()
    return build_report(args)


if __name__ == "__main__":
    sys.exit(main())
