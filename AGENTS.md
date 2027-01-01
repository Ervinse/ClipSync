# ClipSync：AI 协作规则

> 开始任何项目工作前，先完整读取根目录 CONTRIBUTING.md（开发规范）。本文件只补充 AI 助手与用户协作时的规则，两者冲突时以本文件为准。

## 开始工作
- 先检查 Git 分支与工作区状态；有未合并的分支或未提交的改动，先向用户报告，再开始新工作。
- 查看 `dev-notes/` 中的未结笔记，再读取与任务相关的 README.md、TODO.md 及模块说明。
- 以实际文件和 Git 状态判断进度，不凭记忆。

## 交流
- 始终用**简体中文**回复；报错、日志、引用文档为英文也一律用中文解释。
- 代码里的标识符、库名、API 路径、变量名保持英文原样，**不要翻译**。
- **执行任何操作前，必须向用户汇报将要做什么；操作完成后，汇报实际做了什么、结果如何**。
- 改动完成后汇报：按 CONTRIBUTING.md「按改动范围验证」跑了哪些验证、按规则跳过了哪些；检查了哪些文档、改了哪些、哪些确认无需修改。

## 取舍与范围
- 不确定的设计取舍先问用户，不自行更改 README.md 中已定的设计；用户定下后写进 README.md 对应章节。
- 确需新目录，先说明理由再建；新增依赖前先向用户说明用途。

## Git
- **每项完整改动都提交**：完成一项代码、文档、配置或脚本改动，按范围验证后，用 `git add` 指定本次负责的文件并 `git commit`，不用 `git add .` 或 `git add -A`。
- **禁止 AI 署名**：`git commit` 与 `git merge` 的提交信息中，**不得**添加 `Co-Authored-By:`、`Signed-off-by:`、工具落款或「Generated with …」等任何 AI 署名与脚注。
- **只有用户明确说「合并」才能合并**到 master，即便测试已全部通过。
- 删除分支前先汇报并等用户确认；`git branch -D` 只在用户明确要求时使用；有冲突时停下来向用户说明，不要自行取舍。
- **远程操作一律由用户执行**（`git push`、推送标签、创建 GitHub Release、上传发布文件等）：AI 助手只做本地操作，需要远程操作时给出命令，由用户自己执行。
- 每次 `commit` 或 `merge` 之后，向用户汇报：
  - 当前所在分支，以及本地所有分支列表（`git branch -v`）
  - 刚产生的提交 / 合并节点（哈希 + 提交信息）
  - 工作区是否干净（`git status --short`）
  - 有哪些分支尚未合并回 master（`git branch --no-merged master`）
  - 最近的提交图（`git log --oneline --graph -n 10`）

## 正式版本晋级
用户要求「把某个提交 / 测试构建晋级为版本 X」时，按 CONTRIBUTING.md「正式版本晋级」执行，另外：
- 开始前请用户确认该提交的测试构建已测试通过。
- 写发布说明（notes）时，先在回复里给出整篇正文，用户确认后才写入 `release-notes/`；不要先写文件再给用户看。
- 版本标签已存在但指向别的提交时，停下来问用户，不要移动标签。
- 产物全部核对完成后再汇报。
- 推送与创建 Release 交给用户：给出 `git push` 命令和在 GitHub 网页创建 Release 的步骤。

## 开发笔记（dev-notes/）
`dev-notes/` 是项目根目录下的本机工作笔记，读者只有用户和在这台机器上开发的 AI，用来保留会话结束或上下文压缩后会丢失的排查过程、中间结论与进度。
- **不进 git**：与 `release-notes/` 一样写进 `.git/info/exclude`。进 git 的文档（含 TODO.md）不提及、不链接其中的笔记。
- **要写笔记的情况**：
  - 跨会话解决不了的问题：现象、已排除的原因、下一步要试什么。
  - 跨多个会话的大任务：做到哪一步、哪些分支未合并、下一步从哪里接。
  - 影响较久的环境信息：如开发机上某个工具版本的问题与绕开办法。
  - 等用户决定的取舍：各方案及其影响；用户定下后结论写进 README.md 或 CONTRIBUTING.md。
  - 只能在真实服务器上验证的事项的细节：TODO.md 记一行，步骤与预期结果写在笔记里。
- **不写笔记的情况**：本次会话能解决的问题；已定的项目规则（写进 README.md 或 CONTRIBUTING.md）；一行能说清的待办（写进 TODO.md）；改了什么、为什么改（写进提交信息）。
- **写法**：文件名 `YYYY-MM-DD-主题.md`；同一件事有新进展就更新原笔记，不另开新文件。可以写对话里的背景，但不写密码、Token、`.env` 里的值等敏感信息。
- **会话开始时看一眼**：与当前工作相关的笔记先读；有未结的笔记时向用户列出。
- **笔记只管理执行信息**：业务规则以 README.md 为准，开发规范以 CONTRIBUTING.md 为准；笔记保留阶段目标、验收条件、实际进度和待处理事项，不复制整套规范。继续任务前先核对笔记与正式文档是否一致。
- **结案**：问题解决后，需要长期保留的结论写进正式文档或代码注释，再删除笔记；删除前先告诉用户（笔记不进 git，删了无法找回）。

## 部署文档命名规则（deployment/）

按受众分子目录，目录名即受众：
- `deployment/`（根）：公开文档，进 git
- `deployment/user/`：普通用户版，进 git
- `deployment/personal/`：个人小白版，本机，`.git/info/exclude` 已排除整个目录
- `deployment/agent/`：agent 任务契约，本机，`.git/info/exclude` 已排除整个目录

根目录的公开手册固定为 `deployment/DEPLOYMENT.md`：发布脚本把它放进部署包，内容随代码更新，不按版本分文件。

子目录里的手册按版本写，每个版本一份，旧版本的保留不改。文件名：`DEPLOYMENT[.{系统}].v{版本号}.md`
- `{系统}`：`rocky9`、`ubuntu22`、`debian12` 等；不限系统的通用版省略这一段。
- `v{版本号}`：完整的发布版本号，与 Git 标签、`release-notes/` 的文件名一致，如 `v1.5.0`、`v1.6.0-alpha.1`。

**示例：**
```
deployment/DEPLOYMENT.md                          # 公开通用手册（进 git，随部署包发布）
deployment/user/DEPLOYMENT.rocky9.v1.6.0.md       # 普通用户 · Rocky 9 · 1.6.0（进 git）
deployment/personal/DEPLOYMENT.rocky9.v1.5.0.md   # 个人小白版 · Rocky 9 · 1.5.0（本机）
deployment/agent/DEPLOYMENT.v1.6.0-alpha.1.md     # agent · 通用 Linux · 1.6.0-alpha.1（本机）
deployment/agent/DEPLOYMENT.rocky9.v1.6.0-alpha.1.md  # agent · Rocky 9 · 1.6.0-alpha.1（本机）
```

写新版本的手册：以上一版本的同类手册为底稿，先用 `git diff v<上一版>..v<新版> -- deployment/ backend/alembic/versions` 等找出部署方式的变化（compose、脚本、`.env` 项、数据库迁移、更新与回滚的步骤），在手册开头列出「相比上一版的部署差异」；没有差异也写明。
