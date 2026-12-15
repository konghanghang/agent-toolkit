---
name: jumpserver-k8s-log-query
description: 经 JumpServer 只读查询 测试环境 K8S 日志。先在 master 用 kubectl 定位服务所在 NODE，再只到对应 worker 读取 /data/logs/{namespace}/{service}/，禁止遍历全部 worker。用户提到测试环境日志、JMS、JumpServer、KoKo、test namespace、worker 日志、/data/logs/test、Pod 所在节点，或明确要求测试环境不用 SLS 时使用；即使给了 trace ID、ERROR 或调用链，只要环境是测试环境也应使用本技能。
---

# JumpServer K8S 宿主机日志查询

## 路由

- 测试环境：使用本技能走 JMS；trace ID、ERROR、调用链不改变环境路由。
- 生产环境常规查询：使用 `aliyun-sls-log-query`；仅当用户明确要求通过 JumpServer / 跳板机 / 日志收集机查归档日志时，使用本技能配合对应 JumpServer 凭证（`--creds`）执行只读查询。
- 环境不明确：先确认环境，不因 trace ID 默认查生产 SLS，也不自动切换到生产跳板机。

本技能读取目标宿主机或归档收集机本地盘文件，不读取容器 stdout 或 SLS 索引。

## 准备

仅当运行时配置不存在时，在交互终端初始化：

```bash
python3 "$AGENT_TOOLKIT_ROOT/common/bootstrap_work.py"
```

初始化脚本需要 stdin；已有配置时不要重复运行。使用运行时中的 `PYTHON_BIN`、`AGENT_TOOLKIT_ROOT` 和 `JMS_DIR`。凭证、Token、Cookie、密码只保存在 `JMS_DIR`，禁止写入仓库或回复。

推荐入口：

```bash
jms login
jms assets [--filter <keyword>]
jms pods-safe --service example-flow-service
jms logs-safe --service example-flow-service --tail 120
jms nodes
jms --creds /path/to/prod-jms.json assets
jms --creds /path/to/prod-jms.json exec --asset example-collector --raw --timeout 180 --command 'ls /logexplorer/2026/01/01/example-service/'
```

Windows PowerShell 中优先调用初始化生成的公共 `.cmd` 入口，不直接拼接底层 Python 脚本：

```powershell
$AgentToolkitRoot = (Resolve-Path (Join-Path $HOME ".agent-toolkit")).Path
& "$AgentToolkitRoot\bin\jms.cmd" login
& "$AgentToolkitRoot\bin\jms.cmd" logs-safe --service example-flow-service --tail 120
```

Codex 日常排查优先使用 `pods-safe` / `logs-safe`：两者固定 `test` namespace，校验服务名，且 `logs-safe` 不接受任意文件路径。只有确实需要其他 namespace、指定文件或通用只读命令时才使用原始 `pods` / `logs` / `exec`，并保留审批。

凭证文件：默认 `JMS_DIR/jms-credentials.json`（可用 `--creds <path>` 或环境变量 `JMS_CREDENTIALS_FILE` 切换到其他 JumpServer 实例凭证；`pods-safe`/`logs-safe` 不允许覆盖 `--creds`）。使用 `nodes`、`pods`、`logs` 或按节点执行时，必须填写 `master_asset`；单独登录、`assets` 和显式按 `--asset` 执行不要求控制节点配置。脚本在读取凭证和写入 session 前会收紧本机权限：macOS/Linux 使用 `0600` 文件与 `0700` 目录，Windows 使用关闭继承的受保护 ACL，只保留当前用户、`SYSTEM` 和内置管理员。

支持两种认证方式（优先判断 Access Key，未填时走网页账号密码）：

**方式 A：Access Key（HTTP Signature + 批量命令执行 API，推荐用于支持 API Key 的跳板机）**

```json
{
  "base_url": "https://<jumpserver-host>",
  "access_key": "<access-key-id>",
  "secret_key": "<access-key-secret>",
  "org_id": "<已授权组织 ID>",
  "verify_ssl": true,
  "master_asset": "<已授权控制节点资产，按资产直连时可省略>",
  "master_system_user": "root",
  "worker_system_user": "root",
  "default_namespace": "test",
  "log_root": "/data/logs/{namespace}"
}
```

**方式 B：网页账号密码（Django Web Session + `JMS-KOKO` WebSocket）**

```json
{
  "base_url": "http://<jumpserver-host>",
  "username": "<username>",
  "password": "<password>",
  "org_id": "<已授权组织 ID>",
  "verify_ssl": true,
  "master_asset": "<已授权控制节点资产>",
  "master_system_user": "root",
  "worker_system_user": "root",
  "default_namespace": "test",
  "log_root": "/data/logs/{namespace}"
}
```

> 若目标 JumpServer 使用内网 IP 自签 HTTPS 证书，可显式设置 `"verify_ssl": false`（默认 `true`，不降低默认校验）。

网页登录模式使用 JumpServer 网页协议加密密码，不依赖 Chrome、`expect` 或本机 `ssh`；bootstrap 默认安装 Python `cryptography`，本机 `openssl` 只作为兼容兜底，禁止降级为明文提交。

## 真实执行路径

### Access Key 模式（HTTP Signature）

1. 使用 `hmac-sha256` 对 `(request-target)`、`accept`、`date` 生成 HTTP Signature 请求头，并附带 `X-JMS-ORG`。
2. `/api/v1/perms/users/assets/` 与 `/api/v1/perms/users/assets/<id>/system-users/` 发现获授权资产与系统用户。
3. `POST /api/v1/ops/command-executions/` 提交只读命令，拿到 Celery `task_id`。
4. 轮询 `GET /api/v1/ops/celery/task/<id>/result/` 至 `SUCCESS`/`FAILURE`。
5. 通过 `GET /api/v1/ops/celery/task/<id>/log/?mark=<next_mark>` **分页拉取全量日志**直至 `is_end` 或空数据（不翻页只会拿到尾段）。

### 网页账号密码模式（KoKo WebSocket）

1. `/core/auth/login/` 建立 Django Web Session。
2. `/api/v1/authentication/auth/` 获取 Bearer Token，用于资产与系统用户 API。
3. `/api/v1/terminal/endpoints/smart/` 获取真实终端端点。
4. `/koko/terminal/` 初始化终端。
5. `/koko/ws/terminal/` 以 `JMS-KOKO` 子协议执行只读命令。

smart endpoint 的 `http_port` / `https_port` 为 `0` 时表示未提供 Web 端口，脚本回退到 `base_url` 的显式端口或 HTTP(S) 默认端口。`22` / `2222` 按 SSH 端口处理，不用于 WebSocket；若 `base_url` 也落到 SSH 端口则直接失败。

`jms login` 必须同时拿到有效 API Token 和 Web Session。API 登录成功但 Web Session 无效时不得继续；WebSocket 302 到登录页属于认证失败，不得解释成 `matches=0`。

本技能不自动回退到 KoKo SSH 或反复尝试一次性口令。终端兼容性与认证失败按当前环境证据报告，不能把某个部署的故障当作所有实例的固定结论。

## 查询流程

给出服务名后必须先 master、再目标 worker。禁止扫描全部 worker。

### 1. 在 master 定位 Pod

```bash
jms pods --service <service> [--namespace test]
```

控制节点使用本机配置的 `master_system_user`，必须具备所需的只读 `kubectl` 权限。权限不足时停止，不自动切换账号或主机。

匹配规则：

- 优先匹配 `app.kubernetes.io/name` 或 `app` 标签。
- 否则匹配完整服务名或 Deployment 副本后缀。
- `example-admin` 不得误匹配 `example-admin-ui`。

只有 master 命令收到完整结果标记且远程退出码为 0 后，`matches=0` 才表示没有匹配 Pod。连接中断、超时、缺少结果标记一律按失败处理。

### 2. 只读目标 worker 日志

```bash
jms logs --service <service>
jms logs --service <service> --tail 200
jms logs --service <service> --file app.log
```

脚本必须：

1. 用 master 的 kubectl 确认 Pod → NODE。
2. 用节点 InternalIP 映射 JumpServer 资产。
3. 只连接这些 NODE 对应的 worker。
4. 读取 `/data/logs/<namespace>/<service>/`，列目录并 tail 较新的日志文件。

### 3. 必要时查看资产/映射或执行只读命令

```bash
jms assets [--filter <keyword>]
jms nodes
jms exec --node <已确认节点> --command 'ls -lah /data/logs/test'
jms exec --asset <已授权资产> --system-user <已授权系统用户> --command 'kubectl get pods -n test'
jms --creds <path> exec --asset <归档收集机资产> --raw --timeout 180 --command 'zgrep -F <锚点> /logexplorer/<YYYY>/<MM>/<DD>/<service>/<file>.gz'
```

`exec` 允许单条只读命令、只读管道，以及由 `;`、`&&`、`||` 连接的逐段只读复合命令（允许无害的 `2>/dev/null` 错误抑制）；不允许换行、其他重定向、单 `&` 后台执行、子 shell、命令替换或控制语句。禁止改文件、`rm`、编辑器、重启以及 `kubectl apply/delete/exec/edit`。`service`、`namespace` 和 `file` 只接受不含路径分隔符的安全名称。

### 4. JumpServer 批量命令执行与命令过滤器避坑（含日志收集机）

使用 Access Key 调 `/api/v1/ops/command-executions/` 时，部分跳板机开启了严格命令过滤器，需遵守：

1. **平铺命令，不写循环与变量**：多文件 `zgrep -F <锚点> <f1> <f2>`、`grep -v`/`cut`/`head` 管道通常放行；`for` 循环、shell 函数、变量赋值+`$var`、多行脚本以及嵌套单引号（与 JumpServer `bash -c '...'` 冲突）会被拦截并报「不允许被执行」。此时使用 `jms exec --raw` 直接提交平铺只读命令（命令内用双引号或无引号）。
2. **先枚举目录再检索**：查归档收集机（如 `/logexplorer/<YYYY>/<MM>/<DD>/<service>/`）前先 `ls` 确认文件命名（小时包/全天包/变体），再按时间窗精确检索，避免盲扫全天。
3. **控制并发与看进度**：大压缩包 `zgrep` 同时最多 2 路，提交前可用 `ps -eo etime,cmd | grep gzip` 确认无积压；长任务在等待期间 Celery 状态持续 `PENDING`，不能依赖 `/kill/`（多数 JumpServer 版本不可用或返回 403/405）。
4. **输出清洗与脱敏**：`--raw` 模式会自动分页拉取并剥离 Ansible banner（`任务开始/结束`、`$ <命令>`、`CHANGED | rc=`）及 ANSI 色码；回复中仍须对手机号、姓名、证件/卡号、密钥、加密字段等 PII 信息做脱敏，不整段外贴明文回参。

## 硬约束

1. 禁止扫描全部 worker；服务查询必须先用 master 定位 NODE。
2. `/data/logs/test` 是节点本地盘，不是 NFS；残留目录不能证明 Pod 当前在该节点。
3. 只读；不改配置、不重启、不进入容器、不安装软件。
4. 不回显或记录密码、Bearer Token、Cookie、Web Session；应用日志中的常见认证头也由 CLI 统一脱敏。
5. 不自动回退 KoKo SSH `:2222`，也不因 JMS 失败改查 SLS。
6. Web Terminal 缺少完整随机结果标记或远程退出码时必须失败，禁止把终端回显当成功。

## 故障处理

| 现象 | 处理 |
|---|---|
| 找不到凭证文件 | 创建 `JMS_DIR/jms-credentials.json` 并设为 `0600` |
| API 登录失败 | 核对账号、密码和组织；不要切换到 SLS |
| 网页登录仍停留在登录页 | 检查账号状态与登录策略；不复用 API 登录 Cookie |
| WebSocket 返回 302/login | Web Session 失效，重新 `jms login` |
| WebSocket 收到 `SSH-` banner | WebSocket 连到了 SSH 端口；检查 `base_url` 和 smart endpoint 的 HTTP(S) 端口 |
| 配置的控制节点或系统用户不可用 | 停止；不自动更换账号或资产 |
| Web Terminal 断开或缺结果标记 | 按连接失败处理，不输出 `matches=0` |
| 找不到资产或 `UNMAPPED` | 用 `jms assets` 或 `jms nodes` 检查授权资产与节点映射 |
| 自签 HTTPS 报 SSL 校验失败 | 在该实例私有凭证 JSON 中设置 `"verify_ssl": false` |
| 命令过滤器报「不允许被执行」 | 改用平铺只读命令（去掉循环/变量/嵌套单引号），并加 `--raw` |
| `MISSING_DIR` | 以 kubectl NODE 为准；该节点当前无对应目录 |
| 拒绝非只读命令 | 改用 `ls`、`tail`、`grep`、`zcat`、`zgrep`、`kubectl get/describe`（可用 `|`、`;`、`&&`、`||` 组合逐段只读命令，并允许 `2>/dev/null`）。压缩日志用 `zcat` 或 `zgrep`，不要用会解压写文件的 `gzip -d`。禁止单 `&` 后台执行、其他重定向及子 shell，awk 不能使用 `-i`、`-f`、`-E`、`-l` 等加载脚本或原地改写的参数 |

环境对照与能力确认方法见 [references/cluster.md](references/cluster.md)。

## 资源

- `$AGENT_TOOLKIT_ROOT/bin/jms`：短命令入口。
- `scripts/jms_ops.py`：登录、WebSocket 执行、Pod 定位与日志读取。
- `references/cluster.md`：本机 JumpServer/K8S 对照指南。
