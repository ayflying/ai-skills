# gitea-weekly-report

生成一个或多个 Gitea 组织的周报：逐个抓取组织仓库，分页遍历当前账号可见仓库的可见分支提交，按 commit SHA 去重，过滤技术噪音，并转换成用户能看懂的功能点。

## 安装

```bash
npx skills add ayflying/ai-skills --skill gitea-weekly-report
```

## 使用要点

- 支持多个组织名或组织 URL，例如 `esm`、`game_server`。
- 默认“上周”按自然周计算：上周一 `00:00:00` 到本周一 `00:00:00`。
- 仓库列表接口失败时，改用 `/repos/search` 并按 `owner.login == org` 过滤。
- 仓库、搜索、分支、commits 均须分页；搜索分页不能因当前页 owner 过滤后为空而停止。先完整读取可见分支列表，再逐分支抓取。
- **页大小以实际返回为准**：服务端常见单页硬上限 50 条（传 `limit=100` 也只回 50），判末页要用第一页实际条数作基准，不能拿 `limit` 判断，否则提交会被静默截断。
- 某仓库提交数正好是 50 的整数倍时先做截断自检；合并后校验 `uniq_sha == len(commits)`，防止重复页虚高。
- 失败页不能当作空结果。缺权限、已删除分支或抓取失败时报告覆盖缺口，只能输出部分周报，不宣称组织全量。
- 判定“无提交”只认 commits 接口的 `commit.committer.date`，不用仓库 `updated_at`；同仓两次查询不一致按数据滞后处理。
- 输出正式周报前会做提交数量校验和前 7 天 lookback 检查。

详细规则见 [SKILL.md](SKILL.md)。
