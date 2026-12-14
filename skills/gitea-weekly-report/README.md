# gitea-weekly-report

抓取一个或多个 Gitea 组织的提交记录，生成用户能看懂的功能周报。全部分支分页抓取、按 SHA 去重、截断自检、高产仓库停更核验、提交清单展开、周报体检都已经封装成技能内脚本，换设备后配好凭据即可直接跑。

## 安装

```bash
npx skills add ayflying/ai-skills --skill gitea-weekly-report
```

只需 Python 3.9+，无第三方依赖。

## 四步跑完

```bash
# 1. 抓取（不传时间参数 = 上周自然周；计划任务建议用 --last-week-start 固定某一周）
python scripts/gitea_weekly.py --orgs esm,game_server --verify-dormant --out outputs/raw.json

# 2. 展开成提交清单，写作时只读这一份
python scripts/digest_commits.py outputs/raw.json --md --hide-noise --full-body --out outputs/digest.md

# 3. 按 SKILL.md 的规则写周报

# 4. 体检，ERROR 必须清零
python scripts/lint_report.py outputs/report.md --inactive-in outputs/raw.json --strict
```

计划任务可直接用 `scripts/build_prompt.py` 生成完整提示词（已内嵌站点、组织、时间窗与各步命令），粘贴即用，不再依赖本机固定路径。

## 常用参数

| 参数 | 说明 |
|------|------|
| `--base-url` / `GITEA_BASE_URL` | Gitea 站点，默认 `https://gitea.adesk.com` |
| `--orgs a,b` | 组织，默认 `esm,game_server` |
| `--last-week-start YYYY-MM-DD` | 固定某一周的周一，计划任务用 |
| `--since` / `--until` | 任意时间窗，左闭右开 |
| `--verify-dormant` | 高产仓库 0 提交时核验最近提交，区分真停更与抓取故障 |
| `--strict` | 抓取失败或有缺口时以非零码退出 |

凭据来源：`~/.git-credentials`（自动读取）、环境变量 `GITEA_USER` / `GITEA_TOKEN`，或 `--user/--token`。

## 脚本

| 文件 | 作用 |
|------|------|
| `scripts/gitea_weekly.py` | 抓取，输出结构化 JSON（meta / repos / inactive_by_org / dormant_checks） |
| `scripts/digest_commits.py` | 原始 JSON → 提交清单，标出噪音提交 |
| `scripts/lint_report.py` | 周报体检：版本号、内部黑话、auto-test 分端、空章节、与抓取结果交叉核对 |
| `scripts/build_prompt.py` | 生成计划任务提示词 |
| `scripts/test_gitea_weekly.py` | 离线单测，`python -m unittest discover -s scripts -p "test_*.py"` |

规则细节（输出格式、说人话对照表、分页与 0 条判定）见 [SKILL.md](SKILL.md)。
