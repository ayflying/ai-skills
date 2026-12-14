#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gitea-weekly-report 技能的离线单元测试。

全部使用假的 api 响应，不访问真实 Gitea，不读取真实凭据。
运行：python -m unittest discover -s skills/gitea-weekly-report/scripts -p "test_*.py"
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gitea_weekly as gw  # noqa: E402
import digest_commits as dc  # noqa: E402
import lint_report as lr  # noqa: E402

CST = timezone(timedelta(hours=8))


def commit(sha, date, message="feat: x", author="tester"):
    return {
        "sha": sha,
        "commit": {
            "author": {"name": author},
            "committer": {"date": date},
            "message": message,
        },
    }


class FakeApi:
    """按路径前缀返回预设响应的假 api，记录调用次数。"""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, path, params=None, user="", token="", retry=3):
        self.calls.append((path, dict(params or {})))
        for prefix, responder in self.routes:
            if path.startswith(prefix):
                return responder(path, params or {})
        return {"__error__": "HTTP 404 /api/v1%s" % path}


class FetchCommitsTest(unittest.TestCase):
    """末页判定必须按实际页大小，而不是请求里的 limit。"""

    def _patch(self, fake):
        self._orig = gw.api
        gw.api = fake

    def tearDown(self):
        if hasattr(self, "_orig"):
            gw.api = self._orig

    def test_pagination_uses_actual_page_size(self):
        page_size = 50
        pages = {1: 50, 2: 50, 3: 20}  # 共 120 条，每页 50

        def responder(path, params):
            n = pages.get(params["page"], 0)
            start = (params["page"] - 1) * page_size
            return [commit("sha%d" % (start + i), "2026-12-08T10:00:00+08:00")
                    for i in range(n)]

        fake = FakeApi([("/repos/esm/demo/commits", responder)])
        self._patch(fake)
        got, err = gw.fetch_commits("esm", "demo",
                                    "2026-12-07T00:00:00+08:00",
                                    "2026-12-14T00:00:00+08:00",
                                    "master", "u", "t")
        self.assertEqual(err, "")
        self.assertEqual(len(got), 120)
        self.assertEqual(len({c["sha"] for c in got}), 120)

    def test_since_until_filtered_client_side(self):
        """服务端忽略 since/until 时，客户端必须按左闭右开再过滤。"""

        def responder(path, params):
            if params.get("page", 1) != 1:
                return []
            return [
                commit("in-range", "2026-12-08T10:00:00+08:00"),
                commit("too-old", "2026-11-01T10:00:00+08:00"),
                commit("on-until", "2026-12-14T00:00:00+08:00"),  # 右端开区间，应剔除
            ]

        self._patch(FakeApi([("/repos/esm/demo/commits", responder)]))
        got, _ = gw.fetch_commits("esm", "demo",
                                  "2026-12-07T00:00:00+08:00",
                                  "2026-12-14T00:00:00+08:00",
                                  "master", "u", "t")
        self.assertEqual([c["sha"] for c in got], ["in-range"])

    def test_error_is_surfaced_not_empty(self):
        self._patch(FakeApi([("/repos/esm/demo/commits",
                              lambda p, q: {"__error__": "HTTP 403 login prohibited"})]))
        got, err = gw.fetch_commits("esm", "demo", "2026-12-07T00:00:00+08:00",
                                    "2026-12-14T00:00:00+08:00", "master", "u", "t")
        self.assertEqual(got, [])
        self.assertIn("403", err)


class ListReposTest(unittest.TestCase):
    def tearDown(self):
        if hasattr(self, "_orig"):
            gw.api = self._orig

    def test_search_filters_by_owner_and_dedups(self):
        def responder(path, params):
            if params["page"] != 1:
                return {"data": []}
            return {"data": [
                {"full_name": "esm/a", "name": "a", "owner": {"login": "esm"}},
                {"full_name": "other/b", "name": "b", "owner": {"login": "other"}},
                {"full_name": "esm/a", "name": "a", "owner": {"login": "esm"}},
            ]}

        self._orig = gw.api
        gw.api = FakeApi([("/repos/search", responder),
                          ("/orgs/esm/repos", lambda p, q: [])])
        repos, err = gw.list_repos("esm", "u", "t")
        self.assertEqual(err, "")
        self.assertEqual([r["name"] for r in repos], ["a"])

    def test_falls_back_to_org_endpoint(self):
        def search(path, params):
            return {"data": []}

        def orgs(path, params):
            if params["page"] > 1:
                return []
            return [{"full_name": "esm/a", "name": "a", "owner": {"login": "esm"}}]

        self._orig = gw.api
        gw.api = FakeApi([("/repos/search", search), ("/orgs/esm/repos", orgs)])
        repos, err = gw.list_repos("esm", "u", "t")
        self.assertEqual([r["name"] for r in repos], ["a"])
        self.assertEqual(err, "")


class RangeTest(unittest.TestCase):
    def test_default_range_is_last_natural_week(self):
        now = datetime(2026, 12, 14, 8, 30, tzinfo=CST)  # 周一上午
        since, until = gw.default_range(now)
        self.assertEqual(since, "2026-12-07T00:00:00+08:00")
        self.assertEqual(until, "2026-12-14T00:00:00+08:00")

    def test_default_range_on_sunday(self):
        now = datetime(2026, 12, 13, 23, 0, tzinfo=CST)  # 周日晚上
        since, until = gw.default_range(now)
        self.assertEqual(since, "2026-11-30T00:00:00+08:00")
        self.assertEqual(until, "2026-12-07T00:00:00+08:00")

    def test_last_week_start_pins_week(self):
        args = type("A", (), {"since": None, "until": None,
                              "last_week_start": "2026-12-07"})()
        since, until, basis = gw.resolve_range(args)
        self.assertEqual((since, until, basis),
                         ("2026-12-07T00:00:00+08:00", "2026-12-14T00:00:00+08:00", "week"))


class CredTest(unittest.TestCase):
    def test_utf16_lines_are_parsed(self):
        content = (
            b"https://user1:tok1@gitea.adesk.com\n"
            + "https://user2:tok2@gitea.adesk.com".encode("utf-16-le")
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".git-credentials")
            with open(path, "wb") as f:
                f.write(content)
            orig_expand = os.path.expanduser
            os.path.expanduser = lambda p: path if p == "~/.git-credentials" else orig_expand(p)
            try:
                creds = gw.load_creds("https://gitea.adesk.com")
            finally:
                os.path.expanduser = orig_expand
        self.assertIn(("user1", "tok1"), creds)
        self.assertIn(("user2", "tok2"), creds)


class DigestTest(unittest.TestCase):
    def _payload(self):
        return {
            "meta": {"since": "2026-12-07T00:00:00+08:00",
                     "until": "2026-12-14T00:00:00+08:00",
                     "total_repos": 1, "active_repos": 1, "total_commits": 2,
                     "verdict": "OK", "verdict_cn": "抓取正常",
                     "warnings": ["demo 提交数 50（50 的整数倍），需确认是否被单页上限截断"],
                     "incomplete": []},
            # 故意打乱输入顺序，验证渲染时按时间升序重排
            "repos": {"demo": {"org": "esm", "branches_scanned": 1, "commits": [
                commit("old", "2026-12-08T10:00:00+08:00", "自动递增镜像版本号至 0.2.110"),
                commit("new", "2026-12-09T10:00:00+08:00", "fix: 修复登录"),
            ]}},
            "inactive_by_org": {"esm": ["idle"]},
            "dormant_checks": {"auto-ad": {"status": "DORMANT", "recent": [
                {"branch": "master", "date": "2026-09-22 14:01:41", "message": "chore: x"}]}},
        }

    def test_sorted_and_noise_marked(self):
        text = dc.render(self._payload(), md=True, only_repo=None, full_body=False,
                         body_limit=200, hide_noise=True)
        # 只在提交行里比对（跳过顶部 meta 的日期范围，避免误命中标题行）
        rows = [ln for ln in text.splitlines() if ln.startswith("- 2026-")]
        self.assertEqual(len(rows), 2, text)
        self.assertIn("2026-12-08", rows[0])  # 最早的在上
        self.assertIn("2026-12-09", rows[1])
        self.assertIn("（噪音）", rows[0])
        self.assertIn("esm（1 个）：idle", text)
        self.assertIn("2026-09-22", text)


class LintTest(unittest.TestCase):
    def _write(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    GOOD = """# 上周功能更新

按 `2026-12-07 00:00:00 ~ 2026-12-14 00:00:00` 整理好了。

## fastad

- **审计覆盖**：平台接口审计扩展到新渠道，不必再翻日志找原因。

## 无提交的仓库

**esm（1 个）**：idle

原始数据：`/tmp/raw.json`
"""

    def test_good_report_passes(self):
        errors, warns = lr.check(self._write(self.GOOD), None)
        self.assertEqual(errors, [])

    def test_version_number_rejected(self):
        bad = self.GOOD.replace("不必再翻日志找原因。", "发布 0.3.190 版本。")
        errors, _ = lr.check(self._write(bad), None)
        self.assertTrue(any("版本号" in e for e in errors))

    def test_jargon_warned(self):
        bad = self.GOOD.replace("不必再翻日志找原因。", "下线历史双轨实现。")
        _, warns = lr.check(self._write(bad), None)
        self.assertTrue(any("双轨" in w for w in warns))

    def test_auto_test_requires_two_sections(self):
        bad = self.GOOD.replace("## fastad", "## auto-test")
        errors, _ = lr.check(self._write(bad), None)
        self.assertTrue(any("服务端（平台）" in e for e in errors))
        self.assertTrue(any("客户端（Runner / 采集端）" in e for e in errors))

    def test_empty_section_rejected(self):
        bad = self.GOOD.replace("## fastad", "## fastad\n\n## gabox")
        errors, _ = lr.check(self._write(bad), None)
        self.assertTrue(any("fastad" in e and "没有任何功能点" in e for e in errors), errors)

    def test_missing_raw_path_rejected(self):
        bad = self.GOOD.replace("原始数据：`/tmp/raw.json`", "原始数据：无。")
        errors, _ = lr.check(self._write(bad), None)
        self.assertTrue(any("JSON" in e for e in errors))

    def test_inactive_cross_check(self):
        raw = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump({"meta": {"total_commits": 5, "warnings": []},
                   "inactive_by_org": {"esm": ["idle", "another"]}}, raw)
        raw.close()
        self.addCleanup(os.unlink, raw.name)
        _, warns = lr.check(self._write(self.GOOD), raw.name)
        self.assertTrue(any("缺 1 个" in w for w in warns))
        self.assertTrue(any("总提交数" in w for w in warns))


if __name__ == "__main__":
    unittest.main()
